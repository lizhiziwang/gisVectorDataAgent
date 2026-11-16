"""流程设计弹窗截图（README / 回归留档）。

用法：
    .venv\\Scripts\\python.exe tools\\shot_flow.py                 # 存 docs/perf/flow-*.png
    .venv\\Scripts\\python.exe tools\\shot_flow.py out-dir 60
"""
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
SAMPLES = [os.path.join(ROOT, "samples", n) for n in
           ("地块.geojson", "道路.geojson", "行政区.geojson")]

out_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "perf")
budget = float(sys.argv[2]) if len(sys.argv) > 2 else 60
os.makedirs(out_dir, exist_ok=True)

app = QApplication(sys.argv)
win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1440, 900)
win.show()
app.processEvents()

paths = [p for p in SAMPLES if os.path.exists(p)]
t0 = time.perf_counter()
win.load_paths(paths)
print(f"载入 {len(paths)} 个样例", flush=True)
while time.perf_counter() - t0 < budget:
    app.processEvents()
    time.sleep(0.02)
    if len(win.store.layers) >= len(paths) and not win.map._has_pending():
        break
app.processEvents()

# 顶栏（含新的「流程设计」按钮）
win.grab().copy(0, 0, win.width(), 58).save(os.path.join(out_dir, "flow-topbar.png"))

dlg = FlowDesignDialog(win, store=win.store, planner=win.planner, win=win)
dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
dlg.resize(1340, 800)
dlg.show()
app.processEvents()
dlg.flow["name"] = "缓冲-裁剪-统计示例"
dlg.name_edit.setText(dlg.flow["name"])

if len(win.store.layers) >= 2:
    layers = list(win.store.layers.values())
    src = dlg.add_tool("buffer", QPointF(60, 70))
    clip = dlg.add_tool("clip", QPointF(380, 190))
    stats = dlg.add_tool("area_stats", QPointF(700, 80))
    if src is not None:
        src.node["args"].update({"layer": layers[0].id,
                                 "distance": 300, "unit": "m"})
        src.update()
    if clip is not None and src is not None:
        clip.node["args"]["mask"] = layers[-1].id
        dlg.connect_nodes(src, clip, "layer")
    if stats is not None and clip is not None:
        dlg.connect_nodes(clip, stats, "layer")
        stats.node["args"]["group_by"] = "类型"
        stats.update()
    dlg.auto_layout()
    dlg.scene.clearSelection()
    dlg.set_status("示例：地块做 300 米缓冲区 → 用行政区裁剪 → 按类型统计面积。")
    app.processEvents()

    # 真跑一遍，截图里带成功状态和日志更像「用起来」的样子
    dlg.run_flow()
    t1 = time.perf_counter()
    while dlg._runner is not None and time.perf_counter() - t1 < 60:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    if src is not None:
        dlg.scene.clearSelection()
        src.setSelected(True)
        dlg._refresh_props(src)
    dlg.fit_view()
    app.processEvents()
    time.sleep(0.3)
    app.processEvents()

dlg.grab().save(os.path.join(out_dir, "flow-design.png"))
print(f"已截图 {out_dir}/flow-topbar.png、flow-design.png", flush=True)

dlg.close()
app.processEvents()

# 第二张：Agent 一句话直接搭图（强制走离线规则，避免截图时联网）
dlg2 = FlowDesignDialog(win, store=win.store, planner=win.planner, win=win)
dlg2.setAttribute(Qt.WA_DontShowOnScreen, True)
dlg2.resize(1340, 800)
dlg2.show()
app.processEvents()
if len(win.store.layers) >= 2:
    win.current_layer = layers[0].id
    import native.flow_design as _fd

    real_cfg = _fd.load_cfg
    _fd.load_cfg = lambda: {}
    try:
        dlg2.chat_input.setText("输入一份矢量图层，然后生成500m的缓冲区，再按类型统计面积")
        dlg2.send_chat()
        t2 = time.perf_counter()
        while dlg2._design_worker is not None and time.perf_counter() - t2 < 60:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
    finally:
        _fd.load_cfg = real_cfg
    dlg2.run_flow()
    t3 = time.perf_counter()
    while dlg2._runner is not None and time.perf_counter() - t3 < 60:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    nodes = list(dlg2._node_items.values())
    if nodes:
        dlg2.scene.clearSelection()
        nodes[0].setSelected(True)
        dlg2._refresh_props(nodes[0])
    dlg2.fit_view()
    app.processEvents()
    time.sleep(0.3)
    app.processEvents()
    dlg2.grab().save(os.path.join(out_dir, "flow-agent.png"))
    print(f"已截图 {out_dir}/flow-agent.png", flush=True)
    dlg2.close()
    app.processEvents()

win.close()
app.processEvents()
