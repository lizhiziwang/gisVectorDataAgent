"""流程设计弹窗：可视化编排矢量数据处理流程，也可以让 Agent 一句话搭图。

画布是一张 QGraphicsScene 节点图：左边拖算子进画布，节点右侧是输出口、左侧是
各个图层输入口，拖一根线把上游结果接到下游参数上，然后点「运行」按依赖顺序执行。

右侧上半是节点属性（参数表单），下半是「Agent 搭流程」对话：说一句需求，
模型返回 DAG（nodes + edges），直接铺到画布上；没配模型时退回规则引擎，生成链式初稿。
"""
from __future__ import annotations

import html
import json
import os
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QMimeData, QPointF, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (QColor, QDrag, QFont, QFontMetrics, QPainter, QPainterPath,
                           QPen, QPolygonF)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                               QFrame, QGraphicsItem, QGraphicsObject, QGraphicsPathItem,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QTextBrowser, QTextEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from app.config import load_cfg, save_cfg
from app.flow import (INPUT_TOOL, LAYER_PORTS, PORT_LABELS, design_flow, execute_flow,
                      layer_ports, new_flow, normalize_flow, tool_desc, tool_title,
                      topo_order, validate_flow)
from app.tool_catalog import tool_tree
from app.tool_registry import REGISTRY

from .chat import Worker, _InputResizeHandle
from .theme import COLORS

FLOW_MIME = "application/x-gis-flow-tool"
FLOW_DIR = Path(__file__).resolve().parent.parent / "data" / "flows"

#: 画布上的状态色（和主界面的语义一致）
STATUS_COLORS = {
    "idle": "#b9b4a8",
    "running": COLORS["accent_fill"],
    "ok": COLORS["ok"],
    "warn": COLORS["warn"],
    "error": COLORS["err"],
    "skipped": COLORS["faint"],
}

FLOW_QSS = """
QWidget#flowHeader { background: #faf9f5; }
QLabel#flowTitle { font-size: 16px; font-weight: 600; color: #1f1e1d; }
QLabel#flowSub { font-size: 11px; color: #8d897e; }
QLabel#flowCaption { font-size: 11px; font-weight: 600; color: #6f6c64; letter-spacing: .4px; }
QLabel#flowHint { font-size: 10px; color: #9a968c; }
QFrame#flowToolbar { background: #fbfaf6; border-bottom: 1px solid #e7e3d8; }
QFrame#flowPane { background: #f7f5ee; border: 1px solid #e7e3d8; border-radius: 9px; }
QTreeWidget#flowPalette { background: transparent; border: none; font-size: 12px; }
QTreeWidget#flowPalette::item { padding: 3px 2px; border-radius: 5px; color: #43413c; }
QTreeWidget#flowPalette::item:hover { background: #ece8db; }
QTreeWidget#flowPalette::item:selected { background: #f6ece6; color: #1f1e1d; }
QTextBrowser#flowChat {
    background: #ffffff; border: 1px solid #e7e3d8; border-radius: 8px;
    font-size: 12px; color: #43413c;
}
QPlainTextEdit#flowLog {
    background: #fbfaf6; border: none; border-top: 1px solid #e7e3d8;
    font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11px; color: #57544c;
}
QScrollArea#flowPropsScroll { background: transparent; border: none; }
QWidget#flowPropsBody { background: transparent; }
QLineEdit#flowName { background: #ffffff; }
QComboBox#flowLayerCombo { min-height: 20px; }
/* Agent 搭流程的输入区：和主界面同款圆角白框 + 多行输入，上面一条可拖的把手 */
QFrame#flowComposer { background: #ffffff; border: 1px solid #ddd8ca; border-radius: 10px; }
QFrame#flowComposer:focus-within { border-color: #d0c9b7; }
QTextEdit#flowChatInput {
    background: transparent; border: none; padding: 2px 0px;
    font-size: 12px; color: #43413c;
}
QTextEdit#flowChatInput:focus { border: none; }
QFrame#vResizeHandle { background: transparent; border-top: 1px solid #e7e3d8; }
QFrame#vResizeHandle:hover { background: #f0ece1; border-top: 1px solid #d97757; }
"""


# --------------------------------------------------------------------------- 小工具
class FlowChatInput(QTextEdit):
    """Agent 搭流程的多行输入框：Enter 发送、Shift+Enter 换行。

    原来是单行 QLineEdit，一长串需求只能挤在一行里左右滚；换成多行的，
    再配一条可上下拖的把手，和主界面的对话输入框保持一致。
    """

    submitted = Signal()

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not (e.modifiers() & Qt.ShiftModifier):
            self.submitted.emit()
            e.accept()
            return
        super().keyPressEvent(e)


def _elide(text: str, width: int, font: QFont | None = None) -> str:
    fm = QFontMetrics(font) if font is not None else None
    if fm is None:
        return text
    return fm.elidedText(text, Qt.ElideRight, max(10, width))


def _short(value, limit: int = 22) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, list):
        s = "、".join(str(v) for v in value)
    elif isinstance(value, dict):
        s = json.dumps(value, ensure_ascii=False)
    else:
        s = str(value)
    s = s.replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _arg_summary(node: dict) -> str:
    args = node.get("args") or {}
    spec = REGISTRY.get(node.get("tool") or "")
    bits = []
    for k, v in args.items():
        if k in LAYER_PORTS or k == "name" or v in (None, ""):
            continue
        p = spec.params.get(k) if spec is not None else None
        if p is not None and p.has_default and v == p.default:
            continue
        bits.append(f"{k}={_short(v)}")
    return " · ".join(bits)


