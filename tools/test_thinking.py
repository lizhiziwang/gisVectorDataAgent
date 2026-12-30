"""思考过程（reasoning_content）从模型响应 → 对话卡片 → 落库/回放的闭环。

用法：.venv/Scripts/python.exe tools/test_thinking.py
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    from app import api_formats

    print("[1] 各家响应里的思考过程都能取出来")
    check("openai reasoning_content",
          api_formats.parse_reasoning("openai_chat", {"choices": [{"message": {
              "content": "{}", "reasoning_content": "先看图层字段"}}]}),
          "先看图层字段")
    check("anthropic thinking 块",
          api_formats.parse_reasoning("anthropic", {"content": [
              {"type": "thinking", "thinking": "想一想"},
              {"type": "text", "text": "好"}]}), "想一想")
    check("gemini thought 段",
          api_formats.parse_reasoning("gemini", {"candidates": [{"content": {
              "parts": [{"text": "推理中", "thought": True},
                        {"text": "答案"}]}}]}), "推理中")
    check("普通模型没有思考字段就是空串",
          api_formats.parse_reasoning("openai_chat", {"choices": [{"message": {
              "content": "hi"}}]}), "")

    print("[2] Planner._call_llm 把 reasoning 记到 last_reasoning")
    from app.agent import Planner
    from app.engine import Store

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
        return _Resp({"choices": [{"message": {
            "content": json.dumps({"action": "final", "reply": "好"}),
            "reasoning_content": "第一轮：先体检图层"}}], "finish_reason": "stop"})

    save = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        planner = Planner(Store())
        planner._call_llm({"base_url": "http://x/v1", "api_key": "k",
                           "model": "m", "api_format": "openai_chat"},
                          [{"role": "user", "content": "hi"}], json_mode=True,
                          max_tokens=200, timeout=5, attempts=1)
    finally:
        urllib.request.urlopen = save
    check("last_reasoning 有内容", planner.last_reasoning, "第一轮：先体检图层")

    print("[3] 思考卡：字数 / 追加 / 折叠 / 重复推送去重")
    from PySide6.QtWidgets import QApplication

    from native.chat import ThinkingCard

    app = QApplication.instance() or QApplication([])
    card = ThinkingCard("第一步：看图层字段", 360)
    check("标题带字数", card._meta.text().endswith("字"), True)
    check("标题是思考过程", card.findChildren(type(card._meta))[0].text() != "", True)
    card.append("第二步：求交")
    check("追加后两段都在", "第二步：求交" in card.text(), True)
    card.append("第二步：求交")
    check("重复推送只留一份", card.text().count("第二步：求交"), 1)
    check("默认展开", card._expanded, True)
    card.toggle()
    check("点标题后折叠", card._expanded, False)
    check("折叠后正文隐藏", card._scroll.isHidden(), True)
    card.toggle()
    check("再点展开", card._scroll.isHidden(), False)

    # 历史教训：对没有父控件的子控件 setVisible(True) 会把它变成独立顶层窗口
    # （加节点/启动时的「一堆弹窗」就是这么来的）。思考卡必须干净。
    stray = [w for w in QApplication.topLevelWidgets()
             if w.isVisible() and w is not card]
    check("建卡和折叠不产生多余窗口", len(stray), 0)

    print("[4] 主窗口：thinking 事件进对话，也进轨迹")
    from native.app import MainWindow

    win = MainWindow()
    win.resize(980, 720)
    win.show()
    app.processEvents()
    card = win.chat.add_thinking("第一轮思考")
    win._live_thinking["u1"] = card
    win._on_agent_event("u1", "thinking", {"text": "第二轮思考"})
    check("同一轮追加到同一张卡", "第二轮思考" in card.text(), True)
    check("卡片在对话里",
          any(isinstance(c, ThinkingCard) for c in win.chat.msgs.findChildren(ThinkingCard)),
          True)
    check("轨迹里有一行", "思考过程" in win.chat.trace_view.toPlainText(), True)
    win.close()
    app.processEvents()

    print("[5] 落库 + 重启回放成卡片")
    from app.storage import AgentStore

    db_path = ROOT / "tmp" / "thinking_test.db"
    if db_path.exists():
        db_path.unlink()
    store = AgentStore(str(db_path))
    proj = store.ensure_default_project()
    sess = store.create_session(proj.id, "思考测试")
    win2 = MainWindow()
    win2.persist = True
    win2.agent_db = store
    win2.session_id = sess.id
    win2._remember("看看图层", "看完了", thinking="先列图层，再体检字段")
    msgs = store.list_messages(sess.id)
    parts = [p.type for m in msgs if m.role == "assistant" for p in m.parts]
    check("assistant 里有 thinking part", "thinking" in parts, True)
    check("thinking 不进模型 history",
          any(h["content"] == "先列图层，再体检字段" for h in win2.history), False)
    win2.chat.clear()
    msg = [m for m in msgs if m.role == "assistant"][0]
    win2._restore_assistant(msg)
    app.processEvents()
    restored = win2.chat.msgs.findChildren(ThinkingCard)
    check("回放出一张思考卡", len(restored), 1)
    check("回放内容一致", restored[0].text() if restored else "", "先列图层，再体检字段")
    win2.close()
    app.processEvents()
    store.close()

    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
