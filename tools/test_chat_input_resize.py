"""对话输入框可以上下拖动改高度：默认 38、夹在 38–320、双击回默认、记住高度。"""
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
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK  ' if ok else '!!  '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(n=8):
    for _ in range(n):
        app.processEvents()


def drag(handle, dy):
    """按住左键上下拖 dy 像素（dy<0 = 往上拖 = 输入框变高）。"""
    c = handle.mapToGlobal(handle.rect().center())
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(3, 3), QPointF(c.x(), c.y()),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    handle.mousePressEvent(press)
    move = QMouseEvent(QEvent.MouseMove, QPointF(3, 3), QPointF(c.x(), c.y() + dy),
                       Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    handle.mouseMoveEvent(move)
    release = QMouseEvent(QEvent.MouseButtonRelease, QPointF(3, 3),
                          QPointF(c.x(), c.y() + dy), Qt.LeftButton, Qt.NoButton,
                          Qt.NoModifier)
    handle.mouseReleaseEvent(release)
    pump(4)


def main() -> int:
    real_load, real_save = app_mod.load_cfg, app_mod.save_cfg
    store = {}
    saves = []

    def fake_load():
        cfg = dict(real_load())
        cfg.pop("chat_input_height", None)      # 不受本机设置影响
        cfg.update(store)
        return cfg

    def fake_save(cfg):
        saves.append(dict(cfg))
        store.clear()
        store.update(cfg)

    app_mod.load_cfg, app_mod.save_cfg = fake_load, fake_save
    try:
        win = MainWindow()
        win.resize(1500, 900)
        win.show()
        pump(14)
        chat = win.chat

        print("[1] 默认高度与把手")
        check("输入框默认 38", chat.input_height(), 38)
        check("把手在输入框上方", chat.input_handle.isVisible(), True)
        check("光标是上下箭头", chat.input_handle.cursor().shape(), Qt.SizeVerCursor)
        check("提示写了输入框", "输入框" in chat.input_handle.toolTip(), True)
        check("把手在输入框上面",
              chat.input_handle.mapTo(chat, chat.input_handle.rect().bottomLeft()).y()
              <= chat.input.mapTo(chat, chat.input.rect().topLeft()).y(), True)

        print("[2] 往上拖 = 变高，松手记住")
        drag(chat.input_handle, -62)
        pump(4)
        check("高度变高", chat.input_height() >= 90, True)
        check("写进配置", store.get("chat_input_height"), chat.input_height())

        print("[3] 往下拖 = 变矮，但不小于 38")
        drag(chat.input_handle, 500)
        pump(4)
        check("最小 38", chat.input_height(), 38)

        print("[4] 拖过头也不超过 320")
        drag(chat.input_handle, -2000)
        pump(4)
        check("最大 320", chat.input_height(), 320)

        print("[5] 双击把手回默认")
        c = chat.input_handle.mapToGlobal(chat.input_handle.rect().center())
        dbl = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(3, 3), QPointF(c),
                          Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        chat.input_handle.mouseDoubleClickEvent(dbl)
        pump(4)
        check("回到 38", chat.input_height(), 38)
        check("配置也回到 38", store.get("chat_input_height"), 38)

        print("[6] 重启后按配置恢复")
        store["chat_input_height"] = 140
        win2 = MainWindow()
        win2.resize(1500, 900)
        win2.show()
        pump(12)
        check("输入框 140", win2.chat.input_height(), 140)
        check("对话框整体没被压没", win2.chat.scroll.height() > 80, True)
        win2.close()

        print("[7] 坏值/越界值夹紧")
        store["chat_input_height"] = 9999
        check("读出来夹到 320", win2._input_height(), 320)
        store["chat_input_height"] = "oops"
        check("坏值回默认", win2._input_height(), 38)

        print("[8] 拖动会发信号（主窗口靠它落盘），但只在松手时落盘一次")
        got = []
        chat.input_resized.connect(got.append)
        saves.clear()
        c = chat.input_handle.mapToGlobal(chat.input_handle.rect().center())
        press = QMouseEvent(QEvent.MouseButtonPress, QPointF(3, 3), QPointF(c),
                            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        chat.input_handle.mousePressEvent(press)
        for dy in (-10, -20, -30, -40):
            mv = QMouseEvent(QEvent.MouseMove, QPointF(3, 3), QPointF(c.x(), c.y() + dy),
                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            chat.input_handle.mouseMoveEvent(mv)
        pump(4)
        check("拖动过程中不写设置", len(saves), 0)
        check("拖动过程中也不发信号", len(got), 0)
        rel = QMouseEvent(QEvent.MouseButtonRelease, QPointF(3, 3),
                          QPointF(c.x(), c.y() - 40), Qt.LeftButton, Qt.NoButton,
                          Qt.NoModifier)
        chat.input_handle.mouseReleaseEvent(rel)
        pump(4)
        check("松手发一次信号", len(got), 1)
        check("信号值就是输入框高度", got[-1], chat.input_height())
        check("松手才写设置", len(saves), 1)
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
