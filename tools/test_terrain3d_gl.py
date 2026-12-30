"""三维 OpenGL 路径冒烟：真上下文里编译着色器、上传网格/贴图、出图。

用法：.venv/Scripts/python.exe tools/test_terrain3d_gl.py
在 `QT_QPA_PLATFORM=offscreen` 下会明确 SKIP（该平台没有 GL 上下文），
所以默认回归里跑不到，需要在桌面会话里单独跑。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import geopandas as gpd

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.engine import Layer
from app.raster import RasterLayer, read_info
from native.mapview3d import Map3DView

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    # 不设置 offscreen；这个测试就是要真 GL。继承来的 offscreen 直接跳过。
    app = QApplication.instance() or QApplication([])
    if app.platformName() in ("offscreen", "minimal"):
        print(f"SKIP：当前平台 {app.platformName()!r} 不提供 OpenGL 上下文")
        return 0

    dem_info = read_info(ROOT / "samples" / "raster" / "dem.tif")
    img_info = read_info(ROOT / "samples" / "raster" / "image.tif")
    dem = RasterLayer("dem", "DEM 高程", dem_info,
                      source=str(ROOT / "samples" / "raster" / "dem.tif"))
    img = RasterLayer("img", "正射影像", img_info,
                      source=str(ROOT / "samples" / "raster" / "image.tif"))
    roads = Layer(id="roads", name="道路", gdf=gpd.read_file(ROOT / "samples" / "道路.geojson"))
    layers = [dem, img, roads]
    visible = {l.id: True for l in layers}

    view = Map3DView()
    view.resize(900, 650)
    view.show()
    QTest.qWait(150)
    check("OpenGL 上下文有效", view.isValid(), True)
    if not view.isValid():
        view.close()
        print("SKIP：OpenGL 上下文创建失败（驱动/远程桌面可能不支持 3.3 Core）")
        return 0

    view.set_layers(layers, visible, fallback_extent=tuple(dem_info.bounds))
    view.rebuild()
    QTest.qWait(300)
    check("场景模型已构建", view.scene_model() is not None, True)
    model = view.scene_model()
    if model is not None:
        want_ground = 6 + model.terrain.skirt_mesh(view.vertical_exaggeration()).shape[0]
        check("地面+裙边顶点数", view._ground_count, want_ground)
    check("无着色器/GL 错误", view.gl_error(), "")
    check("垂直夸张默认 2x", view.vertical_exaggeration(), 2.0)

    image = view.grabFramebuffer()
    check("抓帧成功", bool(image and not image.isNull()), True)
    if image and not image.isNull():
        check("抓帧尺寸", (image.width(), image.height()), (900, 650))
        arr = np.frombuffer(image.constBits(), dtype=np.uint8)
        check("画面不是纯色", float(arr[::131].std()) > 0, True)
        check("不是全黑/全透明", int(arr[::131].max()) > 0, True)
        image.save(str(ROOT / "tmp" / "test3d_gl.png"))

    before = view.camera_state()["distance"]
    view.zoom_by(1.0)
    check("缩近相机", view.camera_state()["distance"] < before, True)
    view.reset_view()
    check("重置视角恢复距离", abs(view.camera_state()["distance"] - before) < 1e-3, True)

    view.set_vertical_exaggeration(4.0)
    QTest.qWait(200)
    check("设置垂直夸张", view.vertical_exaggeration(), 4.0)
    check("改夸张后无错误", view.gl_error(), "")
    after = view.grabFramebuffer()
    check("改夸张后仍可出图", bool(after and not after.isNull()), True)

    view.close()
    QTest.qWait(80)
    app.quit()
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
