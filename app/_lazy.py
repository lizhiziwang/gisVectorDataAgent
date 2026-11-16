"""延迟导入的重包（pandas / geopandas / pyproj）。

为什么要它：这些库光 `import` 就要 60~80 MB 常驻，而启动界面/画地图根本用不到
（画地图只用到 numpy / pyarrow / shapely / pyogrio）。改成第一次真正用到某个属性
时才 import，空闲内存立刻降下来；用到时行为完全不变。

用法（模块级一行）：

    from ._lazy import lazy_module
    pd = lazy_module("pandas")

之后 `pd.DataFrame(...)`、`isinstance(x, pd.DataFrame)`、`pd.read_csv(...)` 都照旧
（`__getattr__` 里做真正的 import，只发生一次）。
"""
from __future__ import annotations

import importlib
import importlib.util


class LazyModule:
    """模块代理：第一次取属性时才 import 真模块。"""

    __slots__ = ("_name", "_mod")

    def __init__(self, name: str) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_mod", None)

    def _load(self):
        mod = object.__getattribute__(self, "_mod")
        if mod is None:
            mod = importlib.import_module(object.__getattribute__(self, "_name"))
            object.__setattr__(self, "_mod", mod)
            if object.__getattribute__(self, "_name") in ("geopandas", "pandas"):
                # pyogrio 在导入时被我们骗过「没装 geopandas」，现在真装上了，
                # 不补开关的话 geopandas.read_file → pyogrio.read_dataframe 会报
                # 「geopandas is required」。
                _restore_pyogrio_flags()
        return mod

    def __getattr__(self, attr: str):
        return getattr(self._load(), attr)

    def __setattr__(self, key: str, value) -> None:
        setattr(self._load(), key, value)

    def __repr__(self) -> str:            # 调试时看得懂就行，不触发 import
        return f"<lazy module {object.__getattribute__(self, '_name')!r}>"

    def __bool__(self) -> bool:
        return True


def lazy_module(name: str) -> LazyModule:
    """返回一个延迟导入的模块代理。"""
    return LazyModule(name)


def module_available(name: str) -> bool:
    """装没装（不 import 真模块，只看能不能找到）。"""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


_pyogrio = None


def pyogrio_module():
    """导入 pyogrio，但**不让它顺手把 pandas / geopandas 拉进来**。

    `pyogrio/_compat.py` 在模块级用 try/except 探测 pyarrow / pyproj / shapely /
    geopandas / pandas —— 只要装了就会真的 import。光 pandas 就是 60 MB 常驻，
    而画地图只用它的 arrow API（`open_arrow` / `read_info` / `list_layers`），
    根本不碰 GeoDataFrame。

    做法：导入期间把 `pandas` / `geopandas` 暂时设成 `sys.modules[name] = None`
    （`import` 会抛 ImportError，被 pyogrio 的 try/except 吃掉，它就把这两个当
    「没装」），导完立刻还原。真要用 `read_dataframe()` 时走
    `pyogrio_dataframe()`，那里会把 `_compat` 的开关补回去。
    """
    global _pyogrio
    if _pyogrio is not None:
        return _pyogrio
    import sys

    blocked = []
    for name in ("pandas", "geopandas"):
        if name not in sys.modules:
            sys.modules[name] = None
            blocked.append(name)
    try:
        import pyogrio as mod
    finally:
        for name in blocked:
            sys.modules.pop(name, None)
    _pyogrio = mod
    return mod


def _restore_pyogrio_flags() -> None:
    """pyogrio 以为「没装 geopandas」，现在真装上了：把它的开关补回去。

    只在 pyogrio 已经导入、且 geopandas / pandas 都真的在 sys.modules 里时动手
    （这里**不能**自己 import geopandas —— 会被从代理的 `_load` 里递归调回来）。
    """
    if _pyogrio is None:
        return
    try:
        from pyogrio import _compat
    except Exception:                      # noqa: BLE001
        return
    if _compat.HAS_GEOPANDAS:
        return
    import sys

    gpd_mod = sys.modules.get("geopandas")
    pd_mod = sys.modules.get("pandas")
    if gpd_mod is None or pd_mod is None:
        return
    _apply_pyogrio_flags(gpd_mod, pd_mod)


def _apply_pyogrio_flags(gpd_mod, pd_mod) -> None:
    from packaging.version import Version
    from pyogrio import _compat

    try:
        from pyogrio import geopandas as pg_geopandas
    except Exception:                      # noqa: BLE001
        pg_geopandas = None
    flags = {
        "HAS_GEOPANDAS": True,
        "PANDAS_GE_15": Version(pd_mod.__version__) >= Version("1.5.0"),
        "PANDAS_GE_20": Version(pd_mod.__version__) >= Version("2.0.0"),
        "PANDAS_GE_22": Version(pd_mod.__version__) >= Version("2.2.0"),
        "PANDAS_GE_23": Version(pd_mod.__version__) >= Version("2.3.0"),
        "PANDAS_GE_30": Version(pd_mod.__version__) >= Version("3.0.0dev"),
    }
    _compat.geopandas = gpd_mod
    _compat.pandas = pd_mod
    for name, value in flags.items():
        if hasattr(_compat, name):
            setattr(_compat, name, value)
        if pg_geopandas is not None and hasattr(pg_geopandas, name):
            setattr(pg_geopandas, name, value)


def pyogrio_dataframe():
    """返回 pyogrio，并保证 `read_dataframe()` / `write_dataframe()` 能用。

    这两个函数在 `pyogrio.geopandas` 里判断 `_compat.HAS_GEOPANDAS` 等开关；
    开关既是 `_compat` 的模块级布尔量，也在 `pyogrio.geopandas` 里 `from ...
    import` 成了自己的全局名，所以两边都要补回去。
    """
    mod = pyogrio_module()
    import sys

    if "geopandas" not in sys.modules:
        import geopandas  # noqa: F401
    if "pandas" not in sys.modules:
        import pandas  # noqa: F401
    _restore_pyogrio_flags()
    return mod

