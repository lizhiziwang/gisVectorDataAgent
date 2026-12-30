"""给流程设计器的「另存图层名」下拉截一张图（真实字体，不显示窗口）。"""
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

from app.engine import Store  # noqa: E402
from app.flow import normalize_flow  # noqa: E402

app = QApplication.instance() or QApplication([])
from native.flow_design import FlowDesignDialog  # noqa: E402

st = Store(cache_dir=Path(tempfile.mkdtemp(prefix="shot_props_")))
a = st.add(gpd.GeoDataFrame(
    {"a": [1]}, geometry=[Polygon([(104.0, 30.5), (104.01, 30.5), (104.01, 30.51)])],
    crs=4326), "项目红线")
b = st.add(gpd.GeoDataFrame(
    {"b": [1, 2]}, geometry=[Polygon([(104.02, 30.5), (104.03, 30.5), (104.03, 30.51)]),
                             Polygon([(104.04, 30.5), (104.05, 30.5), (104.05, 30.51)])],
    crs=4326), "万载县_群芳烟花万载县株潭镇年产80万箱烟花技改项目_林地图斑_20261105")

flow = normalize_flow({
    "name": "自相交检查修复并导出 GDB",
    "nodes": [
        {"id": "n1", "tool": "__input__", "args": {"layer": b.id}, "x": 40, "y": 40},
        {"id": "n2", "tool": "fix_geometry", "args": {"layer": b.id}, "x": 300, "y": 40},
        {"id": "n3", "tool": "export_gdb",
         "args": {"layers": [b.id], "dest": str(Path.home() / "Desktop")},
         "x": 560, "y": 40},
    ],
    "edges": [{"from": "n1", "to": "n2", "port": "layer"},
              {"from": "n2", "to": "n3", "port": "layers"}],
})

dlg = FlowDesignDialog(store=st)
dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
dlg.resize(*[int(v) for v in (sys.argv[1] if len(sys.argv) > 1 else "1380x839").split("x")])
dlg.show()
dlg.load_flow(flow)
app.processEvents()
item = dlg._node_items["n2"]
dlg._select_only(item)
dlg._refresh_props(item)
app.processEvents()
for _ in range(6):
    app.processEvents()

out = ROOT / "tmp" / f"flow_props_name_{sys.argv[1] if len(sys.argv) > 1 else '1380x839'}.png"
dlg.grab().save(str(out))
print("saved", out)
dlg.close()


