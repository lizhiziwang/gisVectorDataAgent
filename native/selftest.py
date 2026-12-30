"""打包自检：确认冻结（PyInstaller）环境里地理依赖、随包数据和 Qt 都真的能用。

为什么需要它
------------
桌面入口刻意懒加载 geopandas / pyogrio / rasterio（见 README 的内存一节），
所以「窗口能打开」并不证明这些库在冻结环境里没坏 —— 缺一个 GDAL 数据目录、
缺一个 delvewheel DLL，只有真正读一次文件才会暴露。

用法：
    GisAgent.exe --selftest         # 结果写 data/selftest.log，退出码 0 成功 / 1 失败

窗口版 exe 没有控制台，所以结果必须落文件；打包脚本会把日志读出来。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
import traceback
from pathlib import Path


def run() -> int:
    root = Path(__file__).resolve().parent.parent
    # 正常情况下写 data/selftest.log；受限环境（只读工作区 / 安装目录不可写）退到程序目录。
    log_path = root / "data" / "selftest.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch()
    except OSError:
        log_path = root / "selftest.log"
        log_path.touch()

    lines: list[str] = []
    failed: list[str] = []

    def check(name: str, fn) -> None:
        started = time.perf_counter()
        try:
            detail = fn()
            cost = (time.perf_counter() - started) * 1000
            lines.append(f"[ok]   {name:<22} {cost:7.1f} ms  {detail}")
        except Exception as exc:  # noqa: BLE001  自检要把所有失败都记下来，不能中断
            failed.append(name)
            lines.append(f"[FAIL] {name:<22} {exc!r}")
            lines.append(traceback.format_exc())

    def paths() -> str:
        misses = [
            str(p) for p in (
                root / "samples" / "地块.geojson",
                root / "data" / ".inner-data" / "china_regions.db",
                root / "vendor" / "sqlite_vec" / "vec0.dll",
                root / "skills" / "README.md",
            ) if not p.exists()
        ]
        if misses:
            raise FileNotFoundError("缺少随包文件：" + ", ".join(misses))
        return f"ROOT={root}"

    def qt() -> str:
        import PySide6
        from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401  导入即加载 Qt DLL

        return f"PySide6 {PySide6.__version__} / Qt {QtCore.qVersion()}"

    def vector() -> str:
        import geopandas as gpd

        gdf = gpd.read_file(root / "samples" / "地块.geojson")
        if gdf.empty:
            raise ValueError("样例图层为空")
        return f"{len(gdf)} 要素 / CRS={gdf.crs}"

    def geo_ops() -> str:
        import geopandas as gpd

        gdf = gpd.read_file(root / "samples" / "地块.geojson")
        # to_crs 走 pyproj，buffer 走 shapely —— 两个 DLL 栈都会真正执行
        metric = gdf.to_crs(3857)
        area = float(metric.buffer(50).area.sum())
        if not area > 0:
            raise ValueError("缓冲区面积异常")
        return f"buffer(50m) 面积合计 {area:,.0f} m²"

    def arrow() -> str:
        import pyarrow as pa

        return f"pyarrow {pa.__version__} / {pa.array([1, 2, 3]).sum()!r}"

    def raster() -> str:
        import numpy as np
        import rasterio

        with rasterio.open(root / "samples" / "raster" / "dem.tif") as ds:
            win = rasterio.windows.Window(0, 0, min(64, ds.width), min(64, ds.height))
            data = ds.read(1, window=win)
            if data.shape != (min(64, ds.height), min(64, ds.width)):
                raise ValueError(f"窗口尺寸异常 {data.shape}")
            return f"{ds.width}x{ds.height} {ds.count} 波段，窗口均值 {float(np.mean(data)):.2f}"

    def places() -> str:
        from app import place_lookup

        if not place_lookup.available():
            raise FileNotFoundError(place_lookup.missing_note())
        cands = place_lookup.search("新安县")
        if not cands:
            raise LookupError("地名库里查不到「新安县」")
        first = cands[0]
        return f"{first.label()} / {len(cands)} 条候选"

    def vec() -> str:
        vendor = root / "vendor"
        if str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        import sqlite_vec

        con = sqlite3.connect(":memory:")
        try:
            con.enable_load_extension(True)
            sqlite_vec.load(con)
        finally:
            con.close()
        return f"sqlite-vec {getattr(sqlite_vec, '__version__', '?')}"

    def filegdb() -> str:
        import pyopenfilegdb

        ver = getattr(pyopenfilegdb, "__version__", "?")
        accel = getattr(pyopenfilegdb, "HAS_ACCEL", "?")
        probe = (os.environ.get("GIS_AGENT_SELFTEST_GDB") or "").strip()
        if not probe or not Path(probe).is_dir():
            return f"pyopenfilegdb {ver} accel={accel}（未设 GIS_AGENT_SELFTEST_GDB，仅验证导入）"
        # 走应用真正的导入路径（含 GeoDataFrame 转换），而不是只调库
        from app.gdb import read_gdb_layers

        layers = read_gdb_layers(probe)
        rows = sum(len(gdf) for _, gdf in layers)
        return f"pyopenfilegdb {ver} accel={accel}; {Path(probe).name}: {len(layers)} 图层 / {rows} 行"

    check("paths", paths)
    check("qt", qt)
    check("vector (pyogrio/GDAL)", vector)
    check("geo ops (shapely/pyproj)", geo_ops)
    check("arrow", arrow)
    check("raster (rasterio/GDAL)", raster)
    check("filegdb (pyopenfilegdb)", filegdb)
    check("place lookup (sqlite)", places)
    check("sqlite-vec", vec)

    header = [
        f"GIS 矢量数据 Agent 自检  {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"python {sys.version.split()[0]}  frozen={getattr(sys, 'frozen', False)}  exe={sys.executable}",
        "",
    ]
    tail = ["", f"结果：{len(lines) - len(failed)} 通过 / {len(failed)} 失败"]
    if failed:
        tail.append("失败项：" + ", ".join(failed))
    report = "\n".join(header + lines + tail) + "\n"
    log_path.write_text(report, "utf-8")
    try:
        sys.stdout.write(report)
    except Exception:  # noqa: BLE001  窗口版没有 stdout
        pass
    return 0 if not failed else 1
