"""地名定位算子回归：读 china_regions.db、重名弹窗、GCJ-02 换算、地图标记、注册与界面。

重点：**定位不新增图层** —— 图层面板里不该多出「地名_某某」，
只在 store.locate 上留一个标记，地图挪过去把它画出来。

用法：.venv\\Scripts\\python.exe tools\\test_place_lookup.py
"""
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    from app import place_lookup
    from app.engine import Store, op_place_lookup
    from app.agent import Planner, _place_query

    print("[1] 库可读、schema 认得")
    check("库文件在", place_lookup.available(), True)
    cands = place_lookup.search("新安县")
    check("精确命中 1 条", len(cands), 1)
    c = cands[0]
    check("代码", c.adcode, "410323")
    check("层级", c.level, "district")
    check("层级中文", c.level_cn, "区县级")
    check("归属串", c.hierarchy(), "河南省 洛阳市 新安县")
    check("标签带代码和层级", c.label(), "河南省 洛阳市 新安县（410323 · 区县级）")

    store = Store()

    print("[2] 唯一命中 → 只定位，不建图层")
    r = op_place_lookup(store, name="新安县")
    check("成功", r.ok, True)
    check("没有产出图层", (r.layer is None, len(store.layers)), (True, 0))
    loc = store.locate or {}
    check("记下了定位点", (round(loc.get("lng", 0), 4), round(loc.get("lat", 0), 4)),
          (112.1261, 34.7298))
    check("标记带全称", loc.get("label"), "河南省 洛阳市 新安县（410323 · 区县级）")
    check("标记带代码", (loc.get("adcode"), loc.get("level_cn")), ("410323", "区县级"))
    check("消息说没加图层", "没有新增图层" in r.message, True)
    check("消息里有坐标", "112.126112" in r.message, True)
    check("说了坐标来源", any("GCJ-02" in w for w in r.warnings), True)
    check("data 里给了经纬度", (r.data.get("lng"), r.data.get("lat")),
          (112.126112, 34.729797))

    print("[3] 同名多条、没有界面 → 列候选并让指定 adcode")
    r2 = op_place_lookup(store, name="城关镇")
    check("不定位、不建层", (r2.ok, r2.layer is None, len(store.layers)), (False, True, 0))
    check("说了总条数", "81" in r2.message, True)
    check("提示用 adcode", "adcode" in r2.message, True)
    check("列了具体候选", "（" in r2.message and "乡镇街道" in r2.message, True)

    print("[4] 同名多条、界面里选第 3 条")
    seen: dict = {}

    def hook(question, options):
        seen.update({"q": question, "n": len(options), "first": options[0]})
        return 2

    place_lookup.set_choice_hook(hook)
    try:
        r3 = op_place_lookup(store, name="城关镇")
    finally:
        place_lookup.clear_choice_hook()
    check("弹窗问了地名", "城关镇" in seen.get("q", ""), True)
    check("问题里有总条数", "81" in seen.get("q", ""), True)
    check("选项按上限截断", seen.get("n"), place_lookup.MAX_OPTIONS)
    check("选项带层级", "乡镇街道" in seen.get("first", {}).get("text", ""), True)
    check("选中后定位成功", r3.ok, True)
    check("定位的是第 3 条", store.locate.get("adcode"),
          place_lookup.search("城关镇")[2].adcode)
    check("街道定位带说明", "驻地位置" in r3.message, True)
    check("仍然不建图层", len(store.layers), 0)
    check("匹配条数记进 data", r3.data.get("matches"), 81)

    print("[5] 用户取消选择 → 不定不动，给可操作提示")
    before = dict(store.locate or {})
    place_lookup.set_choice_hook(lambda q, o: None)
    try:
        r4 = op_place_lookup(store, name="城关镇")
    finally:
        place_lookup.clear_choice_hook()
    check("取消了", r4.ok, False)
    check("标记没被改", dict(store.locate or {}), before)
    check("还是告诉他怎么指定", "adcode" in r4.message, True)

    print("[6] adcode / level 直接缩小范围")
    r5 = op_place_lookup(store, name="朝阳区", adcode="220104")
    check("adcode 定位成功", r5.ok, True)
    check("是吉林那条", store.locate.get("hierarchy"), "吉林省 长春市 朝阳区")
    r6 = op_place_lookup(store, name="北京市", level="province")
    check("level=province 命中省级", store.locate.get("level_cn"), "省级")
    r7 = op_place_lookup(store, name="新安县", level="street")
    check("level 过滤后查不到", r7.ok, False)

    print("[7] 坐标基准：默认 WGS84、可保留 GCJ-02")
    raw = place_lookup.search("新安县")[0]
    r8 = op_place_lookup(store, name="新安县", datum="gcj02")
    check("gcj02 用原始经度", round(store.locate["lng"], 6), round(raw.lng, 6))
    check("gcj02 不报警", r8.warnings, [])
    w = place_lookup.gcj02_to_wgs84(raw.lng, raw.lat)
    back = place_lookup.wgs84_to_gcj02(*w)
    check("换算来回误差 < 1e-6", max(abs(back[0] - raw.lng),
                                   abs(back[1] - raw.lat)) < 1e-6, True)
    shift = place_lookup.offset_meters((raw.lng, raw.lat), w)
    check("偏移 100~800 米", 100 < shift < 800, True)
    check("境外不换算", place_lookup.gcj02_to_wgs84(2.35, 48.85), (2.35, 48.85))

    print("[8] 查不到 / 空名字 / 库丢失时的说法")
    r9 = op_place_lookup(store, name="完全不存在的地名zzz")
    check("查不到给下一步", (r9.ok, "没查到" in r9.message), (False, True))
    check("空名字被挡住", op_place_lookup(store, name=" ").ok, False)
    old = os.environ.get("GIS_AGENT_REGIONS_DB")
    os.environ["GIS_AGENT_REGIONS_DB"] = str(ROOT / "data" / "no_such_dir" / "x.db")
    try:
        r10 = op_place_lookup(store, name="新安县")
        check("库丢了说清怎么修", (r10.ok, "GIS_AGENT_REGIONS_DB" in r10.message),
              (False, True))
    finally:
        if old is None:
            os.environ.pop("GIS_AGENT_REGIONS_DB", None)
        else:
            os.environ["GIS_AGENT_REGIONS_DB"] = old

    print("[9] 标记序号：界面靠它判断「这次有新定位」")
    seq0 = store.locate_seq
    op_place_lookup(store, name="洛阳市")
    check("locate_seq 递增", store.locate_seq > seq0, True)
    store.clear_locate()
    check("能清掉标记", store.locate, None)
    op_place_lookup(store, name="新安县")

    print("[10] 规则引擎认「X 在哪里」")
    for text, want in (("新安县在哪里", "新安县"),
                       ("查一下城关镇的位置", "城关镇"),
                       ("城关镇的坐标", "城关镇"),
                       ("查地名：朝阳区", "朝阳区"),
                       ("对「地块」做 500 米缓冲区", None),
                       ("这个图层在哪里", None)):
        check(f"{text} → {want}", _place_query(text), want)
    planner = Planner(Store())
    plan = planner.rule_plan("新安县在哪里", None)
    check("规则产出 place_lookup", plan,
          [{"tool": "place_lookup", "args": {"name": "新安县"}}])

    print("[11] 注册进工具表 / 工具库")
    from app.tool_registry import REGISTRY, prompt_specs, validate_args, label_map
    spec = REGISTRY.get("place_lookup")
    check("注册表里有它", spec is not None, True)
    check("中文名", label_map().get("place_lookup"), "地名定位")
    check("分组", spec.group if spec else "", "查询")
    check("输出类型是 none（不产图层）", spec.output if spec else "", "none")
    spec_args = set((spec.prompt_spec().get("args") or {}).keys())
    check("prompt 里有参数", spec_args >= {"name", "level", "adcode", "datum"}, True)
    check("不再有输出坐标系参数", "epsg" in spec_args, False)
    check("工具表包含它", any(s.get("name") == "place_lookup" for s in prompt_specs()), True)
    clean, errs = validate_args("place_lookup", {"name": "新安县"})
    check("必填 name 通过", (bool(clean.get("name")), errs), (True, []))
    _c, errs2 = validate_args("place_lookup", {})
    check("缺 name 被挡", bool(errs2), True)
    _c3, errs3 = validate_args("place_lookup", {"name": "x", "datum": "mars"})
    check("datum 枚举校验", bool(errs3), True)
    from app.tool_catalog import tool_tree
    groups = {t: names for _, secs in tool_tree() for t, names in secs}
    check("工具库「查询」组里有它", groups.get("查询"), ["place_lookup"])
    check("模板能被工具库点出来", "新安县" in (spec.template or ""), True)

    print("[12] 一轮完整对话（不用大模型）：新安县在哪里")
    from app.agent import run_agent
    from app.config import normalize
    st2 = Store()
    res = run_agent(st2, Planner(st2), "新安县在哪里", None, normalize({}), [],
                    use_llm=False, confirm_step=None)
    check("没有建图层", list(st2.layers), [])
    check("定位标记在", bool(st2.locate), True)
    check("结果里有这一步", [s.get("tool") for s in (res.get("steps") or [])],
          ["place_lookup"])
    check("回复里报了坐标", "112.12" in (res.get("reply") or ""), True)
    print("    回复:", (res.get("reply") or "")[:110])

    print("[12b] 大模型只回一句说明、没给计划时，照样去定位")
    import app.config as cfg_mod
    st3 = Store()
    pl3 = Planner(st3)
    pl3.llm_plan = lambda *a, **k: {"plan": [],
                                    "reply": "新安县在河南省洛阳市，坐标约 112.13, 34.73。"}
    orig_ready = cfg_mod.is_ready
    cfg_mod.is_ready = lambda cfg: True
    try:
        res3 = run_agent(st3, pl3, "新安县在哪里", None,
                         normalize({"api_key": "test"}), [], use_llm=True)
    finally:
        cfg_mod.is_ready = orig_ready
    check("仍然真的定位了", bool(st3.locate), True)
    check("执行的是 place_lookup", [s.get("tool") for s in (res3.get("steps") or [])],
          ["place_lookup"])
    check("没有建图层", list(st3.layers), [])

    print("[13] 弹窗：多条候选，选中的下标回传给后台线程")
    from PySide6.QtWidgets import QApplication, QDialog
    from native.dialogs import ChoiceDialog
    from native.stepconfirm import ChoiceGate

    app = QApplication.instance() or QApplication([])
    dlg = ChoiceDialog("「城关镇」查到 3 条，是哪一条？",
                       [{"text": "A 县 城关镇", "detail": "1,1"},
                        {"text": "B 县 城关镇", "detail": "2,2"},
                        {"text": "C 县 城关镇", "detail": "3,3"}])
    check("候选都在列表里", dlg.list.count(), 3)
    check("默认选第一条", dlg.list.currentRow(), 0)
    dlg._take(1)
    check("返回下标 1", dlg.index(), 1)
    check("返回选中项", dlg.selected().get("text"), "B 县 城关镇")
    dlg.deleteLater()
    gate = ChoiceGate()
    gate.resolve(2)
    check("gate 记下标", gate.index, 2)
    check("gate 已放行", gate.event.is_set(), True)
    gate2 = ChoiceGate()
    gate2.resolve("坏值")
    check("非法下标按取消", gate2.index, None)

    print("[14] 主窗口：弹窗跨线程 + 地图标记（不新增图层）")
    from native.app import MainWindow
    win = MainWindow()
    win.resize(1200, 800)
    win.show()
    # 先把启动时的会话恢复/视图复位跑完，否则它会在定位之后把视图拽回默认范围
    for _ in range(15):
        app.processEvents()
        time.sleep(0.02)

    orig_exec = ChoiceDialog.exec

    def fake_exec(self):
        self.list.setCurrentRow(1)
        self._take(1)
        return QDialog.Accepted

    ChoiceDialog.exec = fake_exec
    try:
        g3 = ChoiceGate()
        win._handle_choice({"gate": g3, "question": "选一个",
                            "options": [{"text": "a"}, {"text": "b"}]})
        check("主线程弹窗结果进 gate", g3.index, 1)

        got: dict = {}

        def worker():
            got["idx"] = win._ask_choice_sync(
                "run-test", "「城关镇」查到 2 条，是哪一条？",
                [{"text": "x"}, {"text": "y"}, {"text": "z"}])

        th = threading.Thread(target=worker, daemon=True)
        th.start()
        deadline = time.time() + 15
        while th.is_alive() and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        th.join(5)
        check("后台线程拿到选择", got.get("idx"), 1)
    finally:
        ChoiceDialog.exec = orig_exec

    # 定位：地图上出现标记，视图移到该点，图层数量不变
    res = op_place_lookup(win.store, name="新安县")
    check("算子成功", res.ok, True)
    located = win._sync_locate_to_map()
    check("状态栏拿到地名", located, "河南省 洛阳市 新安县")
    check("图层面板没多东西", (list(win.store.layers), len(win.map.layers)), ([], 0))
    info = win.map.locate_info() or {}
    check("地图记住了标记", (round(info.get("lng", 0), 4), round(info.get("lat", 0), 4)),
          (112.1261, 34.7298))
    check("标记写着全称", "新安县" in (info.get("label") or ""), True)
    app.processEvents()
    time.sleep(0.4)
    app.processEvents()
    # 窗口刚显示时地图尺寸可能还是 1×1，focus_locate 会延后一帧再算；
    # 这里多转几帧事件循环，等布局和视图都稳定下来。
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    cx, cy = win.map.center_lonlat()
    check("视图移到定位点附近",
          (abs(cx - 112.1261) < 0.02 and abs(cy - 34.7298) < 0.02), True)
    # 标记真的画出来了：中心像素应是橙色标记/白底，而不是背景灰
    img = win.map.grab().toImage()
    px = img.pixelColor(img.width() // 2, img.height() // 2)
    check("中心像素不是空白背景", (px.red(), px.green(), px.blue()) != (244, 241, 232), True)
    check("再同步一次不会重复挪视图", win._sync_locate_to_map(), "河南省 洛阳市 新安县")
    win.map.clear_locate()
    check("能去掉标记", win.map.locate_info(), None)

    print("[15] 走界面：发一句「新安县在哪里」→ 地图出标记、图层仍为 0")
    from app import config as cfg_mod2
    orig_ready2 = cfg_mod2.is_ready
    orig_confirm = win._handle_step_confirm
    cfg_mod2.is_ready = lambda cfg: False          # 不联网，走规则
    # 逐步确认的弹窗在无人值守时会一直等，这里直接放行
    win._handle_step_confirm = lambda payload: payload["gate"].resolve("ok", "")
    try:
        win.on_send("新安县在哪里")
        deadline = time.time() + 90
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
            if win.map.locate_info() and win.store.locate:
                break
        check("地图上出现了标记", bool(win.map.locate_info()), True)
        check("图层面板还是空的", len(win.store.layers), 0)
        cx, cy = win.map.center_lonlat()
        check("视图在定位点附近",
              abs(cx - 112.126) < 0.05 and abs(cy - 34.73) < 0.05, True)
    finally:
        cfg_mod2.is_ready = orig_ready2
        win._handle_step_confirm = orig_confirm

    win.close()
    win.deleteLater()
    app.processEvents()

    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
