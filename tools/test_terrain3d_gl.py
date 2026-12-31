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

from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.engine import Layer
from app.online_map import online_raster_info, tianditu_terrain_config
from app.raster import RasterLayer, read_info
from native.mapview3d import Map3DView
import native.terrain3d as terrain3d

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
    view.deleteLater()
    app.processEvents()

    # ------------------------------------------------------------ 无 DEM：全球球体
    def fake_world(layer, vp, *args, **kwargs):
        img = QImage(max(1, int(vp.width)), max(1, int(vp.height)),
                     QImage.Format_ARGB32_Premultiplied)
        img.fill(QColor(30, 90, 170, 255))
        p = QPainter(img)
        w, h = img.width(), img.height()
        p.setPen(QColor(255, 255, 255, 255))
        p.setBrush(QColor(40, 150, 70, 255))
        for i in range(4):
            p.drawRect(int(w * (0.05 + 0.25 * i)),
                       int(h * (0.20 + 0.12 * (i % 2))),
                       int(w * 0.16), int(h * 0.18))
        p.end()
        return img

    cfg = tianditu_terrain_config()
    base = RasterLayer("tdt", "天地图地形", online_raster_info(cfg),
                       source=cfg["url"], op="online", online=cfg)
    old_online = terrain3d._render_online_layer
    terrain3d._render_online_layer = fake_world
    globe_view = Map3DView()
    try:
        globe_view.resize(900, 650)
        globe_view.show()
        QTest.qWait(150)
        check("球体 OpenGL 上下文有效", globe_view.isValid(), True)
        if globe_view.isValid():
            globe_view.set_layers([base], {"tdt": True},
                                  fallback_extent=(104.0, 30.5, 104.1, 30.6))
            globe_view.rebuild()
            QTest.qWait(250)
            gm = globe_view.scene_model()
            check("无 DEM 只有在线底图 → 球体场景",
                  bool(gm and gm.globe is not None), True)
            check("球体模式不铺局部地面", globe_view._ground_count, 0)
            cam = globe_view.camera_state()
            check("球体相机围绕球心",
                  tuple(round(v, 6) for v in cam["target"]), (0.0, 0.0, 0.0))
            check("球体相机在球外",
                  bool(gm and cam["distance"] > gm.globe.radius), True)
            check("球体无 GL 错误", globe_view.gl_error(), "")
            gimg = globe_view.grabFramebuffer()
            check("球体抓帧成功", bool(gimg and not gimg.isNull()), True)
            if gimg and not gimg.isNull():
                arr = np.frombuffer(gimg.constBits(), dtype=np.uint8)
                check("球体画面不是纯色", float(arr[::131].std()) > 0, True)
                gimg.save(str(ROOT / "tmp" / "test3d_globe_gl.png"))
            before = globe_view.camera_state()["distance"]
            for _ in range(100):
                globe_view.zoom_by(1.0)
            check("球体缩近不会穿进球体",
                  globe_view.camera_state()["distance"]
                  >= gm.globe.radius * 1.02 - 1e-3, True)
            globe_view.reset_view()
            check("球体重置视角恢复距离",
                  abs(globe_view.camera_state()["distance"] - before) < 1e-3, True)
            check("球体重置视角无 GL 错误", globe_view.gl_error(), "")

            # 增加本地矢量后，应变成「地球底图 + 局部高清贴图」，而不是退回平面。
            globe_view.set_layers([base, roads], {"tdt": True, "roads": True},
                                  fallback_extent=(103.0, 29.0, 105.0, 31.0))
            globe_view.rebuild()
            QTest.qWait(300)
            hm = globe_view.scene_model()
            check("在线底图 + 本地矢量 → 球体 + 局部贴图",
                  bool(hm and hm.globe is not None and hm.local_patch), True)
            check("球体 + 局部贴图不铺局部地面", globe_view._ground_count, 0)
            check("局部贴图网格已上传", globe_view._index_count > 0, True)
            check("球体底图网格已上传", globe_view._globe_count > 0, True)
            check("局部与球体贴图都上传",
                  globe_view._texture is not None
                  and globe_view._globe_texture is not None, True)
            hcam = globe_view.camera_state()
            check("局部相机仍围绕局部中心",
                  tuple(round(v, 6) for v in hcam["target"]), (0.0, 0.0, 0.0))
            check("局部相机在球体表面附近",
                  bool(hm and hcam["distance"] < hm.globe.radius * 0.8), True)
            check("球体 + 局部贴图无 GL 错误", globe_view.gl_error(), "")
            himg = globe_view.grabFramebuffer()
            check("球体 + 局部贴图抓帧成功", bool(himg and not himg.isNull()), True)
            if himg and not himg.isNull():
                arr = np.frombuffer(himg.constBits(), dtype=np.uint8)
                check("球体 + 局部贴图画面不是纯色",
                      float(arr[::131].std()) > 0, True)
                himg.save(str(ROOT / "tmp" / "test3d_hybrid_gl.png"))
            check("球体 + 局部贴图重置无错误",
                  (globe_view.reset_view(), globe_view.gl_error())[1], "")
            check("混合模式提供「看全球」按钮",
                  globe_view._globe_btn.isVisible(), True)
            local_dist = globe_view.camera_state()["distance"]
            globe_view.fit_global_view()
            QTest.qWait(100)
            gcam = globe_view.camera_state()
            check("看全球把相机拉到球体",
                  gcam["distance"] > local_dist * 3.0, True)
            check("看全球对准球心",
                  bool(hm and abs(gcam["target"][2] + hm.globe.radius) < 1.0),
                  True)
            for _ in range(100):
                globe_view.zoom_by(1.0)
            check("看全球缩近不会钻进球体",
                  bool(hm and globe_view.camera_state()["distance"]
                       >= hm.globe.radius * 1.02 - 1e-3), True)
            check("看全球无 GL 错误", globe_view.gl_error(), "")
            globe_view.reset_view()
            QTest.qWait(80)
            check("看全球后重置回局部",
                  abs(globe_view.camera_state()["distance"] - local_dist) < 1e-3,
                  True)

            # 有 DEM 时同样保持球体，局部贴图换成带真实起伏的 DEM 网格。
            globe_view.set_layers([base, dem, img, roads],
                                  {"tdt": True, "dem": True, "img": True,
                                   "roads": True},
                                  fallback_extent=tuple(dem_info.bounds))
            globe_view.rebuild()
            QTest.qWait(300)
            dm = globe_view.scene_model()
            check("在线底图 + DEM + 本地图层 → 球体 + 局部地形",
                  bool(dm and dm.globe is not None and dm.local_patch
                       and dm.terrain.has_dem), True)
            check("DEM 混合模式不铺局部地面", globe_view._ground_count, 0)
            check("DEM 混合模式无 GL 错误", globe_view.gl_error(), "")
            dimg = globe_view.grabFramebuffer()
            check("DEM 混合模式抓帧成功",
                  bool(dimg and not dimg.isNull()), True)
            if dimg and not dimg.isNull():
                arr = np.frombuffer(dimg.constBits(), dtype=np.uint8)
                check("DEM 混合模式画面不是纯色",
                      float(arr[::131].std()) > 0, True)
                dimg.save(str(ROOT / "tmp" / "test3d_hybrid_dem_gl.png"))
    finally:
        terrain3d._render_online_layer = old_online
        globe_view.close()
        QTest.qWait(80)
        globe_view.deleteLater()
        app.processEvents()
    app.quit()
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
