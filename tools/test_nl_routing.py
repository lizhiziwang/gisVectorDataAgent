"""自然语言路由：创建 / 绘制 / 投影 / 编辑与“误建空图层”守卫。

这些用例只走离线的规则路径和假的模型路径，不依赖网络；
用于锁定通用意图，不针对某一句具体措辞。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app.agent import (  # noqa: E402
    Planner, _wants_empty_layer, _wants_draw_shape, run_agent,
)
from app.engine import Store, op_create_layer, op_draw_shape  # noqa: E402

FAILS: list[str] = []
CFG = {"enabled": True, "base_url": "http://example.invalid",
       "api_key": "x", "model": "fake", "api_format": "openai_chat"}


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def fresh() -> tuple[Store, object]:
    store = Store(cache_dir=ROOT / "tmp" / "nl_routing_cache")
    layer = op_create_layer(store, name="地块", geom="polygon", epsg=4490)
    op_draw_shape(store, layer.layer.id, shape="square", size=1000, unit="m")
    return store, layer


class FakePlanner(Planner):
    """模型固定返回一个计划，用来测试规划守卫。"""

    def __init__(self, store, reply: dict):
        super().__init__(store)
        self._reply = reply

    def llm_plan(self, *args, **kwargs):
        return self._reply


def main() -> int:
    print("[1] 新建空图层的多种说法")
    for text in [
        "我要一个空图层",
        "帮我建一个空面图层",
        "生成一个新的多边形图层",
        "给我来一个空白面图层",
        "再给我来一个空线图层",
        "不需要任何要素",
    ]:
        check(f"{text} 是新建", _wants_empty_layer(text), True)
        check(f"{text} 不是绘制", _wants_draw_shape(text), False)

    print("[2] 在已有图层上画图，不是新建")
    for text, shape in [
        ("@新建图层内画一个三角形", "triangle"),
        ("给这个空图层绘制一个正方形要素", "square"),
        ("在地块里放一个圆形要素", "circle"),
    ]:
        check(f"{text} 是绘制", _wants_draw_shape(text), True)
        check(f"{text} 不是新建", _wants_empty_layer(text), False)

    print("[2b] GUI 去掉 @ 后只留图层名，也不能把图层名当命令")
    known = ["新建图层", "新建图层_3", "地块"]
    for text in [
        "新建图层 给这个图层坐标系转换到4527",
        "新建图层_3 把这个图层的坐标系转换成4527",
        "新建图层 内绘制一个三角形",
    ]:
        check(f"{text} 不是新建", _wants_empty_layer(text, known), False)
    check("去掉 @ 后的三角形仍然识别为绘制",
          _wants_draw_shape("新建图层 内绘制一个三角形", known), True)

    store, layer = fresh()
    out = run_agent(store, Planner(store), "地块 内绘制一个三角形",
                    layer.layer.id, {}, [], use_llm=False)
    check("去掉 @ 后真正执行 draw_shape",
          [s.get("tool") for s in out.get("steps", [])], ["draw_shape"])
    check("没有因为图层名而新建", len(store.layers), 1)

    print("[3] 规则路径：坐标系转换不能被体检抢走")
    store, layer = fresh()
    planner = Planner(store)
    for text in [
        "把这个图层的坐标系转换成4527",
        "将地块投影到 EPSG:4544",
        "把当前图层转成4527",
        "转换到4527",
    ]:
        plan = planner.rule_plan(text, layer.layer.id)
        check(f"{text} -> reproject", plan[0]["tool"] if plan else None, "reproject")
    check("查询坐标系仍然走 describe",
          planner.rule_plan("这个图层的坐标系是什么", layer.layer.id)[0]["tool"],
          "describe")
    # GUI 去掉 @ 后，文本开头就是图层名；这也不能被执行成新建。
    out = run_agent(store, planner, "地块 把这个图层的坐标系转换成4527",
                    layer.layer.id, {}, [], use_llm=False)
    check("去掉 @ 的坐标系转换仍然执行 reproject",
          [s.get("tool") for s in out.get("steps", [])], ["reproject"])
    check("没有把图层名当命令新建（投影就地改原层）", len(store.layers), 1)

    print("[4] 模型把编辑请求误判成新建时，守卫不落空图层")
    store, layer = fresh()
    wrong = FakePlanner(store, {
        "plan": [{"tool": "create_layer",
                  "args": {"name": "错误的新建", "geom": "polygon", "epsg": 4490}}],
        "reply": "错误计划",
    })
    out = run_agent(store, wrong, "@地块 把这个图层的坐标系转换成4527",
                    layer.layer.id, CFG, [], use_llm=True)
    check("没有执行 create_layer", "create_layer" not in
          [s.get("tool") for s in out.get("steps", [])], True)
    check("纠正为 reproject", [s.get("tool") for s in out.get("steps", [])],
          ["reproject"])
    check("没有执行模型那个错误空图层", any(
        l.name == "错误的新建" for l in store.layers.values()), False)
    check("投影就地改原层，不多建副本", len(store.layers), 1)

    print("[5] 规则也无法纠正时，宁可不执行也不建空图层")
    store, layer = fresh()
    wrong = FakePlanner(store, {
        "plan": [{"tool": "create_layer",
                  "args": {"name": "错误的新建", "geom": "polygon", "epsg": 4490}}],
        "reply": "错误计划",
    })
    out = run_agent(store, wrong, "@地块 把这个图层的要素全部删掉",
                    layer.layer.id, CFG, [], use_llm=True)
    check("没有执行 create_layer", "create_layer" not in
          [s.get("tool") for s in out.get("steps", [])], True)
    check("没有步骤", out.get("steps"), [])
    check("说明了没有执行", "没有执行" in (out.get("reply") or ""), True)
    check("图层数不变", len(store.layers), 1)

    print("[5b] 重命名是原地改，不能被格式转换/复制/新建替代")
    store, layer = fresh()
    out = run_agent(store, Planner(store), "地块 这个图层重命名为：ldtb",
                    layer.layer.id, {}, [], use_llm=False)
    check("规则执行 rename_layer", [s.get("tool") for s in out.get("steps", [])],
          ["rename_layer"])
    check("原图层就地改名", layer.layer.name, "ldtb")
    check("没有多出图层", len(store.layers), 1)

    store, layer = fresh()
    wrong = FakePlanner(store, {
        "plan": [{"tool": "vector_format_converter",
                  "args": {"target_crs": "EPSG:4326", "output_name": "ldtb"}}],
        "reply": "复制并转换",
    })
    out = run_agent(store, wrong, "@地块 这个图层重命名为：ldtb",
                    layer.layer.id, CFG, [], use_llm=True)
    check("模型用矢量格式转换冒充重命名时不执行它",
          [s.get("tool") for s in out.get("steps", [])], ["rename_layer"])
    check("仍然只有原图层", len(store.layers), 1)
    check("原图层改名成功", layer.layer.name, "ldtb")

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
