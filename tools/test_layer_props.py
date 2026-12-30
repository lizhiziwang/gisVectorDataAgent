"""图层属性弹窗回归：右键菜单入口、只读信息、字段统计、复制、栅格分支。

用法：.venv\\Scripts\\python.exe tools\\test_layer_props.py
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(app, seconds: float = 0.3) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def main() -> int:
    from PySide6.QtWidgets import QApplication

    from app.engine import Store
    from native.dialogs import LayerPropertiesDialog

    app = QApplication.instance() or QApplication([])

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import Point

    gdf = gpd.GeoDataFrame(
        {"名称": ["甲", "乙", None], "人口": [10, 20, 30],
         "类别": ["工业", "工业", "商业"]},
        geometry=[Point(116.1, 39.9), Point(116.2, 40.0), Point(116.3, 40.1)],
        crs="EPSG:4326")
    store = Store()
    lay = store.add(gdf, "测试地块", source="导入:测试.shp", op="")

    print("[1] 弹窗内容：基本信息 / 范围 / 来源 / 字段")
    dlg = LayerPropertiesDialog(lay, None, store=store)
    check("标题带图层名", dlg.windowTitle(), "图层属性 · 测试地块")
    text = dlg.summary_text()
    check("有名称", "名称：测试地块" in text, True)
    check("有图层 ID", f"图层 ID：{lay.id}" in text, True)
    check("类型是矢量", "类型：矢量图层" in text, True)
    check("几何类型是点", "几何类型：点" in text, True)
    check("要素数 3", "要素数：3 个" in text, True)
    check("坐标系有 EPSG", "坐标系：EPSG:4326" in text, True)
    check("有原始范围", "116.100000, 39.900000" in text, True)
    check("有经纬度跨度", "经度跨度" in text, True)
    check("来源可追溯", "导入:测试.shp" in text, True)
    check("生成方式写导入", "导入数据" in text, True)

    check("字段表先列出名字", dlg.fields_table.rowCount(), 3)
    check("字段名第一个是名称", dlg.fields_table.item(0, 0).text(), "名称")

    print("[2] 后台统计填完类型/非空/唯一值")
    pump(app, 1.2)
    rows = {}
    for r in range(dlg.fields_table.rowCount()):
        rows[dlg.fields_table.item(r, 0).text()] = (
            dlg.fields_table.item(r, 1).text(),
            dlg.fields_table.item(r, 2).text(),
            dlg.fields_table.item(r, 3).text())
    check("文本列类型", rows.get("名称", ("",))[0], "文本")
    check("整数列类型", rows.get("人口", ("",))[0], "整数")
    check("名称非空 2（空值不算）", rows.get("名称", ("", "", ""))[1], "2")
    check("类别唯一值 2", rows.get("类别", ("", "", ""))[2], "2")
    check("统计完有提示", "个字段" in dlg.fields_hint.text(), True)
    check("摘要里也带字段", "[字段]" in dlg.summary_text(), True)

    print("[3] 复制到剪贴板")
    dlg._copy()
    clip = QApplication.clipboard().text()
    check("剪贴板里有图层名", "图层属性 · 测试地块" in clip, True)
    check("剪贴板里有坐标系", "EPSG:4326" in clip, True)
    check("给了反馈", dlg.copy_hint.text(), "已复制到剪贴板")

    print("[4] 空图层 / 无字段 / 未定义坐标系也不崩")
    from app.engine import op_create_layer
    empty = op_create_layer(store, name="空面", geom="polygon").layer
    dlg2 = LayerPropertiesDialog(empty, None, store=store)
    t2 = dlg2.summary_text()
    check("空图层要素 0", "要素数：0 个" in t2, True)
    check("空图层几何类型仍显示面", "几何类型：面" in t2, True)
    dlg2.deleteLater()

    print("[5] 右键菜单里有「属性…」，点击打开弹窗")
    from native.app import MainWindow
    win = MainWindow()
    win.resize(1200, 800)
    win.show()
    pump(app, 0.5)
    lay = win.store.add(gdf.copy(), "菜单地块")
    win.refresh_layers()
    pump(app, 0.2)

    opened: dict = {}
    orig_ctor = __import__("native.app", fromlist=["LayerPropertiesDialog"]).LayerPropertiesDialog

    class FakeDlg:
        def __init__(self, layer, parent=None, store=None):
            opened["name"] = layer.name
            opened["store"] = store is not None

        def exec(self):
            opened["exec"] = True
            return 0

    import native.app as app_mod
    app_mod.LayerPropertiesDialog = FakeDlg
    try:
        win.open_layer_properties(lay.id)
    finally:
        app_mod.LayerPropertiesDialog = orig_ctor
    check("弹窗拿到正确图层", opened.get("name"), "菜单地块")
    check("弹窗能拿到 store", opened.get("store"), True)
    check("确实显示了", opened.get("exec"), True)

    # 菜单动作本身的文案（不 exec 菜单，构造一份看条目）
    menu = win._layer_menu_actions(lay.id) if hasattr(win, "_layer_menu_actions") else None
    if menu is not None:
        labels = [a.text() for a in menu.actions() if a.text()]
        check("菜单第一项是缩放到图层", labels[0], "缩放到图层")
        check("菜单里有属性…", "属性…" in labels, True)
        check("属性和属性表是两项", ("属性…" in labels and "属性表" in labels), True)
        menu.deleteLater()

    print("[6] 真实弹窗渲染一帧（不改数据）")
    real = LayerPropertiesDialog(win.store.get(lay.id), win, store=win.store)
    pump(app, 0.6)
    real.grab().save(str(ROOT / "tmp" / "shot_layer_props.png"))
    check("截图落盘", (ROOT / "tmp" / "shot_layer_props.png").exists(), True)
    real.close()
    real.deleteLater()

    print("[7] 栅格图层：行列 / 波段 / 驱动，不显示字段表")
    class FakeRaster:
        is_raster = True
        id = "R1"
        name = "影像"
        color = "#000000"
        source = "导入:影像.tif"
        parent = ""
        op = "import"
        created_at = time.time()
        style = {"stretch": "minmax"}
        _gdf = None
        source_path = None
        cache_path = None
        db_spec = None
        wgs_bounds = None

        def meta(self, with_invalid=False):
            return {"id": "R1", "name": "影像", "color": "#000000", "count": 1,
                    "geomType": "Raster", "crs": "EPSG:32650",
                    "crsName": "WGS 84 / UTM zone 50N",
                    "bounds": [500000.0, 4420000.0, 501000.0, 4421000.0],
                    "fields": [], "source": self.source, "parent": "", "op": "import",
                    "raster": {"width": 512, "height": 256, "bands": 3,
                               "dtype": "uint8", "driver": "GTiff",
                               "overviews": [], "online": None}}

    ras = LayerPropertiesDialog(FakeRaster(), None, store=store)
    t7 = ras.summary_text()
    check("标题是栅格", ras.windowTitle(), "图层属性 · 影像")
    check("摘要写栅格", "栅格图层" in ras._subtitle(), True)
    check("尺寸行", "尺寸：512 × 256 像素" in t7, True)
    check("波段行", "波段：3" in t7, True)
    check("数据类型行", "数据类型：uint8" in t7, True)
    check("驱动行", "驱动：GTiff" in t7, True)
    check("坐标系照实显示", "EPSG:32650" in t7, True)
    check("投影坐标能换算出经纬度", "经纬度范围" in t7, True)
    check("字段表隐藏", ras.fields_box.isVisible(), False)
    ras.deleteLater()

    print("[8] 在线底图（天地图 WMTS）：不显示 0 × 0，改显示服务/地址/缩放级别")
    class FakeOnline(FakeRaster):
        id = "R2"
        name = "天地图"
        source = "https://t0.tianditu.gov.cn/img_c/wmts?tk=SECRET"
        op = "online"
        style = {"stretch": "percentile", "resampling": "bilinear"}

        def meta(self, with_invalid=False):
            url = self.source
            return {"id": "R2", "name": "天地图", "color": "#000000", "count": 1,
                    "geomType": "Raster", "crs": "Web Mercator (EPSG:3857)",
                    "crsName": "Web Mercator (EPSG:3857)",
                    "bounds": [-20037508.34, -20037508.34,
                               20037508.34, 20037508.34],
                    "fields": [], "source": url, "parent": "", "op": "online",
                    "online": {"method": "wmts", "url": url, "name": "天地图",
                               "min_zoom": 1, "max_zoom": 18, "token_key": "tk"},
                    "raster": {"width": 0, "height": 0, "bands": 3,
                               "dtype": "uint8", "driver": "WMTS（瓦片模板）",
                               "overviews": [], "online": {"method": "wmts", "url": url,
                                                            "name": "天地图"}}}

    dio = LayerPropertiesDialog(FakeOnline(), None, store=store)
    t8 = dio.summary_text()
    check("摘要写在线底图", "在线底图" in dio._subtitle(), True)
    check("类型是在线底图", "类型：在线底图" in t8, True)
    check("不显示 0 × 0", "0 × 0" in t8, False)
    check("服务写 WMTS", "服务：WMTS（瓦片模板）" in t8, True)
    check("缩放级别", "缩放级别：1 → 18" in t8, True)
    check("地址行", "地址：https://t0.tianditu.gov.cn" in t8, True)
    check("地址里的 token 打码", "tk=***" in t8, True)
    check("不泄露明文密钥", "SECRET" in t8, False)
    check("密钥行说明打码", "密钥：已打码" in t8, True)
    check("含糊的 crs 串也能换算经纬度", "经纬度范围" in t8, True)
    check("生成方式不再裸露 online", "生成方式：在线底图（online）" in t8, True)
    check("字段表隐藏", dio.fields_box.isVisible(), False)
    # 版面：正文进滚动区，按钮常驻
    from PySide6.QtWidgets import QScrollArea
    check("有一个滚动区", len(dio.findChildren(QScrollArea)) >= 1, True)
    dio.deleteLater()

    win.close()
    win.deleteLater()
    pump(app, 0.1)

    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
