"""矢量数据操作引擎：所有空间运算的真实实现（GeoPandas / Shapely / PyProj）。

设计约定（对应 GIS 生产规范）：
1. 原始数据只读 —— 任何算子都不修改入参图层，一律产出新图层；
2. CRS 强制校验 —— 距离/面积类算子自动投影到 CGCS2000 3 度带（中国境内）；
3. 几何有效性自动修复 —— 拓扑错误在入口处修复并计入报告；
4. 每一步都返回可追溯的执行报告（要素数变化、告警、耗时）。
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable

import numpy as np
import shapely
from shapely import make_valid
from shapely.geometry import Polygon, Point, box

from ._lazy import lazy_module
pd = lazy_module("pandas")
gpd = lazy_module("geopandas")
pyproj = lazy_module("pyproj")

ROOT = Path(__file__).resolve().parent.parent

# 图层配色：印刷感的低饱和一套，和暖白底界面相处不打架，同时保持可分辨。
# 第一色是界面强调色（陶土橙），新建图层会顺着往下取。
PALETTE = [
    "#c96442", "#4a6fa5", "#5b8c5a", "#a9762b", "#7b5ea7",
    "#3f7d8c", "#b04a5a", "#6b7a4f", "#8a6a4f", "#5a6b7d",
]

#: 「背景类」算子：结果是给原图层做背景/参照的（缓冲区、融合、网格、合并、
#: 凸包、泰森多边形），默认垫在图层栈最底下，免得一大块面把原图层盖住。
#: 注意这只决定**新建时插在哪**；之后用户在图层面板里拖拽可以随意调整，
#: 渲染顺序始终等于面板顺序（见 `Store.reorder`）。
BACK_OPS = {"buffer", "dissolve", "grid", "merge", "convex_hull", "voronoi"}

UNIT_TO_M = {"m": 1.0, "米": 1.0, "km": 1000.0, "公里": 1000.0, "千米": 1000.0,
             "cm": 0.01, "厘米": 0.01, "mm": 0.001, "毫米": 0.001,
             "ha": 10000.0, "公顷": 10000.0, "ft": 0.3048, "英尺": 0.3048}


# --------------------------------------------------------------------------- 图层
@dataclass(init=False)
class Layer:
    """一个图层。

    `gdf` 是懒加载属性：大图层可以只把 GeoPackage/Parquet 缓存在磁盘上，
    内存里只留元信息。UI 的 `meta()` 用缓存，不会因为图层被换出而重新读盘。
    """
    id: str
    name: str
    color: str
    source: str
    parent: str
    op: str
    created_at: float
    _gdf: Any = field(default=None, repr=False)
    cache_path: str | None = field(default=None, repr=False)
    #: 源文件路径 / 源文件内的图层名。有它们就说明这个图层可以走 provider：
    #: 元信息不读全量，渲染时按 bbox 从源文件取窗口。
    source_path: str | None = field(default=None, repr=False)
    source_layer: str | None = field(default=None, repr=False)
    #: 数据库图层（PostGIS 表）：{conn, schema, table, geom_column, srid, ...}。
    #: 有它就说明这一层的数据不在本地文件里，而是渲染时按视野向库里查。
    db_spec: dict | None = field(default=None, repr=False)
    _provider: Any = field(default=None, repr=False, compare=False)
    _invalid: int | None = field(default=None, repr=False)
    _meta: dict | None = field(default=None, repr=False, compare=False)
    _wgs_bounds: tuple[float, float, float, float] | None = field(default=None, repr=False, compare=False)
    _last_used: float = field(default_factory=time.time, repr=False, compare=False)

    def __init__(self, id: str, name: str, gdf=None, color: str = "#2f6fed",
                 source: str = "", parent: str = "", op: str = "",
                 created_at: float | None = None, _gdf=None, cache_path: str | None = None,
                 source_path: str | None = None, source_layer: str | None = None,
                 _provider=None, style: dict | None = None,
                 db_spec: dict | None = None, geom_hint: str = ""):
        self.id = id
        self.name = name
        self._gdf = _gdf if _gdf is not None else gdf
        self.color = color
        #: 空图层没有要素，`geom_type` 推不出面/线/点；创建时记下目标类型，
        #: 让「新建空面图层」在图层树和图例里仍然显示为面。
        self.geom_hint = str(geom_hint or "").replace("Multi", "")
        #: 渲染样式（见 `app.layer_style`）：空 dict = 全用默认值，
        #: 所以老会话/老图层恢复出来和改造前完全一致。
        self.style: dict = dict(style or {})
        self.source = source
        self.parent = parent
        self.op = op
        self.created_at = created_at if created_at is not None else time.time()
        self.cache_path = cache_path
        self.source_path = source_path
        self.source_layer = source_layer
        self.db_spec = dict(db_spec) if db_spec else None
        self._provider = _provider
        self._invalid = None
        self._meta = None
        self._wgs_bounds = None
        self._last_used = time.time()

    @property
    def provider(self):
        """数据源 provider（本地文件 / 数据库）；打不开时返回 None。

        `_gdf is None` 很关键：用户已经显式把数据读进内存（算子结果、
        编辑中的图层）时仍用内存数据，不能被旧缓存覆盖。

        `db_spec` 存在时造的是 `PostGISProvider`：不读本地文件，渲染时按
        视野向库里查（库连不上就返回 None，图层凉但不崩）。
        """
        if self._provider is None and self._gdf is None:
            if self.db_spec:
                try:
                    from .db_provider import provider_for
                    self._provider = provider_for(self.db_spec)
                except Exception:
                    self._provider = None
            else:
                path = self.source_path or self.cache_path
                if path:
                    try:
                        from .vector_provider import VectorProvider
                        layer = self.source_layer if self.source_path else None
                        self._provider = VectorProvider(path, layer=layer)
                    except Exception:
                        self._provider = None
        return self._provider

    @property
    def gdf(self):
        if self._gdf is None:
            if self.cache_path and Path(self.cache_path).exists():
                path = Path(self.cache_path)
                if path.suffix.lower() == ".parquet":
                    self._gdf = gpd.read_parquet(path)
                else:
                    self._gdf = gpd.read_file(path)
            else:
                p = self.provider
                if p is None:
                    raise ValueError(f"图层「{self.name}」的数据已被释放，且没有可用的源文件或磁盘缓存。")
                self._gdf = p.read_all()
        self._last_used = time.time()
        return self._gdf

    def attrs_frame(self):
        """属性表用的非几何表，不触发 `Layer.gdf` 的全量几何加载。

        provider 图层只读非几何列；内存里已有 gdf 的图层才从这个 gdf 切一份
        属性列。对应 QGIS 里 `QgsVectorDataProvider` 直接读字段、不取几何的路径。
        """
        if self._gdf is not None:
            gdf = self._gdf
            return gdf.drop(columns=[gdf.geometry.name]).reset_index(drop=True)
        p = self.provider
        if p is not None and hasattr(p, "attrs_frame"):
            return p.attrs_frame()
        gdf = self.gdf
        return gdf.drop(columns=[gdf.geometry.name]).reset_index(drop=True)

    @gdf.setter
    def gdf(self, value) -> None:
        self._gdf = value
        self.cache_path = None
        # 内存数据已替换：源文件路径不再代表这份数据
        self.source_path = None
        self.source_layer = None
        self._provider = None
        self._wgs_bounds = None
        self._meta = None
        self._invalid = None
        self._last_used = time.time()

    def invalid_count(self) -> int | None:
        """无效几何数量：只算一次并缓存，超大图层跳过（逐个校验太慢）。"""
        if self._invalid is None:
            if len(self.gdf) > 20000:
                self._invalid = -1
            else:
                try:
                    import shapely
                    # 向量化校验：geopandas 的 .is_valid 逐个调用 shapely.is_valid，
                    # 复杂多边形上万个就要几百毫秒；直接用 shapely 的数组接口快得多
                    arr = self.gdf.geometry.values
                    self._invalid = int((~shapely.is_valid(arr)).sum())
                except Exception:
                    self._invalid = 0
        return None if self._invalid < 0 else self._invalid

    @property
    def geom_type(self) -> str:
        p = self.provider
        if p is not None and self._gdf is None:
            return str(p.geom_type or "Unknown").replace("Multi", "")
        if len(self.gdf) == 0:
            return self.geom_hint or "Empty"
        types = {str(t).replace("Multi", "") for t in self.gdf.geom_type.dropna().unique()}
        return "/".join(sorted(types)) or (self.geom_hint or "Empty")

    @property
    def wgs_bounds(self) -> tuple[float, float, float, float] | None:
        """源文件范围（WGS84）；source provider 不读全量就能拿到。"""
        if self._wgs_bounds is None:
            p = self.provider
            if p is not None:
                self._wgs_bounds = p.wgs_bounds
        return self._wgs_bounds

    def meta(self, with_invalid: bool = False) -> dict:
        """图层元信息（结果缓存，几何不变量只算一次）。

        缓存是磁盘换出的前提：换出后 UI 仍然能拿到 count/bounds/fields，
        不需要把数据重新读回内存。source provider 图层直接从文件头生成，
        也不会因为打开图层面板而触发全量读取。
        """
        if self._meta is None:
            p = self.provider if self._gdf is None else None
            if p is not None:
                pm = p.meta()
                self._meta = {
                    "id": self.id,
                    "name": self.name,
                    "color": self.color,
                    "count": int(pm.get("count") or 0),
                    "geomType": str(pm.get("geomType") or "Unknown").replace("Multi", ""),
                    "crs": pm.get("crs") or "未定义",
                    "crsName": pm.get("crsName") or "未定义",
                    "bounds": [float(x) for x in (pm.get("bounds") or [])],
                    "fields": list(pm.get("fields") or []),
                    "source": self.source,
                    "parent": self.parent,
                    "op": self.op,
                }
            else:
                b = self.gdf.total_bounds if len(self.gdf) else [0, 0, 0, 0]
                crs = self.gdf.crs
                self._meta = {
                    "id": self.id,
                    "name": self.name,
                    "color": self.color,
                    "count": int(len(self.gdf)),
                    "geomType": self.geom_type,
                    "crs": f"EPSG:{crs.to_epsg()}" if crs is not None and crs.to_epsg() else (crs.name if crs is not None else "未定义"),
                    "crsName": crs.name if crs is not None else "未定义",
                    "bounds": [float(x) for x in b],
                    "fields": [str(c) for c in self.gdf.columns if c != self.gdf.geometry.name],
                    "source": self.source,
                    "parent": self.parent,
                    "op": self.op,
                }
        d = dict(self._meta)
        if with_invalid:
            d["invalid"] = self.invalid_count() if d.get("count") else 0
        else:
            d["invalid"] = None
        return d


class Store:
    """图层仓库（单机单会话），支持按内存预算把大图层换出到磁盘。"""

    def __init__(self, cache_dir: str | Path | None = None,
                 memory_budget_mb: int | None = None) -> None:
        self.layers: dict[str, Layer] = {}
        self._n = 0
        #: 地图高亮：图层 id → (要素序号列表, 颜色)
        #: 只存序号不存几何 —— 渲染时按序号去图层里取。
        self.highlights: dict[str, tuple[list[int], str]] = {}
        #: 地名定位的临时标记（不是图层）：{lng, lat, name, label, ...}
        self.locate: dict | None = None
        self.locate_seq = 0
        #: 就地修改账本：算子把结果写回原图层时在这里留一条旧数据，
        #: 界面取走后推一条撤销记录（`_inplace()` 写入，`take_edit_log()` 取走）。
        self.edit_log: list[dict] = []
        env_dir = os.environ.get("GIS_AGENT_CACHE_DIR")
        self.cache_dir = Path(cache_dir or env_dir or (ROOT / "data" / "cache"))
        self.memory_budget_mb = float(memory_budget_mb if memory_budget_mb is not None
                                      else os.environ.get("GIS_AGENT_MEMORY_MB", "2048"))
        self.cache_min_features = int(os.environ.get("GIS_AGENT_CACHE_MIN_FEATURES", "20000"))
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            # 清掉一周前的孤儿缓存（上次异常退出可能留下）
            cutoff = time.time() - 7 * 86400
            for p in self.cache_dir.glob("L*.*"):
                try:
                    if p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
                except Exception:
                    pass
        except Exception:
            self.cache_dir = None  # type: ignore[assignment]

    def add(self, gdf: gpd.GeoDataFrame, name: str, **kw) -> Layer:
        lid = "L" + uuid.uuid4().hex[:8]
        color = PALETTE[self._n % len(PALETTE)]
        self._n += 1
        # 图层名去重：同名结果自动加序号，避免图层面板出现多个"地块_融合"
        existing = {l.name for l in self.layers.values()}
        if name in existing:
            base, k = name, 2
            while f"{base}_{k}" in existing:
                k += 1
            name = f"{base}_{k}"
        lay = Layer(id=lid, name=name, gdf=gdf, color=kw.pop("color", color), **kw)
        self.layers[lid] = lay
        if lay.op in BACK_OPS:
            # 背景类算子垫底：字典顺序 = 渲染顺序（第一个最先画、压在最下面）。
            # 但在线底图要一直垫在背景算子下面；否则新算子会跑到全球底图
            # 底下，整层被底图盖住。
            order = [k for k in self.layers if k != lid]
            at = 0
            while at < len(order) and getattr(self.layers[order[at]],
                                                "online", None):
                at += 1
            order.insert(at, lid)
            self.reorder(order)
        # 先把 meta 算好：换出后 UI 仍然只读缓存，不会重新读盘
        try:
            lay.meta()
        except Exception:
            pass
        self._trim_memory(keep={lid})
        return lay

    def add_source(self, path: str | Path, name: str, layer: str | None = None,
                   **kw) -> Layer:
        """登记一个源文件图层，不把要素读进内存。

        与 `add()` 的区别只有数据来源：`gdf` 等到算子/导出/拾取真正需要时
        才懒加载；渲染走 provider 的 bbox 读取。元信息来自文件头，
        所以打开大 Shapefile 不再先花几秒解析全量要素。
        """
        from .vector_provider import VECTOR_PROVIDER_EXTS, VectorProvider
        path = Path(path).resolve()
        if path.suffix.lower() not in VECTOR_PROVIDER_EXTS:
            raise ValueError(f"{path.name} 不是 provider 支持的格式。")
        p = VectorProvider(path, layer=layer)
        if p.count <= 0:
            raise ValueError(f"{path.name} 没有要素。")
        lid = "L" + uuid.uuid4().hex[:8]
        color = PALETTE[self._n % len(PALETTE)]
        self._n += 1
        existing = {l.name for l in self.layers.values()}
        if name in existing:
            base, k = name, 2
            while f"{base}_{k}" in existing:
                k += 1
            name = f"{base}_{k}"
        lay = Layer(
            id=lid, name=name, gdf=None,
            color=kw.pop("color", color),
            source_path=str(Path(path)),
            source_layer=p.layer,
            _provider=p,
            **kw,
        )
        self.layers[lid] = lay
        try:
            lay.meta()
        except Exception:
            pass
        return lay

    def add_db_source(self, spec: dict, name: str, **kw) -> Layer:
        """登记一个数据库图层：只记「连接 + schema.表」，数据按视野现查。

        和 `add_source()` 的区别只有数据来源：那边是本地文件（元信息读文件头），
        这边连元信息都是加图层前探测好的（范围/字段/行数估计），
        所以双击一张 500 万行的表也是「立刻就出现在图层面板里」，
        真正的数据要等地图画到它、并且按当前视野去查时才动。
        """
        from .db_provider import PostGISProvider

        lid = "D" + uuid.uuid4().hex[:8]
        color = PALETTE[self._n % len(PALETTE)]
        self._n += 1
        existing = {l.name for l in self.layers.values()}
        if name in existing:
            base, k = name, 2
            while f"{base}_{k}" in existing:
                k += 1
            name = f"{base}_{k}"
        spec = dict(spec or {})
        spec["layer_name"] = name
        lay = Layer(id=lid, name=name, gdf=None,
                    color=kw.pop("color", color), db_spec=spec,
                    _provider=PostGISProvider(spec), **kw)
        self.layers[lid] = lay
        try:
            lay.meta()
        except Exception:
            pass
        return lay

    def add_raster(self, info, name: str, **kw):
        """加入一个栅格图层。

        栅格不走 `add()`：那条路径要 GeoDataFrame。这里只登记元信息，
        像素等到渲染时才按视口读取（QGIS 的 provider 也是这个思路）。
        """
        from .raster import RasterLayer
        lid = "R" + uuid.uuid4().hex[:8]
        color = PALETTE[self._n % len(PALETTE)]
        self._n += 1
        existing = {l.name for l in self.layers.values()}
        if name in existing:
            base, k = name, 2
            while f"{base}_{k}" in existing:
                k += 1
            name = f"{base}_{k}"
        lay = RasterLayer(id=lid, name=name, info=info, color=kw.pop("color", color), **kw)
        self.layers[lid] = lay
        return lay

    def reorder(self, layer_ids: list[str]) -> None:
        """按给定顺序重排图层：**自下而上**，最后一项压在最上面。

        图层面板从上到下就是「压在上面的 → 压在下面的」，面板把列表反过来
        显示，所以面板拖拽只要把顺序倒过来交给这里即可。没提到的图层按原
        相对顺序排到最后，未知 id 直接忽略 —— 宁可顺序不完美，也不丢图层。
        """
        known = [lid for lid in layer_ids if lid in self.layers]
        seen = set(known)
        rest = [lid for lid in self.layers if lid not in seen]
        order = known + rest
        if order == list(self.layers):
            return
        ordered = {lid: self.layers[lid] for lid in order}
        # 原地改字典：别的地方可能还持有 `store.layers` 的引用
        self.layers.clear()
        self.layers.update(ordered)

    # ------------------------------------------------------------------ 高亮
    def set_highlight(self, layer_id: str, indices: list[int],
                      color: str = "#d97757") -> None:
        """记下要在地图上高亮的要素序号。"""
        self.highlights[layer_id] = ([int(i) for i in indices], color or "#d97757")

    def clear_highlight(self, layer_id: str | None = None) -> None:
        """清掉高亮；不给 layer_id 就全清。"""
        if layer_id is None:
            self.highlights.clear()
        else:
            self.highlights.pop(layer_id, None)

    def get_highlight(self, layer_id: str) -> tuple[list[int], str]:
        """取某图层的高亮：(要素序号列表, 颜色)。没有就是空。"""
        return self.highlights.get(layer_id, ([], "#d97757"))

    # ---- 地名定位：一个临时标记，不是图层，不进图层面板
    def set_locate(self, info: dict | None) -> None:
        """记下「定位到哪儿」：{lng, lat, name, label, adcode, level, span}。

        定位只改视图和标记，不产生图层 —— 图层面板里不会多出一条
        「地名_某某」。`seq` 每次 +1，界面靠它判断「这次运行有新定位」，
        免得每轮都强制把视图挪走。
        """
        self.locate = dict(info) if info else None
        self.locate_seq = int(getattr(self, "locate_seq", 0)) + (1 if info else 0)

    def clear_locate(self) -> None:
        """去掉定位标记。"""
        self.locate = None
        self.locate_seq = int(getattr(self, "locate_seq", 0)) + 1

    def _memory_mb(self, deep: bool = True) -> float:
        total = 0
        for lay in self.layers.values():
            if lay._gdf is not None:
                try:
                    total += int(lay._gdf.memory_usage(deep=deep).sum())
                except Exception:
                    pass
        return total / 1e6

    @staticmethod
    def _write_bounds_sidecar(lay: Layer, path) -> None:
        """缓存旁车记录 WGS84 范围，恢复时不必为判断视野扫整层几何。"""
        try:
            gdf = getattr(lay, "_gdf", None)
            if gdf is None or len(gdf) == 0:
                return
            b = [float(v) for v in gdf.total_bounds]
            crs = getattr(gdf, "crs", None)
            if crs is not None and crs.to_epsg() != 4326:
                t = pyproj.Transformer.from_crs(crs, 4326, always_xy=True)
                b = [float(v) for v in t.transform_bounds(*b, densify_pts=21)]
            p = Path(str(path) + ".bounds.json")
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps({"wgs_bounds": b}), encoding="utf-8")
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            pass

    def cache_layer(self, lay: Layer, release: bool = False) -> str | None:
        """把矢量图层写到共享缓存目录（不按会话复制）。

        `_spill()` 只处理超过阈值的大图层并释放内存；会话恢复需要**所有**
        矢量图层都能从磁盘重建，所以这里提供强制缓存入口。返回值是缓存路径，
        写失败返回 None。栅格不在这里缓存（它本身就有源文件路径）。
        """
        if getattr(lay, "is_raster", False) or getattr(lay, "_gdf", None) is None:
            return getattr(lay, "cache_path", None)
        if lay.cache_path and Path(lay.cache_path).exists():
            return lay.cache_path
        if self.cache_dir is None:
            return None
        try:
            import importlib.util
            use_parquet = importlib.util.find_spec("pyarrow") is not None
        except Exception:
            use_parquet = False
        path = Path(self.cache_dir) / (f"{lay.id}.parquet" if use_parquet else f"{lay.id}.gpkg")
        try:
            if use_parquet:
                tmp = path.with_suffix(".tmp.parquet")
                lay.gdf.to_parquet(tmp, index=False, row_group_size=512)
            else:
                tmp = path.with_suffix(".tmp.gpkg")
                lay.gdf.to_file(tmp, driver="GPKG", layer="layer")
            os.replace(tmp, path)
            self._write_bounds_sidecar(lay, path)
            lay.cache_path = str(path)
            if release:
                lay._gdf = None
            return lay.cache_path
        except Exception:
            return None

    def _spill(self, lay: Layer) -> bool:
        """把图层写到磁盘并释放内存；失败时保持原样，不影响本次运算。"""
        if self.cache_dir is None or len(lay.gdf) < self.cache_min_features:
            return False
        # 有 pyarrow 就用 GeoParquet，否则退回 GPKG（两者都能被 Layer.gdf 懒加载）
        try:
            import importlib.util
            use_parquet = importlib.util.find_spec("pyarrow") is not None
        except Exception:
            use_parquet = False
        path = Path(self.cache_dir) / (f"{lay.id}.parquet" if use_parquet else f"{lay.id}.gpkg")
        try:
            if use_parquet:
                tmp = path.with_suffix(".tmp.parquet")
                lay.gdf.to_parquet(tmp, index=False, row_group_size=512)
            else:
                tmp = path.with_suffix(".tmp.gpkg")
                lay.gdf.to_file(tmp, driver="GPKG", layer="layer")
            os.replace(tmp, path)
            self._write_bounds_sidecar(lay, path)
            lay.cache_path = str(path)
            lay._gdf = None
            return True
        except Exception:
            return False

    def _trim_memory(self, keep: set[str] | None = None) -> None:
        if self.memory_budget_mb <= 0 or len(self.layers) <= 1:
            return
        keep = keep or set()
        if self._memory_mb() <= self.memory_budget_mb:
            return
        # LRU：最近被 gdf 属性访问过的排在后面；不动刚产出的图层
        candidates = sorted(
            (l for l in self.layers.values() if l.id not in keep and l._gdf is not None),
            key=lambda l: l._last_used)
        for lay in candidates:
            if self._memory_mb() <= self.memory_budget_mb:
                break
            self._spill(lay)

    def remove(self, lid: str) -> None:
        lay = self.layers.pop(lid, None)
        if lay is not None and lay.cache_path:
            try:
                Path(lay.cache_path).unlink(missing_ok=True)
            except Exception:
                pass
        self._trim_memory()

    def clear(self, preserve_cache: bool = False) -> None:
        for lay in list(self.layers.values()):
            if lay.cache_path and not preserve_cache:
                try:
                    Path(lay.cache_path).unlink(missing_ok=True)
                except Exception:
                    pass
        self.layers.clear()
        self._n = 0

    def cache_stats(self) -> dict:
        vec = [l for l in self.layers.values() if not getattr(l, "is_raster", False)]
        return {"layers": len(self.layers),
                "memory_mb": round(self._memory_mb(deep=False), 1),
                "budget_mb": self.memory_budget_mb,
                "spilled": sum(1 for l in vec if l._gdf is None)}

    def take_edit_log(self) -> list[dict]:
        """取走就地修改记录（界面拿去推撤销），取完清空。"""
        out = self.edit_log
        self.edit_log = []
        return out

    def get(self, ref: str | None) -> Layer | None:
        if not ref:
            if len(self.layers) == 1:
                return next(iter(self.layers.values()))
            return None
        if ref in self.layers:
            return self.layers[ref]
        low = str(ref).lower().strip()
        for lay in self.layers.values():
            if lay.name.lower() == low:
                return lay
        cands = [l for l in self.layers.values() if low in l.name.lower() or l.name.lower() in low]
        if cands:
            return max(cands, key=lambda l: len(l.name))
        return None

    def resolve(self, ref: str | None) -> Layer:
        lay = self.get(ref)
        if lay is None:
            names = "、".join(l.name for l in self.layers.values()) or "（空）"
            raise ValueError(f"找不到图层「{ref}」，当前可用图层：{names}")
        return lay


def _inplace(store: Store, lay: Layer, out: gpd.GeoDataFrame,
             msg: str, warns=None, data: dict | None = None) -> Result:
    """把算子结果**就地写回原图层**，不新建图层（可撤销）。

    原始数据依然只读：改的是内存里这份工作副本，`Layer.gdf` 的 setter 顺手
    清掉 `source_path` / `cache_path`，磁盘上的源文件一个字节都不动；要恢复
    有撤销栈（旧数据先记进 `store.edit_log`）。

    这就是「修好了 / 加了个字段 / 换了坐标系」和「派生出一个新数据集」的区别：
    前者要素还是那批要素，没必要在图层面板里再复制一份 `_修复` `_计算`。
    """
    old = lay.gdf
    lay.gdf = out
    store.edit_log.append({"id": lay.id, "name": lay.name, "old": old, "new": out})
    if len(store.edit_log) > 20:
        store.edit_log.pop(0)
    return Result(True, msg, lay, list(warns or []), dict(data or {}))


# --------------------------------------------------------------------------- 工具函数
def _ensure_crs(gdf: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, list[str]]:
    """缺 CRS 时做一次安全检查，再按 4326 处理。

    这里不再无条件 `set_crs(4326)`：Shapefile 缺 .prj 很常见，如果坐标其实是
    投影米制（例如 500000, 3300000），按经纬度算面积/距离会得到完全错误的结果。
    坐标明显超出经纬度范围时直接拒绝，让用户去指定 CRS，而不是静默算错。
    """
    warns = []
    if gdf.crs is None:
        b = gdf.total_bounds if len(gdf) else [0, 0, 0, 0]
        if len(gdf) and not (-180 <= b[0] <= 180 and -180 <= b[2] <= 180
                             and -90 <= b[1] <= 90 and -90 <= b[3] <= 90):
            raise ValueError(
                "数据缺少坐标系定义，且坐标超出经纬度范围（可能是投影坐标）。"
                "请先在导入时指定正确 CRS，再做距离/面积运算，避免算错。")
        warns.append("数据无坐标系信息，按 WGS84 (EPSG:4326) 处理，请核实。")
        gdf = gdf.set_crs(4326)
    return gdf, warns


def _fix_geom(gdf: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, int]:
    try:
        bad = ~gdf.geometry.is_valid
    except Exception:
        return gdf, 0
    n = int(bad.sum())
    if n:
        gdf = gdf.copy()
        gdf.loc[bad, gdf.geometry.name] = gdf.loc[bad, gdf.geometry.name].apply(make_valid)
    return gdf, n


def prepare_layer(gdf: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, list[str]]:
    """所有算子入口统一做的准备：CRS 校验 + 无效几何修复 + 空几何清理。"""
    g, warns = _ensure_crs(gdf)
    g, n = _fix_geom(g)
    if n:
        warns.append(f"已修复 {n} 个无效几何。")
    try:
        empty = int(g.geometry.isna().sum() + g.geometry.is_empty.sum())
        if empty:
            g = g[~(g.geometry.isna() | g.geometry.is_empty)]
            warns.append(f"已清理 {empty} 个空几何。")
    except Exception:
        pass
    return g, warns


def _lonlat_bounds(gdf: gpd.GeoDataFrame) -> tuple[float, float, float, float]:
    """只转 4 个角点求经纬度包围盒，避免每次距离/面积都 to_crs 整个图层。"""
    if not len(gdf):
        return -180.0, -90.0, 180.0, 90.0
    b = gdf.total_bounds
    crs = gdf.crs
    try:
        if crs is None:
            return float(b[0]), float(b[1]), float(b[2]), float(b[3])
        if crs.is_geographic and crs.to_epsg() in (4326, 4490):
            return float(b[0]), float(b[1]), float(b[2]), float(b[3])
        t = pyproj.Transformer.from_crs(crs, 4326, always_xy=True)
        xs, ys = t.transform([b[0], b[2], b[0], b[2]], [b[1], b[1], b[3], b[3]])
        return min(xs), min(ys), max(xs), max(ys)
    except Exception:
        bb = gdf.to_crs(4326).total_bounds
        return float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])


def _lonlat_center(gdf: gpd.GeoDataFrame) -> tuple[float, float]:
    b = _lonlat_bounds(gdf)
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def metric_crs(gdf: gpd.GeoDataFrame) -> tuple[str, list[str]]:
    """返回适合做距离/面积计算的米制投影坐标系。"""
    warns: list[str] = []
    crs = gdf.crs
    if crs is not None and not crs.is_geographic:
        # 投影坐标也可能是英尺：不能直接把 distance 当米
        try:
            factor = float(crs.axis_info[0].unit_conversion_factor)
        except Exception:
            factor = 1.0
        if abs(factor - 1.0) < 1e-9:
            return crs.to_string(), warns
        warns.append(f"当前投影单位为 {factor:g} 米/坐标单位，已改用米制投影计算。")
    b = _lonlat_bounds(gdf)
    lon, lat = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    if not (-180 <= lon <= 180 and -85 <= lat <= 85):
        lon, lat = 104.0, 35.0
        warns.append("数据范围异常，投影参数按中国中部（104°E, 35°N）取值。")
    if 73.0 <= lon <= 136.0 and 3.0 <= lat <= 54.0:
        k = int(round((lon - 75.0) / 3.0))
        k = max(0, min(20, k))
        cm = 75 + 3 * k
        warns.append(f"已投影至 CGCS2000 / 3度带 CM {cm}°E（EPSG:{4534 + k}），距离单位为米。")
        if (b[2] - b[0]) > 3.5:
            warns.append("数据经度跨度超过 3°，跨带区域存在投影变形，面积统计建议改用等积投影。")
        return f"EPSG:{4534 + k}", warns
    zone = int((lon + 180) / 6) + 1
    epsg = (32600 if lat >= 0 else 32700) + zone
    warns.append(f"数据不在中国境内，已投影至 UTM {zone}{'N' if lat >= 0 else 'S'}（EPSG:{epsg}）。")
    return f"EPSG:{epsg}", warns


def _fmt(n: float, unit: str = "") -> str:
    if n is None or (isinstance(n, float) and math.isnan(n)):
        return "-"
    if abs(n) >= 1e6:
        return f"{n/1e6:,.3f} 百万{unit}"
    if abs(n) >= 1000:
        return f"{n:,.2f}{unit}"
    return f"{n:,.2f}{unit}"


def _num(v, default=None):
    try:
        return float(v)
    except Exception:
        return default


# --------------------------------------------------------------------------- 算子
@dataclass
class Result:
    ok: bool
    message: str
    layer: Layer | None = None
    warnings: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)


def op_describe(store: Store, layer: str | None = None) -> Result:
    lay = store.resolve(layer)
    if getattr(lay, "is_raster", False):
        # 「数据体检」对矢量/栅格都应该是同一个入口。栅格没有要素/字段，
        # 交给栅格算子输出尺寸、波段、CRS 和抽样统计。
        from .raster_ops import op_raster_info
        return op_raster_info(store, lay.id)
    g = lay.gdf
    warns = []
    info = lay.meta(with_invalid=True)
    if info["invalid"]:
        warns.append(f"发现 {info['invalid']} 个无效几何（自相交/环未闭合等），运算前会自动修复。")
    elif info["invalid"] is None:
        warns.append("图层要素较多，已跳过逐要素的几何有效性检查（运算时仍会自动修复）。")
    if g.crs is None:
        warns.append("图层缺少坐标系定义。")
    area = length = None
    if len(g) and g.crs is not None:
        mc, w = metric_crs(g)
        warns += w[:1]
        try:
            p = g.to_crs(mc)
            if "Polygon" in info["geomType"]:
                area = float(p.area.sum())
            if "Line" in info["geomType"]:
                length = float(p.length.sum())
        except Exception:
            warns.append("面积/长度计算失败，已跳过。")
    elif len(g):
        warns.append("坐标系未定义，已跳过面积/长度计算；请先指定 CRS 后再做定量分析。")
    data = {"meta": info, "area_m2": area, "length_m": length}
    msg = (f"图层「{lay.name}」：{info['count']} 个要素，几何类型 {info['geomType']}，"
           f"坐标系 {info['crs']}，字段 {len(info['fields'])} 个（{'、'.join(info['fields'][:8])}"
           f"{'…' if len(info['fields'])>8 else ''}）。")
    if area:
        msg += f" 总面积约 {area/1e6:.4f} km²。"
    if length:
        msg += f" 总长度约 {length/1000:.3f} km。"
    return Result(True, msg, None, warns, data)


def op_highlight(store: Store, layer, expression=None, color="#d97757") -> Result:
    """在地图上高亮显示要素。

    这是个「只读」算子：不产出新图层，只把符合条件的要素位置
    记在 store 的高亮集合里，桌面端渲染时画强调样式。

    高亮的是**要素序号**，不是几何 —— 渲染时直接用序号定位，
    免得把几何复制一份占内存。
    """
    lay = store.resolve(layer)
    g, warns = prepare_layer(lay.gdf)
    expr = (expression or "").strip()
    if expr:
        e = _normalize_expr(expr)
        e = _coerce_text_literals(g, e)
        try:
            mask = g.eval(e, engine="python")
            idx = [int(i) for i in g.index[mask.astype(bool)]]
        except Exception as ex:
            raise ValueError(f"属性表达式无法执行：{expression}（{ex}）。"
                             "示例：人口 > 10000 and 类型 == '住宅'")
        msg = f"在地图上高亮显示「{lay.name}」中满足「{expr}」的 {len(idx)} 个要素。"
        if not idx and len(g):
            msg += ("（没有要素符合条件，检查一下字段名和取值？"
                    "文本字段要用引号，如 code == '001'）")
    else:
        idx = list(range(len(g)))
        msg = f"在地图上高亮显示「{lay.name}」的全部 {len(idx)} 个要素。"
    if not len(g):
        msg = f"图层「{lay.name}」没有要素，没什么可高亮的。"
    # 高亮集合挂在 store 上，渲染时按 layer_id 取
    store.set_highlight(lay.id, idx, color=color)
    return Result(True, msg, None, warns,
                  {"layer_id": lay.id, "count": len(idx),
                   "expression": expr, "color": color})


_SHAPE_ALIASES = {
    "square": "square", "正方形": "square", "方形": "square", "方块": "square",
    "triangle": "triangle", "三角形": "triangle", "三角": "triangle",
    "rectangle": "rectangle", "长方形": "rectangle", "矩形": "rectangle",
    "circle": "circle", "圆形": "circle", "圆": "circle",
    "polygon": "polygon", "多边形": "polygon",
}

_SHAPE_CN = {
    "square": "正方形", "triangle": "三角形", "rectangle": "长方形",
    "circle": "圆形", "polygon": "多边形",
}


def op_draw_shape(store: Store, layer, shape="square", size=1000, unit="m",
                  height=None, sides=6, center_x=None, center_y=None,
                  name=None) -> Result:
    """在指定图层坐标系里绘制一个规则几何要素。

    支持正方形、三角形、长方形、圆形和正多边形。自然语言里的
    「画个三角形 / 加一个矩形 / 放个圆形」都走这里，而不是再建空图层。
    """
    lay = store.resolve(layer)
    crs = lay.gdf.crs
    if crs is None:
        raise ValueError("图层没有坐标系，无法确定图形的位置和尺寸。")
    shape_key = _SHAPE_ALIASES.get(str(shape or "square").strip().lower())
    if shape_key is None:
        raise ValueError("shape 只能是 square / triangle / rectangle / circle / polygon")
    cn = _SHAPE_CN[shape_key]
    geo = bool(getattr(crs, "is_geographic", False))
    unit_key = str(unit or ("°" if geo else "m")).strip().lower()
    val = _num(size)
    if val is None:
        val = 0.01 if geo else 1000.0
    if unit_key in ("km", "千米", "公里"):
        size_val = val * 1000.0
    elif unit_key in ("m", "米"):
        size_val = val
    elif unit_key in ("°", "度", "degree", "degrees"):
        size_val = val
    else:
        raise ValueError(f"不支持的长度单位：{unit}")
    if size_val <= 0:
        raise ValueError("图形尺寸必须大于 0。")
    # 地理坐标系里用户说「1000 米」时，换算成约 0.009 度；不追求大地测量精度。
    if geo and unit_key in ("km", "千米", "公里", "m", "米"):
        size_val = size_val / 111_320.0

    height_val = _num(height)
    if height_val is not None:
        if unit_key in ("km", "千米", "公里"):
            height_val *= 1000.0
        if geo and unit_key in ("km", "千米", "公里", "m", "米"):
            height_val /= 111_320.0
    if height_val is not None and height_val <= 0:
        raise ValueError("高度必须大于 0。")

    cx, cy = _num(center_x), _num(center_y)
    if cx is None or cy is None:
        if len(lay.gdf):
            b = lay.gdf.total_bounds
            cx = (float(b[0]) + float(b[2])) / 2 if cx is None else cx
            cy = (float(b[1]) + float(b[3])) / 2 if cy is None else cy
        elif geo:
            # 空图层没有范围：默认落在中国大陆中心附近，避免 0,0 漂到几内亚湾。
            cx = 116.4 if cx is None else cx
            cy = 39.9 if cy is None else cy
        else:
            # CGCS2000 3 度带常见东坐标/北坐标；至少不要落在 (0,0)。
            cx = 500_000.0 if cx is None else cx
            cy = 3_300_000.0 if cy is None else cy

    half = size_val / 2.0
    if shape_key == "square":
        geom = box(cx - half, cy - half, cx + half, cy + half)
    elif shape_key == "rectangle":
        h = height_val if height_val is not None else size_val / 2.0
        geom = box(cx - half, cy - h / 2.0, cx + half, cy + h / 2.0)
    elif shape_key == "triangle":
        h = size_val * math.sqrt(3) / 2.0
        geom = Polygon([(cx, cy + 2 * h / 3.0),
                        (cx - half, cy - h / 3.0),
                        (cx + half, cy - h / 3.0)])
    elif shape_key == "circle":
        geom = Point(cx, cy).buffer(half, quad_segs=64)
    else:
        try:
            n = max(3, min(64, int(sides or 6)))
        except (TypeError, ValueError):
            n = 6
        pts = [(cx + half * math.cos(2 * math.pi * i / n),
                cy + half * math.sin(2 * math.pi * i / n)) for i in range(n)]
        geom = Polygon(pts)

    gdf = gpd.GeoDataFrame({"name": [cn]}, geometry=[geom], crs=crs)
    # 「在这个图层内绘制」是编辑该图层本身：把要素追加到源图层，而不是
    # 另建一个「新建图层_三角形」让用户误以为又新建了一层。
    if len(lay.gdf):
        merged = gpd.GeoDataFrame(pd.concat([lay.gdf, gdf], ignore_index=True),
                                  geometry="geometry", crs=crs)
    else:
        merged = gdf
    lay.gdf = merged
    lay._meta = None
    count = len(merged)
    unit_cn = ("公里" if unit_key in ("km", "千米", "公里") else
               "米" if unit_key in ("m", "米") else "度")
    size_text = f"边长约 {val:g} {unit_cn}"
    if shape_key == "circle":
        size_text = f"直径约 {val:g} {unit_cn}"
    elif shape_key == "rectangle" and height_val is not None:
        size_text = f"宽约 {val:g} {unit_cn}、高约 {height_val:g} {unit_cn}"
    return Result(
        True,
        f"已在图层「{lay.name}」的坐标系（{crs.name}）内新增 1 个{cn}要素："
        f"{size_text}，中心 ({cx:.6g}, {cy:.6g})；图层现有 {count} 个要素。",
        lay, [],
        {"layer_id": lay.id, "parent": lay.id, "count": count,
         "shape": shape_key, "center": [cx, cy],
         "size": val, "unit": unit_cn})


def op_draw_square(store: Store, layer, size=1000, unit="m",
                   center_x=None, center_y=None, name=None) -> Result:
    """兼容旧调用：画正方形等价于 draw_shape(shape=\"square\")。"""
    return op_draw_shape(store, layer, shape="square", size=size, unit=unit,
                         center_x=center_x, center_y=center_y, name=name)


def op_rename_layer(store: Store, layer, name) -> Result:
    """重命名已有图层，保留 id、要素、坐标系和父级关系。"""
    lay = store.resolve(layer)
    new_name = str(name or "").strip()
    if not new_name:
        raise ValueError("新图层名不能为空。")
    if new_name == lay.name:
        return Result(True, f"图层已经叫「{new_name}」，无需重命名。", lay, [],
                      {"layer_id": lay.id, "old_name": lay.name,
                       "new_name": new_name})
    for other in store.layers.values():
        if other.id != lay.id and other.name == new_name:
            raise ValueError(f"已有同名图层「{new_name}」，请换一个名字。")
    old_name = lay.name
    lay.name = new_name
    lay._meta = None
    return Result(True, f"已将图层「{old_name}」重命名为「{new_name}」。", lay, [],
                  {"layer_id": lay.id, "old_name": old_name,
                   "new_name": new_name})


def op_place_lookup(store: Store, name=None, level=None, adcode=None,
                    datum="wgs84", span=None) -> Result:
    """地名定位：按地名查到位置，把地图挪过去并插一个临时标记。

    **不产出图层** —— 定位只是「看一眼它在哪儿」，图层面板里不该多出一条。
    标记挂在 `store.locate` 上，由界面画在地图最上层；下一次定位会替换它。

    同名地名很常见（「城关镇」在库里 81 条），所以候选多于一条时不猜：
    交给界面弹窗让用户点一个；没有界面（测试 / 计划里跑）就把候选和
    adcode 写进错误信息，让调用方指定。

    库里是**高德 GCJ-02 坐标**，默认换算成 WGS84 再定位。
    """
    from . import place_lookup

    place = place_lookup.clean_name(name)
    if not place:
        return Result(False, "要给一个地名，例如：新安县 / 洛阳市 / 城关镇。")
    if not place_lookup.available():
        return Result(False, place_lookup.missing_note())
    try:
        cands = place_lookup.search(place, level=level, adcode=adcode)
    except FileNotFoundError as e:
        return Result(False, str(e))
    except Exception as e:                      # noqa: BLE001
        return Result(False, f"查地名库失败：{e}")

    scope = f"（限定 {place_lookup.LEVEL_CN.get(str(level).lower(), level)}）" \
        if level else ""
    code_note = f"（代码前缀 {adcode}）" if adcode else ""
    if not cands:
        hint = ("库里没有这个地名。试试去掉「省/市/县/区」后缀、换个写法，"
                "或者直接给行政区划代码（adcode）。")
        return Result(False, f"没查到「{place}{scope}{code_note}」。{hint}")

    picked: place_lookup.Candidate
    if len(cands) == 1:
        picked = cands[0]
    else:
        shown = cands[:place_lookup.MAX_OPTIONS]
        options = [{"text": c.label(), "detail": f"{c.lng:.6f}, {c.lat:.6f}"}
                   for c in shown]
        question = (f"「{place}」在库里查到 {len(cands)} 条，是哪一条？")
        idx = place_lookup.ask_choice(question, options)
        if idx is None:
            listing = place_lookup.describe(shown[:8])
            more = (f"\n……共 {len(cands)} 条，只列前 8 条。" if len(cands) > 8 else "")
            return Result(
                False,
                f"「{place}」有 {len(cands)} 条同名记录，需要指定用哪一条"
                f"（加 `adcode` 参数，或加 `level` 限定层级）：\n{listing}{more}")
        picked = shown[idx]

    raw_lng, raw_lat = float(picked.lng), float(picked.lat)
    warns: list[str] = []
    key = str(datum or "wgs84").strip().lower()
    if key in ("gcj02", "gcj", "amap", "高德", "火星"):
        lng, lat = raw_lng, raw_lat
        crs_note = "坐标用高德 GCJ-02 原始值（与高德/腾讯底图对齐）"
    else:
        lng, lat = place_lookup.gcj02_to_wgs84(raw_lng, raw_lat)
        shift = place_lookup.offset_meters((raw_lng, raw_lat), (lng, lat))
        crs_note = f"已从高德 GCJ-02 换算到 WGS84（偏移约 {shift:.0f} 米）"
        if shift >= 1:
            warns.append(f"库里的原始坐标是 GCJ-02，定位前修正了 {shift:.0f} 米；"
                         "要和 高德/腾讯 底图严丝合缝，把 datum 设成 gcj02。")
    try:
        view_span = float(span) if span else None
    except (TypeError, ValueError):
        view_span = None

    label = picked.label()
    store.set_locate({"lng": round(lng, 7), "lat": round(lat, 7),
                      "name": picked.name, "label": label,
                      "hierarchy": picked.hierarchy(),
                      "adcode": picked.adcode, "level": picked.level,
                      "level_cn": picked.level_cn, "datum": key,
                      "span": view_span})
    msg = (f"已定位到 {picked.hierarchy()}「{picked.name}」"
           f"（{picked.adcode} · {picked.level_cn}）：{lng:.6f}, {lat:.6f}，"
           f"{crs_note}。地图已移到该点并打了临时标记，没有新增图层。")
    if picked.level == "street":
        msg += "（街道级坐标是驻地位置，不是辖区中心。）"
    return Result(True, msg, None, warns, {
        "adcode": picked.adcode, "level": picked.level,
        "lng": round(lng, 6), "lat": round(lat, 6), "matches": len(cands),
        "datum": key, "label": label,
    })


def op_create_layer(store: Store, name="新建图层", geom="polygon", epsg=4326,
                    fields=None) -> Result:
    """新建一个没有要素的矢量图层（先搭骨架，再录入/编辑）。

    这是用户说「生成一个空面图层」「不需要要素，空图层即可」时真正执行的
    动作；不需要源图层，因此不会被「先给数据源」反复追问。
    """
    key = str(geom or "polygon").strip().lower()
    mapping = {
        "point": ("Point", "点"), "点": ("Point", "点"),
        "line": ("LineString", "线"), "linestring": ("LineString", "线"),
        "线": ("LineString", "线"), "polyline": ("LineString", "线"),
        "polygon": ("Polygon", "面"), "poly": ("Polygon", "面"),
        "面": ("Polygon", "面"),
    }
    if key not in mapping:
        raise ValueError("geom 只能是 point / line / polygon（点 / 线 / 面）")
    geom_type, cn = mapping[key]
    try:
        code = int(epsg or 4326)
    except (TypeError, ValueError):
        raise ValueError(f"EPSG 编号必须是整数，收到 {epsg!r}")
    field_names = [str(f).strip() for f in (fields or []) if str(f).strip()]
    data = {f: pd.Series(dtype="object") for f in field_names}
    empty_geom = gpd.GeoSeries([], dtype="geometry", crs=f"EPSG:{code}")
    gdf = gpd.GeoDataFrame(data, geometry=empty_geom)
    layer_name = str(name or "新建图层").strip() or "新建图层"
    lay = store.add(gdf, layer_name, source="新建空图层", op="create_layer",
                    geom_hint=geom_type)
    return Result(
        True,
        f"已新建空{cn}图层「{lay.name}」（{geom_type}，EPSG:{code}，0 个要素）。"
        "现在可以录入要素或继续对它做空间分析。",
        lay, [],
        {"layer_id": lay.id, "geom": geom_type, "epsg": code, "count": 0})


def _buffer(store: Store, layer, distance=500, unit="m", quad_segs=16, dissolve=False, name=None) -> Result:
    lay = store.resolve(layer)
    g, w0 = _ensure_crs(lay.gdf)
    g, nfix = _fix_geom(g)
    warns = list(w0)
    if nfix:
        warns.append(f"已修复 {nfix} 个无效几何。")
    d = _num(distance)
    if d is None:
        raise ValueError("缓冲距离必须是数字。")
    d_m = d * UNIT_TO_M.get(str(unit).lower(), 1.0)
    if d_m <= 0:
        raise ValueError("缓冲距离必须大于 0。")
    mc, w = metric_crs(g)
    warns += w
    p = g.to_crs(mc)
    out = p.copy()
    out[out.geometry.name] = p.geometry.buffer(d_m, quad_segs=int(quad_segs))
    if dissolve:
        u = out.geometry.union_all()
        out = gpd.GeoDataFrame({"buffer_m": [d_m]}, geometry=[u], crs=mc)
    back = out.to_crs(g.crs) if g.crs is not None else out
    nm = name or f"{lay.name}_缓冲{_fmt(d_m,'m')}"
    nl = store.add(back, nm, source=lay.id, op="buffer")
    msg = (f"对「{lay.name}」按 {_fmt(d_m,' m')} 做缓冲区：要素 {len(g)} → {len(back)}"
           f"{'（已融合为整体）' if dissolve else ''}。")
    return Result(True, msg, nl, warns, {"distance_m": d_m, "features_in": len(g), "features_out": len(back)})


def _clip(store: Store, layer, mask, name=None) -> Result:
    lay, mk = store.resolve(layer), store.resolve(mask)
    if "Polygon" not in mk.geom_type:
        raise ValueError(f"裁剪面「{mk.name}」不是面图层（{mk.geom_type}），无法裁剪。")
    g, w0 = _ensure_crs(lay.gdf)
    m, w1 = _ensure_crs(mk.gdf)
    g, n1 = _fix_geom(g)
    m, n2 = _fix_geom(m)
    warns = list(w0) + list(w1)
    if n1 + n2:
        warns.append(f"几何修复：主图层 {n1} 个，裁剪面 {n2} 个。")
    m = m.to_crs(g.crs)
    clip_geom = m.geometry.union_all()
    sel = g[g.geometry.intersects(clip_geom)]
    out = gpd.clip(sel, m) if len(sel) else sel
    nl = store.add(out, name or f"{lay.name}_裁剪", source=lay.id, op="clip")
    msg = f"用「{mk.name}」裁剪「{lay.name}」：要素 {len(g)} → {len(out)}。"
    return Result(True, msg, nl, warns, {"features_in": len(g), "features_out": len(out)})


def _intersect(store: Store, layer, other, name=None) -> Result:
    a, b = store.resolve(layer), store.resolve(other)
    ga, w1 = prepare_layer(a.gdf)
    gb, w2 = prepare_layer(b.gdf)
    gb = gb.to_crs(ga.crs)
    out = gpd.overlay(ga, gb, how="intersection", keep_geom_type=False)
    nl = store.add(out, name or f"{a.name}_∩_{b.name}", source=a.id, op="intersect")
    return Result(True, f"「{a.name}」与「{b.name}」求交：得到 {len(out)} 个要素。", nl, w1 + w2,
                  {"features_out": len(out)})


def _union(store: Store, layer, other, name=None) -> Result:
    a, b = store.resolve(layer), store.resolve(other)
    ga, w1 = prepare_layer(a.gdf)
    gb, w2 = prepare_layer(b.gdf)
    gb = gb.to_crs(ga.crs)
    out = gpd.overlay(ga, gb, how="union", keep_geom_type=False)
    nl = store.add(out, name or f"{a.name}_∪_{b.name}", source=a.id, op="union")
    return Result(True, f"「{a.name}」与「{b.name}」合并叠加：得到 {len(out)} 个要素。", nl, w1 + w2,
                  {"features_out": len(out)})


def _erase(store: Store, layer, mask, name=None) -> Result:
    a, b = store.resolve(layer), store.resolve(mask)
    ga, w1 = prepare_layer(a.gdf)
    gb, w2 = prepare_layer(b.gdf)
    gb = gb.to_crs(ga.crs)
    out = gpd.overlay(ga, gb, how="difference", keep_geom_type=False)
    nl = store.add(out, name or f"{a.name}_擦除_{b.name}", source=a.id, op="erase")
    return Result(True, f"从「{a.name}」中擦除「{b.name}」范围：要素 {len(ga)} → {len(out)}。", nl, w1 + w2,
                  {"features_in": len(ga), "features_out": len(out)})


def _dissolve(store: Store, layer, by=None, agg=None, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    by_cols = []
    if by:
        if isinstance(by, str):
            by = [s.strip() for s in by.replace("，", ",").split(",") if s.strip()]
        for c in by:
            if c in g.columns:
                by_cols.append(c)
            else:
                w.append(f"字段「{c}」不存在，已忽略。")
    aggmap = None
    if agg and isinstance(agg, dict):
        aggmap = {k: v for k, v in agg.items() if k in g.columns}
        missing = [k for k in agg if k not in g.columns]
        if missing:
            w.append(f"聚合字段不存在，已忽略：{'、'.join(map(str, missing))}")
    if by_cols:
        # dropna=False：真实数据里分组字段常有空值，默认会把它们整组丢掉
        out = g.dissolve(by=by_cols, aggfunc=aggmap or "first", as_index=False, dropna=False)
        msg = f"按「{'、'.join(by_cols)}」融合「{lay.name}」：要素 {len(g)} → {len(out)}。"
    else:
        u = g.geometry.union_all()
        out = gpd.GeoDataFrame({"source": [lay.name], "count": [len(g)]}, geometry=[u], crs=g.crs)
        msg = f"把「{lay.name}」全部要素融合为 1 个整体（原 {len(g)} 个）。"
    nl = store.add(out, name or f"{lay.name}_融合", source=lay.id, op="dissolve")
    return Result(True, msg, nl, w, {"features_in": len(g), "features_out": len(out)})


def _reproject(store: Store, layer, epsg, name=None) -> Result:
    lay = store.resolve(layer)
    g, _ = _ensure_crs(lay.gdf)
    from_crs = lay.meta().get("crs", "?")
    code = str(epsg).upper().replace("EPSG:", "").strip()
    try:
        crs = f"EPSG:{int(code)}"
        out = g.to_crs(crs)
    except Exception as e:
        raise ValueError(f"无法转换到 EPSG:{code}：{e}")
    data = {"from": from_crs, "to": crs}
    if name:      # 明确要「另存一份」时才多建图层
        nl = store.add(out, name, source=lay.id, op="reproject")
        return Result(True, f"「{lay.name}」由 {from_crs} 转换到 {crs}，另存为「{nl.name}」。",
                      nl, [], data)
    return _inplace(store, lay, out,
                    f"「{lay.name}」已就地由 {from_crs} 转换到 {crs}。", [], data)


def _simplify(store: Store, layer, tolerance=10, unit="m", name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    mc, wm = metric_crs(g)
    tol = (_num(tolerance) or 0) * UNIT_TO_M.get(str(unit).lower(), 1.0)
    if tol <= 0:
        raise ValueError("容差必须大于 0。")
    p = g.to_crs(mc)
    simp = p.copy()
    simp[simp.geometry.name] = p.geometry.simplify(tol, preserve_topology=True)
    out = simp.to_crs(g.crs)
    n_in, n_out = _node_count(g), _node_count(out)
    red = max(0.0, 1 - n_out / max(n_in, 1))
    tail = {"tolerance_m": tol, "node_reduction_pct": round(red * 100, 2)}
    msg = (f"按 {_fmt(tol,' m')} 容差简化「{lay.name}」，节点 {n_in} → {n_out}"
           f"（减少 {red*100:.1f}%）。")
    if name:
        nl = store.add(out, name, source=lay.id, op="simplify")
        return Result(True, msg + f" 另存为「{nl.name}」。", nl, w + wm[:1], tail)
    return _inplace(store, lay, out, msg, w + wm[:1], tail)

def _node_count(gdf: gpd.GeoDataFrame) -> int:
    try:
        import shapely
        return int(shapely.get_num_coordinates(gdf.geometry.array).sum())
    except Exception:
        return 0


def _min_rect(store: Store, layer, mode="rotated", name=None) -> Result:
    """最小外接矩形。

    `mode="rotated"`：最小**面积**的旋转矩形（shapely minimum_rotated_rectangle），
    `mode="envelope"`：轴对齐外接框（东西向正矩形）。

    逐要素生成一个矩形面，并保留原属性 + 几个量测字段，
    方便接着算「周长 / 外接矩形周长」这类指标。
    """
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    if len(g) == 0:
        raise ValueError("图层没有要素。")
    is_poly = "Polygon" in lay.geom_type or "MultiPolygon" in lay.geom_type
    if not is_poly:
        w = w + ["该图层不是面图层，按几何外包处理。"]
    m = str(mode or "rotated").lower()
    try:
        if m.startswith("env") or m in ("axis", "bbox", "box"):
            rects = shapely.envelope(g.geometry.values)
        else:
            rects = shapely.minimum_rotated_rectangle(g.geometry.values)
    except Exception as e:
        raise ValueError(f"计算最小外接矩形失败：{e}")
    out = g.copy()
    out[out.geometry.name] = rects
    out = out[~out.geometry.is_empty & out.geometry.notna()]
    mc, wm = metric_crs(g)
    p = out.to_crs(mc)
    out["rect_area_m2"] = np.round(shapely.area(p.geometry.values), 2)
    out["rect_perim_m"] = np.round(shapely.length(p.geometry.values), 2)
    if m.startswith("env") or m in ("axis", "bbox", "box"):
        b = p.geometry.bounds
        out["rect_w_m"] = np.round(b["maxx"] - b["minx"], 2)
        out["rect_h_m"] = np.round(b["maxy"] - b["miny"], 2)
    nm = name or (f"{lay.name}_外接矩形" if not m.startswith("env") else f"{lay.name}_包围盒")
    nl = store.add(out, nm, source=lay.id, op="min_rect")
    kind = "轴对齐包围盒" if m.startswith("env") else "最小面积旋转矩形"
    return Result(True, f"为「{lay.name}」生成 {len(out)} 个{kind}（含长宽/面积字段）。",
                  nl, w + wm[:1], {"features_out": len(out), "mode": m})

def _shape_metrics(store: Store, layer, name=None) -> Result:
    """形状指标：面积、周长、最小外接矩形周长、以及「周长 / 外接矩形周长」比值。

    周长比越接近 1 越「方」；越小说明形状越细长、越不紧凑。
    这些量在**投影坐标系**下算，单位是米，避免 4326 下算长度没有意义。
    """
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    if len(g) == 0:
        raise ValueError("图层没有要素。")
    mc, wm = metric_crs(g)
    p = g.to_crs(mc)
    geoms = p.geometry.values
    out = g.copy()
    is_line = "Line" in lay.geom_type
    if is_line:
        perim = shapely.length(geoms)
        out["len_m"] = np.round(perim, 2)
        mrr_perim = np.round(shapely.length(shapely.minimum_rotated_rectangle(geoms)), 2)
        out["rect_perim_m"] = mrr_perim
        with np.errstate(divide="ignore", invalid="ignore"):
            out["rect_ratio"] = np.round(perim / np.where(mrr_perim > 0, mrr_perim, np.nan), 4)
        msg = f"为「{lay.name}」新增长度、外接矩形周长、长度比字段（{len(out)} 个要素）。"
    else:
        perim = shapely.length(geoms)
        area = shapely.area(geoms)
        mrr_perim = shapely.length(shapely.minimum_rotated_rectangle(geoms))
        out["area_m2"] = np.round(area, 2)
        out["perim_m"] = np.round(perim, 2)
        out["rect_perim_m"] = np.round(mrr_perim, 2)
        with np.errstate(divide="ignore", invalid="ignore"):
            out["rect_ratio"] = np.round(perim / np.where(mrr_perim > 0, mrr_perim, np.nan), 4)
            # 圆度 4πA/P²：圆=1，越方越接近 0.785
            out["roundness"] = np.round(4 * np.pi * area / np.where(perim > 0, perim ** 2, np.nan), 4)
        msg = (f"为「{lay.name}」新增 面积 / 周长 / 外接矩形周长 / 周长比 / 圆度 字段"
               f"（{len(out)} 个要素）。")
    if name:
        nl = store.add(out, name, source=lay.id, op="shape_metrics")
        return Result(True, msg + f" 另存为「{nl.name}」。", nl, w + wm[:1],
                      {"features_out": len(out)})
    return _inplace(store, lay, out, msg, w + wm[:1], {"features_out": len(out)})

def _centroid(store: Store, layer, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    out = g.copy()
    out[out.geometry.name] = g.geometry.representative_point()
    out["_src_area_m2"] = None
    mc, _ = metric_crs(g)
    try:
        # 用 .values 而不是按索引对齐：sjoin/overlay 后索引可能重复
        out["_src_area_m2"] = g.to_crs(mc).area.round(2).values
    except Exception:
        pass
    nl = store.add(out, name or f"{lay.name}_代表点", source=lay.id, op="centroid")
    return Result(True, f"生成「{lay.name}」的要素代表点，共 {len(out)} 个点。", nl, w,
                  {"features_out": len(out)})


def _convex_hull(store: Store, layer, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    if len(g) == 0:
        raise ValueError("图层没有要素，无法生成凸包。")
    hull = g.geometry.union_all().convex_hull
    out = gpd.GeoDataFrame({"source": [lay.name]}, geometry=[hull], crs=g.crs)
    nl = store.add(out, name or f"{lay.name}_凸包", source=lay.id, op="convex_hull")
    return Result(True, f"生成「{lay.name}」的整体凸包。", nl, w, {})


def _voronoi(store: Store, layer, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    if "Point" not in lay.geom_type:
        raise ValueError(f"泰森多边形需要点图层，「{lay.name}」是 {lay.geom_type}。")
    mc, wm = metric_crs(g)
    p = g.to_crs(mc)
    pts = p[p.geometry.geom_type.isin(["Point", "MultiPoint"])]
    if len(pts) < 2:
        raise ValueError("泰森多边形至少需要 2 个点要素。")
    env = pts.total_bounds
    pad = max(env[2] - env[0], env[3] - env[1]) * 0.15 + 100
    bounds = box(env[0] - pad, env[1] - pad, env[2] + pad, env[3] + pad)
    cells = pts.geometry.voronoi_polygons(extend_to=bounds)
    geoms = list(cells.geoms) if hasattr(cells, "geoms") else list(cells)
    out = gpd.GeoDataFrame(geometry=geoms, crs=mc).clip(bounds)
    # 附带点属性（空间连接）
    out = out.sjoin(pts, how="left", predicate="intersects").drop(columns=["index_right"], errors="ignore")
    out = out[~out.index.duplicated(keep="first")].to_crs(g.crs)
    nl = store.add(out, name or f"{lay.name}_泰森多边形", source=lay.id, op="voronoi")
    return Result(True, f"基于 {len(pts)} 个点生成泰森多边形 {len(out)} 个。", nl, w + wm[:1],
                  {"points": len(pts), "cells": len(out)})


def _points_along(store: Store, layer, distance=100, unit="m", layer_name=None) -> Result:
    raise NotImplementedError


def _grid(store: Store, layer, cell=1000, unit="m", name=None) -> Result:
    lay = store.resolve(layer)
    g, w = _ensure_crs(lay.gdf)
    mc, wm = metric_crs(g)
    p = g.to_crs(mc)
    cell_m = (_num(cell) or 0) * UNIT_TO_M.get(str(unit).lower(), 1.0)
    if cell_m <= 0:
        raise ValueError("网格尺寸必须大于 0。")
    xmin, ymin, xmax, ymax = p.total_bounds
    cols = np.arange(xmin, xmax + cell_m, cell_m)
    rows = np.arange(ymin, ymax + cell_m, cell_m)
    if len(cols) * len(rows) > 250000:
        raise ValueError(f"网格数量过大（{len(cols)*len(rows)}），请增大网格尺寸。")
    xs, ys = cols[:-1], rows[:-1]
    if not len(xs) or not len(ys):
        raise ValueError("图层范围小于一个网格，请减小网格尺寸。")
    # 向量化生成，避免 25 万个 Polygon 的 Python 双重循环
    gx = np.repeat(xs, len(ys))
    gy = np.tile(ys, len(xs))
    polys = shapely.box(gx, gy, gx + cell_m, gy + cell_m)
    ids = [f"{i}_{j}" for i in range(len(xs)) for j in range(len(ys))]
    out = gpd.GeoDataFrame({"cell_id": ids}, geometry=polys, crs=mc).to_crs(g.crs)
    nl = store.add(out, name or f"{lay.name}_网格{int(cell_m)}m", source=lay.id, op="grid")
    return Result(True, f"按 {_fmt(cell_m,' m')} 生成渔网，共 {len(out)} 个单元。", nl, w + wm[:1],
                  {"cells": len(out)})


def _sjoin(store: Store, layer, other, how="inner", predicate="intersects", name=None) -> Result:
    valid_pred = {"intersects", "contains", "within", "overlaps", "touches", "crosses",
                  "covers", "covered_by"}
    if predicate not in valid_pred:
        raise ValueError(f"不支持的空间关系「{predicate}」，可用：{'、'.join(sorted(valid_pred))}")
    if how not in ("inner", "left", "right"):
        raise ValueError("how 只能是 inner / left / right")
    a, b = store.resolve(layer), store.resolve(other)
    ga, w1 = prepare_layer(a.gdf)
    gb, w2 = prepare_layer(b.gdf)
    gb = gb.to_crs(ga.crs)
    for df in (ga, gb):
        if df.index.name in ("index_right", "index_left"):
            df.index.name = None
    # 不再丢弃右图层的同名字段：交给 sjoin 的 lsuffix/rsuffix 保留双方属性
    out = gpd.sjoin(ga, gb, how=how, predicate=predicate,
                    lsuffix="left", rsuffix="right").drop(columns=["index_right", "index_left"],
                                                          errors="ignore")
    nl = store.add(out, name or f"{a.name}_空间连接", source=a.id, op="sjoin")
    return Result(True, f"「{a.name}」按 {predicate} 关联「{b.name}」：{len(ga)} → {len(out)} 个要素。",
                  nl, w1 + w2,
                  {"features_in": len(ga), "features_out": len(out), "predicate": predicate})


def _k_nearest_rows(pa: gpd.GeoDataFrame, pb: gpd.GeoDataFrame, kk: int) -> gpd.GeoDataFrame:
    """前 k 个最近邻（k=1 用 sjoin_nearest；k>1 用 STRtree + dwithin 半径扩展）。"""
    if len(pb) == 0:
        raise ValueError("目标图层没有要素，无法做最近邻分析。")
    if kk <= 1:
        out = gpd.sjoin_nearest(pa, pb, how="left", distance_col="distance_m")
        out = out.drop(columns=["index_right"], errors="ignore")
        return out[~out.index.duplicated(keep="first")]

    geoms = pa.geometry.values
    rgeoms = pb.geometry.values
    n = len(geoms)
    tree = shapely.STRtree(rgeoms)
    # 先求每个左要素的最近距离，作为半径起点
    try:
        _, dist = tree.query_nearest(geoms, all_matches=False, return_distance=True)
        dist = np.asarray(dist, dtype=float).reshape(-1)
        if dist.size != n:
            raise ValueError("nearest shape mismatch")
    except Exception:
        # 极端情况下退回安全但慢的路径：逐要素求最近距离
        dist = np.array([shapely.distance(g, pb.geometry.union_all()) for g in geoms], dtype=float)

    radii = np.where(np.isfinite(dist), np.maximum(dist * 2.0, 1.0), 1.0)
    lidx = np.array([], dtype=np.intp)
    ridx = np.array([], dtype=np.intp)
    for _ in range(6):
        pairs = tree.query(geoms, predicate="dwithin", distance=radii)
        if len(pairs[0]) == 0:
            lidx = ridx = np.array([], dtype=np.intp)
            break
        lidx, ridx = pairs
        counts = np.bincount(lidx, minlength=n)
        if np.all(counts >= kk):
            break
        need = counts < kk
        radii[need] = np.maximum(radii[need] * 5.0, 1.0)

    left = pa.reset_index(drop=True).copy()
    left["_lid"] = np.arange(n)
    if len(lidx):
        d = shapely.distance(geoms[lidx], rgeoms[ridx])
        cand = pd.DataFrame({"lid": lidx, "rid": ridx, "dist": d})
        cand = cand.sort_values(["lid", "dist"], kind="stable").groupby("lid", as_index=False).head(kk)
    else:
        cand = pd.DataFrame(columns=["lid", "rid", "dist"])
    merged = left.merge(cand, left_on="_lid", right_on="lid", how="left")
    merged = merged.drop(columns=["lid", "_lid"])
    right = pb.reset_index(drop=True)
    for col in right.columns:
        if col == right.geometry.name:
            continue
        name = col if (col not in merged.columns and col != "distance_m") else f"{col}_right"
        merged[name] = merged["rid"].map(right[col])
    merged = merged.rename(columns={"dist": "distance_m"}).drop(columns=["rid"], errors="ignore")
    return gpd.GeoDataFrame(merged, geometry=pa.geometry.name, crs=pa.crs)


def _nearest(store: Store, layer, other, k=1, unit="m", name=None) -> Result:
    a, b = store.resolve(layer), store.resolve(other)
    ga, w1 = prepare_layer(a.gdf)
    gb, w2 = prepare_layer(b.gdf)
    gb = gb.to_crs(ga.crs)
    mc, wm = metric_crs(ga)
    pa, pb = ga.to_crs(mc), gb.to_crs(mc)
    kk = max(1, min(int(k or 1), 50))
    out = _k_nearest_rows(pa, pb, kk)
    out = out.to_crs(ga.crs)
    nl = store.add(out, name or f"{a.name}_最近邻", source=a.id, op="nearest")
    d = out["distance_m"] if "distance_m" in out else pd.Series(dtype=float)
    msg = (f"为「{a.name}」查找「{b.name}」中最近 {kk} 个要素，"
           f"平均距离 {_fmt(float(d.mean()) if len(d) and d.notna().any() else 0,' m')}。")
    return Result(True, msg, nl, w1 + w2 + wm[:1],
                  {"features_out": len(out),
                   "mean_distance_m": float(d.mean()) if len(d) and d.notna().any() else None,
                   "k": kk})


def _filter(store: Store, layer, expression, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    expr = _normalize_expr(expression)
    expr = _coerce_text_literals(g, expr)
    try:
        mask = g.eval(expr, engine="python")
        out = g[mask.astype(bool)]
    except Exception as e:
        raise ValueError(f"属性表达式无法执行：{expression}（{e}）。示例：人口 > 10000 and 类型 == '住宅'")
    nl = store.add(out, name or f"{lay.name}_筛选", source=lay.id, op="filter")
    msg = f"按条件「{expression}」筛选「{lay.name}」：要素 {len(g)} → {len(out)}。"
    if len(out) == 0 and len(g):
        msg += "（没有要素符合条件，检查一下字段名和取值？文本字段要用引号，如 code == '001'）"
    return Result(True, msg, nl, w,
                  {"features_in": len(g), "features_out": len(out), "expression": expression})

def _normalize_expr(expr: str) -> str:
    t = str(expr).strip().replace("＞", ">").replace("＜", "<").replace("＝", "=")
    t = t.replace("≠", "!=").replace("＆", " and ").replace("｜", " or ")
    t = t.replace("大于等于", ">=").replace("小于等于", "<=").replace("大于", ">").replace("小于", "<")
    t = t.replace("不等于", "!=").replace("并且", " and ").replace("或者", " or ")
    t = t.replace("而且", " and ").replace("或", " or ").replace("且", " and ")
    return t


def _coerce_text_literals(gdf, expr: str) -> str:
    """字符串列和数字比较时，自动给数字加引号。

    Shapefile 里 osm_id / code / 行政区代码这类字段都是**文本**类型，
    而人和模型都习惯写 `osm_id == 4814005`（不加引号）。
    pandas 逐元素比较 str 和 int 全返回 False，于是「筛选 20094 → 0」，
    看起来像条件写错了，其实数据里有这个 id。
    """
    import re as _re
    from pandas.api.types import is_numeric_dtype

    def repl(m):
        col, op, num = m.group(1), m.group(2), m.group(3)
        if col not in gdf.columns:
            return m.group(0)
        try:
            if is_numeric_dtype(gdf[col]):
                return m.group(0)
        except Exception:
            return m.group(0)
        return f'{col} {op} "{num}"'

    if "==" not in expr and "!=" not in expr:
        return expr
    return _re.sub(r"\b([A-Za-z_]\w*|[^\W\d]\w*)\s*(==|!=)\s*(-?\d+(?:\.\d+)?)\b", repl, expr)


def _field_calc(store: Store, layer, field, expression, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    if not field:
        raise ValueError("请指定新字段名。")
    out = g.copy()
    expr = _normalize_expr(expression)
    try:
        out[field] = out.eval(expr, engine="python")
    except Exception as e:
        msg = str(e)
        hint = ""
        unknown = (isinstance(e, NameError) or "is not defined" in msg
                   or "not a supported function" in msg)
        if unknown:
            m = (re.search(r"name '([^']+)' is not defined", msg)
                 or re.search(r'"([^"]+)" is not a supported function', msg)
                 or re.search(r"'([^']+)'", msg))
            who = m.group(1) if m else "表达式里的函数或变量"
            hint = (f"。「{who}」不存在 —— 表达式只能用字段名和四则运算。"
                    "要算几何量请用「形状指标」算子（一次加上 area_m2 / perim_m / "
                    "rect_perim_m / rect_ratio / roundness），再用这些字段做计算，"
                    "例如 area_m2 / 10000。")
        raise ValueError(f"字段计算失败：{msg}{hint}")
    msg = f"在「{lay.name}」新增字段「{field}」，按 {expression} 计算完成。"
    if name:
        nl = store.add(out, name, source=lay.id, op="field_calc")
        return Result(True, msg + f" 另存为「{nl.name}」。", nl, w, {})
    return _inplace(store, lay, out, msg, w)

def _area_stats(store: Store, layer, group_by=None, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    mc, wm = metric_crs(g)
    p = g.to_crs(mc)
    is_line = "Line" in lay.geom_type
    if "Point" in lay.geom_type:
        w.append("点图层没有面积/长度，统计结果会接近 0；如需计数请用「数据体检」或属性分组统计。")
    val = p.length if is_line else p.area
    label = "长度" if is_line else "面积"
    unit_label = "km" if is_line else "km²"
    div = 1000.0 if is_line else 1e6
    tmp = p.copy()
    tmp["_v"] = val
    key = None
    if group_by:
        cand = [group_by] if isinstance(group_by, str) else list(group_by)
        key = next((c for c in cand if c in tmp.columns), None)
        if key is None:
            w.append(f"字段「{group_by}」不存在，已改为整体统计。可用字段：{'、'.join(map(str, tmp.columns[:10]))}")
    if key:
        agg = tmp.groupby(key, dropna=False)["_v"].agg(["sum", "count"]).reset_index()
        agg = agg.sort_values("sum", ascending=False)
        total = float(agg["sum"].sum())
        top = "、".join(f"{r[key]} {r['sum']/div:.3f}{unit_label}" for _, r in agg.head(5).iterrows())
        msg = (f"按「{key}」统计{label}：共 {len(agg)} 类，合计 {total/div:.4f} {unit_label}。"
               f"前几位：{top}。")
        agg = agg.rename(columns={"sum": f"{label}({unit_label})", "count": "要素数"})
        agg[f"{label}({unit_label})"] = (agg[f"{label}({unit_label})"] / div).round(3)
    else:
        total = float(tmp["_v"].sum())
        msg = (f"「{lay.name}」共 {len(g)} 个要素，总{label} {total/div:.4f} {unit_label}。")
        agg = pd.DataFrame({"范围": [lay.name],
                            f"{label}({unit_label})": [round(total / div, 3)],
                            "要素数": [len(g)]})
    table = {
        "columns": [str(c) for c in agg.columns],
        "rows": [[_clean(v) for v in row] for row in agg.head(50).itertuples(index=False)],
    }
    return Result(True, msg, None, w + wm[:1], {"table": table, "total": total, "unit": "m" if is_line else "m2"})

def _clean(v):
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return round(float(v), 4)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    return v


def _merge(store: Store, layers, name=None) -> Result:
    if isinstance(layers, str):
        layers = [s.strip() for s in layers.replace("，", ",").split(",") if s.strip()]
    if not layers:
        raise ValueError("请指定要合并的图层。")
    if len(layers) == 1 and layers[0] in ("*", "all", "全部"):
        objs = list(store.layers.values())
    else:
        objs = [store.resolve(x) for x in layers]
    if not objs:
        raise ValueError("没有可合并的图层。")
    base, warns = prepare_layer(objs[0].gdf)
    parts = []
    for o in objs:
        g, _ = prepare_layer(o.gdf)
        if base.crs is not None and g.crs is not None:
            g = g.to_crs(base.crs)
        g = g.copy()
        g["_source"] = o.name
        # 不再把所有列 astype(object)：会丢掉数值 dtype，后续统计/字段计算变慢甚至出错
        parts.append(g)
    out = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True, sort=False), crs=base.crs)
    nl = store.add(out, name or "合并图层", source=",".join(o.id for o in objs), op="merge")
    return Result(True, f"合并 {len(objs)} 个图层（{'、'.join(o.name for o in objs)}），共 {len(out)} 个要素。",
                  nl, warns, {"features_out": len(out)})


def _dedupe(store: Store, layer, by_geometry=True, subset=None, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    # 只要用户给了 subset，就按字段判重；之前默认 True 会让 subset 被静默忽略
    if subset:
        by_geometry = False
    before = len(g)
    if by_geometry:
        # 向量化 WKB，避免 50 万要素级别时逐要素 Python 调用
        keys = pd.Series(shapely.to_wkb(g.geometry.values, hex=True))
        out = g[~keys.duplicated().values]
    else:
        cols = ([s.strip() for s in subset.replace("，", ",").split(",")] if isinstance(subset, str) else subset) or []
        cols = [c for c in cols if c in g.columns]
        if not cols:
            raise ValueError("请提供用于判重的字段（subset），且字段必须存在于图层中。")
        out = g.drop_duplicates(subset=cols)
    removed = before - len(out)
    if not removed:
        return Result(True, f"「{lay.name}」没有重复要素，未生成新图层。", None, w, {"removed": 0})
    msg = f"「{lay.name}」去重：要素 {before} → {len(out)}（移除 {removed}）。"
    if name:
        nl = store.add(out, name, source=lay.id, op="dedupe")
        return Result(True, msg + f" 另存为「{nl.name}」。", nl, w, {"removed": removed})
    return _inplace(store, lay, out, msg, w, {"removed": removed})


def _bbox_select(store: Store, layer, bbox=None, xmin=None, ymin=None, xmax=None, ymax=None,
                 name=None) -> Result:
    """按经纬度范围框选。

    对外的契约是 `bbox="x0,y0,x1,y1"`；同时兼容直接传四个数字，
    避免旧调用方/大模型传 `bbox=` 时直接 TypeError。
    """
    lay = store.resolve(layer)
    g, w = prepare_layer(lay.gdf)
    if bbox is not None:
        parts = [p.strip() for p in str(bbox).replace("，", ",").split(",") if p.strip()]
        if len(parts) != 4:
            raise ValueError("bbox 需要 4 个数字：x0,y0,x1,y1（经纬度）")
        try:
            xmin, ymin, xmax, ymax = (float(p) for p in parts)
        except ValueError:
            raise ValueError("bbox 的 4 个值都必须是数字，例如 104.0,30.5,104.1,30.6")
    if None in (xmin, ymin, xmax, ymax):
        raise ValueError("请提供经纬度范围 bbox=x0,y0,x1,y1")
    x0, x1 = sorted((float(xmin), float(xmax)))
    y0, y1 = sorted((float(ymin), float(ymax)))
    if not (-180 <= x0 <= 180 and -180 <= x1 <= 180 and -90 <= y0 <= 90 and -90 <= y1 <= 90):
        raise ValueError("bbox 必须是经纬度（经度 -180~180，纬度 -90~90）。")
    b = box(x0, y0, x1, y1)
    if g.crs is not None and g.crs.to_epsg() != 4326:
        b = gpd.GeoSeries([b], crs=4326).to_crs(g.crs).iloc[0]
    out = g[g.geometry.intersects(b)]
    nl = store.add(out, name or f"{lay.name}_框选", source=lay.id, op="bbox")
    return Result(True, f"用范围框选取「{lay.name}」：{len(g)} → {len(out)} 个要素。", nl, w,
                  {"features_out": len(out)})


def _fix(store: Store, layer, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = _ensure_crs(lay.gdf)
    bad = ~g.geometry.is_valid
    n = int(bad.sum())
    out = g.copy()
    if n:
        out.loc[bad, out.geometry.name] = out.loc[bad, out.geometry.name].apply(make_valid)
    drop = int(out.geometry.isna().sum() + out.geometry.is_empty.sum())
    out = out[~(out.geometry.isna() | out.geometry.is_empty)]
    if not n and not drop:
        # 一处都没改：不建新图层。否则图层面板会凭空多一个几乎同名的「_修复」，
        # 看着像把原数据复制了一份，后面的大模型还会把它当成另一个图层去引用。
        return Result(True, f"「{lay.name}」几何检查通过：无效几何 0 个、空几何 0 个，"
                            f"无需修复，未生成新图层。", None, w,
                      {"repaired": 0, "empty_removed": 0})
    msg = f"几何修复完成：修复无效几何 {n} 个，清理空几何 {drop} 个。"
    tail = {"repaired": n, "empty_removed": drop}
    if name:
        nl = store.add(out, name, source=lay.id, op="fix")
        return Result(True, msg + f" 另存为「{nl.name}」。", nl, w, tail)
    return _inplace(store, lay, out, msg, w, tail)


def _explode(store: Store, layer, name=None) -> Result:
    lay = store.resolve(layer)
    g, w = _ensure_crs(lay.gdf)
    out = g.explode(index_parts=False).reset_index(drop=True)
    msg = f"多部件拆分为单部件：要素 {len(g)} → {len(out)}。"
    if name:
        nl = store.add(out, name, source=lay.id, op="explode")
        return Result(True, msg + f" 另存为「{nl.name}」。", nl, w, {"features_out": len(out)})
    return _inplace(store, lay, out, msg, w, {"features_out": len(out)})


def make_custom_operator(spec: dict) -> Callable:
    """把「自定义算子」包装成和其它算子一样签名的函数。

    生成物本身只关心 `op(gdf, args) -> (GeoDataFrame|None, 说明)`，
    图层解析、CRS 校验、结果入库、warnings 这些脏活都留在引擎侧，
    这样模型写出来的算子能和内置算子平等地被规划器调用。
    """
    from . import custom_ops

    def _run(store: Store, layer=None, **args) -> Result:
        lay = store.resolve(layer)
        out_name = args.pop("name", None)
        # 覆盖写入已有图层：spec 里声明 inplace=true 时，参数 target / target_layer /
        # layer2 指向的就是要被替换的图层；算子返回的结果直接写回它，不新建图层。
        # 老版本生成、还没写 inplace 的工具，按「描述明确说覆盖/写回目标 + 有 layer2」
        # 兼容识别，避免用户已经保存的工具因为缺少新字段而偷偷多建一层。
        inplace = bool(spec.get("inplace"))
        if not inplace and "layer2" in (spec.get("params") or {}):
            inplace = bool(re.search(
                r"覆盖|写回|写入目标|更新目标|替换目标",
                str(spec.get("desc") or "") + " " + str(spec.get("title") or "")))
        target_ref = (args.get("target") or args.get("target_layer")
                      or args.get("layer2")) if inplace else None
        if inplace:
            # 覆盖写入的默认语义是先替换目标内容；要追加必须显式传 replace=false。
            args.setdefault("replace", True)
        # 参数里若是别的图层名，就地换成它的 GeoDataFrame ——
        # 这样「面内道路总长」这类跨图层算法也能写成一个算子
        for key in ("other", "mask", "layer2", "join_layer"):
            v = args.get(key)
            if isinstance(v, str):
                other = store.get(v)
                if other is not None:
                    # 传副本：自定义算子可能原地改 gdf，不能污染 store 里的原图层
                    args[key] = other.gdf.copy()
        # 同样传副本，守住「原始图层只读」的不变量
        gdf, w = _ensure_crs(lay.gdf.copy())
        out, msg = custom_ops.run_op(spec, gdf, args)
        title = spec.get("title") or spec.get("name")
        if out is not None and inplace and target_ref is not None:
            target = store.resolve(target_ref)
            target.gdf = out
            target._meta = None
            return Result(True, msg or f"「{title}」已覆盖写入「{target.name}」。",
                          target, w, {"inplace": True, "target_id": target.id,
                                      "features_out": len(out), "custom": spec["name"]})
        if out is None:
            return Result(True, msg or f"「{title}」执行完成。", None, w, {"custom": spec["name"]})
        nl = store.add(out, out_name or f"{lay.name}_{title}", source=lay.id, op=spec["name"])
        return Result(True, msg or f"「{title}」生成 {len(out)} 个要素。", nl, w,
                      {"features_out": len(out), "custom": spec["name"]})

    _run.__name__ = f"custom_{spec.get('name', 'op')}"
    return _run


#: 就地修改的算子：结果写回原图层（id 不变、面板不多行），旧数据进撤销栈。
#: 传 `name` 才是「另存一份」；流程执行时不再给这几个算子另存副本。
INPLACE_OPS = frozenset({
    "fix_geometry", "field_calc", "shape_metrics", "simplify",
    "reproject", "dedupe", "explode",
})

OPERATIONS: dict[str, Callable] = {
    "create_layer": op_create_layer,
    "place_lookup": op_place_lookup,
    "draw_square": op_draw_square,
    "draw_shape": op_draw_shape,
    "rename_layer": op_rename_layer,
    "describe": op_describe,
    "highlight": op_highlight,
    "buffer": _buffer,
    "clip": _clip,
    "intersect": _intersect,
    "union": _union,
    "erase": _erase,
    "dissolve": _dissolve,
    "reproject": _reproject,
    "simplify": _simplify,
    "centroid": _centroid,
    "convex_hull": _convex_hull,
    "min_rect": _min_rect,
    "shape_metrics": _shape_metrics,
    "voronoi": _voronoi,
    "grid": _grid,
    "sjoin": _sjoin,
    "nearest": _nearest,
    "filter": _filter,
    "field_calc": _field_calc,
    "area_stats": _area_stats,
    "merge": _merge,
    "dedupe": _dedupe,
    "bbox_select": _bbox_select,
    "fix_geometry": _fix,
    "explode": _explode,
}

# 栅格算子单独一个模块：rasterio 只在真正执行栅格算子时才导入，
# 纯矢量流程的启动时间和依赖不受影响。
from .raster_ops import OPERATIONS as _RASTER_OPERATIONS  # noqa: E402

OPERATIONS.update(_RASTER_OPERATIONS)
