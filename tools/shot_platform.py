"""开发用：生成平台管理页截图（README 引用）。

运行：``.venv\\Scripts\\python.exe tools/shot_platform.py``。
截图写到仓库根目录；需要 Windows Qt 平台（默认使用 windows 插件）和可写根目录。
不写 data/。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "windows"
os.environ["GIS_AGENT_PERSIST"] = "0"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.agent_platform import Platform
from app.agent_platform.models import DatasetMeta, RemoteChannel, RunRecord, to_dict
from native.agent_settings import AgentSettingsDialog
from native.theme import QSS

TMP = ROOT / ".shot_platform"
if TMP.exists():
    shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)

app = QApplication(sys.argv)
p = Platform(root=TMP)
p.store.upsert("metadata", to_dict(DatasetMeta(
    name="现状地块", kind="vector", layer_id="L-parcel", crs="EPSG:4547",
    source="2025 年国土变更调查", owner="规划数据组", tags=["现状", "规划"],
    description="含用地类型、面积和权属；面积统计以此为口径。")))
p.store.upsert("metadata", to_dict(DatasetMeta(
    name="道路中心线", kind="vector", layer_id="L-road", crs="EPSG:4547",
    source="OSM + 市政补充", owner="交通组", tags=["交通"],
    description="用于服务区分析和可达性计算；断头路已剔除。")))
p.store.upsert("remote_channels", to_dict(RemoteChannel(
    name="运行事件回调", kind="webhook",
    endpoint="https://example.com/gis-agent/events",
    events=["run.started", "run.finished"], enabled=False)))
for mode, user, status, ms, steps in (
        ("workflow", "对地块做 500 米缓冲区，再按类型统计面积", "succeeded", 3200, 2),
        ("long_plan", "做一次现状体检，再筛出服务盲区", "succeeded", 18400, 5),
        ("loop", "看看有哪些图层，选一个做可达性分析", "succeeded", 6900, 3)):
    p.store.append_run(RunRecord(mode=mode, agent_id=f"agent-{mode}", user=user,
                                 status=status, elapsed_ms=ms, steps=steps,
                                 reply="已完成"))

dlg = AgentSettingsDialog(None, platform=p, tab="平台")
dlg.setStyleSheet(QSS)
dlg.resize(1080, 780)
dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
dlg.show()
app.processEvents()
for _ in range(3):
    app.processEvents()
out = ROOT
ok1 = dlg.grab().save(str(out / "platform-settings.png"))
if dlg.platform_page is not None:
    dlg.platform_page.nav.setCurrentRow(4)
    app.processEvents()
    dlg.grab().save(str(out / "platform-metadata.png"))
    dlg.platform_page.nav.setCurrentRow(3)
    app.processEvents()
    dlg.grab().save(str(out / "platform-knowledge.png"))

# 单独的平台页（更清晰的概览图）
from native.platform_page import PlatformPage
page = PlatformPage(p)
page.setStyleSheet(QSS)
page.resize(1020, 720)
page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
page.show()
app.processEvents()
ok2 = page.grab().save(str(out / "platform-overview.png"))
page.close()
dlg.close()
try:
    p.close()
except Exception:                           # noqa: BLE001
    pass
app.quit()
shutil.rmtree(TMP, ignore_errors=True)
print("saved", ok1, ok2, out / "platform-settings.png", out / "platform-overview.png")
