"""流程里跑「就地修复 + 导出 GDB」：不报 KeyError，也不再另存 _修复 副本。"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

import geopandas as gpd
from shapely.geometry import Polygon

from app.engine import Store
from app.flow import execute_flow, normalize_flow

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="flow_gdb_"))
    st = Store(cache_dir=tmp / "cache")
    a = st.add(gpd.GeoDataFrame(
        {"a": [1]}, geometry=[Polygon([(104.0, 30.5), (104.0, 30.51), (104.01, 30.51)])],
        crs=4326), "项目红线")
    b = st.add(gpd.GeoDataFrame(
        {"b": [1, 2]},
        geometry=[Polygon([(104.0, 30.5), (104.02, 30.5), (104.02, 30.52)]),
                  Polygon([(104.03, 30.5), (104.04, 30.5), (104.04, 30.52)])],
        crs=4326), "林地图斑")
    bow = Polygon([(0, 0), (2, 2), (2, 0), (0, 2)])          # 自相交，修复才有事做
    st.add(gpd.GeoDataFrame({"c": [1]}, geometry=[bow], crs=4326), "坏面")

    print("[1] 流程：两条输入 → 就地修复（带旧流程留下的 name）→ 导出 GDB")
    flow = normalize_flow({
        "name": "修复并导出",
        "nodes": [
            {"id": "n1", "tool": "__input__", "args": {"layer": a.id}},
            {"id": "n2", "tool": "__input__", "args": {"layer": b.id}},
            {"id": "n3", "tool": "fix_geometry", "args": {"layer": "坏面", "name": "坏面_修复"}},
            {"id": "n4", "tool": "export_gdb",
             "args": {"layers": ["坏面"], "dest": str(tmp / "out"),
                      "name": "修复结果"}},
        ],
        "edges": [{"from": "n4", "to": "n3", "port": "layers"}],
    })
    before = len(st.layers)
    res = execute_flow(st, flow)
    print("   steps:", [(s.get("tool"), s.get("status")) for s in res["steps"]])
    check("流程跑完", res.get("ok"), True)
    check("没有 KeyError", res.get("error") or "", "")
    check("修复没另存副本", len(st.layers), before)
    check("坏面已经修好", bool(st.get("坏面").gdf.geometry.is_valid.iloc[0]), True)
    check("删除节点没有产物", [c for c in res["created"] if c.get("op") == "fix"], [])
    gdb = tmp / "out" / "修复结果.gdb"
    check("gdb 写出来了", gdb.is_dir(), True)

    print("[2] 导出节点少写 layers 时报错要说人话")
    flow2 = normalize_flow({
        "name": "空导出",
        "nodes": [
            {"id": "n1", "tool": "__input__", "args": {"layer": a.id}},
            {"id": "n2", "tool": "export_gdb", "args": {}},
        ],
        "edges": [],
    })
    res2 = execute_flow(st, flow2)
    err = str(res2.get("error") or "")
    print("   error:", err)
    check("报错不是 KeyError", "KeyError" in err, False)
    check("提示缺图层", ("图层" in err or "layers" in err or "没有可导出" in err), True)

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
