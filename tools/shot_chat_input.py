"""对话输入框拖高后的样子（多行指令），真实字体、不显示窗口。"""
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

win.chat.add_user("把项目红线和林地图斑导出成一份新的 gdb 到桌面")
win.chat.add_agent("已把 2 个图层导出到桌面同一个 .gdb，坐标系统一到 EPSG:4526。")
win.chat.set_input_height(150)
win.chat.input.setPlainText(
    "按乡镇统计林地图斑的面积，顺便把小于 1 公顷的碎斑挑出来，"
    "结果单独存一层并导出 gdb 到桌面，文件名用「林地图斑_按乡镇统计_20261209」。")
for _ in range(10):
    app.processEvents()

out = ROOT / "tmp" / "chat_input_height.png"
win.chat.grab().save(str(out))
print("saved", out, "input h =", win.chat.input_height())
win.close()
