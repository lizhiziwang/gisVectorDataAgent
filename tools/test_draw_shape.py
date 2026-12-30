"""规则图形：在已有图层上画三角形/矩形/圆形，不能被当成新建空图层。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app.agent import (  # noqa: E402
    Planner, _shape_from_text, _wants_draw_shape, _wants_empty_layer, run_agent,
)
from app.engine import Store, op_create_layer, op_draw_shape  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    print("[1] @图层提及不是新建图层")
    text = "@新建图层 内绘制一个三角形"
    check("识别目标图层", "新建图层" in text, True)
    check("不是新建空图层", _wants_empty_layer(text), False)
    check("识别为画图形", _wants_draw_shape(text), True)
    check("识别三角形", _shape_from_text(text), "triangle")

    print("[2] 三角形执行")
    store = Store(cache_dir=ROOT / "tmp" / "draw_shape_cache")
    empty = op_create_layer(store, name="新建图层", geom="polygon", epsg=4490)
    planner = Planner(store)
    plan = planner.rule_plan(text, empty.layer.id)
    check("规则计划用 draw_shape", plan[0]["tool"], "draw_shape")
    check("带三角形 shape", plan[0]["args"]["shape"], "triangle")
    out = run_agent(store, planner, text, empty.layer.id, {}, [], use_llm=False)
    check("执行了 draw_shape", [s.get("tool") for s in out.get("steps", [])],
          ["draw_shape"])
    check("三角形写进目标图层", len(empty.layer.gdf), 1)
    check("没有多出结果图层", len(store.layers), 1)
    check("几何是面", empty.layer.meta()["geomType"], "Polygon")
    check("三角形有 3 个顶点",
          len(empty.layer.gdf.geometry.iloc[0].exterior.coords), 4)

    print("[3] 其他图形仍然写进同一图层")
    rect = op_draw_shape(store, empty.layer.id, shape="rectangle", size=1000,
                         height=500, unit="m")
    circle = op_draw_shape(store, empty.layer.id, shape="circle", size=1000,
                           unit="m")
    check("矩形结果就是源图层", rect.layer.id, empty.layer.id)
    check("圆形结果就是源图层", circle.layer.id, empty.layer.id)
    check("图层现在有 3 个要素", len(empty.layer.gdf), 3)
    check("矩形是面", rect.layer.meta()["geomType"], "Polygon")
    check("圆形是面", circle.layer.meta()["geomType"], "Polygon")
    check("没有新建额外图层", len(store.layers), 1)

    print("[4] 明确新建仍然独立")
    out2 = run_agent(store, planner, "再给我新建一个空图层", empty.layer.id,
                     {}, [], use_llm=False)
    check("新建走 create_layer",
          [s.get("tool") for s in out2.get("steps", [])], ["create_layer"])

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
