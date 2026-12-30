"""新建空图层：没有要素时也能得到面/线/点骨架，并能被计划执行。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app.agent import Planner, run_plan  # noqa: E402
from app.engine import Store, op_create_layer  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    print("[1] 新建空面图层")
    store = Store(cache_dir=ROOT / "tmp" / "empty_layer_cache")
    res = op_create_layer(store, name="新建空面", geom="polygon", epsg=4490)
    check("创建成功", res.ok, True)
    check("要素数为 0", len(res.layer.gdf), 0)
    check("CRS 为 4490", res.layer.gdf.crs.to_epsg(), 4490)
    check("几何类型仍显示为面", res.layer.meta()["geomType"], "Polygon")
    check("图层名去重/保留", res.layer.name, "新建空面")

    print("[2] 空线/空点与初始字段")
    line = op_create_layer(store, name="空线", geom="line", epsg=4544)
    point = op_create_layer(store, name="空点", geom="point", epsg=4326,
                            fields=["名称"])
    check("空线几何类型", line.layer.meta()["geomType"], "LineString")
    check("空点几何类型", point.layer.meta()["geomType"], "Point")
    check("初始字段保留", list(point.layer.gdf.columns), ["名称", "geometry"])

    print("[3] 计划执行")
    steps, lines, layers = run_plan(
        store, [{"tool": "create_layer",
                 "args": {"name": "空面2", "geom": "polygon", "epsg": 4490}}])
    check("计划步骤成功", steps[0]["status"], "ok")
    check("有新图层", bool(layers), True)
    check("提示包含空图层", "空" in (steps[0].get("message") or ""), True)

    print("[4] 无模型时的规则兜底")
    planner = Planner(Store(cache_dir=ROOT / "tmp" / "empty_layer_rule"))
    plan = planner.rule_plan("给我生成一个全新的面图层", None)
    check("识别为新建图层", plan[0]["tool"], "create_layer")
    check("默认面几何", plan[0]["args"]["geom"], "polygon")
    plan2 = planner.rule_plan("不需要要素，空图层即可", None)
    check("一句话只建一层", len(plan2), 1)
    plan3 = planner.rule_plan("给我新建一个空线图层，坐标系4544", None)
    check("识别线几何", plan3[0]["args"]["geom"], "line")
    check("识别 EPSG", plan3[0]["args"]["epsg"], 4544)

    print("[5] 没有源数据时也能直接建空图层")
    from app.agent import run_agent
    empty_store = Store(cache_dir=ROOT / "tmp" / "empty_layer_agent")
    empty_planner = Planner(empty_store)
    out = run_agent(empty_store, empty_planner, "不需要要素，空图层即可",
                    None, {}, [], use_llm=False)
    check("回复不再要求拖数据", "还没有数据" not in (out.get("reply") or ""), True)
    check("真正建了图层", len(empty_store.layers), 1)
    check("步骤成功", (out.get("steps") or [{}])[0].get("status"), "ok")

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
