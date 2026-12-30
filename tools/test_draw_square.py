"""「在已有空图层上绘制正方形」不能误判为再新建一个空图层。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app.agent import Planner, _wants_draw_square, _wants_empty_layer, run_agent  # noqa: E402
from app.engine import Store, op_create_layer  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    print("[1] 意图区分")
    first = "给我生成一个全新的坐标系4490,面要素的空图层"
    second = "给这个空图层绘制一个正方形要素"
    check("第一条识别为新建空图层", _wants_empty_layer(first), True)
    check("第二条不是新建空图层", _wants_empty_layer(second), False)
    check("第二条识别为画正方形", _wants_draw_square(second), True)

    print("[2] 画在已有图层上，而不是再建空图层")
    store = Store(cache_dir=ROOT / "tmp" / "draw_square_cache")
    empty = op_create_layer(store, name="空面", geom="polygon", epsg=4490)
    planner = Planner(store)
    out = run_agent(store, planner, second, empty.layer.id, {}, [], use_llm=False)
    tools = [s.get("tool") for s in out.get("steps", [])]
    check("没有再次 create_layer", "create_layer" not in tools, True)
    check("执行了 draw_square", tools, ["draw_square"])
    check("要素真正写进目标空图层", len(empty.layer.gdf), 1)
    check("没有多出结果图层", len(store.layers), 1)
    check("结果几何是面", empty.layer.gdf.geometry.iloc[0].geom_type, "Polygon")
    check("结果 CRS 继承空图层", str(empty.layer.gdf.crs), "EPSG:4490")
    check("步骤记录的是同一个图层",
          out["steps"][0].get("layer", {}).get("id"), empty.layer.id)
    check("边长/中心可追溯", "边长" in (out.get("reply") or ""), True)

    print("[3] 明确新建仍然可以新建")
    out2 = run_agent(store, planner, "再给我新建一个空图层", empty.layer.id,
                     {}, [], use_llm=False)
    check("新建请求走 create_layer",
          [s.get("tool") for s in out2.get("steps", [])], ["create_layer"])

    print("[3b] 连续绘制追加到同一图层，而不是新建“正方形图层”")
    from app.engine import op_draw_square
    named = op_draw_square(store, empty.layer.id, size=1, unit="km",
                           name=empty.layer.name)
    check("结果就是源图层", named.layer.id, empty.layer.id)
    check("源图层现在有 2 个要素", len(empty.layer.gdf), 2)
    check("图层名没有被改成新图层", named.layer.name, empty.layer.name)

    print("[4] 模型误判成新建时，规划守卫纠正为绘制")
    class WrongPlanner(Planner):
        def llm_plan(self, text, current, cfg, history, **kwargs):
            return {"plan": [{"tool": "create_layer",
                              "args": {"name": "错误的新建", "geom": "polygon",
                                       "epsg": 4490}}],
                    "reply": "模型误判"}

    store2 = Store(cache_dir=ROOT / "tmp" / "draw_square_guard")
    empty2 = op_create_layer(store2, name="空面2", geom="polygon", epsg=4490)
    wrong = WrongPlanner(store2)
    cfg = {"enabled": True, "base_url": "http://example.invalid",
           "api_key": "x", "model": "fake", "api_format": "openai_chat"}
    out3 = run_agent(store2, wrong, second, empty2.layer.id, cfg, [], use_llm=True)
    check("模型误判被纠正", [s.get("tool") for s in out3.get("steps", [])],
          ["draw_square"])
    check("误判也没有新建空图层", len(store2.layers), 1)
    check("误判后目标图层有 1 个要素", len(empty2.layer.gdf), 1)

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
