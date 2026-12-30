"""查：seq 1 60 之后敲的第一个字为什么没了。"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path.insert(0, r"D:\gis-agent")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

app = QApplication([])
import native.terminal as T
from native.theme import QSS


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


t0 = time.time()
log = []

p = T.TerminalPage()
p.setStyleSheet(QSS)
p.resize(470, 560)
p.show()
p.select_shell("bash")
end = time.time() + 25
while time.time() < end and p._init_pending:
    app.processEvents()
    time.sleep(0.01)
pump(1.0)

orig_cpr = p._answer_cpr


def cpr(proc, data):
    n = data.count("\x1b[6n")
    if n:
        log.append(("CPR 收到", round(time.time() - t0, 3), n, p._cursor_snap, repr(data[:40])))
    r = orig_cpr(proc, data)
    if n:
        log.append(("CPR 回了", round(time.time() - t0, 3), p._cursor_snap))
    return r


p._answer_cpr = cpr
orig_write = p._write


def write(text):
    log.append(("写入", round(time.time() - t0, 3), repr(text)))
    return orig_write(text)


p._write = write

p.run("seq 1 60")
pump(2.5)
log.append(("开始打字", round(time.time() - t0, 3)))
p.view.setFocus()
for ch in "ls":
    QApplication.sendEvent(p.view, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, ch))
    log.append(("按键", round(time.time() - t0, 3), ch))
pump(1.5)
for e in log[-14:]:
    print(e)
rows = ["".join(c[0] for c in row).rstrip() for row in p.screen.grid]
print("最后两行:", [r for r in rows if r.strip()][-2:])
p.stop()
