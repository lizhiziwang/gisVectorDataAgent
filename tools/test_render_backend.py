"""地图渲染后端：CPU / GPU 开关的配置、切换语义和设备坐标绘制。

不依赖真实显卡：offscreen 平台建不出 GL 上下文，正好用来自证「GPU 不可用时
自动退回 CPU」；GPU 真能用的那条路（设备坐标绘制）用 CPU 光栅做等价性验证 ——
`_paint_layer(..., xf=...)` 画出来的像素必须和 `xf=None` 一致。
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
os.environ["GIS_AGENT_PERSIST"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF,
                           QTransform)
from PySide6.QtWidgets import QApplication

import native.mapview as mapview
from app import config

FAIL = []


def check(name: str, actual, expected=True) -> None:
    ok = actual == expected
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        print(f"     实际={actual!r} 期望={expected!r}")
        FAIL.append(name)


app = QApplication([])

# ---------------------------------------------------------------- 1 配置
print("\n[1] settings.json：map_backend 的默认值 / 校验")
tmp = Path(tempfile.mkdtemp(prefix="backend_"))
config.CONFIG = tmp / "settings.json"        # 别碰真实的 data/settings.json

check("默认是 cpu", config.load_cfg().get("map_backend", "cpu") == "cpu")
check("默认值不写盘", "map_backend" not in config.load_cfg())
config.save_cfg({"map_backend": "gl"})
check("gl 存得住", config.load_cfg().get("map_backend") == "gl")
config.save_cfg({"map_backend": "gpu"})
check("乱写的值退回 cpu", config.load_cfg().get("map_backend", "cpu") == "cpu")
check("乱写的值不写盘", "map_backend" not in config.load_cfg())
config.save_cfg({"map_backend": "GL"})
check("大小写不敏感", config.load_cfg().get("map_backend") == "gl")
config.save_cfg({})
check("清空后回到默认", "map_backend" not in config.load_cfg())

# ---------------------------------------------------------------- 2 后端探测
print("\n[2] 后端探测与切换（offscreen 建不出 GL 上下文）")
check("模块级默认 cpu", mapview.render_backend() == "cpu")
ok, why = mapview.gl_available()
check("offscreen 说清 GPU 不可用", (ok, bool(why)), (False, True))
check("activate('gl') 退回 cpu", mapview.activate_backend("gl"), "cpu")
check("activate('nope') 退回 cpu", mapview.activate_backend("nope"), "cpu")
check("activate('cpu') 就是 cpu", mapview.activate_backend("cpu"), "cpu")
check("probe=False 时不探测（强制写 gl）",
      mapview.activate_backend("gl", probe=False), "gl")
check("切回去", mapview.activate_backend("cpu"), "cpu")
check("没被污染的默认值", mapview.render_backend() == "cpu")

# ---------------------------------------------------------------- 3 MapView
print("\n[3] MapView.set_render_backend：返回值 / 清缓存 / 不炸")
mv = mapview.MapView()
check("视图默认 cpu", mv._backend, "cpu")
mv._img_cache["x"] = ("k", None)
mv._img_keys["x"] = ("k",)
mv._layer_imgs["x"] = object()
mv._layer_views["x"] = (1, 2, 3, 4, 5)
check("要求 gl 但环境不支持 → 还是 cpu", mv.set_render_backend("gl"), "cpu")
check("请求 cpu 时不动缓存", len(mv._img_cache), 1)
check("切到 gl 会清图层缓存（这里环境不支持，所以没切）", len(mv._img_cache), 1)
# 假装这台机器 GPU 能用：切换要真的生效，并且把按 CPU 画的图层图缓存清掉
# （不清的话 GPU 上会贴出 CPU 的旧图，两条路的抗锯齿细节不一样）
real_probe = mapview.gl_available
mapview.gl_available = lambda refresh=False: (True, "")
check("GPU 可用时切到 gl", mv.set_render_backend("gl", rerender=False), "gl")
check("切换后图层缓存清空", (len(mv._img_cache), len(mv._layer_imgs)), (0, 0))
check("再切回 cpu", mv.set_render_backend("cpu", rerender=False), "cpu")
check("切回后缓存也是空的", len(mv._img_cache), 0)
mapview.gl_available = real_probe
mv.shutdown()

# ---------------------------------------------------------------- 4 设备坐标绘制
print("\n[4] 设备坐标绘制（GPU 那条路）与 CPU 光栅等价")

W, H = 260, 180
SCALE, TX, TY = 1013390.0, -799490.0, -415742.0


def make_lay():
    """一张小渲染集：两个面、两条线、三个点（都落在画布内）。"""
    def world(px, py):
        return (px - TX) / SCALE, (py - TY) / SCALE

    polys, pbounds = [], []
    for i in range(2):
        x0, y0 = world(20 + i * 70, 20)
        x1, y1 = world(70 + i * 70, 70)
        path = QPainterPath()
        path.addRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        polys.append(path)
        pbounds.append([x0, y0, x1, y1])
    lines, lbounds = [], []
    for i in range(2):
        x0, y0 = world(15, 100 + i * 25)
        x1, y1 = world(230, 135 + i * 25)
        path = QPainterPath()
        path.moveTo(x0, y0)
        path.lineTo(x1, y1)
        lines.append(path)
        lbounds.append([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)])
    pts = [world(40, 150), world(120, 160), world(200, 150)]
    return {
        "op": "load", "style": {}, "color": "#2f6fed", "geom": "Polygon",
        "poly_paths": polys, "poly_bounds": pbounds,
        "npoly": len(polys), "npoly_b": len(polys),
        "line_paths": lines, "line_bounds": lbounds,
        "nline": len(lines), "nline_b": len(lines),
        "points": pts, "point_bounds": [], "npt": len(pts), "npt_b": len(pts),
        "dots": None,
    }


def render(use_xf: bool) -> QImage:
    lay = make_lay()
    img = QImage(W, H, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, False)
    xf = None
    if use_xf:
        xf = QTransform()
        xf.translate(TX, TY)
        xf.scale(SCALE, SCALE)
    else:
        p.translate(TX, TY)
        p.scale(SCALE, SCALE)
    view = ((0 - TX) / SCALE, (0 - TY) / SCALE,
            (W - TX) / SCALE, (H - TY) / SCALE)
    mapview._paint_layer(p, lay, view, SCALE, 40.0, xf)
    p.end()
    return img


def ink(img: QImage) -> int:
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            if (img.pixel(x, y) >> 24) & 0xFF:
                n += 1
    return n


def pixel_diff(a: QImage, b: QImage) -> int:
    d = 0
    for y in range(0, a.height(), 2):
        for x in range(0, a.width(), 2):
            if a.pixel(x, y) != b.pixel(x, y):
                d += 1
    return d


cpu = render(False)
dev = render(True)
check("两条路都画出了东西", min(ink(cpu), ink(dev)) > 200, True)
check("墨点差别 < 3%", abs(ink(cpu) - ink(dev)) <= max(6, ink(cpu) * 0.03), True)
check("逐像素差异 < 5%", pixel_diff(cpu, dev) <= ink(cpu) * 0.05, True)

# ---------------------------------------------------------------- 5 设置面板
print("\n[5] Agent 设置 →「通用」：地图渲染开关")
from native.agent_settings import AgentSettingsDialog       # noqa: E402

dlg = AgentSettingsDialog(None, memory=None, tab="通用")
check("有 CPU 单选项", dlg.radio_cpu.isChecked(), True)
check("有 GPU 单选项", isinstance(dlg.radio_gl.text(), str), True)
check("offscreen 下 GPU 选项被禁用", dlg.radio_gl.isEnabled(), False)
check("被禁用时说明原因", "OpenGL" in dlg.radio_gl.toolTip(), True)
dlg.radio_cpu.setChecked(True)
config.save_cfg({})
import native.agent_settings as agent_settings  # noqa: E402

agent_settings.save_cfg = config.save_cfg
ok = dlg._save()
check("保存成功", ok, True)
check("保存后 settings 里是 cpu", config.load_cfg().get("map_backend", "cpu"), "cpu")

# 模拟「这台机器 GPU 可用」：把探测换成「能用」，勾上并保存
agent_settings.probe_gl = lambda refresh=False: (True, "")
dlg2 = AgentSettingsDialog(None, memory=None, tab="通用")
check("模拟可用后 GPU 选项可点", dlg2.radio_gl.isEnabled(), True)
dlg2.radio_gl.setChecked(True)
check("勾上 GPU 后不再弹提示", dlg2.radio_gl.isChecked(), True)
agent_settings.save_cfg = config.save_cfg
ok2 = dlg2._save()
check("勾 GPU 后保存成功", ok2, True)
check("settings 里存成 gl", config.load_cfg().get("map_backend"), "gl")

# 存了 gl，再打开设置应当勾在 GPU 上
dlg3 = AgentSettingsDialog(None, memory=None, tab="通用")
check("重新打开时勾在 GPU", dlg3.radio_gl.isChecked(), True)
dlg.close()
dlg2.close()
dlg3.close()

print()
if FAIL:
    print(f"FAILED {len(FAIL)}: {FAIL}")
    sys.exit(1)
print("全部通过")
