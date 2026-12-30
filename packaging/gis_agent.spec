# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：GIS 矢量数据 Agent（Windows x64，onedir）。

为什么用 onedir + `contents_directory='.'`
------------------------------------------
程序里所有模块都用 `Path(__file__).resolve().parent.parent` 找仓库根（app/config.py、
app/storage.py …），再拼 `data/`、`samples/`、`skills/`、`vendor/`。把支持文件放在 exe
同级目录（而不是 PyInstaller 6 默认的 `_internal/`）时，`sys._MEIPASS` 就是程序目录，
`__file__` 解析出来的 ROOT 正好等于程序目录 —— 与源码目录完全一致，不需要改任何业务代码。

构建：
    set PYTHONPATH=<本机 pyinstaller 包目录>
    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean packaging\\gis_agent.spec

产物：dist\\GisAgent\\（整个目录即绿色版），再由 packaging\\installer.iss 打成安装包。
"""
import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent          # 仓库根目录
SITE = ROOT / ".venv" / "Lib" / "site-packages"  # 构建所用的虚拟环境

# ---------------------------------------------------------------- 随包数据
datas = [
    # 地名库（place_lookup 必需，43 440 条行政区划）
    (str(ROOT / "data" / ".inner-data" / "china_regions.db"), "data/.inner-data"),
    # 自定义算子（“新建工具”生成的 JSON + 源码，应用启动时从 data\operators 装回运行时）
    (str(ROOT / "data" / "operators"), "data/operators"),
    # 演示数据：4 个 GeoJSON + 栅格样例
    (str(ROOT / "samples"), "samples"),
    # 技能库（Markdown，Agent 技能页读取）
    (str(ROOT / "skills"), "skills"),
    # sqlite-vec：knowledge.py 运行时把 vendor/ 加进 sys.path 后 import
    (str(ROOT / "vendor" / "sqlite_vec"), "vendor/sqlite_vec"),
]

# 两个 wheel 把 GDAL / PROJ 的运行时数据放在包内，PyInstaller 没有对应的 hook，
# 必须按原来的“包内相对路径”补进去（rasterio/env.py 就是按 __file__ 找这些目录的）。
for pkg in ("rasterio", "pyogrio"):
    for sub in ("gdal_data", "proj_data"):
        src = SITE / pkg / sub
        if src.is_dir():
            datas.append((str(src), f"{pkg}/{sub}"))

# delvewheel 打包的 DLL 目录：包的 __init__.py 用 add_dll_directory 按
# `<包目录>/../<包名>.libs` 查找，所以必须保持这个相对位置。
for libs in ("rasterio.libs", "pyogrio.libs"):
    src = SITE / libs
    if src.is_dir():
        datas.append((str(src), libs))

# ---------------------------------------------------------------- 可选依赖 / 懒加载子模块
# rasterio / pyogrio 的 Cython 扩展里还有 `import pyogrio._geometry`、`import rasterio.serde`
# 这类只在 .pyd 内部出现的导入，PyInstaller 静态分析看不到，必须显式收全；
# 否则冻结后第一次读文件才报 No module named ...。geopandas / pyproj / shapely 同理，
# 它们的子模块也常由 C 扩展或 importlib 动态导入。
from PyInstaller.utils.hooks import collect_submodules  # noqa: E402

# 仓库里 vendor/ 是运行时/可选库的落点；Analysis 需要能看到它（pyopenfilegdb
# 在开发机上是 editable 安装，PyInstaller 不认 PEP 660 的 finder，必须靠这里）。
VENDOR = ROOT / "vendor"
sys.path.insert(0, str(VENDOR))

hiddenimports = ["PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets"]
for pkg in ("rasterio", "pyproj", "shapely", "geopandas", "pyogrio"):
    hiddenimports += [m for m in collect_submodules(pkg) if ".tests" not in m and ".testing" not in m]

# FileGDB：app/gdb.py 里 `from pyopenfilegdb import OpenFileGDB` 是延迟导入，
# 纯 Python 包 + 一个可选的 C 加速模块（_gdbaccel.*.pyd）。
if (VENDOR / "pyopenfilegdb" / "__init__.py").is_file():
    hiddenimports += [m for m in collect_submodules("pyopenfilegdb") if ".tests" not in m]

for mod in ("psycopg2",):
    try:
        __import__(mod)
        hiddenimports.append(mod)
    except Exception:
        pass

# 显式带上 C 加速器（它是在 try/except 里导入的可选扩展，防止被模块图判成可忽略而漏收）
binaries = []
_gdb_pyd = VENDOR / "pyopenfilegdb" / "_gdbaccel.cp313-win_amd64.pyd"
if _gdb_pyd.is_file():
    binaries.append((str(_gdb_pyd), "pyopenfilegdb"))

# ---------------------------------------------------------------- 排除项
# 界面只用 QtCore / QtGui / QtWidgets / QtOpenGL（自绘地图），
# README 明确“没有 WebView / 浏览器内核”，把 WebEngine 与其它用不到的 Qt 模块排掉，
# 单 QtWebEngineCore.dll 就有 194 MB。
excludes = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtNetworkAuth",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuick3D", "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2", "PySide6.QtGraphs", "PySide6.QtGraphsWidgets",
    "PySide6.Qt3DAnimation", "PySide6.Qt3DCore", "PySide6.Qt3DExtras", "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtSpatialAudio",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtDesigner", "PySide6.QtUiTools",
    "PySide6.QtTest", "PySide6.QtSql", "PySide6.QtHelp", "PySide6.QtBluetooth",
    "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtSerialPort", "PySide6.QtSerialBus", "PySide6.QtSensors",
    "PySide6.QtScxml", "PySide6.QtStateMachine", "PySide6.QtRemoteObjects",
    "PySide6.QtTextToSpeech", "PySide6.QtHttpServer", "PySide6.QtAxContainer",
    "PySide6.QtDBus", "PySide6.QtConcurrent",
    # 装了但项目没用的东西
    "tkinter", "dearpygui", "matplotlib", "IPython", "pytest", "pydoc_data",
]

a = Analysis(
    [str(ROOT / "native_app.py")],
    pathex=[str(ROOT), str(VENDOR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GisAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "native" / "assets" / "icon.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
    # 注意：contents_directory 必须传给 EXE（COLLECT 会从 EXE 继承）。
    # "." = 不用 PyInstaller 6 默认的 _internal/，exe 与数据同级，
    # 这样 __file__ 解析出的 ROOT 正好是程序目录，data/samples/skills/vendor 的相对路径与源码一致。
    contents_directory=".",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GisAgent",
)
