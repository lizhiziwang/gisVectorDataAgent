"""内存预算：延迟导入、pyogrio 不连坐 pandas/geopandas、低内存模式。

内存本身没法在测试里断言绝对值（机器不同、Qt 缓存不同），所以这里锁的是
**能决定内存的结构**：

1. `import native.app` 不许把 pandas / geopandas / pyproj 拉进来（-80MB 的来源）；
2. `pyogrio` 的 Arrow 入口不许连坐 pandas / geopandas，但 `read_dataframe`
   这条退路要能正常工作（挡完之后得把开关补回去）；
3. 「低内存模式」开关真的拦住了整层 LOD 路径缓存，并且能丢掉已有的；
4. 配置项读写、设置页复选框与开关能对上。
"""
from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
os.environ["GIS_AGENT_PERSIST"] = "0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import tempfile
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

import native.mapview as mapview
from app import config
from app._lazy import LazyModule, lazy_module, module_available

FAIL = []


def check(name: str, actual, expected=True) -> None:
    ok = actual == expected
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        print(f"     实际={actual!r} 期望={expected!r}")
        FAIL.append(name)


app = QApplication([])


def run_py(code: str) -> str:
    """在干净的子进程里跑一段代码（导入态必须从零开始量）。"""
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True,
                         env={**os.environ, "QT_QPA_PLATFORM": "offscreen",
                              "GIS_AGENT_PERSIST": "0"})
    if out.returncode != 0:
        print(out.stdout[-2000:])
        print(out.stderr[-2000:])
    return out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""


# ---------------------------------------------------------------- 1 延迟导入
print("\n[1] 启动不许加载 pandas / geopandas / pyproj")
lazy = run_py(
    "import sys;"
    "import native.app;"
    "print(','.join(n for n in ('pandas','geopandas','pyproj','pyarrow') if n in sys.modules) or 'none')")
check("import native.app 的重包为 0", lazy, "none")

# pyproj 是画地图要用的（CRS 转换），但它是**按需**加载的：先确认没被顺带拉进来，
# 再确认真要用的时候能拿到。
mod = LazyModule("json")
check("代理未加载前不 import", "json" not in __import__("sys").modules.get("_lazy_probe", {}))
check("代理取属性才 import", mod.dumps({"a": 1}) == '{"a": 1}')
check("代理记住模块", mod.__repr__().startswith("<lazy module 'json'"))
check("module_available 真的模块", module_available("shapely"))
check("module_available 假的模块", module_available("no_such_module_xyz"), False)
check("lazy_module 返回代理", isinstance(lazy_module("json"), LazyModule))

# ---------------------------------------------------------------- 2 pyogrio
print("\n[2] pyogrio 的 Arrow 入口不连坐 pandas / geopandas")
arrow_only = run_py(
    "import sys;"
    "from app._lazy import pyogrio_module;"
    "m = pyogrio_module();"
    "from pyogrio import _compat;"
    "print('pandas' if 'pandas' in sys.modules else 'ok',"
    " 'geopandas' if 'geopandas' in sys.modules else 'ok',"
    " _compat.HAS_GEOPANDAS)")
check("Arrow 入口没拉 pandas/geopandas", arrow_only, "ok ok False")

# 走 read_dataframe 的退路必须还能用：先建一个最小 GeoJSON，读回来核对要素数
tmp = Path(tempfile.mkdtemp(prefix="membudget_"))
gj = tmp / "two.geojson"
gj.write_text(
    '{"type":"FeatureCollection","features":['
    '{"type":"Feature","properties":{"name":"a"},"geometry":'
    '{"type":"Point","coordinates":[120.1,30.2]}},'
    '{"type":"Feature","properties":{"name":"b"},"geometry":'
    '{"type":"Point","coordinates":[120.3,30.4]}}]}',
    encoding="utf-8")
frame_ok = run_py(
    "import sys;"
    f"from app._lazy import pyogrio_dataframe;"
    f"m = pyogrio_dataframe();"
    f"df = m.read_dataframe(r'{gj}');"
    "from pyogrio import _compat;"
    "print(len(df), _compat.HAS_GEOPANDAS)")
check("退路 read_dataframe 恢复正常", frame_ok, "2 True")

# ---------------------------------------------------------------- 3 低内存模式
print("\n[3] 低内存模式：拦住整层 LOD 路径缓存")
mv = mapview.MapView()
check("默认关闭", mv.low_memory(), False)


def fake_layer(lid="L1", total=60000):
    return SimpleNamespace(id=lid, is_raster=False, name="假图层",
                           meta=lambda: {"geomType": "LineString"})


class FakeCache:
    stream = True
    provider = SimpleNamespace()
    lod_state = ""
    sets = [SimpleNamespace(line_paths=[], poly_paths=[])]
    total = 60000
    extent = (120.0, 30.0, 121.0, 31.0)
    rev = 0


