"""对话面板拖窄/拖宽后的样子（检查气泡有没有跟着重排），真实字体不显示窗口。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ["GIS_AGENT_PERSIST"] = "0"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
from native.app import MainWindow  # noqa: E402

win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1500, 900)
win.show()
for _ in range(10):
    app.processEvents()

win.chat.add_user("把项目红线和林地图斑两个图层导出一份新的 gdb 到桌面")
win.chat.add_agent(
    "已把 2 个图层导出到桌面同一个 .gdb。\n"
    "· 万载县_群芳烟花万载县株潭镇年产80万箱烟花技改项目_项目红线_20261105\n"
    "· 万载县_群芳烟花万载县株潭镇年产80万箱烟花技改项目_林地图斑_20261105\n"
    "坐标系统一到第一个图层的 EPSG:4526，属性表原样保留。",
    [{"tool": "export_gdb", "label": "导出 GDB", "status": "ok",
      "message": "已写入 2 个图层 · 0.28 MB → 万载县_群芳烟花_林地图斑_20261105_v2.gdb",
      "args": {"layers": ["项目红线", "林地图斑"]}, "warnings": [],
      "data": {"count": 2}, "elapsed": 0.09}])
win.chat.add_user("再帮我检查一下自相交")
win.chat.add_agent("检测到 1 个自相交面要素，容差 0.0；要不要就地修复？")
for _ in range(8):
    app.processEvents()

for width in (340, 543):
    win.chat_handle._set_width(width)
    win.chat.begin_drag_resize()
    win.chat.end_drag_resize()
    for _ in range(10):
        app.processEvents()
    out = ROOT / "tmp" / f"chat_width_{win.chat_panel.width()}.png"
    win.chat_panel.grab().save(str(out))
    print("saved", out, "panel", win.chat_panel.width(),
          "max bubble", max((f.width() for f in win.chat._bubble_frames), default=0))
win.close()
