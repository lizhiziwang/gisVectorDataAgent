"""三维场景数据层：DEM → 地形三角网，可见图层 → 正射贴图。

这一层刻意不碰 OpenGL / QOpenGLWidget，只产出 numpy 网格和 QImage，
方便单测（`tools/test_terrain3d.py`）也方便以后换渲染后端。

坐标约定
--------
* 地形平面坐标用**局部米制**：以东、北方向为轴，范围中心为原点。
  经纬度直接当米的误差在 20 km 尺度上约千分之几，够用且不依赖 pyproj；
  以后要严格贴合 ArcGIS Pro，只需替换 `_local_axes()` 里的换算。
* 高程直接取 DEM 原始值（默认米），垂直夸张在生成顶点时乘上去；
  法线也按夸张后的高度重算，否则山体看着像「贴上去的阴影」。
* 贴图 UV：u 向东、v 向北，和 QImage 的「上北下南」相反，
  上传纹理时由渲染层统一翻转（`Map3DView`），这里只存正射图。

ArcGIS Pro 的三维场景 = 地面（elevation surface）+ 叠在其上的 2D 符号化图层。
所以这里的贴图不是截屏，而是按图层顺序重新画一遍：栅格按 `app.raster.read_window`
抽取，矢量按图层样式（`app.layer_style`）画到透明底图上；DEM 自己作为高程源
不参与贴图（除非它不是那层被选中做地形的栅格），避免把灰度高程图糊在山体上。
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QImage, QPainter, QPainterPath,
                           QPen, QTransform)

from app.layer_style import geom_kind, resolve_vector_style
from app.raster import read_window

from .rasterview import RasterViewPort, _build_rgba, _render_online_layer

#: 纬度方向每度约多少米；经度方向要乘 cos(lat)
M_PER_DEG_LAT = 110540.0
M_PER_DEG_LON = 111320.0

#: 无 DEM 时的全球球体半径（米）。真实地球半径，不随视角缩放。
DEFAULT_GLOBE_RADIUS = 6371000.0

#: 三维视图里贴图/网格的默认分辨率。贴图 1024 在 1440 宽窗口上约 1.4x 采样，
#: 再往上加只增加 CPU 构图时间，看不出差别。
DEFAULT_TERRAIN_GRID = 256
DEFAULT_DRAPE_SIZE = 1024
#: 单次重建最多在矢量贴图上花多久：大图层按视口取数也可能超时，
#: 宁可先显示已画的部分，也不能把「切到三维」变成一次几秒的冻结。
DEFAULT_VECTOR_BUDGET = 2.0


# --------------------------------------------------------------------------- 坐标
def meters_per_deg_lon(lat: float) -> float:
    return M_PER_DEG_LON * max(0.05, math.cos(math.radians(lat)))


def local_span(extent: tuple) -> tuple[float, float]:
    """经纬度范围对应的局部米制尺寸 (东西, 南北)。"""
    x0, y0, x1, y1 = extent
    lat = 0.5 * (y0 + y1)
    return ((x1 - x0) * meters_per_deg_lon(lat),
            (y1 - y0) * M_PER_DEG_LAT)


def _local_axes(extent: tuple, nx: int, ny: int):
    """范围 → 以中心为原点的局部米制轴（各 n 个采样起点）。"""
    x0, y0, x1, y1 = extent
    lat0 = 0.5 * (y0 + y1)
    lon0 = 0.5 * (x0 + x1)
    mx = meters_per_deg_lon(lat0)
    xs = (np.linspace(x0, x1, nx) - lon0) * mx
    ys = (np.linspace(y0, y1, ny) - lat0) * M_PER_DEG_LAT
    return xs, ys


def drape_size(extent: tuple, long_side: int = DEFAULT_DRAPE_SIZE) -> tuple[int, int]:
    """贴图像素尺寸：长边取 long_side，短边按局部米制比例。"""
    wm, hm = local_span(extent)
    if wm <= 0 or hm <= 0:
        return (long_side, long_side)
    long_side = max(64, int(long_side))
    if wm >= hm:
        return (long_side, max(64, int(round(long_side * hm / wm))))
    return (max(64, int(round(long_side * wm / hm))), long_side)


# --------------------------------------------------------------------------- 地形
def _clean_heights(arr: np.ndarray, nodata) -> np.ndarray:
    """转成 float64 并把 nodata/NaN 补成有效高度（先邻域扩散，再均值兜底）。"""
    h = np.asarray(arr, dtype=np.float64)
    valid = np.isfinite(h)
    if nodata is not None and not (isinstance(nodata, float) and math.isnan(nodata)):
        try:
            valid &= h != float(nodata)
        except (TypeError, ValueError):
            pass
    if valid.all():
        return h
    if not valid.any():
        return np.zeros_like(h)
    out = np.where(valid, h, np.nan)
    # 邻域扩散：DEM 的 nodata 往往只在边缘/小黑块，迭代几次就能填上，
    # 比整幅插值便宜且不会引入 new scipy 依赖。
    for _ in range(4):
        missing = ~np.isfinite(out)
        if not missing.any():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros_like(out)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1),
                       (-1, -1), (-1, 1), (1, -1), (1, 1)):
            sh = np.full_like(out, np.nan)
            ys = slice(max(0, dy), out.shape[0] + min(0, dy))
            xs = slice(max(0, dx), out.shape[1] + min(0, dx))
            yd = slice(max(0, -dy), out.shape[0] + min(0, -dy))
            xd = slice(max(0, -dx), out.shape[1] + min(0, -dx))
            sh[yd, xd] = out[ys, xs]
            ok = np.isfinite(sh)
            acc[ok] += sh[ok]
            cnt[ok] += 1
        fill = missing & (cnt > 0)
        out[fill] = acc[fill] / cnt[fill]
    mean = float(np.nanmean(out)) if np.isfinite(out).any() else 0.0
    out[~np.isfinite(out)] = mean
    return out


@dataclass
class Terrain:
    """一块规则网格地形。`h` 与 `x`/`y` 一一对应，行优先（y 向南→北递增）。"""

    extent: tuple
    x: np.ndarray
    y: np.ndarray
    h: np.ndarray
    has_dem: bool = True
    source_name: str = ""
    layer_id: str = ""

    # ---------------------------------------------------------------- 属性
    @property
    def nx(self) -> int:
        return int(self.x.size)

    @property
    def ny(self) -> int:
        return int(self.y.size)

    @property
    def zmin(self) -> float:
        return float(np.min(self.h))

    @property
    def zmax(self) -> float:
        return float(np.max(self.h))

    @property
    def center(self) -> np.ndarray:
        return np.array([0.0, 0.0, 0.5 * (self.zmin + self.zmax)], dtype=np.float64)

    @property
    def radius(self) -> float:
        """以原点为中心、覆盖整块地形（含高程）的包围球半径。"""
        dx = float(np.max(np.abs(self.x))) if self.x.size else 0.0
        dy = float(np.max(np.abs(self.y))) if self.y.size else 0.0
        dz = 0.5 * (self.zmax - self.zmin)
        return max(1.0, math.sqrt(dx * dx + dy * dy + dz * dz))

    # ---------------------------------------------------------------- 网格
    def mesh(self, exaggeration: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
        """(顶点, 索引)。顶点 9 float：pos3 + normal3 + uv2 + 归一化高程1。"""
        ex = max(0.05, float(exaggeration))
        z = self.h * ex
        dzdx = np.gradient(z, self.x, axis=1)
        dzdy = np.gradient(z, self.y, axis=0)
        n = np.empty(z.shape + (3,), dtype=np.float64)
        n[..., 0] = -dzdx
        n[..., 1] = -dzdy
        n[..., 2] = 1.0
        n /= np.linalg.norm(n, axis=-1, keepdims=True)

        X, Y = np.meshgrid(self.x, self.y)
        zr = self.zmax - self.zmin
        if zr > 1e-9 and self.has_dem:
            hn = (self.h - self.zmin) / zr
        else:
            hn = np.zeros_like(self.h)
        x0, x1 = float(self.x[0]), float(self.x[-1])
        y0, y1 = float(self.y[0]), float(self.y[-1])
        u = np.zeros_like(X) if abs(x1 - x0) < 1e-9 else (X - x0) / (x1 - x0)
        v = np.zeros_like(Y) if abs(y1 - y0) < 1e-9 else (Y - y0) / (y1 - y0)

        verts = np.empty(z.shape + (9,), dtype=np.float32)
        verts[..., 0] = X
        verts[..., 1] = Y
        verts[..., 2] = z
        verts[..., 3:6] = n
        verts[..., 6] = u
        verts[..., 7] = v
        verts[..., 8] = hn
        verts = verts.reshape(-1, 9)

        nx, ny = self.nx, self.ny
        idx = self._indices()
        return verts, idx

    def globe_mesh(self, radius: float, center_extent: tuple,
                   exaggeration: float = 1.0,
                   offset: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
        """把局部地形贴到球面上，作为全球底图上的高清局部瓦片。

        局部地形仍然按自己的矩形范围采 DEM/画矢量；这里只把每个格网点按
        经纬度落到球面。球心在 (0, 0, -R)，局部范围的经纬度中心正对 +Z、
        位于原点，所以局部相机（目标在原点附近）能同时看到高清局部地形和
        周围的地球底图；局部地形边界与全球球体底图在经纬度上严格对齐。
        """
        ex = max(0.05, float(exaggeration))
        R = max(1.0, float(radius))
        lon0, lat0 = 0.5 * (center_extent[0] + center_extent[2]), 0.5 * (center_extent[1] + center_extent[3])
        dlon = max(1e-9, float(center_extent[2] - center_extent[0]))
        dlat = max(1e-9, float(center_extent[3] - center_extent[1]))
        X, Y = np.meshgrid(self.x, self.y)
        lx0, lx1 = float(self.x[0]), float(self.x[-1])
        ly0, ly1 = float(self.y[0]), float(self.y[-1])
        lon = np.radians(lon0 + (X / max(1e-9, lx1 - lx0)) * dlon)
        lat = np.radians(lat0 + (Y / max(1e-9, ly1 - ly0)) * dlat)
        clat = np.cos(lat)
        unit = np.stack([clat * np.cos(lon), clat * np.sin(lon),
                         np.sin(lat)], axis=-1)
        z = self.h * ex
        basis = _globe_basis(lon0, lat0)
        pos = unit * (R + z + float(offset))[..., None]
        pos = pos @ basis.T
        pos[..., 2] -= R
        if not self.has_dem:
            # 无 DEM 时局部面就是球面本身，法线直接取球面径向，
            # 与底图球体完全一致，避免边缘法线差分造成一圈发亮的接缝。
            n = unit @ basis.T
        else:
            # 有 DEM 时由球面上的网格重新算法线，保留坡向并跟随地球曲率。
            tang_x = np.gradient(pos, axis=1)
            tang_y = np.gradient(pos, axis=0)
            n = np.cross(tang_x, tang_y)
            nn = np.linalg.norm(n, axis=-1, keepdims=True)
            n = n / np.where(nn > 1e-12, nn, 1.0)

        zr = self.zmax - self.zmin
        hn = ((self.h - self.zmin) / zr
              if zr > 1e-9 and self.has_dem else np.zeros_like(self.h))
        x0, x1 = float(self.x[0]), float(self.x[-1])
        y0, y1 = float(self.y[0]), float(self.y[-1])
        u = np.zeros_like(X) if abs(x1 - x0) < 1e-9 else (X - x0) / (x1 - x0)
        v = np.zeros_like(Y) if abs(y1 - y0) < 1e-9 else (Y - y0) / (y1 - y0)
        verts = np.empty(z.shape + (9,), dtype=np.float32)
        verts[..., 0:3] = pos
        verts[..., 3:6] = n
        verts[..., 6] = u
        verts[..., 7] = v
        verts[..., 8] = hn
        return verts.reshape(-1, 9), self._indices()

    def _indices(self) -> np.ndarray:
        nx, ny = self.nx, self.ny
        ii = np.arange(ny - 1, dtype=np.int64)[:, None]
        jj = np.arange(nx - 1, dtype=np.int64)[None, :]
        a = ii * nx + jj
        b = a + 1
        c = a + nx
        d = c + 1
        # CCW（从上方看）：(a,b,c) + (b,d,c)
        idx = np.empty((ny - 1, nx - 1, 6), dtype=np.uint32)
        idx[..., 0] = a
        idx[..., 1] = b
        idx[..., 2] = c
        idx[..., 3] = b
        idx[..., 4] = d
        idx[..., 5] = c
        return idx.reshape(-1)

    def skirt_mesh(self, exaggeration: float = 1.0,
                   base_z: float | None = None) -> np.ndarray:
        """地形四周的垂直「裙边」：从边界高程落到地面，避免地形像悬空的布。

        返回和 `mesh()` 一样的 9 float 顶点布局，渲染层用无高程、无贴图的
        地面分支去画它。没有 DEM 的平地不生成，免得在二维回退视野里多出一圈边。
        """
        if not self.has_dem:
            return np.empty((0, 9), dtype=np.float32)
        ex = max(0.05, float(exaggeration))
        z = self.h * ex
        if base_z is None:
            base_z = float(z.min()) - max(1.0, self.radius * 0.002)
        base_z = float(base_z)

        def edge(px, py, ph, normal):
            n = len(px)
            if n < 2:
                return None
            m = n - 1
            top0 = np.column_stack([px[:-1], py[:-1], ph[:-1]])
            top1 = np.column_stack([px[1:], py[1:], ph[1:]])
            base0 = np.column_stack([px[:-1], py[:-1],
                                     np.full(m, base_z, dtype=np.float64)])
            base1 = np.column_stack([px[1:], py[1:],
                                     np.full(m, base_z, dtype=np.float64)])
            pos = np.stack([top0, base0, top1, top1, base0, base1],
                           axis=1).reshape(-1, 3)
            verts = np.zeros((pos.shape[0], 9), dtype=np.float32)
            verts[:, 0:3] = pos
            verts[:, 3:6] = np.asarray(normal, dtype=np.float32)
            return verts

        xs, ys = self.x, self.y
        parts = [
            edge(xs, np.full_like(xs, ys[0]), z[0, :], (0.0, -1.0, 0.0)),
            edge(np.full_like(ys, xs[-1]), ys, z[:, -1], (1.0, 0.0, 0.0)),
            edge(xs[::-1], np.full_like(xs, ys[-1]), z[-1, ::-1],
                 (0.0, 1.0, 0.0)),
            edge(np.full_like(ys, xs[0]), ys[::-1], z[::-1, 0],
                 (-1.0, 0.0, 0.0)),
        ]
        parts = [p for p in parts if p is not None]
        if not parts:
            return np.empty((0, 9), dtype=np.float32)
        return np.concatenate(parts, axis=0)


@dataclass
class Globe:
    """全球球体：无 DEM 时三维场景的基础，不再是悬空的矩形平地。

    顶点布局与 `Terrain.mesh()` 完全一致（9 float），因此渲染层可以复用同一套
    地形着色器和贴图管线；球面法线朝外，UV 就是等距经纬度（u 向东、v 向北）。
    """

    radius: float = DEFAULT_GLOBE_RADIUS
    lon_segments: int = 128
    lat_segments: int = 64

    def mesh(self, lon_deg: float | None = None,
             lat_deg: float | None = None) -> tuple[np.ndarray, np.ndarray]:
        nlon = max(8, int(self.lon_segments))
        nlat = max(4, int(self.lat_segments))
        lon = np.linspace(-math.pi, math.pi, nlon + 1)
        lat = np.linspace(-math.pi / 2.0, math.pi / 2.0, nlat + 1)
        lon2, lat2 = np.meshgrid(lon, lat)
        clat = np.cos(lat2)
        x = clat * np.cos(lon2)
        y = clat * np.sin(lon2)
        z = np.sin(lat2)
        unit = np.stack([x, y, z], axis=-1)
        verts = np.empty(unit.shape[:2] + (9,), dtype=np.float32)
        verts[..., 0:3] = unit * float(self.radius)
        verts[..., 3:6] = unit
        verts[..., 6] = (lon2 + math.pi) / (2.0 * math.pi)
        verts[..., 7] = (lat2 + math.pi / 2.0) / math.pi
        verts[..., 8] = 0.0

        ii, jj = np.meshgrid(np.arange(nlat, dtype=np.int64),
                             np.arange(nlon, dtype=np.int64), indexing="ij")
        a = ii * (nlon + 1) + jj
        b = a + 1
        c = a + (nlon + 1)
        d = c + 1
        # 从球外看逆时针，法线朝外；顶点/索引布局与 Terrain 相同。
        idx = np.empty((nlat, nlon, 6), dtype=np.uint32)
        idx[..., 0] = a
        idx[..., 1] = b
        idx[..., 2] = c
        idx[..., 3] = b
        idx[..., 4] = d
        idx[..., 5] = c
        idx = idx.reshape(-1)
        flat = verts.reshape(-1, 9)
        if lon_deg is not None and lat_deg is not None:
            pos = flat[:, 0:3].astype(np.float64)
            nrm = flat[:, 3:6].astype(np.float64)
            basis = _globe_basis(lon_deg, lat_deg)
            pos = pos @ basis.T
            pos[:, 2] -= float(self.radius)
            flat[:, 0:3] = pos
            flat[:, 3:6] = nrm @ basis.T
        return flat, idx


def _globe_basis(lon_deg: float, lat_deg: float) -> np.ndarray:
    """把 (lon,lat) 对齐到 +Z 的旋转矩阵：东→+X、北→+Y、上→+Z。"""
    lon = math.radians(float(lon_deg))
    lat = math.radians(float(lat_deg))
    up = np.array([math.cos(lat) * math.cos(lon),
                   math.cos(lat) * math.sin(lon),
                   math.sin(lat)], dtype=np.float64)
    east = np.array([-math.sin(lon), math.cos(lon), 0.0], dtype=np.float64)
    north = np.array([-math.sin(lat) * math.cos(lon),
                      -math.sin(lat) * math.sin(lon),
                      math.cos(lat)], dtype=np.float64)
    return np.stack([east, north, up], axis=0)


def _flat_terrain(extent: tuple, n: int = 128) -> Terrain:
    xs, ys = _local_axes(extent, n, n)
    h = np.zeros((ys.size, xs.size), dtype=np.float64)
    return Terrain(extent=extent, x=xs, y=ys, h=h, has_dem=False)


def build_terrain(layer, extent: tuple, grid: int = DEFAULT_TERRAIN_GRID) -> Terrain | None:
    """从 DEM 栅格抽取规则网格。失败返回 None（调用方退回平地）。"""
    if layer is None:
        return None
    grid = max(16, int(grid))
    try:
        got = read_window(layer, extent, grid, grid, bands=[1],
                          resampling="bilinear")
    except Exception:  # noqa: BLE001  栅格坏了不能让三维功能整体不可用
        return None
    if got is None:
        return None
    arr, actual = got
    if arr is None or arr.size == 0:
        return None
    h = _clean_heights(arr[0], getattr(getattr(layer, "info", None), "nodata", None))
    if h.shape != (grid, grid):
        # 少数驱动返回的尺寸和 out_shape 不一致：直接按实际尺寸建网格，
        # 坐标轴仍覆盖实际范围，避免拉伸错位。
        ny, nx = h.shape
        gy, gx = ny, nx
    else:
        gx = gy = grid
    xs, ys = _local_axes(tuple(actual), gx, gy)
    return Terrain(extent=tuple(actual), x=xs, y=ys, h=h, has_dem=True,
                   source_name=str(getattr(layer, "name", "") or ""),
                   layer_id=str(getattr(layer, "id", "") or ""))


# --------------------------------------------------------------------------- 选源
def _layer_bounds(lay):
    try:
        b = (lay.info.bounds if getattr(lay, "is_raster", False)
             else (lay.meta() or {}).get("bounds"))
    except Exception:  # noqa: BLE001
        return None
    if not b or len(b) != 4:
        return None
    x0, y0, x1, y1 = [float(v) for v in b]
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _union_bounds(layers):
    boxes = [b for b in (_layer_bounds(l) for l in layers) if b is not None]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def pick_dem_layer(layers) -> object | None:
    """在可见栅格里挑最像高程源的一层。

    ArcGIS Pro 里 DEM 是单独指定为 elevation source 的；这里没有显式配置时
    用规则猜：单波段、浮点、名字带 DEM/高程/地形 的优先，最上层优先。
    三波段影像绝不会被当高程，否则立体地形会变成「按红色波段隆起」的怪东西。
    """
    best = None
    best_score = -10**9
    for i, lay in enumerate(layers):
        if not getattr(lay, "is_raster", False):
            continue
        info = getattr(lay, "info", None)
        if info is None or int(getattr(info, "bands", 0) or 0) != 1:
            continue
        if getattr(lay, "online", None):
            continue
        name = str(getattr(lay, "name", "") or "").lower()
        dtype = " ".join(str(d).lower() for d in (getattr(info, "dtypes", None) or []))
        score = 0
        if any(k in name for k in ("dem", "dtm", "dsm", "高程", "地形", "elev", "terrain")):
            score += 6
        # 派生栅格（坡度/坡向/山体阴影/植被指数）同样是单波段浮点，但绝不能当高程源
        if any(k in name for k in ("hillshade", "slope", "aspect", "ndvi", "ndwi",
                                   "ndbi", "坡度", "坡向", "阴影", "指数")):
            score -= 12
        if "float" in dtype:
            score += 4
        elif "int" in dtype:
            score -= 2
        if "u8" in dtype or "uint8" in dtype or "byte" in dtype:
            score -= 3
        # 同分时选图层栈更靠上的（列表顺序 = 自下而上）
        score = score * 100 + i
        if score > best_score:
            best_score = score
            best = lay
    if best is not None and best_score >= 0:
        return best
    return None


# --------------------------------------------------------------------------- 贴图
def _raster_qimage(layer, arr: np.ndarray) -> QImage | None:
    try:
        rgba = _build_rgba(layer, arr)
    except Exception:  # noqa: BLE001
        return None
    if rgba is None or rgba.size == 0:
        return None
    h, w = rgba.shape[:2]
    data = np.ascontiguousarray(rgba)
    img = QImage(data.data, w, h, w * 4, QImage.Format_RGBA8888)
    return img.copy()


def _mercator_y(lat: float) -> float:
    """WGS84 纬度 → Web Mercator 归一化行（0 = 北，1 = 南）。"""
    lat = max(-85.05112878, min(85.05112878, float(lat)))
    return 0.5 - math.log(
        math.tan(math.pi / 4.0 + math.radians(lat) / 2.0)
    ) / (2.0 * math.pi)


def _mercator_to_plate(img: QImage, extent: tuple, w: int, h: int) -> QImage | None:
    """把 Web Mercator 贴图在纬度方向重采样到等距经纬度网格。

    三维地形网格的 y 轴是线性纬度（不是 Web Mercator 米），直接拉伸瓦片会让
    中高纬度的地物和矢量/ DEM 错位；这里逐行做双线性重采样，x 方向保持线性。
    """
    if img is None or img.isNull() or w <= 0 or h <= 0:
        return None
    x0, y0, x1, y1 = (float(v) for v in extent)
    if x1 <= x0 or y1 <= y0:
        return None
    src = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    sw, sh = src.width(), src.height()
    if sw != w or sh <= 0:
        return None
    lat = y1 - (np.arange(h, dtype=np.float64) + 0.5) / h * (y1 - y0)
    my = np.array([_mercator_y(v) for v in lat], dtype=np.float64)
    top = _mercator_y(y1)
    bot = _mercator_y(y0)
    if bot <= top:
        return None
    rows = (my - top) / (bot - top) * sh - 0.5
    rows = np.clip(rows, 0.0, max(0.0, sh - 1.0))
    r0 = np.floor(rows).astype(np.intp)
    r1 = np.minimum(r0 + 1, sh - 1)
    frac = (rows - r0).astype(np.float32)[:, None, None]
    buf = src.constBits()
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(sh, src.bytesPerLine())
    arr = arr[:, :sw * 4].reshape(sh, sw, 4)
    dst = (arr[r0].astype(np.float32) * (1.0 - frac)
           + arr[r1].astype(np.float32) * frac).clip(0, 255)
    # 先落成连续 numpy 缓冲再交给 QImage。QImage 不接管内存，缓冲必须在
    # copy() 之前一直活着；直接把 tobytes() 临时对象塞给构造函数，构造函数
    # 返回后临时对象就被释放，copy 时可能读到已回收内存，贴图表现为花屏/空白。
    data = np.ascontiguousarray(np.rint(dst).astype(np.uint8))
    out = QImage(data.data, w, h, w * 4, QImage.Format_ARGB32_Premultiplied)
    return out.copy()


def render_online_drape(lay, extent, w: int, h: int) -> QImage | None:
    """在线图层 → 三维正射贴图：先出 Web Mercator 图，再重投影到经纬度网格。"""
    online = getattr(lay, "online", None)
    if not online:
        return None
    x0, y0, x1, y1 = (float(v) for v in extent)
    if x1 <= x0 or y1 <= y0:
        return None
    wx0 = max(0.0, min(1.0, (x0 + 180.0) / 360.0))
    wx1 = max(0.0, min(1.0, (x1 + 180.0) / 360.0))
    wy0 = max(0.0, min(1.0, _mercator_y(y1)))
    wy1 = max(0.0, min(1.0, _mercator_y(y0)))
    if wx1 <= wx0 or wy1 <= wy0:
        return None
    scale = w / (wx1 - wx0)
    hm = max(1, int(round((wy1 - wy0) * scale)))
    vp = RasterViewPort(extent=(x0, y0, x1, y1), width=w, height=hm,
                        scale=scale, tx=-wx0 * scale, ty=-wy0 * scale,
                        dpr=1.0, world=(wx0, wy0, wx1, wy1))
    try:
        img = _render_online_layer(lay, vp)
    except Exception:  # noqa: BLE001
        return None
    if img is None or img.isNull():
        return None
    return _mercator_to_plate(img, (x0, y0, x1, y1), w, h)


def _draw_online(p: QPainter, lay, extent, w: int, h: int) -> None:
    img = render_online_drape(lay, extent, w, h)
    if img is not None and not img.isNull():
        p.drawImage(0, 0, img)


def _overlap(a, b) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _draw_raster(p: QPainter, lay, extent, w: int, h: int) -> None:
    if getattr(lay, "online", None):
        return
    b = _layer_bounds(lay)
    if b is None or not _overlap(b, extent):
        return
    style = getattr(lay, "style", None) or {}
    info = getattr(lay, "info", None)
    bands_n = int(getattr(info, "bands", 1) or 1)
    mode = str(style.get("mode") or ("rgb" if bands_n >= 3 else "gray")).lower()
    if mode == "rgb" and bands_n >= 3:
        bands = [1, 2, 3]
    else:
        bands = [1]
    resampling = str(style.get("resampling") or "bilinear")
    got = read_window(lay, extent, w, h, bands=bands, resampling=resampling)
    if got is None:
        return
    arr, actual = got
    img = _raster_qimage(lay, arr)
    if img is None:
        return
    x0, y0, x1, y1 = extent
    ax0, ay0, ax1, ay1 = [float(v) for v in actual]
    if x1 <= x0 or y1 <= y0:
        return
    rect = QRectF((ax0 - x0) / (x1 - x0) * w,
                  (y1 - ay1) / (y1 - y0) * h,
                  (ax1 - ax0) / (x1 - x0) * w,
                  (ay1 - ay0) / (y1 - y0) * h)
    p.save()
    op = style.get("opacity", 1.0)
    p.setOpacity(1.0 if op is None else max(0.0, min(1.0, float(op))))
    p.drawImage(rect, img)
    p.restore()


def _iter_geoms(lay, extent, tol: float, deadline: float):
    """按视口产出图层几何（经纬度）。源文件走 provider 的 bbox 流式读取。"""
    provider = None
    try:
        provider = getattr(lay, "provider", None)
    except Exception:  # noqa: BLE001
        provider = None
    if provider is not None and hasattr(provider, "iter_bbox"):
        try:
            for batch in provider.iter_bbox(extent, simplify_tol=tol):
                if time.monotonic() > deadline:
                    return
                for g in batch:
                    yield g
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        gdf = lay.gdf
    except Exception:  # noqa: BLE001
        return
    try:
        geoms = gdf.geometry
    except Exception:  # noqa: BLE001
        return
    x0, y0, x1, y1 = extent
    for g in geoms:
        if time.monotonic() > deadline:
            return
        if g is None or g.is_empty:
            continue
        try:
            gb = g.bounds
        except Exception:  # noqa: BLE001
            continue
        if gb[2] < x0 or gb[0] > x1 or gb[3] < y0 or gb[1] > y1:
            continue
        try:
            yield g.simplify(tol, preserve_topology=False) if tol > 0 else g
        except Exception:  # noqa: BLE001
            yield g


def _pen(style: dict, scale: float, color_key: str, opacity_key: str):
    c = QColor(str(style.get(color_key) or "#2f6fed"))
    c.setAlphaF(max(0.0, min(1.0, float(style.get(opacity_key, 100)) / 100.0)))
    pen = QPen(c)
    pen.setCosmetic(True)
    pen.setWidthF(max(0.5, float(style.get("stroke_width", 1.0) or 1.0)) * scale)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


def _add_ring(path: QPainterPath, coords) -> None:
    first = True
    for x, y, *_ in coords:
        if first:
            path.moveTo(x, y)
            first = False
        else:
            path.lineTo(x, y)
    path.closeSubpath()


def _draw_vector(p: QPainter, lay, extent, w: int, h: int, deadline: float) -> None:
    geom_type = ""
    try:
        geom_type = str((lay.meta() or {}).get("geomType") or "")
    except Exception:  # noqa: BLE001
        geom_type = ""
    style = resolve_vector_style(getattr(lay, "op", "") or "",
                                 getattr(lay, "color", None) or "#2f6fed",
                                 getattr(lay, "style", None), geom_type)
    kind = geom_kind(geom_type)
    x0, y0, x1, y1 = extent
    if x1 <= x0 or y1 <= y0:
        return
    scale = max(w, h) / 1024.0
    sx = w / (x1 - x0)
    sy = -h / (y1 - y0)
    world = QTransform(sx, 0.0, 0.0, sy, -x0 * sx, y1 * -sy)
    tol = 0.8 * max(x1 - x0, y1 - y0) / max(w, h)
    pen = _pen(style, scale, "stroke_color", "stroke_opacity")
    fill_c = QColor(str(style.get("fill_color") or "#2f6fed"))
    fill_c.setAlphaF(max(0.0, min(1.0, float(style.get("fill_opacity", 14)) / 100.0)))
    brush = QBrush(fill_c)
    point_c = QColor(str(style.get("point_color") or style.get("fill_color") or "#2f6fed"))
    point_c.setAlphaF(max(0.0, min(1.0, float(style.get("stroke_opacity", 100)) / 100.0)))
    pr = max(1.0, float(style.get("point_size", 6.8) or 6.8) * scale * 0.5)

    p.save()
    qp_count = 0
    try:
        for g in _iter_geoms(lay, extent, tol, deadline):
            if g is None or g.is_empty:
                continue
            gkind = geom_kind(g.geom_type)
            if gkind == "point":
                # 点按设备像素画，不受世界变换的缩放影响
                p.save()
                p.resetTransform()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(point_c))
                geoms = (list(g.geoms)
                         if hasattr(g, "geoms")
                         and g.geom_type.startswith("Multi") else [g])
                for pt in geoms:
                    if pt is None or pt.is_empty:
                        continue
                    px = (pt.x - x0) / (x1 - x0) * w
                    py = (y1 - pt.y) / (y1 - y0) * h
                    p.drawEllipse(QRectF(px - pr, py - pr, pr * 2, pr * 2))
                p.restore()
                qp_count += 1
                continue
            p.save()
            p.setTransform(world)
            if gkind == "line":
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(pen)
                path = QPainterPath()
                parts = list(g.geoms) if hasattr(g, "geoms") else [g]
                for part in parts:
                    if part is None or part.is_empty:
                        continue
                    coords = part.coords
                    first = True
                    for x, y, *_ in coords:
                        if first:
                            path.moveTo(x, y)
                            first = False
                        else:
                            path.lineTo(x, y)
                p.drawPath(path)
            else:
                path = QPainterPath()
                path.setFillRule(Qt.FillRule.OddEvenFill)
                parts = list(g.geoms) if hasattr(g, "geoms") else [g]
                for part in parts:
                    if part is None or part.is_empty:
                        continue
                    _add_ring(path, part.exterior.coords)
                    for ring in part.interiors:
                        _add_ring(path, ring.coords)
                p.setBrush(brush)
                p.setPen(pen if pen.color().alpha() > 0 else Qt.PenStyle.NoPen)
                p.drawPath(path)
            p.restore()
            qp_count += 1
    finally:
        p.restore()


# --------------------------------------------------------------------------- 构图
def render_drape(layers, extent: tuple, long_side: int = DEFAULT_DRAPE_SIZE,
                 exclude_id: str | None = None,
                 budget: float = DEFAULT_VECTOR_BUDGET,
                 size: tuple[int, int] | None = None) -> tuple[QImage, tuple[int, int]]:
    """把可见图层按顺序画成正射贴图（透明底）。返回 (图, (宽, 高))。

    `size` 用于需要严格 2:1 等距经纬度的全球球体贴图；不给时按局部米制比例算。
    """
    if size is not None:
        w, h = max(1, int(size[0])), max(1, int(size[1]))
    else:
        w, h = drape_size(extent, long_side)
    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    if not layers:
        return img, (w, h)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, False)
    started = None
    try:
        for lay in layers:
            if exclude_id and str(getattr(lay, "id", "")) == str(exclude_id):
                continue
            # 在线底图不占矢量/本地栅格的预算：默认天地图地形可能要先联网取瓦片，
            # 但这不能把本地矢量层挤出贴图。
            if getattr(lay, "online", None):
                try:
                    _draw_online(p, lay, extent, w, h)
                except Exception:  # noqa: BLE001
                    pass
                continue
            if started is None:
                started = time.monotonic()
            left = budget - (time.monotonic() - started)
            if left <= 0:
                continue
            try:
                if getattr(lay, "is_raster", False):
                    _draw_raster(p, lay, extent, w, h)
                else:
                    _draw_vector(p, lay, extent, w, h, time.monotonic() + left)
            except Exception:  # noqa: BLE001  单层失败不能把整张贴图弄没
                continue
    finally:
        p.end()
    return img, (w, h)


# --------------------------------------------------------------------------- 场景
@dataclass
class SceneModel:
    """一次三维重建的全部产物。渲染层只认这个对象。"""

    extent: tuple
    terrain: Terrain
    drape: QImage | None
    drape_size: tuple[int, int]
    dem_layer_id: str
    dem_name: str
    visible_ids: tuple[str, ...]
    title: str = ""
    #: 非 None 时画全球球体；`local_patch` 为 True 时是「球体底图 + 局部地形」。
    globe: Globe | None = None
    #: 球体底图（仅在线图层）的全球贴图；纯球体模式可复用 `drape`。
    globe_drape: QImage | None = None
    #: 是否有局部地形/本地要素（局部模式或球体上的局部高清贴图）。
    local_patch: bool = False

    @property
    def has_drape(self) -> bool:
        return self.drape is not None and not self.drape.isNull()


def build_scene(layers, visible: dict | None = None,
                fallback_extent: tuple | None = None,
                terrain_grid: int = DEFAULT_TERRAIN_GRID,
                drape_long_side: int = DEFAULT_DRAPE_SIZE,
                vector_budget: float = DEFAULT_VECTOR_BUDGET,
                include_online: bool = True) -> SceneModel | None:
    """根据可见图层构建三维场景。

    · 有 DEM：局部地形起伏 + 其余可见图层作为贴图；如果还有在线底图，则
      把这块局部地形贴到地球球面上，成「全球底图 + 局部高清贴图」；
    · 没有 DEM 且可见图层只有在线底图：渲染可旋转的全球球体；
    · 没有 DEM 但有本地矢量/栅格：同样把局部高清贴图贴到在线底图球面上；
      没有在线底图时退回局部平地；
    · 什么都没有：空球体或 None。

    `include_online=False` 时先跳过在线底图（包括全球底图和局部在线底图），
    用于主程序的两阶段构建：先把本地地形/矢量显示出来，在线底图在后台
    第二阶段补上，避免等天地图瓦片时三维视图一直空着。
    """
    visible = dict(visible or {})
    vis = [l for l in (layers or []) if visible.get(getattr(l, "id", ""), True)]
    online_layers = [l for l in vis if getattr(l, "online", None)]
    if not include_online:
        vis = [l for l in vis if not getattr(l, "online", None)]
    dem = pick_dem_layer(vis)
    local_layers = [l for l in vis if not getattr(l, "online", None)]
    pure_globe = dem is None and not local_layers
    extent = None
    if dem is not None:
        extent = _layer_bounds(dem)
    if extent is None and fallback_extent is not None:
        fb = tuple(float(v) for v in fallback_extent)
        if len(fb) == 4 and fb[2] > fb[0] and fb[3] > fb[1]:
            extent = fb
    if extent is None:
        extent = _union_bounds(vis)
    if extent is None:
        return None
    x0, y0, x1, y1 = extent
    if not all(math.isfinite(v) for v in extent) or x1 <= x0 or y1 <= y0:
        return None

    terrain = build_terrain(dem, extent, terrain_grid) if dem is not None else None
    if terrain is None:
        terrain = _flat_terrain(extent, max(16, min(128, int(terrain_grid))))
        dem = None
    globe = None
    globe_drape = None
    local_patch = not pure_globe
    gw = min(1280, max(512, int(drape_long_side) * 2))
    gh = max(256, gw // 2)
    if pure_globe:
        globe = Globe(radius=DEFAULT_GLOBE_RADIUS)
        # 球面贴图严格 2:1（等距经纬度）。全球视图只需要 z=2 的 16 张瓦片；
        # 再往上取 64 张既慢又容易被天地图限速。1280×640 的贴图在 1080p
        # 的球体上已经够用，且严格保持 2:1。
        if not include_online:
            drape, ds = None, (0, 0)
            globe_drape = None
        else:
            try:
                drape, ds = render_drape(vis, (-180.0, -90.0, 180.0, 90.0),
                                         long_side=gw, exclude_id=None,
                                         budget=vector_budget, size=(gw, gh))
            except Exception:  # noqa: BLE001
                drape, ds = None, (0, 0)
            globe_drape = drape
    else:
        try:
            drape, ds = render_drape(vis, terrain.extent, drape_long_side,
                                     exclude_id=getattr(dem, "id", None) if dem else None,
                                     budget=vector_budget)
        except Exception:  # noqa: BLE001
            drape, ds = None, (0, 0)
        if online_layers:
            globe = Globe(radius=DEFAULT_GLOBE_RADIUS)
            if include_online:
                try:
                    globe_drape, _ = render_drape(
                        online_layers, (-180.0, -90.0, 180.0, 90.0),
                        long_side=gw, exclude_id=None,
                        budget=vector_budget, size=(gw, gh))
                except Exception:  # noqa: BLE001
                    globe_drape = None
    if drape is not None and drape.isNull():
        drape = None
    if globe_drape is not None and globe_drape.isNull():
        globe_drape = None
    title = str(getattr(dem, "name", "") or "") if dem is not None else ""
    return SceneModel(
        extent=terrain.extent,
        terrain=terrain,
        drape=drape,
        drape_size=ds,
        dem_layer_id=str(getattr(dem, "id", "") or ""),
        dem_name=title,
        visible_ids=tuple(str(getattr(l, "id", "")) for l in vis),
        title=title,
        globe=globe,
        globe_drape=globe_drape,
        local_patch=local_patch,
    )
