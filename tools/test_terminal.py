"""终端标签页：真终端（ConPTY）——三种 shell、cd 保持、Ctrl+C、清屏、回看。"""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QFontMetricsF, QKeyEvent, QTextCursor, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from native import terminal as T  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK  ' if ok else '!!  '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def pump(sec=0.3):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_text(page, marker, timeout=25.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if marker in page.screen.plain_text():
            return True
        time.sleep(0.02)
    return False


def make_page(shell_id):
    page = T.TerminalPage()
    page.resize(900, 520)
    page.show()
    page.select_shell(shell_id)
    end = time.time() + 30
    while time.time() < end:                    # 等它把编码设好
        app.processEvents()
        if not page._init_pending:
            break
        time.sleep(0.02)
    pump(0.2)
    return page


def main() -> int:
    print("[1] 能开哪几种 shell")
    check("有 pywinpty", T.HAVE_PTY, True)
    specs = T.shell_specs()
    ids = [s["id"] for s in specs]
    check("有 PowerShell", "powershell" in ids, True)
    check("有 cmd", "cmd" in ids, True)
    bash_specs = [s for s in specs if s["id"].startswith("bash")]
    check("这台机器有 bash", bool(bash_specs), bool(bash_specs))
    if bash_specs:
        exe = Path(bash_specs[0]["argv"][0]).name.lower()
        check("确实指向 bash.exe", exe, "bash.exe")
        low = bash_specs[0]["argv"][0].lower()
        check("不是 Git for Windows 里那份", "\\git\\" in low or "\\git" in low, False)
        check("下拉里写清楚是哪种 bash",
              bash_specs[0]["label"] in ("bash（MSYS2）", "bash（Cygwin）",
                                         "bash（本地）", "bash（WSL）"), True)
        check("没带 --login（会卡住/改 stty）",
              "--login" not in " ".join(bash_specs[0]["argv"]), True)
        check("跳过 /etc/profile（MSYS2 在 ConPTY 下会卡）",
              "--noprofile" in bash_specs[0]["argv"], True)
    install_items = [s for s in specs if s.get("install")]
    check("有一个「装一个独立 bash」的入口", bool(install_items), True)

    print("[2] 字符网格：ANSI 解析不是糊的")
    sc = T.Screen(6, 40)
    sc.feed("第1行\r\n第2行\r\n")
    check("换行落到第二行", "第2行" in sc.plain_text(), True)
    sc.feed("\x1b[1;1H覆盖")                     # 光标定位回第一行
    check("CUP 定到第一行覆盖", sc.plain_text().split("\n")[0].startswith("覆盖"), True)
    sc2 = T.Screen(4, 20)
    sc2.feed("abcdef\x1b[1;3HXY")
    check("CUP 改中间字符", sc2.plain_text().split("\n")[0].strip(), "abXYef")
    sc3 = T.Screen(4, 20)
    sc3.feed("\x1b[31m红\x1b[0m正常")             # 颜色只影响格式，不影响文字
    check("彩色文字照样落地", "红正常" in sc3.plain_text(), True)
    sc4 = T.Screen(4, 20)
    sc4.feed("你好世界")
    check("中文按两格算（写满会折行）", sc4.x, 8)
    sc5 = T.Screen(4, 20)
    sc5.feed("\x1b[6n")
    check("DSR 会回一个光标位置（PowerShell 靠它才动）",
          bool(sc5.out) and sc5.out[0].startswith("\x1b[") and sc5.out[0].endswith("R"), True)

    print("[3] 回看：滚出屏幕的行留在 scrollback 里")
    sc6 = T.Screen(3, 20)
    for i in range(8):
        sc6.feed(f"L{i}\r\n")
    check("有回看行", len(sc6.scrollback) >= 4, True)
    check("最早那行还在", "L0" in sc6.plain_text(), True)
    check("回看不无限长", len(sc6.scrollback) <= T.MAX_SCROLLBACK, True)

    print("[4] PowerShell：cd 保持、中文、Ctrl+C")
    ps = make_page("powershell")
    ps.run("cd data")
    check("提示符走到 data", wait_text(ps, "gis-agent\\data"), True)
    ps.run("echo 中文-MARK")
    check("中文输出不乱码", wait_text(ps, "中文-MARK"), True)
    ps.run("Start-Sleep 30")
    pump(0.6)
    ps.interrupt()
    pump(0.8)
    ps.run("echo AFTER-INT")
    check("Ctrl+C 把长命令掐掉、shell 又活了", wait_text(ps, "AFTER-INT", 10.0), True)
    ps.run("1..80 | %{ \"line $_\" }")
    check("长输出进了回看", wait_text(ps, "line 80", 20.0), True)
    check("回看里能看到前面的行", "line 1" in ps.screen.plain_text(), True)
    ps.clear_screen()
    pump(0.2)
    check("清屏后回看也空了", "line 80" not in ps.screen.plain_text(), True)
    ps.stop()
    check("停掉之后不算 busy", ps.is_busy(), False)

    print("[5] cmd：同一套")
    cm = make_page("cmd")
    cm.run("cd data")
    check("cmd 的 cd 也保持", wait_text(cm, "D:\\gis-agent\\data>"), True)
    cm.run("echo MARK-cmd-中文")
    check("cmd 中文输出", wait_text(cm, "MARK-cmd-中文"), True)
    cm.stop()

    print("[6] bash：同一套")
    if "bash" in ids:
        bs = make_page("bash")
        bs.run("cd data")
        check("bash 的 cd 也保持", wait_text(bs, "/d/gis-agent/data", 25.0), True)
        bs.run("echo MARK-bash-中文")
        check("bash 中文输出", wait_text(bs, "MARK-bash-中文"), True)
        bs.stop()
    else:
        print("  --  这台机器没 bash，跳过")

    print("[7] 重启：换一条会话、老进程收掉")
    page = make_page("cmd")
    old = page._proc
    page.btn_restart.click()
    pump(0.5)
    check("换了新进程", page._proc is not old, True)
    check("老进程已经没了", old is None or not old.isalive(), True)
    check("新会话还能用", page.is_busy(), True)
    page.run("echo AGAIN")
    check("新会话能跑命令", wait_text(page, "AGAIN"), True)
    page.stop()

    print("[8] 键盘编码：不是摆设")
    view = page.view
    cases = [
        (Qt.Key_Return, "x", "\r"), (Qt.Key_Backspace, "x", "\x7f"),
        (Qt.Key_Up, "x", "\x1b[A"), (Qt.Key_Tab, "x", "\t"),
        (Qt.Key_Escape, "x", "\x1b"), (Qt.Key_Delete, "x", "\x1b[3~"),
    ]
    for key, text, want in cases:
        ev = QKeyEvent(QKeyEvent.KeyPress, key, Qt.NoModifier, text)
        check(f"{key} 编成 {want!r}", view._encode(ev), want)
    ev = QKeyEvent(QKeyEvent.KeyPress, Qt.Key_C, Qt.ControlModifier, "\x03")
    cur = view.textCursor()
    cur.clearSelection()
    view.setTextCursor(cur)
    check("Ctrl+C 发中断", view._encode(ev), "\x03")

    print("[9] 真敲键盘：字符进 shell、↑ 调历史、Backspace 能改")
    kb = make_page("cmd")
    kb.view.setFocus()
    pump(0.2)
    QTest.keyClicks(kb.view, "echo KEYS-OK")
    QTest.keyClick(kb.view, Qt.Key_Return)
    check("敲进去的命令真的执行了", wait_text(kb, "KEYS-OK", 12.0), True)
    # ↑ 把上一条调回来，接着补一个字再回车
    QTest.keyClick(kb.view, Qt.Key_Up)
    pump(0.4)
    QTest.keyClicks(kb.view, "AGAIN")
    QTest.keyClick(kb.view, Qt.Key_Return)
    end = time.time() + 12
    shown = 0
    while time.time() < end:
        app.processEvents()
        shown = kb.screen.plain_text().count("KEYS-OKAGAIN")
        if shown >= 2:          # 命令行一份 + 命令输出一份
            break
        time.sleep(0.02)
    check("↑ 调出历史 + 接着改能跑", shown >= 2, True)
    # Backspace：B2 删掉换成 C3
    QTest.keyClicks(kb.view, "echo A1B2")
    pump(0.15)
    for _ in range(2):
        QTest.keyClick(kb.view, Qt.Key_Backspace)
    QTest.keyClicks(kb.view, "C3")
    pump(0.35)
    lines = [ln.strip() for ln in kb.screen.plain_text().split("\n") if ln.strip()]
    check("Backspace 真的删了字", bool(lines) and lines[-1].endswith("echo A1C3"), True)
    QTest.keyClick(kb.view, Qt.Key_Return)
    check("改完的命令也能跑", wait_text(kb, "A1C3", 10.0), True)
    kb.stop()

    print("[10] 滚轮不会偷偷把 shell 换掉")
    wc = make_page("powershell")
    combo = wc.shell_box
    before = combo.currentIndex()
    ev = QWheelEvent(QPointF(combo.rect().center()),
                     QPointF(combo.mapToGlobal(combo.rect().center())),
                     QPoint(0, 0), QPoint(0, -120),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(combo, ev)
    pump(0.2)
    check("滚轮滚过去不换项", combo.currentIndex(), before)
    check("shell 还是 PowerShell", wc.shell_id, "powershell")
    check("会话没被重开", wc.is_busy(), True)
    # 用户真的从列表里点了才换
    combo.setCurrentIndex(1)
    combo.activated.emit(1)
    pump(0.4)
    check("点选之后才切到 cmd", wc.shell_id, "cmd")
    wc.stop()

    print("[11] 光标：终端里能看见字会敲到哪")
    s25 = T.Screen(4, 20)
    s25.feed("\x1b[?25l")
    check("shell 说藏光标 ?25l", s25.cursor_hidden, True)
    s25.feed("\x1b[?25h")
    check("?25h 又显示出来", s25.cursor_hidden, False)
    s2 = T.Screen(3, 20)
    for i in range(6):
        s2.feed(f"L{i}\r\n")
    check("先说清楚回看里有东西", len(s2.scrollback) > 0, True)
    s2.feed("\x1b[2J")
    check("cls 连回看一起清（Windows 语义）", len(s2.scrollback), 0)

    cv = make_page("cmd")
    cv.view._caret_on = True
    rect = cv.view._caret_rect()
    check("终端里画了光标", rect is not None, True)
    check("鼠标在终端里是 I 形", cv.view.cursor().shape(), Qt.IBeamCursor)
    cv.run("echo CURSOR-LINE")
    check("命令跑完", wait_text(cv, "CURSOR-LINE", 10.0), True)
    r2 = cv.view._caret_rect()
    check("光标跟着 shell 走", bool(r2) and r2.top() > rect.top(), True)
    cv.screen.cursor_hidden = True
    check("shell 藏光标时我们也不画", cv.view._caret_rect() is None, True)
    cv.stop()

    print("[12] 字体/光标/折行对得上（这几处各错过一次）")
    pf = make_page("cmd")
    dfont = pf.view.document().defaultFont()
    fm = QFontMetricsF(dfont)
    check("终端是等宽字体（M 和 i 一样宽）",
          round(fm.horizontalAdvance("M"), 1), round(fm.horizontalAdvance("i"), 1))
    check("没被全局雅黑盖掉", dfont.family().lower().startswith("microsoft yahei"), False)
    pf.run("echo FONT-OK")
    check("命令跑完", wait_text(pf, "FONT-OK", 10.0), True)
    # 等提示符重画完再量，不然量到的是「输出刚出来、提示符还没回来」的中间态
    end_t = time.time() + 10
    while time.time() < end_t:
        app.processEvents()
        if pf.screen.plain_text().rstrip().endswith(">"):
            break
        time.sleep(0.05)
    for _ in range(6):
        app.processEvents()
    pf.view._flush()                 # 别量到 debounce 里还没画出来的那一帧
    for _ in range(4):
        app.processEvents()
    row = len(pf.screen.scrollback) + pf.screen.y
    block = pf.view.document().findBlockByNumber(row)
    x0 = pf.view.cursorRect(QTextCursor(block)).left()
    end = QTextCursor(block); end.setPosition(block.position() + len(block.text()))
    real_w = pf.view.cursorRect(end).left() - x0
    per_char = fm.horizontalAdvance("M")
    check("一格 = 一个字符宽", abs(real_w - len(block.text()) * per_char) <= 1.0, True)
    caret = pf.view._caret_rect()
    gap = (caret.left() - (x0 + len(block.text()) * per_char)) if caret else 999
    check("光标紧跟在提示符后面（不超过一格）", -1 <= gap <= per_char + 1, True)
    # 行尾写满之后下一个字符要折到下一行行首，不能盖在最后一格上
    sw = T.Screen(4, 20)
    sw.feed("A" * 20)
    sw.feed("K")
    check("写满一格后折行（不覆盖最后一格）",
          ("".join(c[0] for c in sw.grid[0]), "".join(c[0] for c in sw.grid[1])[:1]),
          ("A" * 20, "K"))
    pf.stop()

    print("[13] 一次按键只算一次（Windows 会派发两个 KeyPress）")
    pk = make_page("powershell")
    got: list[str] = []
    pk.view.typed.connect(got.append)

    def press(key: int, text: str) -> None:
        """照着 Windows 的样子发两个 KeyPress：WM_KEYDOWN 一个、WM_CHAR 一个。"""
        pk.view.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier, text))
        pk.view.keyPressEvent(QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, text))

    press(Qt.Key_L, "l")
    press(Qt.Key_S, "s")
    check("敲 ls 只发两个字符", got, ["l", "s"])
    press(Qt.Key_Return, "\r")
    check("回车只发一个 \\r", got, ["l", "s", "\r"])
    check("shell 只跑了一次（提示符只回来一次）",
          wait_text(pk, "目录", 10.0), True)
    end_t = time.time() + 10
    while time.time() < end_t:
        app.processEvents()
        if pk.screen.plain_text().rstrip().endswith(">"):
            break
        time.sleep(0.05)
    for _ in range(10):
        app.processEvents()
        time.sleep(0.02)
    check("屏幕上只有一行带 ls 的命令行",
          sum(1 for ln in pk.screen.plain_text().split("\n") if "> ls" in ln), 1)
    # 只有 WM_CHAR 那种（输入法/死键）还得能进
    got.clear()
    pk.view.keyPressEvent(QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, "中"))
    check("纯字符事件（输入法/死键）照样进", got, ["中"])
    # 隔开一段时间再敲同一个键，不算重复
    got.clear()
    press(Qt.Key_L, "l")
    time.sleep(0.3)
    press(Qt.Key_L, "l")
    check("隔一会儿再敲同一个字不会被吞", got, ["l", "l"])
    pk.stop()

    print("[14] Tab 是补全键，不能换成焦点")
    pt = make_page("cmd")
    typed_tab: list[str] = []
    pt.view.typed.connect(typed_tab.append)
    pt.view.setFocus()
    pump(0.2)
    # 走完整事件管线（QTest / 真键盘就是这条路）：以前 Tab 在这里被 Qt 吃掉去切焦点，
    # 焦点跑到下拉框上，之后敲的字全进了下拉框 —— 看着就是「按 Tab 后终端卡住」。
    QApplication.sendEvent(pt.view, QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier, "\t"))
    app.processEvents()
    check("Tab 送到了 shell 那一侧", typed_tab, ["\t"])
    check("焦点还在终端里", app.focusWidget(), pt.view)
    typed_tab.clear()
    QApplication.sendEvent(pt.view,
                           QKeyEvent(QEvent.KeyPress, Qt.Key_Backtab, Qt.ShiftModifier, ""))
    app.processEvents()
    check("Shift+Tab 发的是反向补全键", typed_tab, ["\x1b[Z"])
    check("焦点还是没跑", app.focusWidget(), pt.view)
    pt.stop()

    if any(s["id"] == "bash" for s in T.shell_specs()):
        print("[15] bash 里 Tab 真的能补全")
        pb = make_page("bash")
        pb.run("cd data")
        end_t = time.time() + 10
        while time.time() < end_t:
            app.processEvents()
            if pb.screen.plain_text().rstrip().endswith("$"):
                break
            time.sleep(0.05)
        for ch in "ls fl":
            QApplication.sendEvent(pb.view,
                                   QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, ch))
        app.processEvents()
        QApplication.sendEvent(pb.view,
                               QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier, "\t"))
        pump(1.5)
        done = False
        end_t = time.time() + 10
        while time.time() < end_t:              # 面板窄时补出来的字会折行，别按行比
            app.processEvents()
            if "flows" in pb.screen.plain_text().replace("\n", ""):
                done = True
                break
            time.sleep(0.05)
        check("补成了 flows", done, True)
        check("补完焦点还在终端里", app.focusWidget(), pb.view)
        pb.run("")                              # 收尾，别把半行命令留着
        pb.stop()

    print("[16] 窗口大小变了行列要跟上")
    pn = T.TerminalPage()
    pn.resize(900, 600)
    pn.show()
    end_t = time.time() + 20
    while time.time() < end_t and pn._proc is None:   # 等延后的那一下 start
        app.processEvents()
        time.sleep(0.02)
    pump(0.4)
    want_rows, want_cols = T.terminal_size(pn.view)
    check("行列就是布局给的", (pn.screen.rows, pn.screen.cols), (want_rows, want_cols))
    check("shell 确实起来了", pn._alive, True)
    pn.stop()

    print("[17] 窗口变矮：光标那行要留在屏上，内容进回看区")
    sc = T.Screen(20, 60)
    sc.feed("\r\n".join(f"line {i}" for i in range(18)) + "\r\n$ ")
    check("填完光标在第 19 行", sc.y, 18)
    sc.resize(6, 60)
    shown = "".join(c[0] for c in sc.grid[sc.y]).rstrip()
    check("光标那行还在屏上", shown.endswith("$"), True)
    check("被顶掉的行进了回看区", len(sc.scrollback), 13)
    check("回看区第一行还是最早那行",
          "".join(c[0] for c in sc.scrollback[0]).rstrip(), "line 0")
    sc.feed("ls")
    check("之后打字落在提示符后面",
          "".join(c[0] for c in sc.grid[sc.y]).rstrip().endswith("$ ls"), True)

    print("[18] 视图跟着光标走：提示符始终在视口里")
    use_bash = any(s["id"] == "bash" for s in T.shell_specs())
    pf = make_page("bash" if use_bash else "powershell")
    vf = pf.view
    pf.run("seq 1 80" if use_bash else '1..80 | % { "line $_" }')
    pump(2.5)
    check("还在跟随", vf._follow, True)
    rect = vf._caret_rect()
    check("光标画出来了", rect is not None, True)
    check("光标贴在视口底部",
          bool(rect) and rect.bottom() > vf.viewport().height() - 40, True)
    vf.verticalScrollBar().setValue(0)          # 用户自己滚上去看历史
    pump(0.3)
    check("用户滚上去就不再跟", vf._follow, False)
    pf.run("echo KEEP")
    pump(1.5)
    check("输出来了也不抢滚动条", vf.verticalScrollBar().value(), 0)
    QApplication.sendEvent(vf, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, "x"))
    pump(1.0)
    check("一敲键就跳回输入区", vf._follow, True)
    check("光标又回到视口里", vf._caret_rect() is not None, True)
    pf.stop()

    print("[19] 改尺寸后 Cygwin 会问「光标在哪」，答复必须当场回")

    class FakeProc:
        def __init__(self):
            self.writes = []

        def write(self, text):
            self.writes.append(text)

    pz = make_page("bash" if use_bash else "powershell")
    fp = FakeProc()
    pz._pty_size = (20, 70)
    pz._cursor_snap = (20, 30)
    pz._answer_cpr(fp, "\x1b[6n")
    check("裸 6n 立刻回当前位置", fp.writes[-1], "\x1b[20;30R")
    pz._answer_cpr(fp, "\x1b[5;7H\x1b[6n")
    check("带 CUP 的回 CUP 那格", fp.writes[-1], "\x1b[5;7R")
    pz._cursor_snap = (99, 99)
    pz._answer_cpr(fp, "\x1b[6n")
    check("位置夹在 pty 行列里", fp.writes[-1], "\x1b[20;70R")

    if use_bash:
        pz._cursor_snap = (1, 1)
        pz.view.setFocus()
        pump(0.4)
        pz.resize(700, 420)             # 改尺寸 → Cygwin 马上问 CPR
        mark = "MARK-CPR"
        for ch in f"echo {mark}\r":
            QApplication.sendEvent(pz.view, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, ch))
        pump(1.8)
        text = pz.screen.plain_text()
        check("改成 700x420 后立刻敲的那行完整", f"echo {mark}" in text, True)
        after = text.split(mark)[-1] if mark in text else ""
        check("没把首字吃掉（没变成 command not found）",
              "command not found" not in after, True)
    pz.stop()

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    sys.exit(main())
