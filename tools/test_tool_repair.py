"""自定义工具执行报错 -> 自动修代码 -> 只重试失败步骤（循环修复）。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from app import custom_ops  # noqa: E402
from app.agent import Planner, run_agent  # noqa: E402
from app.engine import Store, op_create_layer, op_draw_shape  # noqa: E402
FAILS: list[str] = []
CFG = {"enabled": True, "base_url": "http://example.invalid",
       "api_key": "x", "model": "fake", "api_format": "openai_chat"}


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


class RepairPlanner(Planner):
    def llm_plan(self, *args, **kwargs):
        return {"plan": [{"tool": "bad_tool", "args": {"layer": "地块"}}],
                "reply": ""}

    def _call_llm(self, *args, **kwargs):
        # 只给 repair_operator 用：返回一版能跑通的实现。
        code = "def op(gdf, args):\n    return (gdf.copy(), \"修复后成功\")\n"
        return json.dumps({"code": code, "desc": "修复后的工具"}, ensure_ascii=False), "stop"


class GenRepairPlanner(Planner):
    """第一次返回带 import 的坏代码，第二次返回合法代码。"""

    def __init__(self, store):
        super().__init__(store)
        self.calls = 0

    def _call_llm(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            code = "import os\ndef op(gdf, args):\n    return (gdf.copy(), 'bad')\n"
        else:
            code = "def op(gdf, args):\n    return (gdf.copy(), 'ok')\n"
        return json.dumps({"name": "gen_fixed", "title": "生成修复",
                           "desc": "测试", "params": {"layer": "图层"},
                           "code": code}, ensure_ascii=False), "stop"


class TrialRepairPlanner(Planner):
    """第一次代码试跑失败，第二次修好。"""

    def __init__(self, store):
        super().__init__(store)
        self.calls = 0

    def _call_llm(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            code = "def op(gdf, args):\n    return (None, '第一次试跑失败')\n"
        else:
            code = "def op(gdf, args):\n    return (gdf.copy(), 'ok')\n"
        return json.dumps({"name": "trial_fixed", "title": "试跑修复",
                           "desc": "测试", "params": {"layer": "图层"},
                           "code": code}, ensure_ascii=False), "stop"


def main() -> int:
    old_dir = custom_ops.OPS_DIR
    ops = ROOT / "tmp" / "repair_ops"
    ops.mkdir(parents=True, exist_ok=True)
    for f in ops.glob("*.json"):
        f.unlink()
    custom_ops.OPS_DIR = ops
    try:
        bad = custom_ops.save({
            "name": "bad_tool", "title": "会报错的工具", "desc": "故意报错",
            "params": {"layer": "图层名"},
            "code": "def op(gdf, args):\n    return (None, missing_name)\n",
            "group": "我的工具",
        })
        custom_ops.install(bad)

        store = Store(cache_dir=ROOT / "tmp" / "repair_cache")
        layer = op_create_layer(store, name="地块", geom="polygon", epsg=4490).layer
        op_draw_shape(store, layer.id, shape="square", size=1000, unit="m")
        planner = RepairPlanner(store)
        out = run_agent(store, planner, "用坏工具处理地块", "地块", CFG, [],
                        use_llm=True)

        print("[1] 工具报错后自动修代码并重试")
        check("没有停在失败", [s.get("status") for s in out.get("steps", [])],
              ["error", "ok"])
        check("带自动修复说明", "已自动修复工具" in (out.get("note") or ""), True)
        check("失败步骤被重试后成功", out.get("steps", [])[-1].get("status"), "ok")
        spec = custom_ops.get_spec("bad_tool")
        check("磁盘上的代码已修复", "missing_name" not in (spec or {}).get("code", ""), True)

        print("[2] inplace=true 的自定义工具写回目标图层，不新建图层")
        from app.engine import make_custom_operator
        write = custom_ops.save({
            "name": "write_target", "title": "写入目标", "desc": "覆盖写入目标",
            "params": {"layer2": "目标图层"}, "inplace": True,
            "code": "def op(gdf, args):\n    return (gdf.copy(), \"已写入目标\")\n",
            "group": "我的工具",
        })
        custom_ops.install(write)
        store2 = Store(cache_dir=ROOT / "tmp" / "inplace_cache")
        src = op_create_layer(store2, name="源", geom="polygon", epsg=4490).layer
        tgt = op_create_layer(store2, name="目标", geom="polygon", epsg=4490).layer
        op_draw_shape(store2, src.id, shape="square", size=1000, unit="m")
        before = len(store2.layers)
        r = make_custom_operator(write)(store2, layer=src.id, layer2=tgt.id)
        check("返回目标图层", r.layer.id if r.layer else None, tgt.id)
        check("没有新建图层", len(store2.layers), before)
        check("目标图层已有要素", len(store2.get(tgt.id).gdf), 1)
        custom_ops.remove("write_target")

        print("[3] 生成代码没过安全检查 -> 自动回灌重写")
        gp = GenRepairPlanner(store)
        got = gp.gen_operator("生成一个测试工具", layer.id, CFG)
        check("最终生成成功", got.get("error"), None)
        check("确实重试过", gp.calls >= 2, True)
        check("坏 import 被改掉", "import os" not in
              ((got.get("spec") or {}).get("code") or ""), True)

        print("[4] 试跑失败 -> 自动回灌重写，不把坏工具交给用户")
        tp = TrialRepairPlanner(store)
        got2 = tp.gen_operator("生成一个测试工具", layer.id, CFG)
        check("试跑失败后最终成功", got2.get("error"), None)
        check("试跑失败也重试了", tp.calls >= 2, True)

        print("[5] 沙箱异常类/内部 import/被裁几何")
        from app.custom_ops import run_op
        code = ("def op(gdf, args):\n"
                "    try:\n"
                "        flag = np.array([True]).any()\n"
                "    except Exception:\n"
                "        return None, 'exception'\n"
                "    df = gdf.drop(columns=[gdf.geometry.name])\n"
                "    return df, 'dropped'\n")
        out, msg = run_op({"code": code}, store.get(layer.id).gdf.copy(), {})
        check(" Exception 可用", msg, "dropped（已自动补回被裁掉的几何列）")
        check("几何列被补回", out.geometry.name, "geometry")
    finally:
        try:
            custom_ops.remove("bad_tool")
        except Exception:
            pass
        custom_ops.OPS_DIR = old_dir

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