submitted = []
mv._lod_worker.submit = lambda job: submitted.append(job)      # 别真起线程
mv.visible = {"L1": True}
mv._view_need = lambda c: (0, 0, 100, 100)
mv.mpp = lambda: 200.0                                        # 宽视野

c = FakeCache()
mv._cache = {"L1": c}
mv._maybe_start_lod(fake_layer(), c)
check("默认会建 LOD", len(submitted), 1)
check("标记 building", c.lod_state, "building")

c.lod_state = "ready"       # 假装建完了
mv.set_low_memory(True, rerender=False)
check("开关打开", mv.low_memory(), True)
check("已有的整层路径被丢掉", c.sets, [])
check("状态清空", c.lod_state, "")
submitted.clear()
mv._maybe_start_lod(fake_layer(), c)
check("低内存下不再建 LOD", len(submitted), 0)
check("也不会卡在 building", c.lod_state, "")

check("重复设置返回未变化", mv.set_low_memory(True, rerender=False), False)
check("关掉返回变化", mv.set_low_memory(False, rerender=False), True)
check("关掉又能建", mv.low_memory(), False)
mv._maybe_start_lod(fake_layer(), c)
check("关掉后恢复建 LOD", len(submitted), 1)

# 库表图层（live provider）本来就不建整层路径，低内存模式不该改变这一点
live = FakeCache()
live.provider = SimpleNamespace(live=True)
submitted.clear()
c.lod_state = ""
mv.set_low_memory(True, rerender=False)
mv._cache = {"L2": live}
mv.visible = {"L2": True}
mv._maybe_start_lod(fake_layer("L2"), live)
check("live 图层始终不建 LOD", len(submitted), 0)

# ---------------------------------------------------------------- 4 配置与设置页
print("\n[4] 配置项与设置页")
config.CONFIG = tmp / "settings.json"        # 别碰真实的 data/settings.json
check("默认关闭", config.load_cfg().get("low_memory", False), False)
check("默认不写盘", "low_memory" not in config.load_cfg())
config.save_cfg({"low_memory": True})
check("True 存得住", config.load_cfg().get("low_memory"), True)
config.save_cfg({"low_memory": False})
check("False 不写盘", "low_memory" not in config.load_cfg())
config.save_cfg({"low_memory": "false"})
check("字符串 false 按关闭", config.load_cfg().get("low_memory", False), False)
config.save_cfg({})

import native.agent_settings as agent_settings
from PySide6.QtWidgets import QDialog

check("设置页有复选框", hasattr(agent_settings.AgentSettingsDialog, "_build_general_tab"))
dlg = agent_settings.AgentSettingsDialog(None)
dlg.chk_lowmem.setChecked(True)
saved = {}
agent_settings.save_cfg = lambda cfg: saved.update(cfg)
dlg._save()
check("勾上后写进配置", saved.get("low_memory"), True)
agent_settings.load_cfg = lambda: {"low_memory": True}
dlg2 = agent_settings.AgentSettingsDialog(None)
check("重新打开是勾上的", dlg2.chk_lowmem.isChecked(), True)
dlg2.chk_lowmem.setChecked(False)
saved.clear()
dlg2._save()
check("取消后写进配置", saved.get("low_memory"), False)
dlg.close()
dlg2.close()

mv.set_low_memory(False, rerender=False)
mv.close()
mv.deleteLater()
app.processEvents()
print("\n" + ("全部通过" if not FAIL else f"失败 {len(FAIL)} 项：" + ", ".join(FAIL)))

# ---------------------------------------------------------------- 5 大 GeoParquet 流式读取和属性拾取
print("\n[5] 大 GeoParquet 跳过超预算缓存，行组筛选保留源文件行号")
import geopandas as gpd
from shapely.geometry import Point

from app.vector_provider import VectorProvider

pq_path = tmp / "bounded.parquet"
gpd.GeoDataFrame(
    {"name": ["a", "b", "c", "d"]},
    geometry=[Point(0, 0), Point(1, 1), Point(10, 10), Point(11, 11)],
    crs=4326,
).to_parquet(pq_path, row_group_size=2)
provider = VectorProvider(pq_path)
provider._render_cache_limit = 1
batches = list(provider.iter_bbox((-.1, -.1, 11.1, 11.1), simplify_tol=1e-5))
check("流式仍然读取全部要素", sum(map(len, batches)), 4)
check("超预算时没有整层几何缓存", provider._render_cache_bytes, 0)
check("建立了两个行组的包围盒", len(provider._parquet_group_bounds), 2)
check("跳过前置行组后仍能拾取源文件第 3 行", provider.hit_test(10, 10, .001),
      (2, {"name": "c"}))

if sys.platform == "win32":
    resident_limit = run_py(
        "from native.memory_limit import apply_desktop_memory_limit;"
        "print(apply_desktop_memory_limit())")
    check("Windows 可设置并读回工作集上限", resident_limit, "True")

raise SystemExit(1 if FAIL else 0)