# --------------------------------------------------------------------------- 图元
class FlowNodeItem(QGraphicsObject):
    """画布上的一个算子节点。"""

    W = 218
    HEADER = 30
    SUMMARY = 18
    ROW = 22
    FOOTER = 26

    def __init__(self, node: dict, dialog: "FlowDesignDialog"):
        super().__init__()
        self.node = node
        self.dialog = dialog
        self.status = "idle"
        self.message = ""
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable
                      | QGraphicsItem.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setZValue(1)
        self.setPos(float(node.get("x", 0)), float(node.get("y", 0)))
        self.setToolTip(tool_desc(node.get("tool") or ""))

    # ---------------------------------------------------------------- 几何
    @property
    def node_id(self) -> str:
        return self.node["id"]

    @property
    def tool(self) -> str:
        return self.node.get("tool") or ""

    @property
    def title(self) -> str:
        return self.node.get("title") or tool_title(self.tool)

    def inputs(self) -> list[str]:
        return layer_ports(self.tool)

    def height(self) -> float:
        # 输入行结束后给底部状态留 8px 空隙，避免中文行高贴在一起
        return (self.HEADER + self.SUMMARY + self.ROW * max(1, len(self.inputs()))
                + self.FOOTER + 10)

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-12, -8, self.W + 24, self.height() + 18)

    def input_port_pos(self, port: str) -> QPointF:
        ports = self.inputs()
        try:
            i = ports.index(port)
        except ValueError:
            i = 0
        return QPointF(0.0, self.HEADER + self.SUMMARY + self.ROW * i + self.ROW / 2)

    def output_port_pos(self) -> QPointF:
        return QPointF(float(self.W), self.HEADER + self.SUMMARY + self.ROW / 2)

    def _input_at(self, y: float) -> str | None:
        ports = self.inputs()
        for i, port in enumerate(ports):
            cy = self.HEADER + self.SUMMARY + self.ROW * i + self.ROW / 2
            if abs(y - cy) <= self.ROW / 2 + 3:
                return port
        return None

    def _near_output(self, pos: QPointF) -> bool:
        oy = self.output_port_pos().y()
        return pos.x() >= self.W - 13 and abs(pos.y() - oy) <= 12

    # ---------------------------------------------------------------- 绘制
    def paint(self, p: QPainter, _opt, _widget=None) -> None:
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.W), self.height()
        body = QRectF(0, 0, w, h)
        p.setPen(QPen(QColor(COLORS["accent"] if self.isSelected() else COLORS["line2"]),
                      1.6 if self.isSelected() else 1.0))
        p.setBrush(QColor(COLORS["panel"]))
        p.drawRoundedRect(body, 8, 8)

        # 标题栏
        p.save()
        head = QRectF(0.5, 0.5, w - 1, self.HEADER)
        clip = QPainterPath()
        clip.addRoundedRect(body, 8, 8)
        p.setClipPath(clip)
        p.fillRect(head, QColor("#f6f3ea" if not self.isSelected() else "#f6ece6"))
        p.restore()

        font = QFont(p.font())
        font.setPointSizeF(9.2)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QPen(QColor(COLORS["ink"])))
        p.drawText(QRectF(10, 0, w - 34, self.HEADER), Qt.AlignVCenter | Qt.AlignLeft,
                   _elide(self.title, int(w - 38), font))

        # 状态点
        color = QColor(STATUS_COLORS.get(self.status, COLORS["faint"]))
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(w - 15, self.HEADER / 2), 4.2, 4.2)

        # 参数摘要
        font2 = QFont(p.font())
        font2.setPointSizeF(7.9)
        font2.setBold(False)
        p.setFont(font2)
        p.setPen(QPen(QColor(COLORS["faint"])))
        summary = _arg_summary(self.node) or ("＋ 双击选择参数" if self.tool != INPUT_TOOL else "")
        p.drawText(QRectF(10, self.HEADER + 1, w - 20, self.SUMMARY),
                   Qt.AlignVCenter | Qt.AlignLeft, _elide(summary, int(w - 22), font2))

        # 输入口 + 端口值
        y0 = self.HEADER + self.SUMMARY
        if self.inputs():
            for i, port in enumerate(self.inputs()):
                cy = y0 + self.ROW * i + self.ROW / 2
                connected = self.dialog.edge_sources(self.node_id, port)
                p.setPen(QPen(QColor(COLORS["line2"]), 1.0))
                p.setBrush(QColor(COLORS["accent_fill"] if connected else COLORS["bg"]))
                p.drawEllipse(QPointF(0, cy), 4.5, 4.5)
                p.setPen(QPen(QColor(COLORS["ink2"])))
                p.setFont(font2)
                p.drawText(QRectF(12, cy - self.ROW / 2, 86, self.ROW),
                           Qt.AlignVCenter | Qt.AlignLeft, PORT_LABELS.get(port, port))
                value = ("← 上游" if connected
                         else _short(self.dialog.layer_label((self.node.get("args") or {}).get(port)), 16))
                p.setPen(QPen(QColor(COLORS["accent"] if connected else COLORS["muted"])))
                p.drawText(QRectF(w - 118, cy - self.ROW / 2, 106, self.ROW),
                           Qt.AlignVCenter | Qt.AlignRight, _elide(value, 104, font2))
        else:
            cy = y0 + self.ROW / 2
            p.setFont(font2)
            p.setPen(QPen(QColor(COLORS["muted"])))
            p.drawText(QRectF(12, y0, w - 24, self.ROW),
                       Qt.AlignVCenter | Qt.AlignLeft, "数据起点")
            _ = cy

        # 输出口
        out_y = self.output_port_pos().y()
        connected_out = self.dialog.has_output_edges(self.node_id)
        p.setPen(QPen(QColor(COLORS["line2"]), 1.0))
        p.setBrush(QColor(COLORS["accent_fill"] if connected_out else COLORS["bg"]))
        p.drawEllipse(QPointF(w, out_y), 4.5, 4.5)
        p.setFont(font2)
        # 底部说明：有运行消息时只画消息，避免和「输出 · tool」叠字
        footer = QRectF(10, h - self.FOOTER - 2, w - 22, self.FOOTER)
        if self.message:
            p.setPen(QPen(color))
            p.setFont(font2)
            p.drawText(footer, Qt.AlignVCenter | Qt.AlignLeft,
                       _elide(self.message, int(w - 24), font2))
        else:
            p.setPen(QPen(QColor(COLORS["muted"])))
            p.setFont(font2)
            p.drawText(footer, Qt.AlignVCenter | Qt.AlignLeft,
                       _elide(f"输出 · {self.tool}" if self.tool != INPUT_TOOL else "输出",
                              int(w - 24), font2))

    # ---------------------------------------------------------------- 交互
    def itemChange(self, change, value):  # noqa: N802
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.node["x"] = round(self.pos().x(), 1)
            self.node["y"] = round(self.pos().y(), 1)
            if not self.dialog._loading:
                self.dialog.update_node_edges(self)
                self.dialog.mark_dirty()
        return super().itemChange(change, value)

    def hoverMoveEvent(self, e):  # noqa: N802
        pos = e.pos()
        if self._near_output(pos):
            self.setCursor(Qt.CrossCursor)
        elif pos.x() <= 12 and self._input_at(pos.y()):
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.SizeAllCursor)
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton and self._near_output(e.pos()):
            self.dialog.begin_edge(self)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        # 注意：这里必须能安全地退回基类实现——节点的拖动位移就是由
        # QGraphicsItem::mouseMoveEvent 完成的，任何异常都会让节点「拖不动」。
        if getattr(self.dialog, "dragging_edge_from", None) is self:
            self.dialog.update_temp_edge(self, e.scenePos())
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if getattr(self.dialog, "dragging_edge_from", None) is self:
            self.dialog.finish_edge(self, e.scenePos())
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def contextMenuEvent(self, e):  # noqa: N802
        menu = QMenu()
        act_del = menu.addAction("删除节点")
        act_dup = menu.addAction("复制节点")
        picked = menu.exec(e.screenPos())
        if picked is act_del:
            self.dialog.remove_nodes([self])
        elif picked is act_dup:
            self.dialog.duplicate_node(self)


class FlowEdgeItem(QGraphicsPathItem):
    """节点之间的一条贝塞尔连线（带箭头）。"""

    def __init__(self, edge: dict, src: FlowNodeItem, dst: FlowNodeItem):
        super().__init__()
        self.edge = edge
        self.src = src
        self.dst = dst
        self._p1 = QPointF()
        self._p2 = QPointF()
        self.setZValue(0.5)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.update_path()

    def update_path(self) -> None:
        p1 = self.src.mapToScene(self.src.output_port_pos())
        p2 = self.dst.mapToScene(self.dst.input_port_pos(self.edge["port"]))
        self._p1, self._p2 = p1, p2
        dx = max(50.0, abs(p2.x() - p1.x()) * 0.5)
        path = QPainterPath(p1)
        path.cubicTo(QPointF(p1.x() + dx, p1.y()), QPointF(p2.x() - dx, p2.y()), p2)
        self.setPath(path)

    def paint(self, p: QPainter, _opt, _widget=None) -> None:
        p.setRenderHint(QPainter.Antialiasing, True)
        color = QColor(COLORS["accent"] if self.isSelected() else "#bdb49f")
        p.setPen(QPen(color, 2.0 if self.isSelected() else 1.5, Qt.SolidLine,
                      Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(self.path())
        # 箭头（指向输入端）
        path = self.path()
        if path.elementCount() >= 2:
            end = self._p2
            tangent = path.pointAtPercent(0.94)
            import math
            ang = math.atan2(end.y() - tangent.y(), end.x() - tangent.x())
            size = 6.0
            tip = QPointF(end)
            left = QPointF(end.x() - size * math.cos(ang - 0.5),
                           end.y() - size * math.sin(ang - 0.5))
            right = QPointF(end.x() - size * math.cos(ang + 0.5),
                            end.y() - size * math.sin(ang + 0.5))
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([tip, left, right]))

    def shape(self) -> QPainterPath:
        from PySide6.QtGui import QPainterPathStroker
        stroker = QPainterPathStroker()
        stroker.setWidth(12)
        return stroker.createStroke(self.path())

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self.path().boundingRect().adjusted(-10, -10, 10, 10)


class FlowScene(QGraphicsScene):
    def __init__(self, dialog: "FlowDesignDialog"):
        super().__init__(dialog)
        self.dialog = dialog
        self.setSceneRect(-3000, -3000, 6000, 6000)
        self.setItemIndexMethod(QGraphicsScene.NoIndex)

    def drawBackground(self, p: QPainter, rect: QRectF) -> None:  # noqa: N802
        p.fillRect(rect, QColor(COLORS["bg"]))
        step = 24
        left = int(rect.left()) - (int(rect.left()) % step)
        top = int(rect.top()) - (int(rect.top()) % step)
        pen = QPen(QColor("#e6e0d0"), 1.0)
        p.setPen(pen)
        x = left
        while x < rect.right():
            y = top
            while y < rect.bottom():
                major = (int(x) % 120 == 0) and (int(y) % 120 == 0)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#d9d2bd" if major else "#e9e3d3"))
                p.drawEllipse(QPointF(x, y), 1.1 if major else 0.8, 1.1 if major else 0.8)
                y += step
            x += step

    def dragEnterEvent(self, e):  # noqa: N802
        if e.mimeData().hasFormat(FLOW_MIME):
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):  # noqa: N802
        if e.mimeData().hasFormat(FLOW_MIME):
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e):  # noqa: N802
        if e.mimeData().hasFormat(FLOW_MIME):
            tool = bytes(e.mimeData().data(FLOW_MIME)).decode("utf-8", "ignore")
            pos = e.scenePos()
            if tool:
                self.dialog.add_tool(tool, pos)
            e.acceptProposedAction()
            return
        super().dropEvent(e)


