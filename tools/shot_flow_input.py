"""流程设计器右下角「Agent 搭流程」输入区的新样式，真实字体、不上屏。"""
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
from app.engine import Store  # noqa: E402
from native.theme import QSS  # noqa: E402

app.setStyleSheet(QSS)          # 真实应用里这段在主窗口上，截图得手动挂一下
from native.flow_design import FlowDesignDialog  # noqa: E402

dlg = FlowDesignDialog(store=Store())
dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
dlg.resize(1296, 839)
dlg.show()
for _ in range(12):
    app.processEvents()

dlg._on_chat_input_height(104)
dlg.chat_input.setPlainText(
    "用行政区把林地图斑裁一下，再按乡镇统计面积，"
    "小于 1 公顷的碎斑单独挑出来导出一份 gdb 到桌面。")
for _ in range(10):
    app.processEvents()

out = ROOT / "tmp" / "flow_input.png"
dlg.grab().save(str(out))
print("saved", out, "input h =", dlg.chat_input.height())
dlg.close()

