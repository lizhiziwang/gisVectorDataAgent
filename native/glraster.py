"""离屏 GL 画布：把一帧画进显存 FBO 再读回 QImage（地图的 GPU 渲染后端）。

为什么单开一个模块：设置面板要问「这台机器能不能用 GPU / OpenGL」，那只是
一次**探测**，不该为了它把整条渲染管线（rasterview / labels / proj …）import
进来；而真正画图的部分又只是「一块 FBO + 一个 QPainter」，和地图逻辑无关。

用法（**建和画必须在同一个线程里**：Qt 的 GL 上下文不能跨线程同时 current）：

    t = GLTarget(w, h, dpr)
    if t.ok:
        img = t.paint(lambda p, snap: draw(p))   # snap() 取当前 FBO 内容

`paint()` 失败（没有 OpenGL 驱动、offscreen 平台、远程桌面、显卡被禁用）
时返回 None，调用方退回 CPU 光栅 —— 一次失败不能变成长达一帧的错误循环。

实测结论见 `tools/perf_backend.py`：把几何先映射成设备坐标之后，GPU 与 CPU
**基本持平**（纯线要素偶尔略快；面和点慢 0~45%，因为 QPainter 在 GL 上要把面
三角化成 stencil，大量小面/点等于把描边开销换成了三角化开销）。所以默认后端
仍是 CPU，GPU 只作为可选项。

**关键约束（踩过的坑）**：GL 的顶点是 float32，而地图的 painter 变换是
「比例尺 ~1e6 + 平移 ~1e6」，直接 `p.translate(tx,ty); p.scale(s,s)` 画世界坐标，
顶点会落到 1e8 量级、float32 只剩十几像素分辨率 —— 面被画成一整块实色，线糊成
一大片。所以调用方必须用 `QTransform` 在 Python（double）里把路径映射成设备坐标，
让 painter 保持单位矩阵（见 `mapview._paint_layer(..., xf=)`）。
"""
from __future__ import annotations

try:  # QtOpenGL 是独立模块；有的发行版/环境里没有
    from PySide6.QtCore import QRectF, QSize, Qt
    from PySide6.QtGui import (QOffscreenSurface, QOpenGLContext, QPainter,
                               QSurfaceFormat)
    from PySide6.QtOpenGL import (QOpenGLFramebufferObject,
                                  QOpenGLFramebufferObjectFormat,
                                  QOpenGLPaintDevice)
    HAS_QT_GL = True
    WHY_NO_GL = ""
except Exception as e:      # noqa: BLE001  —— 没模块就永远只走 CPU
    HAS_QT_GL = False
    WHY_NO_GL = f"没有 QtOpenGL 模块（{e}）"

#: 探测结果只算一次（建上下文要几十毫秒，别每次开设置都算）
_PROBE: dict[str, object] = {"tried": False, "ok": False, "why": ""}


