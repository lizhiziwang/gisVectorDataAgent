"""Map3DView：ArcGIS Pro 风格的三维地图视图。

渲染链路
--------
1. `terrain3d.build_scene()` 把 DEM 变成规则三角网，把可见图层画成正射贴图；
2. 本控件用 OpenGL 3.3 Core 画：天空渐变 → 带光照/大气透视的地形网格；
3. 相机是轨道式（ArcGIS Pro 的 Scene 默认也是围绕目标点旋转）：
   局部地形：左键拖动平移、右键/中键拖动旋转和俯仰、滚轮缩放、双击或「重置视角」复位；
   全球球体：左键/右键拖动都旋转球体、滚轮缩放、双击或「重置视角」复位。
   没有 DEM、也没有本地图层时，默认底图是一个贴了全球影像的球体；有 DEM 或
   本地数据且同时有在线底图时，保留球体底图，再把当前视野的局部地形作为高清贴图
   贴到球面上；没有在线底图时才退回局部地形。

设计取舍
--------
* 顶点不做「实时高程」重采样：DEM 缩放时只重算法线/顶点，不重新读盘；
* 光照用解析光照而不是阴影贴图：先保证山体明暗和天空层次正确；
  这一步的观感已经接近 ArcGIS Pro 的默认光照，后续再加阴影贴图不会改接口；
* 贴图始终是正射的：和 ArcGIS Pro 里「Map draped on elevation surface」一致，
  旋转场景时地形纹理跟着地形走，不会出现 2D 地图「立起来」的透视失真。
"""
from __future__ import annotations

import math
import queue
import threading

import numpy as np

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QImage, QMatrix4x4, QOpenGLContext,
                           QSurfaceFormat, QVector3D)
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLShader,
                              QOpenGLShaderProgram, QOpenGLTexture,
                              QOpenGLVertexArrayObject)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSlider, QVBoxLayout, QWidget)

from .terrain3d import build_scene

# --- OpenGL 常量（QOpenGLFunctions 不带这些 GL_* 枚举）-----------------------
GL_COLOR_BUFFER_BIT = 0x4000
GL_DEPTH_BUFFER_BIT = 0x0100
GL_DEPTH_TEST = 0x0B71
GL_CULL_FACE = 0x0B44
GL_FLOAT = 0x1406
GL_TRIANGLES = 0x0004
GL_UNSIGNED_INT = 0x1405
GL_LEQUAL = 0x0203

#: 顶点布局：pos3 + normal3 + uv2 + 归一化高程1
VERTEX_FLOATS = 9
VERTEX_STRIDE = VERTEX_FLOATS * 4

TERRAIN_VS = """
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUV;
layout(location = 3) in float aHeight;
uniform mat4 uMVP;
out vec3 vPos;
out vec3 vNormal;
out vec2 vUV;
out float vHeight;
void main() {
    vPos = aPos;
    vNormal = aNormal;
    vUV = aUV;
    vHeight = aHeight;
    gl_Position = uMVP * vec4(aPos, 1.0);
}
"""

TERRAIN_FS = """
#version 330 core
in vec3 vPos;
in vec3 vNormal;
in vec2 vUV;
in float vHeight;
out vec4 fragColor;

uniform sampler2D uTex;
uniform int uHasTex;
uniform int uHasDem;
uniform vec3 uSunDir;
uniform vec3 uCamPos;
uniform float uTexOpacity;
uniform float uFogDensity;
uniform vec3 uFogColor;

vec3 elevationColor(float t) {
    t = clamp(t, 0.0, 1.0);
    // 自然地理配色的高程带：低地绿 → 丘陵黄绿 → 山地棕 → 雪线灰白
    vec3 c0 = vec3(0.14, 0.31, 0.20);
    vec3 c1 = vec3(0.30, 0.47, 0.25);
    vec3 c2 = vec3(0.58, 0.55, 0.32);
    vec3 c3 = vec3(0.66, 0.57, 0.43);
    vec3 c4 = vec3(0.86, 0.85, 0.82);
    if (t < 0.25) return mix(c0, c1, t / 0.25);
    if (t < 0.50) return mix(c1, c2, (t - 0.25) / 0.25);
    if (t < 0.75) return mix(c2, c3, (t - 0.50) / 0.25);
    return mix(c3, c4, (t - 0.75) / 0.25);
}

void main() {
    vec3 n = normalize(vNormal);
    vec3 l = normalize(uSunDir);
    float ndl = max(dot(n, l), 0.0);
    float sky = clamp(n.z, 0.0, 1.0);
    vec3 ambient = mix(vec3(0.30, 0.33, 0.36), vec3(0.58, 0.70, 0.86), sky);

    vec3 base = uHasDem == 1 ? elevationColor(vHeight) : vec3(0.46, 0.48, 0.44);
    if (uHasTex == 1) {
        vec4 texel = texture(uTex, vUV);
        base = mix(base, texel.rgb, clamp(texel.a * uTexOpacity, 0.0, 1.0));
    }

    // 半球环境光 + 太阳直射；保留纹理原色，不让阴影压成黑块
    vec3 lighting = ambient * 0.40 + vec3(ndl) * 0.75 + vec3(0.06);
    vec3 color = base * lighting;

    // 略带一点高光，水面/裸岩不至于完全哑光（强度很低）
    vec3 viewDir = normalize(uCamPos - vPos);
    vec3 halfVec = normalize(l + viewDir);
    float spec = pow(max(dot(n, halfVec), 0.0), 48.0) * 0.07;
    color += vec3(spec);

    // 大气透视：远处山体向地平线色淡出，这是三维场景「有纵深」的关键
    float dist = length(uCamPos - vPos);
    float fog = 1.0 - exp(-dist * uFogDensity);
    color = mix(color, uFogColor, clamp(fog, 0.0, 0.82));
    fragColor = vec4(color, 1.0);
}
"""

SKY_VS = """
#version 330 core
out vec2 vNdc;
void main() {
    vec2 p = vec2((gl_VertexID == 1) ? 3.0 : -1.0,
                  (gl_VertexID == 2) ? 3.0 : -1.0);
    vNdc = p;
    gl_Position = vec4(p, 1.0, 1.0);
}
"""

