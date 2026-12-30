"""流程设计器右下角「Agent 搭流程」输入区：多行、回车发送、可上下拖高。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame, QTextEdit  # noqa: E402

import native.flow_design as fd  # noqa: E402
from app.engine import Store  # noqa: E402
from native.flow_design import FlowDesignDialog, FlowChatInput  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK  ' if ok else '!!  '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(n=8):
    for _ in range(n):
        app.processEvents()


def key(widget, code, mods=Qt.NoModifier):
    ev = QKeyEvent(QEvent.KeyPress, code, mods)
    app.sendEvent(widget, ev)


def drag(handle, dy):
    c = handle.mapToGlobal(handle.rect().center())
    handle.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(3, 3),
                                       QPointF(c.x(), c.y()), Qt.LeftButton,
                                       Qt.LeftButton, Qt.NoModifier))
    handle.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(3, 3),
                                      QPointF(c.x(), c.y() + dy), Qt.NoButton,
                                      Qt.LeftButton, Qt.NoModifier))
    handle.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(3, 3),
                                         QPointF(c.x(), c.y() + dy), Qt.LeftButton,
                                         Qt.NoButton, Qt.NoModifier))
    pump(4)


def main() -> int:
    real_load, real_save = fd.load_cfg, fd.save_cfg
    store, saves = {}, []
    base = dict(real_load())

    def fake_load():
        cfg = dict(base)
        cfg.pop("flow_chat_input_height", None)
        cfg.update(store)
        return cfg

    def fake_save(cfg):
        saves.append(dict(cfg))
        store.clear()
        store.update(cfg)

    fd.load_cfg, fd.save_cfg = fake_load, fake_save
    try:
        dlg = FlowDesignDialog(store=Store())
        dlg.resize(1296, 839)
        dlg.show()
        pump(12)
        tin = dlg.chat_input

        print("[1] 是多行输入框，不再是单行")
        check("控件类型", isinstance(tin, FlowChatInput), True)
        check("是多行文本框", isinstance(tin, QTextEdit), True)
        check("默认高度 64", tin.height(), 64)
        check("外层是圆角 composer", tin.parentWidget().objectName(), "flowComposer")
        check("composer 在对话框里", tin.parentWidget().parent() is not None, True)
        check("发送键在 composer 里",
              dlg.btn_send.parent() is tin.parentWidget(), True)
        check("有拖高把手", dlg.chat_handle.isVisible(), True)
        check("把手光标是上下箭头", dlg.chat_handle.cursor().shape(), Qt.SizeVerCursor)
        check("把手在输入框上方",
              dlg.chat_handle.mapTo(dlg, dlg.chat_handle.rect().bottomLeft()).y()
              <= tin.mapTo(dlg, tin.rect().topLeft()).y(), True)

        print("[2] 多行文本能进能出")
        tin.setPlainText("第一行\n第二行")
        pump(4)
        check("换行保留", tin.toPlainText(), "第一行\n第二行")

        print("[3] Enter 发送、Shift+Enter 换行")
        sent = []
        tin.submitted.connect(lambda: sent.append(1))
        tin.clear()
        tin.setPlainText("给地块做缓冲区")
        pump(4)
        got = []
        orig_send = dlg.send_chat

        def fake_send():
            got.append(" ".join(tin.toPlainText().split()))

        tin.textChanged.connect(lambda: None)
        dlg.send_chat = fake_send
        # submitted 连的是建控件时绑定的方法，这里直接检查信号有没有发出来
        key(tin, Qt.Key_Return)
        pump(2)
        check("Enter 触发了 submitted", len(sent), 1)
        check("Enter 没往输入框里塞换行", "\n" not in tin.toPlainText(), True)
        key(tin, Qt.Key_Return, Qt.ShiftModifier)
        pump(2)
        check("Shift+Enter 不提交", len(sent), 1)
        check("Shift+Enter 插入换行", "\n" in tin.toPlainText(), True)
        dlg.send_chat = orig_send

        print("[4] 没配 Agent 时回车给出提示（整条发送链路是通的）")
        dlg.planner = None
        tin.setPlainText("随便说点需求")
        pump(2)
        key(tin, Qt.Key_Return)
        pump(4)
        text = dlg.chat_log.toPlainText()
        check("日志里出现提示", "当前没有可用的 Agent" in text, True)
        check("没真发出去就留着文本（方便重试）", tin.toPlainText(), "随便说点需求")

        print("[5] 上下拖改高度、双击回默认、只在松手时落盘")
        saves.clear()
        drag(dlg.chat_handle, -70)          # 往上拖 = 变高
        pump(4)
        check("拖高了", tin.height() >= 120, True)
        check("松手写进配置", store.get("flow_chat_input_height"), tin.height())
        drag(dlg.chat_handle, 900)
        pump(4)
        check("最小 52", tin.height(), 52)
        drag(dlg.chat_handle, -2000)
        pump(4)
        check("最大 260", tin.height(), 260)
        c = dlg.chat_handle.mapToGlobal(dlg.chat_handle.rect().center())
        dlg.chat_handle.mouseDoubleClickEvent(
            QMouseEvent(QEvent.MouseButtonDblClick, QPointF(3, 3), QPointF(c),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        pump(4)
        check("双击回 64", tin.height(), 64)

        print("[6] 重启后按配置恢复，日志区没被压没")
        store["flow_chat_input_height"] = 150
        dlg2 = FlowDesignDialog(store=Store())
        dlg2.resize(1296, 839)
        dlg2.show()
        pump(12)
        check("输入框 150", dlg2.chat_input.height(), 150)
        check("日志区还在", dlg2.chat_log.height() > 80, True)
        store["flow_chat_input_height"] = 9999
        check("越界夹到 260", dlg2._chat_input_height(), 260)
        store["flow_chat_input_height"] = "oops"
        check("坏值回默认 64", dlg2._chat_input_height(), 64)
        dlg2.close()
        dlg.close()
    finally:
        fd.load_cfg, fd.save_cfg = real_load, real_save

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    sys.exit(main())
