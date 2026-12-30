"""就地修改：修复 / 字段计算 / 形状指标 / 简化 / 投影 / 去重 / 拆分 不新建图层。

设计约束是「源文件只读」，不是「每次操作都要复制一份图层」：这些算子改的是
内存里的工作副本，改完还是同一层（id 不变），旧数据进 `store.edit_log` 给
撤销用；只有显式要「另存一份」（传 name）时才多建一层。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

import geopandas as gpd
from shapely.geometry import MultiPolygon, Point, Polygon

from app.engine import Store, _dedupe, _explode, _field_calc, _fix, _reproject, _shape_metrics, _simplify
from app.agent import run_plan

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def _store():
    return Store(cache_dir=Path(tempfile.mkdtemp(prefix="inplace_")))


def _squares(n=2, crs=4326):
    geoms = [Polygon([(i, 0), (i + 1, 0), (i + 1, 1), (i, 1)]) for i in range(n)]
    return gpd.GeoDataFrame({"a": list(range(n))}, geometry=geoms, crs=crs)


def main() -> int:
    print("[1] 字段计算：就地加字段，不新建图层")
    st = _store()
    lay = st.add(_squares(3), "地块")
    before = list(st.layers)
    r = _field_calc(st, lay.id, "双倍", "a * 2")
    check("成功", r.ok, True)
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层数没变", list(st.layers), before)
    check("字段已经加上", "双倍" in st.get(lay.id).gdf.columns, True)
    check("值算对了", list(st.get(lay.id).gdf["双倍"]), [0, 2, 4])
    log = st.take_edit_log()
    check("留了撤销用的旧数据", len(log), 1)
    check("旧数据没有新字段", "双倍" in log[0]["old"].columns, False)
    check("取走后清空", st.edit_log, [])

    print("[2] 几何修复：坏面就地修好")
    st = _store()
    bow = Polygon([(0, 0), (2, 2), (2, 0), (0, 2)])       # 自相交，无效
    lay = st.add(gpd.GeoDataFrame({"a": [1]}, geometry=[bow], crs=4326), "坏面")
    check("修之前是无效的", bool(st.get(lay.id).gdf.geometry.is_valid.iloc[0]), False)
    r = _fix(st, lay.id)
    check("修复成功", r.ok, True)
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层没多", len(st.layers), 1)
    check("修完有效了", bool(st.get(lay.id).gdf.geometry.is_valid.iloc[0]), True)

    print("[3] 形状指标：就地加字段")
    st = _store()
    lay = st.add(_squares(2), "方块")
    r = _shape_metrics(st, lay.id)
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层数", len(st.layers), 1)
    for f in ("area_m2", "perim_m", "rect_ratio"):
        check(f"有字段 {f}", f in st.get(lay.id).gdf.columns, True)

    print("[4] 简化：就地抽稀，要素数不变")
    st = _store()
    circle = Point(0, 0).buffer(1, resolution=64)
    lay = st.add(gpd.GeoDataFrame({"a": [1]}, geometry=[circle], crs=4326), "圆")
    n0 = len(st.get(lay.id).gdf.geometry.iloc[0].exterior.coords)
    r = _simplify(st, lay.id, tolerance=20000, unit="m")
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层数", len(st.layers), 1)
    n1 = len(st.get(lay.id).gdf.geometry.iloc[0].exterior.coords)
    check("节点变少了", n1 < n0, True)

    print("[5] 投影转换：就地换坐标系")
    st = _store()
    lay = st.add(_squares(1), "地块")
    r = _reproject(st, lay.id, "4544")
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层数", len(st.layers), 1)
    check("CRS 变了", st.get(lay.id).gdf.crs.to_epsg(), 4544)
    check("提示说了原坐标系", "4326" in r.message, True)

    print("[6] 去重：就地删重复要素")
    st = _store()
    dup = gpd.GeoDataFrame({"编号": ["A", "A", "B"]},
                           geometry=[Point(0, 0), Point(0, 0), Point(2, 2)], crs=4326)
    lay = st.add(dup, "点")
    r = _dedupe(st, lay.id)
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层数", len(st.layers), 1)
    check("要素变成 2", len(st.get(lay.id).gdf), 2)

    print("[7] 拆分多部件：就地拆，要素数变多")
    st = _store()
    multi = MultiPolygon([Polygon([(0, 0), (1, 0), (1, 1)]),
                          Polygon([(3, 3), (4, 3), (4, 4)])])
    lay = st.add(gpd.GeoDataFrame({"a": [1]}, geometry=[multi], crs=4326), "多部件")
    r = _explode(st, lay.id)
    check("还是同一个图层", r.layer.id, lay.id)
    check("图层数", len(st.layers), 1)
    check("拆成 2 个要素", len(st.get(lay.id).gdf), 2)

    print("[8] 给了 name 才另存新图层，原图层一个字都不改")
    st = _store()
    lay = st.add(_squares(2), "地块")
    r = _field_calc(st, lay.id, "双倍", "a * 2", name="地块_计算")
    check("新建了一层", r.layer.id != lay.id, True)
    check("图层数变 2", len(st.layers), 2)
    check("原图层没有新字段", "双倍" in st.get(lay.id).gdf.columns, False)
    check("新图层有字段", "双倍" in r.layer.gdf.columns, True)
    check("没写撤销日志（因为没改原数据）", st.edit_log, [])

    print("[9] run_plan：一步就地改，任务卡标成 edited、没有新图层")
    st = _store()
    lay = st.add(_squares(2), "地块")
    steps, lines, created = run_plan(st, [
        {"tool": "field_calc", "args": {"layer": lay.id, "field": "b", "expression": "a + 1"}},
    ])
    check("一步成功", [s["status"] for s in steps], ["ok"])
    check("标成就地修改", steps[0].get("edited"), True)
    check("没有新图层", created, [])
    check("图层数还是 1", len(st.layers), 1)
    check("字段生效", "b" in st.get(lay.id).gdf.columns, True)
    check("撤销日志 1 条", len(st.take_edit_log()), 1)

    print("[10] 链式：就地改完还能接着用 $prev")
    st = _store()
    lay = st.add(_squares(2), "地块")
    steps, _, created = run_plan(st, [
        {"tool": "shape_metrics", "args": {"layer": lay.id}},
        {"tool": "buffer", "args": {"layer": "$prev", "distance": 10}},
    ])
    check("两步都成功", [s["status"] for s in steps], ["ok", "ok"])
    check("第一步就地", steps[0].get("edited"), True)
    check("第二步是新图层", steps[1].get("edited"), False)
    check("新图层 1 个", len(created), 1)
    check("缓冲区用的是新字段所在的层", st.get(created[0]["id"]) is not None, True)

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
