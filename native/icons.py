"""工作区里的小图标：用 QPainter 画，不依赖系统主题图标。

系统 `SP_DirIcon` / `SP_FileDialogDetailedView` 在不同 Windows 主题下是
黄色文件夹、绿色小方块，和暖白 + 陶土橙的界面完全不在一个语言里。
这里统一画一套 16px 线性图标：
  · 工作区/分组：文件夹
  · 会话：对话气泡
  · 会话图层：叠片
"""
from __future__ import annotations

from math import cos, radians, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_INK = "#6f6c64"
_MUTED = "#9a968c"
_ACCENT = "#b0522f"
_WARM = "#f1eadb"
_WARM_ACTIVE = "#f6e4d8"


def _pixmap(size: int, draw) -> QPixmap:
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(size / 16.0, size / 16.0)
    draw(p)
    p.end()
    return pm


def _icon(size: int, draw) -> QIcon:
    return QIcon(_pixmap(size, draw))


def folder_icon(size: int = 16, active: bool = False) -> QIcon:
    color = _ACCENT if active else _INK

    def draw(p: QPainter) -> None:
        body = QPainterPath()
        body.moveTo(2.0, 5.0)
        body.lineTo(2.0, 12.0)
        body.quadTo(2.0, 13.3, 3.3, 13.3)
        body.lineTo(12.7, 13.3)
        body.quadTo(14.0, 13.3, 14.0, 12.0)
        body.lineTo(14.0, 6.4)
        body.quadTo(14.0, 5.2, 12.8, 5.2)
        body.lineTo(7.5, 5.2)
        body.lineTo(6.1, 3.4)
        body.quadTo(5.8, 3.0, 5.2, 3.0)
        body.lineTo(3.2, 3.0)
        body.quadTo(2.0, 3.0, 2.0, 4.2)
        body.closeSubpath()
        p.setPen(QPen(QColor(color), 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor(_WARM_ACTIVE if active else _WARM))
        p.drawPath(body)

    return _icon(size, draw)


def session_icon(size: int = 16, active: bool = False) -> QIcon:
    color = _ACCENT if active else _INK

    def draw(p: QPainter) -> None:
        bubble = QPainterPath()
        bubble.addRoundedRect(QRectF(2.2, 2.8, 11.6, 8.8), 2.2, 2.2)
        # 小尾巴：从气泡左下角折出去
        tail = QPainterPath()
        tail.moveTo(5.0, 11.2)
        tail.lineTo(4.3, 14.0)
        tail.lineTo(7.2, 11.6)
        tail.closeSubpath()
        bubble = bubble.united(tail)
        p.setPen(QPen(QColor(color), 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor(_WARM_ACTIVE if active else "#f7f4ec"))
        p.drawPath(bubble)

        p.setPen(QPen(QColor(color), 1.0, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(5.0, 6.2), QPointF(11.0, 6.2))
        p.drawLine(QPointF(5.0, 8.7), QPointF(9.2, 8.7))

    return _icon(size, draw)


def layer_icon(size: int = 16) -> QIcon:
    def draw(p: QPainter) -> None:
        p.setPen(QPen(QColor("#8a6a4f"), 1.05, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor("#f1eadb"))
        # 三张叠片：最上面一张实一点，下面两张只露边
        for dy, fill in ((1.0, QColor("#f1eadb")), (3.4, Qt.NoBrush), (5.8, Qt.NoBrush)):
            poly = QPainterPath()
            poly.moveTo(8.0, 2.1 + dy)
            poly.lineTo(13.6, 5.0 + dy)
            poly.lineTo(8.0, 7.9 + dy)
            poly.lineTo(2.4, 5.0 + dy)
            poly.closeSubpath()
            p.setBrush(fill)
            p.drawPath(poly)

    return _icon(size, draw)


def search_icon(size: int = 14) -> QIcon:
    def draw(p: QPainter) -> None:
        p.setPen(QPen(QColor(_MUTED), 1.25, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QRectF(3.0, 3.0, 7.2, 7.2))
        p.drawLine(QPointF(9.6, 9.6), QPointF(13.0, 13.0))

    return _icon(size, draw)


def db_icon(size: int = 16, color: str = _INK) -> QIcon:
    """数据库：圆柱（顶面 + 柱身 + 前面两道弧）。"""
    def draw(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        body = QRectF(3.2, 1.9, 9.6, 3.2)
        p.setPen(pen)
        p.setBrush(QColor(_WARM))
        p.drawEllipse(body)                       # 顶面
        # 柱身：先填一块矩形，再补左右两条垂线和底部鼓出的半弧
        p.setPen(Qt.NoPen)
        p.drawRect(QRectF(3.2, 3.4, 9.6, 7.6))
        p.setPen(pen)
        p.drawLine(QPointF(3.2, 3.5), QPointF(3.2, 11.0))
        p.drawLine(QPointF(12.8, 3.5), QPointF(12.8, 11.0))
        p.drawArc(QRectF(3.2, 9.4, 9.6, 3.2), 180 * 16, 180 * 16)
        p.drawArc(QRectF(3.2, 6.1, 9.6, 3.0), 180 * 16, 180 * 16)

    return _icon(size, draw)


def grid_icon(size: int = 14, color: str = _INK) -> QIcon:
    """普通表（没有几何列）：外框 + 一横一竖两条格线。"""
    def draw(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(2.4, 3.0, 11.2, 10.0), 1.4, 1.4)
        p.drawLine(QPointF(2.6, 6.2), QPointF(13.4, 6.2))
        p.drawLine(QPointF(6.6, 6.2), QPointF(6.6, 12.8))

    return _icon(size, draw)


def schema_icon(size: int = 14, color: str = _INK) -> QIcon:
    """schema：一个方括号包着两行小横线（区别于文件式的 folder_icon）。"""
    def draw(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(4.2, 2.6), QPointF(2.8, 2.6))
        p.drawLine(QPointF(2.8, 2.6), QPointF(2.8, 13.4))
        p.drawLine(QPointF(2.8, 13.4), QPointF(4.2, 13.4))
        p.drawLine(QPointF(11.8, 2.6), QPointF(13.2, 2.6))
        p.drawLine(QPointF(13.2, 2.6), QPointF(13.2, 13.4))
        p.drawLine(QPointF(13.2, 13.4), QPointF(11.8, 13.4))
        p.drawLine(QPointF(5.8, 6.0), QPointF(10.2, 6.0))
        p.drawLine(QPointF(5.8, 10.0), QPointF(10.2, 10.0))

    return _icon(size, draw)


def plus_icon(size: int = 14, color: str = _INK) -> QIcon:
    def draw(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.35, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(8.0, 3.5), QPointF(8.0, 12.5))
        p.drawLine(QPointF(3.5, 8.0), QPointF(12.5, 8.0))

    return _icon(size, draw)


    return _icon(size, draw)


def chat_collapse_icon(size: int = 15, color: str = _INK) -> QIcon:
    """收起右侧对话面板：两个朝右的尖括号（往右边缘收）。"""
    def draw(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline([QPointF(5.2, 3.8), QPointF(9.0, 8.0), QPointF(5.2, 12.2)])
        p.drawPolyline([QPointF(9.2, 3.8), QPointF(13.0, 8.0), QPointF(9.2, 12.2)])

    return _icon(size, draw)


def chat_expand_icon(size: int = 15, color: str = _INK) -> QIcon:
    """展开右侧对话面板：两个朝左的尖括号。"""
    def draw(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline([QPointF(10.8, 3.8), QPointF(7.0, 8.0), QPointF(10.8, 12.2)])
        p.drawPolyline([QPointF(6.8, 3.8), QPointF(3.0, 8.0), QPointF(6.8, 12.2)])

    return _icon(size, draw)


def flow_icon(size: int = 16, color: str = _INK) -> QIcon:
    """流程设计：两个上游节点汇到一个下游节点（一张小 DAG）。"""
    def draw(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        # 连线先画，节点圆压在上面
        p.drawLine(QPointF(4.6, 5.0), QPointF(11.0, 8.0))
        p.drawLine(QPointF(4.6, 11.0), QPointF(11.0, 8.0))
        p.setBrush(QColor(_WARM))
        p.drawEllipse(QRectF(1.6, 2.6, 4.4, 4.4))
        p.drawEllipse(QRectF(1.6, 8.6, 4.4, 4.4))
        p.setBrush(QColor(_WARM_ACTIVE))
        p.drawEllipse(QRectF(10.0, 5.6, 4.4, 4.4))

    return _icon(size, draw)


def action_icon(name: str, size: int = 22) -> QIcon:
    """统一 20 像素画布的操作图标。"""
    def draw(p: QPainter) -> None:
        p.scale(0.8, 0.8)
        ink = QColor("#5f5c55")
        p.setPen(QPen(ink, 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        if name == "add":
            p.drawRoundedRect(QRectF(3, 5, 13, 11), 1.7, 1.7)
            p.drawLine(QPointF(3.5, 5), QPointF(7.3, 3))
            p.drawLine(QPointF(7.3, 3), QPointF(10, 5))
            p.setBrush(QColor("#faf9f5"))
            p.drawEllipse(QRectF(11.5, 10.5, 7, 7))
            p.drawLine(QPointF(15, 12.3), QPointF(15, 15.7))
            p.drawLine(QPointF(13.3, 14), QPointF(16.7, 14))
        elif name == "fit":
            p.drawRoundedRect(QRectF(6, 6, 8, 8), 1.2, 1.2)
            for x, dx in ((2.5, 3), (17.5, -3)):
                for y, dy in ((2.5, 3), (17.5, -3)):
                    p.drawLine(QPointF(x, y + dy), QPointF(x, y))
                    p.drawLine(QPointF(x, y), QPointF(x + dx, y))
        elif name in ("undo", "redo"):
            p.save()
            if name == "redo":
                p.translate(20, 0)
                p.scale(-1, 1)
            curve = QPainterPath()
            curve.moveTo(17, 14.5)
            curve.cubicTo(17, 6.5, 10, 5, 4, 10)
            p.drawPath(curve)
            p.drawLine(QPointF(4, 10), QPointF(4.5, 5.5))
            p.drawLine(QPointF(4, 10), QPointF(8.5, 10.8))
            p.restore()
        elif name == "edit":
            path = QPainterPath()
            path.moveTo(3, 16)
            path.lineTo(4.5, 11.5)
            path.lineTo(13.5, 2.5)
            path.lineTo(17.5, 6.5)
            path.lineTo(8.5, 15.5)
            path.closeSubpath()
            p.drawPath(path)
            p.drawLine(QPointF(11.5, 4.5), QPointF(15.5, 8.5))
            p.drawLine(QPointF(3, 18), QPointF(17, 18))
        elif name == "tools":
            # 提梁工具箱，内部分隔表示多种工具。
            p.drawRoundedRect(QRectF(2.5, 7, 15, 10), 1.6, 1.6)
            p.drawLine(QPointF(7, 7), QPointF(7, 4.8))
            p.drawLine(QPointF(7, 4.8), QPointF(13, 4.8))
            p.drawLine(QPointF(13, 4.8), QPointF(13, 7))
            p.drawLine(QPointF(2.5, 11.5), QPointF(17.5, 11.5))
            p.drawLine(QPointF(9, 10), QPointF(11, 10))
            p.drawLine(QPointF(9, 13), QPointF(11, 13))
        elif name == "settings":
            gear = QPainterPath()
            for tooth in range(8):
                for offset, radius in ((-22.5, 6.1), (-12, 7.7), (12, 7.7), (22.5, 6.1)):
                    angle = radians(45 * tooth + offset)
                    x, y = 10 + radius * cos(angle), 10 + radius * sin(angle)
                    if tooth == 0 and offset == -22.5:
                        gear.moveTo(x, y)
                    else:
                        gear.lineTo(x, y)
            gear.closeSubpath()
            p.drawPath(gear)
            p.drawEllipse(QRectF(7.5, 7.5, 5, 5))
        elif name == "database":
            p.drawEllipse(QRectF(3, 3, 14, 4))
            p.drawLine(QPointF(3, 5), QPointF(3, 15))
            p.drawLine(QPointF(17, 5), QPointF(17, 15))
            p.drawArc(QRectF(3, 7, 14, 4), 180 * 16, 180 * 16)
            p.drawArc(QRectF(3, 12, 14, 5), 180 * 16, 180 * 16)


    return _icon(size, draw)



def digitize_icon(name: str, size: int = 18) -> QIcon:
    """编辑工具条图标，绘制、捕捉和提交共用相同线宽。"""
    def render(color: str):
        def draw(p: QPainter) -> None:
            p.setPen(QPen(QColor(color), 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)

            def path(*points):
                line = QPainterPath()
                line.moveTo(*points[0])
                for point in points[1:]:
                    line.lineTo(*point)
                p.drawPath(line)

            if name == "point":
                p.drawEllipse(QRectF(5.5, 5.5, 5, 5))
                path((8, 2), (8, 4))
                path((8, 12), (8, 14))
                path((2, 8), (4, 8))
                path((12, 8), (14, 8))
            elif name == "line":
                path((3, 12), (7, 4), (13, 7))
                p.setBrush(QColor(color))
                for x, y in ((3, 12), (7, 4), (13, 7)):
                    p.drawEllipse(QPointF(x, y), 0.8, 0.8)
            elif name == "polygon":
                path((2.5, 11.5), (4.7, 3), (12.1, 4.3), (13.2, 10.8),
                     (8, 13.3), (2.5, 11.5))
            elif name == "vertices":
                path((3, 12.5), (8, 3.5), (13, 10))
                p.setBrush(QColor("#faf9f5"))
                for x, y in ((3, 12.5), (8, 3.5), (13, 10)):
                    p.drawRect(QRectF(x - 1.35, y - 1.35, 2.7, 2.7))
            elif name == "snap":
                outline = QPainterPath()
                outline.moveTo(3, 3)
                outline.lineTo(3, 9)
                outline.cubicTo(3, 15, 13, 15, 13, 9)
                outline.lineTo(13, 3)
                outline.lineTo(10, 3)
                outline.lineTo(10, 9)
                outline.cubicTo(10, 11.5, 6, 11.5, 6, 9)
                outline.lineTo(6, 3)
                outline.closeSubpath()
                p.drawPath(outline)
                path((3, 6), (6, 6))
                path((10, 6), (13, 6))
            elif name == "trace":
                path((2.5, 12), (6, 6), (10, 9), (13.5, 3.5))
                path((10.4, 4), (13.5, 3.5), (14, 6.5))
                p.setBrush(QColor("#faf9f5"))
                p.drawEllipse(QPointF(2.5, 12), 1.2, 1.2)
            elif name == "commit":
                path((3, 8), (6.5, 11.5), (13, 4.5))
            elif name == "close":
                path((4, 4), (12, 12))
                path((12, 4), (4, 12))

        return _pixmap(size, draw)

    icon = QIcon()
    icon.addPixmap(render(_INK), QIcon.Normal, QIcon.Off)
    icon.addPixmap(render(_ACCENT), QIcon.Normal, QIcon.On)
    icon.addPixmap(render("#b9b2a5"), QIcon.Disabled, QIcon.Off)
    icon.addPixmap(render("#b9b2a5"), QIcon.Disabled, QIcon.On)
    return icon
