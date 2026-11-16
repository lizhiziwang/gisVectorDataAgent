"""内存基线：空载 / 示例数据 / 单图层 / 多图层。

用法（工作目录 = 仓库根）：

    .venv\\Scripts\\python.exe tools\\profile_memory.py all
    .venv\\Scripts\\python.exe tools\\profile_memory.py roads --no-lod

先量工作集（任务管理器里那一列），再量 Private（提交大小）。
读数取两次中的较小值：刚画完的那一瞬间后台线程（LOD / 标注锚点 / 瓦片）
可能还在跑，等 2 秒再读一次，两次取小的更接近稳定态。
"""
from __future__ import annotations

import argparse
import gc
import os
import sys
import time
from ctypes import (POINTER, Structure, byref, c_size_t, c_ulong, c_void_p,
                    sizeof, windll)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SAMPLES_DIR = os.path.join(ROOT, "data", "uploads", "2415b1ef", "x_zhejiang-lat")
OSM = ["gis_osm_landuse_a_free_1.shp", "gis_osm_buildings_a_free_1.shp",
       "gis_osm_water_a_free_1.shp", "gis_osm_roads_free_1.shp"]


class _PMC(Structure):
    _fields_ = [("cb", c_ulong), ("PageFaultCount", c_ulong),
                ("PeakWorkingSetSize", c_size_t), ("WorkingSetSize", c_size_t),
                ("q1", c_size_t), ("q2", c_size_t), ("q3", c_size_t), ("q4", c_size_t),
                ("PagefileUsage", c_size_t), ("PeakPagefileUsage", c_size_t),
                ("PrivateUsage", c_size_t)]


_proc = windll.psapi.GetProcessMemoryInfo
_proc.argtypes = [c_void_p, POINTER(_PMC), c_ulong]


def mem_mb() -> tuple[float, float, float]:
    """(工作集, 私有提交, 峰值工作集)，单位 MB。"""
    c = _PMC()
    c.cb = sizeof(c)
    _proc(windll.kernel32.GetCurrentProcess(), byref(c), sizeof(c))
    return (c.WorkingSetSize / 1048576.0, c.PrivateUsage / 1048576.0,
            c.PeakWorkingSetSize / 1048576.0)


def _settle(mv, app, seconds: float = 120.0, quiet: float = 1.5) -> None:
    deadline = time.perf_counter() + seconds
    since = None
    while time.perf_counter() < deadline:
        app.processEvents()
        busy = mv._has_pending() or getattr(mv, "_vec_busy", False)
        if not busy and mv._frame is not None:
            since = since or time.perf_counter()
            if time.perf_counter() - since > quiet:
                return
        else:
            since = None
        time.sleep(0.01)


def _stable(mv, app) -> float:
    """等后台安静下来再读，取两次较小的工作集。"""
    _settle(mv, app)
    gc.collect()
    first = mem_mb()[0]
    time.sleep(2.0)
    app.processEvents()
    gc.collect()
    return min(first, mem_mb()[0])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="内存基线")
    ap.add_argument("case", nargs="?", default="all",
                    choices=["idle", "samples", "water", "roads", "two", "all"])
    ap.add_argument("--no-lod", action="store_true", help="不建整层 LOD 路径缓存（低内存）")
    ap.add_argument("--no-show", action="store_true", help="不显示窗口（更接近 offscreen）")
    args = ap.parse_args(argv)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("GIS_AGENT_PERSIST", "0")

    from PySide6.QtWidgets import QApplication

    from native.app import MainWindow

    if args.no_lod:
        # 走真实开关（不 mock），顺便验证低内存模式真能把整层路径关掉
        pass

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1400, 880)
    win.show()
    app.processEvents()
    mv = win.map
    if args.no_lod:
        mv.set_low_memory(True, rerender=False)
        print(f"低内存模式: {mv.low_memory()}")

    base = _stable(mv, app)
    print(f"空载（窗口已建）: 工作集 {base:.1f} MB")

    if args.case != "idle":
        if args.case == "samples":
            win.load_samples()
        else:
            pick = {"water": [OSM[2]], "roads": [OSM[3]],
                    "two": [OSM[0], OSM[3]], "all": OSM}[args.case]
            win.load_paths([os.path.join(SAMPLES_DIR, f) for f in pick])
        _settle(mv, app)
        total = _stable(mv, app)
        ws, priv, peak = mem_mb()
        print(f"载入 {args.case}: 工作集 {total:.1f} MB"
              f"（私有 {priv:.1f} MB，峰值 {peak:.1f} MB，"
              f"比空载 +{total - base:.1f}）")
        for lid, c in mv._cache.items():
            verts = sum(q.elementCount() for s in getattr(c, "sets", [])
                        for q in getattr(s, "line_paths", ())
                        + getattr(s, "poly_paths", ()))
            print(f"  图层 {getattr(c, 'name', lid)[:26]:28s} sets={len(getattr(c, 'sets', []))}"
                  f" 顶点={verts}")
        print(f"  图缓存 _img_cache={len(mv._img_cache)} _layer_imgs={len(mv._layer_imgs)}")
    win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
