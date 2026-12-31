"""2D/3D 切换的界面回归：按钮、栈页、失败回退和默认天地图地形底图。

用法：.venv/Scripts/python.exe tools/test_map3d_ui.py
默认（offscreen）验证「没有 OpenGL 上下文时退回二维」；桌面会话下验证真正进入三维。
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.raster import read_info
from native.app import MainWindow
import native.rasterview as rasterview
import native.terrain3d as terrain3d

FAILS = []


def _fake_online(layer, vp, *args, **kwargs):
    """测试里不联网：任何在线图层都返回一张纯色图。"""
    img = QImage(int(vp.width), int(vp.height),
                 QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor(40, 120, 80, 255))
    return img


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    app = QApplication.instance() or QApplication([])
    orig_rv = rasterview._render_online_layer
    orig_t3 = terrain3d._render_online_layer
    rasterview._render_online_layer = _fake_online
    terrain3d._render_online_layer = _fake_online
    win = MainWindow()
    win.resize(1100, 760)
    win.show()
    info = read_info(ROOT / "samples" / "raster" / "dem.tif")
    dem = win.store.add_raster(info, "DEM 高程")
    win.visible[dem.id] = True
    win.refresh_layers(fit=True)
    QTest.qWait(120)

    check("3D 按钮存在且未选中", (win.btn3d.isChecked(), win.btn3d.text()), (False, "3D"))
    win.btn3d.click()
    QTest.qWait(700)

    base = next((l for l in win.store.layers.values()
                 if l.name == "天地图地形"), None)
    check("进入三维时默认加载天地图地形", base is not None, True)
    if base is not None:
        check("默认地形层在图层面板最底层",
              list(win.store.layers)[0], base.id)
        check("默认地形层默认可见", win.visible.get(base.id, False), True)
        check("默认地形层是天地图地形服务",
              "/ter_w/" in str((base.online or {}).get("url", "")), True)
        n_layers = len(win.store.layers)
        win._ensure_3d_terrain_base()
        check("重复进入不重复添加地形底图", len(win.store.layers), n_layers)
        win.map.fit_all()
        b = win.map._view_lonlat_rect()
        check("全图不被在线底图拉到全球",
              (b[2] - b[0]) < 30 and (b[3] - b[1]) < 30, True)
        # 旧会话/手动拖拽可能把默认底图放到数据上面；进入三维要压回最底层，
        # 否则三维贴图只看见底图、看不见矢量/影像。
        ids = [l.id for l in win.store.layers.values()]
        win.store.reorder([i for i in ids if i != base.id] + [base.id])
        win.refresh_layers(fit=False)
        check("测试前底图被挪到最上面", list(win.store.layers)[-1], base.id)
        win._ensure_3d_terrain_base()
        check("旧会话底图会被压回最底层", list(win.store.layers)[0], base.id)

    if app.platformName() in ("offscreen", "minimal"):
        # 没有 GL：必须自动退回二维，不能留下空白页 / 勾着按钮
        check("无 GL 时退回二维", win.map3d_active, False)
        check("按钮取消勾选", win.btn3d.isChecked(), False)
        check("栈回到二维页", win.map_stack.currentIndex(), 0)
        check("状态栏说明原因", "三维渲染不可用" in win.st_msg.text(), True)
    else:
        check("进入三维", win.map3d_active, True)
        check("当前是三维页", win.map_stack.currentIndex(), 1)
        check("控件上下文有效", bool(win.map3d and win.map3d.isValid()), True)
        # 主程序的三维场景在后台构建，并且先出本地场景、再补在线底图；
        # 这里等完整场景（含默认天地图底图），不能拿固定 700ms 卡时序。
        scene = None
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            QTest.qWait(50)
            # QTest.qWait 在部分 PySide6 版本里会长时间占着 GIL，后台线程几乎
            # 拿不到时间片；让出 GIL 给三维后台构建线程。
            time.sleep(0.02)
            scene = win.map3d.scene_model() if win.map3d else None
            if (scene is not None and base is not None
                    and base.id in scene.visible_ids):
                break
        check("场景已构建", bool(scene is not None), True)
        check("无 GL 错误", win.map3d.gl_error() if win.map3d else "?", "")
        check("三维贴图包含默认地形底图",
              bool(base is not None and scene
                   and base.id in scene.visible_ids), True)
        win.btn3d.click()
        QTest.qWait(100)
        check("退出三维", (win.map3d_active, win.map_stack.currentIndex()), (False, 0))

    rasterview._render_online_layer = orig_rv
    terrain3d._render_online_layer = orig_t3
    win.close()
    app.quit()
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
