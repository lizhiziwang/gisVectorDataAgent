"""面填充规则回归：重复/重叠入库的宗地不能「放大后变透明」，洞还要是洞。

背景：批量构建会把最多 256 个要素合并进同一条 QPainterPath。Qt 默认是奇偶
填充规则，两块重叠/重复的面会让重叠区穿过偶数条边被判成「洞」——地籍数据里
共边、接边、重复入库太常见，放大后就会出现「有的实心、有的空心」甚至整块消失。
现在统一用非零绕数（`_poly_path()`），同向重叠只会更实心。

用法：.venv\\Scripts\\python.exe tools\\test_poly_fill.py
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

import geopandas as gpd                                        # noqa: E402
from shapely.geometry import MultiPolygon, Polygon             # noqa: E402
from PySide6.QtWidgets import QApplication                     # noqa: E402

FAILS: list[str] = []

FILL = (138, 106, 79)      # #8a6a4f 实心填充
PAPER = (247, 245, 238)    # 地图底色（没填）


def check(name: str, got, want=True) -> None:
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(app, times: int = 3, delay: float = 0.0) -> None:
    for _ in range(times):
        app.processEvents()
        if delay:
            time.sleep(delay)


def rect(x, y, w=0.001, h=0.002) -> list:
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]     # 逆时针


def color_at(win, lon: float, lat: float):
    img = win.map.grab().toImage()
    pt = win.map.lonlat_to_screen(lon, lat)
    if pt is None:
        return None
    c = img.pixelColor(int(pt.x()), int(pt.y()))
    return (c.red(), c.green(), c.blue())


def filled(rgb) -> bool:
    return rgb is not None and rgb[0] < 200 and rgb[2] < 160


def main() -> int:
    from native.app import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1100, 760)
    win.show()
    pump(app, 5)

    a = Polygon(rect(117.120, 27.830))                  # 普通单个面
    b = Polygon(rect(117.124, 27.830))                  # 重复入库（同一几何两份）
    c1 = Polygon(rect(117.128, 27.830))                 # 相邻且部分重叠
    c2 = Polygon(rect(117.1285, 27.8305))
    hole = rect(117.1336, 27.8304, 0.0008, 0.0008)[::-1]   # 规范洞：方向与外壳相反
    d = Polygon(rect(117.133, 27.8298, 0.002, 0.003), [hole])

    gdf = gpd.GeoDataFrame(
        {"t": ["a", "b", "b", "c", "c", "d"]},
        geometry=[MultiPolygon([g]) for g in (a, b, b, c1, c2, d)],
        crs="EPSG:4326")
    lay = win.store.add(gdf, "重叠测试", source="导入:test.gdb")
    win.apply_layer_style(lay.id, {"fill_color": "#8a6a4f", "fill_opacity": 100,
                                   "stroke_color": "#8a6a4f", "stroke_opacity": 100})
    win.refresh_layers(fit=True)
    pump(app, 60, 0.02)

    print("[1] 全图视图：普通面 / 重复面 / 重叠交集都实心，洞是空的")
    check("普通面实心", filled(color_at(win, 117.1205, 27.831)), True)
    check("重复入库的面实心", filled(color_at(win, 117.1245, 27.831)), True)
    check("重叠交集实心", filled(color_at(win, 117.1287, 27.8312)), True)
    check("洞外实心", filled(color_at(win, 117.1332, 27.8302)), True)
    check("洞里是底图（没填）", filled(color_at(win, 117.1339, 27.8308)), False)

    print("[2] 放大到街区级：重面/重叠面不能变成空心")
    win.map.fit_bounds(117.1195, 27.8295, 117.1345, 27.8335)
    pump(app, 60, 0.02)
    zoom_a = color_at(win, 117.1205, 27.831)
    zoom_b = color_at(win, 117.1245, 27.831)
    zoom_i = color_at(win, 117.1287, 27.8312)
    zoom_h = color_at(win, 117.1339, 27.8308)
    print(f"      单个={zoom_a} 重复={zoom_b} 交集={zoom_i} 洞里={zoom_h}")
    check("放大后普通面仍实心", filled(zoom_a), True)
    check("放大后重复面仍实心", filled(zoom_b), True)
    check("放大后重叠交集仍实心", filled(zoom_i), True)
    check("放大后洞仍然空着", filled(zoom_h), False)

    print("[3] 面路径统一用非零绕数（MapView._poly_path）")
    from PySide6.QtCore import Qt as _Qt
    from native.mapview import MapView as _MV
    check("_poly_path 的填充规则", _MV._poly_path().fillRule(), _Qt.WindingFill)
    import numpy as np
    import shapely
    from native.vectorstream import _path_polys
    dup = np.array([a, b, b], dtype=object)
    pp, _pb = _path_polys(dup, np.arange(3), shapely.get_parts, shapely.get_rings,
                         shapely.get_coordinates, shapely.get_num_coordinates,
                         _MV._project_arr)
    check("流式构建器建出的面路径也是非零绕数",
          pp[0].fillRule() if pp else None, _Qt.WindingFill)

    print("[4] 源文件图层（provider / 流式渲染）同样不能空心")
    gpkg = ROOT / "tmp" / "poly_fill_src.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    src = gpd.GeoDataFrame(
        {"t": ["a", "b", "b", "c", "c", "d"]},
        geometry=[MultiPolygon([g]) for g in (a, b, b, c1, c2, d)],
        crs="EPSG:4326")
    src.to_file(str(gpkg), driver="GPKG", layer="parcels")
    plat = win.store.add_source(str(gpkg), "源文件宗地", layer="parcels")
    from native.mapview import _stream_enabled as _stream_on
    check("源文件图层走流式渲染", bool(_stream_on(plat)), True)
    win.apply_layer_style(plat.id, {"fill_color": "#8a6a4f", "fill_opacity": 100,
                                    "stroke_color": "#8a6a4f", "stroke_opacity": 100})
    win.toggle_visible(lay.id, False)
    win.refresh_layers(fit=True)
    pump(app, 80, 0.02)
    check("流式图层：重复面实心", filled(color_at(win, 117.1245, 27.831)), True)
    check("流式图层：重叠交集实心", filled(color_at(win, 117.1287, 27.8312)), True)
    win.map.fit_bounds(117.1195, 27.8295, 117.1345, 27.8335)
    pump(app, 80, 0.02)
    check("流式图层放大后仍实心", filled(color_at(win, 117.1245, 27.831)), True)
    gpkg.unlink(missing_ok=True)

    win.close()
    win.deleteLater()
    pump(app)
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
