"""终端用的 bash —— 自己找一个稳定的开源 bash，不碰 Git for Windows 那份。

Windows 上没有系统自带的 bash。以前这里抓的是 Git for Windows 里的
`...\\Git\\bin\\bash.exe`：能用，但它属于 Git 的安装目录，升级/卸载 Git 就没了，
而且用户敲 `bash` 时看到「Git Bash」也确实容易困惑。所以改成：

1. **先找已经存在的独立 bash**（都不含 ``\\Git\\`` 路径）：
   MSYS2 装在哪、Cygwin 装在哪、以及本项目自己下载的那份（``.tools\\msys2``）。
2. **找不到就从 GitHub 装一份 MSYS2 base**（``msys2/msys2-installer`` 的 release，
   官方打包的 tar.xz，含 bash + coreutils + msys-2.0.dll），解到
   ``.tools\\msys2``，之后直接 ``usr\\bin\\bash.exe -i``。

下载会先取 ``releases/latest`` 拿 tag，再拼 ``msys2-base-x86_64-<yyyymmdd>.tar.xz``，
顺手核对官方给的 ``.sha256``；全部用标准库（urllib / tarfile / hashlib），
不新增依赖。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GITHUB = "https://github.com/msys2/msys2-installer"
UA = {"User-Agent": "gis-agent/terminal-bash"}
# 取不到 latest 时的兜底（官方 releases 页面上确认过的稳定 tag）
FALLBACK_TAG = "2026-11-20"
INSTALL_DIR = ROOT / ".tools" / "msys2"

_KIND_MSYS = "MSYS2"
_KIND_CYG = "Cygwin"
_KIND_OWN = "本地"


# ----------------------------------------------------------------- 找现成的
def _is_git(path: str) -> bool:
    low = str(path).lower().replace("/", "\\")
    if "\\git\\" in low or low.endswith("\\git"):
        return True
    # Program Files\Git\... 之类
    return bool(re.search(r"\\git(?:\\|$)", low))


def _exists(path) -> bool:
    try:
        return Path(path).is_file()
    except OSError:
        return False


def _own_bash() -> list[dict]:
    found = []
    for base in (INSTALL_DIR, ROOT / ".tools" / "bash"):
        p = Path(base) / "usr" / "bin" / "bash.exe"
        if _exists(p):
            found.append({"path": str(p), "kind": _KIND_OWN})
    return found


def _msys_bash() -> list[dict]:
    cands = [
        r"C:\msys64\usr\bin\bash.exe",
        r"C:\msys32\usr\bin\bash.exe",
        os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "msys64", "usr", "bin", "bash.exe"),
    ]
    for env, sub in (("LOCALAPPDATA", r"Programs\msys2\usr\bin\bash.exe"),
                     ("ProgramFiles", r"msys64\usr\bin\bash.exe"),
                     ("USERPROFILE", r"scoop\apps\msys2\current\usr\bin\bash.exe"),
                     ("USERPROFILE", r"scoop\apps\msys2\current\msys64\usr\bin\bash.exe")):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, sub))
    out = []
    for c in cands:
        if _exists(c) and not _is_git(c):
            out.append({"path": str(c), "kind": _KIND_MSYS})
    return out


def _cygwin_bash() -> list[dict]:
    cands = [r"C:\cygwin64\bin\bash.exe", r"C:\cygwin\bin\bash.exe",
             r"C:\cygwin32\bin\bash.exe"]
    # PATH 上的 *\cygwin\bin\bash.exe（比如别的程序自带的那份）
    for part in os.environ.get("PATH", "").split(os.pathsep):
        if not part:
            continue
        low = part.lower()
        if "cygwin" in low and low.endswith("\\bin"):
            cands.append(os.path.join(part, "bash.exe"))
    out = []
    for c in cands:
        if _exists(c) and not _is_git(c):
            out.append({"path": str(c), "kind": _KIND_CYG})
    return out


def find_bash() -> list[dict]:
    """能用的独立 bash（去重、排除 Git）。第一个就是默认那个。"""
    seen, out = set(), []
    for item in _own_bash() + _msys_bash() + _cygwin_bash():
        key = os.path.normcase(os.path.abspath(item["path"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def bash_label(item: dict) -> str:
    return f"bash（{item['kind']}）"


# --------------------------------------------------------------- 从 GitHub 装
def _get_text(url: str, timeout: float = 25.0) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def latest_tag(timeout: float = 25.0) -> str:
    """最新的**稳定** tag（形如 2026-11-20）。

    `releases/latest` 现在指向 nightly-x86_64，那批包的资源名是 `…-latest.tar.xz`，
    日期对不上；所以只要 latest 不是日期 tag，就去 releases 页挑最新的日期 tag。
    """
    req = urllib.request.Request(f"{GITHUB}/releases/latest", headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            url = resp.geturl()
    except (urllib.error.URLError, OSError, ValueError):
        url = ""
    m = re.search(r"/releases/tag/([^/?#]+)", url or "")
    tag = m.group(1) if m else ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag or ""):
        return tag
    try:
        html = _get_text(f"{GITHUB}/releases", timeout)
    except (urllib.error.URLError, OSError):
        return FALLBACK_TAG
    dates = re.findall(r"/msys2/msys2-installer/releases/tag/(\d{4}-\d{2}-\d{2})", html)
    return sorted(set(dates), reverse=True)[0] if dates else FALLBACK_TAG


def asset_names(tag: str) -> tuple[str, str]:
    """(tar.xz 名, sha256 名)。官方命名是 msys2-base-x86_64-<yyyymmdd>.tar.xz。"""
    date = tag.replace("-", "")
    name = f"msys2-base-x86_64-{date}.tar.xz"
    return name, name + ".sha256"


def asset_urls(tag: str) -> tuple[str, str]:
    name, sha = asset_names(tag)
    base = f"{GITHUB}/releases/download/{tag}/{name}"
    return base, f"{GITHUB}/releases/download/{tag}/{sha}"


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def expected_sha(sha_url: str, timeout: float = 25.0) -> str:
    """读官方 .sha256（「<hash>  <文件名>」一行），拿不到就返回空串。"""
    try:
        req = urllib.request.Request(sha_url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace").split()[0].strip().lower()
    except (urllib.error.URLError, OSError, IndexError, ValueError):
        return ""


def _download(url: str, dest: Path, progress=None, cancel=None, timeout=30.0) -> None:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancel is not None and cancel():
                raise RuntimeError("已取消")
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done / total if total else 0.0, done, total)


def _safe_member(name: str) -> str:
    """挡掉 ../ 和绝对路径，解压只许落在目标目录里。"""
    name = name.replace("\\", "/")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return ""
    return "/".join(parts)


def extract_tarxz(archive, dest, progress=None) -> None:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:xz") as tf:
        members = [m for m in tf.getmembers() if m.isfile() or m.isdir()]
        names = [m.name.replace("\\", "/") for m in members]
        # 官方包可能带一层 msys2-base-x86_64-<date>/ 壳，只有这一层时扒掉
        tops = {n.split("/")[0] for n in names if n}
        strip = ""
        if len(tops) == 1:
            top = tops.pop()
            if all(n == top or n.startswith(top + "/") for n in names if n):
                strip = top + "/"
        total = max(1, len(members))
        for i, m in enumerate(members):
            raw = m.name.replace("\\", "/")
            if strip and raw.startswith(strip):
                raw = raw[len(strip):]
            safe = _safe_member(raw)
            if not safe:
                continue
            target = dest / safe
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    continue
                with src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                mode = m.mode & 0o777
                if mode:
                    try:
                        os.chmod(target, mode)
                    except OSError:
                        pass
            if progress is not None and i % 200 == 0:
                progress(i / total, i, total)


def find_bash_under(base) -> str:
    """解压完在目录里找 usr/bin/bash.exe（最多找四层）。"""
    base = Path(base)
    if not base.exists():
        return ""
    direct = base / "usr" / "bin" / "bash.exe"
    if direct.is_file():
        return str(direct)
    for depth in range(1, 5):
        pattern = "/".join(["*"] * depth) + "/usr/bin/bash.exe"
        hits = sorted(base.glob(pattern))
        if hits:
            return str(hits[0])
    return ""


def install_msys2(dest=None, progress=None, cancel=None, stage=None) -> str:
    """下载并解出 MSYS2 base，返回 bash.exe 路径。

    progress(fraction, done_bytes, total_bytes) 用来在终端头部显示进度；
    stage(text) 报告当前阶段（下载 / 校验 / 解压）；cancel() 返回 True 时中途放弃。
    """
    def _stage(text: str) -> None:
        if stage is not None:
            stage(text)

    dest = Path(dest or INSTALL_DIR)
    _stage("下载")
    tag = latest_tag()
    url, sha_url = asset_urls(tag)
    with tempfile.TemporaryDirectory(prefix="gis-bash-") as tmpdir:
        tmpdir = Path(tmpdir)
        archive = tmpdir / asset_names(tag)[0]
        _download(url, archive, progress=progress, cancel=cancel)
        _stage("校验")
        want = expected_sha(sha_url)
        if want:
            got = sha256_file(archive)
            if got != want:
                raise RuntimeError(f"校验失败：期望 {want[:12]}…，实际 {got[:12]}…")
        if cancel is not None and cancel():
            raise RuntimeError("已取消")
        _stage("解压")
        extract_tarxz(archive, dest)
    bash = find_bash_under(dest)
    if not bash:
        raise RuntimeError("装完了但没找到 usr/bin/bash.exe")
    return bash


def uninstall(path=None) -> None:
    """删掉本项目的 bash（卸载/重装用）。"""
    target = Path(path or INSTALL_DIR)
    if target.exists() and str(target).startswith(str(ROOT)):
        shutil.rmtree(target, ignore_errors=True)
