"""三维场景构建 / 出图性能基准。

用法：
    .venv\\Scripts\\python.exe tools\\bench_scene3d.py
    .venv\\Scripts\\python.exe tools\\bench_scene3d.py --polygons 20000 --grid 256 --drape 1024
    .venv\\Scripts\\python.exe tools\\bench_scene3d.py --no-gl       # 只测数据构建

默认会先跑数据构建；桌面会话下再起一个真 GL 窗口测单帧抓取（含回读）。
offscreen 平台自动跳过 GL 部分。
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import geopandas as gpd
import shapely

from PySide6.QtWidgets import QApplication

from app.engine import Layer
from app.raster import RasterLayer, read_info
from native.terrain3d import build_scene, build_terrain


def timed(label: str, fn):
    t0 = time.perf_counter()
    out = fn()
    print(f"  {label}: {(time.perf_counter() - t0) * 1000:.1f} ms")
    return out


def make_polygons(extent, n: int) -> Layer:
    rng = np.random.default_rng(0)
    x0, y0, x1, y1 = extent
    xs = rng.uniform(x0, x1, n)
    ys = rng.uniform(y0, y1, n)
    geoms = shapely.box(xs, ys, xs + 0.0008, ys + 0.0008)
    gdf = gpd.GeoDataFrame({"id": np.arange(n, dtype=np.int32)},
                           geometry=geoms, crs="EPSG:4326")
    return Layer(id="bench_poly", name=f"基准面 {n}", gdf=gdf)


def bench_gl(dem, img, road, extent, grid, drape):
    if QApplication.platformName() in ("offscreen", "minimal"):
        print("  GL: 跳过（当前平台不提供 OpenGL 上下文）")
        return
    from PySide6.QtTest import QTest
    from native.mapview3d import Map3DView

    view = Map3DView()
    view.resize(1200, 800)
    view.show()
    QTest.qWait(200)
    if not view.isValid():
        print("  GL: 跳过（QOpenGLWidget 上下文创建失败）")
        view.close()
        return
    layers = [dem, img, road]
    view.set_layers(layers, {l.id: True for l in layers}, fallback_extent=extent)
    view.rebuild()
    QTest.qWait(300)
    if not view.scene_model():
        print("  GL: 场景没构建出来")
        view.close()
        return
    samples = []
    for k in range(15):
        view._yaw += 3.0
        t0 = time.perf_counter()
        view.grabFramebuffer()
        samples.append(time.perf_counter() - t0)
    print(f"  GL 1200x800 抓帧: 中位 {statistics.median(samples) * 1000:.2f} ms"
          f"（{min(samples) * 1000:.2f}–{max(samples) * 1000:.2f} ms，含回读）")
    view.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--polygons", type=int, default=20000)
    ap.add_argument("--grid", type=int, default=256)
    ap.add_argument("--drape", type=int, default=1024)
    ap.add_argument("--no-gl", action="store_true")
    args = ap.parse_args()

    app = QApplication.instance() or QApplication([])
    dem_info = read_info(ROOT / "samples" / "raster" / "dem.tif")
    img_info = read_info(ROOT / "samples" / "raster" / "image.tif")
    dem = RasterLayer("dem", "DEM 高程", dem_info,
                      source=str(ROOT / "samples" / "raster" / "dem.tif"))
    img = RasterLayer("img", "正射影像", img_info,
                      source=str(ROOT / "samples" / "raster" / "image.tif"))
    road = Layer(id="road", name="道路",
                 gdf=gpd.read_file(ROOT / "samples" / "道路.geojson"))
    extent = tuple(dem_info.bounds)

    print("[1] 示例数据构建")
    timed("build_scene（DEM+影像+道路）",
          lambda: build_scene([dem, img, road],
                              {"dem": True, "img": True, "road": True},
                              terrain_grid=args.grid, drape_long_side=args.drape))
    terrain = timed(f"build_terrain（{args.grid} 网格）",
                    lambda: build_terrain(dem, extent, args.grid))
    timed(f"mesh（{args.grid} 网格）", lambda: terrain.mesh(2.0))

    print(f"[2] {args.polygons} 个面图层的贴图构建")
    big = make_polygons(extent, args.polygons)
    timed("build_scene（矢量贴图）",
          lambda: build_scene([dem, img, big],
                              {"dem": True, "img": True, "big": True},
                              terrain_grid=args.grid, drape_long_side=args.drape))

    if not args.no_gl:
        print("[3] OpenGL 出图")
        bench_gl(dem, img, road, extent, args.grid, args.drape)

    app.quit()
    print("\n说明：三维旋转/缩放只重画 GPU，不重新跑 build_scene；")
    print("      切换显隐/样式才会重建贴图。C++ 后备的取舍见 README「三维场景」一节。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
