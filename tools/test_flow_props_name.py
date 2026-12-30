"""流程设计器：节点属性里的「另存图层名」是可下拉的，选项是已加载图层名。"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["GIS_AGENT_PERSIST"] = "0"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import geopandas as gpd
from shapely.geometry import Polygon
from PySide6.QtWidgets import QApplication, QComboBox

from app.engine import Store  # noqa: E402
from app.flow import normalize_flow  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def name_combos(dlg) -> list:
    """只取当前属性面板里的控件（findChildren 会捞到还没销毁的旧控件）。"""
    out = []
    lay = dlg.props_layout
    for i in range(lay.count()):
        w = lay.itemAt(i).widget()
        if (isinstance(w, QComboBox) and w.isEditable()
                and w.itemText(0).startswith("（留空")):
            out.append(w)
    return out


def main() -> int:
    app = QApplication.instance() or QApplication([])
    from native.flow_design import FlowDesignDialog

    st = Store(cache_dir=Path(tempfile.mkdtemp(prefix="flowprops_")))
    a = st.add(gpd.GeoDataFrame({"a": [1]}, geometry=[Polygon([(0, 0), (1, 0), (1, 1)])],
                                crs=4326), "项目红线")
    b = st.add(gpd.GeoDataFrame({"b": [1]}, geometry=[Polygon([(2, 2), (3, 2), (3, 3)])],
                                crs=4326), "林地图斑")
    flow = normalize_flow({
        "name": "测试",
        "nodes": [
            {"id": "n1", "tool": "__input__", "args": {"layer": a.id}},
            {"id": "n2", "tool": "fix_geometry", "args": {"layer": b.id}},
        ],
        "edges": [],
    })
    dlg = FlowDesignDialog(store=st)
    dlg.load_flow(flow)
    app.processEvents()

    item = dlg._node_items["n2"]
    dlg._refresh_props(item)
    app.processEvents()

    combos = name_combos(dlg)
    check("找到了「另存图层名」下拉", len(combos), 1)
    combo = combos[0]
    items = [combo.itemText(i) for i in range(combo.count())]
    print("   下拉项:", items)
    check("第一项是留空/就地改", combo.itemText(0), "（留空 = 就地改原图层）")
    check("列了项目红线", "项目红线" in items, True)
    check("列了林地图斑", "林地图斑" in items, True)
    check("可编辑（能敲新名字）", combo.isEditable(), True)

    idx = combo.findText("项目红线")
    combo.setCurrentIndex(idx)
    combo.activated.emit(idx)
    check("选中后 name 写入节点", (item.node.get("args") or {}).get("name"), "项目红线")

    combo.setEditText("我的新图层")
    combo.lineEdit().editingFinished.emit()
    check("手打的名字也认", (item.node.get("args") or {}).get("name"), "我的新图层")

    combo.setCurrentIndex(0)
    combo.activated.emit(0)
    check("留空就没有 name", (item.node.get("args") or {}).get("name"), None)

    print("[2] 旧流程里已经写死的名字要原样显示出来")
    item.node.setdefault("args", {})["name"] = "林地图斑_修复_2"
    dlg._refresh_props(item)
    app.processEvents()
    combos = name_combos(dlg)
    check("属性面板换成了新控件", len(combos), 1)
    check("显示旧名字", combos[0].currentText(), "林地图斑_修复_2")

    print("[3] 长图层名不能把属性面板撑破（右侧被窗口切掉）")
    long_name = "万载县_群芳烟花万载县株潭镇年产80万箱烟花技改项目_林地图斑_20261105"
    st.add(gpd.GeoDataFrame({"c": [1]}, geometry=[Polygon([(4, 4), (5, 4), (5, 5)])],
                            crs=4326), long_name)
    item.node.setdefault("args", {})["name"] = long_name
    item.node["args"]["layer"] = b.id
    dlg._refresh_props(item)
    app.processEvents()
    too_wide = []
    for i in range(dlg.props_layout.count()):
        w = dlg.props_layout.itemAt(i).widget()
        if w is None:
            continue
        need = w.minimumSizeHint().width()
        if need > 300:
            too_wide.append((type(w).__name__, need))
    check("没有超宽控件", too_wide, [])
    combos = name_combos(dlg)
    check("长名字仍能看到下拉箭头的空间", combos[0].minimumSizeHint().width() <= 300, True)

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