class FlowView(QGraphicsView):
    """画布视图：滚轮缩放 / 中键或空格拖动平移 / 空白处点一下取消选择。"""

    def __init__(self, scene: FlowScene, dialog: "FlowDesignDialog"):
        super().__init__(scene)
        self.dialog = dialog
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.BoundingRectViewportUpdate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.NoFrame)
        self._panning = False
        self._pan_start = None

    def wheelEvent(self, e):  # noqa: N802
        delta = e.angleDelta().y()
        if not delta:
            return
        factor = 1.12 if delta > 0 else 1 / 1.12
        cur = self.transform().m11()
        if factor > 1 and cur > 2.2:
            return
        if factor < 1 and cur < 0.35:
            return
        self.scale(factor, factor)
        self.dialog.zoom_label.setText(f"{int(self.transform().m11() * 100)}%")

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton
                                             and e.modifiers() & Qt.AltModifier):
            self._panning = True
            self._pan_start = e.position()
            self.setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._panning and self._pan_start is not None:
            d = e.position() - self._pan_start
            self._pan_start = e.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._panning:
            self._panning = False
            self.setCursor(Qt.ArrowCursor)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.dialog.delete_selected()
            e.accept()
            return
        super().keyPressEvent(e)

    def drawForeground(self, p: QPainter, _rect: QRectF) -> None:  # noqa: N802
        if self.scene().items() and any(isinstance(i, FlowNodeItem) for i in self.scene().items()):
            return
        rect = self.mapToScene(self.viewport().rect()).boundingRect()
        font = QFont(self.font())
        font.setPointSizeF(12)
        p.setFont(font)
        p.setPen(QPen(QColor(COLORS["faint"])))
        p.drawText(rect, Qt.AlignCenter,
                   "从左边拖一个算子进来\n或在右下角告诉 Agent 你想做什么")

    def fit_all(self) -> None:
        items = [i for i in self.scene().items() if isinstance(i, (FlowNodeItem, FlowEdgeItem))]
        if not items:
            self.resetTransform()
            self.centerOn(240, 200)
            return
        rect = self.scene().itemsBoundingRect()
        self.fitInView(rect.adjusted(-40, -40, 40, 40), Qt.KeepAspectRatio)
        if self.transform().m11() > 1.15:
            self.resetTransform()
            self.centerOn(rect.center())


class FlowPalette(QTreeWidget):
    """左侧算子清单：矢量 / 栅格 → 功能分组 → 算子，可搜索、可拖。"""

    def __init__(self, dialog: "FlowDesignDialog"):
        super().__init__()
        self.dialog = dialog
        self.setObjectName("flowPalette")
        self.setHeaderHidden(True)
        self.setColumnCount(1)
        self.setIndentation(14)
        self.setDragEnabled(True)
        self.setDragDropMode(QTreeWidget.DragOnly)
        self.setSelectionMode(QTreeWidget.SingleSelection)
        self.setIconSize(QSize(14, 14))
        self.itemDoubleClicked.connect(self._on_double_click)

    def startDrag(self, _actions) -> None:  # noqa: N802
        item = self.currentItem()
        tool = item.data(0, Qt.UserRole) if item is not None else None
        if not tool:
            return
        mime = QMimeData()
        mime.setData(FLOW_MIME, str(tool).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)

    def _on_double_click(self, item: QTreeWidgetItem, _col: int) -> None:
        tool = item.data(0, Qt.UserRole)
        if tool:
            self.dialog.add_tool(str(tool))

    def rebuild(self) -> None:
        self.clear()
        root = QTreeWidgetItem(["数据"])
        f = root.font(0)
        f.setBold(True)
        root.setFont(0, f)
        self.addTopLevelItem(root)
        child = QTreeWidgetItem([f"＋ {tool_title(INPUT_TOOL)}"])
        child.setData(0, Qt.UserRole, INPUT_TOOL)
        child.setToolTip(0, tool_desc(INPUT_TOOL))
        root.addChild(child)

        for kind, sections in tool_tree():
            top = QTreeWidgetItem([kind])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self.addTopLevelItem(top)
            for section, names in sections:
                group = QTreeWidgetItem([section])
                group.setForeground(0, QColor(COLORS["muted"]))
                top.addChild(group)
                for name in names:
                    spec = REGISTRY.get(name)
                    if spec is None:
                        continue
                    item = QTreeWidgetItem([spec.title])
                    item.setData(0, Qt.UserRole, name)
                    item.setToolTip(0, spec.desc)
                    group.addChild(item)
        self.collapseAll()
        for i in range(self.topLevelItemCount()):
            self.topLevelItem(i).setExpanded(True)

    def filter_text(self, text: str) -> None:
        needle = (text or "").strip().lower()

        def walk(item: QTreeWidgetItem) -> bool:
            own = (item.text(0) + " " + str(item.data(0, Qt.UserRole) or "")).lower()
            visible = needle in own if needle else True
            for i in range(item.childCount()):
                child = item.child(i)
                hit = walk(child)
                visible = visible or hit
            item.setHidden(not visible)
            if needle and visible and item.childCount():
                item.setExpanded(True)
            return visible

        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i))


# --------------------------------------------------------------------------- 执行线程
class FlowRunThread(QThread):
    """后台跑流程，逐节点把状态推回主线程。"""

    node_event = Signal(str, dict)
    finished_flow = Signal(dict)
    #: 关窗时线程可能还在收尾：强引用住，避免 QThread 被回收导致进程崩溃
    _alive: set = set()

    def __init__(self, store, flow: dict, parent=None):
        super().__init__(parent)
        self.store = store
        self.flow = flow
        self._cancel = False
        FlowRunThread._alive.add(self)
        self.finished.connect(lambda: FlowRunThread._alive.discard(self))

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            res = execute_flow(self.store, self.flow,
                               on_node=lambda kind, payload: self.node_event.emit(kind, payload),
                               should_cancel=lambda: self._cancel)
        except Exception as e:                  # noqa: BLE001
            res = {"ok": False, "cancelled": False, "steps": [], "lines": [str(e)],
                   "created": [], "results": {}, "error": str(e)}
        self.finished_flow.emit(res)


