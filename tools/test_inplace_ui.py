"""就地修改的界面闭环：任务卡标「就地修改」、撤销栈里有一条、Ctrl+Z 能退回去。"""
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
from PySide6.QtWidgets import QApplication, QLabel

from app.engine import Store, _field_calc  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    app = QApplication.instance() or QApplication([])
    from native.app import MainWindow

    win = MainWindow()
    win.store = Store(cache_dir=Path(tempfile.mkdtemp(prefix="edit_ui_")))
    gdf = gpd.GeoDataFrame(
        {"a": [1, 2]},
        geometry=[Polygon([(0, 0), (1, 0), (1, 1), (0, 1)]),
                  Polygon([(2, 2), (3, 2), (3, 3), (2, 3)])], crs=4326)
    lay = win.store.add(gdf, "地块")
    win.current_layer = lay.id
    win.refresh_layers()
    app.processEvents()

    old_cols = list(win.store.get(lay.id).gdf.columns)
    r = _field_calc(win.store, lay.id, "双倍", "a * 2")
    new_cols = list(win.store.get(lay.id).gdf.columns)
    check("引擎就地加上了字段", "双倍" in new_cols, True)
    check("图层数没变", len(win.store.layers), 1)

    step = {"tool": "field_calc", "label": "字段计算", "status": "ok",
            "message": r.message, "warnings": [], "elapsed": 0.12,
            "layer": r.layer.meta(), "edited": True, "data": {}}
    res = {"user": "给地块加个双倍字段", "steps": [step], "lines": [r.message],
           "reply": r.message}
    win._on_plan_done(res)
    app.processEvents()

    print("[1] 撤销栈")
    check("推了一条 undo", len(win._undo_stack), 1)
    check("类型是 edit", win._undo_stack[0]["kind"], "edit")
    check("记了旧数据", len(win._undo_stack[0]["items"]), 1)

    print("[2] 任务卡")
    texts = [l.text() for l in win.chat.findChildren(QLabel) if l.text()]
    check("卡片写了「就地修改」", any("就地修改" in t for t in texts), True)
    check("没有「＋ 新图层」", any(t.startswith("＋ 新图层") for t in texts), False)

    print("[3] 撤销 / 重做")
    win.undo()
    app.processEvents()
    check("撤销后字段没了", list(win.store.get(lay.id).gdf.columns), old_cols)
    check("图层数还是 1", len(win.store.layers), 1)
    win.redo()
    app.processEvents()
    check("重做后字段回来了", "双倍" in win.store.get(lay.id).gdf.columns, True)

    print("[4] 撤销两条不同的就地修改")
    r2 = _field_calc(win.store, lay.id, "三倍", "a * 3")
    check("现在有两份修改", len(win.store.edit_log), 1)
    win._push_undo({"kind": "edit", "items": win.store.take_edit_log()})
    win.undo()
    win.undo()
    app.processEvents()
    check("连撤两次回到最初", list(win.store.get(lay.id).gdf.columns), old_cols)

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
