"""能力缺口自动生成工具：模型没有可用工具时把 brief 交回界面，由界面生成并询问保存。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app.agent import Planner, run_agent  # noqa: E402
from app.engine import Store, op_create_layer  # noqa: E402

FAILS: list[str] = []
CFG = {"enabled": True, "base_url": "http://example.invalid",
       "api_key": "x", "model": "fake", "api_format": "openai_chat"}


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def fresh() -> Store:
    store = Store(cache_dir=ROOT / "tmp" / "auto_toolgen_cache")
    op_create_layer(store, name="地块", geom="polygon", epsg=4490)
    return store


class FakePlanner(Planner):
    def __init__(self, store, reply: dict):
        super().__init__(store)
        self._reply = reply

    def llm_plan(self, *args, **kwargs):
        return self._reply


def main() -> int:
    print("[1] 模型引用了工具库里没有的算子 -> 生成工具请求")
    store = fresh()
    wrong = FakePlanner(store, {
        "plan": [{"tool": "spatial_index", "args": {"layer": "地块"}}],
        "reply": "",
    })
    out = run_agent(store, wrong, "计算地块的空间指数", "Lx", CFG, [],
                    use_llm=True)
    check("没有执行未知算子", out.get("steps"), [])
    check("要求生成新工具", bool(out.get("new_operator")), True)
    check("标记为自动生成", out.get("auto_new_tool"), True)
    check("带原任务用于重跑", out.get("rerun"), "计算地块的空间指数")
    check("回复说明会询问保存", "保存" in (out.get("reply") or ""), True)

    print("[2] 模型明确说没有合适工具 -> 生成工具请求")
    store = fresh()
    no_tool = FakePlanner(store, {
        "plan": [],
        "reply": "现有工具库没有能计算这种空间指数的工具。",
    })
    out = run_agent(store, no_tool, "计算地块的空间指数", "Lx", CFG, [],
                    use_llm=True)
    check("要求生成新工具", bool(out.get("new_operator")), True)
    check("没有步骤", out.get("steps"), [])

    print("[3] 缺字段/缺数据不能误触发造工具")
    store = fresh()
    data_gap = FakePlanner(store, {
        "plan": [],
        "reply": "缺少字段 population，无法计算人口密度。",
    })
    out = run_agent(store, data_gap, "计算地块的人口密度", "Lx", CFG, [],
                    use_llm=True)
    check("没有自动造工具", out.get("new_operator"), None)
    check("保留模型说明", "population" in (out.get("reply") or ""), True)

    print("[4] 规则能兜住时先执行规则，不急着造工具")
    store = fresh()
    unknown = FakePlanner(store, {
        "plan": [{"tool": "spatial_index", "args": {"layer": "地块"}}],
        "reply": "",
    })
    out = run_agent(store, unknown, "对地块做 500 米缓冲区", "Lx", CFG, [],
                    use_llm=True)
    check("没有生成工具", out.get("new_operator"), None)
    check("规则执行了缓冲区", [s.get("tool") for s in out.get("steps", [])],
          ["buffer"])

    print("[5] 普通问句不触发造工具")
    store = fresh()
    chat = FakePlanner(store, {"plan": [], "reply": "没有合适的工具。"})
    out = run_agent(store, chat, "你有哪些工具", "Lx", CFG, [],
                    use_llm=True)
    check("没有生成工具", out.get("new_operator"), None)

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