SKY_FS = """
#version 330 core
in vec2 vNdc;
out vec4 fragColor;
uniform vec3 uCamRight;
uniform vec3 uCamUp;
uniform vec3 uCamForward;
uniform vec3 uSunDir;
uniform float uTanHalfFov;
uniform float uAspect;
uniform int uGlobe;
void main() {
    vec3 dir = normalize(uCamForward
        + uCamRight * (vNdc.x * uAspect * uTanHalfFov)
        + uCamUp * (vNdc.y * uTanHalfFov));
    if (uGlobe == 1) {
        // 全球场景出现在太空里；局部地形才用带地平线的天空渐变。
        vec3 space = mix(vec3(0.012, 0.018, 0.035),
                         vec3(0.040, 0.070, 0.125),
                         smoothstep(-0.55, 0.90, dir.z));
        float s = max(dot(dir, normalize(uSunDir)), 0.0);
        space += vec3(1.0, 0.86, 0.62)
                 * (pow(s, 64.0) * 0.55 + pow(s, 8.0) * 0.04);
        fragColor = vec4(space, 1.0);
        return;
    }
    float h = clamp(dir.z * 0.5 + 0.5, 0.0, 1.0);
    vec3 zenith = vec3(0.10, 0.22, 0.42);
    vec3 mid = vec3(0.35, 0.56, 0.78);
    vec3 horizon = vec3(0.78, 0.84, 0.87);
    vec3 ground = vec3(0.30, 0.36, 0.34);
    // 地平线以下也做渐变：俯视时不会是一整块死灰，远处地面与山体自然融进雾里
    vec3 below = mix(ground, horizon, smoothstep(0.08, 0.50, h));
    vec3 above = mix(horizon, mid, smoothstep(0.50, 0.66, h));
    above = mix(above, zenith, smoothstep(0.66, 1.0, h));
    vec3 col = h < 0.50 ? below : above;
    float s = max(dot(dir, normalize(uSunDir)), 0.0);
    col += vec3(1.0, 0.86, 0.62) * (pow(s, 64.0) * 0.85 + pow(s, 8.0) * 0.08);
    col += vec3(1.0, 0.96, 0.86) * smoothstep(0.9993, 0.99975, s) * 1.6;
    fragColor = vec4(col, 1.0);
}
"""


def _uniform(prog, name: str, value) -> None:
    """按 uniform 位置赋值。

    PySide6 6.12 有两个坑：`setUniformValue(name, value)` 对 float/int 不认 str，
    而 `setUniformValue(loc, float)` 会错误地走整型重载并触发 GL_INVALID_OPERATION；
    这里对 float/int 走原始 glUniform1f/1i，其余（vec3/矩阵）才用 Qt 重载。
    """
    if prog is None:
        return
    loc = prog.uniformLocation(name)
    if loc < 0:
        return
    if isinstance(value, float):
        QOpenGLContext.currentContext().functions().glUniform1f(loc, value)
    elif isinstance(value, int):
        QOpenGLContext.currentContext().functions().glUniform1i(loc, value)
    else:
        prog.setUniformValue(loc, value)


