"""右栏标签页：默认对话 + 新建对话 / 新建终端 + 空白页提示 + 消息不串味。"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from native.app import MainWindow, _EmptyConvPage  # noqa: E402
from native.chat import ChatPanel  # noqa: E402
from native.terminal import TerminalPage  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK  ' if ok else '!!  '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(n=8):
    for _ in range(n):
        app.processEvents()


def main() -> int:
    win = MainWindow()
    win.resize(1500, 900)
    win.show()
    pump(14)

    print("[1] 默认只有一个标签：空间分析助手")
    check("标签数", win.conv_tabs.count(), 1)
    check("标签名", win.conv_tabs.tabText(0), "空间分析助手")
    check("默认页就是对话", isinstance(win.conv_stack.widget(0), ChatPanel), True)
    check("win.chat 指向它", win.chat is win._default_chat, True)
    check("默认对话没有关闭按钮",
          win.conv_tabs.tabButton(0, win.conv_tabs.ButtonPosition.RightSide) is None, True)

    print("[2] 点「＋」出一个空白页，提示选对话还是终端")
    win.tab_add.click()
    pump(6)
    check("多了一个标签", win.conv_tabs.count(), 2)
    check("标签名是新标签页", win.conv_tabs.tabText(1), "新标签页")
    empty = win.conv_stack.currentWidget()
    check("当前是空白页", isinstance(empty, _EmptyConvPage), True)
    check("有「新建对话」按钮", empty.chat_btn.text(), "新建对话")
    check("有「新建终端」按钮", empty.term_btn.text(), "新建终端")
    labels = [lb.text() for lb in empty.findChildren(QLabel)]
    check("空白页有说明文字", any("还是空的" in t for t in labels), True)

    print("[3] 选「新建对话」：换成真对话，消息和历史各自独立")
    empty.chat_btn.click()
    pump(8)
    check("标签名变成 对话 2", win.conv_tabs.tabText(1), "对话 2")
    new_chat = win.conv_stack.currentWidget()
    check("是对话面板", isinstance(new_chat, ChatPanel), True)
    check("win.chat 跟着切过去", win.chat is new_chat, True)
    base_bubbles = len(win._default_chat._bubble_frames)
    win.chat.add_user("新对话里的一句话")
    pump(6)
    check("新对话有自己的气泡", len(new_chat._bubble_frames) > 0, True)
    check("默认对话没被塞进这条", len(win._default_chat._bubble_frames), base_bubbles)
    win.history.append({"role": "user", "content": "新对话的历史"})
    check("历史写进新对话", new_chat._conv_history[-1]["content"], "新对话的历史")
    check("默认对话的历史还是空的", len(win._default_chat._conv_history), 0)
    win.history.append({"role": "user", "content": "第二句"})
    win._update_chat_metrics()
    pump(4)
    check("统计只算这个对话自己的轮次", "2 轮" in new_chat.stats.text(), True)

    print("[4] 选「新建终端」：真能跑命令，输出实时进来")
    win.tab_add.click()
    pump(4)
    win.conv_stack.currentWidget().term_btn.click()
    pump(8)
    term = win.conv_stack.currentWidget()
    check("是终端页", isinstance(term, TerminalPage), True)
    check("标签名 终端", win.conv_tabs.tabText(2), "终端")
    check("终端页激活时 win.chat 仍指向默认对话", win.chat is win._default_chat, True)
    end = time.time() + 25
    while time.time() < end and term._init_pending:
        app.processEvents()
        QTest.qWait(20)
    QTest.qWait(300)
    term.run("echo hello-tab-test")
    end = time.time() + 15
    text = ""
    while time.time() < end:
        app.processEvents()
        QTest.qWait(40)
        text = term.screen.plain_text()
        if "hello-tab-test" in text.split("echo hello-tab-test", 1)[-1]:
            break
    check("回显了命令", "echo hello-tab-test" in text, True)
    check("拿到了输出", "hello-tab-test" in text.split("echo hello-tab-test", 1)[-1], True)
    check("会话还活着", term.is_busy(), True)

    print("[5] 关标签：终端能关、默认对话不能关、忙着的对话不能关")
    win._close_conv_tab(0)
    pump(4)
    check("默认对话没被关掉", win.conv_tabs.count(), 3)
    win._close_conv_tab(2)
    pump(6)
    check("终端标签关掉了", win.conv_tabs.count(), 2)
    check("关完还停在对话上", isinstance(win.conv_stack.currentWidget(), ChatPanel), True)
    win._task_handlers["fake-task"] = {"kind": "agent", "user": "x", "chat": new_chat}
    win._close_conv_tab(1)
    pump(4)
    check("忙着的对话关不掉", win.conv_tabs.count(), 2)
    win._task_handlers.pop("fake-task", None)
    win._close_conv_tab(1)
    pump(6)
    check("闲下来就能关", win.conv_tabs.count(), 1)
    check("win.chat 回到默认对话", win.chat is win._default_chat, True)

    print("[6] 运行中的输出会回到出发的那个标签页")
    win.tab_add.click()
    pump(4)
    btn = win.conv_tabs.tabButton(1, win.conv_tabs.ButtonPosition.RightSide)
    check("新标签带一个「×」", btn is not None and btn.text() == "×", True)
    win.conv_stack.currentWidget().chat_btn.click()
    pump(8)
    other = win.conv_stack.currentWidget()
    win._run_chats["run-test-1"] = other
    win.conv_tabs.setCurrentIndex(0)          # 用户切回默认对话
    pump(4)
    check("流事件路由到发起的对话", win._chat_for_uid("run-test-1") is other, True)
    check("未知 uid 回落当前对话", win._chat_for_uid("run-nope") is win.chat, True)
    win._run_chats.pop("run-test-1", None)

    print("[7] 点标签上的「×」能关掉这个标签")
    win.conv_tabs.setCurrentIndex(1)
    pump(4)
    close_btn = win.conv_tabs.tabButton(1, win.conv_tabs.ButtonPosition.RightSide)
    before = win.conv_tabs.count()
    close_btn.click()
    pump(6)
    check("少了一个标签", win.conv_tabs.count(), before - 1)

    print("[8] 关窗时把常驻 shell 收掉")
    win.tab_add.click()
    pump(4)
    win.conv_stack.currentWidget().term_btn.click()
    pump(8)
    term2 = win.conv_stack.currentWidget()
    check("新终端起来了", isinstance(term2, TerminalPage) and term2.is_busy(), True)
    proc2 = term2._proc
    win.close()
    pump(6)
    check("关窗后 shell 不留在后台", proc2 is None or not proc2.isalive(), True)
    check("关窗后状态也清了", term2.is_busy(), False)

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    sys.exit(main())
