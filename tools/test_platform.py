"""空间智能体平台回归：配置 / 技能分层 / 知识库 / MCP / 三种模式 / 管理界面。

不联网、不启动真实 MCP 子进程、不写 data/（全部落在工作区临时目录）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from app.agent import Planner  # noqa: E402
from app.agent_platform import Platform  # noqa: E402
from app.agent_platform.mcp import (MCPManager, MCPToolInfo,  # noqa: E402
                                    MCPTransport, tool_text)
from app.agent_platform.models import MCPServer  # noqa: E402
from app.agent_platform.security import SecurityManager  # noqa: E402
from app.agent_platform.models import (AgentProfile, DatasetMeta, RemoteChannel,
                                       SecurityPolicy, to_dict)  # noqa: E402
from app.engine import Store  # noqa: E402

TMP = ROOT / ".platform_test"
checks: list[tuple[str, bool, object, object]] = []


def check(label: str, got, want) -> None:
    ok = got == want
    checks.append((label, ok, got, want))
    print(f"  {'OK' if ok else '!!'}  {label}: {got!r}")


class FakeTransport(MCPTransport):
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def request(self, method, params=None, timeout=None):
        self.calls.append((method, dict(params or {})))
        if method == "initialize":
            return {"protocolVersion": "x", "capabilities": {},
                    "serverInfo": {"name": "fake"}}
        if method == "tools/list":
            return {"tools": [{"name": "list_layers", "title": "列图层",
                               "description": "列出 GeoServer 图层",
                               "inputSchema": {"type": "object",
                                               "properties": {"workspace": {
                                                   "type": "string",
                                                   "description": "工作区"}}}}]}
        if method == "tools/call":
            return {"content": [{"type": "text", "text": "ok:" + str(params.get("name"))}]}
        return {}

    def notify(self, method, params=None):
        self.calls.append((method, dict(params or {})))


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)

    print("[1] 平台默认配置：三种智能体 / 模型 / 知识库 / MCP")
    p = Platform(root=TMP)
    stats = p.stats()
    check("三个智能体", stats["agents"], 3)
    check("模式齐全", [a.mode for a in p.store.agents()],
          ["workflow", "long_plan", "loop"])
    check("有模型", stats["models"] >= 1, True)
    check("知识库文档", stats["docs"] >= 4, True)
    check("两个 MCP 种子", stats["mcp"], 2)
    check("MCP 默认不启用", stats["mcp_enabled"], 0)

    print("[2] 技能分层：GIS 通用 / 业务场景 / 第三方")
    cats = {k: len(v) for k, v in p.skills.by_category().items()}
    check("GIS 通用", cats["gis"] >= 5, True)
    check("业务场景", cats["business"] >= 3, True)
    check("第三方", cats["third_party"] >= 2, True)
    ctx = p.skills.context("应急避难场所选址", ["*"])
    check("召回应急技能", "应急避难" in ctx, True)
    ctx2 = p.skills.context("GeoServer 发布 WFS", ["*"])
    check("召回第三方技能", "GeoServer" in ctx2, True)

    print("[3] 知识库检索")
    hits = p.knowledge.search("GeoServer 发布 WFS", limit=3)
    check("有命中", bool(hits), True)
    check("命中标题", "GeoServer" in hits[0].title, True)
    kb_status = p.knowledge.status()
    check("知识库数据库后端", kb_status["backend"] in ("sqlite-vec", "sqlite-numpy"),
          True)
    check("知识库分块已建", kb_status["chunks"] > 0, True)
    check("知识库 DB 文件", (TMP / "knowledge.db").is_file(), True)

    print("[4] MCP 客户端（注入 FakeTransport，不启动子进程）")
    fake = FakeTransport()
    manager = MCPManager([MCPServer(id="mcp-fake", transport="http", enabled=True)],
                         lambda _s: fake)
    server = manager.servers[0]
    tools = manager.list_tools(server)
    check("工具列表", [t.name for t in tools], ["list_layers"])
    check("initialize 已发", fake.calls[0][0], "initialize")
    result = manager.call(server, "list_layers", {"workspace": "test"})
    check("调用结果", tool_text(result), "ok:list_layers")
    manager.close()

    print("[5] 工具目录与安全策略")
    names = {t.name for t in p.tools.all(include_disabled=True)}
    check("内置 buffer", "buffer" in names, True)
    check("系统工具", "sys.knowledge_search" in names, True)
    sec = SecurityManager(SecurityPolicy(default="ask", tool_policies={"mcp.*": "deny"}))
    agent = AgentProfile(permissions={"mcp.*": "ask", "*": "allow"})
    check("智能体 mcp 规则优先", sec.authorize(agent, "mcp.x.list")[0], "ask")
    check("内置工具默认允许", sec.authorize(agent, "buffer")[0], "allow")
    check("平台规则命中", sec.authorize(None, "mcp.x.list")[0], "deny")
    check("危险工具默认确认", sec.authorize(None, "export_layer")[0], "ask")

    from app.agent import run_plan
    from app.agent_platform.agents import PlatformAgentRunner
    runner = PlatformAgentRunner(p)
    profile = p.agent_for_mode("workflow")
    guard = runner._step_guard(profile, None)
    check("工作流闸门拒绝无确认的写", guard({"tool": "buffer", "args": {}})[0],
          "error")
    check("工作流闸门放行只读", guard({"tool": "sys.layer_list", "args": {}})[0],
          "run")
    with_confirm = runner._step_guard(profile, lambda _info: ("run", None))
    check("有确认通道时写可放行", with_confirm({"tool": "buffer", "args": {}})[0],
          "run")
    guarded_steps, _lines, _layers = run_plan(
        Store(), [{"tool": "buffer", "args": {"layer": "x", "distance": 10}}],
        guard_step=lambda _info: ("error", "测试拦截"))
    check("run_plan 闸门生效", guarded_steps[-1]["status"], "error")
    check("run_plan 闸门不执行算子", guarded_steps[-1]["message"], "测试拦截")

    print("[4b] 远控通道：签名与出站事件")
    from app.agent_platform.remote import RemoteBridge
    sent: list[tuple] = []

    def fake_post(url, body, headers, timeout):
        sent.append((url, json.loads(body.decode("utf-8")), headers, timeout))

    bridge = RemoteBridge([RemoteChannel(id="r1", name="回调", kind="webhook",
                                         endpoint="https://example.com/hook",
                                         token="secret", enabled=True)],
                          post=fake_post)
    bridge.deliver(bridge.channels[0], "run.started", {"mode": "workflow"})
    url, body, headers, _timeout = sent[0]
    check("远控端点", url, "https://example.com/hook")
    check("远控事件", body["event"], "run.started")
    check("远控签名", headers["X-GIS-Agent-Signature"].startswith("sha256="), True)
    check("远控不发送 token", "secret" not in json.dumps(body, ensure_ascii=False), True)
    check("只匹配已启用通道", bridge.send("run.finished", {"status": "succeeded"}), 1)
    bridge.drain()
    check("后台队列也投递", len(sent), 2)
    bridge.close()

    print("[5b] 元数据：业务说明与智能体工具联动")
    p.store.upsert("metadata", to_dict(DatasetMeta(
        name="测试地块", kind="vector", layer_id="L-test", crs="EPSG:4326",
        source="单元测试", tags=["规划"], description="用于验证元数据检索")))
    p.save()
    found = p.meta_for(layer_id="L-test")
    check("按图层 id 找到元数据", found.name if found else None, "测试地块")
    check("按名称找到元数据", p.meta_for(name="测试地块") is not None, True)
    check("元数据计数", p.stats()["metadata"], 1)

    print("[6] 三种模式：工作流 / 长规划 / 循环推理")
    store = Store()
    planner = Planner(store)
    cfg = {"api_key": "k", "base_url": "http://fake.local/v1", "model": "fake",
           "api_format": "openai_chat", "enabled": True}
    # 工作流：没有图层，走闲聊；证明平台包装没有破坏原闭环
    res = p.run("workflow", "你好", store=store, planner=planner, cfg={},
                current=None, history=[])
    check("工作流返回 mode", res.get("mode"), "workflow")
    check("工作流有回复", bool(res.get("reply")), True)

    import app.agent_platform.agents as agents_mod
    old_run_agent = agents_mod.run_agent
    called: list[str] = []

    def fake_agent(store, planner, text, current, cfg, history, **kw):
        called.append(text)
        return {"reply": "", "steps": [
            {"tool": "buffer", "label": "缓冲", "status": "ok",
             "message": "ok", "layer": {"id": "l1", "name": "buf"}}],
            "lines": ["ok"], "layers": []}

    agents_mod.run_agent = fake_agent
    old_llm = planner._call_llm
    plan_events: list[str] = []

    def fake_llm(cfg, msgs, json_mode, **kw):
        text = str(msgs[-1].get("content") or "")
        if "剩余工作" in text:
            return (json.dumps({"milestones": [
                {"title": "补救", "objective": "重做B", "done_when": "x"}],
                "note": "重规划"}), "stop")
        return (json.dumps({"goal": "g", "milestones": [
            {"title": "A", "objective": "做A", "done_when": "x"},
            {"title": "B", "objective": "做B", "done_when": "y"}],
            "reply": "计划好了"}), "stop")

    planner._call_llm = fake_llm
    res = p.run("long_plan", "先A再B", store=store, planner=planner, cfg=cfg,
                current=None, history=[],
                on_event=lambda k, _p: plan_events.append(k))
    check("长规划拆出 2 个里程碑", len(res.get("milestones") or []), 2)
    check("逐段执行", called, ["做A", "做B"])
    check("聚合回复含里程碑", "里程碑" in (res.get("reply") or ""), True)
    check("推送了 plan/milestone", "plan" in plan_events and "milestone" in plan_events,
          True)

    print("[6b] 自动模式：按任务复杂度路由")
    d1 = p.route_mode("对道路做 100 米缓冲区")
    d2 = p.route_mode("先缓冲，再裁剪，最后统计各分区面积")
    d3 = p.route_mode("帮我看看道路数据有没有问题")
    check("简单任务走工作流", d1.mode, "workflow")
    check("多阶段任务走长规划", d2.mode, "long_plan")
    check("探索任务走循环推理", d3.mode, "loop")
    res_auto = p.run("auto", "你好", store=store, planner=planner, cfg={},
                     current=None, history=[])
    check("auto 实际走工作流", res_auto.get("mode"), "workflow")
    check("记录 auto 请求", res_auto.get("mode_requested"), "auto")
    check("返回自动路由理由", bool(res_auto.get("mode_reason")), True)

    print("[7] 循环推理：工具调用 → 观察 → final")
    turns: list[int] = []

    def loop_llm(cfg, msgs, json_mode, **kw):
        turns.append(len(msgs))
        last = str(msgs[-1].get("content") or "")
        if last.startswith("观察："):
            return (json.dumps({"action": "final", "reply": "已检索知识库。"}), "stop")
        return (json.dumps({"action": "tool", "tool": "sys.knowledge_search",
                            "args": {"query": "GeoServer"}}), "stop")

    planner._call_llm = loop_llm
    events: list[tuple[str, dict]] = []
    res = p.run("loop", "查 GeoServer 发布规范", store=store, planner=planner,
                cfg=cfg, current=None, history=[],
                on_event=lambda k, payload: events.append((k, payload)))
    check("循环推理 final", res.get("reply"), "已检索知识库。")
    check("发生过工具调用", any(k == "tool" and p.get("status") == "running"
                              for k, p in events), True)
    check("工具观察进入下一轮", any(k == "tool" and p.get("status") == "ok"
                                  for k, p in events), True)
    print("[7a] 正文里拼了多段（多个 JSON + <system_warning>）也要能解析出动作")
    from app.agent_platform.agents import _json_obj

    blob = ('{"action":"tool","tool":"intersect","args":{"layer":"A"}}\n\n'
            '<system_warning>工具调用未执行：缺少参数 layer</system_warning>\n\n'
            '{"action":"tool","tool":"intersect",'
            '"args":{"layer":"A","overlay_layer":"B"}}')
    act = _json_obj(blob)
    check("取到动作（同分取靠后的修正版）", (act or {}).get("args"),
          {"layer": "A", "overlay_layer": "B"})
    act2 = _json_obj('先想一下。\n```json\n{"action":"final","reply":"好"}\n```\n完事。')
    check("围栏 + 前后人话也能解析", (act2 or {}).get("reply"), "好")
    check("纯人话返回 None", _json_obj("我先看看图层。"), None)

    print("[7b] 循环推理：模型先回了一段人话 → 纠正后继续，不整轮报废")
    repair_calls: list[list[dict]] = []

    def loop_llm_prose_once(cfg, msgs, json_mode, **kw):
        repair_calls.append([dict(m) for m in msgs])
        if len(repair_calls) == 1:
            return ("我先看看图层有哪些字段，再决定用什么算子。", "stop")
        return (json.dumps({"action": "final", "reply": "已检查完毕。"}), "stop")

    planner._call_llm = loop_llm_prose_once
    res2 = p.run("loop", "看看图层", store=store, planner=planner, cfg=cfg,
                 current=None, history=[])
    check("纠正后仍能完成", res2.get("reply"), "已检查完毕。")
    check("确实重发了一次", len(repair_calls) >= 2, True)
    if len(repair_calls) >= 2:
        blob = json.dumps(repair_calls[1], ensure_ascii=False)
        check("纠正时带上了模型原话", "我先看看图层" in blob, True)
        check("纠正提示要求只输出 JSON",
              "只输出一个 JSON 对象" in repair_calls[1][-1]["content"], True)

    print("[7c] 循环推理：模型始终不按 JSON 回 → 报错要说清原因")
    def loop_llm_prose_always(cfg, msgs, json_mode, **kw):
        return ("我看看图层。", "stop")

    planner._call_llm = loop_llm_prose_always
    res3 = p.run("loop", "看看图层", store=store, planner=planner, cfg=cfg,
                 current=None, history=[])
    reply3 = str(res3.get("reply") or "")
    check("说明了是中断", "被中断" in reply3, True)
    check("带上模型原话片段", "我看看图层" in reply3, True)
    check("不再笼统说步数上限", "达到步数上限" in reply3, False)

    print("[7d] 推理模型吃光 max_tokens（正文空 + finish=length）→ 加大预算重试")
    import urllib.request                                          # noqa: E402

    bodies: list[dict] = []

    class _Resp:
        def __init__(self, payload):
            self._payload = json.dumps(payload).encode()

        def read(self):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=None):
        bodies.append(json.loads(req.data.decode("utf-8")))
        if len(bodies) == 1:
            return _Resp({
                "choices": [{"message": {"content": "",
                                         "reasoning_content": "长思考……"},
                             "finish_reason": "length"}],
                "usage": {"completion_tokens": 1200,
                          "completion_tokens_details": {"reasoning_tokens": 1200}}})
        return _Resp({
            "choices": [{"message": {"content": json.dumps(
                {"action": "final", "reply": "好"})}, "finish_reason": "stop"}],
            "usage": {}})

    save_urlopen = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        p2 = Planner(Store())
        content2, _finish2 = p2._call_llm(
            {"api_key": "k", "base_url": "http://fake.local/v1", "model": "fake",
             "api_format": "openai_chat", "enabled": True},
            [{"role": "user", "content": "hi"}], json_mode=True,
            max_tokens=1200, timeout=5, attempts=1)
    finally:
        urllib.request.urlopen = save_urlopen
    check("重试后拿到正文", json.loads(content2)["action"], "final")
    check("发了两次请求", len(bodies), 2)
    check("第一次预算 1200", bodies[0]["max_tokens"], 1200)
    check("第二次预算更大", bodies[1]["max_tokens"] > bodies[0]["max_tokens"], True)

    agents_mod.run_agent = old_run_agent
    planner._call_llm = old_llm

    print("[8] 配置持久化与运行记录")
    p.save()
    saved = json.loads((TMP / "platform.json").read_text(encoding="utf-8"))
    check("配置文件有 agents", len(saved["agents"]), 3)
    check("运行记录可读", len(p.recent_runs()) >= 3, True)
    audit = p.recent_audit(20)
    check("审计记录", bool(audit), True)
    blob = json.dumps(audit, ensure_ascii=False)
    check("审计不含 API Key 明文", "sk-" not in blob and "api_key" not in blob, True)

    print("[9] 界面：自动模式 + 平台页")
    from native.chat import ChatPanel
    from native.platform_page import PlatformPage, SECTIONS
    from native.agent_settings import AgentSettingsDialog

    chat = ChatPanel(QWidget())
    check("默认自动模式", chat.current_mode(), "auto")
    check("有自动模式标识", "自动" in chat.mode_badge.text(), True)
    chat.set_mode("loop")
    check("旧手动模式不生效", chat.current_mode(), "auto")

    page = PlatformPage(p)
    check("平台导航 10 项", page.nav.count(), len(SECTIONS))
    check("智能体表", page.agent_table.rowCount(), 3)
    check("工具表非空", page.tool_table.rowCount() >= 30, True)
    check("元数据表", page.meta_table.rowCount() >= 1, True)
    check("技能三类", page.skill_tree.topLevelItemCount(), 3)
    dlg = AgentSettingsDialog(None, platform=p)
    labels = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
    check("设置含平台页", "平台" in labels, True)
    check("平台页已构建", dlg.platform_page is not None, True)

    print("[10] 主窗口接线")
    from native.app import MainWindow
    win = MainWindow()
    QApplication.processEvents()
    check("主窗口有平台", win.platform is not None, True)
    check("聊天默认自动模式", win.chat.current_mode(), "auto")
    win._remember("测试用户", "测试回复")
    check("内存 history 用 content", win.history[-2].get("content"), "测试用户")
    check("内存 history 回复 content", win.history[-1].get("content"), "测试回复")
    uid = "test-long-run"
    win._on_agent_event(uid, "plan", {
        "mode": "long_plan", "source": "llm",
        "plan": [{"tool": "milestone", "label": "A", "detail": "做A"},
                 {"tool": "milestone", "label": "B", "detail": "做B"}]})
    check("里程碑卡已登记", uid in win._milestone_uids, True)
    card = win._live_plans.get(uid)
    check("里程碑卡仍两行", len(card._rows) if card else -1, 2)
    win._on_agent_event(uid, "milestone", {"index": 0, "total": 2,
                                           "title": "A", "status": "done"})
    check("里程碑行完成", card._rows[0]["state"].text() if card else "", "完成")
    win._on_agent_event(uid, "step", {"index": 1, "status": "ok",
                                      "tool": "buffer", "label": "子步骤"})
    check("子步骤不覆盖里程碑", len(card._rows) if card else -1, 2)
    win._on_agent_event(uid, "thought", {"text": "先看字段"})
    win._on_agent_event(uid, "tool", {"status": "ok", "title": "列图层"})
    check("循环事件不崩", True, True)
    win._milestone_uids.discard(uid)
    win._live_plans.pop(uid, None)
    win.close()
    win.deleteLater()
    dlg.close()
    dlg.deleteLater()
    page.close()
    page.deleteLater()
    chat.close()
    chat.deleteLater()
    app.processEvents()
    app.quit()

    failed = [c for c in checks if not c[1]]
    print("\n结论:", "PASS" if not failed else f"FAIL {[c[0] for c in failed]}")
    try:
        p.close()
    except Exception:                       # noqa: BLE001
        pass
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
