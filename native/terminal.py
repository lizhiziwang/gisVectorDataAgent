"""真终端：ConPTY + 字符网格，PowerShell / cmd / Git Bash 都能开。

以前这里是「起一个 QProcess 跑一条命令、把输出打出来」——用完即走，`cd` 不保留、
交互式程序没法用。现在换成正经的伪终端（pywinpty/ConPTY）：自己维护一块
rows×cols 的字符网格，解析 ANSI（光标定位、SGR 颜色、清屏、滚动区、备用屏），
键盘直接喂给 shell，所以 `cd`、环境变量、`python` 交互、`Ctrl+C`、`less`
都跟系统终端一个手感。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

from PySide6.QtCore import (QMetaObject, QObject, QPoint, QRect, Qt, QTimer,
                            Signal, Slot)
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetricsF, QPainter,
                           QTextCharFormat, QTextCursor, QTextOption)
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QSizePolicy, QTextEdit,
                               QVBoxLayout, QWidget)

from . import bash_shell

ROOT = Path(__file__).resolve().parent.parent

try:                                    # 可选依赖：没有它终端开不了，但主程序照跑
    from winpty import PtyProcess       # type: ignore
    HAVE_PTY = True
except Exception:                       # noqa: BLE001
    PtyProcess = None                   # type: ignore
    HAVE_PTY = False

MAX_SCROLLBACK = 400                    # 回看行数：再多渲染就慢了

# Cygwin/MSYS2 的 bash 只要窗口尺寸变了（哪怕只改一个像素）就会问一次「光标在哪」
# （ESC[6n）。它会一直等这个答复，等不到就把紧接着敲进来的第一个字符当成答复吃掉
# —— 表现为「拖完面板再敲字，第一个字没了 / 变成 command not found」。
# 实测：答复在 30ms 内回来，字就被吃；1ms 内回来就没事。所以这条绝不能走
# 「UI 线程 24ms 轮询 + 16ms 渲染」那条路，必须在读线程里当场回。
_CPR_TOKEN = re.compile(r"\x1b\[(\d+);(\d+)H|\x1b\[6n")

# xterm 十六色，配暖色主题（白底上别用纯饱和色）
_PALETTE = {
    0: "#3b3833", 1: "#c0503c", 2: "#4a7f4e", 3: "#a97a1c",
    4: "#3f6fa8", 5: "#8f5aa8", 6: "#2c827e", 7: "#b9b3a4",
    8: "#8d897e", 9: "#dd6a55", 10: "#5f9f63", 11: "#c9942a",
    12: "#5b8fc9", 13: "#ab6fbb", 14: "#48a8a2", 15: "#f4efe3",
}


def _c256(n: int) -> str | None:
    if n < 16:
        return _PALETTE.get(n)
    if n < 232:                          # 6×6×6 色立方
        n -= 16
        r, g, b = n // 36, (n % 36) // 6, n % 6
        step = lambda v: 0 if v == 0 else 55 + v * 40          # noqa: E731
        return f"#{step(r):02x}{step(g):02x}{step(b):02x}"
    v = 8 + (n - 232) * 10               # 灰阶
    return f"#{v:02x}{v:02x}{v:02x}"


def _width(ch: str) -> int:
    """终端列宽：中日韩全角占两格，组合字符不占格。"""
    if not ch:
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


class Screen:
    """一块最小可用的终端屏：光标、SGR 颜色、滚动区、备用屏。"""

    def __init__(self, rows: int = 30, cols: int = 100):
        self.rows = max(2, rows)
        self.cols = max(20, cols)
        self._reset_grid()
        self.x = self.y = 0
        self.fg: str | None = None
        self.bg: str | None = None
        self.bold = False
        self.reverse = False
        self.scroll_top = 0
        self.scroll_bottom = self.rows - 1
        self.scrollback: list[list[tuple[str, tuple]]] = []
        self._state = "text"
        self._buf = ""
        self._saved_pos = (0, 0)
        self._saved_grid = None
        self.cursor_hidden = False      # \x1b[?25l / h：shell 可以藏光标
        self._pending_wrap = False      # 刚写到最后一格，下一个字符要折行
        self.out: list[str] = []        # 要回给 shell 的答复（DSR 之类）
        self.changed = True

    # ------------------------------------------------------------ 基础工具
    def _reset_grid(self) -> None:
        self.grid = [[(" ", (None, None, False))] * self.cols for _ in range(self.rows)]

    def _fmt(self) -> tuple:
        return (self.fg, self.bg, self.bold)

    def _clamp(self) -> None:
        self.x = max(0, min(self.cols - 1, self.x))
        self.y = max(0, min(self.rows - 1, self.y))

    def resize(self, rows: int, cols: int) -> None:
        rows, cols = max(2, rows), max(20, cols)
        if rows == self.rows and cols == self.cols:
            return
        # 变矮时要像真终端那样「把上面的行推进回看区」，保证光标那一行还在屏上。
        # 只按左上角对齐的话光标行会被切掉，而 shell 自己还在下面按老位置画东西，
        # 结果就是屏幕错行、底部多出一行旧提示符。
        drop = 0
        if rows < self.rows:
            drop = min(self.rows - rows, max(0, self.y + 1 - rows))
        pad = (" ", (None, None, False))
        grid = [[pad] * cols for _ in range(rows)]
        for i in range(rows):
            src = i + drop
            if src >= self.rows:
                break
            row = self.grid[src]
            take = min(cols, len(row))
            grid[i][:take] = row[:take]
        if drop:
            self.scrollback.extend(self.grid[:drop])
            if len(self.scrollback) > MAX_SCROLLBACK:
                del self.scrollback[:len(self.scrollback) - MAX_SCROLLBACK]
        self.rows, self.cols, self.grid = rows, cols, grid
        self.scroll_top, self.scroll_bottom = 0, rows - 1
        self.y = max(0, min(rows - 1, self.y - drop))
        self.x = max(0, min(cols - 1, self.x))
        self._pending_wrap = False
        self.changed = True

    # ------------------------------------------------------------ 输入
    def feed(self, text: str) -> bool:
        for ch in text:
            if self._state == "text":
                self._text(ch)
            elif self._state == "esc":
                self._esc(ch)
            elif self._state == "csi":
                self._csi(ch)
            elif self._state == "osc":
                self._osc(ch)
            elif self._state == "charset":
                self._state = "text"
        return self.changed

    def _text(self, ch: str) -> None:
        if ch == "\x1b":
            self._state, self._buf = "esc", ""
        elif ch == "\r":
            self.x = 0
            self._pending_wrap = False
        elif ch == "\n":
            # 走到行尾时 conhost 会「先折行再丢一个 \n」：这一下要把列归零，
            # 否则换行后的字符全叠在最后一格上（dir 的 Name 列会竖着排）。
            if self._pending_wrap:
                self.x = 0
                self._pending_wrap = False
            self._linefeed()
        elif ch == "\b":
            self.x = max(0, self.x - 1)
        elif ch == "\t":
            self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
        elif ch in ("\x07", "\x00", "\x0e", "\x0f"):
            return
        elif ord(ch) < 32:
            return
        else:
            self._put(ch)
        self.changed = True

    def _esc(self, ch: str) -> None:
        if ch == "[":
            self._state, self._buf = "csi", ""
        elif ch == "]":
            self._state, self._buf = "osc", ""
        elif ch in "()*+-./":
            self._state = "charset"
        elif ch == "7":
            self._saved_pos = (self.x, self.y)
            self._state = "text"
        elif ch == "8":
            self.x, self.y = self._saved_pos
            self._clamp()
            self._state = "text"
        elif ch in "=>MDEHc":
            self._state = "text"
        else:
            self._state = "text"

    def _csi(self, ch: str) -> None:
        if "0" <= ch <= "9" or ch in ";:?<=>":
            self._buf += ch
            return
        if "\x20" <= ch <= "\x2f":       # 中间字节（如 \x1b[?25l 里的 ?）
            self._buf += ch
            return
        buf, self._buf, self._state = self._buf, "", "text"
        self._dispatch(ch, buf)

    def _osc(self, ch: str) -> None:
        if ch == "\x07":
            self._state = "text"
        elif ch == "\\" and self._buf.endswith("\x1b"):
            self._state = "text"
        else:
            self._buf = (self._buf + ch)[-8:]

    # ------------------------------------------------------------ 光标/擦除
    def _linefeed(self) -> None:
        if self.y == self.scroll_bottom:
            self._scroll_up(1)
        else:
            self.y = min(self.rows - 1, self.y + 1)

    def _scroll_up(self, n: int) -> None:
        full = (self.scroll_top == 0 and self.scroll_bottom == self.rows - 1)
        for _ in range(max(1, n)):
            if full:
                self.scrollback.append(self.grid.pop(0))
                if len(self.scrollback) > MAX_SCROLLBACK:
                    del self.scrollback[0]
            else:
                self.grid.pop(self.scroll_top)
            self.grid.insert(self.scroll_bottom, [(" ", (None, None, False))] * self.cols)

    def _erase(self, y: int, x0: int, x1: int) -> None:
        row = self.grid[y]
        for x in range(max(0, x0), min(self.cols, x1)):
            row[x] = (" ", (self.fg, self.bg, False))

    def _dispatch(self, final: str, buf: str) -> None:
        private = buf.startswith("?")
        raw = buf.lstrip("?<>=!")
        parts = [p for p in raw.split(";")]
        nums = []
        for p in parts:
            try:
                nums.append(int(p) if p else 0)
            except ValueError:
                nums.append(0)
        n = nums[0] if nums else 0
        self.changed = True
        if final not in ("m", "h", "l"):
            self._pending_wrap = False      # 光标被主动挪过，折行挂起状态作废

        if final in ("H", "f"):
            self.y = (nums[0] if nums and nums[0] else 1) - 1
            self.x = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
            self._clamp()
        elif final == "A":
            self.y -= n or 1; self._clamp()
        elif final == "B":
            self.y += n or 1; self._clamp()
        elif final == "C":
            self.x += n or 1; self._clamp()
        elif final == "D":
            self.x -= n or 1; self._clamp()
        elif final == "E":
            self.y += n or 1; self.x = 0; self._clamp()
        elif final == "F":
            self.y -= n or 1; self.x = 0; self._clamp()
        elif final == "G" or final == "`":
            self.x = (n or 1) - 1; self._clamp()
        elif final == "d":
            self.y = (n or 1) - 1; self._clamp()
        elif final == "J":
            if n in (2, 3):
                for y in range(self.rows):
                    self._erase(y, 0, self.cols)
                # Windows 的 cls / Clear-Host 会把整个缓冲区一起清掉（包括滚上去的
                # 那部分），所以这里连回看一起丢；不然清完屏提示符会被挤到视口外面。
                self.scrollback.clear()
            elif n == 1:
                for y in range(0, self.y):
                    self._erase(y, 0, self.cols)
                self._erase(self.y, 0, self.x + 1)
            else:
                self._erase(self.y, self.x, self.cols)
                for y in range(self.y + 1, self.rows):
                    self._erase(y, 0, self.cols)
        elif final == "K":
            if n == 2:
                self._erase(self.y, 0, self.cols)
            elif n == 1:
                self._erase(self.y, 0, self.x + 1)
            else:
                self._erase(self.y, self.x, self.cols)
        elif final == "X":
            self._erase(self.y, self.x, self.x + (n or 1))
        elif final == "P":
            row = self.grid[self.y]
            count = n or 1
            del row[self.x:self.x + count]
            row.extend([(" ", (None, None, False))] * (self.cols - len(row)))
        elif final == "@":
            row = self.grid[self.y]
            for _ in range(n or 1):
                row.insert(self.x, (" ", (None, None, False)))
            del row[self.cols:]
        elif final == "L":
            for _ in range(n or 1):
                self.grid.pop(self.scroll_bottom)
                self.grid.insert(self.y, [(" ", (None, None, False))] * self.cols)
        elif final == "M":
            for _ in range(n or 1):
                self.grid.pop(self.y)
                self.grid.insert(self.scroll_bottom, [(" ", (None, None, False))] * self.cols)
        elif final == "S":
            self._scroll_up(n or 1)
        elif final == "T":
            for _ in range(n or 1):
                self.grid.pop(self.scroll_bottom)
                self.grid.insert(self.scroll_top, [(" ", (None, None, False))] * self.cols)
        elif final == "r":
            top = (nums[0] or 1) - 1
            bottom = (nums[1] if len(nums) > 1 and nums[1] else self.rows) - 1
            self.scroll_top = max(0, min(self.rows - 1, top))
            self.scroll_bottom = max(self.scroll_top, min(self.rows - 1, bottom))
            self.x = self.y = 0
        elif final == "n":
            # DSR：PowerShell 起来第一件事就是问「光标在哪」，不回它就一直等
            if n == 6:
                self.out.append(f"\x1b[{self.y + 1};{self.x + 1}R")
            elif n == 5:
                self.out.append("\x1b[0n")
        elif final == "c":
            self.out.append("\x1b[?1;2c" if not private else "\x1b[>0;276;0c")
        elif final == "h" or final == "l":
            if private and "25" in parts:
                self.cursor_hidden = (final == "l")
            elif private and ("1049" in parts or "47" in parts):
                if final == "h":
                    self._saved_grid = [row[:] for row in self.grid]
                    self._saved_pos = (self.x, self.y)
                    self._reset_grid()
                    self.x = self.y = 0
                elif self._saved_grid is not None:
                    self.grid = self._saved_grid
                    self._saved_grid = None
                    self.x, self.y = self._saved_pos
                    self._clamp()
        elif final == "m":
            self._sgr(nums)
        else:
            return

    def _sgr(self, nums: list[int]) -> None:
        i = 0
        while i < len(nums):
            n = nums[i]
            if n == 0:
                self.fg = self.bg = None
                self.bold = self.reverse = False
            elif n == 1:
                self.bold = True
            elif n == 22:
                self.bold = False
            elif n == 7:
                self.reverse = True
            elif n == 27:
                self.reverse = False
            elif 30 <= n <= 37:
                self.fg = _PALETTE.get(n - 30)
            elif n == 39:
                self.fg = None
            elif 40 <= n <= 47:
                # 纯黑背景按「无背景」处理：PSReadLine 会给正在输入的命令刷黑底，
                # 在深色控制台里看不出来，放到这身暖白的界面里就是一块块黑框。
                self.bg = None if n == 40 else _PALETTE.get(n - 40)
            elif n == 49:
                self.bg = None
            elif 90 <= n <= 97:
                self.fg = _PALETTE.get(n - 90 + 8)
            elif 100 <= n <= 107:
                self.bg = None if n == 100 else _PALETTE.get(n - 100 + 8)
            elif n in (38, 48) and i + 2 < len(nums) + 1:
                mode = nums[i + 1] if i + 1 < len(nums) else None
                if mode == 5 and i + 2 < len(nums):
                    col = _c256(nums[i + 2])
                    if n == 38:
                        self.fg = col
                    else:
                        self.bg = None if nums[i + 2] == 0 else col
                    i += 2
                elif mode == 2 and i + 4 < len(nums):
                    r, g, b = nums[i + 2:i + 5]
                    col = f"#{r:02x}{g:02x}{b:02x}"
                    if n == 38:
                        self.fg = col
                    else:
                        self.bg = col
                    i += 4
            i += 1

    # ------------------------------------------------------------ 写字
    def _put(self, ch: str) -> None:
        w = _width(ch)
        if w == 0:
            # 组合字符贴到前一个格子上
            px = self.x - 1 if self.x > 0 else 0
            cell_ch, cell_fmt = self.grid[self.y][px]
            self.grid[self.y][px] = (cell_ch + ch, cell_fmt)
            return
        if self._pending_wrap or self.x + w > self.cols:
            self.x = 0
            self._linefeed()
            self._pending_wrap = False
        row = self.grid[self.y]
        fmt = self._fmt()
        row[self.x] = (ch, fmt)
        if w == 2 and self.x + 1 < self.cols:
            row[self.x + 1] = ("", fmt)
        self.x += w
        if self.x >= self.cols:
            # 停在最后一格等下一个字符再折行，不能就地 clamp 回 cols-1
            # （clamp 之后下一个字符会覆盖最后一格，永远不换行）
            self.x = self.cols - 1
            self._pending_wrap = True

    # ------------------------------------------------------------ 给界面用
    def lines(self) -> list[list[tuple[str, tuple]]]:
        """回看 + 当前屏；每行去掉尾部空白（光标位置另算）。"""
        out = []
        for row in list(self.scrollback) + list(self.grid):
            if len(row) != self.cols:            # 插入/删除字符后行可能变短
                if len(row) < self.cols:
                    row.extend([(" ", (None, None, False))] * (self.cols - len(row)))
                else:
                    del row[self.cols:]
            last = self.cols - 1
            while last > 0 and row[last][0] in (" ", ""):
                last -= 1
            out.append(row[:last + 1])
        return out

    def plain_text(self) -> str:
        return "\n".join("".join(ch for ch, _ in row) for row in self.lines())


MONO_STACK = ["Cascadia Mono", "Consolas", "Sarasa Mono SC", "Sarasa Term SC",
              "Courier New", "DejaVu Sans Mono"]


def mono_font(size: int = 10):
    """终端字体：挑一个装了等宽字体，挑不到让 Qt 兜底 monospace。"""
    font = QFont()
    font.setFamilies(MONO_STACK)          # Qt6 的逐字回退链
    font.setStyleHint(QFont.Monospace)
    font.setFixedPitch(True)
    font.setPointSize(size)
    return font


def _cell_metrics(view: "TermView"):
    """渲染文档真正用的字体度量（QSS 可能改过字体，以 document 为准）。"""
    fm = QFontMetricsF(view.document().defaultFont())
    return fm, max(1.0, fm.horizontalAdvance("M"))


class TermView(QTextEdit):
    """只用来显示 + 收键盘：内容由 Screen 渲染，按键直接喂给 shell。"""

    typed = Signal(str)
    resized = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("termView")
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QTextEdit.NoWrap)
        self.setFrameShape(QFrame.NoFrame)
        self.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.IBeamCursor)
        # 必须是等宽字体：网格按「一格一个字符」算，比例字体下 dir 的列会歪、
        # 光标也会跟字符越来越错位（QSS 里全局字体是雅黑的，这里要盖掉）
        font = mono_font(10)
        self.setFont(font)
        self.document().setDefaultFont(font)
        self._fmt_cache: dict[tuple, QTextCharFormat] = {}
        # 同一个按键 Windows 会派发两个 KeyPress（WM_KEYDOWN 一个、WM_CHAR 一个），
        # 记一下刚发出去的那份，重复的那个丢掉（否则敲一下出两个字符、回车跑两次）
        self._last_key_text = ""
        self._last_key_at = 0.0
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(16)
        self._render_timer.timeout.connect(self._flush)
        self._pending: Screen | None = None
        self._last_rows = 0
        # 光标：只读 QTextEdit 自己不画插入符，终端没有光标就没法判断「字会敲到哪」。
        # 这里按 shell 的光标位置画一个方块，500ms 闪一下。
        self._screen: Screen | None = None
        self._caret_on = True
        # 视口跟不跟 shell 的光标走。不能用「滚到底了吗」当判据：光标那行下面
        # 还有几行空白，跟到位时滚动条本来就不在最大值上，下一次刷新就会误判成
        # 「用户滚上去了」，从此不再跟 —— 表现就是滚动条停在半路、提示符跑出视野。
        # 所以单独记一个标志：用户自己滚动才改它（敲键盘时重新打开）。
        self._follow = True
        self._self_scroll = False        # 程序自己滚的，别当成用户操作
        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self._blink = QTimer(self)
        self._blink.setInterval(500)
        self._blink.timeout.connect(self._toggle_caret)
        self._blink.start()

    def _toggle_caret(self) -> None:
        self._caret_on = not self._caret_on
        self.viewport().update()

    def _on_scrolled(self, value: int) -> None:
        """用户自己拖/滚：贴到底就恢复跟随，滚上去就先别打扰他。"""
        if self._self_scroll:
            return
        sb = self.verticalScrollBar()
        self._follow = value >= sb.maximum() - 4

    def _caret_rect(self) -> QRect | None:
        """shell 光标在视口里的方块位置（不在可视范围就返回 None）。"""
        sc = self._screen
        if sc is None or sc.cursor_hidden:
            return None
        row = len(sc.scrollback) + sc.y
        block = self.document().findBlockByNumber(row)
        if not block.isValid():
            return None
        rect = self.cursorRect(QTextCursor(block))
        _fm, cw = _cell_metrics(self)
        cw = int(round(cw))
        h = max(6, rect.height())
        x = rect.left() + sc.x * cw
        y = rect.top()
        if y < 0 or y + h > self.viewport().height() + 2:
            return None
        if x < 0 or x + cw > self.viewport().width():
            return None
        return QRect(x, y, cw, h)

    def paintEvent(self, ev) -> None:      # noqa: N802
        super().paintEvent(ev)
        if not self._caret_on:
            return
        rect = self._caret_rect()
        if rect is None:
            return
        painter = QPainter(self.viewport())
        color = QColor("#d97757")
        color.setAlpha(110)
        painter.fillRect(rect, color)
        painter.end()

    # -------------------------------------------------------------- 渲染
    def show_screen(self, screen: Screen, force: bool = False) -> None:
        self._pending = screen
        self._screen = screen
        if force:
            self._flush()
        elif not self._render_timer.isActive():
            self._render_timer.start()

    def _flush(self) -> None:
        screen = self._pending
        if screen is None:
            return
        sb = self.verticalScrollBar()
        old_value = sb.value()
        self._self_scroll = True         # 重建文档时滚动条会自己动，别算成用户操作
        try:
            self._rebuild(screen, old_value)
        finally:
            self._self_scroll = False
        self._render_timer.stop()

    def _rebuild(self, screen: Screen, old_value: int) -> None:
        sb = self.verticalScrollBar()
        rows = screen.lines()
        cur = QTextCursor(self.document())
        cur.select(QTextCursor.Document)
        cur.removeSelectedText()
        cur.movePosition(QTextCursor.End)
        for i, row in enumerate(rows):
            if i:
                cur.insertText("\n", self._format((None, None, False)))
            run_text, run_fmt = "", row[0][1] if row else (None, None, False)
            for ch, fmt in row:
                if fmt != run_fmt:
                    if run_text:
                        cur.insertText(run_text, self._format(run_fmt))
                    run_text, run_fmt = ch, fmt
                else:
                    run_text += ch
            if run_text:
                cur.insertText(run_text, self._format(run_fmt))
        self._last_rows = len(rows)
        if self._follow:
            self._scroll_to_caret(screen)
        else:
            # 用户滚上去看历史：位置别因为重建文档而乱跳
            sb.setValue(min(old_value, sb.maximum()))

    def _scroll_to_caret(self, screen: Screen) -> None:
        """把 shell 光标那行贴到视口底部（终端都是这么跟的）。

        只 ensureCursorVisible 的话光标会停在视口下沿往上一点点（因为光标行下面
        还有网格空白行），滚动条就永远差那几行 —— 看着像「没跟上输入区」。
        """
        self._self_scroll = True
        try:
            sb = self.verticalScrollBar()
            row = len(screen.scrollback) + screen.y
            block = self.document().findBlockByNumber(row)
            cur = QTextCursor(self.document())
            if block.isValid():
                cur.setPosition(block.position())
            else:
                cur.movePosition(QTextCursor.End)
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            gap = self.viewport().height() - 6 - self.cursorRect().bottom()
            if gap > 0:
                sb.setValue(max(0, sb.value() - gap))
        finally:
            self._self_scroll = False

    def _format(self, key: tuple) -> QTextCharFormat:
        fmt = self._fmt_cache.get(key)
        if fmt is not None:
            return fmt
        fg, bg, bold = key
        fmt = QTextCharFormat()
        if fg:
            fmt.setForeground(QColor(fg))
        if bg:
            fmt.setBackground(QColor(bg))
        if bold:
            f = QFont(self.font())
            f.setBold(True)
            fmt.setFont(f)
        self._fmt_cache[key] = fmt
        return fmt

    # -------------------------------------------------------------- 键盘
    def focusNextPrevChild(self, _next: bool) -> bool:  # noqa: N802
        """Tab 是给 shell 的补全键，不能拿去换焦点。

        QWidget 默认会在推 keyPressEvent 之前把 Tab/Backtab 吃掉去切换焦点，
        结果按 Tab 一次焦点就跑到下拉框上、后面的字全敲给下拉框（看着就是卡住）。
        这里返回 False = 这个键我们没处理，Qt 就会照常发给 keyPressEvent。
        """
        return False

    def keyPressEvent(self, ev) -> None:  # noqa: N802
        # Windows 上一次按键会来两个 KeyPress：先 WM_KEYDOWN 派生的（带 key()），
        # 紧跟着 WM_CHAR 派生的（key()==0、只有 text）。两个都往上发，敲一个字出两个、
        # 按一次回车就发两个 \r（看着像命令跑了两遍）。后一个跟刚发出去的完全一样就丢。
        if (ev.key() == 0 and ev.text() and ev.text() == self._last_key_text
                and time.time() - self._last_key_at <= 0.25):
            return
        text = self._encode(ev)
        if text is not None:
            if text:
                self._caret_on = True          # 一敲键盘光标立刻回来
                self._follow = True            # 也是「跳回输入区」的信号
                self.viewport().update()
                self._last_key_text = text
                self._last_key_at = time.time()
                self.typed.emit(text)
            return
        super().keyPressEvent(ev)

    def _encode(self, ev) -> str | None:
        mods = ev.modifiers()
        key = ev.key()
        ctrl = bool(mods & Qt.ControlModifier)
        shift = bool(mods & Qt.ShiftModifier)
        # 复制：有选中内容时 Ctrl+C 走复制，否则发给 shell 当中断
        if ctrl and shift and key == Qt.Key_C:
            self.copy()
            return ""
        if ctrl and key == Qt.Key_C:
            if self.textCursor().hasSelection():
                self.copy()
                return ""
            return "\x03"
        if ctrl and key == Qt.Key_V:
            data = QApplication.clipboard().text()
            return data.replace("\r\n", "\r").replace("\n", "\r")
        special = {
            Qt.Key_Return: "\r", Qt.Key_Enter: "\r", Qt.Key_Backspace: "\x7f",
            Qt.Key_Tab: "\t", Qt.Key_Backtab: "\x1b[Z", Qt.Key_Escape: "\x1b",
            Qt.Key_Up: "\x1b[A", Qt.Key_Down: "\x1b[B", Qt.Key_Right: "\x1b[C",
            Qt.Key_Left: "\x1b[D", Qt.Key_Home: "\x1b[H", Qt.Key_End: "\x1b[F",
            Qt.Key_Delete: "\x1b[3~", Qt.Key_Insert: "\x1b[2~",
            Qt.Key_PageUp: "\x1b[5~", Qt.Key_PageDown: "\x1b[6~",
        }
        if key in special:
            return special[key]
        if ctrl and Qt.Key_A <= key <= Qt.Key_Z:
            return chr(key - Qt.Key_A + 1)
        if ctrl:
            return ""
        text = ev.text()
        return text or None

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self.resized.emit()


def terminal_size(view: QTextEdit) -> tuple[int, int]:
    """按字体度量算 rows×cols，给 PTY 用。

    尺寸必须**只看控件本身**，不能看 viewport：滚动条是按需出现的，viewport 会跟着
    变宽变窄 → 算出来的列数忽大忽小 → 一屏内容一渲染就触发一次「尺寸变了」→
    shell 就问一次 CPR → 你在那一刻敲的字被它当答复吃掉（看起来就是「拖完面板
    第一个字没了」）。这里用控件尺寸减固定内边距/滚动条宽度，滚动条来回出现也不变。
    """
    fm = QFontMetricsF(view.document().defaultFont())
    w = max(20, view.width() - 26)               # 左右 padding + 竖向滚动条
    h = max(2, view.height() - 16)               # 上下 padding + 横向滚动条
    cols = max(20, int(w // max(1.0, fm.horizontalAdvance("M"))))
    rows = max(2, int(h // max(1.0, fm.lineSpacing())))
    return rows, cols


BASH_INIT = (
    "export PATH=/usr/local/bin:/usr/bin:/bin:$PATH; "
    "export LANG=C.UTF-8; export PYTHONIOENCODING=utf-8; "
    "PS1='\\[\\033[32m\\]\\u@\\h\\[\\033[0m\\]:\\[\\033[33m\\]\\w\\[\\033[0m\\]$ '; "
    "clear"
)
BASH_ARGV = ["--norc", "--noprofile", "-i"]
INSTALL_ID = "bash-install"


def _wsl_bash() -> str:
    """WSL 里的 bash —— 只有默认发行版真的有 /bin/bash 才算数。

    机器上装着 docker-desktop 那类发行版时 `bash.exe` 存在、但里面没有 bash，
    开出来是一个立刻关掉的窗口，所以先探一下再决定要不要摆到下拉里。
    """
    wsl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "bash.exe"
    if not wsl.exists():
        return ""
    try:
        proc = subprocess.run([str(wsl), "-c", "bash -c 'exit 0'"],
                              capture_output=True, timeout=6)
        return str(wsl) if proc.returncode == 0 else ""
    except Exception:                       # noqa: BLE001
        return ""


_BASH_SPECS: list | None = None


def refresh_bash_specs() -> None:
    """装好新的 bash 之后让缓存失效。"""
    global _BASH_SPECS
    _BASH_SPECS = None


def _bash_specs() -> list:
    """本机能开的 bash（探测一次，结果缓存）。

    只认独立的 bash（MSYS2 / Cygwin / 本项目自己下的那份），Git for Windows
    里那份不再用；一个都没有时最后一项是「装一个」。
    """
    global _BASH_SPECS
    if _BASH_SPECS is not None:
        return _BASH_SPECS
    specs = []
    found = bash_shell.find_bash()
    for i, item in enumerate(found):
        specs.append({
            "id": "bash" if i == 0 else f"bash-{i + 1}",
            "label": bash_shell.bash_label(item),
            "tip": f"{item['path']}\n独立安装的 GNU bash（不是 Git 里那份）",
            # --noprofile/--norc：MSYS2 的 /etc/profile 在 ConPTY 下会卡住不动
            # （只发出光标查询就再也不出提示符），跳过启动脚本、环境由 init 自己设
            "argv": [item["path"], *BASH_ARGV],
            "init": BASH_INIT,
        })
    wsl = _wsl_bash()
    if wsl:
        specs.append({
            "id": "bash-wsl",
            "label": "bash（WSL）",
            "tip": "WSL 发行版里的 bash，路径是 /mnt/d/... 那一套",
            "argv": [wsl, *BASH_ARGV],
            "init": BASH_INIT,
        })
    specs.append({
        "id": INSTALL_ID,
        "label": "＋ 装一个独立 bash",
        "tip": "从 GitHub 下 MSYS2 base（约 40MB）到 .tools\\msys2，只给这个终端用",
        "argv": [],
        "init": "",
        "install": True,
    })
    _BASH_SPECS = specs
    return specs


def shell_specs() -> list[dict]:
    """当前机器上能开的 shell。cmd / PowerShell 总是有，bash 看装没装。"""
    specs = [
        {
            "id": "powershell",
            "label": "PowerShell",
            "tip": "系统自带的 Windows PowerShell",
            "argv": ["powershell.exe", "-NoLogo", "-NoProfile"],
            "init": ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                     "$OutputEncoding=[Text.Encoding]::UTF8;Clear-Host"),
        },
        {
            "id": "cmd",
            "label": "cmd",
            "tip": "Windows 命令提示符",
            "argv": ["cmd.exe"],
            "init": "chcp 65001>nul & cls",
        },
    ]
    specs.extend(_bash_specs())
    return specs


class _NoWheelCombo(QComboBox):
    """滚轮不切项的下拉。

    终端头部这个下拉就贴在地图和终端中间，滚地图/滚输出时鼠标顺手划过去，
    QComboBox 会就地换一项 —— 换的又是 shell，等于把正在跑的会话整个重开。
    这里只在弹出列表已经打开时把滚轮让给列表，其余情况一律吞掉。
    """

    def wheelEvent(self, ev) -> None:      # noqa: N802
        if self.view().isVisible():
            super().wheelEvent(ev)
        else:
            ev.ignore()


class TerminalPage(QWidget):
    """一个终端标签页：一条常驻的 shell 会话，切 shell 会重开。"""

    busy_changed = Signal(bool)
    _bash_progress = Signal(float, int, int)
    _bash_stage = Signal(str)
    _bash_done = Signal(str)
    _bash_failed = Signal(str)

    HINT = "直接敲命令 · Enter 执行 · Ctrl+C 中断 · ↑↓ 翻历史（shell 自己的）"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("termPage")
        self._cwd = ROOT
        self._specs = shell_specs()
        self._proc = None
        self._queue: list[tuple[int, str | None]] = []
        self._lock = threading.Lock()
        self._alive = False
        self._closing = False
        self._gen = 0                      # 会话代号：旧会话的尾巴不能算到新会话头上
        self.screen = Screen(30, 100)
        # 读线程回 CPR 用（见 _CPR_TOKEN）：光标位置的快照 + 当前 pty 行列 + 写锁
        self._cursor_snap = (1, 1)
        self._pty_size = (30, 100)
        self._wlock = threading.Lock()
        self._pty_resize_timer = QTimer(self)
        self._pty_resize_timer.setSingleShot(True)
        self._pty_resize_timer.timeout.connect(self._apply_pty_size)
        # 刚把新尺寸发给 shell 之后，它要问一次 CPR；问完之前送进去的字会被它当成
        # 答复吃掉 —— 所以尺寸只在手停下来的时候发（见 _apply_pty_size）。
        self._last_input_at = 0.0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.title = QLabel("终端")
        self.title.setObjectName("termTitle")
        head.addWidget(self.title)
        self.shell_box = _NoWheelCombo()
        self.shell_box.setObjectName("termShell")
        self.shell_box.setCursor(Qt.PointingHandCursor)
        self.shell_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        for spec in self._specs:
            self.shell_box.addItem(spec["label"], spec["id"])
            if spec.get("tip"):
                self.shell_box.setItemData(self.shell_box.count() - 1,
                                           spec["tip"], Qt.ToolTipRole)
        head.addWidget(self.shell_box)
        self.cwd_label = QLabel("· 常驻会话")
        self.cwd_label.setObjectName("muted")
        self.cwd_label.setToolTip(f"{self._cwd}\n根目录是工程目录，cd 之后听 shell 自己的提示符")
        head.addWidget(self.cwd_label, 1)
        self.btn_int = self._pill("Ctrl+C", "中断当前命令（等同按 Ctrl+C）")
        self.btn_clear = self._pill("清屏", "清掉滚出来的内容")
        self.btn_restart = self._pill("重启", "杀掉当前 shell 再开一个新的")
        for b in (self.btn_int, self.btn_clear, self.btn_restart):
            head.addWidget(b)
        lay.addLayout(head)

        self.view = TermView()
        lay.addWidget(self.view, 1)

        self.hint = QLabel(self.HINT)
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

        self.view.typed.connect(self._on_typed)
        self.view.resized.connect(self._on_view_resized)
        self.btn_int.clicked.connect(self.interrupt)
        self.btn_clear.clicked.connect(self.clear_screen)
        self.btn_restart.clicked.connect(lambda: self.start())
        # 用 activated：只有用户真的从列表里点了一项才换 shell（滚轮、程序改动都不算）
        self.shell_box.activated.connect(self._on_shell_activated)
        self._bash_progress.connect(self._on_bash_progress)
        self._bash_stage.connect(self._on_bash_stage)
        self._bash_done.connect(self._on_bash_done)
        self._bash_failed.connect(self._on_bash_failed)
        self._installing = False
        self._prev_shell = "powershell"
        self._stage = ""

        self._timer = QTimer(self)
        self._timer.setInterval(24)
        self._timer.timeout.connect(self._poll)

        if not HAVE_PTY:
            self._show_missing_pty()
        else:
            self.start()
        self.view.show_screen(self.screen, force=True)

    # ------------------------------------------------------------ 小组件
    def _pill(self, text: str, tip: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("termPill")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip(tip)
        btn.setFixedHeight(24)
        return btn

    def _show_missing_pty(self) -> None:
        self.view.hide()
        self.hint.setText("终端需要 pywinpty 才能跑（真终端，不是假模拟）。\n"
                          "装一下：.venv\\Scripts\\python.exe -m pip install pywinpty")
        self.btn_int.setEnabled(False)
        self.btn_restart.setEnabled(False)

    # -------------------------------------------------------- 装一个独立 bash
    def _on_shell_activated(self, idx: int) -> None:
        data = self.shell_box.itemData(idx)
        if data == INSTALL_ID:
            self.install_bash()
            return
        self.start()

    def _rebuild_shell_box(self, select_id: str = "") -> None:
        want = select_id or self.shell_id
        self._specs = shell_specs()
        self.shell_box.blockSignals(True)
        self.shell_box.clear()
        for spec in self._specs:
            self.shell_box.addItem(spec["label"], spec["id"])
            if spec.get("tip"):
                self.shell_box.setItemData(self.shell_box.count() - 1,
                                           spec["tip"], Qt.ToolTipRole)
        hit = [i for i in range(self.shell_box.count())
               if self.shell_box.itemData(i) == want]
        self.shell_box.setCurrentIndex(hit[0] if hit else 0)
        self.shell_box.blockSignals(False)

    def install_bash(self, ask: bool = True) -> bool:
        """从 GitHub 下 MSYS2 base（约 40MB），装好切过去。"""
        if self._installing or not HAVE_PTY:
            return False
        if ask:
            box = QMessageBox(self)
            box.setWindowTitle("装一个独立 bash")
            box.setIcon(QMessageBox.Question)
            box.setText("从 GitHub 下载 MSYS2 base（约 40MB），"
                        "解到 .tools\\msys2，只给这个终端用，不动系统。\n\n继续吗？")
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.setDefaultButton(QMessageBox.No)
            if box.exec() != QMessageBox.Yes:
                self._rebuild_shell_box(self._prev_shell or "powershell")
                return False
        self._prev_shell = self.shell_id if self.shell_id != INSTALL_ID else self._prev_shell
        self._installing = True
        self.hint.setText("正在准备装 bash …")

        def work() -> None:
            try:
                path = bash_shell.install_msys2(
                    progress=lambda f, d, t: self._bash_progress.emit(f, d, t),
                    cancel=lambda: self._closing,
                    stage=lambda txt: self._bash_stage.emit(txt))
            except Exception as exc:            # noqa: BLE001
                self._bash_failed.emit(str(exc))
                return
            self._bash_done.emit(path)

        threading.Thread(target=work, name="bash-install", daemon=True).start()
        return True

    def _on_bash_stage(self, text: str) -> None:
        self._stage = text
        self.hint.setText(f"正在{text} bash …")

    def _on_bash_progress(self, frac: float, done: int, total: int) -> None:
        if self._stage != "下载":
            return
        if total:
            self.hint.setText(f"正在从 GitHub 下载 bash … {frac * 100:.0f}%  "
                              f"{done / 1e6:.0f}/{total / 1e6:.0f} MB")
        else:
            self.hint.setText(f"正在从 GitHub 下载 bash … {done / 1e6:.0f} MB")

    def _on_bash_done(self, path: str) -> None:
        self._installing = False
        refresh_bash_specs()
        self._rebuild_shell_box("bash")
        self.hint.setText(f"bash 装好了（{path}），已经切过去")
        self.start()

    def _on_bash_failed(self, msg: str) -> None:
        self._installing = False
        refresh_bash_specs()
        self._rebuild_shell_box(self._prev_shell or "powershell")
        self.hint.setText(f"装 bash 失败：{msg}")

    # ------------------------------------------------------------ 会话
    @property
    def shell_id(self) -> str:
        return self.shell_box.currentData() or "powershell"

    def _spec(self) -> dict:
        for spec in self._specs:
            if spec["id"] == self.shell_id:
                return spec
        return self._specs[0]

    def select_shell(self, shell_id: str) -> None:
        """代码里换 shell（会重开会话）：下拉选中 + 立刻起新的。"""
        for i in range(self.shell_box.count()):
            if self.shell_box.itemData(i) == shell_id:
                self.shell_box.setCurrentIndex(i)
                if HAVE_PTY:
                    self.start()
                return

    def start(self) -> None:
        """（重）开一条 shell 会话。"""
        if not HAVE_PTY:
            return
        spec = self._spec()
        if spec.get("install") or not spec.get("argv"):
            # 下拉里选中了「装一个独立 bash」：先装，装好再开
            self.install_bash()
            return
        self._stop_proc()
        rows, cols = terminal_size(self.view)
        self._pty_size = (rows, cols)
        self._cursor_snap = (1, 1)
        env = dict(os.environ)
        venv = self._cwd / ".venv" / "Scripts"
        if venv.is_dir():
            env["PATH"] = str(venv) + os.pathsep + env.get("PATH", "")
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env.setdefault("TERM", "xterm-256color")
        try:
            self._proc = PtyProcess.spawn(spec["argv"], cwd=str(self._cwd),
                                          env=env, dimensions=(rows, cols))
        except Exception as exc:                       # noqa: BLE001
            self._proc = None
            self.screen = Screen(rows, cols)
            self.screen.feed(f"启动 {spec['label']} 失败：{exc}\n")
            self.view.show_screen(self.screen, force=True)
            return
        self._alive = True
        self.screen = Screen(rows, cols)
        self.view._follow = True
        self.view.setFocus()
        self.busy_changed.emit(True)
        self._gen += 1
        gen = self._gen
        # shell 刚起来时先别急着塞命令：conhost 会把「还没准备好」的输入直接吃掉。
        # 判据是「输出安静下来了」——横幅和提示符打完、0.35s 没新字节，就可以发了。
        self._init_pending = True
        self._pending_writes = []
        self._init_line = spec["init"]
        self._rx_bytes = 0
        self._last_rx = time.time()
        threading.Thread(target=self._read_loop, args=(self._proc, gen),
                         daemon=True).start()
        self._init_timer = QTimer(self)
        self._init_timer.setSingleShot(True)
        self._init_timer.setInterval(4000)     # 兜底：万一 shell 一声不吭
        self._init_timer.timeout.connect(lambda: self._send_init(gen))
        self._init_timer.start()
        self._timer.start()

    def _send_init(self, gen: int) -> None:
        if gen != self._gen or not self._alive or not self._init_pending:
            return
        self._init_pending = False
        self._write_raw(self._init_line + "\r")
        pending, self._pending_writes = self._pending_writes, []
        for text in pending:
            self._write_raw(text)

    def _read_loop(self, proc, gen: int) -> None:
        while True:
            try:
                data = proc.read(4096)
            except Exception:                          # noqa: BLE001
                break
            if not data:
                break
            if gen == self._gen:
                self._answer_cpr(proc, data)          # 当场回，见 _CPR_TOKEN
            with self._lock:
                self._queue.append((gen, data))
        with self._lock:
            self._queue.append((gen, None))

    def _answer_cpr(self, proc, data: str) -> None:
        """读线程里立刻回 ESC[6n。

        Cygwin/MSYS2 的 bash 尺寸一变就问一次「光标在哪」，答复晚一点（实测 30ms）
        它就把你刚敲的字当成答复吃掉；走 UI 线程那条 24ms 轮询根本来不及。
        位置优先用同一块里它自己刚发的 CUP，没有就用上一次喂屏幕模型时的光标。
        """
        if "\x1b[6n" not in data:
            return
        row, col = self._cursor_snap
        rows, cols = self._pty_size
        try:
            for m in _CPR_TOKEN.finditer(data):
                if m.group(1) is None:                # ESC[6n
                    r = max(1, min(rows, row))
                    c = max(1, min(cols, col))
                    with self._wlock:
                        proc.write(f"\x1b[{r};{c}R")
                else:
                    row, col = int(m.group(1)), int(m.group(2))
        except Exception:                             # noqa: BLE001
            pass

    @Slot()
    def _poll(self) -> None:
        chunks = []
        eof = False
        with self._lock:
            pending = self._queue
            self._queue = []
        for gen, item in pending:
            if gen != self._gen:            # 上一代会话的残余
                continue
            if item is None:
                eof = True
            else:
                chunks.append(item)
        if chunks:
            changed = False
            for c in chunks:
                self._rx_bytes += len(c)
                changed = self.screen.feed(c) or changed
                self._cursor_snap = (self.screen.y + 1, self.screen.x + 1)
            self._last_rx = time.time()
            if changed:
                self.view.show_screen(self.screen)
        if self.screen.out:                     # 光标位置之类的答复，立刻回
            for reply in self.screen.out:
                # CPR（ESC[<行>;<列>R）已经在读线程里回过一次了：再回一遍会变成
                # 一串多余的转义序列留在 shell 的输入里，readline 会拿它当按键解析，
                # 表现为「第一下敲的字被吞掉 / 提示符重画」。
                if reply.startswith("\x1b[") and reply.endswith("R"):
                    continue
                self._write_raw(reply)
            self.screen.out.clear()
        if (self._init_pending and self._alive and self._rx_bytes >= 60
                and time.time() - self._last_rx >= 0.35):
            self._init_timer.stop()
            self._send_init(self._gen)
        if eof and self._alive and not self._closing:
            self._alive = False
            self._timer.stop()
            self.screen.feed("\n[会话已结束 · 点「重启」再开一个]\n")
            self.view.show_screen(self.screen, force=True)
            self.busy_changed.emit(False)

    def _write(self, text: str) -> None:
        """键盘/外部输入：初始化没做完先攒着，别跟设编码的命令抢行。"""
        if not self._alive or self._proc is None:
            return
        if self._init_pending:
            self._pending_writes.append(text)
            return
        if self._pty_resize_timer.isActive():
            # 尺寸还没告诉 shell 就先补发过去（它随后会问一次 CPR，UI 线程马上答）
            self._pty_resize_timer.stop()
            self._apply_pty_size()
        self._last_input_at = time.time()
        self._write_raw(text)

    def _write_raw(self, text: str) -> None:
        if not self._alive or self._proc is None:
            return
        try:
            with self._wlock:
                self._proc.write(text)
        except Exception:                              # noqa: BLE001
            pass

    # ------------------------------------------------------------ 对外动作
    def run(self, command: str) -> None:
        """把一行命令写到 shell 里（测试和外部调用用）。"""
        self._write(command + "\r")

    def interrupt(self) -> None:
        self._write("\x03")

    def clear_screen(self) -> None:
        rows, cols = self.screen.rows, self.screen.cols
        self.view._follow = True              # 清完屏当然跟新的会话
        self.screen = Screen(rows, cols)
        self.view.show_screen(self.screen, force=True)

    def stop(self) -> None:
        """关标签/退出程序时叫：别把 shell 留在后台。"""
        self._closing = True
        self._stop_proc()

    def _stop_proc(self) -> None:
        self._timer.stop()
        self._pty_resize_timer.stop()
        proc, self._proc = self._proc, None
        self._alive = False
        self.busy_changed.emit(False)
        if proc is None:
            return
        try:
            proc.terminate(force=True)
        except Exception:                              # noqa: BLE001
            pass
        try:
            proc.close()
        except Exception:                              # noqa: BLE001
            pass

    def is_busy(self) -> bool:
        """shell 还活着就算 busy（跟以前「命令跑着」的语义对齐）。"""
        return self._alive and self._proc is not None

    def focus_input(self) -> None:
        self.view.setFocus()

    # ------------------------------------------------------------ 事件
    def _on_typed(self, text: str) -> None:
        self._write(text)

    def _on_view_resized(self) -> None:
        if not self._alive:
            return
        rows, cols = terminal_size(self.view)
        if (rows, cols) == (self.screen.rows, self.screen.cols):
            return
        self._pty_size = (rows, cols)
        self.screen.resize(rows, cols)               # 自己先按新尺寸画
        # 告诉 shell 的那一下要等手停下来：拖面板时一次拖出十几遍 resize，
        # 每一遍 Cygwin 都会问一次 CPR，问的过程中你敲的字会被它当答复吃掉。
        self._pty_resize_timer.start(120)
        self.view.show_screen(self.screen, force=True)

    def _apply_pty_size(self) -> None:
        if not self._alive or self._proc is None:
            return
        if time.time() - self._last_input_at < 0.25:
            # 正在打字：别在这时候改尺寸。Cygwin 尺寸一变就要问 CPR（见 _CPR_TOKEN），
            # 问的这几毫秒里送进去的字会被当成答复吃掉。等手停下来再发。
            self._pty_resize_timer.start(150)
            return
        rows, cols = self._pty_size
        try:
            self._proc.setwinsize(rows, cols)
        except Exception:                            # noqa: BLE001
            pass

    def closeEvent(self, ev) -> None:                  # noqa: N802
        self.stop()
        super().closeEvent(ev)

    def showEvent(self, ev) -> None:                   # noqa: N802
        super().showEvent(ev)
        if self._alive:
            self._on_view_resized()
        self.view.setFocus()          # 切到这个标签就能直接敲字

    def mousePressEvent(self, ev) -> None:             # noqa: N802
        # 点空白处（不是文字区）也把键盘还回 shell，不然敲字没反应
        self.view.setFocus()
        super().mousePressEvent(ev)
