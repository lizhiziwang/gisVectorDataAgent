"""地名查询：本地行政区划库 `data/.inner-data/china_regions.db`。

库的结构（schema_version 2）
---------------------------
`regions` 五级行政区划，一行一个地名：

    uid / adcode / name / level / parent_uid / parent_adcode / citycode / center / lng / lat

    level = country(1) / province(34) / city(390) / district(3213) / street(39802)
    共 43440 行；street 的 uid 形如 `410323:城关镇`

`v_region` / `v_region5` 是两个现成的视图，把省/市/区县串好了，可以直接用来
展示「河南省 洛阳市 新安县」这种全称。

两个必须说清楚的点
------------------
1. **坐标是 GCJ-02（火星坐标）**，库来自高德 district API（`meta.source =
   amap-district-api`）。直接当 WGS84 用会整体偏 300~700 米（中国境内非线性），
   所以这里默认换算成 WGS84 再入库；要和高德/腾讯底图对齐时用 `datum="gcj02"`。
2. **同名地名很多**（「城关镇」81 条、「朝阳区」2 条），所以「查到多条」是常态。
   本模块不猜：候选多于一条时通过 `ask_choice()` 交给界面弹窗选，没装钩子
   （测试 / 无界面）就把候选原样写进错误信息，让调用方指定 adcode。

钩子按线程存放（`threading.local`）：Agent 在后台线程跑，退出前装自己的钩子，
主线程的界面调用互不干扰。
"""
from __future__ import annotations

import math
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 行政区划库的位置（可用环境变量覆盖，测试里指向临时库）。
DEFAULT_DB = ROOT / "data" / ".inner-data" / "china_regions.db"

LEVEL_CN = {
    "country": "国家",
    "province": "省级",
    "city": "市级",
    "district": "区县级",
    "street": "乡镇街道",
}

#: 同一句里最多列多少个候选给用户（再多就让他用 adcode / 加层级过滤）。
MAX_OPTIONS = 40


def db_path() -> Path:
    import os
    raw = os.environ.get("GIS_AGENT_REGIONS_DB")
    return Path(raw).expanduser() if raw else DEFAULT_DB


def available() -> bool:
    try:
        return db_path().is_file()
    except OSError:
        return False


def missing_note() -> str:
    return (f"没找到地名库 {db_path()}。\n"
            "它是内置数据（data/.inner-data/china_regions.db），"
            "文件缺失或路径被改动后请放回原位；也可以用环境变量 "
            "GIS_AGENT_REGIONS_DB 指向别的库。")


# --------------------------------------------------------------------------- 候选
@dataclass
class Candidate:
    uid: str
    adcode: str
    name: str
    level: str
    lng: float
    lat: float
    province: str = ""
    city: str = ""
    county: str = ""
    street: str = ""

    @property
    def level_cn(self) -> str:
        return LEVEL_CN.get(self.level, self.level or "")

    def hierarchy(self) -> str:
        """「河南省 洛阳市 新安县」——同名地名全靠它区分。"""
        if self.level in ("country", "province"):
            return self.name
        parts: list[str] = []
        for v in (self.province, self.city, self.county,
                  self.street or self.name):
            if v and v not in parts:
                parts.append(v)
        return " ".join(parts) or self.name

    def label(self) -> str:
        """给弹窗/报错看的一行：全称 + 代码 + 层级。"""
        tail = f"（{self.adcode} · {self.level_cn}）"
        return f"{self.hierarchy()}{tail}"

    def as_dict(self) -> dict:
        return {"uid": self.uid, "adcode": self.adcode, "name": self.name,
                "level": self.level, "level_cn": self.level_cn,
                "province": self.province, "city": self.city,
                "county": self.county, "street": self.street,
                "lng": self.lng, "lat": self.lat, "label": self.label()}


# --------------------------------------------------------------------------- 读库
_LOCK = threading.Lock()
_CACHE: dict[str, object] = {"key": None, "rows": None}