class GLTarget:
    """一块离屏 GL 画布（上下文 + 离屏 surface + FBO）。

    尺寸用**设备像素**（w×dpr），painter 的逻辑坐标仍是 w×h —— 和 CPU 那条
    路（QImage + setDevicePixelRatio）完全一致，所以上层绘制代码不用改。
    """

    def __init__(self, w: int, h: int, dpr: float = 1.0) -> None:
        self.w = max(1, int(w))
        self.h = max(1, int(h))
        self.dpr = float(dpr or 1.0) or 1.0
        self.ok = False
        self.why = WHY_NO_GL or "没有 QtOpenGL 模块"
        self.ctx = None
        self.surf = None
        self.fbo = None
        if not HAS_QT_GL:
            return
        self.why = ""
        self._ensure()
        self.ok = self.fbo is not None

    # ------------------------------------------------------------------ 建
    def _ensure(self) -> bool:
        """上下文/surface 建一次；FBO 按当前尺寸建（视口变了就重建）。"""
        pw = max(1, int(self.w * self.dpr))
        ph = max(1, int(self.h * self.dpr))
        try:
            if self.ctx is None:
                fmt = QSurfaceFormat()
                # 离屏 surface 只负责让上下文 current，采样在绘图 FBO 中开启。
                fmt.setSamples(0)
                self.ctx = QOpenGLContext()
                self.ctx.setFormat(fmt)
                if not self.ctx.create():
                    self.why = "建不出 OpenGL 上下文（没有驱动 / 远程桌面 / offscreen 平台）"
                    self.ctx = None
                    return False
                self.surf = QOffscreenSurface()
                self.surf.setFormat(self.ctx.format())
                self.surf.create()
                if not self.surf.isValid():
                    self.why = "离屏 surface 不可用"
                    self.surf = None
                    self.ctx = None
                    return False
            if not self.ctx.makeCurrent(self.surf):
                self.why = "GL 上下文 makeCurrent 失败"
                return False
            if self.fbo is None or self.fbo.width() != pw or self.fbo.height() != ph:
                f = QOpenGLFramebufferObjectFormat()
                f.setAttachment(QOpenGLFramebufferObject.CombinedDepthStencil)
                # OpenGL 画笔的抗锯齿需要多采样目标。驱动可以降低实际采样数。
                self.fbo = None
                for samples in (4, 2):
                    f.setSamples(samples)
                    candidate = QOpenGLFramebufferObject(pw, ph, f)
                    if candidate.isValid() and candidate.format().samples() >= 2:
                        self.fbo = candidate
                        break
                if self.fbo is None:
                    self.why = "无法创建多采样 OpenGL 帧缓冲"
                    return False
        except Exception as e:      # noqa: BLE001  驱动异常一律当不可用
            self.why = f"GL 初始化失败（{e}）"
            self.fbo = None
            return False
        return True

    def resize(self, w: int, h: int, dpr: float = 1.0) -> None:
        """视口变了：记下新尺寸，下次 paint() 时重建 FBO。"""
        self.w = max(1, int(w))
        self.h = max(1, int(h))
        self.dpr = float(dpr or 1.0) or 1.0

    # ------------------------------------------------------------------ 画
    def paint(self, draw) -> "QImage | None":
        """把 `draw(p, snap)` 画进 FBO，返回读回的 QImage（失败返回 None）。

        `snap()` 只在绘制过程中有效：读一次当前 FBO 内容，用来发流式中间帧。
        """
        if not HAS_QT_GL or not self._ensure():
            return None
        img = None
        try:
            self.fbo.bind()
            dev = QOpenGLPaintDevice(
                QSize(max(1, int(self.w * self.dpr)), max(1, int(self.h * self.dpr))))
            dev.setDevicePixelRatio(self.dpr)
            p = QPainter(dev)
            try:
                p.setRenderHint(QPainter.Antialiasing, True)
                p.setRenderHint(QPainter.SmoothPixmapTransform, False)
                # FBO 是**复用**的：上一次画的内容还留在里面，必须先清成透明。
                # 不清的话「上一层的图 + 这一层」会叠在一起（实测：上一层那块
                # 实色区域残留到这一层，合成后画面里凭空多出一大块矩形）。
                p.setCompositionMode(QPainter.CompositionMode_Source)
                p.fillRect(QRectF(0.0, 0.0, float(self.w), float(self.h)), Qt.transparent)
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)

                def snapshot_while_painting():
                    # 先提交 QPainter 批处理，再读取并解析 MSAA 中间帧。
                    p.beginNativePainting()
                    try:
                        return self.snapshot()
                    finally:
                        self.fbo.bind()
                        p.endNativePainting()

                draw(p, snapshot_while_painting)
            finally:
                p.end()
            img = self.snapshot()
        except Exception:      # noqa: BLE001  驱动/上下文丢了：交给上层退回 CPU
            self.fbo = None
            return None
        finally:
            if self.fbo is not None:
                self.fbo.release()
        return img

    def snapshot(self) -> "QImage | None":
        """当前 FBO 内容的一份拷贝（必须在 bind + 绘制过程中调用）。"""
        if self.fbo is None:
            return None
        try:
            img = self.fbo.toImage()
        except Exception:      # noqa: BLE001
            return None
        if img is None or img.isNull():
            return None
        img.setDevicePixelRatio(self.dpr)
        return img

    def release(self) -> None:
        """放下 FBO 和上下文（调用方所在线程销毁，避免退出时崩在驱动里）。"""
        self.fbo = None
        self.surf = None
        self.ctx = None


def probe(refresh: bool = False) -> tuple[bool, str]:
    """探测 GPU 后端能不能用：真建一块小 FBO 才算数。返回 `(可用, 原因)`。"""
    if _PROBE["tried"] and not refresh:
        return bool(_PROBE["ok"]), str(_PROBE["why"])
    if not HAS_QT_GL:
        _PROBE.update(tried=True, ok=False, why=WHY_NO_GL)
        return False, WHY_NO_GL
    t = GLTarget(32, 32, 1.0)
    ok = bool(t.ok)
    why = "" if ok else (t.why or "OpenGL 不可用")
    t.release()
    _PROBE.update(tried=True, ok=ok, why=why)
    return ok, why
