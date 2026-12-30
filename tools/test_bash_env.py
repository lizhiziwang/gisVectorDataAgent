"""`native/bash_shell.py` + 终端「装 bash」入口的测试。

不联网、不下 40MB：下载动作被替换成一个合成的小 tar.xz，只验证
「解析 tag → 拼 URL → 下载 → 校验 → 解压 → 找到 usr/bin/bash.exe」这条链路，
以及终端里点「装一个独立 bash」之后会不会自己切过去。
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import tarfile
import time
import unicodedata
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from native import bash_shell as B  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    if got == want:
        print(f"  OK   {name}: {got}")
    else:
        print(f"  !!   {name}: got {got!r} want {want!r}")
        FAILS.append(name)


def make_tarxz(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:xz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    print("[1] 找 bash：只认独立安装的，Git 里那份不要")
    found = B.find_bash()
    print("     找到:", [(Path(f["path"]).parent.parent.name, f["kind"]) for f in found])
    git_hits = [f["path"] for f in found if "\\git\\" in f["path"].lower().replace("/", "\\")]
    check("一个 Git 里的都没混进来", git_hits, [])
    check("都叫 bash.exe", {Path(f["path"]).name.lower() for f in found} <= {"bash.exe"}, True)
    check("标签带来源", all(B.bash_label(f).startswith("bash（") for f in found), True)

    print("[2] GitHub 资源名/URL 拼得对")
    tag = "2026-11-20"
    name, sha = B.asset_names(tag)
    check("包名", name, "msys2-base-x86_64-20261120.tar.xz")
    check("校验名", sha, "msys2-base-x86_64-20261120.tar.xz.sha256")
    url, sha_url = B.asset_urls(tag)
    check("下载地址", url.endswith("/releases/download/2026-11-20/" + name), True)
    check("校验地址", sha_url, url + ".sha256")

    print("[3] 解压：剥掉外层目录、挡住 .. 逃逸")
    tmp = ROOT / "tmp" / "bash_test"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    pack = tmp / "fake.tar.xz"
    make_tarxz(pack, {
        "msys2-base-x86_64-20261120/usr/bin/bash.exe": b"#!/bin/sh\n",
        "msys2-base-x86_64-20261120/usr/bin/ls.exe": b"#!/bin/sh\n",
        "msys2-base-x86_64-20261120/etc/msystem": b"MSYSTEM=MSYS\n",
    })
    out = tmp / "out"
    B.extract_tarxz(pack, out)
    check("bash 落在 usr/bin 下", (out / "usr" / "bin" / "bash.exe").is_file(), True)
    check("外层目录被剥掉", (out / "msys2-base-x86_64-20261120").exists(), False)
    check("find_bash_under 找得到", B.find_bash_under(out), str(out / "usr" / "bin" / "bash.exe"))

    evil = tmp / "evil.tar.xz"
    make_tarxz(evil, {"../../escaped.txt": b"x", "ok.txt": b"y"})
    out2 = tmp / "out2"
    B.extract_tarxz(evil, out2)
    check("越界条目被丢掉", (tmp / "escaped.txt").exists(), False)
    check("正常条目照写", (out2 / "ok.txt").is_file(), True)

    print("[4] install_msys2 全链路（下载被换成本地小包）")
    calls = {}

    def fake_download(url, dest, progress=None, cancel=None, timeout=30.0):
        calls["url"] = url
        shutil.copyfile(pack, dest)
        if progress:
            progress(0.5, 1, 2)
            progress(1.0, 2, 2)

    old_download = B._download
    old_sha = B.expected_sha
    old_latest = B.latest_tag
    B._download = fake_download                  # type: ignore[assignment]
    B.expected_sha = lambda _u, timeout=25.0: ""  # type: ignore[assignment]
    B.latest_tag = lambda timeout=25.0: tag      # type: ignore[assignment]
    try:
        stages: list[str] = []
        target = tmp / "installed"
        bash = B.install_msys2(dest=target, stage=stages.append)
        check("拿到了 bash 路径", Path(bash).name.lower(), "bash.exe")
        check("装到指定目录", Path(bash) == target / "usr" / "bin" / "bash.exe", True)
        check("URL 用的是 latest 稳定 tag", calls.get("url", "").find(tag) > 0, True)
        check("阶段报过 下载/校验/解压", stages, ["下载", "校验", "解压"])
    finally:
        B._download = old_download               # type: ignore[assignment]
        B.expected_sha = old_sha                 # type: ignore[assignment]
        B.latest_tag = old_latest                # type: ignore[assignment]

    print("[5] 终端里点「装一个独立 bash」会自己切过去")
    from native import terminal as T

    fake_bash = tmp / "fakehome" / "usr" / "bin" / "bash.exe"
    fake_bash.parent.mkdir(parents=True, exist_ok=True)
    fake_bash.write_text("x", encoding="utf-8")

    class FakeBox:                       # 确认框在离屏下不能真弹（会一直等）
        Yes, No, Question = 1, 0, 0

        def __init__(self, *a, **k):
            pass

        def setWindowTitle(self, *a):
            pass

        def setIcon(self, *a):
            pass

        def setText(self, *a):
            pass

        def setStandardButtons(self, *a):
            pass

        def setDefaultButton(self, *a):
            pass

        def exec(self):
            return 1

    old_install = B.install_msys2
    old_find = B.find_bash
    old_box = T.QMessageBox
    B.install_msys2 = lambda **kw: str(fake_bash)   # type: ignore[assignment]
    B.find_bash = lambda: [{"path": str(fake_bash), "kind": "本地"}]  # type: ignore[assignment]
    T.QMessageBox = FakeBox                          # type: ignore[assignment]
    T.refresh_bash_specs()
    try:
        page = T.TerminalPage()
        page.resize(900, 520)
        page.show()
        ids = [page.shell_box.itemData(i) for i in range(page.shell_box.count())]
        check("下拉里有「装一个独立 bash」", T.INSTALL_ID in ids, True)
        before = page.shell_id
        page.shell_box.setCurrentIndex(ids.index(T.INSTALL_ID))
        page.shell_box.activated.emit(ids.index(T.INSTALL_ID))
        end = time.time() + 10
        while time.time() < end and page._installing:
            app.processEvents()
            time.sleep(0.02)
        for _ in range(20):
            app.processEvents()
            time.sleep(0.02)
        ids2 = [page.shell_box.itemData(i) for i in range(page.shell_box.count())]
        check("装完切到了 bash", page.shell_id, "bash")
        check("装完的 bash 在下拉里", "bash" in ids2, True)
        check("提示里说了装好", "装好了" in page.hint.text(), True)
        check("原来那个 shell 没被删掉", before in ids2, True)
        page.stop()
    finally:
        B.install_msys2 = old_install             # type: ignore[assignment]
        B.find_bash = old_find                    # type: ignore[assignment]
        T.QMessageBox = old_box                   # type: ignore[assignment]
        T.refresh_bash_specs()
        shutil.rmtree(tmp, ignore_errors=True)

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
