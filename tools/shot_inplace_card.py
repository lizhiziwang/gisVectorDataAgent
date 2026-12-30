"""给「就地修改」的步骤卡截一张图（真实字体，不显示窗口）。"""
import os
import sys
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
from app.engine import _field_calc  # noqa: E402
from native.app import MainWindow  # noqa: E402

win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1500, 900)
win.show()
app.processEvents()

gdf = gpd.GeoDataFrame(
    {"地块编号": ["A", "B"]},
    geometry=[Polygon([(104.00, 30.50), (104.01, 30.50), (104.01, 30.51), (104.00, 30.51)]),
              Polygon([(104.02, 30.52), (104.03, 30.52), (104.03, 30.53), (104.02, 30.53)])],
    crs=4326)
lay = win.store.add(gdf, "项目红线")
win.current_layer = lay.id
win.refresh_layers()
app.processEvents()

r = _field_calc(win.store, lay.id, "面积亩", "1")
step = {"tool": "field_calc", "label": "字段计算", "status": "ok",
        "message": r.message, "warnings": [], "elapsed": 0.21,
        "layer": r.layer.meta(), "edited": True, "data": {}}
win.chat.add_user("给项目红线加一个字段，面积按亩算")
win.chat.add_agent("在「项目红线」里就地加了字段，没新建图层。", [step])
app.processEvents()
for _ in range(6):
    app.processEvents()

out = ROOT / "tmp" / "inplace_card.png"
win.grab().save(str(out))
print("saved", out)
win.close()
