"""三维引擎回归：DEM → 地形网格、图层正射贴图、垂直夸张。

用法：.venv/Scripts/python.exe tools/test_terrain3d.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import geopandas as gpd
from shapely.geometry import Point

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.engine import Layer, Store
from app.online_map import online_raster_info, tianditu_terrain_config
from app.raster import RasterLayer, read_info
import native.terrain3d as terrain3d_module
from native.terrain3d import build_scene, build_terrain, pick_dem_layer

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    app = QApplication.instance() or QApplication([])
    dem_info = read_info(ROOT / "samples" / "raster" / "dem.tif")
    img_info = read_info(ROOT / "samples" / "raster" / "image.tif")
    dem = RasterLayer("dem", "DEM 高程", dem_info, source=str(ROOT / "samples" / "raster" / "dem.tif"))
    img = RasterLayer("img", "正射影像", img_info, source=str(ROOT / "samples" / "raster" / "image.tif"))
    road = gpd.read_file(ROOT / "samples" / "道路.geojson")
    pts = gpd.GeoDataFrame({"name": ["A", "B", "C"]},
                           geometry=[Point(104.02, 30.60), Point(104.05, 30.64),
                                     Point(104.08, 30.58)], crs="EPSG:4326")
    roads = Layer(id="roads", name="道路", gdf=road)
    points = Layer(id="points", name="公交站", gdf=pts)

    print("[1] 高程源挑选")
    slope = RasterLayer("slope", "坡度 slope", dem_info, source=str(ROOT / "samples" / "raster" / "dem.tif"))
    check("选浮点单波段 DEM", getattr(pick_dem_layer([img, dem]), "id", None), "dem")
    check("三波段影像不当 DEM", pick_dem_layer([img]), None)
    check("坡度派生栅格不当 DEM", pick_dem_layer([slope]), None)
    check("有 DEM 时压过坡度层", getattr(pick_dem_layer([slope, dem]), "id", None), "dem")

    print("[2] 地形网格")
    terrain = build_terrain(dem, tuple(dem_info.bounds), 64)
    check("网格尺寸", (terrain.nx, terrain.ny), (64, 64))
    check("有高程", terrain.has_dem, True)
    check("高程范围合理", 200.0 < terrain.zmin < terrain.zmax < 1000.0, True)
    check("地形范围不变", tuple(round(v, 6) for v in terrain.extent),
          tuple(round(v, 6) for v in dem_info.bounds))
    verts, idx = terrain.mesh(1.0)
    check("顶点数", verts.shape, (64 * 64, 9))
    check("顶点有限值", bool(np.isfinite(verts).all()), True)
    check("索引范围", (int(idx.min()), int(idx.max())), (0, 64 * 64 - 1))
    check("索引三角形数", len(idx) // 3, (64 - 1) * (64 - 1) * 2)
    check("法线朝上", bool((verts[:, 5] > 0).all()), True)
    v2, _ = terrain.mesh(2.0)
    check("垂直夸张 2 倍", float(v2[:, 2].max() / verts[:, 2].max()), 2.0)
    base = float(verts[:, 2].min()) - 10.0
    skirt = terrain.skirt_mesh(1.0, base)
    check("裙边顶点数", skirt.shape[0], 4 * (64 - 1) * 6)
    check("裙边底边落到地面", float(skirt[:, 2].min()), base)
    boundary = max(float(terrain.h[0, :].max()), float(terrain.h[-1, :].max()),
                   float(terrain.h[:, 0].max()), float(terrain.h[:, -1].max()))
    check("裙边顶部贴住地形", float(skirt[:, 2].max()), boundary)
    check("裙边法线水平", bool(np.allclose(skirt[:, 5], 0.0)
                               and np.any(skirt[:, 3] != 0)
                               and np.any(skirt[:, 4] != 0)), True)

    print("[3] 场景与贴图")
    layers = [dem, img, roads]
    scene = build_scene(layers, {l.id: True for l in layers},
                        terrain_grid=64, drape_long_side=256)
    check("场景不为空", scene is not None, True)
    check("贴图已生成", bool(scene.drape is not None and not scene.drape.isNull()), True)
    check("DEM 不作为贴图源重复叠加", scene.visible_ids, ("dem", "img", "roads"))
    # 影像本身是彩色渐变，贴图中间应该有非零 alpha / 非单色
    mid = scene.drape.pixelColor(scene.drape.width() // 2, scene.drape.height() // 2)
    check("贴图有内容", mid.alpha() > 0, True)
    arr = np.frombuffer(scene.drape.constBits(), dtype=np.uint8)
    check("贴图像素有变化", int(arr[::97].std()) > 0, True)
    # 只有 DEM 时不应该再把它当普通栅格贴一遍
    scene_dem = build_scene([dem], {"dem": True}, terrain_grid=32, drape_long_side=128)
    check("只有 DEM 时贴图全透明",
          scene_dem.drape.pixelColor(64, 64).alpha(), 0)

    print("[4] 点图层也能画到贴图里")
    scene_pts = build_scene([dem, points], {"dem": True, "points": True},
                            terrain_grid=64, drape_long_side=256,
                            vector_budget=5.0)
    check("点图层场景生成", bool(scene_pts and scene_pts.drape), True)

    print("[5] 无 DEM → 平地")
    scene_flat = build_scene([img, roads], {"img": True, "roads": True},
                             terrain_grid=64, drape_long_side=256)
    check("平地场景", bool(scene_flat and not scene_flat.terrain.has_dem), True)
    check("平地 z 全为 0", float(np.max(np.abs(scene_flat.terrain.h))), 0.0)
    check("平地不生成裙边", scene_flat.terrain.skirt_mesh(2.0, -1.0).shape[0], 0)

    print("[6] 回退范围")
    empty = build_scene([], {}, fallback_extent=(104.0, 30.5, 104.1, 30.6),
                        terrain_grid=32)
    check("空图层也能建平地", bool(empty and not empty.terrain.has_dem), True)

    print("[7] 在线底图贴进三维")
    cfg = tianditu_terrain_config()
    check("天地图地形配置", (cfg["method"], cfg["name"]), ("wmts", "天地图地形"))
    check("天地图地形是 _w 且带 tk 占位",
          "/ter_w/" in cfg["url"] and "tk={token}" in cfg["url"], True)
    base = RasterLayer("base", "天地图地形", online_raster_info(cfg),
                       source=cfg["url"], op="online", online=cfg)
    orig_online = terrain3d_module._render_online_layer

    def fake_online(layer, vp, *args, **kwargs):
        img = QImage(int(vp.width), int(vp.height),
                     QImage.Format_ARGB32_Premultiplied)
        img.fill(QColor(12, 120, 222, 255))
        return img

    terrain3d_module._render_online_layer = fake_online
    try:
        scene_online = build_scene([dem, base], {"dem": True, "base": True},
                                   terrain_grid=32, drape_long_side=128,
                                   vector_budget=0.1)
        check("在线底图进入贴图", bool(scene_online and scene_online.drape), True)
        c = scene_online.drape.pixelColor(scene_online.drape.width() // 2,
                                          scene_online.drape.height() // 2)
        check("在线底图重投影后颜色不变", (c.red(), c.green(), c.blue()),
              (12, 120, 222))
        check("DEM + 在线底图：地球底图 + 局部地形",
              scene_online.globe is not None and scene_online.local_patch, True)
        check("DEM 仍然保留", scene_online.terrain.has_dem, True)
        check("DEM 场景全球底图有在线颜色",
              scene_online.globe_drape is not None
              and scene_online.globe_drape.width() == scene_online.globe_drape.height() * 2, True)

        # 全球底图 + 本地矢量：矢量必须作为球面上的局部高清贴图出现，
        # 不能把三维基础退回一块悬空平地。
        scene_local = build_scene([base, roads], {"base": True, "roads": True},
                                  fallback_extent=(103.0, 29.0, 119.0, 31.0),
                                  terrain_grid=32, drape_long_side=128,
                                  vector_budget=1.0)
        check("在线底图 + 本地矢量 → 球体",
              scene_local.globe is not None, True)
        check("在线底图 + 本地矢量 → 局部贴图叠加",
              scene_local.local_patch, True)
        check("局部贴图仍为平地", not scene_local.terrain.has_dem, True)
        check("局部贴图有底图颜色",
              bool(scene_local.drape)
              and scene_local.drape.pixelColor(10, 10).alpha() > 0, True)
        check("全球底图与局部贴图同时存在",
              bool(scene_local.globe_drape)
              and scene_local.globe_drape.width()
              == scene_local.globe_drape.height() * 2, True)

        # 两阶段构建：先出的本地场景不等在线瓦片，但球体/局部要素必须具备；
        # 在线底图由第二阶段补上，不能因为天地图超时把三维首帧一直卡住。
        scene_quick = build_scene([base, roads], {"base": True, "roads": True},
                                  fallback_extent=(103.0, 29.0, 119.0, 31.0),
                                  terrain_grid=32, drape_long_side=128,
                                  vector_budget=1.0,
                                  include_online=False)
        check("两阶段首帧先把本地要素贴到球体",
              scene_quick is not None and scene_quick.globe is not None
              and scene_quick.local_patch, True)
        check("两阶段首帧不等在线全球底图",
              scene_quick.globe_drape is None, True)
        check("两阶段首帧本地贴图已生成",
              bool(scene_quick.drape), True)
        scene_pure_quick = build_scene(
            [base], {"base": True},
            fallback_extent=(103.0, 29.0, 119.0, 31.0),
            terrain_grid=32, drape_long_side=128, vector_budget=0.1,
            include_online=False)
        check("纯球体首帧也不等在线底图",
              scene_pure_quick is not None
              and scene_pure_quick.globe is not None
              and scene_pure_quick.globe_drape is None, True)
        pv, pi = scene_local.terrain.globe_mesh(
            scene_local.globe.radius, scene_local.terrain.extent, 1.0, 60.0)
        center = scene_local.terrain.extent
        lon0, lat0 = 0.5 * (center[0] + center[2]), 0.5 * (center[1] + center[3])
        gv, gi = scene_local.globe.mesh(lon0, lat0)
        check("局部贴图落在球面上",
              bool(np.all(np.linalg.norm(
                  pv[:, 0:3] + np.array([0.0, 0.0, scene_local.globe.radius]),
                  axis=1) > scene_local.globe.radius)), True)
        check("球面局部贴图顶点有限值", bool(np.isfinite(pv).all()), True)
        check("球面局部贴图法线朝外",
              bool((np.sum(pv[:, 0:3] * pv[:, 3:6], axis=1) > 0).all()), True)
        check("全球底图对齐到局部中心",
              -5000.0 < float(gv[:, 2].max()) <= 1.0, True)

        # 没有 DEM、只有在线底图时，三维基础应该是球体，而不是一块悬空矩形。
        scene_globe = build_scene([base], {"base": True},
                                  fallback_extent=(104.0, 30.5, 104.1, 30.6),
                                  terrain_grid=32, drape_long_side=128,
                                  vector_budget=0.1)
        check("无 DEM 只有在线底图 → 球体", scene_globe.globe is not None, True)
        check("球体模式没有 DEM", not scene_globe.terrain.has_dem, True)
        check("球体贴图严格 2:1",
              scene_globe.drape.width(), scene_globe.drape.height() * 2)
        gc = scene_globe.drape.pixelColor(scene_globe.drape.width() // 2,
                                          scene_globe.drape.height() // 2)
        check("球体贴图有在线底图颜色", (gc.red(), gc.green(), gc.blue()),
              (12, 120, 222))
        gv, gi = scene_globe.globe.mesh()
        radius = scene_globe.globe.radius
        r = np.sqrt(gv[:, 0] ** 2 + gv[:, 1] ** 2 + gv[:, 2] ** 2)
        check("球体顶点都在半径上", bool(np.allclose(r, radius, rtol=1e-5)), True)
        check("球体法线朝外", bool((np.sum(gv[:, 0:3] * gv[:, 3:6], axis=1) > 0).all()), True)
        check("球体 UV 在 0..1", (float(gv[:, 6].min()), float(gv[:, 6].max()),
                                  float(gv[:, 7].min()), float(gv[:, 7].max())),
              (0.0, 1.0, 0.0, 1.0))
        check("球体索引覆盖全部顶点", (int(gi.min()), int(gi.max())),
              (0, gv.shape[0] - 1))
    finally:
        terrain3d_module._render_online_layer = orig_online

    print("[8] 默认底图不挡后续背景算子")
    store = Store()
    store.add(road, "道路")
    b = store.add_raster(online_raster_info(cfg), "天地图地形",
                         op="online", online=cfg)
    store.reorder([b.id])
    bg = store.add(road, "道路缓冲区", op="buffer")
    check("默认底图仍是最底层", list(store.layers)[0], b.id)
    check("新背景算子压在底图上面", list(store.layers)[1], bg.id)

    app.quit()
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
