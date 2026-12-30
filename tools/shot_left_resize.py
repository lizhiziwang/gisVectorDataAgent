"""给「左栏拖宽」截一张图：左栏拉到 372，右侧留出把手位置（真实字体，不显示窗口）。"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ["GIS_AGENT_PERSIST"] = "0"

import geopandas as gpd
from shapely.geometry import Polygon
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
from native.app import MainWindow  # noqa: E402

win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1500, 900)
win.show()
app.processEvents()

tmp = Path(tempfile.mkdtemp(prefix="shot_left_"))
for name, n in (("万载县_林地图斑", 6), ("项目红线", 1)):
    geoms = [Polygon([(114 + i * 0.01, 28 + j * 0.01),
                      (114.008 + i * 0.01, 28 + j * 0.01),
                      (114.008 + i * 0.01, 28.008 + j * 0.01)]) for i in range(n) for j in range(2)]
    win.store.add(gpd.GeoDataFrame({"name": list(range(len(geoms)))},
                                   geometry=geoms, crs=4326), name)
win.refresh_layers()
app.processEvents()

width = int(sys.argv[1]) if len(sys.argv) > 1 else 372
win.left_handle._set_width(width)
win._sync_min_window_width()
app.processEvents()
for _ in range(8):
    app.processEvents()

out = ROOT / "tmp" / f"left_panel_{win.left_panel.width()}.png"
win.grab().save(str(out))
print("saved", out, "left width =", win.left_panel.width(),
      "handle at", win.left_handle.mapTo(win, win.left_handle.rect().topLeft()).x())
win.close()
