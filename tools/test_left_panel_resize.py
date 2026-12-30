"""左栏宽度可拖拽：默认 272、拖拽改宽、双击回默认、重启记得住、夹在范围内。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import native.app as app_mod  # noqa: E402
from native.app import MainWindow  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = got == want
    print(f"  {'OK  ' if ok else '!!  '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(n=10):
    for _ in range(n):
        app.processEvents()


def drag(handle, dx):
    """模拟按住左键横向拖动 dx 像素（dx>0 = 往右）。"""
    hx = handle.mapToGlobal(handle.rect().center()).x()
    hy = handle.mapToGlobal(handle.rect().center()).y()
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(3, 20), QPointF(hx, hy),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    handle.mousePressEvent(press)
    move = QMouseEvent(QEvent.MouseMove, QPointF(3, 20), QPointF(hx + dx, hy),
                       Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    handle.mouseMoveEvent(move)
    release = QMouseEvent(QEvent.MouseButtonRelease, QPointF(3, 20),
                          QPointF(hx + dx, hy), Qt.LeftButton, Qt.NoButton,
                          Qt.NoModifier)
    handle.mouseReleaseEvent(release)
    pump(4)


def main() -> int:
    real_load, real_save = app_mod.load_cfg, app_mod.save_cfg
    store = {}

    def fake_load():
        cfg = dict(real_load())
        # 真实 settings.json 里可能已经有用户自己拖出来的宽度，测试要独立：
        # 先去掉，再叠加测试自己的 store。
        cfg.pop("left_panel_width", None)
        cfg.update(store)
        return cfg

    def fake_save(cfg):
        store.clear()
        store.update(cfg)

    app_mod.load_cfg, app_mod.save_cfg = fake_load, fake_save
    try:
        win = MainWindow()
        win.resize(1400, 880)
        win.show()
        pump(14)

        print("[1] 默认宽度与把手")
        check("左栏默认 272", win.left_panel.width(), 272)
        check("把手在左栏右边", win.left_handle.isVisible(), True)
        check("把手绑的是左栏", win.left_handle._panel_ref is win.left_panel, True)
        check("光标是左右箭头", win.left_handle.cursor().shape(), Qt.SizeHorCursor)
        check("提示写了左栏", "左栏" in win.left_handle.toolTip(), True)
        check("地图还在", win.map.isVisible(), True)

        print("[2] 往右拖 = 变宽，松手记住")
        drag(win.left_handle, 80)
        pump(4)
        check("宽度 +80", win.left_panel.width(), 352)
        check("写进配置", store.get("left_panel_width"), 352)

        print("[3] 往左拖 = 变窄")
        drag(win.left_handle, -60)
        pump(4)
        check("宽度 -60", win.left_panel.width(), 292)

        print("[4] 夹在范围内")
        win.left_handle._set_width(9999)
        check("最大 520", win.left_panel.width(), win.LEFT_MAX_W)
        check("地图没被挤没", win.map.width() > 300, True)
        win.left_handle._set_width(1)
        check("最小 232", win.left_panel.width(), win.LEFT_MIN_W)
        check("地图变宽", win.map.width() > 300, True)

        print("[5] 双击把手回默认")
        hx = win.left_handle.mapToGlobal(win.left_handle.rect().center())
        dbl = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(3, 20), QPointF(hx),
                          Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        win.left_handle.mouseDoubleClickEvent(dbl)
        pump(4)
        check("回到 272", win.left_panel.width(), 272)
        check("配置也回到 272", store.get("left_panel_width"), 272)

        print("[6] 重启后按配置恢复")
        store["left_panel_width"] = 400
        win2 = MainWindow()
        win2.resize(1400, 880)
        win2.show()
        pump(12)
        check("左栏 400", win2.left_panel.width(), 400)
        win2.close()

        print("[7] 坏值/越界值当默认或夹紧")
        store["left_panel_width"] = 9999
        check("读出来夹到 520", win2._left_width(), 520)
        store["left_panel_width"] = "oops"
        check("坏值回默认", win2._left_width(), 272)
        store.pop("left_panel_width", None)

        print("[8] 窗口最小宽度跟着左栏走")
        win.left_handle._set_width(480)
        win._sync_min_window_width()
        check("最小宽度含 480", win.minimumWidth() >= 480 + 320 + 40, True)
        win.close()
    finally:
        app_mod.load_cfg, app_mod.save_cfg = real_load, real_save

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    sys.exit(main())
