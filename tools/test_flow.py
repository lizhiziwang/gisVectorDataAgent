"""流程设计（DAG 画布 + Agent 搭图）回归。

覆盖：
· DAG 模型：$prev 转连线、成环边被丢弃、自动排版、必填参数校验；
· 执行器：链式 buffer → area_stats、双输入 clip、layers 多上游 merge；
· Agent 搭图：LLM 返回的 DAG 被解析成节点/连线；没有模型时规则引擎给出链式初稿；
· 界面：顶栏「流程设计」按钮在「Agent 设置」左边；弹窗能加节点、连线、跑出图层。

用法：.venv\\Scripts\\python.exe tools\\test_flow.py
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import geopandas as gpd
from shapely.geometry import Point, Polygon

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def _store():
    from app.engine import Store

    store = Store()
    polys = gpd.GeoDataFrame(
        {"类型": ["a", "b"], "v": [1, 2]},
        geometry=[
            Polygon([(104.00, 30.00), (104.00, 30.01), (104.01, 30.01), (104.01, 30.00)]),
            Polygon([(104.01, 30.00), (104.01, 30.01), (104.02, 30.01), (104.02, 30.00)]),
        ], crs=4326)
    store.add(polys, "地块")
    pts = gpd.GeoDataFrame(
        {"名字": ["p1", "p2"]},
        geometry=[Point(104.005, 30.005), Point(104.007, 30.006)], crs=4326)
    store.add(pts, "点")
    return store


def test_model():
    from app.flow import (auto_layout, normalize_flow, topo_order, validate_flow)

    print("[1] 模型：$prev → 连线 / 成环丢弃 / 自动排版")
    flow = normalize_flow({
        "name": "demo",
        "nodes": [
            {"id": "a", "tool": "buffer", "args": {"layer": "地块", "distance": 100}},
            {"id": "b", "tool": "area_stats", "args": {"layer": "$prev"}},
        ],
    })
    check("$prev 被换成一条边", flow["edges"],
          [{"from": "a", "to": "b", "port": "layer"}])
    check("$prev 参数已移除", "layer" in flow["nodes"][1]["args"], False)
    check("自动排版补上坐标", all("x" in n and "y" in n for n in flow["nodes"]), True)
    check("拓扑序", topo_order(flow), ["a", "b"])

    cyc = normalize_flow({
        "nodes": [
            {"id": "a", "tool": "buffer", "args": {"layer": "地块", "distance": 1}},
            {"id": "b", "tool": "buffer", "args": {"layer": "地块", "distance": 1}},
        ],
        "edges": [{"from": "a", "to": "b", "port": "layer"},
                  {"from": "b", "to": "a", "port": "layer"}],
    })
    check("成环的边被丢掉", len(cyc["edges"]), 1)

    store = _store()
    bad = normalize_flow({"nodes": [{"id": "a", "tool": "buffer",
                                      "args": {"layer": "地块"}}]}, store)
    errors, _w = validate_flow(bad, store)
    check("缺必填距离会报错", any("distance" in e for e in errors), True)

    spread = auto_layout({"nodes": [
        {"id": "a", "tool": "buffer", "args": {"layer": "地块", "distance": 1}},
        {"id": "b", "tool": "buffer", "args": {"layer": "地块", "distance": 1}},
        {"id": "c", "tool": "area_stats", "args": {"layer": "地块"}},
    ], "edges": [{"from": "a", "to": "c", "port": "layer"},
                 {"from": "b", "to": "c", "port": "layer"}]})
    xs = {n["id"]: n["x"] for n in spread["nodes"]}
    check("下游节点排到右边", xs["c"] > xs["a"], True)


def test_execute():
    from app.flow import execute_flow, normalize_flow

    print("[2] 执行器：链式 / 双输入 / 多上游")
    store = _store()
    flow = normalize_flow({
        "nodes": [
            {"id": "n1", "tool": "buffer", "args": {"layer": "地块", "distance": 200,
                                                    "unit": "m"}},
            {"id": "n2", "tool": "area_stats", "args": {"group_by": "类型"}},
        ],
        "edges": [{"from": "n1", "to": "n2", "port": "layer"}],
    })
    events = []
    res = execute_flow(store, flow, on_node=lambda k, p: events.append((k, p["id"])))
    check("链式流程执行成功", res["ok"], True)
    check("两步都成功", [s["status"] for s in res["steps"]], ["ok", "ok"])
    check("推了 start/ok 事件", [e[0] for e in events],
          ["start", "ok", "start", "ok"])
    check("生成了缓冲图层",
          any(l.name.startswith("地块_缓冲") for l in store.layers.values()), True)

    print("[3] 双输入 clip（layer + mask）+ layers 多上游")
    store2 = _store()
    mask = store2.add(gpd.GeoDataFrame(
        {"m": [1]},
        geometry=[Polygon([(104.0, 30.0), (104.0, 30.02), (104.015, 30.02), (104.015, 30.0)])],
        crs=4326), "范围")
    clip_flow = normalize_flow({
        "nodes": [
            {"id": "a", "tool": "buffer", "args": {"layer": "地块", "distance": 50,
                                                    "unit": "m"}},
            {"id": "m", "tool": "__input__", "args": {"layer": mask.id}},
            {"id": "c", "tool": "clip", "args": {}},
        ],
        "edges": [{"from": "a", "to": "c", "port": "layer"},
                  {"from": "m", "to": "c", "port": "mask"}],
    })
    res2 = execute_flow(store2, clip_flow)
    check("clip 成功", res2["ok"], True)
    check("clip 产出了新图层", bool(res2["steps"][-1].get("layer")), True)

    store3 = _store()
    merge_flow = normalize_flow({
        "nodes": [
            {"id": "p1", "tool": "__input__", "args": {"layer": "地块"}},
            {"id": "p2", "tool": "__input__", "args": {"layer": "点"}},
            {"id": "m", "tool": "merge", "args": {}},
        ],
        "edges": [{"from": "p1", "to": "m", "port": "layers"},
                  {"from": "p2", "to": "m", "port": "layers"}],
    })
    res3 = execute_flow(store3, merge_flow)
    check("merge 接两条边成功", res3["ok"], True)
    check("merge 结果要素数 4", res3["steps"][-1].get("layer", {}).get("count"), 4)


def test_design_flow():
    from app.agent import Planner
    from app.flow import design_flow, validate_flow

    print("[4] Agent 搭图：LLM DAG 解析 + 无模型兜底")
    store = _store()
    planner = Planner(store)

    fake = {
        "flow": {
            "name": "裁剪统计",
            "nodes": [
                {"id": "n1", "tool": "buffer",
                 "args": {"layer": "地块", "distance": 300, "unit": "m"}},
                {"id": "n2", "tool": "area_stats", "args": {"group_by": "类型"}},
            ],
            "edges": [{"from": "n1", "to": "n2", "port": "layer"}],
        },
        "reply": "先缓冲再统计",
    }
    content = "```json\n" + json.dumps(fake, ensure_ascii=False) + "\n```"
    planner._call_llm = lambda *a, **k: (content, "stop")
    cfg = {"enabled": True, "base_url": "http://localhost:1/v1",
           "api_key": "x", "model": "m", "api_format": "openai_chat"}
    out = design_flow(planner, "对地块做 300 米缓冲区，再按类型统计面积",
                      cfg, [], store=store)
    check("LLM 流程被解析", bool(out.get("flow")), True)
    check("LLM 流程 2 个节点", len(out.get("flow", {}).get("nodes") or []), 2)
    check("LLM 流程带连线", len(out.get("flow", {}).get("edges") or []), 1)
    check("source=llm", out.get("source"), "llm")

    class NoLLM(Planner):
        def _call_llm(self, *a, **k):
            raise AssertionError("没有可用的模型时不应该发请求")

    offline = NoLLM(store)
    out2 = design_flow(offline, "对地块做 500 米缓冲区，再按类型统计面积",
                       {}, [], store=store)
    check("规则兜底也给出流程", bool(out2.get("flow")), True)
    check("规则流程是多步链", len(out2.get("flow", {}).get("nodes") or []) >= 2, True)
    check("规则流程带连线", len(out2.get("flow", {}).get("edges") or []) >= 1, True)
    check("source=rule", out2.get("source"), "rule")
    check("提示没有大模型", "规则引擎" in (out2.get("reply") or ""), True)

    # 流程设计只搭图：模型如果只想反问，也要被忽略，直接给规则初稿
    planner._call_llm = lambda *a, **k: (
        json.dumps({"clarify": {"question": "要处理哪个图层？",
                                "options": ["地块", "点"]}, "reply": ""},
                   ensure_ascii=False), "stop")
    asked = design_flow(planner, "对地块做 300 米缓冲区", cfg, [], store=store)
    check("不再把澄清问题抛给用户", "clarify" in asked, False)
    check("反问时仍给出流程", bool(asked.get("flow")), True)
    check("反问时退回规则引擎", asked.get("source"), "rule")

    # 模型漏写图层：按当前图层补上，mask 补成面图层
    planner._call_llm = lambda *a, **k: (
        json.dumps({"flow": {
            "name": "补图层",
            "nodes": [
                {"id": "n1", "tool": "buffer",
                 "args": {"distance": 500, "unit": "m"}},
                {"id": "n2", "tool": "clip", "args": {}},
            ],
            "edges": [{"from": "n1", "to": "n2", "port": "layer"}],
        }, "reply": "先缓冲再裁剪"}, ensure_ascii=False), "stop")
    land = store.get("地块")
    filled = design_flow(planner, "输入一份矢量图层，生成 500 米缓冲区，再用它裁剪",
                         cfg, [], store=store, current_layer=land.id)
    fflow = filled.get("flow") or {}
    by_tool = {n["tool"]: n for n in fflow.get("nodes") or []}
    check("缺图层时自动用当前图层", by_tool["buffer"]["args"].get("layer"), land.id)
    check("缺 mask 时自动补面图层", by_tool["clip"]["args"].get("mask"), land.id)
    check("补完图层后流程可执行", validate_flow(fflow, store)[0], [])

    # 用户原话的规则兜底：能直接搭出可执行流程，不再追问
    rule_example = design_flow(planner, "输入一份矢量图层，然后生成500m的缓冲区，"
                                        "在使用输入的图层裁剪", {}, [], store=store)
    check("原话直接出流程", bool(rule_example.get("flow")), True)
    check("原话流程可执行", validate_flow(rule_example.get("flow") or {}, store)[0], [])


def test_ui():
    from PySide6.QtWidgets import QApplication

    from app.flow import normalize_flow
    from native.app import MainWindow
    from native.flow_design import FlowDesignDialog

    print("[5] 界面：顶栏入口 + 弹窗搭图运行")
    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1200, 800)
    win.show()
    app.processEvents()
    check("顶栏有流程设计按钮", hasattr(win, "btn_flow_design"), True)
    check("按钮文字", "流程设计" in win.btn_flow_design.text(), True)
    check("按钮在 Agent 设置左边",
          win.btn_flow_design.x() < win.btn_agent_settings.x(), True)
    check("按钮和 Agent 设置同一行",
          win.btn_flow_design.parent() is win.btn_agent_settings.parent(), True)
    win.store = _store()

    dlg = FlowDesignDialog(win, store=win.store, planner=win.planner, win=win)
    dlg.resize(1240, 800)
    check("算子库非空", dlg.palette.topLevelItemCount() >= 2, True)
    src = dlg.add_tool("buffer")
    dst = dlg.add_tool("area_stats")
    check("加节点", len(dlg.flow["nodes"]), 2)
    check("新节点自动带上当前图层", "layer" in src.node["args"], True)
    # 切换选中 / 重建属性面板时，没填的必填数字不能把最小值偷偷写进参数
    check("未填写的距离没有写进参数", "distance" not in src.node["args"], True)
    src.node["args"]["distance"] = 200
    src.node["args"]["unit"] = "m"
    dst.node["args"]["layer"] = "地块"
    dlg.connect_nodes(src, dst, "layer")
    check("连线写进流程", len(dlg.flow["edges"]), 1)
    check("下游节点知道上游", dlg.edge_sources(dst.node_id, "layer"), [src.node_id])
    check("属性面板有内容", dlg.props_layout.count() > 3, True)

    # 节点必须能用鼠标拖动。回归：dialog.dragging_edge_from 没在 __init__ 里初始化，
    # FlowNodeItem.mouseMoveEvent 一进去就 AttributeError，基类的拖动逻辑没执行，
    # 现象就是「节点拖不动」。
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    dlg.show()
    app.processEvents()
    # 拖最上面的 dst：两个节点位置相近，src 会被 dst 的包围盒压住
    grip = dlg.view.mapFromScene(dst.mapToScene(QPointF(dst.W / 2, dst.HEADER / 2)))
    pos0 = dst.pos()
    QTest.mousePress(dlg.view.viewport(), Qt.LeftButton, Qt.NoModifier, grip)
    app.processEvents()
    QTest.mouseMove(dlg.view.viewport(), grip + QPoint(60, 24))
    app.processEvents()
    QTest.mouseRelease(dlg.view.viewport(), Qt.LeftButton, Qt.NoModifier,
                       grip + QPoint(60, 24))
    app.processEvents()
    moved = dst.pos() - pos0
    check("节点可拖动", (round(moved.x()), round(moved.y())), (60, 24))
    check("拖动后的位置写回节点", (round(dst.node["x"]), round(dst.node["y"])),
          (round(dst.pos().x()), round(dst.pos().y())))

    dlg.run_flow()
    t0 = time.time()
    while dlg._runner is not None and time.time() - t0 < 30:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    check("运行线程结束", dlg._runner, None)
    check("buffer 节点成功", src.status, "ok")
    check("area_stats 节点成功", dst.status, "ok")
    check("图层列表多了缓冲层",
          any("缓冲" in l.name for l in win.store.layers.values()), True)
    check("运行日志有内容", "执行完成" in dlg.log.toPlainText(), True)
    row_bottom = src.HEADER + src.SUMMARY + src.ROW * max(1, len(src.inputs()))
    check("节点底部状态不压住输入行", src.height() - src.FOOTER - 2 >= row_bottom + 6, True)

    # 回归：加节点时属性面板旧控件不能弹成独立窗口。add_tool 会拆掉上一份表单，
    # 老写法 setParent(None) 让控件变成顶层窗口、随后又被 show 出来（一串小弹窗）。
    from PySide6.QtCore import QEvent, QObject

    class _PopupWatch(QObject):
        def __init__(self):
            super().__init__()
            self.seen = []

        def eventFilter(self, obj, ev):  # noqa: N802
            if ev.type() == QEvent.Show and hasattr(obj, "isWindow") and obj.isWindow():
                if obj.parent() is None and obj not in (win, dlg):
                    self.seen.append(type(obj).__name__)
            return False

    watch = _PopupWatch()
    app.installEventFilter(watch)
    try:
        dlg.add_tool("dissolve")
        app.processEvents()
    finally:
        app.removeEventFilter(watch)
    check("加节点不弹独立小窗口", watch.seen, [])
    check("加节点后没有残留浮窗",
          [type(w).__name__ for w in app.topLevelWidgets()
           if w.isVisible() and w.parent() is None and w not in (win, dlg)], [])

    # 属性面板修改参数要能写回节点
    dlg._refresh_props(src)
    dlg._set_arg(src.node, "distance", 321, src)
    check("参数写回节点", src.node["args"]["distance"], 321)

    # Agent 对话结果铺到画布（界面接线；LLM 解析本身在 test_design_flow 里测过）
    dlg._on_design_done({
        "flow": normalize_flow({
            "name": "点缓冲",
            "nodes": [{"id": "n1", "tool": "buffer",
                       "args": {"layer": "地块", "distance": 80, "unit": "m"}}],
            "edges": [],
        }),
        "reply": "已按你说的搭好一步。",
        "source": "llm",
    })
    check("Agent 结果替换了画布", len(dlg.flow["nodes"]), 1)
    check("Agent 回复进对话区", "已按你说的搭好一步" in dlg.chat_log.toPlainText(), True)

    # 载入存档路径
    dlg.load_flow({"name": "存档", "nodes": [
        {"id": "a", "tool": "buffer", "args": {"layer": "地块", "distance": 10}},
        {"id": "b", "tool": "centroid", "args": {}},
    ], "edges": [{"from": "a", "to": "b", "port": "layer"}]})
    check("载入流程节点数", len(dlg.flow["nodes"]), 2)
    check("载入流程连线数", len(dlg.flow["edges"]), 1)
    check("载入后标题跟随流程名", dlg.flow["name"], "存档")

    # 右侧 Agent 对话真的走一遍 Worker（强制走离线规则，避免测试联网）
    import native.flow_design as flow_ui

    real_cfg = flow_ui.load_cfg
    flow_ui.load_cfg = lambda: {}
    try:
        dlg.chat_input.setText("对地块做 100 米缓冲区，再按类型统计面积")
        dlg.send_chat()
        t2 = time.time()
        while dlg._design_worker is not None and time.time() - t2 < 30:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
    finally:
        flow_ui.load_cfg = real_cfg
    check("对话设计线程结束", dlg._design_worker, None)
    check("对话设计铺到画布", len(dlg.flow["nodes"]) >= 2, True)
    check("对话区有 Agent 回复", "规则引擎" in dlg.chat_log.toPlainText(), True)

    dlg.close()
    app.processEvents()

    # 顶栏入口真的以模态方式打开（定时关掉，验证 exec 往返）
    from PySide6.QtCore import QTimer

    seen = {}

    def _close_modal():
        seen["dlg"] = getattr(win, "_flow_dialog", None)
        if seen["dlg"] is not None:
            seen["dlg"].reject()

    QTimer.singleShot(150, _close_modal)
    win.open_flow_design()
    check("顶栏入口能模态打开流程设计", seen.get("dlg") is not None, True)
    check("关闭后清掉引用", getattr(win, "_flow_dialog", None), None)

    win.close()
    app.processEvents()


def main() -> int:
    test_model()
    test_execute()
    test_design_flow()
    test_ui()
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