def _connect() -> sqlite3.Connection:
    path = db_path()
    # 只读打开：data/ 下的库不该被这个算子改动，immutable 还能避开 -wal 落盘
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1",
                           uri=True, timeout=3.0)


def _load_rows() -> dict[str, dict]:
    """把 regions 读进内存（4.3 万行，一次约 10 MB），按文件 mtime 缓存。"""
    path = db_path()
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        key = None
    with _LOCK:
        if key is not None and _CACHE.get("key") == key and _CACHE.get("rows"):
            return _CACHE["rows"]  # type: ignore[return-value]
        rows: dict[str, dict] = {}
        with _connect() as conn:
            cur = conn.execute("select uid, adcode, name, level, parent_uid, "
                               "lng, lat from regions")
            for uid, adcode, name, level, parent_uid, lng, lat in cur:
                rows[str(uid)] = {"adcode": str(adcode or ""), "name": name or "",
                                  "level": level or "", "parent": parent_uid,
                                  "lng": lng, "lat": lat}
        _CACHE.update({"key": key, "rows": rows})
        return rows


def _ancestors(rows: dict[str, dict], row: dict) -> tuple[str, str, str]:
    """往上找省/市/区县（最多 4 层，街道 → 区县 → 市 → 省）。"""
    province = city = county = ""
    seen: set[str] = set()
    cur = rows.get(str(row.get("parent") or ""))
    while cur is not None and cur["level"] and len(seen) < 5:
        lvl = cur["level"]
        if lvl == "province":
            province = cur["name"]
        elif lvl == "city":
            city = cur["name"]
        elif lvl == "district":
            county = cur["name"]
        parent = cur.get("parent")
        if not parent or parent in seen:
            break
        seen.add(str(parent))
        cur = rows.get(str(parent))
    return province, city, county


def _to_candidate(uid: str, rows: dict[str, dict], row: dict) -> Candidate:
    province, city, county = _ancestors(rows, row)
    lvl = str(row.get("level") or "")
    name = str(row.get("name") or "")
    return Candidate(
        uid=str(uid or row.get("adcode") or ""),
        adcode=str(row.get("adcode") or ""),
        name=name, level=lvl,
        lng=float(row.get("lng") or 0.0), lat=float(row.get("lat") or 0.0),
        province=province, city=city,
        county=county if lvl == "street" else (name if lvl == "district" else ""),
        street=name if lvl == "street" else "",
    )


# --------------------------------------------------------------------------- 查询
_SUFFIXES = ("特别行政区", "自治区", "自治州", "自治县", "地区", "街道",
             "省", "市", "区", "县", "镇", "乡", "旗")


def clean_name(name: str) -> str:
    """去掉首尾空白和引号/书名号；不动地名本身（「新安县」不清成「新安」）。"""
    t = str(name or "").strip()
    for ch in "「」『』“”\"'‘’《》 ":
        t = t.replace(ch, "")
    return t.strip()


def variants(name: str) -> list[str]:
    """精确匹配失败时的退路：先试试去掉行政后缀的写法。"""
    base = clean_name(name)
    out = [base]
    for suf in _SUFFIXES:
        if base.endswith(suf) and len(base) > len(suf) + 1:
            trimmed = base[: -len(suf)]
            if trimmed not in out:
                out.append(trimmed)
    return out