# --------------------------------------------------------------------------- 弹窗
class FlowDesignDialog(QDialog):
    """流程设计主窗口。``win`` 是主窗口（可为空，测试时单独构造）。"""

    def __init__(self, parent=None, store=None, planner=None, win=None):
        super().__init__(parent)
        self.setWindowTitle("流程设计")
        self.setStyleSheet(FLOW_QSS)
        self.setMinimumSize(1020, 660)
        self.resize(1280, 800)

        self.win = win
        self.store = store if store is not None else getattr(win, "store", None)
        self.planner = planner if planner is not None else getattr(win, "planner", None)
        self.history = getattr(win, "history", None) or []

        self.flow = new_flow()
        self._node_items: dict[str, FlowNodeItem] = {}
        self._edge_items: list[FlowEdgeItem] = []
        self._statuses: dict[str, tuple[str, str]] = {}
        self._dirty = False
        self._loading = False
        self._suppress_props = False
        self._closed = False
        self._runner: FlowRunThread | None = None
        self._design_worker: Worker | None = None
        self._chat_history: list[dict] = []
        self._add_count = 0
        self._run_created: list[dict] = []
        # 连线拖拽的临时状态：必须在这里初始化，否则节点拖动时
        # FlowNodeItem.mouseMoveEvent 会因属性缺失抛异常，节点就动不了。
        self.dragging_edge_from: FlowNodeItem | None = None
        self._temp_edge: QGraphicsPathItem | None = None

        self._build()
        self._restore_last()
        self._refresh_title()
        if self.store is None or not self.store.layers:
            self.set_status("还没有图层：先把数据拖进主窗口，再回来搭流程；也可以直接让右侧 Agent 设计。")

    # ---------------------------------------------------------------- 构建
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(10, 8, 10, 10)
        bl.setSpacing(10)

        bl.addWidget(self._build_palette(), 0)
        bl.addWidget(self._build_canvas(), 1)
        bl.addWidget(self._build_side(), 0)
        root.addWidget(body, 1)

        self._status = QLabel("拖算子进画布开始搭流程。")
        self._status.setObjectName("flowHint")
        self._status.setContentsMargins(12, 0, 12, 6)
        root.addWidget(self._status)

    def _build_header(self) -> QWidget:
        head = QWidget()
        head.setObjectName("flowHeader")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 10, 12, 8)
        hl.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(1)
        t1 = QLabel("流程设计")
        t1.setObjectName("flowTitle")
        t2 = QLabel("把算子连成一张图，按依赖顺序执行；也可以在右边说一句话让 Agent 搭图")
        t2.setObjectName("flowSub")
        titles.addWidget(t1)
        titles.addWidget(t2)
        hl.addLayout(titles)
        hl.addStretch(1)

        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("flowName")
        self.name_edit.setPlaceholderText("流程名")
        self.name_edit.setFixedWidth(180)
        self.name_edit.editingFinished.connect(self._on_name_changed)
        hl.addWidget(self.name_edit)

        self.btn_new = QPushButton("新建")
        self.btn_new.setObjectName("chip")
        self.btn_new.clicked.connect(self.new_flow)
        hl.addWidget(self.btn_new)

        self.btn_open = QPushButton("打开")
        self.btn_open.setObjectName("chip")
        self.btn_open.clicked.connect(self.open_flow_file)
        hl.addWidget(self.btn_open)

        self.btn_save = QPushButton("保存")
        self.btn_save.setObjectName("chip")
        self.btn_save.clicked.connect(self.save_flow_file)
        hl.addWidget(self.btn_save)

        self.btn_close = QPushButton("关闭")
        self.btn_close.setObjectName("ghost")
        self.btn_close.clicked.connect(self.close)
        hl.addWidget(self.btn_close)
        return head

    def _build_palette(self) -> QWidget:
        pane = QFrame()
        pane.setObjectName("flowPane")
        pane.setFixedWidth(212)
        pl = QVBoxLayout(pane)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(6)

        cap = QLabel("算子库")
        cap.setObjectName("flowCaption")
        pl.addWidget(cap)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索算子…")
        self.search.textChanged.connect(lambda t: self.palette.filter_text(t))
        pl.addWidget(self.search)

        self.palette = FlowPalette(self)
        self.palette.rebuild()
        pl.addWidget(self.palette, 1)

        hint = QLabel("拖到画布，或双击添加")
        hint.setObjectName("flowHint")
        pl.addWidget(hint)
        return pane

    def _build_canvas(self) -> QWidget:
        pane = QFrame()
        pane.setObjectName("flowPane")
        vl = QVBoxLayout(pane)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)

        bar = QFrame()
        bar.setObjectName("flowToolbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(8, 6, 8, 6)
        bl.setSpacing(6)

        self.btn_run = QPushButton("▶ 运行")
        self.btn_run.setObjectName("primary")
        self.btn_run.clicked.connect(self.run_flow)
        bl.addWidget(self.btn_run)

        self.btn_stop = QPushButton("■ 停止")
        self.btn_stop.setObjectName("ghost")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_flow)
        bl.addWidget(self.btn_stop)

        sep = QFrame()
        sep.setFrameShape(QFrame.VLine)
        sep.setStyleSheet("color:#e7e3d8;")
        bl.addWidget(sep)

        for text, slot, tip in (
            ("自动整理", self.auto_layout, "按依赖关系重新排版"),
            ("删除", self.delete_selected, "删除选中的节点 / 连线（Delete）"),
            ("适应视图", self.fit_view, "把所有节点缩到视野内"),
        ):
            b = QPushButton(text)
            b.setObjectName("ghost")
            b.setToolTip(tip)
            b.clicked.connect(slot)
            bl.addWidget(b)

        bl.addStretch(1)
        self.zoom_label = QLabel("100%")
        self.zoom_label.setObjectName("flowHint")
        bl.addWidget(self.zoom_label)
        vl.addWidget(bar)

        self.scene = FlowScene(self)
        self.view = FlowView(self.scene, self)
        self.view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # 场景坐标范围很大（方便平移），视图默认会停在原点；先偏到节点常用的左上区域
        self.view.centerOn(260, 210)
        vl.addWidget(self.view, 1)

        log_head = QWidget()
        lh = QHBoxLayout(log_head)
        lh.setContentsMargins(8, 2, 8, 0)
        lh.setSpacing(4)
        cap = QLabel("运行日志")
        cap.setObjectName("flowCaption")
        lh.addWidget(cap)
        lh.addStretch(1)
        self.btn_clear_log = QPushButton("清空")
        self.btn_clear_log.setObjectName("tiny")
        self.btn_clear_log.clicked.connect(lambda: self.log.clear())
        lh.addWidget(self.btn_clear_log)
        vl.addWidget(log_head)

        self.log = QPlainTextEdit()
        self.log.setObjectName("flowLog")
        self.log.setReadOnly(True)
        self.log.setFixedHeight(84)
        self.log.setPlaceholderText("运行流程后，每一步的结果会显示在这里。")
        vl.addWidget(self.log)

        self.scene.selectionChanged.connect(self._on_selection_changed)
        return pane

    def _build_side(self) -> QWidget:
        pane = QWidget()
        pane.setFixedWidth(344)
        vl = QVBoxLayout(pane)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        cap = QLabel("节点属性")
        cap.setObjectName("flowCaption")
        vl.addWidget(cap)

        self.props_scroll = QScrollArea()
        self.props_scroll.setObjectName("flowPropsScroll")
        self.props_scroll.setWidgetResizable(True)
        self.props_scroll.setMinimumHeight(250)
        self.props_scroll.setMaximumHeight(340)
        self.props_body = QWidget()
        self.props_body.setObjectName("flowPropsBody")
        self.props_layout = QVBoxLayout(self.props_body)
        self.props_layout.setContentsMargins(2, 2, 8, 2)
        self.props_layout.setSpacing(7)
        self.props_scroll.setWidget(self.props_body)
        vl.addWidget(self.props_scroll, 2)

        cap2 = QLabel("Agent 搭流程")
        cap2.setObjectName("flowCaption")
        vl.addWidget(cap2)

        self.chat_log = QTextBrowser()
        self.chat_log.setObjectName("flowChat")
        self.chat_log.setOpenExternalLinks(False)
        self.chat_log.setMinimumHeight(120)
        vl.addWidget(self.chat_log, 1)

        self.chat_options = QWidget()
        self.chat_options_layout = QHBoxLayout(self.chat_options)
        self.chat_options_layout.setContentsMargins(0, 0, 0, 0)
        self.chat_options_layout.setSpacing(4)
        self.chat_options.setVisible(False)
        vl.addWidget(self.chat_options)

        # 输入区：和主界面同款 —— 圆角白框 + 多行输入（Enter 发送 / Shift+Enter 换行），
        # 上面一条把手可以上下拖高，写长需求不用挤在一行里左右滚。
        self.chat_handle = _InputResizeHandle(
            on_height=self._on_chat_input_height,
            get_height=lambda: self.chat_input.height(),
            on_commit=self._save_chat_input_height)
        self.chat_handle.MIN_H = 52          # 这儿的输入框更高/更矮都合适，单独放宽
        self.chat_handle.MAX_H = 260
        self.chat_handle.DEFAULT_H = 64
        vl.addWidget(self.chat_handle)

        composer = QFrame()
        composer.setObjectName("flowComposer")
        cbox = QVBoxLayout(composer)
        cbox.setContentsMargins(10, 7, 7, 7)
        cbox.setSpacing(4)
        self.chat_input = FlowChatInput()
        self.chat_input.setObjectName("flowChatInput")
        self.chat_input.setPlaceholderText("例如：对地块做 500 米缓冲区，再按类型统计面积")
        self.chat_input.submitted.connect(self.send_chat)
        self.chat_input.setFixedHeight(self._chat_input_height())
        cbox.addWidget(self.chat_input)
        srow = QHBoxLayout()
        srow.setSpacing(6)
        srow.addStretch(1)
        self.btn_send = QPushButton("发送")
        self.btn_send.setObjectName("primary")
        self.btn_send.clicked.connect(self.send_chat)
        srow.addWidget(self.btn_send)
        cbox.addLayout(srow)
        vl.addWidget(composer)

        self.chat_hint = QLabel("说清图层和要做的处理即可；生成后会替换当前画布。")
        self.chat_hint.setObjectName("flowHint")
        self.chat_hint.setWordWrap(True)
        vl.addWidget(self.chat_hint)

        self._append_chat("Agent", "告诉我你想怎么处理数据，我把算子画成流程。\n"
                                  "比如「用行政区裁剪地块，再按用地类型统计面积」。")
        self._refresh_props(None)
        return pane

    # ---------------------------------------------------------------- 名称 / 状态
    def _refresh_title(self) -> None:
        name = self.flow.get("name") or "未命名流程"
        editing = self.name_edit.hasFocus()
        self.name_edit.setText(name)
        if not editing:
            self.name_edit.setCursorPosition(0)
        dirty = " *" if self._dirty else ""
        self.setWindowTitle(f"流程设计 · {name}{dirty}")

    def _on_name_changed(self) -> None:
        name = self.name_edit.text().strip() or "未命名流程"
        if name != self.flow.get("name"):
            self.flow["name"] = name
            self.mark_dirty()
        self._refresh_title()

    def set_status(self, text: str) -> None:
        self._status.setText(text)

    def mark_dirty(self) -> None:
        if self._loading or self._dirty:
            return
        self._dirty = True
        self._refresh_title()

    def _mark_clean(self) -> None:
        self._dirty = False
        self._refresh_title()

    # ---------------------------------------------------------------- 流程编辑
    def node_item(self, nid: str) -> FlowNodeItem | None:
        return self._node_items.get(nid)

    def edge_sources(self, nid: str, port: str) -> list[str]:
        return [e["from"] for e in self.flow.get("edges") or []
                if e.get("to") == nid and e.get("port") == port]

    def layer_label(self, ref) -> str:
        """图层 id / 名字 → 给画布看的中文名（找不到就原样返回）。"""
        if ref in (None, ""):
            return ""
        if isinstance(ref, (list, tuple)):
            return "、".join(self.layer_label(v) for v in ref)
        if self.store is not None and isinstance(ref, str):
            lay = self.store.get(ref)
            if lay is not None:
                return lay.name
        return str(ref)

    def has_output_edges(self, nid: str) -> bool:
        return any(e.get("from") == nid for e in self.flow.get("edges") or [])

    def _next_node_id(self) -> str:
        n = 1
        while f"n{n}" in self._node_items:
            n += 1
        return f"n{n}"

    def add_tool(self, tool: str, pos: QPointF | None = None) -> FlowNodeItem | None:
        if tool != INPUT_TOOL and tool not in REGISTRY:
            return None
        if tool == INPUT_TOOL:
            args = {}
            if self.store is not None and self.store.layers:
                ref = getattr(self.win, "current_layer", None)
                lay = self.store.get(ref) if ref else None
                if lay is None:
                    lay = list(self.store.layers.values())[-1]
                args["layer"] = lay.id
        else:
            args = {}
            spec = REGISTRY.get(tool)
            if spec is not None:
                for name, p in spec.params.items():
                    if name in LAYER_PORTS:
                        continue
                    if p.has_default and p.default not in (None, ""):
                        args[name] = p.default
                # 图层参数：优先用当前图层（和主对话的默认目标一致），其次最近一层。
                # 只有一层时更是直接填好，少点一次下拉。
                if self.store is not None and self.store.layers and "layer" in spec.params:
                    ref = getattr(self.win, "current_layer", None) if self.win is not None else None
                    lay = self.store.get(ref) if ref else None
                    if lay is None:
                        lay = list(self.store.layers.values())[-1]
                    args["layer"] = lay.id
        if pos is None:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            pos = QPointF(center.x() - FlowNodeItem.W / 2 + (self._add_count % 4) * 26,
                          center.y() - 60 + (self._add_count % 4) * 22)
        self._add_count += 1
        node = {"id": self._next_node_id(), "tool": tool, "args": args,
                "x": round(pos.x(), 1), "y": round(pos.y(), 1)}
        self.flow.setdefault("nodes", []).append(node)
        item = self._create_node_item(node)
        self._statuses.setdefault(node["id"], ("idle", ""))
        self._select_only(item)
        self._refresh_props(item)
        self.mark_dirty()
        self.set_status(f"已添加「{item.title}」，拖动右侧输出口连线，或在属性面板里选图层。")
        return item

    def _create_node_item(self, node: dict) -> FlowNodeItem:
        item = FlowNodeItem(node, self)
        status, message = self._statuses.get(node["id"], ("idle", ""))
        item.status, item.message = status, message
        self.scene.addItem(item)
        self._node_items[node["id"]] = item
        return item

    def _create_edge_item(self, edge: dict) -> FlowEdgeItem | None:
        src = self._node_items.get(edge["from"])
        dst = self._node_items.get(edge["to"])
        if src is None or dst is None:
            return None
        item = FlowEdgeItem(edge, src, dst)
        self.scene.addItem(item)
        self._edge_items.append(item)
        return item

    def _rebuild_edges(self) -> None:
        for item in list(self._edge_items):
            self.scene.removeItem(item)
        self._edge_items.clear()
        for edge in self.flow.get("edges") or []:
            self._create_edge_item(edge)

    def update_node_edges(self, item: FlowNodeItem) -> None:
        for edge in self._edge_items:
            if edge.src is item or edge.dst is item:
                edge.update_path()

    def begin_edge(self, src: FlowNodeItem) -> None:
        if self._temp_edge is not None:          # 上一次没落的连线先收掉
            self.scene.removeItem(self._temp_edge)
            self._temp_edge = None
        self.dragging_edge_from = src
        path = QPainterPath(src.mapToScene(src.output_port_pos()))
        self._temp_edge = QGraphicsPathItem(path)
        pen = QPen(QColor(COLORS["accent_fill"]), 1.6, Qt.DashLine)
        self._temp_edge.setPen(pen)
        self._temp_edge.setZValue(0.8)
        self.scene.addItem(self._temp_edge)
        self.set_status("把线拖到下游节点左侧的输入口上松手，即可连接。")

    def update_temp_edge(self, src: FlowNodeItem, pos: QPointF) -> None:
        temp = getattr(self, "_temp_edge", None)
        if temp is None:
            return
        p1 = src.mapToScene(src.output_port_pos())
        dx = max(40.0, abs(pos.x() - p1.x()) * 0.5)
        path = QPainterPath(p1)
        path.cubicTo(QPointF(p1.x() + dx, p1.y()), QPointF(pos.x() - dx, pos.y()), pos)
        temp.setPath(path)

    def finish_edge(self, src: FlowNodeItem, pos: QPointF) -> None:
        temp = getattr(self, "_temp_edge", None)
        if temp is not None:
            self.scene.removeItem(temp)
            self._temp_edge = None
        self.dragging_edge_from = None
        target = self._input_port_at(pos)
        if target is None:
            self.set_status("没有落在输入口上，连线已取消。")
            return
        dst, port = target
        self.connect_nodes(src, dst, port)

    def _input_port_at(self, pos: QPointF) -> tuple[FlowNodeItem, str] | None:
        for item in self.scene.items(pos):
            if isinstance(item, FlowNodeItem):
                local = item.mapFromScene(pos)
                if local.x() <= 14:
                    port = item._input_at(local.y())
                    if port:
                        return item, port
        return None

    def connect_nodes(self, src: FlowNodeItem, dst: FlowNodeItem, port: str) -> None:
        if src is dst:
            self.set_status("节点不能自己连自己。")
            return
        if port not in layer_ports(dst.tool):
            self.set_status(f"「{dst.title}」没有这个输入口。")
            return
        existing = [e for e in self.flow.get("edges") or []
                    if e.get("to") == dst.node_id and e.get("port") == port]
        if port == "layers" and any(e.get("from") == src.node_id for e in existing):
            self.set_status("这两个节点已经用「图层组」连过了。")
            return
        if existing and port != "layers":
            # 单输入的端口：新线替换旧线，符合节点编辑器的直觉
            for e in list(existing):
                self._remove_edge(e)
        probe = {"nodes": self.flow.get("nodes") or [],
                 "edges": list(self.flow.get("edges") or []) + [
                     {"from": src.node_id, "to": dst.node_id, "port": port}]}
        try:
            topo_order(probe)
        except Exception:                       # noqa: BLE001
            self.set_status("这条线会让流程成环，已忽略。")
            return
        edge = {"from": src.node_id, "to": dst.node_id, "port": port}
        self.flow.setdefault("edges", []).append(edge)
        self._create_edge_item(edge)
        self.mark_dirty()
        self._refresh_props(dst)
        self.set_status(f"已连接：{src.title} → {dst.title}（{PORT_LABELS.get(port, port)}）")

    def _remove_edge(self, edge: dict) -> None:
        self.flow["edges"] = [e for e in self.flow.get("edges") or [] if e is not edge]
        # 按值也删一次：从文件读取的 edge 可能不是同一个 dict
        self.flow["edges"] = [e for e in self.flow.get("edges") or [] if e != edge]
        for item in list(self._edge_items):
            if item.edge == edge:
                self.scene.removeItem(item)
                self._edge_items.remove(item)

    def delete_selected(self) -> None:
        nodes = [i for i in self.scene.selectedItems() if isinstance(i, FlowNodeItem)]
        edges = [i for i in self.scene.selectedItems() if isinstance(i, FlowEdgeItem)]
        for item in edges:
            self._remove_edge(item.edge)
        if nodes:
            self.remove_nodes(nodes)
        elif edges:
            self.mark_dirty()
            self.set_status("已删除连线。")

    def remove_nodes(self, items: list[FlowNodeItem]) -> None:
        for item in items:
            for edge in list(self.flow.get("edges") or []):
                if edge.get("from") == item.node_id or edge.get("to") == item.node_id:
                    self._remove_edge(edge)
            self.flow["nodes"] = [n for n in self.flow.get("nodes") or []
                                  if n.get("id") != item.node_id]
            self._node_items.pop(item.node_id, None)
            self._statuses.pop(item.node_id, None)
            self.scene.removeItem(item)
        self.mark_dirty()
        self._refresh_props(None)
        self.set_status("已删除节点。")

    def duplicate_node(self, item: FlowNodeItem) -> None:
        src = item.node
        clone = {"id": self._next_node_id(), "tool": src["tool"],
                 "args": json.loads(json.dumps(src.get("args") or {}, ensure_ascii=False)),
                 "x": float(src.get("x", 0)) + 28, "y": float(src.get("y", 0)) + 28}
        self.flow.setdefault("nodes", []).append(clone)
        new_item = self._create_node_item(clone)
        self._select_only(new_item)
        self._refresh_props(new_item)
        self.mark_dirty()
        self.set_status("已复制节点（连线不复制）。")

    def auto_layout(self) -> None:
        if not self.flow.get("nodes"):
            return
        from app.flow import auto_layout as _auto
        # 直接原地改（节点字典和画布上的 item 是同一份，别换成新字典）
        _auto(self.flow)
        self._loading = True
        try:
            for node in self.flow["nodes"]:
                item = self._node_items.get(node["id"])
                if item is not None:
                    item.setPos(float(node.get("x", 0)), float(node.get("y", 0)))
            self._rebuild_edges()
        finally:
            self._loading = False
        self.fit_view()
        self.mark_dirty()
        self.set_status("已按依赖关系重新排版。")

    def fit_view(self) -> None:
        self.view.fit_all()
        self.zoom_label.setText(f"{int(self.view.transform().m11() * 100)}%")

    def clear_canvas(self) -> None:
        self.scene.clearSelection()
        for item in list(self._edge_items):
            self.scene.removeItem(item)
        self._edge_items.clear()
        for item in list(self._node_items.values()):
            self.scene.removeItem(item)
        self._node_items.clear()
        self._statuses.clear()
        self.flow = new_flow(self.flow.get("name") or "未命名流程")
        self._refresh_props(None)
        self._mark_clean()

    def new_flow(self) -> None:
        if self.flow.get("nodes") and not self._confirm_discard("新建流程会清空当前画布。"):
            return
        self.clear_canvas()
        self.flow = new_flow()
        self.name_edit.setText("未命名流程")
        self._refresh_title()
        self.set_status("已新建空白流程。")

    # ---------------------------------------------------------------- 属性面板
    def _clear_props(self) -> None:
        def drop(w) -> None:
            if w is None:
                return
            # 只 hide + deleteLater，别 setParent(None)：摘父会让控件变成顶层窗口，
            # 下一轮布局/显示时被当成独立窗口 show 出来——表现就是加节点时冒出
            # 一堆小弹窗。hide() 已经能立刻从界面消失（隐藏控件不参与布局），
            # deleteLater 负责回收，控件始终保持 props_body 的子控件身份。
            w.hide()
            w.deleteLater()

        while self.props_layout.count():
            item = self.props_layout.takeAt(0)
            drop(item.widget())
            lay = item.layout()
            if lay is not None:
                while lay.count():
                    sub = lay.takeAt(0)
                    drop(sub.widget())

    def _refresh_props(self, item: FlowNodeItem | None) -> None:
        self._clear_props()
        if item is None:
            hint = QLabel("选中画布上的节点，在这里改参数。\n"
                          "图层参数选「图层」或从上游客串一个结果进来。")
            hint.setObjectName("flowHint")
            hint.setWordWrap(True)
            self.props_layout.addWidget(hint)
            self.props_layout.addStretch(1)
            return

        node = item.node
        title = QLabel(item.title)
        f = title.font()
        f.setBold(True)
        f.setPointSizeF(10.5)
        title.setFont(f)
        self.props_layout.addWidget(title)

        meta = QLabel(f"{node['id']} · {node.get('tool')}")
        meta.setObjectName("flowHint")
        self.props_layout.addWidget(meta)

        desc = QLabel(tool_desc(node.get("tool") or ""))
        desc.setWordWrap(True)
        desc.setStyleSheet("color:#6f6c64;font-size:11px;")
        self.props_layout.addWidget(desc)

        # 节点名（默认是算子名，可改名）
        self.props_layout.addWidget(self._prop_label("节点名称"))
        name_edit = QLineEdit(item.title)
        name_edit.setPlaceholderText(tool_title(node.get("tool") or ""))
        name_edit.editingFinished.connect(
            lambda le=name_edit, n=node, it=item: self._set_node_title(le, n, it))
        self.props_layout.addWidget(name_edit)

        if node.get("tool") == INPUT_TOOL:
            self.props_layout.addWidget(self._prop_label("图层"))
            self.props_layout.addWidget(self._layer_combo(item, "layer", required=True))
        else:
            spec = REGISTRY.get(node.get("tool"))
            if spec is not None:
                for pname, param in spec.params.items():
                    if pname in layer_ports(node["tool"]):
                        self.props_layout.addWidget(self._prop_label(
                            f"{PORT_LABELS.get(pname, pname)}"
                            + ("（必填）" if param.required else "（可选）")))
                        self.props_layout.addWidget(self._layer_combo(item, pname,
                                                                     required=param.required))
                    else:
                        self.props_layout.addWidget(self._prop_label(
                            f"{param.desc or pname}" + ("（必填）" if param.required else "")))
                        self.props_layout.addWidget(self._param_editor(item, pname, param))

        self.props_layout.addStretch(1)
        self._sync_port_note(item)

    def _prop_label(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setStyleSheet("color:#57544c;font-size:11px;")
        lab.setWordWrap(True)
        return lab

    def _set_node_title(self, edit: QLineEdit, node: dict, item: FlowNodeItem) -> None:
        value = edit.text().strip()
        if value and value != tool_title(node.get("tool") or ""):
            node["title"] = value
        else:
            node.pop("title", None)
        item.update()
        if item.isSelected():
            self._refresh_title_block(item)
        self.mark_dirty()

    def _refresh_title_block(self, item: FlowNodeItem) -> None:
        # 名称改了但表单别重建（会抢焦点），只更新标题标签
        _ = item

    def _fit_combo(self, combo: QComboBox) -> QComboBox:
        """让下拉框按面板宽度收缩：不然选项一长，最小宽度就把属性面板撑爆、右边被窗口切掉。"""
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(6)
        combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        combo.setMinimumWidth(90)
        return combo

    def _layer_combo(self, item: FlowNodeItem, port: str, required: bool) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName("flowLayerCombo")
        sources = self.edge_sources(item.node_id, port)
        if sources:
            src_title = self._node_items[sources[0]].title if sources[0] in self._node_items else sources[0]
            combo.addItem(f"← 来自上游「{src_title}」", "")
            combo.setEnabled(False)
            return self._fit_combo(combo)
        combo.addItem("（未选择）", "")
        if self.store is not None:
            for lay in reversed(list(self.store.layers.values())):
                combo.addItem(lay.name, lay.id)
        value = (item.node.get("args") or {}).get(port)
        if value:
            for i in range(combo.count()):
                if combo.itemData(i) == value:
                    combo.setCurrentIndex(i)
                    break
            else:
                lay = self.store.get(value) if self.store is not None else None
                if lay is not None:
                    combo.addItem(lay.name, lay.id)
                    combo.setCurrentIndex(combo.count() - 1)
        combo.currentIndexChanged.connect(
            lambda _i, c=combo, it=item, p=port: self._set_layer_arg(c, it, p))
        return self._fit_combo(combo)

    def _set_layer_arg(self, combo: QComboBox, item: FlowNodeItem, port: str) -> None:
        value = combo.currentData() or ""
        args = item.node.setdefault("args", {})
        if value:
            args[port] = value
        else:
            args.pop(port, None)
        item.update()
        self.mark_dirty()

    def _name_combo(self, item: FlowNodeItem, value) -> QComboBox:
        """「另存图层名」下拉：空 = 就地改，已有图层名可点选，也能自己敲一个。"""
        combo = QComboBox()
        combo.setObjectName("flowLayerCombo")
        combo.setEditable(True)
        combo.addItem("（留空 = 就地改原图层）", "")
        if self.store is not None:
            for lay in reversed(list(self.store.layers.values())):
                if not getattr(lay, "is_raster", False):
                    combo.addItem(lay.name, lay.name)
        cur = "" if value is None else str(value)
        combo.setCurrentIndex(0)
        if cur:
            idx = combo.findData(cur)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                combo.setEditText(cur)
        combo.setToolTip("留空＝直接改上游那个图层；选/填名字＝另存成新图层（重名会自动加 _2）")
        combo.activated.connect(
            lambda _i, c=combo, n=item.node, it=item: self._commit_name_arg(c, n, it))
        if combo.lineEdit() is not None:
            combo.lineEdit().editingFinished.connect(
                lambda c=combo, n=item.node, it=item: self._commit_name_arg(c, n, it))
        return self._fit_combo(combo)

    def _commit_name_arg(self, combo: QComboBox, node: dict, item: FlowNodeItem) -> None:
        # 下拉项的数据就是图层名本身，所以直接用编辑框里的文字：
        # 选中=图层名，手打=新名字，选回第一项=清空（就地改）。
        text = combo.currentText().strip()
        if text == combo.itemText(0):
            text = ""
        self._set_arg(node, "name", text, item)

    def _param_editor(self, item: FlowNodeItem, pname: str, param) -> QWidget:
        args = item.node.setdefault("args", {})
        value = args.get(pname)
        if pname == "name" and param.type == "string":
            # 「另存图层名」：可下拉选已有图层名（省得手打），也能直接敲新名字。
            # 选已有图层名 = 另存成同名的另一层（重名由 Store 自动加 _2）。
            return self._name_combo(item, value)
        if param.enum:
            w = QComboBox()
            for opt in param.enum:
                w.addItem(str(opt), opt)
            if value is not None:
                idx = w.findData(value)
                if idx >= 0:
                    w.setCurrentIndex(idx)
            w.currentIndexChanged.connect(
                lambda _i, c=w, n=item.node, k=pname: self._set_arg(n, k, c.currentData(), item))
            return w
        if param.type == "boolean":
            w = QCheckBox("启用")
            w.setChecked(bool(value if value is not None else param.default))
            w.toggled.connect(
                lambda on, n=item.node, k=pname: self._set_arg(n, k, bool(on), item))
            return w
        if param.type in ("integer", "number"):
            unset = bool(param.required and not param.has_default and value is None)
            if param.type == "integer":
                w = QSpinBox()
                w.setRange(int(param.minimum if param.minimum is not None else -10 ** 9),
                           int(param.maximum if param.maximum is not None else 10 ** 9))
                try:
                    w.setValue(int(value if value is not None else (param.default or 0)))
                except (TypeError, ValueError):
                    w.setValue(0)
                if unset:
                    w.setSpecialValueText("未填写")
                    w.setValue(w.minimum())
            else:
                w = QDoubleSpinBox()
                w.setDecimals(3)
                w.setRange(float(param.minimum if param.minimum is not None else -1e15),
                           float(param.maximum if param.maximum is not None else 1e15))
                try:
                    w.setValue(float(value if value is not None else (param.default or 0.0)))
                except (TypeError, ValueError):
                    w.setValue(0.0)
                w.setSingleStep(0.1 if pname == "scale" else 10.0)
                if unset:
                    w.setSpecialValueText("未填写")
                    w.setValue(w.minimum())
            def on_num(v, n=item.node, k=pname, it=item):
                self._set_arg(n, k, v, it)

            w.valueChanged.connect(on_num)
            if unset:
                # 用户直接键入最小值时 valueChanged 不一定发（值没变），
                # 编辑结束再写一次；但只有用户真的动过输入框才写，
                # 避免参数从别处更新后，失焦的旧控件又把旧值盖回去。
                state = {"typed": False}
                le = w.lineEdit()
                if le is not None:
                    le.textEdited.connect(lambda *_: state.__setitem__("typed", True))

                    def commit_typed(box=w, n=item.node, k=pname, it=item,
                                     st=state):
                        if not st["typed"]:
                            return
                        st["typed"] = False
                        self._set_arg(n, k, box.value(), it)

                    le.editingFinished.connect(commit_typed)
            return w
        w = QLineEdit()
        if isinstance(value, (list, dict)):
            w.setText(json.dumps(value, ensure_ascii=False))
        else:
            w.setText("" if value is None else str(value))
        if param.desc:
            w.setPlaceholderText(param.desc)
        w.editingFinished.connect(
            lambda le=w, n=item.node, k=pname, p=param: self._set_text_arg(le, n, k, p, item))
        return w

    def _set_arg(self, node: dict, key: str, value, item: FlowNodeItem) -> None:
        if value in (None, ""):
            node.setdefault("args", {}).pop(key, None)
        else:
            node.setdefault("args", {})[key] = value
        item.update()
        self.mark_dirty()

    def _set_text_arg(self, edit: QLineEdit, node: dict, key: str, param, item: FlowNodeItem) -> None:
        text = edit.text().strip()
        args = node.setdefault("args", {})
        if not text:
            args.pop(key, None)
            item.update()
            self.mark_dirty()
            return
        value = text
        if param.type == "array":
            value = [s.strip() for s in text.replace("，", ",").split(",") if s.strip()]
        elif param.type == "object":
            try:
                value = json.loads(text)
            except Exception:                   # noqa: BLE001 - 留原文，执行时会报错
                self.set_status("这个参数要填 JSON，格式还不对：例如 {\"人口\":\"sum\"}")
                return
        args[key] = value
        item.update()
        self.mark_dirty()

    def _sync_port_note(self, item: FlowNodeItem) -> None:
        sources = []
        for port in layer_ports(item.tool):
            srcs = self.edge_sources(item.node_id, port)
            if srcs:
                names = "、".join(self._node_items[s].title for s in srcs if s in self._node_items)
                sources.append(f"{PORT_LABELS.get(port, port)} ← {names}")
        if sources:
            lab = QLabel("已连线：" + "；".join(sources))
            lab.setObjectName("flowHint")
            lab.setWordWrap(True)
            self.props_layout.addWidget(lab)

    def _on_selection_changed(self) -> None:
        if self._loading or self._suppress_props:
            return
        selected = [i for i in self.scene.selectedItems() if isinstance(i, FlowNodeItem)]
        self._refresh_props(selected[-1] if selected else None)

    def _select_only(self, item: FlowNodeItem) -> None:
        """只改选中状态，别让 selectionChanged 顺手重建一遍属性面板。

        调用方紧接着会显式 `_refresh_props(item)`；不让信号先建一份再拆掉，
        既省一遍控件创建，也少一批刚建好就销毁的表单控件。
        """
        self._suppress_props = True
        try:
            self.scene.clearSelection()
            item.setSelected(True)
        finally:
            self._suppress_props = False

    # ---------------------------------------------------------------- 文件
    def _confirm_discard(self, prefix: str) -> bool:
        return QMessageBox.question(
            self, "流程设计", prefix + "\n当前内容还没保存，继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _flow_file(self, mode: str) -> str:
        try:
            FLOW_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:                       # noqa: BLE001 - 只影响默认目录
            pass
        safe = "".join(ch for ch in (self.flow.get("name") or "流程")
                       if ch not in '\\/:*?"<>|').strip() or "流程"
        if mode == "save":
            path, _f = QFileDialog.getSaveFileName(
                self, "保存流程", str(FLOW_DIR / f"{safe}.json"), "流程 JSON (*.json)")
        else:
            path, _f = QFileDialog.getOpenFileName(
                self, "打开流程", str(FLOW_DIR), "流程 JSON (*.json)")
        return path

    def save_flow_file(self) -> None:
        path = self._flow_file("save")
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self.flow, ensure_ascii=False, indent=2), "utf-8")
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(e))
            return
        self._mark_clean()
        self.set_status(f"已保存：{path}")

    def open_flow_file(self) -> None:
        if self.flow.get("nodes") and not self._confirm_discard("打开另一个流程会替换当前画布。"):
            return
        path = self._flow_file("open")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text("utf-8"))
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", str(e))
            return
        self.load_flow(data)
        self.set_status(f"已打开：{path}")

    def _last_path(self) -> Path:
        return FLOW_DIR / "_last.json"

    def _restore_last(self) -> None:
        if os.environ.get("GIS_AGENT_PERSIST") == "0":
            return
        path = self._last_path()
        if not path.exists():
            return
        try:
            self.load_flow(json.loads(path.read_text("utf-8")))
            self.set_status("已恢复上次的流程。")
        except Exception:                       # noqa: BLE001
            pass

    def _autosave(self) -> None:
        if os.environ.get("GIS_AGENT_PERSIST") == "0":
            return
        if not self.flow.get("nodes"):
            # 用户清空画布后关窗：别让下次打开又恢复上一次的旧流程
            try:
                self._last_path().unlink(missing_ok=True)
            except Exception:                   # noqa: BLE001
                pass
            return
        try:
            FLOW_DIR.mkdir(parents=True, exist_ok=True)
            self._last_path().write_text(
                json.dumps(self.flow, ensure_ascii=False, indent=2), "utf-8")
        except Exception:                       # noqa: BLE001
            pass

    def load_flow(self, data: dict) -> None:
        self.scene.clearSelection()
        for item in list(self._edge_items):
            self.scene.removeItem(item)
        self._edge_items.clear()
        for item in list(self._node_items.values()):
            self.scene.removeItem(item)
        self._node_items.clear()
        self._statuses.clear()

        self._loading = True
        try:
            self.flow = normalize_flow(data, self.store)
            for node in self.flow["nodes"]:
                self._create_node_item(node)
            for edge in self.flow["edges"]:
                self._create_edge_item(edge)
        finally:
            self._loading = False
        self.name_edit.setText(self.flow.get("name") or "未命名流程")
        self._mark_clean()
        # 让长名字从开头显示（Agent 生成的名字常常截在中间）
        self.name_edit.setCursorPosition(0)
        self._refresh_props(None)
        QTimer.singleShot(0, self.fit_view)

    # ---------------------------------------------------------------- 运行
    def _log(self, text: str) -> None:
        self.log.appendPlainText(text)

    def _set_running(self, on: bool) -> None:
        self.btn_run.setEnabled(not on)
        self.btn_stop.setEnabled(on)
        self.btn_new.setEnabled(not on)
        self.btn_open.setEnabled(not on)
        self.palette.setEnabled(not on)
        self.view.setInteractive(not on)
        self.props_scroll.setEnabled(not on)
        self.chat_input.setEnabled(not on and self._design_worker is None)
        self.btn_send.setEnabled(not on and self._design_worker is None)

    def run_flow(self) -> None:
        if self._runner is not None:
            return
        if self._design_worker is not None:
            self.set_status("Agent 正在设计流程，等它生成完再运行。")
            return
        errors, warnings = validate_flow(self.flow, self.store)
        if errors:
            self._log("无法运行：")
            for e in errors[:8]:
                self._log("  · " + e)
            self.set_status("流程还不完整：" + errors[0])
            QMessageBox.warning(self, "流程还不完整",
                                "\n".join("· " + e for e in errors[:8])
                                + ("\n…" if len(errors) > 8 else ""))
            return
        for w in warnings:
            self._log("提示：" + w)
        for nid in self._node_items:
            self._statuses[nid] = ("idle", "")
            self._node_items[nid].status = "idle"
            self._node_items[nid].message = ""
            self._node_items[nid].update()
        self._run_created = []
        self.log.clear()
        self._log("开始执行流程…")
        self._set_running(True)
        self.set_status("正在执行流程…")
        runner = FlowRunThread(self.store, deepcopy(self.flow), self)
        runner.node_event.connect(self._on_node_event)
        runner.finished_flow.connect(self._on_flow_finished)
        self._runner = runner
        runner.start()

    def stop_flow(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            self.set_status("正在停止…")

    def _on_node_event(self, kind: str, payload: dict) -> None:
        nid = str(payload.get("id") or "")
        item = self._node_items.get(nid)
        title = payload.get("title") or (item.title if item else nid)
        if kind == "start":
            status, message = "running", "执行中…"
            self._log(f"▶ {title} …")
        elif kind == "ok":
            status, message = "ok", payload.get("message") or "完成"
            self._log(f"✓ {title}：{message}")
            if payload.get("layer"):
                self._run_created.append(payload["layer"])
        elif kind == "warn":
            status, message = "warn", payload.get("message") or "完成（有提示）"
            self._log(f"! {title}：{message}")
            if payload.get("layer"):
                self._run_created.append(payload["layer"])
        else:
            status, message = "error", payload.get("message") or "失败"
            self._log(f"✗ {title}：{message}")
        self._statuses[nid] = (status, message)
        if item is not None:
            item.status = status
            item.message = _short(message, 26)
            item.update()

    def _on_flow_finished(self, res: dict) -> None:
        self._runner = None
        if self._closed:
            return
        self._set_running(False)
        cancelled = bool(res.get("cancelled"))
        ok = bool(res.get("ok"))
        self._log("")
        if cancelled:
            self._log("已停止。")
            self.set_status("流程已停止。")
        elif ok:
            n = len(res.get("created") or [])
            self._log(f"执行完成：{len(res.get('steps') or [])} 个节点" +
                      (f"，生成 {n} 个新图层。" if n else "。"))
            self.set_status("流程执行完成" + (f"，生成 {n} 个图层" if n else "。"))
        else:
            self._log(f"执行中断：{res.get('error') or '未知错误'}")
            self.set_status("执行中断：" + str(res.get("error") or "")[:60])

        created = res.get("created") or []
        # 流程里的修复/计算类节点是就地改图层的，旧数据在 store.edit_log 里；
        # 这场流程结束后推一条撤销记录，别留给下一次对话去「撤销」。
        edits = self.store.take_edit_log() if self.win is not None else []
        if edits:
            try:
                self.win._push_undo({"kind": "edit", "items": edits})
                for it in edits:
                    self.win.map.drop_cache(it["id"])
            except Exception as e:              # noqa: BLE001
                self._log(f"记录撤销失败：{e}")
        if self.win is not None and created:
            try:
                acts = [(m["id"], self.store.get(m["id"])) for m in created]
                acts = [(lid, lay) for lid, lay in acts if lay is not None]
                if acts:
                    self.win._push_undo({"kind": "add", "lids": [lid for lid, _ in acts],
                                         "layers": acts})
                self.win.current_layer = created[-1]["id"]
                self.win.refresh_layers()
                self.win.map.fit_layer(created[-1]["id"])
                self.win._persist_state()
                self.set_status(f"完成，生成 {len(created)} 个图层；已加入左栏图层列表。")
            except Exception as e:              # noqa: BLE001
                self._log(f"刷新界面失败：{e}")
        # 图层集合可能变了，属性面板 / 图层下拉要跟着刷新
        selected = [i for i in self.scene.selectedItems() if isinstance(i, FlowNodeItem)]
        self._refresh_props(selected[-1] if selected else None)

    # ---------------------------------------------------------------- Agent 对话
    def _append_chat(self, who: str, text: str) -> None:
        color = COLORS["accent"] if who == "Agent" else "#8a6a4f"
        safe = html.escape(text or "").replace("\n", "<br>")
        self.chat_log.append(
            f'<div style="margin:6px 0 2px 0;"><span style="color:{color};'
            f'font-size:10px;font-weight:600;">{html.escape(who)}</span></div>'
            f'<div style="margin:0 0 8px 0;">{safe}</div>')
        bar = self.chat_log.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _set_chat_options(self, options: list[str]) -> None:
        while self.chat_options_layout.count():
            it = self.chat_options_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                # 同 _clear_props：只隐藏 + 延后删除，别把按钮变成顶层窗口
                w.hide()
                w.deleteLater()
        options = [o for o in (options or []) if o.strip()][:5]
        self.chat_options.setVisible(bool(options))
        for opt in options:
            b = QPushButton(_short(opt, 16))
            b.setObjectName("chip")
            b.setToolTip(opt)
            b.clicked.connect(lambda _c=False, t=opt: self._pick_option(t))
            self.chat_options_layout.addWidget(b)
        self.chat_options_layout.addStretch(1)

    # ------------------------------------------------------ 输入框高度（可拖）
    def _chat_input_height(self) -> int:
        """输入框高度：从本地设置读，夹在可拖范围内（默认两行 64）。"""
        try:
            h = int(load_cfg().get("flow_chat_input_height") or 0)
        except Exception:
            h = 0
        return max(52, min(260, h or 64))

    def _on_chat_input_height(self, height: int) -> None:
        self.chat_input.setFixedHeight(max(52, min(260, int(height))))

    def _save_chat_input_height(self) -> None:
        """松手才落盘，别边拖边写设置文件。"""
        try:
            cfg = load_cfg()
            cfg["flow_chat_input_height"] = int(self.chat_input.height())
            save_cfg(cfg)
        except Exception:
            pass

    def _pick_option(self, text: str) -> None:
        self.chat_input.setPlainText(text)
        self.send_chat()

    def send_chat(self) -> None:
        text = self.chat_input.toPlainText().strip()
        if not text or self._design_worker is not None:
            return
        if self.planner is None:
            self._append_chat("Agent", "当前没有可用的 Agent（未配置规划器），先用左边的算子手动搭流程。")
            return
        if self._runner is not None:
            self.set_status("流程正在执行，等它跑完再让 Agent 改图。")
            return
        self.chat_input.clear()
        self._set_chat_options([])
        self._append_chat("你", text)
        self._chat_history.append({"role": "user", "content": text})
        self.btn_send.setEnabled(False)
        self.chat_input.setEnabled(False)
        self.chat_hint.setText("Agent 正在设计流程…")
        flow_snapshot = json.loads(json.dumps(self.flow, ensure_ascii=False))
        cfg = load_cfg()
        layer = getattr(self.win, "current_layer", None) if self.win is not None else None

        def job():
            return design_flow(self.planner, text, cfg, self._chat_history,
                               store=self.store, current_flow=flow_snapshot,
                               current_layer=layer)

        worker = Worker(job, self)
        worker.done.connect(self._on_design_done)
        worker.failed.connect(self._on_design_failed)
        self._design_worker = worker
        worker.start()

    def _chat_busy_done(self) -> None:
        self._design_worker = None
        busy = self._runner is not None
        self.btn_send.setEnabled(not busy)
        self.chat_input.setEnabled(not busy)
        self.chat_hint.setText("直接说需求即可；图层没点名就按当前图层搭，生成后会替换画布。")
        if not busy:
            self.chat_input.setFocus()

    def _on_design_failed(self, message: str) -> None:
        if self._closed:
            return
        self._chat_busy_done()
        self._append_chat("Agent", f"设计失败了：{message}")
        self.set_status("Agent 设计失败：" + message[:60])

    def _on_design_done(self, result) -> None:
        if self._closed:
            return
        self._chat_busy_done()
        if not isinstance(result, dict):
            self._append_chat("Agent", "没有拿到有效结果，换个说法再试。")
            return
        if result.get("error"):
            self._append_chat("Agent", str(result["error"]))
            self.set_status("Agent 没给出流程：" + str(result["error"])[:50])
            return
        flow = result.get("flow") or {}
        reply = str(result.get("reply") or "").strip()
        source = result.get("source") or ""
        if not flow.get("nodes"):
            self._append_chat("Agent", reply or "没有生成节点。")
            return
        self.load_flow(flow)
        self._mark_clean()
        body = reply or "已按你的描述搭好流程。"
        body += f"\n共 {len(flow['nodes'])} 个节点、{len(flow.get('edges') or [])} 条连线；点「▶ 运行」执行。"
        self._append_chat("Agent", body)
        self._chat_history.append({"role": "assistant",
                                   "content": json.dumps({"flow": flow}, ensure_ascii=False)[:1200]})
        self.set_status(f"Agent 已生成流程（{source or 'llm'}），检查参数后运行。")
        self.fit_view()

    # ---------------------------------------------------------------- 关闭
    def closeEvent(self, e):  # noqa: N802
        if self._runner is not None:
            keep = QMessageBox.question(
                self, "流程还在执行", "流程还在执行，停止并关闭吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if keep != QMessageBox.Yes:
                e.ignore()
                return
            self._runner.cancel()
            self._runner.wait(8000)
            if self._runner is not None and self._runner.isRunning():
                # 大图层算子可能还在收尾：摘掉 parent，靠 _alive 保住线程对象
                self._runner.setParent(None)
        self._runner = None
        self._closed = True
        self._set_running(False)
        if self.win is not None:
            try:
                self.win.refresh_layers()
            except Exception:                   # noqa: BLE001
                pass
        self._autosave()
        self._design_worker = None
        super().closeEvent(e)
