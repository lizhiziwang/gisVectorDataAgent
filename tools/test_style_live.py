"""图层样式弹窗：拖动滑块时地图立刻跟着变（不用先点保存），取消能还原。

用法：.venv\\Scripts\\python.exe tools\\test_style_live.py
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
from PySide6.QtWidgets import QApplication, QDialog            # noqa: E402

FAILS: list[str] = []

#: 第一个小面的中心（打样点：看这个像素是实心棕还是浅到看不见）
LON, LAT = 117.1207, 27.8327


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


def sample(win) -> tuple[int, int, int]:
    """打样点在地图上渲染出来的颜色。"""
    img = win.map.grab().toImage()
    pt = win.map.lonlat_to_screen(LON, LAT)
    if pt is None:
        return (-1, -1, -1)
    x, y = int(pt.x()), int(pt.y())
    if not (0 <= x < img.width() and 0 <= y < img.height()):
        return (-2, -2, -2)
    c = img.pixelColor(x, y)
    return (c.red(), c.green(), c.blue())


def solid(rgb) -> bool:
    """实心填充：蓝色分量明显低于白底（14% 的浅棕蓝分量还在 220 以上）。"""
    return rgb[2] < 170 and rgb[0] > 90


def wait_drawn(win, app, seconds: float = 12.0) -> None:
    """等地图像素稳定下来（图层图是异步合成的，抓早了会读到空白帧）。"""
    last, same, end = None, 0, time.time() + seconds
    while time.time() < end:
        for _ in range(5):
            app.processEvents()
            time.sleep(0.01)
        cur = sample(win)
        if cur == last and cur[0] >= 0:
            same += 1
            if same >= 4:
                return
        else:
            same = 0
        last = cur


def main() -> int:
    from native.app import MainWindow
    import native.app as app_mod

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1100, 760)
    win.show()
    pump(app, 5)

    polys = []
    for i in range(10):
        for j in range(10):
            x, y = 117.120 + i * 0.002, 27.832 + j * 0.002
            polys.append(MultiPolygon([Polygon([(x, y), (x + 0.0015, y),
                                               (x + 0.0015, y + 0.0015),
                                               (x, y + 0.0015)])]))
    gdf = gpd.GeoDataFrame({"xiang": [str(i) for i in range(len(polys))]},
                           geometry=polys, crs=None)
    lay = win.store.add(gdf, "sde1dsp_ldtb", source="导入:test.gdb")
    win.refresh_layers(fit=True)
    pump(app, 30, 0.02)
    win.map.invalidate()
    wait_drawn(win, app)

    base = sample(win)
    print(f"[0] 默认 14% 填充：打样点颜色 {base}（浅到几乎等于透明）")
    check("默认看起来是空心", solid(base), False)

    real_cls = app_mod.LayerStyleDialog

    class FakeDlg(real_cls):
        """换掉 exec()：模拟「拖滑块 → 等防抖 → 保存/取消」的操作序列。"""

        result = QDialog.Rejected
        mode = "steady"          # steady: 一次拖到 100；burst: 连拖 30 档
        color = None
        last = None

        def __init__(self, layer, parent=None):
            super().__init__(layer, parent)
            FakeDlg.last = self
            if FakeDlg.color:
                self._colors["fill_color"] = FakeDlg.color
                self._colors["stroke_color"] = FakeDlg.color
                self._refresh_preview()

        def exec(self):
            sl = self._w.get("fill_opacity")
            if sl is not None:
                if FakeDlg.mode == "burst":
                    for v in range(100, 41, -2):        # 30 次快速拖动，不跑事件循环
                        sl.setValue(v)
                else:
                    sl.setValue(100)
            pump(app, 60, 0.02)                         # 让 70ms 防抖定时器落地
            # 不马上返回：让「拖动中」的画面被外面看到
            FakeDlg.previewed = sample(win)
            return FakeDlg.result

    app_mod.LayerStyleDialog = FakeDlg
    try:
        print("[1] 拖到 100% 不点保存，地图就变了；点取消能还原")
        FakeDlg.result = QDialog.Rejected
        FakeDlg.mode = "steady"
        win.open_layer_style(lay.id)
        print(f"      拖动中打样点：{FakeDlg.previewed}")
        check("拖动中地图已经实心", solid(FakeDlg.previewed), True)
        wait_drawn(win, app)
        after_cancel = sample(win)
        check("取消后回到原样", solid(after_cancel), False)
        check("样式没有被改掉", int((lay.style or {}).get("fill_opacity") or 14), 14)

        print("[2] 点保存：地图实心 + 样式落盘 + 图层主色同步")
        FakeDlg.result = QDialog.Accepted
        FakeDlg.color = "#8a6a4f"
        win.open_layer_style(lay.id)
        wait_drawn(win, app)
        saved = sample(win)
        check("保存后打样点是实心棕", solid(saved), True)
        check("样式写回图层", int((lay.style or {}).get("fill_opacity") or 0), 100)
        check("图层主色跟着变", str(lay.color).lower(), "#8a6a4f")

        print("[3] 连续拖动 30 档只重画很少几次（防抖，不然大图层会卡死）")
        calls = {"n": 0}
        orig = win.preview_layer_style

        def counting(lid, st):
            calls["n"] += 1
            orig(lid, st)

        win.preview_layer_style = counting
        FakeDlg.result = QDialog.Accepted
        FakeDlg.mode = "burst"
        win.open_layer_style(lay.id)
        win.preview_layer_style = orig
        check("重画次数远少于拖动次数", calls["n"] < 8, True)
        check("至少重画了一次（预览生效）", calls["n"] >= 1, True)
    finally:
        app_mod.LayerStyleDialog = real_cls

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