def search(name: str, level: str | None = None, adcode: str | None = None,
           limit: int | None = None) -> list[Candidate]:
    """按地名找候选（limit=None 返回全部，调用方自己截）。

    匹配顺序：精确 → 去行政后缀 → 以它开头 → 包含。只要某一档有结果就停，
    不会把「新安县」和「新安县某某村」混在一起。
    """
    if not available():
        raise FileNotFoundError(missing_note())
    rows = _load_rows()
    want_level = str(level or "").strip().lower()
    want_code = str(adcode or "").strip()

    def keep(uid: str, row: dict) -> bool:
        if want_level and row["level"] != want_level:
            return False
        if want_code and not (str(row["adcode"]).startswith(want_code)
                              or str(uid).startswith(want_code)):
            return False
        return True

    def collect(match) -> list[Candidate]:
        out = []
        for uid, row in rows.items():
            if keep(uid, row) and match(str(row["name"])):
                out.append(_to_candidate(uid, rows, row))
        out.sort(key=lambda c: (_level_rank(c.level), c.adcode))
        return out[:limit] if limit else out

    for probe in variants(name):
        found = collect(lambda n, p=probe: n == p)
        if found:
            return found
    for probe in variants(name):
        if len(probe) >= 2:
            found = collect(lambda n, p=probe: n.startswith(p))
            if found:
                return found
    base = clean_name(name)
    if len(base) >= 2:
        return collect(lambda n: base in n)
    return []


def _level_rank(level: str) -> int:
    return {"country": 0, "province": 1, "city": 2, "district": 3, "street": 4}.get(
        level, 9)


def describe(cands: list[Candidate]) -> str:
    """候选列表 → 多行文本（报错、弹窗副标题都用它）。"""
    return "\n".join(f"· {c.label()}" for c in cands)


# --------------------------------------------------------------------------- 弹窗钩子
_STATE = threading.local()


def set_choice_hook(hook) -> None:
    """给当前线程装一个 `hook(question, options) -> index|None`。"""
    _STATE.hook = hook


def clear_choice_hook() -> None:
    _STATE.hook = None


def current_choice_hook():
    return getattr(_STATE, "hook", None)


def ask_choice(question: str, options: list[dict]) -> int | None:
    """让用户从多条候选里选一个；没装钩子时返回 None（调用方转成文字提示）。"""
    hook = current_choice_hook()
    if hook is None:
        return None
    try:
        idx = hook(str(question), list(options))
    except Exception:                       # noqa: BLE001
        return None
    try:
        i = int(idx)
    except (TypeError, ValueError):
        return None
    return i if 0 <= i < len(options) else None


# --------------------------------------------------------------------------- 坐标换算
_A = 6378245.0            # 克拉索夫斯基椭球长半轴
_EE = 0.00669342162296594323


def _out_of_china(lng: float, lat: float) -> bool:
    return not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x: float, y: float) -> float:
    ret = (-100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y
           + 0.2 * math.sqrt(abs(x)))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lng(x: float, y: float) -> float:
    ret = (300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y
           + 0.1 * math.sqrt(abs(x)))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lng: float, lat: float) -> tuple[float, float]:
    """WGS84 → GCJ-02（做测试对照 / 反向验证用）。"""
    if _out_of_china(lng, lat):
        return lng, lat
    dlat = _transform_lat(lng - 105.0, lat - 35.0)
    dlng = _transform_lng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = 1 - _EE * math.sin(radlat) ** 2
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (_A / sqrtmagic * math.cos(radlat) * math.pi)
    return lng + dlng, lat + dlat


def gcj02_to_wgs84(lng: float, lat: float, tol: float = 1e-9,
                   max_iter: int = 8) -> tuple[float, float]:
    """GCJ-02 → WGS84（不动点迭代反算，中国境内误差毫米级）。"""
    if _out_of_china(lng, lat):
        return lng, lat
    wlng, wlat = lng, lat
    for _ in range(max_iter):
        glng, glat = wgs84_to_gcj02(wlng, wlat)
        dlng, dlat = glng - lng, glat - lat
        wlng -= dlng
        wlat -= dlat
        if abs(dlng) < tol and abs(dlat) < tol:
            break
    return wlng, wlat


def offset_meters(raw: tuple[float, float], fixed: tuple[float, float]) -> float:
    """两个经纬度点的近似地面距离（米），只用于报告「偏了多少」。"""
    lng1, lat1 = raw
    lng2, lat2 = fixed
    dx = (lng2 - lng1) * 111320.0 * math.cos(math.radians((lat1 + lat2) / 2.0))
    dy = (lat2 - lat1) * 110574.0
    return math.hypot(dx, dy)