class Map3DView(QOpenGLWidget):
    """三维地图控件；接口尽量对齐 MapView 的 set_layers/visible/invalidate。"""

    statusMessage = Signal(str)
    viewChanged = Signal()
    sceneBuilt = Signal(object)
    glFailed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setDepthBufferSize(24)
        fmt.setStencilBufferSize(8)
        fmt.setSamples(4)
        self.setFormat(fmt)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.NoPartialUpdate)
        self.setObjectName("map3d")

        self._layers: list = []
        self._visible: dict = {}
        self._fallback_extent: tuple | None = None
        self._model = None
        self._dirty = True
        self._gl_ok = True
        self._gl_error = ""

        # 相机（轨道式，围绕 _target）
        self._target = QVector3D(0.0, 0.0, 0.0)
        self._yaw = 0.0
        self._pitch = 20.0
        self._distance = 10000.0
        self._fov = 45.0
        self._exag = 2.0
        self._sun_az = 135.0
        self._sun_alt = 42.0
        self._fitted = False
        self._globe_view = False
        self._camera_extent = None
        self._camera_globe = False

        # GL 资源
        self._gl_fns = None
        self._terrain_prog = None
        self._sky_prog = None
        self._terrain_vao = None
        self._sky_vao = None
        self._ground_vao = None
        self._globe_vao = None
        self._vbo = None
        self._ground_vbo = None
        self._globe_vbo = None
        self._ground_count = 0
        self._globe_count = 0
        self._ibo = None
        self._texture = None
        self._globe_texture = None
        self._index_count = 0
        self._globe_mesh_dirty = True
        self._globe_tex_dirty = True
        self._mesh_dirty = True
        self._tex_dirty = True

        # 鼠标状态
        self._drag = None
        self._last_pos = QPointF()
        self._drag_moved = 0

        # 场景重建防抖：拖样式/切显隐时不要每一层各重建一次。
        # 主程序里打开异步构建：在线底图/大矢量建场景可能要数秒，
        # 放在后台线程里做，拖拽、滚轮、窗口重绘始终由界面线程响应。
        self._async_build = False
        self._build_gen = 0
        self._build_queue: queue.Queue | None = None
        self._build_poll = QTimer(self)
        self._build_poll.setInterval(80)
        self._build_poll.timeout.connect(self._poll_build)
        self._rebuild_timer = QTimer(self)
        self._rebuild_timer.setSingleShot(True)
        self._rebuild_timer.setInterval(60)
        self._rebuild_timer.timeout.connect(self._rebuild_dispatch)

        # 绘制看门狗：如果视图已经显示、场景也建好了，却迟迟没有进
        # paintGL（某些驱动/远程桌面下面板切换后会丢一帧），主动补一次
        # update；再不行就退出三维，避免一直停在二维残影上。
        self._paint_count = 0
        self._paint_seen = 0
        self._paint_stall = 0
        self._paint_watch = QTimer(self)
        self._paint_watch.setInterval(700)
        self._paint_watch.timeout.connect(self._watch_paint)

        self._build_hud()
        self.setStatusTip("左键平移 · 右键旋转 · 滚轮缩放 · 双击复位")

    # ------------------------------------------------------------------ 对外
    def set_layers(self, layers: list, visible: dict | None = None,
                   fallback_extent: tuple | None = None) -> None:
        self._layers = list(layers or [])
        self._visible = dict(visible or {})
        if fallback_extent is not None:
            self._fallback_extent = tuple(fallback_extent)
        self._dirty = True
        if self.isVisible():
            self._schedule_rebuild()
        self.update()

    def set_visible_map(self, visible: dict) -> None:
        self._visible = dict(visible or {})
        self._dirty = True
        if self.isVisible():
            self._schedule_rebuild()

    def invalidate(self) -> None:
        self._dirty = True
        self.update()

    def refresh(self) -> None:
        self._schedule_rebuild()

    def set_vertical_exaggeration(self, value: float) -> None:
        value = max(0.2, min(10.0, float(value)))
        if abs(value - self._exag) < 1e-6:
            return
        self._exag = value
        self._mesh_dirty = True
        self._update_hud_values()
        self._fit_if_needed()
        self._repaint_now()
        self.viewChanged.emit()

    def set_sun(self, azimuth: float, altitude: float) -> None:
        self._sun_az = float(azimuth) % 360.0
        self._sun_alt = max(2.0, min(88.0, float(altitude)))
        self._update_hud_values()
        self._repaint_now()
        self.viewChanged.emit()

    def _repaint_now(self) -> None:
        """交互操作直接同步重绘一帧，不依赖 update() 事件是否被及时调度。

        某些 Windows 驱动/远程桌面下，QOpenGLWidget 的 update() 会被合并或
        延迟，表现为拖拽、滚轮后画面不动；相机其实已经变了。这里 update()
        保证状态脏标记，再 repaint() 强制立刻出图。
        """
        self.update()
        if self.isVisible():
            self.repaint()

    def zoom_by(self, dz: float) -> None:
        """按钮/键盘缩放：dz>0 拉近，和 MapView.zoom_by 的符号一致。"""
        self._distance = self._distance * (0.88 ** float(dz))
        self._clamp_distance()
        self._repaint_now()
        self.viewChanged.emit()

    def reset_view(self) -> None:
        self._fitted = False
        self._globe_view = False
        self._fit_if_needed(force=True)
        self._update_hud_values()
        self._repaint_now()
        self.viewChanged.emit()

    def fit_global_view(self) -> None:
        """把相机拉到能看到整个球体的位置。

        纯球体模式和原来的重置一致；「球体 + 局部高清贴图」模式下
        重置只回到局部贴图，所以另外给一个能直接看到地球的入口，
        避免用户放大后只能对着局部平面找不到球体。
        """
        if self._model is None:
            return
        globe = self._model.globe
        if globe is None:
            self.reset_view()
            return
        if self._is_globe():
            self._fit_if_needed(force=True)
        else:
            # 球体底图已经旋转成“局部中心在 +Z、北向在 +Y”，
            # 所以从 +Z 轴俯视、对准球心，局部贴图就落在球面正中。
            self._target = QVector3D(0.0, 0.0, -float(globe.radius))
            self._yaw = 0.0
            self._pitch = 89.0
            self._distance = (float(globe.radius)
                              / math.sin(math.radians(self._fov * 0.5)) * 1.12)
            self._globe_view = True
            self._fitted = True
        self._update_hud_values()
        self._repaint_now()
        self.viewChanged.emit()

    def vertical_exaggeration(self) -> float:
        return float(self._exag)

    def camera_state(self) -> dict:
        return {"yaw": self._yaw, "pitch": self._pitch,
                "distance": self._distance,
                "target": (self._target.x(), self._target.y(), self._target.z())}

    def scene_model(self):
        return self._model

    def gl_error(self) -> str:
        return self._gl_error

    def _has_globe(self) -> bool:
        return bool(self._model is not None and self._model.globe is not None)

    def _is_globe(self) -> bool:
        """纯全球球体模式；球体+局部贴图仍用局部相机。"""
        return bool(self._model is not None and self._model.globe is not None
                    and not self._model.local_patch)

    def _pitch_limits(self) -> tuple[float, float]:
        return (-85.0, 85.0) if self._is_globe() else (3.0, 89.0)

    def _distance_limits(self) -> tuple[float, float]:
        if self._is_globe():
            return (max(1.0, float(self._model.globe.radius)) * 1.02, 5.0e7)
        if (self._globe_view and self._model is not None
                and self._model.globe is not None):
            # 看全球时不要用滚轮钻进地球内部；要贴近局部贴图请先“重置视角”。
            return (max(1.0, float(self._model.globe.radius)) * 1.02, 5.0e7)
        return (10.0, 5.0e7)

    def _clamp_distance(self) -> None:
        lo, hi = self._distance_limits()
        self._distance = max(lo, min(hi, self._distance))

    # ------------------------------------------------------------------ 数据
    def _schedule_rebuild(self) -> None:
        self._rebuild_timer.start()

    def _rebuild_dispatch(self) -> None:
        """主程序走后台构建；测试/直接调用 rebuild 仍保持同步语义。"""
        if self._async_build:
            self.rebuild_async()
        else:
            self.rebuild()

    def rebuild_async(self) -> None:
        """在后台线程构建场景，界面线程继续响应拖拽/滚轮/重绘。

        在线底图取瓦片、大矢量抽稀都可能耗时数秒，以前全部在界面线程里同步
        做，窗口事件被卡住，表现为“拖拽缩放三维地图不动”。有在线底图时先
        构建不含在线底图的本地场景并立刻显示，再在后台补在线底图；构建结果
        通过队列回到界面线程再上传纹理，旧场景在构建期间继续可操作。
        """
        if not self.isVisible() and self._model is None:
            self._dirty = True
            return
        self._dirty = False
        self._build_gen += 1
        gen = self._build_gen
        layers = list(self._layers)
        visible = dict(self._visible)
        fallback = self._fallback_extent
        has_online = any(
            getattr(l, "online", None) and visible.get(getattr(l, "id", ""), True)
            for l in layers)
        work_queue: queue.Queue = queue.Queue()
        self._build_queue = work_queue
        self._set_loading(True, "正在构建三维场景…")
        # 首次进入时先放一个空球体占位，构建期间拖拽/滚轮立刻能看到球体在转，
        # 不会停在空白或上一帧二维地图上；本地场景/在线底图随后替换。
        if has_online and self._model is None and self._fallback_extent is not None:
            try:
                placeholder = build_scene(
                    [], {}, fallback_extent=self._fallback_extent,
                    include_online=False)
            except Exception:  # noqa: BLE001
                placeholder = None
            if placeholder is not None:
                self._apply_scene(placeholder)
                if self._model is not None:
                    self._set_loading(True, "正在构建三维场景…")
                    self.statusMessage.emit("三维场景：正在准备本地场景…")
        self._build_poll.start()

        def work() -> None:
            phases = (False, True) if has_online else (True,)
            for index, include_online in enumerate(phases):
                last = index == len(phases) - 1
                try:
                    scene = build_scene(layers, visible, fallback_extent=fallback,
                                        include_online=include_online)
                    work_queue.put((gen, scene, None, last))
                except Exception as e:  # noqa: BLE001  三维失败不能拖垮主界面
                    work_queue.put((gen, None, str(e), last))

        threading.Thread(target=work, name="dsh-3d-build", daemon=True).start()

    def _poll_build(self) -> None:
        q = self._build_queue
        if q is None:
            self._build_poll.stop()
            return
        finished = False
        while True:
            try:
                gen, scene, error, last = q.get_nowait()
            except queue.Empty:
                break
            if gen != self._build_gen:
                self._build_poll.stop()
                self._build_queue = None
                return
            if last:
                finished = True
                self._set_loading(False)
                if scene is None and error and self._model is not None:
                    # 本地场景已经显示出来了，只是在线底图这一阶段失败：
                    # 保留本地三维，不要把已有画面清空。
                    self.statusMessage.emit(f"三维场景在线底图加载失败：{error}")
                else:
                    self._apply_scene(scene, error)
            else:
                self._set_loading(True, "正在加载在线底图…")
                self._apply_scene(scene, error)
                if self._model is not None:
                    self.statusMessage.emit(
                        "三维场景：本地场景已显示 · 在线底图加载中…")
            if finished:
                break
        if finished:
            self._build_poll.stop()
            self._build_queue = None

    def rebuild(self) -> None:
        # 同步重建会让之前排队的异步结果失效。
        self._build_gen += 1
        self._build_poll.stop()
        self._build_queue = None
        if not self.isVisible() and self._model is None:
            self._dirty = True
            return
        self._dirty = False
        self._set_loading(True, "正在构建三维场景…")
        error = None
        try:
            scene = build_scene(self._layers, self._visible,
                                fallback_extent=self._fallback_extent)
        except Exception as e:  # noqa: BLE001  三维失败不能拖垮主界面
            scene = None
            error = str(e)
        self._set_loading(False)
        self._apply_scene(scene, error)

    def _apply_scene(self, scene, error: str | None = None) -> None:
        if scene is None:
            self._model = None
            self._index_count = 0
            self._globe_count = 0
            self._fitted = False
            self._camera_globe = False
            self._sub.setText("高程源：—")
            self._hint.setText("左键平移 · 右键旋转 · 滚轮缩放 · 双击复位")
            self._exag_slider.setEnabled(True)
            if error:
                self.statusMessage.emit(f"三维场景构建失败：{error}")
            else:
                self.statusMessage.emit("三维场景：没有可显示的图层")
            self._repaint_now()
            return
        old_extent = self._camera_extent
        old_globe = self._camera_globe
        self._model = scene
        self._camera_extent = tuple(round(v, 7) for v in scene.extent)
        self._camera_globe = scene.globe is not None and not scene.local_patch
        self._mesh_dirty = True
        self._globe_mesh_dirty = True
        self._tex_dirty = True
        self._globe_tex_dirty = True
        if (old_extent != self._camera_extent or old_globe != self._camera_globe
                or not self._fitted):
            self._fitted = False
            self._fit_if_needed(force=True)
        self._update_hud_values()
        if scene.globe is not None and not scene.local_patch:
            self._hint.setText("左键旋转 · 滚轮缩放 · 双击复位")
            self._exag_slider.setEnabled(False)
            self.statusMessage.emit("三维场景：全球球体 · 相机已就绪")
        elif scene.globe is not None:
            self._hint.setText("左键旋转 · 滚轮缩放 · 双击复位")
            self._exag_slider.setEnabled(True)
            self.statusMessage.emit("三维场景：地球底图 + 局部高清贴图 · 相机已就绪")
        else:
            dem = scene.dem_name or "未检测到 DEM（平地）"
            self._hint.setText("左键平移 · 右键旋转 · 滚轮缩放 · 双击复位")
            self._exag_slider.setEnabled(True)
            self.statusMessage.emit(f"三维场景：地形「{dem}」 · 相机已就绪")
        self.sceneBuilt.emit(scene)
        # 场景重建可能发生在一次耗时的二维操作之后；强制同步绘制一帧，
        # 确保切回三维时不会把上一帧二维地图当成三维背景留着。
        self._repaint_now()

    def _set_loading(self, on: bool, text: str = "") -> None:
        if not hasattr(self, "_loading"):
            return
        if on:
            self._loading.setText(text)
            self._loading.show()
            self._loading.raise_()
            self.repaint()
        else:
            self._loading.hide()

    # ------------------------------------------------------------------ 相机
    def _scene_radius(self) -> float:
        if self._model is None:
            return 10000.0
        if self._model.globe is not None and not self._model.local_patch:
            return max(1.0, float(self._model.globe.radius))
        t = self._model.terrain
        dx = float(np.max(np.abs(t.x))) if t.x.size else 0.0
        dy = float(np.max(np.abs(t.y))) if t.y.size else 0.0
        dz = 0.5 * (t.zmax - t.zmin) * self._exag
        return max(100.0, math.sqrt(dx * dx + dy * dy + dz * dz))

    def _fit_if_needed(self, force: bool = False) -> None:
        if self._model is None:
            return
        if force:
            self._globe_view = False
        if self._is_globe():
            if not force and self._fitted:
                return
            g = self._model.globe
            x0, y0, x1, y1 = self._model.extent
            lon = 0.5 * (x0 + x1)
            lat = 0.5 * (y0 + y1)
            self._target = QVector3D(0.0, 0.0, 0.0)
            self._yaw = (lon + 90.0) % 360.0
            lo, hi = self._pitch_limits()
            self._pitch = max(lo, min(hi, lat))
            # 默认太阳放在可见半球的上方偏侧，否则球体正对镜头的一面可能正好
            # 是夜半球，贴图会黑成一片。用户仍可用「方位/高度」滑块调整。
            self._sun_az = (90.0 - lon - 35.0) % 360.0
            self._sun_alt = max(10.0, min(75.0, lat + 15.0))
            self._distance = (float(g.radius)
                              / math.sin(math.radians(self._fov * 0.5)) * 1.12)
            self._fitted = True
            return
        if not force and self._fitted:
            # 垂直夸张变了：目标高度要跟着调整，否则山体会跑出视野中心。
            # 但“看全球”时相机目标是球心，不能被拉回局部地表。
            if self._globe_view:
                return
            t = self._model.terrain
            self._target.setZ(0.5 * (t.zmin + t.zmax) * self._exag)
            return
        t = self._model.terrain
        self._target = QVector3D(0.0, 0.0, 0.5 * (t.zmin + t.zmax) * self._exag)
        r = self._scene_radius()
        self._distance = r / math.sin(math.radians(self._fov * 0.5)) * 0.80
        self._pitch = 20.0
        self._yaw = 0.0
        self._fitted = True

    def _camera_basis(self):
        yaw = math.radians(self._yaw)
        lo, hi = self._pitch_limits()
        pitch = math.radians(max(lo, min(hi, self._pitch)))
        direction = QVector3D(math.cos(pitch) * math.sin(yaw),
                              -math.cos(pitch) * math.cos(yaw),
                              math.sin(pitch))
        eye = self._target + direction * self._distance
        forward = (self._target - eye).normalized()
        right = QVector3D.crossProduct(forward, QVector3D(0.0, 0.0, 1.0)).normalized()
        up = QVector3D.crossProduct(right, forward).normalized()
        return eye, forward, right, up

    def _sun_vector(self) -> QVector3D:
        az = math.radians(self._sun_az)
        alt = math.radians(self._sun_alt)
        return QVector3D(math.sin(az) * math.cos(alt),
                         math.cos(az) * math.cos(alt),
                         math.sin(alt)).normalized()

    # ------------------------------------------------------------------ GL
    def initializeGL(self):
        try:
            self._gl_fns = self.context().functions()
            # 上下文销毁前清理 GL 对象（此时上下文仍是 current 的，纹理析构不会报警告）
            try:
                self.context().aboutToBeDestroyed.connect(self._release_gl)
            except Exception:  # noqa: BLE001
                pass
            self._terrain_prog = self._make_program(TERRAIN_VS, TERRAIN_FS)
            self._sky_prog = self._make_program(SKY_VS, SKY_FS)
            self._terrain_vao = QOpenGLVertexArrayObject(self)
            if not self._terrain_vao.create():
                raise RuntimeError("无法创建 VAO")
            self._sky_vao = QOpenGLVertexArrayObject(self)
            self._sky_vao.create()
            self._ground_vao = QOpenGLVertexArrayObject(self)
            self._ground_vao.create()
            self._globe_vao = QOpenGLVertexArrayObject(self)
            self._globe_vao.create()
            self._vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            self._vbo.create()
            self._ground_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            self._ground_vbo.create()
            self._globe_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            self._globe_vbo.create()
            self._ibo = QOpenGLBuffer(QOpenGLBuffer.Type.IndexBuffer)
            self._ibo.create()
            gl = self._gl_fns
            gl.glEnable(GL_DEPTH_TEST)
            gl.glDepthFunc(GL_LEQUAL)
            gl.glDisable(GL_CULL_FACE)
            gl.glClearColor(0.52, 0.62, 0.72, 1.0)
            # 上下文可能被 Qt 重建：新 VAO/VBO 是空的，必须把网格和贴图重新上传
            self._mesh_dirty = True
            self._tex_dirty = True
            self._gl_ok = True
            self._gl_error = ""
        except Exception as e:  # noqa: BLE001
            self._gl_ok = False
            self._gl_error = str(e)
            self.statusMessage.emit(f"三维渲染初始化失败：{e}")
            self.glFailed.emit(str(e))

    def _make_program(self, vs: str, fs: str) -> QOpenGLShaderProgram:
        prog = QOpenGLShaderProgram(self)
        if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vs):
            raise RuntimeError("顶点着色器编译失败：" + prog.log())
        if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fs):
            raise RuntimeError("片元着色器编译失败：" + prog.log())
        if not prog.link():
            raise RuntimeError("着色器链接失败：" + prog.log())
        return prog

    def _upload_mesh(self) -> None:
        model = self._model
        if model is None:
            self._index_count = 0
            self._globe_count = 0
            return
        # 纯全球球体：球面网格就是主网格。
        if model.globe is not None and not model.local_patch:
            verts, idx = model.globe.mesh()
            self._index_count = self._fill_mesh_vao(self._terrain_vao,
                                                    self._vbo, verts, idx)
            self._globe_count = 0
        elif model.globe is not None:
            # 全球底图 + 局部高清贴图：局部地形按经纬度贴到球面上。
            x0, y0, x1, y1 = model.extent
            verts, idx = model.globe.mesh(0.5 * (x0 + x1), 0.5 * (y0 + y1))
            self._globe_count = self._fill_mesh_vao(self._globe_vao,
                                                    self._globe_vbo, verts, idx)
            verts, idx = model.terrain.globe_mesh(
                model.globe.radius, model.terrain.extent, self._exag,
                offset=60.0)
            self._index_count = self._fill_mesh_vao(self._terrain_vao,
                                                    self._vbo, verts, idx)
        else:
            verts, idx = model.terrain.mesh(self._exag)
            self._index_count = self._fill_mesh_vao(self._terrain_vao,
                                                    self._vbo, verts, idx)
            self._globe_count = 0
        self._mesh_dirty = False
        self._globe_mesh_dirty = False

    def _fill_mesh_vao(self, vao, vbo, verts, idx) -> int:
        # PySide6 的 glDrawElements 对索引指针（void*）的绑定有 bug，
        # 永远报 "wrong argument values"；这里直接把索引展开成三角顶点列表，
        # 走 glDrawArrays。256×256 网格多出约 14MB 顶点，换来的是稳定。
        draw = verts[idx]
        vbo.bind()
        vbo.allocate(draw.tobytes(), draw.nbytes)
        vao.bind()
        vbo.bind()
        prog = self._terrain_prog
        prog.bind()
        prog.enableAttributeArray(0)
        prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, VERTEX_STRIDE)
        prog.enableAttributeArray(1)
        prog.setAttributeBuffer(1, GL_FLOAT, 12, 3, VERTEX_STRIDE)
        prog.enableAttributeArray(2)
        prog.setAttributeBuffer(2, GL_FLOAT, 24, 2, VERTEX_STRIDE)
        prog.enableAttributeArray(3)
        prog.setAttributeBuffer(3, GL_FLOAT, 32, 1, VERTEX_STRIDE)
        prog.release()
        vao.release()
        vbo.release()
        return int(draw.shape[0])

    def _upload_ground(self) -> None:
        """铺一块比地形大很多的地面，并给地形边界补一圈落到地面的垂直裙边。

        这块面只用来接住视线和雾；颜色走地形着色器里「无 DEM 无贴图」的分支。
        裙边用同一分支，地形就不会像一块悬空的布。
        """
        model = self._model
        if model is None or model.globe is not None:
            self._ground_count = 0
            return
        t = model.terrain
        radius = self._scene_radius()
        z = t.zmin * self._exag - max(1.0, radius * 0.002)
        r = max(1.0, radius) * 22.0
        quad = np.array([
            -r, -r, z, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0,
             r, -r, z, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0,
             r,  r, z, 0.0, 0.0, 1.0, 1.0, 1.0, 0.0,
            -r, -r, z, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0,
             r,  r, z, 0.0, 0.0, 1.0, 1.0, 1.0, 0.0,
            -r,  r, z, 0.0, 0.0, 1.0, 0.0, 1.0, 0.0,
        ], dtype=np.float32).reshape(-1, 9)
        # 地形四周落到这块地面上的裙边；否则高差处的边界会悬在空中。
        skirt = t.skirt_mesh(self._exag, z)
        if skirt.size:
            quad = np.vstack([quad, skirt]).astype(np.float32)
        self._ground_vbo.bind()
        self._ground_vbo.allocate(quad.tobytes(), quad.nbytes)
        self._ground_vao.bind()
        self._ground_vbo.bind()
        prog = self._terrain_prog
        prog.bind()
        prog.enableAttributeArray(0)
        prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, VERTEX_STRIDE)
        prog.enableAttributeArray(1)
        prog.setAttributeBuffer(1, GL_FLOAT, 12, 3, VERTEX_STRIDE)
        prog.enableAttributeArray(2)
        prog.setAttributeBuffer(2, GL_FLOAT, 24, 2, VERTEX_STRIDE)
        prog.enableAttributeArray(3)
        prog.setAttributeBuffer(3, GL_FLOAT, 32, 1, VERTEX_STRIDE)
        prog.release()
        self._ground_vao.release()
        self._ground_vbo.release()
        self._ground_count = int(quad.shape[0])

    def _upload_texture(self) -> None:
        for attr in ("_texture", "_globe_texture"):
            tex = getattr(self, attr, None)
            if tex is not None:
                try:
                    tex.destroy()
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, None)
        model = self._model
        if model is None:
            self._tex_dirty = False
            self._globe_tex_dirty = False
            return
        pure = model.globe is not None and not model.local_patch
        if model.drape is not None and not model.drape.isNull():
            self._texture = self._make_texture(model.drape, repeat=pure)
        if model.globe is not None and model.local_patch:
            if model.globe_drape is not None and not model.globe_drape.isNull():
                self._globe_texture = self._make_texture(model.globe_drape,
                                                          repeat=True)
        self._tex_dirty = False
        self._globe_tex_dirty = False

    def _make_texture(self, img: QImage, repeat: bool) -> QOpenGLTexture:
        # QImage 第 0 行在北；这里翻转成 v=0 在南，和网格 UV 对齐。
        # 先转成非预乘 RGBA：贴图里的半透明填充/描边在着色器里按 alpha 混到高程底色上，
        # 用预乘 RGB 会再乘一次 alpha，半透明区域会发暗。
        qimg = img.convertToFormat(QImage.Format_RGBA8888).mirrored(False, True)
        tex = QOpenGLTexture(qimg, QOpenGLTexture.MipMapGeneration.GenerateMipMaps)
        tex.setMinificationFilter(QOpenGLTexture.Filter.LinearMipMapLinear)
        tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
        # 球面经度在 ±180° 接缝，横向重复采样才不会出现一条缝；局部地形仍夹边。
        tex.setWrapMode(QOpenGLTexture.WrapMode.Repeat if repeat
                        else QOpenGLTexture.WrapMode.ClampToEdge)
        return tex

    def paintGL(self):
        if not self._gl_ok:
            return
        gl = self._gl_fns
        if gl is None:
            return
        self._paint_count += 1
        try:
            if self._model is not None and self._mesh_dirty:
                self._upload_mesh()
                self._upload_ground()
            if self._tex_dirty:
                self._upload_texture()
        except Exception as e:  # noqa: BLE001
            self._gl_error = str(e)
            self.statusMessage.emit(f"三维网格上传失败：{e}")
            self._gl_ok = False
            self.glFailed.emit(str(e))
            return

        dpr = self.devicePixelRatioF()
        w = max(1, int(self.width() * dpr))
        h = max(1, int(self.height() * dpr))
        gl.glViewport(0, 0, w, h)
        gl.glClearColor(0.52, 0.62, 0.72, 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        gl.glEnable(GL_DEPTH_TEST)

        if self._model is None:
            return
        globe = self._has_globe()
        pure = self._is_globe()
        eye, forward, right, up = self._camera_basis()
        radius = self._scene_radius()
        near = max(0.5, self._distance * 0.003)
        far = max(near + 1000.0, self._distance + radius * 32.0)
        proj = QMatrix4x4()
        proj.perspective(self._fov, w / max(1, h), near, far)
        view = QMatrix4x4()
        view.lookAt(eye, self._target, QVector3D(0.0, 0.0, 1.0))
        vp = proj * view
        sun = self._sun_vector()

        # 1) 天空：无深度写入，避免挡住地形
        gl.glDisable(GL_DEPTH_TEST)
        gl.glDepthMask(False)
        try:
            self._sky_prog.bind()
            _uniform(self._sky_prog, "uCamRight", right)
            _uniform(self._sky_prog, "uCamUp", up)
            _uniform(self._sky_prog, "uCamForward", forward)
            _uniform(self._sky_prog, "uSunDir", sun)
            _uniform(self._sky_prog, "uTanHalfFov",
                     math.tan(math.radians(self._fov * 0.5)))
            _uniform(self._sky_prog, "uAspect", w / max(1, h))
            # 纯球体和「球体 + 局部贴图」都在太空背景下；只有没有球体的局部地形用天空渐变。
            _uniform(self._sky_prog, "uGlobe", 1 if globe else 0)
            self._sky_vao.bind()
            gl.glDrawArrays(GL_TRIANGLES, 0, 3)
            self._sky_vao.release()
            self._sky_prog.release()
        finally:
            gl.glDepthMask(True)
            gl.glEnable(GL_DEPTH_TEST)

        # 2) 地面 + 地形（球体模式下画球面网格；混合模式先画全球底图再画局部高清贴图）
        if self._index_count <= 0 and self._globe_count <= 0:
            return
        gl.glDisable(GL_CULL_FACE)
        prog = self._terrain_prog
        prog.bind()
        _uniform(prog, "uMVP", vp)
        _uniform(prog, "uSunDir", sun)
        _uniform(prog, "uCamPos", eye)
        _uniform(prog, "uTexOpacity", 1.0)
        _uniform(prog, "uFogColor", QVector3D(0.76, 0.84, 0.88))

        def draw_vao(vao, count, tex, has_dem):
            if count <= 0:
                return
            _uniform(prog, "uHasDem", 1 if has_dem else 0)
            _uniform(prog, "uHasTex", 1 if tex is not None else 0)
            _uniform(prog, "uFogDensity", 0.0 if globe else 0.14 / max(1.0, radius))
            if tex is not None:
                tex.bind(0)
                _uniform(prog, "uTex", 0)
            vao.bind()
            gl.glDrawArrays(GL_TRIANGLES, 0, count)
            vao.release()
            if tex is not None:
                tex.release()

        if not globe:
            # 局部地形：地面无贴图、无高程，铺在地形下方向远处延伸。
            if self._ground_count > 0:
                _uniform(prog, "uHasDem", 0)
                _uniform(prog, "uHasTex", 0)
                _uniform(prog, "uFogDensity", 0.14 / max(1.0, radius))
                self._ground_vao.bind()
                gl.glDrawArrays(GL_TRIANGLES, 0, self._ground_count)
                self._ground_vao.release()
            draw_vao(self._terrain_vao, self._index_count, self._texture,
                     bool(self._model.terrain.has_dem))
        elif pure:
            draw_vao(self._terrain_vao, self._index_count, self._texture, False)
        else:
            # 球体底图（全球在线底图）在下，局部高清地形/矢量贴图在上。
            draw_vao(self._globe_vao, self._globe_count, self._globe_texture, False)
            draw_vao(self._terrain_vao, self._index_count, self._texture,
                     bool(self._model.terrain.has_dem))
        prog.release()

    # ------------------------------------------------------------------ 交互
    def mousePressEvent(self, e):  # noqa: N802
        self.setFocus()
        self._drag = e.button()
        self._last_pos = e.position()
        self._drag_moved = 0
        e.accept()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is None:
            super().mouseMoveEvent(e)
            return
        pos = e.position()
        dx = pos.x() - self._last_pos.x()
        dy = pos.y() - self._last_pos.y()
        self._last_pos = pos
        self._drag_moved += abs(dx) + abs(dy)
        if (self._drag == Qt.MouseButton.LeftButton
                and not (e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                and not self._has_globe()):
            # 无球体的局部地形：左键拖动平移，右键/中键拖动旋转和俯仰
            _eye, _fwd, right, up = self._camera_basis()
            scale = self._distance * 0.0012
            self._target += right * (-dx * scale)
            self._target += up * (dy * scale)
        else:
            # 球体：左键也旋转，绕着球心转；右键/中键同理。
            self._yaw -= dx * 0.28
            lo, hi = self._pitch_limits()
            self._pitch = max(lo, min(hi, self._pitch + dy * 0.22))
        self._repaint_now()
        e.accept()

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None
        e.accept()

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        self.reset_view()
        e.accept()

    def wheelEvent(self, e):  # noqa: N802
        steps = e.angleDelta().y() / 120.0
        self._distance = self._distance * (0.88 ** steps)
        self._clamp_distance()
        self._repaint_now()
        self.viewChanged.emit()
        e.accept()

    def keyPressEvent(self, e):  # noqa: N802
        key = e.key()
        if key in (Qt.Key.Key_Home,):
            self.reset_view()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_A):
            self._yaw -= 4.0
            self._repaint_now()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_D):
            self._yaw += 4.0
            self._repaint_now()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_W):
            _lo, hi = self._pitch_limits()
            self._pitch = min(hi, self._pitch + 3.0)
            self._repaint_now()
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_S):
            lo, hi = self._pitch_limits()
            self._pitch = max(lo, self._pitch - 3.0)
            self._repaint_now()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._distance *= 0.88
            self._clamp_distance()
            self._repaint_now()
        elif key == Qt.Key.Key_Minus:
            self._distance *= 1.14
            self._clamp_distance()
            self._repaint_now()
        else:
            super().keyPressEvent(e)
            return
        e.accept()

    # ------------------------------------------------------------------ 边框
    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._paint_seen = self._paint_count
        self._paint_stall = 0
        self._paint_watch.start()
        if self._dirty:
            QTimer.singleShot(0, self._rebuild_dispatch)
        else:
            self._repaint_now()

    def hideEvent(self, e):  # noqa: N802
        self._paint_watch.stop()
        super().hideEvent(e)

    def _watch_paint(self) -> None:
        if not self.isVisible():
            return
        # 最小化/切到别的窗口时 Qt 本来就不会继续送绘制事件，这不是故障。
        if self.window() is None or not self.window().isActiveWindow():
            self._paint_seen = self._paint_count
            self._paint_stall = 0
            return
        if self._model is None or self._loading.isVisible():
            self._paint_seen = self._paint_count
            self._paint_stall = 0
            return
        if self._paint_count != self._paint_seen:
            self._paint_seen = self._paint_count
            self._paint_stall = 0
            return
        self._paint_stall += 1
        if self._paint_stall == 2:
            self._repaint_now()
        elif self._paint_stall >= 4:
            self._paint_stall = 0
            self.glFailed.emit("三维视图长时间未完成绘制")

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._place_hud()

    def shutdown(self) -> None:
        """主窗口退出时显式释放 GL 资源（纹理析构必须在上下文 current 时做）。"""
        self._release_gl()

    def closeEvent(self, e):  # noqa: N802
        self._release_gl()
        super().closeEvent(e)

    def _release_gl(self):
        if not self._gl_ok:
            return
        try:
            if self.context() is not None and self.context().isValid():
                self.makeCurrent()
                for attr in ("_texture", "_globe_texture", "_vbo", "_ground_vbo",
                             "_globe_vbo", "_ibo", "_terrain_vao", "_sky_vao",
                             "_ground_vao", "_globe_vao",
                             "_terrain_prog", "_sky_prog"):
                    obj = getattr(self, attr, None)
                    if obj is None:
                        continue
                    try:
                        if hasattr(obj, "destroy"):
                            obj.destroy()
                        elif hasattr(obj, "deleteLater"):
                            obj.deleteLater()
                    except Exception:  # noqa: BLE001
                        pass
                    setattr(self, attr, None)
                self.doneCurrent()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ HUD
    def _build_hud(self):
        self._hud = QFrame(self)
        self._hud.setObjectName("scene3dHud")
        self._hud.setStyleSheet(
            "QFrame#scene3dHud{background:rgba(248,246,240,235);"
            "border:1px solid #d8d2bf;border-radius:9px;}"
            "QLabel#scene3dTitle{font-weight:600;color:#26251f;}"
            "QLabel#scene3dHint{color:#6f6c64;}"
            "QLabel#scene3dVal{color:#3f3d36;}"
            "QPushButton#scene3dReset{background:#f2efe6;border:1px solid #d8d2bf;"
            "border-radius:5px;padding:3px 10px;color:#3f3d36;}"
            "QPushButton#scene3dReset:hover{background:#e9e3d3;}")
        vl = QVBoxLayout(self._hud)
        vl.setContentsMargins(11, 9, 11, 10)
        vl.setSpacing(5)

        self._title = QLabel("三维场景")
        self._title.setObjectName("scene3dTitle")
        vl.addWidget(self._title)

        self._sub = QLabel("高程源：—")
        self._sub.setObjectName("scene3dHint")
        self._sub.setWordWrap(True)
        vl.addWidget(self._sub)

        self._hint = QLabel("左键平移 · 右键旋转 · 滚轮缩放 · 双击复位")
        self._hint.setObjectName("scene3dHint")
        self._hint.setWordWrap(True)
        vl.addWidget(self._hint)

        def slider_row(label, lo, hi, val):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            lab = QLabel(label)
            lab.setObjectName("scene3dHint")
            lab.setFixedWidth(50)
            row.addWidget(lab)
            s = QSlider(Qt.Orientation.Horizontal)
            s.setRange(lo, hi)
            s.setValue(val)
            s.setFixedWidth(132)
            row.addWidget(s)
            v = QLabel("")
            v.setObjectName("scene3dVal")
            v.setFixedWidth(48)
            row.addWidget(v)
            vl.addLayout(row)
            return s, v

        self._exag_slider, self._exag_val = slider_row("夸张", 2, 100, 20)
        self._exag_slider.setToolTip("垂直夸张：把高程按倍数放大，便于看清地形起伏")
        self._exag_slider.valueChanged.connect(
            lambda v: self.set_vertical_exaggeration(v / 10.0))

        self._az_slider, self._az_val = slider_row("方位", 0, 359, 135)
        self._az_slider.setToolTip("太阳方位角（0°=北，顺时针）")
        self._az_slider.valueChanged.connect(
            lambda v: self.set_sun(v, self._sun_alt))

        self._alt_slider, self._alt_val = slider_row("高度", 2, 88, 42)
        self._alt_slider.setToolTip("太阳高度角（越高阴影越短）")
        self._alt_slider.valueChanged.connect(
            lambda v: self.set_sun(self._sun_az, v))

        btn = QPushButton("重置视角")
        btn.setObjectName("scene3dReset")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(self.reset_view)
        globe_btn = QPushButton("看全球")
        globe_btn.setObjectName("scene3dReset")
        globe_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        globe_btn.setToolTip("把相机拉到能看到整个地球的位置")
        globe_btn.clicked.connect(self.fit_global_view)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(btn)
        row.addWidget(globe_btn)
        row.addStretch(1)
        vl.addLayout(row)
        self._globe_btn = globe_btn

        self._loading = QLabel("", self)
        self._loading.setObjectName("scene3dLoading")
        self._loading.setStyleSheet(
            "QLabel#scene3dLoading{background:rgba(30,30,28,190);color:#f7f5ee;"
            "border-radius:8px;padding:10px 18px;font-size:13px;}")
        self._loading.move(12, 12)
        self._loading.hide()
        self._update_hud_values()

    def _update_hud_values(self):
        self._exag_val.setText(f"{self._exag:.1f}×")
        self._az_val.setText(f"{int(round(self._sun_az))}°")
        self._alt_val.setText(f"{int(round(self._sun_alt))}°")
        try:
            self._exag_slider.blockSignals(True)
            self._exag_slider.setValue(int(round(self._exag * 10)))
            self._exag_slider.blockSignals(False)
            self._az_slider.blockSignals(True)
            self._az_slider.setValue(int(round(self._sun_az)) % 360)
            self._az_slider.blockSignals(False)
            self._alt_slider.blockSignals(True)
            self._alt_slider.setValue(int(round(self._sun_alt)))
            self._alt_slider.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        if self._model is not None:
            if self._is_globe():
                self._sub.setText("场景：全球球体 · 未检测到 DEM")
            elif self._model.globe is not None:
                self._sub.setText("基础：地球 · "
                                  + (self._model.dem_name or "局部高清贴图"))
            else:
                self._sub.setText("高程源："
                                  + (self._model.dem_name or "未检测到 DEM（平地）"))
        # 纯球体时“重置视角”本身就会回到全球；只有球面局部贴图模式
        # 才需要额外的“看全球”，否则用户很容易在放大后找不到球体。
        self._globe_btn.setVisible(
            self._model is not None and self._model.globe is not None
            and self._model.local_patch)

    def _place_hud(self):
        if not hasattr(self, "_hud"):
            return
        self._hud.adjustSize()
        self._hud.move(12, 12)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()
