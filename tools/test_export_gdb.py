"""导出 GDB 回归：多图层写进同一个 .gdb、Agent 的 export_gdb 一步完成。

背景：以前没有「一个文件装多个图层」的出口，用户说「这两个图层导出一份 gdb」，
规划器只能自己拼 自相交检查 / 修复 / 字段计算 / 筛选 去够，图层面板刷出一屏
中间图层。这个测试盯住三件事：
  1. 写 gdb 的能力对（多图层、坐标系统一、同名覆盖）；
  2. `export_gdb` 在工具表里、能被校验、执行时**不新建图层**；
  3. 规则引擎和提示词都指向它，别再让模型绕着走。
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
os.environ.setdefault("GIS_AGENT_CACHE_DIR", str(Path(tempfile.mkdtemp()) / "cache"))

import geopandas as gpd
import pyogrio
from shapely.geometry import Polygon

from app.agent import Planner, _desktop_dir, _export_gdb_step, run_agent, run_plan
from app.engine import Store
from app.io_utils import export_layer, export_layers_gdb, gdb_layer_names_for
from app.tool_registry import REGISTRY, prompt_specs

FAILS = []

CFG = {"api_key": "x", "base_url": "http://example.invalid/v1",
       "model": "fake", "enabled": True}


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def _square(x, y, size=10.0):
    return Polygon([(x, y), (x + size, y), (x + size, y + size), (x, y + size)])


def _store() -> Store:
    st = Store(cache_dir=Path(tempfile.mkdtemp()) / "cache")
    st.add(gpd.GeoDataFrame({"名": ["红线"]}, geometry=[_square(0, 0)], crs=4526),
           "项目红线")
    st.add(gpd.GeoDataFrame({"面积": [1.0]}, geometry=[_square(20, 20)], crs=4326),
           "林地图斑")
    return st


def main() -> int:
    print("[1] GDB 图层名：去重 / 截断 / 清掉非法字符")
    names = gdb_layer_names_for(["红 线", "红 线", "a:b*c?", "长" * 80])
    check("重名加后缀", names[0], "红 线")
    check("第二个重名加 _2", names[1], "红 线_2")
    check("非法字符换下划线（首尾下划线去掉）", names[2], "a_b_c")
    check("超长截断到 60", len(names[3]), 60)
    check("都不为空", all(names), True)

    print("[2] 两个图层写进同一个 .gdb")
    tmp = Path(tempfile.mkdtemp())
    g1 = gpd.GeoDataFrame({"名": ["红线"]}, geometry=[_square(0, 0)], crs=4526)
    g2 = gpd.GeoDataFrame({"面积": [1.0]}, geometry=[_square(20, 20)], crs=4326)
    dest = export_layers_gdb([(g1, "项目红线"), (g2, "林地图斑")], tmp / "两份数据")
    check("自动补 .gdb 后缀", dest.name, "两份数据.gdb")
    check("是文件夹数据库", dest.is_dir(), True)
    layers = pyogrio.list_layers(dest)
    check("里面有两层", [str(r[0]) for r in layers], ["项目红线", "林地图斑"])
    check("都按第一个图层投影到 4526",
          [pyogrio.read_info(dest, layer=str(r[0]))["crs"] for r in layers],
          ["EPSG:4526", "EPSG:4526"])
    check("要素都在", [pyogrio.read_info(dest, layer=str(r[0]))["features"]
                       for r in layers], [1, 1])

    print("[3] 同名覆盖：不会留旧图层")
    g3 = gpd.GeoDataFrame({"名": ["新"]}, geometry=[_square(5, 5)], crs=4526)
    dest2 = export_layers_gdb([(g3, "项目红线")], dest)
    check("还是同一个路径", dest2, dest)
    check("覆盖后只剩一层", len(pyogrio.list_layers(dest2)), 1)

    print("[4] 单图层导出也能选 gdb")
    one = export_layer(g1, "项目红线", "gdb", tmp / "单层.gdb")
    check("单层 gdb 存在", one.is_dir(), True)
    check("单层 gdb 一个图层", [str(r[0]) for r in pyogrio.list_layers(one)],
          ["项目红线"])

    print("[5] 工具表：export_gdb 在位、归在「导出」组")
    spec = REGISTRY.get("export_gdb")
    check("工具已注册", spec is not None, True)
    check("分组", spec.group, "导出")
    check("不给模型当空间算子执行", spec.output, "export")
    check("提示词里带上了它",
          any(s["name"] == "export_gdb" for s in prompt_specs()), True)
    bad, _ = spec.validate({"layers": []})
    check("layers 必填", bool(bad), True)
    ok_args, errs = spec.validate({"layers": ["项目红线"]})
    check("正常参数通过", (ok_args, errs), ({"layers": ["项目红线"]}, []))

    print("[6] 计划校验：图层必须存在")
    st = _store()
    pl = Planner(st)
    check("名字对得上就放行",
          pl.validate_plan([{"tool": "export_gdb",
                             "args": {"layers": ["项目红线", "林地图斑"]}}]), [])
    errs = pl.validate_plan([{"tool": "export_gdb", "args": {"layers": ["不存在"]}}])
    check("找不到图层要报错", any("找不到要导出的图层" in e for e in errs), True)
    errs2 = pl.validate_plan([{"tool": "export_gdb", "args": {}}])
    check("没给图层要报错", any("必须指定 layers" in e for e in errs2), True)
    check("旧的 __export__ 校验没坏",
          pl.validate_plan([{"tool": "__export__",
                             "args": {"layer": "项目红线", "format": "gpkg"}}]), [])

    print("[7] 执行一步 export_gdb：落盘、但不新建图层")
    before = list(st.layers)
    step, line = _export_gdb_step(st, {"layers": ["项目红线", "林地图斑"],
                                       "dest": str(tmp / "out"), "name": "验收"})
    check("状态 ok", step["status"], "ok")
    check("路径写回步骤", Path(step["data"]["path"]).is_dir(), True)
    check("记了图层数", step["data"]["count"], 2)
    check("汇总句提到路径", "验收.gdb" in line, True)
    check("仓库里没有多出图层", list(st.layers), before)
    check("落盘结果两层", len(pyogrio.list_layers(step["data"]["path"])), 2)
    step2, _ = _export_gdb_step(st, {"layers": ["项目红线"], "dest": str(tmp / "out")})
    check("只给一层也能导", step2["data"]["count"], 1)
    try:
        _export_gdb_step(st, {"layers": ["没有这层"]})
        check("空结果应报错", "没报错", "报错")
    except ValueError as e:
        check("空结果报错说清", "没有可导出的矢量图层" in str(e), True)

    print("[7b] 单步调用（Agent 平台 / 自动模式）也走同一个出口")
    before2 = list(st.layers)
    rsteps, rlines, rnew = run_plan(
        st, [{"tool": "export_gdb",
              "args": {"layers": ["项目红线", "林地图斑"], "dest": str(tmp / "rp")}}])
    check("一步就完成", [s["tool"] for s in rsteps], ["export_gdb"])
    check("状态 ok", rsteps[0]["status"], "ok")
    check("没有新图层", rnew, [])
    check("仓库没变", list(st.layers), before2)
    check("文件写出来了", Path(rsteps[0]["data"]["path"]).is_dir(), True)
    check("汇总句带路径", rlines and "gdb" in rlines[-1], True)

    print("[8] 规则引擎：说 gdb 就直接给 export_gdb")
    plan = pl._parse_clause("把项目红线和林地图斑导出成 gdb", None)
    check("用的是 export_gdb", [p.get("tool") for p in plan], ["export_gdb"])
    check("两个图层都带上", plan[0]["args"].get("layers"), ["项目红线", "林地图斑"])

    print("[8b] 大模型计划：一句「导出 gdb」= 一步，不新建任何图层")
    import json

    import app.agent as agent_mod

    class _FakePlanner(Planner):
        def _call_llm(self, cfg, msgs, json_mode, max_tokens=1600):
            return json.dumps({
                "plan": [{"tool": "export_gdb",
                          "args": {"layers": ["项目红线", "林地图斑"]}}],
                "reply": "一步导出",
            }, ensure_ascii=False), "stop"

    desk = tmp / "desk"
    desk.mkdir()
    old_desk = agent_mod._desktop_dir
    agent_mod._desktop_dir = lambda: desk          # 别把测试结果写进用户桌面
    try:
        st3 = _store()
        before3 = list(st3.layers)
        res = run_agent(st3, _FakePlanner(st3), "把这两个图层导出一份 gdb 到桌面",
                        None, CFG, [], use_llm=True)
    finally:
        agent_mod._desktop_dir = old_desk
    check("只执行一步", [s["tool"] for s in res["steps"]], ["export_gdb"])
    check("这一步成功", res["steps"][0]["status"], "ok")
    check("图层没多", list(st3.layers), before3)
    check("写入桌面目录", Path(res["steps"][0]["data"]["path"]).parent, desk)
    check("结果里说清导出完成", "导出" in str(res.get("reply") or ""), True)

    print("[9] 提示词别再让模型绕路")
    src = (ROOT / "app" / "agent.py").read_text("utf-8")
    check("提示词里写了「直接用 export_gdb 一步做完」",
          "直接用 export_gdb 一步做完" in src, True)
    check("明说不要为了导出插检查/修复步骤",
          "不要为了导出插检查、修复" in src, True)

    print("[10] 桌面目录：找不到 Desktop 也不会写进系统盘根")
    d = _desktop_dir()
    check("返回路径", isinstance(d, Path), True)
    check("名字像桌面", d.name in ("Desktop", "桌面"), True)
    check("目录存在（本机）", d.is_dir(), True)

    print("[11] 老名字「X_修复」也能认回原图层（就地改之后不再有副本）")
    import tempfile as _tf

    from app.agent import _export_gdb_step as _step2
    from app.engine import Store as _Store

    st4 = _Store(cache_dir=Path(_tf.mkdtemp(prefix="lenient_")))
    st4.add(gpd.GeoDataFrame({"a": [1]}, geometry=[_square(0, 0)], crs=4526), "林地图斑")
    out_dir = tmp / "lenient"
    s4, line4 = _step2(st4, {"layers": ["林地图斑_修复", "不存在的层"],
                             "dest": str(out_dir)})
    check("认回了原图层", s4["data"]["layers"], ["林地图斑"])
    check("真的一块写了", Path(s4["data"]["path"]).is_dir(), True)
    check("找不到的层仍然说清楚", any("不存在的层" in w for w in s4["warnings"]), True)

    if FAILS:
        print(f"\n结论: FAIL（{len(FAILS)} 项）")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
