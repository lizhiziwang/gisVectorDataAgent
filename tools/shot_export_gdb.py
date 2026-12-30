"""给「导出 GDB」步骤卡截一张图（真实字体，不显示窗口）。"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ["GIS_AGENT_PERSIST"] = "0"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
from native.app import MainWindow

win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1500, 900)
win.show()
app.processEvents()

gdb = Path(tempfile.mkdtemp()) / "万载县_群芳烟花_等2层.gdb"
gdb.mkdir()
for i in range(3):
    (gdb / f"a0000000{i}.gdbtable").write_bytes(b"x" * 40000)

steps = [{
    "tool": "export_gdb", "label": "导出 GDB", "status": "ok",
    "message": "已写入 2 个图层 · 0.32 MB → 万载县_群芳烟花_等2层.gdb",
    "args": {"layers": ["项目红线", "林地图斑"], "path": str(gdb)},
    "warnings": [],
    "data": {"path": str(gdb), "layers": ["项目红线", "林地图斑"], "count": 2},
    "elapsed": 1.84,
}]
win.chat.add_user("这两个图层导出一份新的 gdb 文件到桌面")
win.chat.add_agent("已把 2 个图层导出到桌面。", steps)
app.processEvents()
for _ in range(6):
    app.processEvents()

out = ROOT / "tmp" / "export_gdb_card.png"
win.grab().save(str(out))
print("saved", out)
win.close()
