"""临时：检查节点内文字排版（不参与回归）。"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from native.app import MainWindow
from native.flow_design import FlowDesignDialog

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES = [os.path.join(ROOT, "samples", n) for n in ("地块.geojson", "道路.geojson")]
app = QApplication(sys.argv)
win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1200, 800)
win.show()
app.processEvents()
win.load_paths([p for p in SAMPLES if os.path.exists(p)])
t0 = time.perf_counter()
while time.perf_counter() - t0 < 20:
    app.processEvents()
    time.sleep(0.02)
    if len(win.store.layers) >= 2 and not win.map._has_pending():
        break
app.processEvents()

dlg = FlowDesignDialog(win, store=win.store, planner=win.planner, win=win)
dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
dlg.resize(1200, 760)
dlg.show()
app.processEvents()
lay = win.store.get("地块")
fix = dlg.add_tool("fix_geometry", QPointF(180, 130))
if fix is not None:
    fix.node["args"]["layer"] = lay.id
dlg.run_flow()
t0 = time.perf_counter()
while dlg._runner is not None and time.perf_counter() - t0 < 30:
    app.processEvents()
    time.sleep(0.02)
app.processEvents()
if fix is not None:
    fix.setSelected(True)
    dlg._refresh_props(fix)
dlg.fit_view()
app.processEvents()
time.sleep(0.2)
dlg.grab().save(os.path.join(ROOT, "node-fix.png"))
print("saved node-fix.png", flush=True)
dlg.close()
win.close()
