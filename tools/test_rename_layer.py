"""重命名图层：原地改、保留 id/要素/CRS，不能被复制/格式转换/新建替代。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app.agent import (  # noqa: E402
    Planner, _wants_rename, register_tool_spec, run_agent,
)
from app.engine import Store, op_create_layer, op_draw_shape, op_rename_layer  # noqa: E402
from app.tool_registry import REGISTRY  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def fresh() -> tuple[Store, object]:
    store = Store(cache_dir=ROOT / "tmp" / "rename_cache")
    layer = op_create_layer(store, name="新建图层", geom="polygon", epsg=4490)
    op_draw_shape(store, layer.layer.id, shape="square", size=1000, unit="m")
    return store, layer


def main() -> int:
    print("[0] 重命名 vs 复制/否定")
    for text, want in [
        ("这个图层重命名为：ldtb", True),
        ("把图层改名成 ldtb", True),
        ("复制这个图层并重命名为 ldtb", False),
        ("另存一份并改名", False),
        ("不要重命名这个图层", False),
    ]:
        check(f"{text} -> {want}", _wants_rename(text), want)

    print("[1] 算子契约")
    spec = REGISTRY.get("rename_layer")
    check("注册了 rename_layer", spec is not None, True)
    check("layer 参数必填", spec.params["layer"].required, True)
    check("name 参数必填", spec.params["name"].required, True)

    print("[2] 原地重命名保留 id / 要素 / 坐标系")
    store, layer = fresh()
    lid = layer.layer.id
    features = len(layer.layer.gdf)
    crs = layer.layer.meta().get("crs")
    out = op_rename_layer(store, lid, "ldtb")
    check("结果成功", out.ok, True)
    check("id 不变", out.layer.id, lid)
    check("名字已改", out.layer.name, "ldtb")
    check("要素没丢", len(out.layer.gdf), features)
    check("坐标系没变", out.layer.meta().get("crs"), crs)
    check("旧名字查不到", store.get("新建图层"), None)

    print("[3] 重名拒绝")
    store, layer = fresh()
    op_create_layer(store, name="已有层", geom="polygon", epsg=4490)
    try:
        op_rename_layer(store, layer.layer.id, "已有层")
        check("重名被拒绝", False, True)
    except ValueError as e:
        check("重名被拒绝", "同名图层" in str(e), True)
    check("失败时没改名字", layer.layer.name, "新建图层")

    print("[4] 规则路径：GUI 去掉 @ 后的图层名开头也能识别")
    store, layer = fresh()
    for text, want in [
        ("新建图层 这个图层重命名为：ldtb", "ldtb"),
        ("新建图层 把图层重命名成 ldtb", "ldtb"),
        ("新建图层 重命名图层为 ldtb", "ldtb"),
        ("新建图层 将图层名称改为 ldtb", "ldtb"),
    ]:
        plan = Planner(store).rule_plan(text, layer.layer.id)
        check(f"{text} -> rename_layer",
              plan[0]["tool"] if plan else None, "rename_layer")
        check(f"{text} 新名称", plan[0]["args"].get("name") if plan else None,
              want)

    print("[5] 执行路径不新建、不复制")
    store, layer = fresh()
    out = run_agent(store, Planner(store), "新建图层 这个图层重命名为：ldtb",
                    layer.layer.id, {}, [], use_llm=False)
    check("执行了 rename_layer", [s.get("tool") for s in out.get("steps", [])],
          ["rename_layer"])
    check("图层数不变", len(store.layers), 1)
    check("原图层改名", layer.layer.name, "ldtb")

    print("[6] 自定义算子也必须声明基准图层，缺 layer 不进入执行")
    register_tool_spec("_test_no_layer", "测试无图层算子", "测试",
                       {"output_name": "输出名"})
    custom = REGISTRY["_test_no_layer"]
    check("自定义算子自动补 layer 且必填",
          custom.params["layer"].required, True)
    _clean, errs = custom.validate({"output_name": "x"})
    check("缺 layer 被校验拦下",
          any("layer" in e and "缺少" in e for e in errs), True)

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
