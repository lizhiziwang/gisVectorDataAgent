"""主窗口：三栏工作台（图层 / 地图 / 对话），纯 Qt 控件，无 Web 引擎。"""
from __future__ import annotations

import atexit
import ctypes
import inspect
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import (QEvent, QEventLoop, QObject, QPoint, QPointF, QRect, QRectF, QSize,
                            Qt, QTimer, QUrl, Signal)

from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetrics,
                           QGuiApplication, QKeySequence,
                           QPainter, QPen, QShortcut)
from PySide6.QtWidgets import (QApplication, QAbstractButton, QAbstractItemView, QCheckBox,
                               QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QProgressDialog, QScrollArea, QSizeGrip,
                               QSizePolicy, QSplitter, QSplitterHandle, QStackedWidget,
                               QTabBar, QTabWidget, QToolButton, QToolTip, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from app import custom_ops, tool_prefs
from app import db_conn as app_db
from app.agent import Planner, run_agent, run_plan
from app.chat_context import clarify_prompt, clean_history
from app.config import explain, is_ready, load_cfg, save_cfg
from app.engine import BACK_OPS, Layer, Store
from app.gdb import is_gdb_path, read_gdb_layers
from app.io_utils import export_layer as write_layer_file
from app.io_utils import extract_zip, file_info, load_any, read_layer
from app.raster import RASTER_EXTS, RasterError, is_raster_path, read_info
from app.models import LayerRecord, Message, Part
from app.memory import MemoryManager
from app.mentions import (ambiguity_question, apply_choice, mentions_note,
                          not_found_note, parse_mentions, resolve_mentions,
                          strip_mentions)
from app.runtime import (AgentRuntime, PRIORITY_CHAT, PRIORITY_EXPORT, PRIORITY_IMPORT,
                         PRIORITY_OPGEN, TaskScheduler, recover_interrupted_runs)
from app.samples import ensure_samples
from app.storage import AgentStore
from app.tool_registry import template_map
from app.tool_catalog import tool_tree

from .chat import ChatPanel, PlanCard, Worker
from .agent_settings import AgentSettingsDialog
from .branding import app_icon, icon_pixmap, make_icon
from .compare import MapCompareDialog, MapCompareWidget
from .dbpanel import DbConnectionsPanel
from .digitize import Digitizer
from .dialogs import (ChoiceDialog, ImportDataDialog, ImportDialog, LayerPropertiesDialog,
                      NewToolDialog, OperatorDialog, TableDialog)
from .flow_design import FlowDesignDialog
from .format import fmt_num
from .icons import action_icon, flow_icon
from .mapview import MapView
from .terminal import TerminalPage
from .style_dialog import LayerStyleDialog
from .taskcenter import TaskNotice
from .theme import COLORS, QSS
from .widgets import ElideLabel
from .workspace import WorkspacePanel
from .pyramid import PyramidWorker, has_overviews, overview_factors
from .stepconfirm import ChoiceGate, StepConfirmDialog, StepConfirmGate

FILE_FILTER = ("矢量与栅格 (*.zip *.shp *.geojson *.json *.gpkg *.kml *.gml *.csv *.tif *.tiff *.img *.vrt *.jp2 *.gdb);;"
               "矢量数据 (*.zip *.shp *.geojson *.json *.gpkg *.kml *.gml *.csv *.gdb);;"
               "栅格数据 (*.tif *.tiff *.img *.vrt *.jp2);;"
               "Shapefile 压缩包 (*.zip);;GeoJSON (*.geojson *.json);;"
               "GeoPackage (*.gpkg);;CSV (*.csv);;所有文件 (*.*)")

#: 标准控件（QTextEdit / QLineEdit / QFileDialog…）的中文翻译器。
#: 不装它，右键菜单会是 Qt 内置的英文 Undo / Redo / Cut / Copy / Paste。
_QT_TRANSLATOR = None

#: 图例：最多占多高（超出内部滚动）、多宽、单行图层名多宽（超出省略号，
#: 完整名字放 tooltip）。图例是地图上的辅助信息，不能盖掉半个画面。
LEGEND_MAX_H = 168
LEGEND_MAX_W = 300
LEGEND_NAME_W = 208


def install_qt_translations(app=None) -> None:
    """加载 Qt 自带的中文翻译，让标准右键菜单 / 原生对话框显示中文。

    `QTranslator` 必须由 Python 侧持有引用，否则会被回收，菜单又变回英文。
    找不到翻译文件时静默跳过（不影响功能，只是菜单仍是 Qt 默认英文）。
    """
    global _QT_TRANSLATOR
    if _QT_TRANSLATOR is not None:
        return
    app = app or QApplication.instance()
    if app is None:
        return
    try:
        from PySide6.QtCore import QLibraryInfo, QTranslator
        path = QLibraryInfo.path(QLibraryInfo.TranslationsPath)
        tr = QTranslator(app)
        if not tr.load("qtbase_zh_CN", path):
            return
        app.installTranslator(tr)
        _QT_TRANSLATOR = tr
    except Exception:
        return


TOOL_TEMPLATES = template_map()


def describe_layer(lay) -> str:
    """一句话描述图层（矢量说要素数，栅格说像元尺寸，在线地图说加载方式）。"""
    if getattr(lay, "online", None):
        from app.online_map import method_label
        return f"「{lay.name}」（在线地图 · {method_label(lay.online.get('method'))}）"
    if getattr(lay, "is_raster", False):
        i = lay.info
        return f"「{lay.name}」（{i.width}×{i.height} 像元 · {i.bands} 波段）"
    try:
        return f"「{lay.name}」（{lay.meta()['count']:,} 要素）"
    except Exception:
        return f"「{lay.name}」"


# --------------------------------------------------------------------------- 图标
# 图标几何与绘制在 native/branding.py：主窗口、任务栏、启动画面共用一份、
# 这里保留旧名字 `_icon_pixmap`（tools/make_icon_assets.py 等还在用）。
_icon_pixmap = icon_pixmap


# 工具库的两级分类（只影响展示顺序；不在这里的算子会落到「其他 / 我的工具」）
# 分组表放在 app/tool_catalog.py：左栏工具库和 Agent 设置里的「工具」页共用一份，
# 否则设置页删/停用了工具、左栏还按旧清单显示，两边会打架。
TOOL_SPEC_BY_NAME: dict[str, str] = {}
#: 算子名与分组（自定义算子按新建时选的分组归位；没选就是「我的工具」）
TOOL_SPEC_GROUP: dict[str, str] = {}



class CollapsibleSection(QFrame):
    """工具库里的可收缩分类面板。

    两级都用它：
    · level="kind"  → 「矢量」「栅格」这种一级分类，body 里放下一级分组的 section；
    · level="group" → 「几何构造」「分析」这种功能分组，body 里放两列工具按钮。
    """

    def __init__(self, title: str, count: int = 0, level: str = "group",
                 collapsed: bool = False, parent=None):
        super().__init__(parent)
        self._title = title
        self._count = int(count)
        self._level = level
        self._chip_count = 0
        self.setObjectName("toolKindCard" if level == "kind" else "toolGroupCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = QPushButton()
        self.header.setObjectName("toolKindHeader" if level == "kind" else "toolGroupHeader")
        self.header.setCheckable(True)
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.header.setToolTip("点击展开 / 收起")
        root.addWidget(self.header)

        self.body = QWidget()
        self.body.setObjectName("toolKindBody" if level == "kind" else "toolGroupBody")
        if level == "kind":
            self.body_layout = QVBoxLayout(self.body)
            self.body_layout.setContentsMargins(3, 0, 3, 5)
            self.body_layout.setSpacing(0)
        else:
            self.body_layout = QGridLayout(self.body)
            self.body_layout.setContentsMargins(10, 0, 5, 4)
            self.body_layout.setHorizontalSpacing(4)
            self.body_layout.setVerticalSpacing(2)
            self.body_layout.setColumnStretch(0, 1)
            self.body_layout.setColumnStretch(1, 1)
        root.addWidget(self.body)

        # 先定初值再连信号：初始化时不应该被当成用户操作写进折叠状态
        self.header.setChecked(not collapsed)
        self._sync()
        self.header.toggled.connect(self._on_toggled)

    def _sync(self) -> None:
        expanded = self.header.isChecked()
        arrow = "▾" if expanded else "▸"
        self.header.setText(f"{arrow}  {self._title}    {self._count}")
        self.body.setVisible(expanded)

    def _on_toggled(self, expanded: bool) -> None:
        self._sync()

    def add_chip(self, button: QPushButton, span: int = 1) -> None:
        row, col = divmod(self._chip_count, 2)
        if span >= 2:
            # 单入口（例如「在线地图」）横跨两列，点击区更明显，也不像半空一行。
            self.body_layout.addWidget(button, row, 0, 1, 2)
            self._chip_count += 2
        else:
            self.body_layout.addWidget(button, row, col)
            self._chip_count += 1

    def add_section(self, section: "CollapsibleSection") -> None:
        self.body_layout.addWidget(section)

    def is_expanded(self) -> bool:
        return bool(self.header.isChecked())


def _migrate_layer_order(descs: list[dict], version) -> list[dict]:
    """把旧会话的图层顺序迁移成「面板顺序 = 渲染顺序」。

    以前的会话里，渲染顺序不完全看面板：栅格永远铺在最底下（矢量叠上去），
    背景类算子（缓冲区/融合/网格…）也被强制压到底部。现在顺序完全由面板
    决定，不迁移的话恢复会话后栅格/背景算子会突然盖住原来的图层。

    迁移就是按**旧的渲染顺序**重排：栅格 → 背景类算子 → 其它矢量，各自保持
    原来的相对顺序。画面和以前一模一样，面板顺序也和渲染顺序对上了
    （`layer_order >= 2` 的会话不需要动）。
    """
    try:
        if int(version or 1) >= 2:
            return list(descs)
    except (TypeError, ValueError):
        pass

    def is_raster(d: dict) -> bool:
        return str(d.get("kind") or "vector") == "raster"

    rasters = [d for d in descs if is_raster(d)]
    back = [d for d in descs if not is_raster(d)
            and str(d.get("op") or "") in BACK_OPS]
    rest = [d for d in descs if not is_raster(d)
            and str(d.get("op") or "") not in BACK_OPS]
    if not rasters and not back:
        return list(descs)
    return rasters + back + rest


def _place_raster_bottom(store, lay) -> None:
    """把新导入的栅格放到「所有栅格之上、矢量之下」的位置。

    渲染顺序改成跟着图层列表走之后，导入的栅格如果直接追加到列表最上面，
    就会把已有的地块/道路整片盖住；以前栅格固定铺底，没有这个问题。
    这里保持原来的默认观感：栅格仍在矢量下面，多张栅格按导入顺序叠放
    （后导入的压在先导入的上面）。想在矢量上面看栅格，在图层面板里往上拖。
    """
    ids = [lid for lid in store.layers if lid != lay.id]
    rasters = [lid for lid in ids if getattr(store.layers[lid], "is_raster", False)]
    at = ids.index(rasters[-1]) + 1 if rasters else 0
    store.reorder(ids[:at] + [lay.id] + ids[at:])


class _DropLine(QWidget):
    """拖拽插入位置的提示：一条细线 + 左端一个小圆点（画在行控件之上）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFixedHeight(9)
        self.hide()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            cy = self.height() / 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#d97757"))
            p.drawEllipse(QPointF(4.5, cy), 3.2, 3.2)
            p.drawRoundedRect(QRectF(8.0, cy - 1.0, max(1.0, self.width() - 14.0), 2.0),
                              1.0, 1.0)
        finally:
            p.end()


class LayerListWidget(QListWidget):
    """图层面板列表：按住行上下拖拽就能调整图层上下顺序。

    列表最上面一行 = 压在最上面的图层，往下依次降低（和 QGIS 一致）。
    没有用 Qt 自带的 `InternalMove`：列表项里塞了 `setItemWidget(LayerRow)`，
    Qt 重排时会用 mimeData 重建模型行，行控件会被丢掉。这里自己做：

    · 按下记住行号（行为没超过 `startDragDistance` 就照常点选/双击）；
    · 拖动时只在插入位置画一条橙色提示线，不改列表；
    · 松手后发出 `reordered(图层 id, 目标行号)`，由主窗口改 `Store` 顺序，
      再统一 `refresh_layers()` —— 数据只在一个地方改，不和视图互相打架。
    """

    #: 图层 id，目标行号（0 = 最上面一层）
    reordered = Signal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setDragEnabled(False)      # 不用 Qt 自带拖拽（会和行控件冲突，
        self.setAcceptDrops(False)
        self._press_pos: QPoint | None = None
        self._press_row = -1
        self._drag_row = -1
        self._drop_row = -1
        self._last_pos = QPoint()
        self._dragging = False
        self._line = _DropLine(self.viewport())
        self._line.setObjectName("layerDropLine")
        self._line.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        # 拖到列表上下边缘时自动滚动（图层多到超出面板时也能拖到底，
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(45)
        self._scroll_timer.timeout.connect(self._auto_scroll)

    # ------------------------------------------------------------------ 拖拽
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            pos = e.position().toPoint()
            row = self.indexAt(pos).row()
            if row >= 0:
                self._press_pos = pos
                self._press_row = row
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._press_row >= 0 and self._press_pos is not None \
                and e.buttons() & Qt.LeftButton:
            pos = e.position().toPoint()
            if not self._dragging and (pos - self._press_pos).manhattanLength() \
                    >= QApplication.startDragDistance():
                self._begin_drag()
            if self._dragging:
                self._last_pos = pos
                self._update_drag(pos)
                e.accept()
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._dragging:
            self._finish_drag()
            e.accept()
            return
        self._reset_drag()
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):  # noqa: N802
        if self._dragging and e.key() == Qt.Key_Escape:
            self._reset_drag()
            e.accept()
            return
        super().keyPressEvent(e)

    def _begin_drag(self) -> None:
        self._dragging = True
        self._drag_row = self._press_row
        self._drop_row = self._drag_row if self._drag_row >= 0 else 0
        self.setCursor(Qt.ClosedHandCursor)
        self._scroll_timer.start()
        self._update_drag(self._last_pos if not self._last_pos.isNull()
                          else (self._press_pos or QPoint()))

    def _update_drag(self, pos: QPoint) -> None:
        drop = self._drop_row_at(pos.y())
        self._drop_row = drop
        y = self._line_y(drop)
        self._line.setGeometry(0, y, self.viewport().width(), 9)
        self._line.show()
        self._line.raise_()

    def _drop_row_at(self, y: int) -> int:
        """按鼠标 y 算插入行号：0..count()（和列表行号同一套下标）。"""
        n = self.count()
        if n <= 0:
            return 0
        vp = self.viewport()
        y = max(0, min(int(y), max(0, vp.height() - 1)))
        row = self.indexAt(QPoint(6, y)).row()
        if row < 0:
            # 空白处（最后一行下面）：落到最底
            last = self.visualItemRect(self.item(n - 1))
            return n if y >= last.center().y() else 0
        rect = self.visualItemRect(self.item(row))
        return row if y < rect.center().y() else row + 1

    def _line_y(self, row: int) -> int:
        """插入线所处的边界 y，换算成 9px 提示条的上边缘。"""
        n = self.count()
        if n <= 0:
            return 0
        if row <= 0:
            y = self.visualItemRect(self.item(0)).top()
        elif row >= n:
            y = self.visualItemRect(self.item(n - 1)).bottom() + 1
        else:
            y = self.visualItemRect(self.item(row)).top()
        return max(0, min(y - 4, max(0, self.viewport().height() - 9)))

    def _auto_scroll(self) -> None:
        if not self._dragging:
            return
        vp = self.viewport()
        y = self._last_pos.y()
        step = 0
        if y < 16:
            step = -max(2, (16 - y) // 2)
        elif y > vp.height() - 16:
            step = max(2, (y - (vp.height() - 16)) // 2)
        if step:
            bar = self.verticalScrollBar()
            old = bar.value()
            bar.setValue(old + step)
            if bar.value() != old:
                self._update_drag(self._last_pos)

    def _finish_drag(self) -> None:
        row = self._drag_row
        drop = self._drop_row
        lid = ""
        if 0 <= row < self.count():
            lid = str(self.item(row).data(Qt.UserRole) or "")
        # 拖到自己的上面 / 下面（位置没变）就别白改一次顺序
        target = drop - 1 if drop > row else drop
        changed = bool(lid) and 0 <= target < self.count() and target != row
        self._reset_drag()
        if changed:
            # 顺序改完会 refresh_layers() 重建所有行，这里等事件返回再发信号，
            # 免得在行控件自己的事件处理里把它删掉
            QTimer.singleShot(0, lambda: self.reordered.emit(lid, target))

    def _reset_drag(self) -> None:
        self._scroll_timer.stop()
        self._line.hide()
        if self._dragging:
            self.unsetCursor()
        self._dragging = False
        self._press_pos = None
        self._press_row = -1
        self._drag_row = -1
        self._drop_row = -1
        self._last_pos = QPoint()

    def cancel_drag(self) -> None:
        """列表要重建（行控件会被 clear() 删掉）前，先收掉正在进行的拖拽。"""
        if self._dragging or self._press_row >= 0:
            self._reset_drag()


class LayerRow(QWidget):
    """图层列表里的一行：色块 + 名称 + 元信息 + 显隐按钮。"""

    def __init__(self, layer, visible: bool, on_toggle, parent=None):
        super().__init__(parent)
        self.layer = layer
        vl = QVBoxLayout(self)
        vl.setContentsMargins(9, 6, 6, 6)
        vl.setSpacing(1)

        top = QHBoxLayout()
        top.setSpacing(7)
        sw = QLabel()
        sw.setFixedSize(9, 9)
        sw.setStyleSheet(f"background:{layer.color};border-radius:2px;")
        top.addWidget(sw, 0, Qt.AlignTop)
        self.name = ElideLabel(layer.name)
        self.name.setStyleSheet("font-size:12px;font-weight:600;")
        top.addWidget(self.name, 1)

        self.eye = QCheckBox()
        self.eye.setChecked(visible)
        self.eye.setFixedSize(16, 16)
        self.eye.setCursor(Qt.PointingHandCursor)
        self.eye.setToolTip("显示 / 隐藏该图层")
        self.eye.setStyleSheet("QCheckBox::indicator{width:13px;height:13px;}")
        self.eye.toggled.connect(lambda checked: on_toggle(layer.id, checked))
        top.addWidget(self.eye, 0, Qt.AlignTop)
        vl.addLayout(top)

        meta = layer.meta()
        # 栅格的 meta["count"] 是像元数，显示成「要素」会误导（88,000 像元 ≠ 288,000 要素），
        ras = meta.get("raster")
        if ras and ras.get("online"):
            from app.online_map import method_short
            sub_text = f"在线地图 · {method_short(ras['online'].get('method'))}"
        elif ras:
            sub_text = (f"{ras['width']}×{ras['height']} · {ras['bands']} 波段"
                        f" · {meta['crs']}")
        else:
            cnt = meta["count"]
            if cnt <= 0 and getattr(layer, "db_spec", None):
                # 从没 analyze 过的库表：reltuples 是 -1，别谎报「0 要素」
                sub_text = f"要素数未统计 · {meta['geomType']} · {meta['crs']}"
            else:
                sub_text = (f"{fmt_num(cnt)} 要素 · {meta['geomType']}"
                            f" · {meta['crs']}")
        sub = QLabel(sub_text)
        sub.setObjectName("muted")
        vl.addWidget(sub)


class _TaskBridge(QObject):
    """把 TaskScheduler 的 worker 线程事件转成 Qt 主线程 signal。"""
    event = Signal(str, str, object)


class WindowButton(QPushButton):
    """无边框窗口控制按钮：自绘线性图标，悬停暖底，关闭用陶土色。"""

    _LABELS = {"min": "最小化", "max": "最大化", "restore": "还原", "close": "关闭"}
    _TEXTS = {"min": "—", "max": "□", "restore": "❐", "close": "×"}

    def __init__(self, kind: str, parent=None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._hover = False
        self.setFixedSize(32, 26)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setObjectName("winClose" if kind == "close" else "winCtrl")
        # 图标由 paintEvent 绘制；文本只留给辅助技术 / 兼容旧断言
        self.setText(self._TEXTS.get(kind, ""))
        self.setAccessibleName(self._LABELS.get(kind, ""))

    def set_kind(self, kind: str) -> None:
        if kind == self._kind:
            return
        self._kind = kind
        self.setText(self._TEXTS.get(kind, ""))
        self.setAccessibleName(self._LABELS.get(kind, ""))
        self.update()

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        super().enterEvent(e)
        self.update()

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        super().leaveEvent(e)
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        close = self._kind == "close"
        hover = self._hover or self.isDown()
        if hover:
            if close:
                bg = QColor("#b8563a" if self.isDown() else COLORS["accent"])
            else:
                bg = QColor("#e9e3d5" if self.isDown() else "#f2efe6")
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 7, 7)
        color = QColor("#ffffff" if close and hover else
                       COLORS["ink"] if hover else COLORS["muted"])
        pen = QPen(color, 1.35)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        cx, cy = w / 2.0, h / 2.0
        if self._kind == "min":
            p.drawLine(QPointF(cx - 5, cy), QPointF(cx + 5, cy))
        elif self._kind == "max":
            p.drawRoundedRect(QRectF(cx - 5, cy - 5, 10, 10), 2.2, 2.2)
        elif self._kind == "restore":
            # 后窗只留左上两个边，前窗完整，10px 下比两个全框更干净
            p.drawLine(QPointF(cx - 5.5, cy - 2), QPointF(cx - 5.5, cy - 5.5))
            p.drawLine(QPointF(cx - 5.5, cy - 5.5), QPointF(cx - 2, cy - 5.5))
            p.drawRoundedRect(QRectF(cx - 2.5, cy - 2.5, 8, 8), 2.2, 2.2)
        else:
            p.drawLine(QPointF(cx - 4.5, cy - 4.5), QPointF(cx + 4.5, cy + 4.5))
            p.drawLine(QPointF(cx + 4.5, cy - 4.5), QPointF(cx - 4.5, cy + 4.5))


class AssistantSwitch(QAbstractButton):
    """顶栏助手图标开关。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("chatSwitch")
        self.setCheckable(True)
        self.setFixedSize(32, 32)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("显示空间分析助手")
        self.setToolTip("显示或隐藏右侧空间分析助手")

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.underMouse():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#f2efe6"))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 7, 7)

        color = QColor("#c96442" if self.isChecked() else "#9a968c")
        painter.setPen(QPen(color, 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(7, 9, 18, 15), 5, 5)
        painter.drawLine(QPointF(16, 6), QPointF(16, 9))
        painter.drawEllipse(QRectF(15, 4, 2, 2))
        painter.drawLine(QPointF(7, 16), QPointF(5, 16))
        painter.drawLine(QPointF(25, 16), QPointF(27, 16))
        painter.setBrush(color)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(11, 15, 2.5, 2.5))
        painter.drawEllipse(QRectF(18.5, 15, 2.5, 2.5))
        painter.setPen(QPen(color, 1.3, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(13, 21), QPointF(19, 21))


class _TitleBar(QFrame):
    """无边框窗口的自绘标题栏：拖动 / 双击最大化。"""

    def __init__(self, win: "MainWindow", parent=None):
        super().__init__(parent)
        self._win = win
        self._press: QPoint | None = None
        self.setCursor(Qt.ArrowCursor)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            h = self._win.windowHandle()
            try:
                if h is not None and h.startSystemMove():
                    self._press = None
                    e.accept()
                    return
            except Exception:
                pass
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._press is not None and e.buttons() & Qt.LeftButton:
            now = e.globalPosition().toPoint()
            delta = now - self._press
            self._win.move(self._win.pos() + delta)
            self._press = now
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._press = None
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._win.toggle_maximize()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


# ---------------------------------------------------------------------------
# 无边框窗口的边框缩放
# ---------------------------------------------------------------------------
# 窗口用了 FramelessWindowHint，Windows 和 Qt 对 WM_NCHITTEST 一律回 HTCLIENT，
# 鼠标贴到窗口边缘不变形光标、也拖不动尺寸，只能用右下角那个 14px 的尺寸手柄。
# 最稳的做法是回答 WM_NCHITTEST，把边缘识别成系统边框——缩放、光标形状、贴边
# 半屏、高 DPI 命中全交回系统，和普通窗口完全一致。
_WM_NCHITTEST = 0x0084

#: 边缘位置（纯整数位掩码，方便单测，不依赖 Qt 的 flag 类型，
EDGE_LEFT = 1
EDGE_RIGHT = 2
EDGE_TOP = 4
EDGE_BOTTOM = 8

#: 边框热区宽度（逻辑像素）。和 Windows 自带的 SM_CXSIZEFRAME+SM_CXPADDEDBORDER
#: 差不多（100% 缩放下约 8px），好抓又不会把标题栏按钮、左栏边缘吃掉太多。
RESIZE_MARGIN = 8

#: 边缘号码 → Windows 的 HT* 命中码
_HT_CODES = {
    EDGE_LEFT: 10,                     # HTLEFT
    EDGE_RIGHT: 11,                    # HTRIGHT
    EDGE_TOP: 12,                      # HTTOP
    EDGE_BOTTOM: 15,                   # HTBOTTOM
    EDGE_LEFT | EDGE_TOP: 13,          # HTTOPLEFT
    EDGE_RIGHT | EDGE_TOP: 14,         # HTTOPRIGHT
    EDGE_LEFT | EDGE_BOTTOM: 16,       # HTBOTTOMLEFT
    EDGE_RIGHT | EDGE_BOTTOM: 17,      # HTBOTTOMRIGHT
}


def edge_at(pos: QPoint, rect, margin: int = RESIZE_MARGIN) -> int:
    """`pos`（屏幕坐标）落在 `rect` 的哪条边上；0 表示不在边框上。

    `rect` 接受 QRect / QRectF（只用到 left/top/right/bottom）。
    """
    if pos.x() < rect.left() or pos.x() > rect.right():
        return 0
    if pos.y() < rect.top() or pos.y() > rect.bottom():
        return 0
    edge = 0
    if pos.x() - rect.left() < margin:
        edge |= EDGE_LEFT
    if rect.right() - pos.x() < margin:
        edge |= EDGE_RIGHT
    if pos.y() - rect.top() < margin:
        edge |= EDGE_TOP
    if rect.bottom() - pos.y() < margin:
        edge |= EDGE_BOTTOM
    return edge


def hit_test_code(edge: int) -> int:
    "边缘位 → WM_NCHITTEST 的返回值；0 表示交回 Qt 当普通客户区处理。"
    return _HT_CODES.get(int(edge), 0)


def msg_screen_point(msg) -> QPoint:
    "从 WM_NCHITTEST 的 MSG.lParam 取出鼠标屏幕坐标（物理像素，可负）。"
    x = ctypes.c_short(msg.lParam & 0xFFFF).value
    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
    return QPoint(x, y)


#: WS_THICKFRAME：系统的「可拖边框」样式。
_WS_THICKFRAME = 0x00040000
_GWL_STYLE = -16
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOZORDER, _SWP_NOACTIVATE, _SWP_FRAMECHANGED = (
    0x0001, 0x0002, 0x0004, 0x0010, 0x0020)


def add_thick_frame(win) -> bool:
    """给无边框窗口补 WS_THICKFRAME（系统的「可拖边框」样式）。

    frameless + WS_POPUP 的窗口客户区仍是整窗（Qt 自己处理 WM_NCCALCSIZE），
    实测补完样式后窗口尺寸、客户区、每个像素都和之前一模一样；作用是让
    WM_NCLBUTTONDOWN(HTLEFT…) 能走进系统的拖拽缩放循环，也让贴边半屏等
    行为和无边框普通窗口一致。
    """
    if sys.platform != "win32":
        return False
    try:
        if QGuiApplication.platformName() != "windows":
            return False
    except Exception:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowLongPtrW.restype = ctypes.c_longlong
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetWindowLongPtrW.restype = ctypes.c_longlong
        user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                             ctypes.c_longlong]
        hwnd = int(win.winId())
        style = user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
        if style & _WS_THICKFRAME:
            return False
        user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, style | _WS_THICKFRAME)
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                            _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOZORDER
                            | _SWP_NOACTIVATE | _SWP_FRAMECHANGED)
        return True
    except Exception:  # noqa: BLE001
        return False


class ResizeHandle(QFrame):
    """面板边缘的拖拽把手：横向拖动即可改那一栏的宽度。

    对话面板以前是写死 412px 的，窄屏上不够用、宽屏上又浪费地方。
    这里给它一条 6px 的把手，行为和常见 IDE 的分隔条一致：
    · 按住左键左右拖 → 实时改宽度；
    · 双击 → 恢复默认宽度；
    · 松手 → 把宽度记到本地设置里，下次打开还在。

    左栏用的是同一个把手（`invert=True`）：把手贴在左栏右缘，所以往右拖
    才是变宽，和贴右缘的对话面板方向相反。
    """

    MIN_W = 340
    MAX_W = 640
    DEFAULT_W = 412

    def __init__(self, on_width=None, parent=None, min_w=None, max_w=None,
                 default_w=None, invert: bool = False, tip: str | None = None,
                 on_begin=None, on_end=None):
        super().__init__(parent)
        self.setObjectName("resizeHandle")
        self.setFixedWidth(6)
        # SizeHorCursor：左右双箭头，正是「横向调宽」的语义
        # （Qt 6 里已经没有 SplitCursor 这个形状了）
        self.setCursor(Qt.SizeHorCursor)
        self.min_w = int(min_w if min_w is not None else self.MIN_W)
        self.max_w = int(max_w if max_w is not None else self.MAX_W)
        self.default_w = int(default_w if default_w is not None else self.DEFAULT_W)
        self.invert = bool(invert)
        self.setToolTip(tip or "拖动调整对话面板宽度 · 双击恢复默认")
        self._on_width = on_width
        self._on_begin = on_begin
        self._on_end = on_end
        self._panel_ref = None
        self._press_x = 0
        self._press_w = 0
        self._dragging = False

    # ------------------------------------------------------------------ 事件
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._press_x = e.globalPosition().x()
            self._press_w = self._panel_width()
            self._dragging = True
            self.setCursor(Qt.ClosedHandCursor)
            if self._on_begin:
                self._on_begin()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._dragging and e.buttons() & Qt.LeftButton:
            # 贴右缘（对话面板）：往左拖 = 变宽；贴左栏右缘：往右拖 = 变宽
            delta = e.globalPosition().x() - self._press_x
            if not self.invert:
                delta = -delta
            self._set_width(self._press_w + delta)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._dragging:
            self._dragging = False
            self.setCursor(Qt.SizeHorCursor)
            if self._on_end:
                self._on_end()
            if self._on_width:
                self._on_width(self._panel_width())
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._set_width(self.default_w)
            if self._on_width:
                self._on_width(self.default_w)
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    # ------------------------------------------------------------------ 宽度
    def _panel_width(self) -> int:
        return self._panel_ref.width() if self._panel_ref is not None else self.default_w

    def _set_width(self, width: int) -> None:
        w = max(self.min_w, min(self.max_w, int(width)))
        if self._panel_ref is not None:
            self._panel_ref.setFixedWidth(w)

    def set_panel(self, panel) -> None:
        self._panel_ref = panel


class _SideHandle(QSplitterHandle):
    """分隔条的把手：双击恢复默认比例。

    双击事件落在 handle 上（QSplitterHandle 自己吃掉了），所以转发回
    `SideSplitter.reset_sizes()`，而不是在 splitter 上写 mouseDoubleClickEvent。
    """

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.splitter().reset_sizes()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


class SideSplitter(QSplitter):
    """左栏上下两块（图层 / 工具库）之间的拖拽分隔条。

    这两块的高度原来是布局按 stretch 硬分配的：图层一多，上面就只剩一条能滚动
    的小窗，工具库却常年占着固定高度。换成 QSplitter 后可以按当下的需要拖 ——
    整理图层时把上面拉大，翻工具时把下面拉大。

    和右栏的 `ResizeHandle` 保持同一套手感：松手记住高度（`sidebar_split` 写进
    本地设置），双击分隔条恢复默认比例。
    """

    #: 两块的最小高度：低于这个值，要么图层看不见、要么工具库只剩标题
    MIN_TOP = 160
    MIN_BOTTOM = 170

    def __init__(self, parent=None):
        super().__init__(Qt.Vertical, parent)
        self.setChildrenCollapsible(False)
        self.setHandleWidth(6)
        #: 双击恢复默认后也要存盘，由 MainWindow 挂上来
        self.on_reset = None

    def createHandle(self):  # noqa: N802
        return _SideHandle(self.orientation(), self)

    def default_sizes(self) -> list[int]:
        """默认比例：上面略小一点（图层列表通常比工具库短）。"""
        h = max(self.height(), 480)
        top = max(self.MIN_TOP, round(h * 0.46))
        return [top, max(self.MIN_BOTTOM, h - top - self.handleWidth())]

    def saved_sizes(self) -> list[int]:
        """上次拖出来的高度；没存过或者数值不像话就返回空列表。"""
        try:
            sizes = list(load_cfg().get("sidebar_split") or [])
            top, bottom = int(sizes[0]), int(sizes[1])
        except (TypeError, ValueError, IndexError):
            return []
        if top < self.MIN_TOP or bottom < self.MIN_BOTTOM:
            return []
        return [top, bottom]

    def reset_sizes(self) -> None:
        """回到默认比例（双击分隔条走这里）。"""
        self.setSizes(self.default_sizes())
        if self.on_reset:
            self.on_reset()


class _EmptyConvPage(QWidget):
    """「＋」新建出来的空白标签页：让用户选新建对话还是新建终端。"""

    pick_chat = Signal()
    pick_terminal = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("emptyConvPage")
        self.setAttribute(Qt.WA_StyledBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 22, 22, 22)
        lay.setSpacing(0)
        lay.addStretch(1)

        mark = QLabel("✳")
        mark.setAlignment(Qt.AlignCenter)
        mark.setStyleSheet("color:#d97757;font-size:26px;")
        lay.addWidget(mark)

        title = QLabel("这个标签页还是空的")
        title.setObjectName("emptyConvTitle")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)

        hint = QLabel("选一种用法开始：对话是给 Agent 下指令，终端是直接跑命令。\n"
                      "两者共用同一批图层，只是互不打扰。")
        hint.setObjectName("emptyConvHint")
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        lay.addWidget(hint)

        lay.addSpacing(14)
        self.chat_btn = QPushButton("新建对话")
        self.chat_btn.setObjectName("convChoice")
        self.chat_btn.setCursor(Qt.PointingHandCursor)
        self.chat_btn.setToolTip("开一份新对话：历史独立，图层共用")
        self.chat_btn.clicked.connect(lambda _c=False: self.pick_chat.emit())
        lay.addWidget(self.chat_btn, 0, Qt.AlignHCenter)

        self.term_btn = QPushButton("新建终端")
        self.term_btn.setObjectName("convChoice")
        self.term_btn.setCursor(Qt.PointingHandCursor)
        self.term_btn.setToolTip("开一条常驻 shell（PowerShell / cmd / Git Bash 可切）")
        self.term_btn.clicked.connect(lambda _c=False: self.pick_terminal.emit())
        lay.addWidget(self.term_btn, 0, Qt.AlignHCenter)

        lay.addStretch(2)
        for b in (self.chat_btn, self.term_btn):
            b.setFixedWidth(220)
            b.setFixedHeight(34)


class MainWindow(QMainWindow):
    #: Agent 执行过程中的流事件： (run_uid, kind, payload)
    #: kind = "plan" / "step"；后台线程 emit，Qt 自动排队到主线程。
    agent_event = Signal(str, str, object)

    def __init__(self, on_stage=None):
        """on_stage: 启动阶段回调，只有「启动画面」会传（见 native/splash.py 的 STAGES）。

        测试和 tools/ 下的脚本都直接 `MainWindow()`，默认 None —— 不传就没有回调，
        也不会多等一秒启动动画。
        """
        super().__init__()
        self._stage_cb = on_stage
        # 标准控件（输入框右键菜单、文件对话框）用 Qt 中文翻译
        install_qt_translations()
        self.agent_event.connect(self._on_agent_event)
        self._live_plans: dict[str, object] = {}
        self._live_thinking: dict[str, object] = {}
        self._active_plan_uid = ""
        #: run_uid → 出发的那个对话标签页（多标签时把流事件送回原处）
        self._run_chats: dict[str, object] = {}
        self._pending_history: list[dict] = []
        self._milestone_uids: set[str] = set()
        self._tool_rerun_inflight = False
        self._pyramid_asked: set[str] = set()
        self._overview_workers: dict[str, PyramidWorker] = {}
        self._pending_confirm = None          # (StepConfirmGate, StepConfirmDialog)
        self._confirm_dialog = None
        self.setWindowTitle("GIS 矢量数据 Agent")
        self.setWindowIcon(app_icon())
        # 去掉 Windows 自带标题栏，窗口控制按钮画进顶部标题栏
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.resize(1520, 920)
        self.setMinimumSize(1080, 640)
        self.setAcceptDrops(True)

        self.store = Store()
        self.planner = Planner(self.store)
        # 空间智能体平台：配置 / 技能分层 / 知识库 / MCP / 安全 / 三种模式。
        # 初始化只读，不写 data/（只读安装或沙箱里也能正常打开）。
        self.platform = None
        try:
            from app.agent_platform import Platform
            self.platform = Platform()
        except Exception:
            self.platform = None
        self.current_layer: str | None = None
        self.visible: dict[str, bool] = {}
        self.history: list[dict] = []
        self._undo_stack: list[dict] = []      # 只记「加图层 / 删图层」这两类，够用且不会误伤
        self._redo_stack: list[dict] = []
        self._worker: Worker | None = None
        self._busy = False
        # 任务执行时的秒表：几十秒的算子不至于让界面看起来「卡死」。
        self._exec_t0 = 0.0
        self._cursor_pushed = False
        self._exec_timer = QTimer(self)
        self._exec_timer.setInterval(1000)
        self._exec_timer.timeout.connect(self._tick_exec)
        self._tmp_root: Path | None = None   # 压缩包解压出的临时目录，导入完就分
        self._tmp_roots: list[Path] = []     # 导入弹窗里多个压缩包解压出的目录
        self._cleanup_worker: Worker | None = None
        self._load_queue: list[Path] = []    # 待载入的文件队列（串行处理）

        # 启动画面：接下来要读会话库（对话记录 / 上次没跑完的任务），先报一声
        self._notify_stage("session")

        # 持久化：正常桌面运行落 data/agent.db；offscreen 测试/无头环境默认关闭，
        # 避免测试脚本互相污染会话历史。GIS_AGENT_PERSIST=1 可强制开启（测试用）。
        persist_env = os.environ.get("GIS_AGENT_PERSIST")
        self.persist = (persist_env == "1") or (
            persist_env != "0" and os.environ.get("QT_QPA_PLATFORM", "") != "offscreen")
        self.agent_db: AgentStore | None = None
        self.memory: MemoryManager | None = None
        self.project_id = ""
        self.session_id = ""
        self._synced_layers: dict[str, tuple] = {}
        self._interrupted_runs: list[str] = []
        if self.persist:
            try:
                self.agent_db = AgentStore()
                project = self.agent_db.ensure_default_project()
                self.project_id = project.id
                session = self.agent_db.latest_session(project.id)
                if session is None:
                    session = self.agent_db.create_session(project.id, "新会话")
                self.session_id = session.id
                self.memory = MemoryManager(self.agent_db, self.project_id, self.session_id)
                self.history = self.agent_db.latest_messages_text(self.session_id, 20)
                saved = self.agent_db.session_state(self.session_id)
                mem = saved.get("planner_memory") if isinstance(saved, dict) else None
                if isinstance(mem, dict):
                    self.planner.memory.update(mem)
                    # 重启后图层没有恢复，指向旧图层 id 的指代会失效
                    self.planner.memory["last_layer"] = None
                try:
                    self.planner.llm_stats.update(saved.get("llm_stats") or {})
                except Exception:
                    pass
                # 上次退出时没跑完的任务 → 标记 interrupted（不自动重跑，
                try:
                    self._interrupted_runs = recover_interrupted_runs(self.agent_db)
                except Exception:
                    self._interrupted_runs = []
            except Exception:
                self.persist = False
                self.agent_db = None
                self.memory = None
                self.history = []

        # 多任务：聊天/导出/生成算子进优先级队列，单 writer 串行执行
        self._task_bridge = _TaskBridge(self)
        self._task_bridge.event.connect(self._on_task_event, Qt.QueuedConnection)
        self.runtime = AgentRuntime(
            self.agent_db,
            on_event=lambda ev, task, payload: self._task_bridge.event.emit(task.id, ev, payload))
        # tasks 是 runtime 里的调度器（保留旧名字，兼容既有调用点）
        self.tasks = self.runtime.scheduler
        if self.agent_db is not None:
            self.runtime.bind_session(self.project_id, self.session_id)
        self._task_handlers: dict[str, dict] = {}
        self._task_retry: dict[str, dict] = {}
        self._current_task_id: str | None = None
        self._last_run_id: str = ""
        #: 待澄清的上下文：{"question": ..., "options": [...], "origin": 原始需求}
        self._pending_clarify: dict | None = None
        #: 用户对上一轮澄清的回答（带结构化上下文，供规划器使用）
        self._clarify_answer: dict | None = None
        #: 同一个澄清问题问了几遍：(问题, 选项) → 次数。用来掐死「反复问同一问」的死循环
        self._clarify_asked: dict[tuple, int] = {}
        #: 上一轮自动路由的实际模式：短句澄清/承接时用来保持连贯
        self._last_auto_mode: str = ""
        #: 工具库折叠状态：key = "矢量|整理" / "kind|栅格"。刷新工具库时保留。
        self._tool_collapsed: set[str] = set()
        # Agent 设置 →「工具」里停用的工具：启动先按磁盘配置恢复。
        # 工具库渲染、大模型候选、执行前检查都读 app.tool_prefs 这一份状态。
        try:
            cfg0 = load_cfg()
            tool_prefs.set_disabled(cfg0.get("tools_disabled") or [])
            # 用户「＋ 新建分组…」建的分组：也要先灌回去，否则装自定义工具时
            # 它的分组会被当成不合法名字、回落成「我的工具」。
            tool_prefs.set_groups(cfg0.get("tool_groups") or [])
        except Exception:
            pass

        self._notify_stage("ui")
        self.setStyleSheet(QSS)
        self._build()
        # 地图渲染后端（Agent 设置 →「通用」→ 地图渲染）：GPU 不可用时自动退回 CPU
        try:
            self.map.set_render_backend(load_cfg().get("map_backend") or "cpu",
                                        rerender=False)
            self.map.set_low_memory(bool(load_cfg().get("low_memory")), rerender=False)
        except Exception:      # noqa: BLE001  后端起不来不能挡住启动
            pass
        # 左栏「图层 / 工具库」的分隔条：先按上次拖出来的高度摆好（此刻窗口还没
        # 显示，这里只是「想要的尺寸」，QSplitter 首次布局会按可用空间换算），
        # showEvent 里再对齐一次。
        self._split_timer = QTimer(self)
        self._split_timer.setSingleShot(True)
        self._split_timer.timeout.connect(self._save_sidebar_split)
        self._split_restored = False
        self._restore_sidebar_split()
        self._shortcuts()
        self._register_exit()
        self._refresh_planner_state()
        if self.persist and self.history:
            self._restore_chat()
        else:
            self._greet()
        # 会话图层：只恢复引用（共享缓存的原始栅格），不复制到会话目录
        self._notify_stage("map")
        if self.persist and self.agent_db is not None:
            self._restore_session_layers()
            self.workspace.set_current(self.session_id)
        # 把 data/operators/ 里存过的自定义算子重新装回运行时
        try:
            custom_ops.install_all()
        except Exception:
            pass
        # 上次退出时没跑完的任务 → 提示可重试（不自动重跑）
        if self._interrupted_runs:
            n = len(self._interrupted_runs)
            self.chat.add_agent(
                "上次有 " + str(n) + " 个任务没跑完（已标记为「未完成」）。"
                "它们不会自动重跑——你可以直接再说一次同样的需求。")
            self.set_status(f"{n} 个任务上次未完成")
        QTimer.singleShot(120, self._refresh_tools)
        self._update_chat_metrics()

    def _notify_stage(self, stage: str) -> None:
        """把启动阶段报给启动画面（没有启动画面时什么也不做）。

        回调只更新画面状态并重绘，**不跑事件循环** —— 此刻主窗口正在构造中，
        处理事件队列会让后台线程的信号打到还没建好的控件上。
        """
        cb = getattr(self, "_stage_cb", None)
        if cb is None:
            return
        try:
            cb(stage)
        except Exception:      # noqa: BLE001  启动画面出错不该拦住启动
            pass

    def _register_exit(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._shutdown_threads)
        atexit.register(self._shutdown_threads)

    def _shutdown_threads(self) -> None:
        """停掉渲染/任务线程；正常关窗、解释器退出、测试脚本直接退出都要走这里。"""
        pending = getattr(self, "_pending_confirm", None)
        if pending is not None:
            try:
                gate, dlg = pending
                gate.resolve("cancel", "")
                dlg.reject()
            except Exception:
                pass
            self._pending_confirm = None
        try:
            self.map_compare.shutdown()
        except Exception:
            pass
        try:
            self.map.shutdown()
        except Exception:
            pass
        try:
            if getattr(self, "map3d", None) is not None:
                self.map3d.shutdown()
        except Exception:
            pass
        try:
            if getattr(self, "db_panel", None) is not None:
                self.db_panel.stop()      # 还在读表的线程下一批就退出
        except Exception:
            pass
        for name in ("workspace", "completion_tokens"):
            w = getattr(self, name, None)
            try:
                if w is not None and w.isRunning():
                    w.wait(5000)
            except Exception:
                pass
        try:
            if getattr(self, "tasks", None) is not None:
                self.tasks.shutdown(wait=False)
        except Exception:
            pass
        try:
            if getattr(self, "agent_db", None) is not None:
                self.agent_db.close()
        except Exception:
            pass

    def closeEvent(self, e):  # noqa: N802
        """关窗时先停掉地图的渲染线程。

        地图控件内部有一个常驻渲染线程（QThread）。窗口关闭时如果它还在跑，
        QThread 被销毁会导致进程崩溃（"QThread: Destroyed while thread is
        still running"）——所以必须在这里显式停下来并等待退出。
        """
        # 有任务在跑时先问一句：等它跑完、还是直接取消（设计文档 §5.5，
        if not self._confirm_close_with_tasks():
            e.ignore()
            return
        # 关窗前把当前会话图层引用/缓存落盘，下次打开会话才能同步恢复
        try:
            self._persist_state(force_cache=True)
        except Exception:
            pass
        # 终端标签里是常驻的 shell 进程，关窗必须收掉，否则会留在后台
        for page in list(getattr(self, "_conv_pages", [])):
            if page.get("kind") == "terminal":
                try:
                    page["panel"].stop()
                except Exception:                   # noqa: BLE001
                    pass
        try:
            # 记住最后实际自动选中的模式；平台配置只在关窗时落一次盘，
            # 不在每条消息后写文件。
            if self.platform is not None:
                try:
                    ui = dict(self.platform.store.config.get("ui") or {})
                    ui["last_mode"] = self._last_auto_mode or "auto"
                    self.platform.store.config["ui"] = ui
                except Exception:               # noqa: BLE001
                    pass
                if os.environ.get("GIS_AGENT_PERSIST", "1") != "0":
                    self.platform.save()
                self.platform.close()
        except Exception:
            pass
        for worker in list(self._overview_workers.values()):
            try:
                worker.cancel()
                worker.wait(2000)
            except Exception:  # noqa: BLE001
                pass
        self._overview_workers.clear()
        try:
            self.map_compare.shutdown()
        except Exception:
            pass
        try:
            self.map.shutdown()
        except Exception:
            pass
        try:
            if getattr(self, "map3d", None) is not None:
                self.map3d.shutdown()
        except Exception:
            pass
        try:
            if self._worker is not None and self._worker.isRunning():
                # 长算子可能跑几十秒；关窗时先等它收尾，避免 QThread 被销毁导致崩溃
                self._worker.wait(15000)
        except Exception:
            pass
        try:
            if self._cleanup_worker is not None and self._cleanup_worker.isRunning():
                self._cleanup_worker.wait(5000)
        except Exception:
            pass
        # 取消所有还在跑/排队的任务，让 worker 线程尽快退出
        try:
            for t in self.tasks.active_tasks + self.tasks.pending_tasks():
                self.tasks.cancel(t.id)
        except Exception:
            pass
        try:
            self.tasks.shutdown(wait=True)
        except Exception:
            pass
        super().closeEvent(e)

    def _confirm_close_with_tasks(self) -> bool:
        """关窗前确认：还有任务在跑时给用户「等待 / 取消」的选择。

        返回 True 表示可以关闭。
        """
        try:
            n_run = self.tasks.running_count
            n_pending = self.tasks.pending_count
        except Exception:
            return True
        if not n_run and not n_pending:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("还有任务在跑")
        box.setIcon(QMessageBox.Question)
        box.setText(f"还有 {n_run} 个任务正在执行、{n_pending} 个在排队。")
        box.setInformativeText("可以等它们跑完再关，也可以现在取消并关闭。")
        wait_btn = box.addButton("等待完成", QMessageBox.AcceptRole)
        cancel_btn = box.addButton("取消并关闭", QMessageBox.DestructiveRole)
        box.setDefaultButton(wait_btn)
        box.exec()
        if box.clickedButton() is cancel_btn:
            for t in self.tasks.active_tasks + self.tasks.pending_tasks():
                try:
                    self.tasks.cancel(t.id)
                except Exception:
                    pass
            return True
        return True

    # ================================================================== 布局
    def _build(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_topbar())
        root.addWidget(self._build_actionbar())
        edit_bar = QFrame()
        edit_bar.setObjectName("digitizeBar")
        root.addWidget(edit_bar)

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        self.left_panel = self._build_left()
        # 左栏 + 右缘把手装进一个零间距的容器：把手贴着面板边缘，拖它就改栏宽
        left_holder = QWidget()
        left_holder.setObjectName("leftArea")
        lh = QHBoxLayout(left_holder)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.setSpacing(0)
        lh.addWidget(self.left_panel)
        self.left_handle = ResizeHandle(
            self._save_left_width, min_w=self.LEFT_MIN_W, max_w=self.LEFT_MAX_W,
            default_w=self.LEFT_DEFAULT_W, invert=True,
            tip="拖动调整左栏宽度 · 双击恢复默认")
        self.left_handle.set_panel(self.left_panel)
        lh.addWidget(self.left_handle)
        bl.addWidget(left_holder)
        bl.addWidget(self._build_map(), 1)
        bl.addWidget(self._build_right())
        root.addWidget(body, 1)
        self.digitizer = Digitizer(self, edit_bar)
        edit_menu = QMenu(self.edit_button)
        edit_menu.addAction("新建绘制图层…", lambda: self.digitizer.start(new=True))
        self.edit_button.setContextMenuPolicy(Qt.CustomContextMenu)
        self.edit_button.customContextMenuRequested.connect(
            lambda pos: edit_menu.exec(self.edit_button.mapToGlobal(pos)))
        self.edit_button.setToolTip("绘制或编辑当前矢量图层 · 右键新建绘制图层")

        self._build_statusbar()

    # ---------------------------------------------------------------- 顶栏
    def _build_topbar(self) -> QWidget:
        bar = _TitleBar(self)
        bar.setObjectName("topbar")
        bar.setFixedHeight(48)
        hl = QHBoxLayout(bar)
        hl.setContentsMargins(14, 0, 10, 0)
        hl.setSpacing(10)

        logo = QLabel()
        logo.setPixmap(make_icon().pixmap(34, 34))
        logo.setFixedSize(34, 34)
        logo.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        hl.addWidget(logo)

        title = QLabel("GIS 空间分析工作台")
        title.setObjectName("brandTitle")
        title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        hl.addWidget(title)
        hl.addStretch(1)

        self.btn_flow_design = QPushButton(flow_icon(15), " 流程设计")
        self.btn_flow_design.setObjectName("ghost")
        self.btn_flow_design.setToolTip(
            "用节点图编排矢量数据处理流程；也可以对 Agent 说一句话，让它自动搭图")
        self.btn_flow_design.clicked.connect(lambda: self.open_flow_design())
        hl.addWidget(self.btn_flow_design)

        self.chat_switch = AssistantSwitch()
        self.chat_switch.setChecked(False)
        self.chat_switch.toggled.connect(lambda checked: self.toggle_chat_panel(checked))
        hl.addWidget(self.chat_switch)

        # 无边框窗口：最小化 / 最大化 / 关闭收进右侧的小控件组
        hl.addSpacing(6)
        sep = QFrame()
        sep.setObjectName("winSep")
        sep.setFixedSize(1, 16)
        sep.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        hl.addWidget(sep)
        hl.addSpacing(2)

        win_box = QFrame()
        win_box.setObjectName("winBox")
        wl = QHBoxLayout(win_box)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(2)

        self.btn_min = WindowButton("min")
        self.btn_min.setToolTip("最小化")
        self.btn_min.clicked.connect(self.showMinimized)
        wl.addWidget(self.btn_min)

        self.btn_max = WindowButton("max")
        self.btn_max.setToolTip("最大化")
        self.btn_max.clicked.connect(self.toggle_maximize)
        wl.addWidget(self.btn_max)

        self.btn_close = WindowButton("close")
        self.btn_close.setToolTip("关闭")
        self.btn_close.clicked.connect(self.close)
        wl.addWidget(self.btn_close)

        hl.addWidget(win_box)
        self._sync_window_buttons()
        return bar

    def _build_actionbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("actionBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 1, 6, 1)
        layout.setSpacing(1)
        for label, icon_name, tip, action in (
            ("添加数据", "add", "导入本地数据或在线地图", lambda: self.open_import_dialog()),
            ("全图", "fit", "缩放至全部图层", lambda: self._map_fit()),
            ("编辑要素", "edit", "绘制或编辑当前矢量图层", lambda: self.digitizer.toggle()),
            ("撤销", "undo", "撤销上一步操作", self.undo),
            ("重做", "redo", "重做上一步操作", self.redo),
            ("工具箱", "tools", "打开左侧工具箱", self._focus_tool_tree),
            ("连接数据库", "database", "打开数据库连接", self._focus_database),
            ("设置", "settings", "模型接口、工具库与地图渲染设置",
             lambda: self.open_agent_settings()),
        ):
            button = QToolButton()
            button.setText(label)
            button.setIcon(action_icon(icon_name, 18))
            button.setIconSize(QSize(18, 18))
            button.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            button.setMinimumWidth(42)
            button.setFixedHeight(36)
            button.setObjectName("actionButton")
            button.setToolTip(tip)
            if icon_name == "edit":
                self.edit_button = button
                button.setCheckable(True)
            elif icon_name == "settings":
                self.btn_agent_settings = button
            button.clicked.connect(action)
            layout.addWidget(button)
            if icon_name in ("add", "fit", "redo", "database"):
                separator = QFrame()
                separator.setObjectName("actionSeparator")
                separator.setFixedSize(1, 20)
                layout.addSpacing(2)
                layout.addWidget(separator, 0, Qt.AlignVCenter)
                layout.addSpacing(2)
        layout.addStretch(1)
        return bar

    def _focus_tool_tree(self) -> None:
        self.data_tabs.setCurrentIndex(0)
        self.toggle_data_panel(True)
        self.tool_search.setFocus()

    def _focus_database(self) -> None:
        self.data_tabs.setCurrentIndex(1)
        self.toggle_data_panel(True)

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_window_buttons()

    def _sync_window_buttons(self) -> None:
        btn = getattr(self, "btn_max", None)
        if btn is None:
            return
        if self.isMaximized():
            btn.set_kind("restore")
            btn.setToolTip("还原")
        else:
            btn.set_kind("max")
            btn.setToolTip("最大化")

    def changeEvent(self, e):  # noqa: N802
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange:
            self._sync_window_buttons()

    # ------------------------------------------------------- 无边框窗口缩放
    def _resize_edge(self, screen_pos: QPoint) -> int:
        """鼠标（物理屏幕坐标）落在窗口哪条边上；最大化 / 全屏时不缩放。"""
        if self.isMaximized() or self.isFullScreen():
            return 0
        dpr = self.devicePixelRatioF() or 1.0
        if abs(dpr - 1.0) > 1e-6:
            screen_pos = QPoint(int(round(screen_pos.x() / dpr)),
                                int(round(screen_pos.y() / dpr)))
        g = self.frameGeometry()
        return edge_at(screen_pos, QRect(g.x(), g.y(), g.width(), g.height()))

    def nativeEvent(self, event_type, message):  # noqa: N802
        """Windows：把窗口边缘回报成系统边框，让无边框窗口能从四边拖拽缩放。

        Qt 对 FramelessWindowHint 的窗口一律把 WM_NCHITTEST 回成 HTCLIENT，
        于是鼠标贴到边缘既不变形光标、也拖不动尺寸（只有右下角那个 14px 的
        尺寸手柄）。回答 HTLEFT/HTTOP… 之后，缩放、光标形状、贴边半屏都由
        系统接管，和普通窗口完全一致。
        """
        if sys.platform == "win32":
            try:
                name = bytes(event_type)
            except Exception:
                name = b""
            if name == b"windows_generic_MSG":
                try:
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                except Exception:
                    msg = None
                if msg is not None and msg.message == _WM_NCHITTEST:
                    try:
                        mine = int(msg.hWnd) == int(self.winId())
                    except Exception:
                        mine = False
                    if mine:
                        code = hit_test_code(self._resize_edge(msg_screen_point(msg)))
                        if code:
                            return True, code
        return super().nativeEvent(event_type, message)

    # ---------------------------------------------------------------- 左栏
    LEFT_DEFAULT_W = 272
    LEFT_MIN_W = 232
    LEFT_MAX_W = 520

    def _left_width(self) -> int:
        """左栏宽度：从本地设置读，夹在合理范围内（默认 272）。"""
        try:
            w = int(load_cfg().get("left_panel_width") or 0)
        except Exception:
            w = 0
        if w <= 0:
            w = self.LEFT_DEFAULT_W
        return max(self.LEFT_MIN_W, min(self.LEFT_MAX_W, w))

    def _save_left_width(self, width: int) -> None:
        """记住左栏宽度，下次打开还是这个宽度。"""
        try:
            cfg = load_cfg()
            cfg["left_panel_width"] = int(width)
            save_cfg(cfg)
        except Exception:
            pass
        self._sync_min_window_width()

    def _build_left(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(self._left_width())
        vl = QVBoxLayout(panel)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)

        # 左栏上方：图层 / 工作区 两个页签；工具库仍固定在下方。
        self.side_tabs = QTabWidget()
        self.side_tabs.setObjectName("sideTabs")
        self.side_tabs.setDocumentMode(True)
        # QTabBar 默认会在 tab 上方画一条系统底边（#a0a0a0），在暖白面板上
        # 看起来像一条突兀的黑线；关掉，交给 QSS 的下划线表示选中。
        self.side_tabs.tabBar().setDrawBase(False)

        layer_page = QWidget()
        self.layer_page = layer_page
        lv = QVBoxLayout(layer_page)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)

        add_data = QPushButton("＋ 添加数据")
        add_data.setObjectName("addData")
        add_data.setCursor(Qt.PointingHandCursor)
        add_data.setToolTip("导入文件或 .gdb 文件夹")
        add_data.clicked.connect(lambda: self.open_import_dialog())
        self.side_tabs.setCornerWidget(add_data, Qt.TopRightCorner)
        self.side_tabs.currentChanged.connect(lambda index: add_data.setVisible(index == 0))

        self.layer_list = LayerListWidget()
        self.layer_list.setObjectName("layerList")
        self.layer_list.setSpacing(0)
        self.layer_list.setToolTip("按住一行上下拖动，可以调整图层的上下顺序")
        self.layer_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.layer_list.customContextMenuRequested.connect(self._layer_menu)
        self.layer_list.itemDoubleClicked.connect(
            lambda item: self.rename_layer(item.data(Qt.UserRole)))
        self.layer_list.currentItemChanged.connect(self._on_layer_selected)
        self.layer_list.reordered.connect(self.reorder_layer)
        lv.addWidget(self.layer_list, 1)

        self.side_tabs.addTab(layer_page, "图层")
        self.workspace = WorkspacePanel(
            sessions_provider=self._workspace_sessions,
            workspace_name=Path.cwd().name or "gis-agent")
        self.workspace.open_session.connect(self.open_session)
        self.workspace.new_session.connect(self.new_session)
        self.side_tabs.addTab(self.workspace, "工作区")
        self.side_tabs.currentChanged.connect(
            lambda i: self.workspace.refresh() if i == 1 else None)
        # 左边栏分上下两块：上面「图层 / 工作区」，下面「工具库 / 数据库」；
        # 两块之间是可拖拽的分隔条（见 SideSplitter）。
        self.side_split = SideSplitter()
        self.side_split.setObjectName("sideSplit")
        self.side_split.addWidget(self.side_tabs)
        self.side_tabs.setMinimumHeight(SideSplitter.MIN_TOP)

        # 下半块和上半块一样是页签：「工具库 / 数据库」。工具库仍是默认页；
        # 数据库页放连接管理（先支持 PostgreSQL / PostGIS），切过去才刷新列表。
        self.data_tabs = QTabWidget()
        self.data_tabs.setObjectName("dataTabs")
        self.data_tabs.setDocumentMode(True)
        # 和 side_tabs 一样：系统默认会画一条 #a0a0a0 的 tab 底边，在暖白面板上很扎眼
        self.data_tabs.tabBar().setDrawBase(False)
        self.data_tabs.setMinimumHeight(SideSplitter.MIN_BOTTOM)

        tools_pane = QWidget()
        tp = QVBoxLayout(tools_pane)
        tp.setContentsMargins(0, 0, 0, 0)
        tp.setSpacing(0)

        head2 = QHBoxLayout()
        head2.setContentsMargins(14, 10, 12, 6)
        t2 = QLabel("分析工具")
        t2.setObjectName("panelTitle")
        head2.addWidget(t2)
        self.tool_badge = QLabel("0")
        self.tool_badge.setObjectName("badge")
        head2.addWidget(self.tool_badge)
        head2.addStretch(1)
        self.new_op_btn = QPushButton("＋ 新建工具")
        self.new_op_btn.setObjectName("chip")
        self.new_op_btn.setCursor(Qt.PointingHandCursor)
        self.new_op_btn.setToolTip("用一段文字描述算法，让大模型生成一个新工具并加入工具库")
        self.new_op_btn.clicked.connect(self.prompt_new_operator)
        head2.addWidget(self.new_op_btn)
        tp.addLayout(head2)

        self.tool_search = QLineEdit()
        self.tool_search.setObjectName("dbFilter")
        self.tool_search.setPlaceholderText("搜索工具名称或分类…")
        self.tool_search.setAccessibleName("搜索工具")
        self.tool_search.setClearButtonEnabled(True)
        search_row = QHBoxLayout()
        search_row.setContentsMargins(12, 0, 12, 6)
        search_row.addWidget(self.tool_search)
        tp.addLayout(search_row)
        self.tool_search.textChanged.connect(self._refresh_tools)

        self.tool_tree = QTreeWidget()
        self.tool_tree.setObjectName("toolTree")
        self.tool_tree.setHeaderHidden(True)
        self.tool_tree.setIndentation(16)
        self.tool_tree.setToolTip("双击工具，填写参数后直接运行")
        self.tool_tree.itemDoubleClicked.connect(self._open_tool_tree_item)
        tp.addWidget(self.tool_tree, 1)

        self.data_tabs.addTab(tools_pane, "工具库")

        self.db_panel = DbConnectionsPanel(
            provider=self._db_connections,
            saver=self._save_db_connections,
            parent=self)
        self.db_panel.layer_ready.connect(self._add_db_layer)
        self.data_tabs.addTab(self.db_panel, "数据库")
        self.data_tabs.tabBarClicked.connect(
            lambda index: self.toggle_data_panel(True) if index >= 0 and self.data_collapsed else None)
        self.data_tabs.currentChanged.connect(self._on_data_tab_changed)
        # 页签右侧的显隐按钮：把「工具库 / 数据库」整块收起到只剩页签那一行，
        # 腾出来的高度全给上面的图层列表；再点一次恢复原来的高度。
        self.data_collapsed = False
        self._data_prev_size = 0        # 收起前的高度；0 = 还没收过
        self.data_btn = QPushButton("收起 ▾")
        self.data_btn.setObjectName("panelToggle")
        self.data_btn.setCursor(Qt.PointingHandCursor)
        self.data_btn.setFixedHeight(20)
        self.data_btn.setMinimumWidth(58)
        self.data_btn.setToolTip("收起「工具库 / 数据库」，把高度让给图层列表")
        self.data_btn.clicked.connect(lambda: self.toggle_data_panel())
        # 角落控件会顶到面板右边缘（竖线和右边的字都被切掉），套一层留出 8px 边距，
        # 同时把按钮垂直居中到页签那一行 —— 直接塞 18px 高的按钮会比页签低一截。
        corner = QWidget()
        corner.setObjectName("panelToggleHost")
        hl_corner = QHBoxLayout(corner)
        hl_corner.setContentsMargins(0, 0, 8, 0)
        hl_corner.setSpacing(0)
        hl_corner.addWidget(self.data_btn, 0, Qt.AlignVCenter)
        self.data_tabs.setCornerWidget(corner, Qt.TopRightCorner)

        self.side_split.addWidget(self.data_tabs)
        self.side_split.splitterMoved.connect(self._on_sidebar_split_moved)
        self.side_split.on_reset = self._save_sidebar_split
        vl.addWidget(self.side_split, 1)
        # 上次停在哪个页签就回到哪个（只认 0/1，坏值回工具库）
        try:
            self.data_tabs.setCurrentIndex(
                1 if int(load_cfg().get("data_tab") or 0) == 1 else 0)
        except Exception:      # noqa: BLE001
            pass
        return panel

    # ---------------------------------------------------------------- 地图
    def _build_map(self) -> QWidget:
        card = QFrame()
        card.setObjectName("panel")
        self.map_card = card          # 导出「当前视图」时抓它（地图+ 图例 + 缩放键）
        grid = QGridLayout(card)
        grid.setContentsMargins(0, 0, 0, 0)

        self.map = MapView()
        self.map.enable_import_prompt(self.open_import_dialog)
        self.map.visible = self.visible
        self.map.picked.connect(self._on_pick)
        self.map.viewChanged.connect(self._on_view)
        self.map.cursorMoved.connect(self._on_cursor)
        self.map.progress.connect(self._on_map_progress)
        self.map.selectionChanged.connect(self._on_selection_changed)
        self.map.mapMenu.connect(self._map_menu)
        self.map.overviewNeeded.connect(self._on_overview_needed)
        self.map_compare = MapCompareWidget(self.map, card)
        # 2D / 3D 共用同一块地图区：三维控件首次点开时再创建，
        # 没装 OpenGL 或只是跑回归测试时不会白白建上下文。
        self.map_stack = QStackedWidget(card)
        self.map_stack.setObjectName("mapStack")
        self.map_stack.addWidget(self.map_compare)
        self.map3d = None
        self.map3d_active = False
        grid.addWidget(self.map_stack, 0, 0)

        # 任务通知：漂浮在地图顶部中央，不占右栏高度。
        # 保留 task_center 别名，兼容旧测试/外部调用（它不是右侧那个旧面板）。
        self.task_notice = TaskNotice(snapshot=self.tasks.snapshot, parent=self.map_stack)
        self.task_notice.cancel_requested.connect(self._cancel_task)
        self.task_notice.retry_requested.connect(self._retry_task)
        self.task_notice.log_requested.connect(self._show_task_log)
        self.task_center = self.task_notice

        zoom = QWidget()
        zl = QVBoxLayout(zoom)
        zl.setContentsMargins(12, 12, 12, 12)
        zl.setSpacing(6)
        for text, tip, fn in (("+", "放大", lambda: self._map_zoom(1)),
                              ("−", "缩小", lambda: self._map_zoom(-1)),
                              ("⤢", "全图", self._map_fit)):
            b = QPushButton(text)
            b.setObjectName("mapCtrl")
            b.setFixedSize(30, 30)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(fn)
            zl.addWidget(b, 0, Qt.AlignRight)
        self.compare_btn = QPushButton("◫")
        self.compare_btn.setObjectName("mapCtrl")
        self.compare_btn.setFixedSize(30, 30)
        self.compare_btn.setCheckable(True)
        self.compare_btn.setToolTip("地图对比")
        self.compare_btn.setCursor(Qt.PointingHandCursor)
        self.compare_btn.clicked.connect(self.toggle_map_compare)
        zl.addWidget(self.compare_btn, 0, Qt.AlignRight)
        self.btn3d = QPushButton("3D")
        self.btn3d.setObjectName("mapCtrl")
        self.btn3d.setFixedSize(30, 30)
        self.btn3d.setCheckable(True)
        self.btn3d.setToolTip("三维场景（ArcGIS Pro 风格）")
        self.btn3d.setCursor(Qt.PointingHandCursor)
        self.btn3d.clicked.connect(self.toggle_3d)
        zl.addWidget(self.btn3d, 0, Qt.AlignRight)
        zl.addStretch(1)
        grid.addWidget(zoom, 0, 0, Qt.AlignTop | Qt.AlignRight)

        self.legend = QFrame()
        self.legend.setObjectName("legendBox")
        self.legend.setMaximumWidth(LEGEND_MAX_W)
        self.legend_hidden = False        # 右上角按钮：整块图例隐藏
        self.legend_collapsed = False     # 标题上的箭头：只收起图例条目
        lv = QVBoxLayout(self.legend)
        lv.setContentsMargins(9, 5, 7, 6)
        lv.setSpacing(3)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        self.legend_title = QLabel("图例")
        self.legend_title.setObjectName("legendHead")
        head.addWidget(self.legend_title)
        head.addStretch(1)
        self.legend_toggle = QPushButton("收起 ▾")
        self.legend_toggle.setObjectName("legendToggle")
        self.legend_toggle.setFixedHeight(18)
        self.legend_toggle.setCursor(Qt.PointingHandCursor)
        self.legend_toggle.setToolTip("只收起图例条目，标题留着")
        self.legend_toggle.clicked.connect(self.toggle_legend_body)
        head.addWidget(self.legend_toggle)
        lv.addLayout(head)

        self.legend_body = QWidget()
        self.legend_layout = QVBoxLayout(self.legend_body)
        self.legend_layout.setContentsMargins(0, 0, 0, 0)
        self.legend_layout.setSpacing(2)
        self.legend_scroll = QScrollArea()
        self.legend_scroll.setObjectName("legendScroll")
        self.legend_scroll.setWidget(self.legend_body)
        self.legend_scroll.setWidgetResizable(True)
        self.legend_scroll.setFrameShape(QFrame.NoFrame)
        self.legend_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.legend_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.legend_scroll.setMaximumHeight(LEGEND_MAX_H)
        lv.addWidget(self.legend_scroll)
        self.legend.setVisible(False)
        lwrap = QWidget()
        ll = QVBoxLayout(lwrap)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.addWidget(self.legend)
        grid.addWidget(lwrap, 0, 0, Qt.AlignBottom | Qt.AlignLeft)

        self.map_info = QLabel("—")
        self.map_info.setObjectName("mapInfo")
        iwrap = QWidget()
        il = QVBoxLayout(iwrap)
        il.setContentsMargins(12, 12, 12, 12)
        il.addWidget(self.map_info)
        grid.addWidget(iwrap, 0, 0, Qt.AlignBottom | Qt.AlignRight)
        return card

    def _map_zoom(self, dz: float) -> None:
        """地图上的 +/− 按钮：当前是三维就驱动三维相机，否则走二维缩放。"""
        if self.map3d_active and self.map3d is not None:
            self.map3d.zoom_by(dz)
        else:
            self.map.zoom_by(dz)

    def _map_fit(self) -> None:
        if self.map3d_active and self.map3d is not None:
            # 三维下的“全图”应该回到能看到整个地球/球面的视角，
            # 而不是把隐藏的二维视图缩放一遍，看起来像按钮没反应。
            self.map3d.fit_global_view()
        else:
            self.map.fit_all()

    def _ensure_map3d(self) -> bool:
        if self.map3d is not None:
            return True
        try:
            from .mapview3d import Map3DView
            view = Map3DView(self.map_stack)
        except Exception as e:  # noqa: BLE001  没 OpenGL 模块/驱动时给个明确提示
            self.btn3d.setChecked(False)
            self._error("三维场景", f"无法创建三维视图：{e}")
            return False
        view.statusMessage.connect(self.set_status)
        view.glFailed.connect(self._on_3d_failed)
        # 主程序的场景构建放到后台线程，保证拖拽/缩放时刻响应。
        view._async_build = True
        self.map_stack.addWidget(view)
        self.map3d = view
        self.task_notice.raise_()
        return True

    def _ensure_3d_terrain_base(self) -> None:
        """三维默认底图：天地图全球地形。已有同源地形层就不再添加。"""
        if str(os.environ.get("GIS_AGENT_3D_TIANDITU", "1")).strip().lower() in (
                "0", "false", "no", "off"):
            return
        for lay in self.store.layers.values():
            cfg = getattr(lay, "online", None) or {}
            url = str(cfg.get("url", "") or "").lower()
            if "tianditu.gov.cn" in url and "/ter_w/" in url:
                # 已存在也保证它在最底层：旧的会话/手动拖拽可能把它放在
                # 矢量或影像上面，三维贴图就会只看见底图、看不见数据。
                if list(self.store.layers)[0] != lay.id:
                    self.store.reorder([lay.id])
                    self.refresh_layers(fit=False)
                return
        try:
            from app.online_map import online_raster_info, tianditu_terrain_config
            cfg = tianditu_terrain_config()
            info = online_raster_info(cfg)
            lay = self.store.add_raster(
                info, str(cfg.get("name") or "天地图地形"),
                source=str(cfg.get("url") or ""), op="online", online=cfg)
        except Exception as e:  # noqa: BLE001
            self.set_status(f"天地图地形加载失败：{e}")
            return
        # 压在最底层，作为地形/矢量/影像下方的默认底图。
        self.store.reorder([lay.id])
        self.visible[lay.id] = True
        if not self.current_layer:
            self.current_layer = lay.id
        self.refresh_layers(fit=False)

    def _on_3d_failed(self, why: str) -> None:
        self.set_status(f"三维渲染不可用：{why}")
        if self.map3d_active:
            QTimer.singleShot(0, self.exit_3d)

    def toggle_3d(self, checked: bool | None = None) -> None:
        if checked is None:
            checked = bool(self.btn3d.isChecked())
        else:
            self.btn3d.setChecked(bool(checked))
        if checked:
            self.enter_3d()
        else:
            self.exit_3d()

    def enter_3d(self) -> None:
        if self.map3d_active:
            return
        if getattr(self, "map_compare", None) is not None and self.map_compare.active:
            self._exit_map_compare()
        if not self._ensure_map3d():
            self.btn3d.setChecked(False)
            return
        view = self.map3d
        # 三维场景默认带一张全球地形底图；没有本地 DEM 时先保证脚下有地形晕渲。
        self._ensure_3d_terrain_base()
        # 把当前二维视野作为没有 DEM 时的参照范围，切到三维不会看到一块空天
        try:
            fallback = self.map._view_lonlat_rect()
        except Exception:  # noqa: BLE001
            fallback = None
        view.set_layers(list(self.store.layers.values()), self.visible,
                        fallback_extent=fallback)
        self.map3d_active = True
        self.btn3d.setChecked(True)
        self.compare_btn.setEnabled(False)
        self.map_info.hide()
        self.map_stack.setCurrentWidget(view)
        # 确认三维页在栈的最上层（下面可能还有旧的二维页/浮层），避免
        # 鼠标事件落在被遮住的二维地图上。
        view.raise_()
        self.task_notice.raise_()
        view.setFocus()
        if view.gl_error():
            # 首次 show 时初始化失败（驱动/远程桌面），退回二维
            why = view.gl_error()
            self.exit_3d()
            self.set_status(f"三维渲染不可用：{why}")
            return
        if self.digitizer is not None and self.digitizer.layer is not None:
            self.digitizer.stop()
        self.set_status("三维场景：左键平移 · 右键旋转 · 滚轮缩放 · 双击复位")
        # 有的平台/远程桌面下 QOpenGLWidget 建上下文失败但不会走 initializeGL，
        # gl_error 也是空的；延迟一小会儿再看 isValid，失败就退回二维。
        QTimer.singleShot(250, lambda v=view: self._verify_3d_ready(v))

    def _verify_3d_ready(self, view) -> None:
        if self.map3d is not view or not self.map3d_active:
            return
        if view.isValid() and not view.gl_error():
            return
        why = view.gl_error() or "当前平台/驱动无法创建 OpenGL 3.3 上下文"
        self.exit_3d()
        self.set_status(f"三维渲染不可用：{why}")

    def exit_3d(self) -> None:
        if not self.map3d_active:
            return
        self.map_stack.setCurrentWidget(self.map_compare)
        self.task_notice.raise_()
        self.map3d_active = False
        self.btn3d.setChecked(False)
        self.compare_btn.setEnabled(True)
        self.map_info.show()
        self.map.invalidate()
        self.set_status("已切换到二维地图")

    def toggle_map_compare(self) -> None:
        """进入/退出地图对比。"""
        if self.map3d_active:
            self.exit_3d()
        if getattr(self, "map_compare", None) is None:
            return
        if self.map_compare.active:
            self._exit_map_compare()
            return
        rasters = [l for l in self.store.layers.values()
                   if getattr(l, "is_raster", False)]
        if len(rasters) < 2:
            self.compare_btn.setChecked(False)
            QMessageBox.information(
                self, "地图对比",
                "至少需要两个栅格图层才能对比。\n请先载入两个底图（例如两期影像或 DEM）。")
            return
        cur = self.store.get(self.current_layer)
        left_id = cur.id if getattr(cur, "is_raster", False) else rasters[0].id
        right_id = next((r.id for r in rasters if r.id != left_id), rasters[1].id)
        dlg = MapCompareDialog(rasters, left_id, right_id, "horizontal", self)
        if dlg.exec() != QDialog.Accepted:
            self.compare_btn.setChecked(False)
            return
        left_id, right_id, mode = dlg.selection()
        try:
            self.map_compare.activate(left_id, right_id, mode,
                                      list(self.store.layers.values()), self.visible)
        except Exception as e:  # noqa: BLE001
            self.compare_btn.setChecked(False)
            self._error("地图对比", str(e))
            return
        if self.digitizer.layer is not None:
            self.digitizer.stop()
        self.compare_btn.setChecked(True)
        self.compare_btn.setToolTip("退出地图对比")
        left_name = self.store.get(left_id).name
        right_name = self.store.get(right_id).name
        self.set_status(f"地图对比：左「{left_name}」/ 右「{right_name}。")

    def _exit_map_compare(self) -> None:
        if getattr(self, "map_compare", None) is None:
            return
        self.map_compare.deactivate()
        self.map.visible = self.visible
        self.compare_btn.setChecked(False)
        self.compare_btn.setToolTip("地图对比")
        self.refresh_layers(fit=False)
        self.set_status("已退出地图对比")

    # ---------------------------------------------------------------- 右栏
    def _chat_width(self) -> int:
        """对话面板宽度：从本地设置读，夹在合理范围内。"""
        try:
            w = int(load_cfg().get("chat_panel_width") or 0)
        except Exception:
            w = 0
        if w <= 0:
            w = ResizeHandle.DEFAULT_W
        return max(ResizeHandle.MIN_W, min(ResizeHandle.MAX_W, w))

    def _save_chat_width(self, width: int) -> None:
        """记住对话面板宽度，下次打开还是这个宽度。"""
        try:
            cfg = load_cfg()
            cfg["chat_panel_width"] = int(width)
            save_cfg(cfg)
        except Exception:
            pass
        self._sync_min_window_width()

    def _input_height(self) -> int:
        """对话输入框高度：从本地设置读，夹在可拖范围内（默认 38）。"""
        try:
            h = int(load_cfg().get("chat_input_height") or 0)
        except Exception:
            h = 0
        if h <= 0:
            h = 38
        return max(38, min(320, h))

    def _save_input_height(self, height: int) -> None:
        """记住输入框高度，下次打开还是这个高度。"""
        try:
            cfg = load_cfg()
            cfg["chat_input_height"] = int(height)
            save_cfg(cfg)
        except Exception:
            pass

    def _sync_min_window_width(self) -> None:
        """窗口最小宽度要装得下左栏 + 地图 + 对话面板（收起来时只剩窄条）。"""
        try:
            panel = getattr(self, "chat_panel", None)
            if panel is not None and panel.isVisible():
                chat_w = panel.width()
            elif panel is not None:
                chat_w = 40          # 收起状态：右缘窄条 + 内边距
            else:
                chat_w = 412
            left = getattr(self, "left_panel", None)
            left_w = left.width() if left is not None and left.width() > 0 else 272
            need = left_w + 320 + chat_w + 60
            self.setMinimumSize(max(1080, need), 640)
        except Exception:
            pass

    # ---------------------------------------------------------------- 左栏分隔条
    def _restore_sidebar_split(self) -> None:
        """恢复左栏上下两块的高度：存过就用存的，没存过用默认比例。"""
        # setSizes 也会发 splitterMoved；恢复阶段不能被当成「用户拖过」而去写盘，
        # 否则每次启动都把默认值覆盖一遍（测试里还会污染真实 settings.json）。
        self._split_restoring = True
        try:
            sizes = self.side_split.saved_sizes() or self.side_split.default_sizes()
            self.side_split.setSizes(sizes)
        except Exception:
            pass
        finally:
            self._split_restoring = False
        # 上次收起了「工具库 / 数据库」的话，这里跟着收起
        if getattr(self, "data_tabs", None) is not None:
            try:
                self.data_collapsed = True
            except Exception:      # noqa: BLE001
                self.data_collapsed = True
            self._apply_data_collapsed()

    def _apply_data_collapsed(self) -> None:
        """按当前状态摆好左栏下半块：收起时只留页签那一行。"""
        collapsed = bool(getattr(self, "data_collapsed", False))
        bar = max(self.data_tabs.tabBar().sizeHint().height() + 2, 24)
        if collapsed:
            self.data_tabs.hide()
            self.data_tabs.setMinimumHeight(bar)
            self.data_tabs.setMaximumHeight(bar)
        else:
            self.data_tabs.setMinimumHeight(SideSplitter.MIN_BOTTOM)
            self.data_tabs.setMaximumHeight(16777215)
            self.data_tabs.show()      # QWIDGETSIZE_MAX
        btn = getattr(self, "data_btn", None)
        if btn is not None:
            btn.setText("展开 ▸" if collapsed else "收起 ▾")
            btn.setToolTip("展开「工具库 / 数据库」面板" if collapsed
                           else "收起「工具库 / 数据库」，把高度让给图层列表")
        split = getattr(self, "side_split", None)
        if split is None or split.height() <= 1:
            return                     # 还没布局：靠 setMinimum/MaximumHeight 就够了
        total = max(split.height() - split.handleWidth(), 1)
        if collapsed:
            bottom = bar
        else:
            # 展开时只恢复「收起前/上次拖过」的高度；一个都没有就别动
            # —— `_restore_sidebar_split` 刚摆好的默认比例不能被这里压成 MIN_BOTTOM。
            saved = split.saved_sizes()
            want = saved[1] if saved else int(getattr(self, "_data_prev_size", 0) or 0)
            if want < SideSplitter.MIN_BOTTOM:
                return
            bottom = min(want, max(SideSplitter.MIN_BOTTOM,
                                   total - SideSplitter.MIN_TOP))
        was = getattr(self, "_split_restoring", False)
        self._split_restoring = True
        try:
            split.setSizes([total - bottom, bottom])
        finally:
            self._split_restoring = was
        timer = getattr(self, "_split_timer", None)
        if timer is not None:
            timer.stop()          # 程序摆位不算「用户拖动」，别触发后续写盘

    def toggle_data_panel(self, show: bool | None = None) -> None:
        """收起 / 展开左栏下半块（「工具库 / 数据库」）。

        `show=True` 展开、`False` 收起，不传就取反。收起后只剩页签那一行，
        按钮还在页签右侧，随时能点回来；状态写进本地设置，下次打开保持。
        """
        collapsed = (not bool(show)) if show is not None else (not self.data_collapsed)
        if collapsed and not self.data_collapsed:
            self._data_prev_size = max(self.data_tabs.height(),
                                       SideSplitter.MIN_BOTTOM)
        self.data_collapsed = collapsed
        self._apply_data_collapsed()
        try:
            cfg = load_cfg()
            cfg["data_panel_collapsed"] = bool(collapsed)
            save_cfg(cfg)
        except Exception:      # noqa: BLE001
            pass
        self.set_status("已收起「工具库 / 数据库」面板，点页签右侧的「展开 ▸」可以再打开。"
                        if collapsed else "已展开「工具库 / 数据库」面板。")

    def _save_sidebar_split(self) -> None:
        """记住左栏上下的高度，下次打开还是这样。"""
        if getattr(self, "data_collapsed", False):
            return                 # 收起状态下的高度不算数，别覆盖用户原来的比例
        try:
            sizes = [int(x) for x in self.side_split.sizes()]
            if len(sizes) != 2 or min(sizes) <= 0:
                return
            cfg = load_cfg()
            cfg["sidebar_split"] = sizes
            save_cfg(cfg)
        except Exception:
            pass

    def _on_sidebar_split_moved(self, _pos: int, _index: int) -> None:
        """拖动时只记一笔，松手 500ms 后再写盘（拖动中会连发很多次）。"""
        if getattr(self, "_split_restoring", False):
            return
        timer = getattr(self, "_split_timer", None)
        if timer is not None:
            timer.start(500)

    # ------------------------------------------------------------ 数据库连接
    def _db_connections(self) -> list[dict]:
        """左栏「数据库」页签的连接清单（唯一事实源是 settings.json）。"""
        try:
            return list(load_cfg().get("db_connections") or [])
        except Exception:      # noqa: BLE001
            return []

    def _save_db_connections(self, connections) -> None:
        """连接增删改后写盘；坏数据交给 config.normalize 兜底。"""
        try:
            cfg = load_cfg()
            cfg["db_connections"] = app_db.normalize_list(connections)
            save_cfg(cfg)
        except Exception:      # noqa: BLE001
            pass

    def _on_data_tab_changed(self, index: int) -> None:
        """左栏下半块换页签：切到「数据库」时重新读一遍连接，并记住选中的页。"""
        if index == 1 and getattr(self, "db_panel", None) is not None:
            try:
                self.db_panel.reload()
            except Exception:      # noqa: BLE001
                pass
        try:
            cfg = load_cfg()
            if int(index) == 1:
                if int(cfg.get("data_tab") or 0) != 1:
                    cfg["data_tab"] = 1
                    save_cfg(cfg)
            elif cfg.pop("data_tab", None) is not None:
                # 回到默认页就把这一项去掉，settings.json 不长默认值
                save_cfg(cfg)
        except Exception:      # noqa: BLE001
            pass

    def _add_db_layer(self, spec: dict, name: str) -> None:
        """把一个 PostGIS 表登记成图层 —— **不读数据**。

        以前这里是把整表读成 GeoParquet 再走导入流程：表一大就要等、
        还要落一份几百 MB 的缓存。现在图层只记「连接 + schema.表」，
        渲染时地图把当前视野交给 provider，由数据库做空间过滤、
        每批 1 万行地拉回来边拉边画。
        """
        if not spec:
            self.set_status("数据库图层信息不完整")
            return
        if app_db.driver() is None:
            # 没装 psycopg2：现在不拦，等渲染时才失败，用户只会看到空白
            QMessageBox.warning(self, "数据库图层", app_db.driver_hint())
            return
        try:
            lay = self.store.add_db_source(spec, name, source=f"PostGIS · {name}")
        except Exception as e:                 # noqa: BLE001
            QMessageBox.warning(self, "加入图层失败", str(e))
            self.chat.add_agent(f"加入数据库图层「{name}」失败：{e}")
            return
        if lay.provider is None:
            hint = app_db.driver_hint() if app_db.driver() is None else \
                "连接数据库失败，检查一下「Agent 设置 → 数据库」里的连接。"
            QMessageBox.warning(self, "数据库图层", hint)
            self.store.layers.pop(lay.id, None)
            return
        self.visible[lay.id] = True
        self.current_layer = lay.id
        self.refresh_layers(fit=False)
        # 探测到范围就定位过去；没探到（大表算不动 ST_Extent）就保持当前视野，
        # 反正渲染是按视野取数，画到哪儿就有哪儿。
        wb = lay.wgs_bounds or (spec.get("wgs_bounds") or None)
        try:
            if wb and len(wb) == 4:
                self.map.fit_bounds(float(wb[0]), float(wb[1]),
                                    float(wb[2]), float(wb[3]), pad=0.12)
        except Exception:      # noqa: BLE001
            pass
        self._persist_state()
        self.chat.add_agent(
            f"已加入 PostGIS 图层：{name}\n"
            f"· 按视野取数：只查当前地图范围内的要素（`geom && ST_MakeEnvelope`）\n"
            f"· 每批 1 万行，边拉边画；属性表/导出才整表读（上限 "
            f"{int(spec.get('max_features') or 0) or '不限'}")
        self.set_status(f"已加入 {name} · 地图按当前视野向数据库取数")

    def _build_right(self) -> QWidget:
        holder = QWidget()
        holder.setObjectName("chatArea")
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)

        # 左边一条拖拽把手：左右拖动改对话面板宽度（双击回默认）
        self.chat_handle = ResizeHandle(
            self._save_chat_width,
            on_begin=lambda: self.chat.begin_drag_resize(),
            on_end=lambda: self.chat.end_drag_resize())
        hl.addWidget(self.chat_handle)

        panel = QFrame()
        panel.setObjectName("chatPanel")
        panel.setFixedWidth(self._chat_width())
        hl.addWidget(panel, 1)
        self.chat_panel = panel
        self.chat_handle.set_panel(panel)

        vl = QVBoxLayout(panel)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)

        # ---- 标签条：一个标签 = 一份对话或一个终端，「＋」新建
        top = QWidget()
        top.setObjectName("convTabBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(8, 5, 8, 0)
        tl.setSpacing(4)
        self.conv_tabs = QTabBar()
        self.conv_tabs.setObjectName("convTabs")
        self.conv_tabs.setExpanding(False)
        self.conv_tabs.setDrawBase(False)
        self.conv_tabs.setMovable(False)
        self.conv_tabs.setElideMode(Qt.ElideRight)
        self.conv_tabs.setUsesScrollButtons(True)
        self.conv_tabs.setCursor(Qt.PointingHandCursor)
        self.conv_tabs.currentChanged.connect(self._on_conv_tab_changed)
        self.conv_tabs.tabCloseRequested.connect(self._close_conv_tab)
        tl.addWidget(self.conv_tabs, 1)
        self.tab_add = QPushButton("＋")
        self.tab_add.setObjectName("tabAdd")
        self.tab_add.setFixedSize(22, 20)
        self.tab_add.setCursor(Qt.PointingHandCursor)
        self.tab_add.setToolTip("新建标签页（对话或终端）")
        self.tab_add.clicked.connect(self._new_conv_tab)
        tl.addWidget(self.tab_add)

        vl.addWidget(top)

        self.conv_stack = QStackedWidget()
        vl.addWidget(self.conv_stack, 1)

        #: 和标签一一对应：{"kind": "chat"/"terminal"/"empty", "panel": 控件}
        self._conv_pages: list[dict] = []
        self._conv_seq = 1
        self._term_seq = 0

        chat = ChatPanel(self)
        chat.compact_head()
        chat._conv_history = list(getattr(self, "_pending_history", []) or [])
        self._default_chat = chat
        self._active_chat = chat
        chat.sent.connect(self.on_send)
        chat.clear_btn.clicked.connect(self.clear_chat)
        # 输入框高度可拖：恢复上次的高度，拖动后写回设置
        chat.set_input_height(self._input_height())
        chat.input_resized.connect(self._save_input_height)
        # 手动模式已停用：启动一律自动路由；last_mode 只保留作运行诊断。
        chat.reset_mode()
        self._add_conv_page(chat, "空间分析助手")
        # 默认对话不给关：关掉它就没有「收系统消息」的地方了
        self.conv_tabs.setTabButton(0, QTabBar.RightSide, None)
        self._sync_min_window_width()
        # 上次是收起的就继续收起（不写盘，状态已经在了）
        try:
            if bool(load_cfg().get("chat_panel_hidden")):
                self.toggle_chat_panel(False, save=False)
        except Exception:      # noqa: BLE001
            pass
        return holder

    # ------------------------------------------------------- 右栏标签页 / 终端
    @staticmethod
    def _alive(w) -> bool:
        try:
            w.objectName()
            return True
        except RuntimeError:
            return False

    @property
    def chat(self) -> "ChatPanel":
        """当前该收消息的对话面板。

        终端/空白标签页激活时也指向默认对话，免得系统提示没地方去。
        """
        panel = getattr(self, "_active_chat", None)
        if panel is not None and self._alive(panel):
            return panel
        return self._default_chat

    @property
    def history(self) -> list:
        """当前对话的模型历史：每个标签页各一份，不串味。"""
        panel = self.chat
        hist = getattr(panel, "_conv_history", None)
        if hist is None:
            hist = []
            panel._conv_history = hist
        return hist

    @history.setter
    def history(self, value) -> None:
        panel = getattr(self, "_active_chat", None)
        if panel is None or not self._alive(panel):
            self._pending_history = list(value or [])
        else:
            panel._conv_history = list(value or [])

    def _chat_for_uid(self, uid: str) -> "ChatPanel":
        """流事件回到它出发的那个标签页（用户可能已经切走了）。"""
        panel = self._run_chats.get(uid) if uid else None
        if panel is not None and self._alive(panel):
            return panel
        return self.chat

    def _add_conv_page(self, widget, title: str) -> int:
        kind = ("chat" if isinstance(widget, ChatPanel)
                else "terminal" if isinstance(widget, TerminalPage) else "empty")
        self._conv_pages.append({"kind": kind, "panel": widget})
        self.conv_stack.addWidget(widget)
        idx = self.conv_tabs.addTab(title)
        self._attach_close_button(idx)
        self.conv_tabs.setCurrentIndex(idx)
        self._on_conv_tab_changed(idx)
        return idx

    def _attach_close_button(self, idx: int) -> None:
        """给非默认标签加一个小「×」（自绘，Qt 自带的在暖色主题下是个色块）。"""
        if idx <= 0:
            return
        btn = QToolButton()
        btn.setObjectName("tabClose")
        btn.setText("×")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip("关闭这个标签页")
        btn.setFixedSize(14, 14)
        btn.clicked.connect(lambda _c=False, b=btn: self._close_tab_by_button(b))
        self.conv_tabs.setTabButton(idx, QTabBar.RightSide, btn)

    def _close_tab_by_button(self, btn) -> None:
        for i in range(self.conv_tabs.count()):
            if self.conv_tabs.tabButton(i, QTabBar.RightSide) is btn:
                self._close_conv_tab(i)
                return

    def _replace_current_page(self, widget, title: str) -> None:
        """把当前标签（通常是空白页）换成真正的对话/终端。"""
        idx = self.conv_tabs.currentIndex()
        if not (0 <= idx < len(self._conv_pages)):
            return
        old = self._conv_pages[idx]["panel"]
        self.conv_stack.removeWidget(old)
        old.deleteLater()
        kind = ("chat" if isinstance(widget, ChatPanel)
                else "terminal" if isinstance(widget, TerminalPage) else "empty")
        self._conv_pages[idx] = {"kind": kind, "panel": widget}
        self.conv_stack.insertWidget(idx, widget)
        self.conv_tabs.setTabText(idx, title)
        self.conv_tabs.setCurrentIndex(idx)
        self.conv_stack.setCurrentWidget(widget)
        self._on_conv_tab_changed(idx)

    def _on_conv_tab_changed(self, idx: int) -> None:
        if not (0 <= idx < len(self._conv_pages)):
            return
        page = self._conv_pages[idx]
        self.conv_stack.setCurrentWidget(page["panel"])
        if page["kind"] == "chat":
            self._active_chat = page["panel"]
            panel = page["panel"]
            QTimer.singleShot(0, panel.input.setFocus)
        else:
            self._active_chat = self._default_chat
        self._sync_min_window_width()

    def _new_conv_tab(self) -> None:
        """「＋」：先给一个空白页，让用户选新建对话还是新建终端。"""
        page = _EmptyConvPage()
        page.pick_chat.connect(lambda: self._new_conversation())
        page.pick_terminal.connect(lambda: self._new_terminal())
        idx = self._add_conv_page(page, "新标签页")
        self.conv_tabs.setCurrentIndex(idx)

    def _new_conversation(self) -> None:
        chat = ChatPanel(self)
        chat.compact_head()
        chat._conv_history = []
        chat.sent.connect(self.on_send)
        chat.clear_btn.clicked.connect(self.clear_chat)
        chat.set_input_height(self._input_height())
        chat.input_resized.connect(self._save_input_height)
        chat.reset_mode()
        self._conv_seq += 1
        self._replace_current_page(chat, f"对话 {self._conv_seq}")
        self._active_chat = chat
        chat.add_agent("新对话：和「空间分析助手」各聊各的，互不影响；图层是共用的。")

    def _new_terminal(self) -> None:
        term = TerminalPage()
        self._term_seq += 1
        title = "终端" if self._term_seq == 1 else f"终端 {self._term_seq}"
        self._replace_current_page(term, title)
        term.focus_input()

    def _close_conv_tab(self, idx: int) -> None:
        if idx == 0:
            self.set_status("「空间分析助手」是默认对话，不能关")
            return
        if not (0 <= idx < len(self._conv_pages)):
            return
        page = self._conv_pages[idx]
        panel = page["panel"]
        if page["kind"] == "chat" and self._chat_busy(panel):
            self.set_status("这个对话还有任务在跑，等它结束再关")
            return
        if page["kind"] == "terminal":
            try:
                panel.stop()
            except Exception:               # noqa: BLE001
                pass
        self.conv_stack.removeWidget(panel)
        panel.deleteLater()
        self.conv_tabs.removeTab(idx)
        self._conv_pages.pop(idx)
        if getattr(self, "_active_chat", None) is panel:
            self._active_chat = self._default_chat
        self._on_conv_tab_changed(self.conv_tabs.currentIndex())

    def _chat_busy(self, panel) -> bool:
        for info in list(getattr(self, "_task_handlers", {}).values()):
            if info.get("chat") is panel:
                return True
        return False

    # ---------------------------------------------------------------- 状态栏
    def _build_statusbar(self) -> None:
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.st_cursor = QLabel("光标 ")
        self.st_scale = QLabel("比例尺 —")
        self.st_feat = QLabel("要素 0")
        self.st_msg = QLabel("就绪")
        for w in (self.st_cursor, QLabel("·"), self.st_scale, QLabel("·"), self.st_feat):
            sb.addWidget(w)
        # 载入进度：一根很细的进度条+ 「取消」。默认隐藏，只在解析数据时出现。
        self.st_prog = QProgressBar()
        self.st_prog.setObjectName("loadProg")
        self.st_prog.setFixedSize(110, 4)
        self.st_prog.setTextVisible(False)
        self.st_prog.hide()
        self.st_cancel = QPushButton("取消")
        self.st_cancel.setObjectName("tiny")
        self.st_cancel.setCursor(Qt.PointingHandCursor)
        self.st_cancel.setToolTip("停止解析后面的文件（已经载完的图层会保留）")
        self.st_cancel.clicked.connect(lambda _checked=False: self.cancel_load())
        self.st_cancel.hide()
        sb.addPermanentWidget(self.st_cancel)
        # Agent 任务取消：只对当前 writer 任务生效，在 step 边界停止
        self.st_task_cancel = QPushButton("停止任务")
        self.st_task_cancel.setObjectName("tiny")
        self.st_task_cancel.setCursor(Qt.PointingHandCursor)
        self.st_task_cancel.setToolTip("停止当前 Agent 任务（当前步骤跑完后停止）")
        self.st_task_cancel.clicked.connect(lambda _checked=False: self._cancel_active_task())
        self.st_task_cancel.hide()
        sb.addPermanentWidget(self.st_task_cancel)
        sb.addPermanentWidget(self.st_prog)
        sb.addPermanentWidget(self.st_msg)
        # 无边框窗口没有系统边框，右下角放一个尺寸手柄负责缩放整窗
        self.size_grip = QSizeGrip(sb)
        self.size_grip.setObjectName("sizeGrip")
        self.size_grip.setFixedSize(14, 14)
        sb.addPermanentWidget(self.size_grip)

    def _shortcuts(self) -> None:
        for seq, fn in ((QKeySequence.Open, self.choose_files),
                        (QKeySequence("Ctrl+0"), self.map.fit_all),
                        (QKeySequence("Ctrl+F"), lambda: self.chat.input.setFocus()),
                        (QKeySequence.Undo, self.undo),
                        (QKeySequence.Redo, self.redo),
                        (QKeySequence("Ctrl+Y"), self.redo),
                        (QKeySequence("Ctrl+Shift+S"), self.export_view),
                        (QKeySequence("Ctrl+Shift+F"), self.open_flow_design),
                        (QKeySequence("Esc"), self._escape)):
            sc = QShortcut(seq, self)
            sc.activated.connect(fn)

    # ================================================================== 图层
    def reorder_layer(self, layer_id: str, target: int) -> None:
        """把图层移到面板第 `target` 行（0 = 最上面 = 压在所有图层之上）。

        面板从上到下 = 从顶层到底层，`Store.layers` 的字典顺序反过来：
        最后一项压在最上面。所以这里把顺序倒过来交出去，只改数据一处，
        再统一 `refresh_layers()` 重建列表，顺序自然就同步到地图上了。
        """
        layers = list(self.store.layers.values())          # 底→顶
        lay = next((l for l in layers if l.id == layer_id), None)
        if lay is None:
            return
        order = list(reversed(layers))                     # 顶→底（= 面板顺序，
        old = next(i for i, l in enumerate(order) if l.id == layer_id)
        target = max(0, min(len(order) - 1, int(target)))
        if target == old:
            return
        order.insert(target, order.pop(old))
        self.store.reorder([l.id for l in reversed(order)])  # 交回去：底→顶
        self.current_layer = layer_id
        self.refresh_layers()
        self._persist_state()
        where = "最上面" if target == 0 else (
            "最下面" if target == len(order) - 1 else f"第 {target + 1} 层")
        self.set_status(f"「{lay.name}」已移到{where}")

    def move_layer(self, layer_id: str, direction: str) -> None:
        """按面板行号移动图层：top / up / down / bottom（右键菜单用）。

        拖拽走 `reorder_layer`，这里只是把「上移一层 / 置顶」换算成目标行号，
        两个入口改的是同一份顺序，不会出现两套行为。
        """
        ids = [l.id for l in reversed(list(self.store.layers.values()))]
        if layer_id not in ids:
            return
        i = ids.index(layer_id)
        if direction == "top":
            target = 0
        elif direction == "bottom":
            target = len(ids) - 1
        elif direction == "up":
            target = max(0, i - 1)
        else:
            target = min(len(ids) - 1, i + 1)
        if target != i:
            self.reorder_layer(layer_id, target)

    def refresh_layers(self, fit: bool = False) -> None:
        layers = list(self.store.layers.values())
        self.layer_list.cancel_drag()
        self.layer_list.blockSignals(True)
        self.layer_list.clear()
        for lay in reversed(layers):
            item = QListWidgetItem()
            row = LayerRow(lay, self.visible.get(lay.id, True), self.toggle_visible)
            item.setSizeHint(QSize(240, 58))
            item.setData(Qt.UserRole, lay.id)
            self.layer_list.addItem(item)
            self.layer_list.setItemWidget(item, row)
            if lay.id == self.current_layer:
                self.layer_list.setCurrentItem(item)
        self.layer_list.blockSignals(False)

        self.map.set_layers(layers)
        if self.map3d_active and self.map3d is not None:
            try:
                self.map3d.set_layers(layers, self.visible,
                                      fallback_extent=self.map._view_lonlat_rect())
            except Exception:  # noqa: BLE001
                pass
        self.digitizer.sync_layer()
        if self.map_compare.active:
            self.map_compare.refresh_layers(layers, self.visible)
            if not self.map_compare.active:
                self.compare_btn.setChecked(False)
        if fit:
            self.map.fit_all()
        self._refresh_legend()
        self.side_tabs.setTabText(0, f"图层 {len(layers)}" if layers else "图层")
        try:
            self.workspace.refresh()
        except Exception:
            pass
        # 用 meta 的缓存计数，不要 len(l.gdf)：后者会把磁盘换出的图层重新读回内存
        # 栅格不计入「要素」总数（它的 count 是像元数，混进去会让数字失去意义，
        total = sum(int(l.meta().get("count") or 0) for l in layers
                    if not getattr(l, "is_raster", False))
        n_ras = sum(1 for l in layers if getattr(l, "is_raster", False))
        self.st_feat.setText(f"要素 {total:,}" + (f" · 栅格 {n_ras}" if n_ras else ""))
        self._sync_layer_registry()

    def _refresh_legend(self) -> None:
        while self.legend_layout.count():
            it = self.legend_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        # 图例和图层列表保持同一个顺序（最上面 = 压在最上面），
        # 否则用户看到「面板第一层」和图例第一行对不上。
        # 关掉的图层不进图例：图例只说明「图上现在看得到什么」。
        layers = [lay for lay in reversed(list(self.store.layers.values()))
                  if self.visible.get(lay.id, True)]
        self.legend_title.setText(f"图例 · {len(layers)}" if layers else "图例")
        built: list[QLabel] = []
        for lay in layers:
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(6)
            sw = QLabel()
            sw.setStyleSheet(f"background:{lay.color};border-radius:2px;")
            sw.setFixedSize(9, 9)
            hl.addWidget(sw)
            name = QLabel()
            name.setObjectName("legendRow")
            name.setText(name.fontMetrics().elidedText(
                lay.name, Qt.ElideMiddle, LEGEND_NAME_W))
            name.setToolTip(lay.name)
            hl.addWidget(name)
            hl.addStretch(1)
            built.append(name)
            row.setCursor(Qt.PointingHandCursor)
            row.mousePressEvent = lambda e, lid=lay.id: self.toggle_visible(lid)  # type: ignore
            self.legend_layout.addWidget(row)
        # 列宽按最长的那行定，短名字不会留一大块空白，超宽的也不许撑出去
        widest = max((n.fontMetrics().horizontalAdvance(n.text()) for n in built),
                     default=0)
        for n in built:
            n.setFixedWidth(max(96, min(widest, LEGEND_NAME_W)))
        self._apply_legend_visibility()

    def _apply_legend_visibility(self) -> None:
        """图例只在「有可见图层」时显示（整块隐藏的入口已去掉）。"""
        has_rows = self.legend_layout.count() > 0
        self.legend.setVisible(has_rows and not self.legend_hidden)
        if hasattr(self, "legend_scroll"):
            self.legend_scroll.setVisible(not self.legend_collapsed)
            self.legend_toggle.setText("展开 ▸" if self.legend_collapsed else "收起 ▾")
            self.legend_toggle.setToolTip(
                "展开图例条目" if self.legend_collapsed else "收起图例条目，标题留着")

    def _apply_legend_prefs(self, hidden=None, collapsed=None) -> None:
        """恢复会话时套用图例的收起偏好。

        右上角那个「▤ 图例」按钮已经去掉了，整块隐藏没有入口了；老会话里
        若还记着 `hidden=True`，这里一律按「显示」处理，否则图例恢复出来是
        藏着的，用户找不到开关把它叫回来。`collapsed` 照旧生效。
        """
        self.legend_hidden = False
        if collapsed is not None:
            self.legend_collapsed = bool(collapsed)
        self._apply_legend_visibility()

    def toggle_legend(self, checked: bool | None = None) -> None:
        """整块图例显示/隐藏。

        地图右上角的「▤ 图例」按钮已经去掉了（图例标题上的箭头能收起条目），
        这个方法留给脚本和会话恢复用：不传参数就取反。
        """
        hid = bool(getattr(self, "legend_hidden", False))
        self.legend_hidden = (not hid) if checked is None else (not bool(checked))
        self._apply_legend_visibility()
        QTimer.singleShot(0, self._persist_state)
        self.set_status("图例已隐藏。" if self.legend_hidden else "图例已显示。")

    def toggle_legend_body(self) -> None:
        """图例标题上的箭头：只收起/展开条目，标题还留着。"""
        self.legend_collapsed = not self.legend_collapsed
        self._apply_legend_visibility()
        QTimer.singleShot(0, self._persist_state)

    def toggle_visible(self, layer_id: str, visible: bool | None = None) -> None:
        """切换图层显隐。

        `visible` 有值时以它为准（复选框的 toggled 会带状态过来），
        没值时按当前状态取反（图例行点击走这条）。
        只刷新图例，不重建整个图层列表 —— 重建会把正在发信号的复选框删掉，
        还会丢掉选中项和滚动位置。
        """
        if visible is None:
            visible = not self.visible.get(layer_id, True)
        self.visible[layer_id] = bool(visible)
        self._sync_eye(layer_id, bool(visible))
        self.map.invalidate()
        if self.map3d_active and self.map3d is not None:
            self.map3d.set_visible_map(self.visible)
        self.digitizer.sync_layer()
        if getattr(self, "map_compare", None) is not None and self.map_compare.active:
            self.map_compare.set_layer_visibility(layer_id, bool(visible))
        # 显隐也立刻持久化：否则用户关掉大图层后直接关窗崩溃，下次启动
        # 仍按旧的 visible 重建一次大图层的 LOD，出现一次 1 GB 瞬时峰值。
        QTimer.singleShot(0, self._persist_state)
        # 延后刷新图例：图例行自己也能触发这里，不能当场把它删掉
        QTimer.singleShot(0, self._refresh_legend)

    def _sync_eye(self, layer_id: str, visible: bool) -> None:
        """让图层行上的复选框跟上状态（图例行点击、程序调用都会走到）。

        不能靠重建整行来同步：那会丢掉选中项和滚动位置，
        而且可能在复选框自己的信号回调里把它删掉。
        """
        for i in range(self.layer_list.count()):
            item = self.layer_list.item(i)
            if item is None or item.data(Qt.UserRole) != layer_id:
                continue
            row = self.layer_list.itemWidget(item)
            if row is not None and hasattr(row, "eye"):
                row.eye.blockSignals(True)
                row.eye.setChecked(visible)
                row.eye.blockSignals(False)
            return

    def _on_layer_selected(self, cur, _prev) -> None:
        """在列表里选中一层：只换「当前图层」，不动地图视野。

        以前这里会顺手 `fit_layer` 缩放到图层范围 —— 用户点名要去掉：点一下只是想
        选中它（看属性 / 继续操作），视野被拽走反而打断手头的活。要看范围走右键
        「缩放到图层」或左栏的定位按钮。
        """
        if cur is None:
            return
        lid = cur.data(Qt.UserRole)
        self.current_layer = lid
        self.digitizer.sync_layer()
        self.map.set_select_target(lid)
        lay = self.store.get(lid)
        if lay:
            self.set_status(f"已选中「{lay.name}」")

    def _layer_menu(self, pos) -> None:
        item = self.layer_list.itemAt(pos)
        if item is None:
            # 列表空白处：只剩「清空全部图层」这一件事（单层的菜单在行上）
            menu = self._empty_layer_menu()
            menu.exec(self.layer_list.mapToGlobal(pos))
            return
        menu = self._layer_menu_actions(item.data(Qt.UserRole))
        if menu is None:
            return
        menu.exec(self.layer_list.mapToGlobal(pos))

    def _empty_layer_menu(self) -> QMenu:
        """列表空白处的右键菜单（只构造不弹出，方便测试）。"""
        menu = QMenu(self)
        n = len(self.store.layers)
        act = menu.addAction(f"清空全部图层（{n} 个）…" if n else "清空全部图层")
        act.setEnabled(bool(n))
        act.triggered.connect(self.clear_layers)
        menu.aboutToHide.connect(menu.deleteLater)
        return menu

    def _layer_menu_actions(self, layer_id: str) -> QMenu | None:
        """图层行的右键菜单（只构造不弹出，方便测试和别处复用）。"""
        lay = self.store.get(layer_id)
        if lay is None:
            return None
        lid = layer_id
        menu = QMenu(self)
        menu.addAction("缩放到图层", lambda: self.map.fit_layer(lid))
        menu.addAction("属性…", lambda: self.open_layer_properties(lid))
        menu.addAction("属性表", lambda: self.open_table(lid))
        if not getattr(lay, "is_raster", False) and not lay.db_spec:
            menu.addAction("编辑要素", lambda: self._edit_layer_features(lid))
        menu.addAction("图层样式…", lambda: self.open_layer_style(lid))
        menu.addAction("重命名…", lambda: self.rename_layer(lid))
        menu.addAction("复制图层", lambda: self.duplicate_layer(lid))
        show = menu.addMenu("显示")
        show.addAction("只显示此层", lambda: self.show_only(lid))
        show.addAction("显示全部", self.show_all)
        order = menu.addMenu("顺序")
        order.addAction("置顶（最上层）", lambda: self.move_layer(lid, "top"))
        order.addAction("上移一层", lambda: self.move_layer(lid, "up"))
        order.addAction("下移一层", lambda: self.move_layer(lid, "down"))
        order.addAction("置底（最下层）", lambda: self.move_layer(lid, "bottom"))
        ex = menu.addMenu("导出")
        self._add_export_actions(ex, lay, lid)
        menu.addSeparator()
        menu.addAction("删除图层", lambda: self.delete_layer(lid))
        menu.aboutToHide.connect(menu.deleteLater)
        return menu

    def _edit_layer_features(self, layer_id: str) -> None:
        if self.digitizer.layer is not None and self.digitizer.layer.id == layer_id:
            self.map.setFocus()
            return
        self.current_layer = layer_id
        self.refresh_layers()
        self.digitizer.start()

    def _add_export_actions(self, menu: QMenu, lay, lid: str) -> None:
        """按图层类型填导出菜单：栅格复制原文件，矢量才给 GeoJSON/GPKG/GDB/SHP/CSV。"""
        if getattr(lay, "is_raster", False):
            menu.addAction("导出栅格文件（复制原文件）…",
                           lambda _=False: self.export_layer(lid))
            return
        for label, fmt in (("GeoJSON", "geojson"), ("GeoPackage", "gpkg"),
                           ("Esri FileGDB (gdb)", "gdb"),
                           ("Shapefile (zip)", "shp"), ("CSV 属性表", "csv")):
            menu.addAction(label, lambda _=False, f=fmt: self.export_layer(lid, f))

    def open_layer_properties(self, layer_id: str) -> None:
        """图层右键 →「属性…」：只读弹窗显示图层的元信息与字段。

        和「属性表」分开：属性表看的是数据行，这里看的是图层本身
        （坐标系、要素数、范围、来源、样式），不需要把整层数据读进来。
        """
        lay = self.store.get(layer_id)
        if lay is None:
            return
        dlg = LayerPropertiesDialog(lay, self, store=self.store)
        dlg.exec()

    def open_layer_style(self, layer_id: str) -> None:
        """图层右键 →「图层样式…」：改渲染符号 / 要素标注。

        拖动滑块时地图立刻跟着变（`changed` → `preview_layer_style`），点
        「保存」才落盘；点「取消」把打开前的样式原样画回去。以前只有弹窗里
        那个小预览会变，地图要等保存，用户很容易以为「设了不透明还是透明」。
        """
        lay = self.store.get(layer_id)
        if lay is None:
            return
        old = dict(getattr(lay, "style", None) or {})
        dlg = LayerStyleDialog(lay, self)
        pending: dict = {"st": None, "touched": False}

        def _tick() -> None:
            st = pending.pop("st", None)
            if st is not None:
                pending["touched"] = True
                self.preview_layer_style(layer_id, st)

        # 拖动滑块会连着发很多次 changed：合并成 70ms 一次，别每一档都重画整层
        timer = QTimer(dlg)
        timer.setSingleShot(True)
        timer.setInterval(70)
        timer.timeout.connect(_tick)

        def _on_changed() -> None:
            pending["st"] = dlg.style()
            timer.start()

        dlg.changed.connect(_on_changed)
        accepted = dlg.exec() == QDialog.Accepted
        timer.stop()
        if accepted:
            self.apply_layer_style(layer_id, dlg.style())
            self.set_status(f"已更新「{lay.name}」的样式")
        elif pending["touched"]:
            self.apply_layer_style(layer_id, old)

    def _take_layer_style(self, lay, style: dict) -> None:
        """把弹窗给的样式规范一遍写回图层（颜色同步到图层行/图例）。"""
        from app.layer_style import geom_kind, normalize_raster_style, normalize_vector_style

        if getattr(lay, "is_raster", False):
            lay.style = normalize_raster_style(style, getattr(lay, "style", None))
            lay.rev = int(getattr(lay, "rev", 0) or 0) + 1
            lay.stats = None
            return
        try:
            geom = str((lay.meta() or {}).get("geomType") or "")
        except Exception:  # noqa: BLE001
            geom = ""
        st = normalize_vector_style(style, getattr(lay, "op", "") or "",
                                    getattr(lay, "color", "#2f6fed"), geom)
        lay.style = st
        # 图例小块 / 图层行左侧色块跟着主色走，否则「改了样式但色块没变」很性
        kind = geom_kind(geom)
        lay.color = (st["point_color"] if kind == "point"
                     else st["stroke_color"] if kind == "line"
                     else st["fill_color"])

    def preview_layer_style(self, layer_id: str, style: dict) -> None:
        """只把样式画到地图上：不落盘、不重建图层列表（弹窗拖动时走这里）。"""
        lay = self.store.get(layer_id)
        if lay is None or not isinstance(style, dict):
            return
        self._take_layer_style(lay, style)
        self.map.refresh_layer_style(layer_id)
        if self.map3d_active and self.map3d is not None:
            self.map3d.refresh()
        self._refresh_legend()

    def apply_layer_style(self, layer_id: str, style: dict) -> None:
        """把弹窗结果写回图层，并让地图立刻按新样式重画。"""
        lay = self.store.get(layer_id)
        if lay is None or not isinstance(style, dict):
            return
        self._take_layer_style(lay, style)
        self.map.refresh_layer_style(layer_id)
        # 图例/图层行要按新颜色重画
        self.refresh_layers()
        QTimer.singleShot(0, self._persist_state)

    def rename_layer(self, layer_id: str) -> None:
        lay = self.store.get(layer_id)
        if lay is None:
            return
        name, ok = QInputDialog.getText(self, "重命名图层", "新名称：", text=lay.name)
        name = (name or "").strip()
        if not ok or not name or name == lay.name:
            return
        # 重名自动加序号，避免后面「按名字找图层」时撞车
        existing = {l.name for l in self.store.layers.values() if l.id != layer_id}
        base, i = name, 2
        while name in existing:
            name = f"{base} ({i})"
            i += 1
        self._push_undo({"kind": "rename", "lid": layer_id, "old": lay.name, "new": name})
        lay.name = name
        self.refresh_layers()
        self.set_status(f"已重命名：「{name}。")

    def duplicate_layer(self, layer_id: str) -> None:
        lay = self.store.get(layer_id)
        if lay is None:
            return
        if getattr(lay, "is_raster", False):
            # 栅格复制等于再挂一份同一个文件，没有意义；直接说清楚
            self.chat.add_agent(f"「{lay.name}」是栅格图层，不支持复制图层。")
            return
        new = self.store.add(lay.gdf.copy(), f"{lay.name}_副本", source=lay.id, op="copy",
                             color=getattr(lay, "color", None))
        # 复制图层 = 复制显示效果；样式不跟过去的话用户还得再配一遍标注
        new.style = dict(getattr(lay, "style", None) or {})
        self.visible[new.id] = True
        self.current_layer = new.id
        self._push_undo({"kind": "add", "lids": [new.id], "layers": [(new.id, new)]})
        self.refresh_layers()
        self.set_status(f"已复制出「{new.name}。")

    def show_only(self, layer_id: str) -> None:
        for lid in self.store.layers:
            self.visible[lid] = (lid == layer_id)
        self._apply_visibility()
        self.set_status(f"只显示「{self.store.get(layer_id).name}。")

    def show_all(self) -> None:
        for lid in self.store.layers:
            self.visible[lid] = True
        self._apply_visibility()
        self.set_status("已显示全部图层")

    def _apply_visibility(self) -> None:
        """显隐批量变了之后，把复选框和图例同步一遍，再触发重渲染。"""
        for i in range(self.layer_list.count()):
            item = self.layer_list.item(i)
            if item is None:
                continue
            lid = item.data(Qt.UserRole)
            row = self.layer_list.itemWidget(item)
            if row is not None and hasattr(row, "eye"):
                row.eye.blockSignals(True)
                row.eye.setChecked(bool(self.visible.get(lid, True)))
                row.eye.blockSignals(False)
        self.map.invalidate()
        self.digitizer.sync_layer()
        if getattr(self, "map_compare", None) is not None and self.map_compare.active:
            for lid, vis in self.visible.items():
                self.map_compare.set_layer_visibility(lid, bool(vis))
        QTimer.singleShot(0, self._persist_state)
        self._refresh_legend()

    def export_view(self) -> None:
        """把当前视图（地图 + 图例 + 缩放键）存成 PNG，出报告直接用。"""
        if not self.store.layers:
            self.set_status("还没有数据")
            return
        from datetime import datetime
        default = str(Path.home() / "Desktop" /
                      f"地图视图_{datetime.now():%Y%m%d_%H%M}.png")
        path, _ = QFileDialog.getSaveFileName(self, "导出当前视图", default,
                                              "PNG 图片 (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        img = self.map_card.grab()
        if img.save(path):
            self.set_status(f"已导出视图 → {Path(path).name}")
            self.chat.add_agent(f"当前视图已存为图片：{path}")

    def delete_layer(self, layer_id: str, record: bool = True) -> None:
        lay = self.store.get(layer_id)
        if lay is None:
            return
        if record:
            self._push_undo({"kind": "del", "lid": layer_id, "layer": lay,
                             "index": list(self.store.layers).index(layer_id),
                             "visible": self.visible.get(layer_id, True)})
        self._drop_layers([layer_id])

    def _drop_layers(self, lids: list[str]) -> None:
        if self.map.selection_layer() in lids:
            self.map.clear_selection()
        for lid in lids:
            self.store.layers.pop(lid, None)
            self.visible.pop(lid, None)
            self.map.drop_cache(lid)
            if self.current_layer == lid:
                self.current_layer = None
        self.refresh_layers()

    # ---------------------------------------------------------------- 撤销 / 重做
    def _push_undo(self, action: dict) -> None:
        self._undo_stack.append(action)
        if len(self._undo_stack) > 20:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _restore_layer(self, act: dict) -> None:
        """把删掉的图层按原来的顺序放回去（id、颜色、父子关系都不变）。"""
        items = list(self.store.layers.items())
        idx = max(0, min(act["index"], len(items)))
        items.insert(idx, (act["lid"], act["layer"]))
        self.store.layers = dict(items)
        self.visible[act["lid"]] = act.get("visible", True)
        self.current_layer = act["lid"]
        self.refresh_layers()

    def undo(self) -> None:
        if self._busy:
            self.set_status("当前任务完成后可撤销")
            return
        if self.digitizer.layer is not None and self.digitizer.undo_draft():
            return
        if not self._undo_stack:
            self.set_status("没有可撤销的操作")
            return
        act = self._undo_stack.pop()
        if act["kind"] == "add":
            self._drop_layers(act["lids"])
            self.set_status(f"已撤销：移除 {len(act['lids'])} 个新图层")
        elif act["kind"] == "del":
            self._restore_layer(act)
            self.set_status(f"已撤销删除：「{act['layer'].name}。")
        elif act["kind"] == "rename":
            lay = self.store.get(act["lid"])
            if lay is not None:
                lay.name = act["old"]
                self.refresh_layers()
            self.set_status(f"已撤销重命名：「{act['old']}。")
        elif act["kind"] == "edit":
            self._swap_edit_data(act, forward=False)
            names = "、".join(it["name"] for it in act["items"])
            self.set_status(f"已撤销对「{names}」的修改")
        self._redo_stack.append(act)

    def redo(self) -> None:
        if self._busy:
            self.set_status("当前任务完成后可重做")
            return
        if not self._redo_stack:
            self.set_status("没有可重做的操作")
            return
        act = self._redo_stack.pop()
        if act["kind"] == "add":
            # 重做「新增」：撤销时只是从 store 里摘下来，对象还在，原样放回去即可
            for lid, lay in act.get("layers", []):
                self.store.layers[lid] = lay
                self.visible[lid] = True
            self.refresh_layers()
            self.set_status(f"已重做：恢复 {len(act.get('layers', []))} 个图层")
        elif act["kind"] == "del":
            self._push_undo_no_clear({"kind": "del", "lid": act["lid"], "layer": act["layer"],
                                      "index": list(self.store.layers).index(act["lid"]),
                                      "visible": self.visible.get(act["lid"], True)})
            self._drop_layers([act["lid"]])
            self.set_status(f"已重做：删除「{act['layer'].name}。")
        elif act["kind"] == "rename":
            lay = self.store.get(act["lid"])
            if lay is not None:
                lay.name = act["new"]
                self.refresh_layers()
            self.set_status(f"已重做重命名：「{act['new']}。")
        elif act["kind"] == "edit":
            self._swap_edit_data(act, forward=True)
            names = "、".join(it["name"] for it in act["items"])
            self.set_status(f"已重做对「{names}」的修改")
        self._undo_stack.append(act)

    def _swap_edit_data(self, act: dict, forward: bool) -> None:
        """就地修改的撤销/重做：撤销写回 `old`，重做写回 `new`。

        `items` 里每条是 `{id, name, old, new}`，两份数据都留着不删，
        反复 Ctrl+Z / Ctrl+Y 都不用重新算。
        """
        for it in act.get("items") or []:
            lay = self.store.get(it["id"])
            if lay is None:
                continue
            lay.gdf = it["new"] if forward else it["old"]
            if self.digitizer.layer is lay and self.digitizer.frame.crs == lay.gdf.crs:
                self.digitizer.frame = lay.gdf
                self.digitizer.cancel(clear_selection=True)
            self.map.drop_cache(it["id"])
        self.refresh_layers()

    def _push_undo_no_clear(self, action: dict) -> None:
        self._undo_stack.append(action)
        if len(self._undo_stack) > 20:
            self._undo_stack.pop(0)

    def _escape(self) -> None:
        """Esc 优先取消当前地图编辑。"""
        if self.digitizer.layer is not None:
            if not self.digitizer.cancel():
                self.digitizer.stop()
            return
        if self.map.selection_count():
            self.map.clear_selection()
            self.set_status("已清除选区")
        else:
            self.map.clear_highlight()

    # ================================================================== 地图事件
    def _on_view(self) -> None:
        mpp = self.map.mpp()
        self.map_info.setText(f"缩放 {mpp:.0f} m/px" if mpp >= 1 else f"缩放 {mpp:.2f} m/px")
        self.st_scale.setText(f"比例尺 —{mpp * 120 / 1000:.2f} km / 120px"
                              if mpp * 120 >= 1000 else f"比例尺 —{mpp * 120:.0f} m / 120px")

    def _on_cursor(self, lon: float, lat: float) -> None:
        self.st_cursor.setText(f"光标 {lon:.5f}°E, {lat:.5f}°N")

    @staticmethod
    def _clean_props(props: dict) -> dict:
        out = {}
        for k, v in (props or {}).items():
            s = str(v)
            if v is None or s == "nan" or s == "None":
                continue
            out[str(k)] = s[:60]
        return out

    def _on_pick(self, info) -> None:
        """点击要素：用浮动提示展示属性，不弹模态框打断操作。"""
        if not info:
            return
        props = self._clean_props(info.get("props"))
        rows = "".join(f"<tr><td style='color:#9fc2ff;padding-right:8px'>{k}</td>"
                       f"<td>{v}</td></tr>" for k, v in list(props.items())[:10])
        html = f"<b>{info['layer'].name}</b><table cellspacing='0'>{rows}</table>"
        QToolTip.showText(QCursor.pos(), html, self.map, self.map.rect(), 6000)

    def set_status(self, text: str) -> None:
        self.st_msg.setText(text)

    # ---------------------------------------------------------------- 载入进度
    def _begin_load(self, total: int) -> None:
        self._load_total = max(1, total)
        self._load_done = 0
        self._load_cancel = False
        self.st_prog.setRange(0, self._load_total)
        self.st_prog.setValue(0)
        self.st_prog.show()
        self.st_cancel.setText("取消")
        self.st_cancel.setEnabled(True)
        self.st_cancel.show()

    def _tick_load(self, name: str) -> None:
        """开始解析某个文件时刷一次（`_load_done` 已完成数）。"""
        if not getattr(self, "_load_total", 0):
            return
        self.st_prog.setValue(self._load_done)
        i = min(self._load_done + 1, self._load_total)
        self.set_status(f"正在解析 {i}/{self._load_total} · {name}")

    def _finish_load(self, msg: str = "") -> None:
        self.st_prog.hide()
        self.st_cancel.hide()
        self._load_total = 0
        self._load_done = 0
        self._load_cancel = False
        if msg:
            self.set_status(msg)

    def cancel_load(self) -> None:
        """取消：解析调用本身没法打断，当前文件读完就停，已载完的图层保留。"""
        if not getattr(self, "_load_total", 0):
            return
        self._load_cancel = True
        self.st_cancel.setEnabled(False)
        self.st_cancel.setText("正在停止…")
        self.set_status("正在停止：当前文件读完后不再继续")

    def _apply_selection_as_layer(self) -> int:
        """把当前选区单独成一层，后续算子作用于它。返回选中的要素数（0 = 没选区）。"""
        lid = self.map.selection_layer()
        idx = self.map.selection_indices()
        src = self.store.get(lid) if lid else None
        if src is None or idx is None or len(idx) == 0:
            return 0
        try:
            sub = src.gdf.iloc[idx].copy()
        except Exception:
            return 0
        n = len(sub)
        lay = self.store.add(sub, f"{src.name}_选中{n}", source=src.id, op="select")
        self.visible[lay.id] = True
        self.current_layer = lay.id
        self._push_undo({"kind": "add", "lids": [lay.id], "layers": [(lay.id, lay)]})
        self.map.clear_selection()
        self.refresh_layers()
        self.chat.add_agent(f"已把选中的 {n} 个要素单独成一层「{lay.name}」，接下来的操作作用于它。")
        return n

    def _map_menu(self, pos) -> None:
        self._build_map_menu().exec(pos)

    def _build_map_menu(self) -> QMenu:
        """地图右键菜单：视图、选区、导出（单独拆出来，方便测试）。"""
        menu = QMenu(self)
        menu.addAction("全图（Ctrl+0）", self.map.fit_all)
        cur = self.store.get(self.current_layer)
        if cur is not None:
            menu.addAction(f"缩放到「{cur.name}」", lambda: self.map.fit_layer(cur.id))
        n_sel = self.map.selection_count()
        if n_sel:
            menu.addAction(f"把选中的 {n_sel} 个要素存成图层",
                           lambda: self._apply_selection_as_layer())
            menu.addAction("清除选区（Esc）", self.map.clear_selection)
        menu.addSeparator()
        menu.addAction("导出当前视图…（Ctrl+Shift+S）", self.export_view)
        if cur is not None:
            menu.addAction("导出当前图层…", lambda: self.export_layer(cur.id))
        return menu

    def _on_selection_changed(self, n: int) -> None:
        if n:
            lay = self.store.get(self.map.selection_layer() or "")
            name = f"「{lay.name}」" if lay else ""
            self.set_status(f"{name}已选 {n} 个要素 · 说个操作，Esc 清除")
        elif not self._busy:
            self.set_status("已清除选区")

    def _on_map_progress(self, text: str) -> None:
        if text:
            self.st_msg.setText(text)
        elif self.st_msg.text().startswith("正在构建"):
            self.st_msg.setText("就绪")

    # ================================================================== 数据载入
    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "选择矢量/栅格数据", "", FILE_FILTER)
        if paths:
            self.load_paths(paths)

    def open_import_dialog(self, paths: list[str] | None = None) -> None:
        """点击拖拽区/上传入口：打开自定义导入弹窗，先选数据源再选图层。"""
        dlg = ImportDataDialog(self, start_paths=paths or [])
        if dlg.exec() != QDialog.Accepted:
            return
        entries = dlg.selections()
        roots = dlg.take_tmp_roots()
        if roots:
            self._tmp_roots.extend(roots)
        if not entries:
            self._cleanup_tmp()
            return
        files: list[Path] = []
        selections: dict[str, list[str]] = {}
        for e in entries:
            if e.get("kind") == "online":
                self.add_online_map(e["online"])
                continue
            p = Path(e["path"])
            if p not in files:
                files.append(p)
            if e.get("layer"):
                selections.setdefault(str(p), []).append(str(e["layer"]))
        if files:
            self._load_files(files, source="导入数据", selections=selections)
        else:
            self._cleanup_tmp()

    def load_paths(self, paths: list[str]) -> None:
        # 导入不再被「有任务在跑」直接拒绝：排到当前任务后面即可
        # 排队串行载入：一次只解析一个文件。
        # 并发解析看似更快，但 gpd.read_file 在后台线程里长时间持有 GIL，
        # 3 个线程一起跑会把主线程饿死，界面一卡就是好几秒，
        # 串行反而更稳，而且每载完一个就能立刻刷新界面。
        queued, missing = [], []
        for p in paths:
            (queued if Path(p).exists() else missing).append(Path(p))
        if missing:
            names = "。".join(p.name for p in missing[:4])
            self.chat.add_agent(f"这些文件找不到了，已跳过：{names}"
                                + ("…" if len(missing) > 4 else ""))
            self.set_status(f"{len(missing)} 个文件不存在，已跳过")
        if not queued:
            self._finish_load()
            return
        self._load_queue = queued
        self._begin_load(len(self._load_queue))
        self._load_next()

    def _load_next(self) -> None:
        """从队列里取下一个文件开始载入。"""
        if getattr(self, "_load_cancel", False):
            self._load_queue = []
            self.map.set_loading(False)
            self._set_busy(False)
            self._finish_load(f"已取消，保留已载入的 {len(self.store.layers)} 个图层")
            return
        while self._load_queue:
            path = self._load_queue.pop(0)
            self._tick_load(path.name)
            if self._load_one(path):
                return          # 载入已启动，完成后会自动续下一个
            # 这个文件不支持被跳过，直接看下一个
            self._load_done += 1
        self._load_queue = []
        self.map.set_loading(False)
        self._set_busy(False)
        self._finish_load()

    def _load_one(self, path: Path) -> bool:
        """开始载入一个文件，返回是否真的启动了后台任务。"""
        suffix = path.suffix.lower()
        if suffix in RASTER_EXTS:
            # 栅格也走载入队列：进度、取消、错误提示都复用同一套
            self._load_files([path], source=path.name)
            return True
        if suffix == ".gdb":
            # FileGDB 是目录；一个 GDB 可能含多个要素类，交给 _load_files 批量建层
            self._load_files([path], source=path.name)
            return True
        if suffix not in (".zip", ".shp", ".geojson", ".json", ".gpkg", ".kml", ".gml", ".csv"):
            QMessageBox.warning(self, "不支持的格式", f"{path.suffix} 暂时不支持。\n"
                                                     "请上传 zip/shp/geojson/gpkg/kml/csv、tif 栅格；"
                                                     "FileGDB 文件夹从左栏的导入区选择。")
            return False
        if suffix == ".zip":
            try:
                root, files = extract_zip(path)
            except Exception as e:
                QMessageBox.warning(self, "读取失败", str(e))
                return False
            if len(files) > 1:
                cands = []
                for i, f in enumerate(files):
                    if is_raster_path(f):
                        # 栅格没有「要素」，列尺寸和波段数；file_info 走 pyogrio，
                        # 对 GeoTIFF 只会返回空，用户会看到「0 要素 · 未知类型」。
                        try:
                            ri = read_info(f)
                            info = {"kind": "raster", "status": 0,
                                    "gen": "", "crs": ri.crs,
                                    "width": ri.width, "height": ri.height,
                                    "bands": ri.bands}
                        except Exception:
                            info = {"kind": "raster", "status": 0, "gen": "",
                                    "crs": "", "width": 0, "height": 0, "bands": 0}
                    else:
                        info = {"kind": "vector", **file_info(f)}
                    cands.append({"id": i, "name": f.stem, "text": f.suffix,
                                  "sideTabs": round(f.stat().st_size / 1e6, 3), **info})
                dlg = ImportDialog(cands, path.name, self)
                if dlg.exec() != ImportDialog.Accepted or not dlg.picks():
                    shutil.rmtree(root, ignore_errors=True)
                    self.set_status("已取消导入")
                    return False
                chosen = [files[i] for i in dlg.picks()]
            else:
                chosen = files
            self._tmp_root = root
            self._load_files(chosen, source=path.name)
            return True
        self._load_files([path], source=path.name)
        return True

    def _cleanup_tmp(self) -> None:
        """清理压缩包解压出的临时目录。

        删除 30 万个文件的目录要几百毫秒，放后台线程做，别卡住界面。
        """
        root = self._tmp_root
        self._tmp_root = None
        roots = [root] if root is not None else []
        roots.extend(self._tmp_roots)
        self._tmp_roots = []
        if not roots:
            return

        def _rm() -> None:
            for r in roots:
                shutil.rmtree(r, ignore_errors=True)

        try:
            w = Worker(_rm)
            w.done.connect(lambda _r: None)
            w.failed.connect(lambda _msg: None)
            w.start()
            self._cleanup_worker = w
        except Exception:
            _rm()

    def _maybe_offer_pyramids(self, files: list[Path]) -> None:
        """大栅格没有 overview 时，询问并生成外部 .ovr（带进度）。"""
        for f in files:
            try:
                if not is_raster_path(f) or not Path(f).is_file():
                    continue
                key = str(Path(f).resolve())
                if key in self._pyramid_asked:
                    continue
                if has_overviews(f):
                    continue
                info = read_info(f)
                if info.width * info.height < 4_000_000:
                    continue
                factors = overview_factors(info.width, info.height)
                if not factors:
                    continue
                self._pyramid_asked.add(key)
                box = QMessageBox(self)
                box.setWindowTitle("生成栅格金字塔")
                box.setText(f"「{Path(f).name}」没有栅格金字塔。")
                box.setInformativeText(
                    "生成金字塔后缩放/渲染会快很多，也能显著降低大栅格的内存峰值。会在 TIFF 旁创建 .ovr 文件，不修改原始影像。")
                gen = box.addButton("生成金字塔", QMessageBox.AcceptRole)
                box.addButton("暂不", QMessageBox.RejectRole)
                box.exec()
                if box.clickedButton() is not gen:
                    continue
                self._generate_pyramids(Path(f), factors)
            except Exception:
                continue

    def _on_overview_needed(self, path: str) -> None:
        """可见大栅格没有 overview：后台生成，不阻塞地图交互。

        这是 overview 管理的“自动补层”：首屏/首次缩放发现缺层时启动一次
        `PyramidWorker`，状态栏显示进度；完成后刷新该栅格所有图层的
        `info.overviews` 并让源块缓存失效，下一次缩放就会选到缩减层。
        """
        try:
            p = Path(path)
            if not p.is_file():
                return
            key = str(p.resolve())
            if key in self._pyramid_asked or key in self._overview_workers:
                return
            info = read_info(p)
            factors = overview_factors(info.width, info.height)
            if not factors:
                return
            if info.overviews:
                # 文件其实已有 overview，只是会话里的旧元信息没刷新。
                self._apply_overview_info(key, info)
                return
            self._pyramid_asked.add(key)
            worker = PyramidWorker(p, factors, self)
            worker._overview_key = key
            worker._overview_path = p
            self._overview_workers[key] = worker
            # 绑定分 MainWindow 的实例方法，Qt 会把回调排队图 GUI 线程，
            # 不要用无上下文的 lambda，否则状态栏/图层更新可能在 worker 线程执行。
            worker.progress.connect(self._on_overview_progress)
            worker.done.connect(self._on_overview_worker_done)
            self.set_status(f"后台生成栅格概览：{p.name}")
            worker.start()
        except Exception:  # noqa: BLE001
            pass

    def _on_overview_progress(self, value: int) -> None:
        worker = self.sender()
        key = getattr(worker, "_overview_key", "")
        if key:
            self.set_status(f"后台生成栅格概览 {Path(key).name}：{int(value)}%")

    def _on_overview_worker_done(self, ok: bool, msg: str) -> None:
        worker = self.sender()
        key = getattr(worker, "_overview_key", "")
        path = getattr(worker, "_overview_path", None)
        if key and path is not None:
            self._on_overview_done(key, path, bool(ok), str(msg))

    def _on_overview_done(self, key: str, path: Path, ok: bool, msg: str) -> None:
        worker = self._overview_workers.pop(key, None)
        if worker is not None:
            try:
                worker.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        if not ok:
            if "取消" not in (msg or ""):
                self.set_status(f"栅格概览生成失败：{Path(key).name}")
            return
        try:
            new_info = read_info(path)
        except Exception:  # noqa: BLE001
            return
        self._apply_overview_info(key, new_info)

    def _apply_overview_info(self, key: str, new_info) -> int:
        """把新读到的 overview 列表刷到所有引用同一文件的栅格图层。"""
        updated = 0
        for lay in list(self.store.layers.values()):
            if not getattr(lay, "is_raster", False):
                continue
            try:
                same = str(Path(lay.info.path).resolve()) == key
            except Exception:
                same = False
            if not same:
                continue
            lay.info.overviews = tuple(new_info.overviews or ())
            lay.stats = None
            lay.rev = int(getattr(lay, "rev", 0)) + 1
            try:
                self.map._raster.bump_rev(lay.id)
            except Exception:  # noqa: BLE001
                pass
            updated += 1
        if updated:
            self.set_status(f"栅格概览已就绪：{Path(key).name}")
            try:
                self.map.invalidate()
            except Exception:  # noqa: BLE001
                pass
        return updated

    def _generate_pyramids(self, path: Path, factors: list[int]) -> None:
        """QThread 生成 .ovr，QProgressDialog 显示真实 GDAL 进度。"""
        dlg = QProgressDialog(
            f"正在生成栅格金字塔：{path.name}", "取消", 0, 100, self)
        dlg.setWindowTitle("生成栅格金字塔")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)
        dlg.show()
        worker = PyramidWorker(path, factors, self)
        result: dict = {"done": False, "ok": False, "msg": "已取消"}
        loop = QEventLoop()

        def finish(ok: bool, msg: str) -> None:
            result.update(done=True, ok=bool(ok), msg=str(msg or ""))
            try:
                dlg.close()
            except Exception:
                pass
            loop.quit()

        worker.progress.connect(dlg.setValue)
        worker.done.connect(finish)
        dlg.canceled.connect(worker.cancel)
        self.set_status(f"正在生成栅格金字塔：{path.name}")
        worker.start()
        loop.exec()
        worker.wait(5000)
        try:
            worker.deleteLater()
        except Exception:
            pass
        if result["ok"]:
            self.set_status(f"金字塔已生成：{path.name}")
        elif "取消" not in result["msg"]:
            QMessageBox.warning(self, "生成金字塔失败",
                                result["msg"] or "GDAL 未生成金字塔。")
            self.set_status("生成金字塔失败")

    def _load_files(self, files: list[Path], source: str,
                    selections: dict[str, list[str]] | None = None,
                    names: dict[str, str] | None = None) -> None:
        """批量载入文件。

        `names` 可选：{路径: 图层名}。数据库读出来的缓存叫 `db_xxxx.parquet`，
        拿文件名当图层名会得到一串乱码，所以这里允许调用方指定显示名。
        """
        # 大栅格先问金字塔，避免首次渲染慢到像卡死
        self._maybe_offer_pyramids(files)
        self._set_busy(True)
        # 任务通知里也显示调用方给的名字（数据库来的缓存叫 db_xxxx.parquet）
        first = (names or {}).get(str(files[0])) if files else ""
        self._tick_load(first or (files[0].name if files else source))
        # 只有解析数据时才暂停几何构建：gpd.read_file 在后台线程里会长时间
        # 占着 GIL，两边一起跑会互相饿死（实测 4 个大图层，1s 的活抢成 50s）。
        self.map.set_loading(True)
        gdb_files = [f for f in files if is_gdb_path(f)]
        if gdb_files:
            self.chat.add_agent(
                "正在读取 FileGDB：" + "、".join(f.name for f in gdb_files[:3])
                + ("…" if len(gdb_files) > 3 else "")
                + "（大库需要几秒到几十秒，读完会逐个建层）")

        def job(token):
            out, errors = [], []

            def tmp_source(f) -> bool:
                """压缩包解压目录在导入完成后会被清理，不能留给 provider 引用。"""
                roots = [self._tmp_root, *self._tmp_roots]
                try:
                    fp = Path(f).resolve()
                except Exception:
                    return False
                for root in roots:
                    if not root:
                        continue
                    try:
                        fp.relative_to(Path(root).resolve())
                        return True
                    except ValueError:
                        continue
                return False

            def add_vector(f, name, layer_name=None):
                """优先按 provider 登记（不读全量），失败再退回整份读取。

                ZIP 内的临时文件不能走 provider：导入结束 `_cleanup_tmp()` 会删目录「
                这类数据回退为整份读取，保证图层生命周期不依赖临时目录「
                """
                if tmp_source(f):
                    if layer_name:
                        gdf = read_layer(f, layer_name)
                    else:
                        gdf = load_any(f)
                    return self.store.add(gdf, name, source=source, op="load")
                try:
                    return self.store.add_source(
                        f, name, layer=layer_name, source=source, op="load")
                except Exception:
                    if layer_name:
                        gdf = read_layer(f, layer_name)
                    else:
                        gdf = load_any(f)
                    return self.store.add(gdf, name, source=source, op="load")

            for f in files:
                token.raise_if_cancelled()
                # 调用方指定的显示名优先（数据库缓存文件叫 db_xxxx，不能当图层名）
                label = (names or {}).get(str(f)) or f.stem
                try:
                    # 栅格只读头信息；矢量优先 provider（只读文件头，渲染按 bbox 取），
                    # CSV / FileGDB 等没有 provider 的格式才退回整份读取
                    if is_raster_path(f):
                        info = read_info(f)
                        lay = self.store.add_raster(info, label, source=source, op="load")
                        _place_raster_bottom(self.store, lay)
                        out.append(lay)
                    elif is_gdb_path(f):
                        # 从导入弹窗进来时只读用户勾选的要素类；
                        # 拖拽/直接载入没给 selections，就整库导入。
                        wanted = (selections or {}).get(str(f))
                        def on_progress(i, total, name):
                            try:
                                self.map.progress.emit(
                                    f"读取 FileGDB {i}/{total} · {name}")
                            except Exception:
                                pass

                        for layer_name, gdf in read_gdb_layers(
                                f, layer_names=wanted, on_progress=on_progress):
                            token.raise_if_cancelled()
                            lay = self.store.add(
                                gdf, f"{f.stem}/{layer_name}", source=source, op="load")
                            out.append(lay)
                    elif f.suffix.lower() == ".gpkg" and (selections or {}).get(str(f)):
                        # GPKG 和 GDB 一样是「一个文件多个图层。
                        for layer_name in selections[str(f)]:
                            token.raise_if_cancelled()
                            try:
                                self.map.progress.emit(f"读取 {f.name} · {layer_name}")
                            except Exception:
                                pass
                            lay = add_vector(
                                f, f"{label}/{layer_name}", layer_name=layer_name)
                            out.append(lay)
                    else:
                        lay = add_vector(f, label)
                        out.append(lay)
                except Exception as e:
                    errors.append(f"{f.name}：{e}")
            return out, errors

        # 导入也走调度器：排在 Agent 任务之后，不再直接拒绝
        # 任务通知里的名字用调用方给的显示名（数据库缓存文件叫 db_xxxx.parquet）
        task_label = ((names or {}).get(str(files[0])) if files else "") \
            or (files[0].name if files else source)
        task = self.runtime.submit_run(job, kind="import",
                                       label=f"导入 {task_label}",
                                       priority=PRIORITY_IMPORT)
        self._task_handlers[task.id] = {"kind": "import", "user": source}
        self._update_task_ui()

    def _on_load_failed(self, msg: str) -> None:
        self.map.set_loading(False)
        self._set_busy(False)
        self._error("载入失败", msg)

    def _on_loaded(self, payload) -> None:
        layers, errors = payload
        # 队列里还有文件，保持 busy / 保持暂停构建，否则地图会在这段时间
        # 开始建缓存，和下一个文件的解析把 GIL，两边都慢
        if getattr(self, "_load_total", 0):
            self._load_done = min(self._load_done + 1, self._load_total)
            self.st_prog.setValue(self._load_done)
        cancelled = getattr(self, "_load_cancel", False)
        if cancelled:
            self._load_queue = []
        remaining = bool(getattr(self, "_load_queue", None))
        self._set_busy(remaining)
        self.map.set_loading(remaining)
        self._cleanup_tmp()
        for lay in layers:
            self.visible[lay.id] = True
        if layers:
            self.current_layer = layers[-1].id
            # 队列里还有文件，先不 fit：每 fit 一次视口就变，
            # 所有图层的渲染集都要重建一遍（多个大图层会白白重建好几轮）。
            # 等最后一个文件载完再统一 fit 一次。
            self.refresh_layers(fit=not getattr(self, "_load_queue", None))
            self.set_status(f"已载入 {len(layers)} 个图层")
            self.chat.add_agent("已载入：" + "\n".join(
                describe_layer(l) for l in layers))
            # 会话图层引用入库（数据仍在共享缓存的原文件，不复制到会话目录，
            self._persist_state()
        if errors:
            detail = "\n".join(errors[:6])
            QMessageBox.warning(self, "部分文件未载入", detail)
            # 弹窗可能被主窗口挡住 / 用户点得快；对话区留一份可回溯的失败原因。
            self.chat.add_agent("这些文件没有载入成功：\n" + detail)
        # 队列里还有文件，接着载入下一个
        if getattr(self, "_load_queue", None):
            QTimer.singleShot(0, self._load_next)
        elif cancelled:
            self._finish_load(f"已取消，保留已载入的 {len(self.store.layers)} 个图层")
        else:
            self._finish_load(f"载入完成，共 {len(self.store.layers)} 个图层" 
                              " · Shift+拖拽可框选要素")

    def load_samples(self) -> None:
        """载入成都片区的示例图层（行政区 / 地块 / 道路 / 学校）。

        界面上没有入口了（顶栏的「示例数据」按钮已按用户要求去掉）；这里留给
        `tools/test_step_buttons.py` 和自动化用，人工演示请直接拖 `samples/*.geojson`。
        """
        self._set_busy(True, "正在生成示例数据…")

        def job(token):
            import geopandas as gpd
            out = []
            for f in ensure_samples():
                token.raise_if_cancelled()
                gdf = gpd.read_file(f)
                if gdf.crs is None:
                    gdf = gdf.set_crs(4326)
                out.append(self.store.add(gdf, f.stem, source=f.name, op="sample"))
            return out, []

        task = self.runtime.submit_run(job, kind="import", label="生成示例数据",
                                       priority=PRIORITY_IMPORT)
        self._task_handlers[task.id] = {"kind": "import", "user": "示例数据"}
        self._update_task_ui()

    def clear_chat(self) -> None:
        """清空对话，**图层保留**（聊天头部那个 ⟲）。

        以前这个按钮调的是 `clear_all`，顺手把图层也清了 —— 用户想换个话题，
        结果地图和图层列表一起空了。要清图层走图层列表空白处右键
        「清空全部图层…」，或者逐个删。
        """
        if self.tasks.running_count or self.tasks.pending_count:
            QMessageBox.information(self, "正在执行", "还有 Agent 任务在跑，先等它结束或停止任务。")
            return
        # 保留旧会话（DB 里可追溯），当前窗口开一个新会话。
        # 只有默认对话跟 DB 会话绑定；其它对话标签是内存里的，清掉就行。
        if (self.persist and self.agent_db is not None
                and self.chat is getattr(self, '_default_chat', None)):
            self._persist_state(force_cache=True)
            try:
                session = self.agent_db.create_session(self.project_id, "新会话")
                self.session_id = session.id
                if self.memory is not None:
                    self.memory.session_id = self.session_id
                # 新会话要重新绑定 runtime，否则 run 会挂到旧 session 上
                self.runtime.bind_session(self.project_id, self.session_id)
            except Exception:
                pass
        self.history.clear()
        self.planner.memory.update({"last_tool": "", "last_args": {}, "last_layer": None,
                                    "last_plan": [], "last_lines": []})
        try:
            self.planner.llm_stats.update({"calls": 0, "prompt_tokens": 0,
                                           "completion_tokens": 0,
                                           "cache_hit_tokens": 0, "seconds": 0.0})
        except Exception:
            pass
        self._pending_clarify = None
        self._live_plans.clear()
        self._live_thinking.clear()
        self._active_plan_uid = ""
        self.chat.clear()
        self._persist_state()
        self.workspace.refresh()
        self.workspace.set_current(self.session_id)
        self._greet()
        self._update_chat_metrics()
        self.set_status("已清空对话（图层保留）")

    def clear_layers(self) -> None:
        """删掉全部图层（对话和历史记录不动）。"""
        n = len(self.store.layers)
        if not n:
            return
        ok = QMessageBox.question(
            self, "清空图层",
            f"删除全部 {n} 个图层？\n只从会话里移除，磁盘上的原始文件不会被删。")
        if ok != QMessageBox.StandardButton.Yes:
            return
        self.store.clear(preserve_cache=True)
        self.visible.clear()
        self.current_layer = None
        self.map.drop_cache()
        self._persist_state()
        self.refresh_layers()
        self.set_status(f"已清空 {n} 个图层")

    def clear_all(self) -> None:
        if self.tasks.running_count or self.tasks.pending_count:
            QMessageBox.information(self, "正在执行", "还有 Agent 任务在跑，先等它结束或停止任务。")
            return
        # 保留旧会话（DB 里可追溯），当前窗口开一个新会话
        if self.persist and self.agent_db is not None:
            self._persist_state(force_cache=True)
            try:
                session = self.agent_db.create_session(self.project_id, "新会话")
                self.session_id = session.id
                if self.memory is not None:
                    self.memory.session_id = self.session_id
                # 新会话要重新绑定 runtime，否则 run 会挂到旧 session 不
                self.runtime.bind_session(self.project_id, self.session_id)
            except Exception:
                pass
        self.store.clear(preserve_cache=True)
        self.visible.clear()
        self.current_layer = None
        self.history.clear()
        self.planner.memory.update({"last_tool": "", "last_args": {}, "last_layer": None,
                                    "last_plan": [], "last_lines": []})
        try:
            self.planner.llm_stats.update({"calls": 0, "prompt_tokens": 0,
                                           "completion_tokens": 0,
                                           "cache_hit_tokens": 0, "seconds": 0.0})
        except Exception:
            pass
        self._pending_clarify = None
        self._live_plans.clear()
        self._live_thinking.clear()
        self._active_plan_uid = ""
        self.map.drop_cache()
        self.chat.clear()
        self._persist_state()
        self.refresh_layers()
        self.workspace.refresh()
        self.workspace.set_current(self.session_id)
        self._greet()
        self._update_chat_metrics()
        self.set_status("已清空")

    # ================================================================== 对话
    def _restore_chat(self) -> None:
        """把上次会话的消息回填到对话面板。

        文本之外还要重建 `clarify` / `plan` / `steps` 三类 part：用户截图里的
        问题卡和工具调用计划卡，重启后如果只剩一行普通文字，等于上下文丢了。
        旧会话没有这些 part（当时只存了 text），仍按纯文本恢复。
        """
        if not self.persist or self.agent_db is None:
            self._greet()
            return
        try:
            msgs = self.agent_db.list_messages(self.session_id, limit=20)
        except Exception:
            msgs = []
        if not msgs:
            self._greet()
            return
        restored = 0
        for m in msgs:
            if m.role == "user":
                txt = m.text()
                if txt:
                    self.chat.add_user(txt)
                    restored += 1
            elif m.role == "assistant":
                self._restore_assistant(m)
                restored += 1
        self.set_status(f"已恢复上次会话（{restored} 条消息）")

    @staticmethod
    def _part(m, kind: str) -> Part | None:
        for p in (m.parts or []):
            if p.type == kind:
                return p
        return None

    def _restore_assistant(self, m: Message) -> None:
        """恢复一条 assistant 消息，按 part 顺序重建卡片和文本。"""
        think = self._part(m, "thinking")
        if think is not None:
            text = str((think.content or {}).get("text") or "").strip()
            if text:
                try:
                    self.chat.add_thinking(text)
                except Exception:
                    pass
        clarify = self._part(m, "clarify")
        if clarify is not None:
            content = clarify.content or {}
            opts = [str(o) for o in (content.get("options") or []) if str(o).strip()]
            try:
                card = self.chat.add_clarify(str(content.get("question") or "需要确认一下："),
                                            opts, lambda _text: None)
                self.chat.restore_clarify(
                    card, str(content.get("chosen") or "") or None,
                    str(content.get("state") or "open"),
                    str(content.get("note") or ""))
                # 问题卡的题干就是这一条文本，不要再在下面重复一个气泡
                return
            except Exception:
                # 卡片坏了也至少把文本恢复出来，不能整条消息消失
                pass

        plan = self._part(m, "plan")
        if plan is not None:
            content = plan.content or {}
            plan_rows = content.get("plan") or []
            if plan_rows:
                try:
                    card = PlanCard(plan_rows, str(content.get("source") or ""), self)
                    for i, st in enumerate(plan_rows):
                        card.update_step(i, st if isinstance(st, dict) else {})
                    card.finish(failed=any(
                        str(st.get("status") or "") == "error"
                        for st in plan_rows if isinstance(st, dict)))
                    self.chat.add_plan(card)
                except Exception:
                    pass

        steps_part = self._part(m, "steps")
        steps = []
        if steps_part is not None:
            steps = [s for s in (steps_part.content or {}).get("steps") or []
                     if isinstance(s, dict)]
        txt = m.text()
        if txt and steps:
            self.chat.add_agent(txt, steps)
        elif txt:
            self.chat.add_agent(txt)
        elif steps:
            self.chat.add_steps(steps)

    def _persist_state(self, force_cache: bool = False) -> None:
        """保存会话状态。

        图层数据不按会话复制：矢量统一落在共享 `data/cache/`，这里只存
        图层 id、缓存路径/栅格信息、显隐和当前选中；切会话/关窗时才强制
        把所有矢量层落盘（`force_cache=True`），平时只更新引用。
        """
        if not self.persist or self.agent_db is None:
            return
        try:
            state = {
                "planner_memory": self.planner.memory,
                "llm_stats": getattr(self.planner, "llm_stats", {}),
                "layers": self._layer_descriptors(force_cache),
                "visible": {lid: bool(v) for lid, v in self.visible.items()},
                "current_layer": self.current_layer or "",
                # 图例的显示/收起跟着会话走，下次打开还是用户上次的偏好
                "legend": {"hidden": bool(getattr(self, "legend_hidden", False)),
                           "collapsed": bool(getattr(self, "legend_collapsed", False))},
                # 2 = 图层顺序完全由面板决定（背景算子不再固定垫底，
                "layer_order": 2,
            }
            self.agent_db.save_session_state(self.session_id, state)
            if getattr(self, "workspace", None) is not None:
                self.workspace.refresh()
        except Exception:
            pass

    def _layer_descriptors(self, force_cache: bool = False) -> list[dict]:
        out: list[dict] = []
        for lay in self.store.layers.values():
            try:
                meta = lay.meta()
            except Exception:
                meta = {}
            desc = {
                "id": lay.id, "name": lay.name,
                "color": getattr(lay, "color", ""),
                "source": getattr(lay, "source", ""),
                "parent": getattr(lay, "parent", ""),
                "op": getattr(lay, "op", ""),
                "created_at": getattr(lay, "created_at", 0),
                "kind": "raster" if getattr(lay, "is_raster", False) else "vector",
                "count": meta.get("count") or 0,
                # 样式（颜色 线宽/标注字段）：随会话保存，切换/重开都还在
                "style": dict(getattr(lay, "style", None) or {}),
                "source_path": getattr(lay, "source_path", "") or "",
                "source_layer": getattr(lay, "source_layer", "") or "",
                "geom_hint": getattr(lay, "geom_hint", "") or "",
                # 在线地图：URL/加载方式随会话保存，恢复时重新取瓦片，不缓存图片
                "online": dict(getattr(lay, "online", None) or {}) or None,
            }
            spec = getattr(lay, "db_spec", None)
            if spec:
                # 数据库图层：只存「连接名 + schema.表 + 元信息」。
                # 密码留在 settings.json 的 connections 里，不进会话库。
                conn = dict(spec.get("conn") or {})
                desc["db"] = {
                    "conn_name": str(conn.get("name") or ""),
                    "target": app_db.target_text(conn) if conn else "",
                    "schema": str(spec.get("schema") or ""),
                    "table": str(spec.get("table") or ""),
                    "geom_column": str(spec.get("geom_column") or ""),
                    "srid": int(spec.get("srid") or 0),
                    "geom_type": str(spec.get("geom_type") or ""),
                    # 视图没有 ctid，order_key() 给的是 ""，别兜底成 ctid
                    "order_by": str(spec.get("order_by", "ctid")),
                    "max_features": int(spec.get("max_features") or 0),
                    "bounds": list(spec.get("bounds") or []) or None,
                    "wgs_bounds": list(spec.get("wgs_bounds") or []) or None,
                    "count": int(spec.get("count") or (meta.get("count") or 0)),
                    "fields": list(spec.get("fields") or meta.get("fields") or []),
                }
            if desc["kind"] == "raster":
                try:
                    desc["info"] = lay.info.as_dict()
                except Exception:
                    desc["info"] = {}
                desc["path"] = (desc["info"] or {}).get("path") or ""
                if desc["online"]:
                    # 在线图层没有本地文件；info 里的 path 只是显示用的 URL，
                    # 以当前 online.url 为准，避免修复 编辑配置后仍保存旧地址。
                    online_url = str(desc["online"].get("url") or "")
                    if online_url:
                        desc["path"] = online_url
                        desc["info"]["path"] = online_url
            else:
                path = getattr(lay, "cache_path", "") or ""
                if (force_cache and not desc.get("db")
                        and not (path and Path(path).exists())
                        and not desc.get("source_path")):
                    path = self.store.cache_layer(lay) or path
                desc["cache_path"] = path
            out.append(desc)
        return out

    def _db_spec_from_descriptor(self, db: dict, name: str) -> dict | None:
        """会话里的数据库图层描述 → provider spec。

        会话里只存**连接名**，不存密码：密码只该待在 `settings.json` 的
        `db_connections` 里。连接被删了/改名了，就按 `host:port/db` 兜底找一次；
        还找不到返回 None，由调用方报「连接已不存在」。
        """
        cname = str(db.get("conn_name") or "")
        conn = None
        for c in self._db_connections():
            if cname and str(c.get("name") or "") == cname:
                conn = c
                break
        if conn is None:
            target = str(db.get("target") or "")
            if target:
                conn = next((c for c in self._db_connections()
                             if app_db.target_text(c) == target), None)
        if conn is None:
            return None
        table = str(db.get("table") or "")
        if not table:
            return None
        return {
            "conn": app_db.normalize_conn(conn),
            "schema": str(db.get("schema") or app_db.DEFAULT_SCHEMA),
            "table": table,
            "geom_column": str(db.get("geom_column") or ""),
            "srid": int(db.get("srid") or 0),
            "geom_type": str(db.get("geom_type") or ""),
            "fields": list(db.get("fields") or []),
            "count": int(db.get("count") or 0),
            # "" 表示视图（没有 ctid），不能兜底成 ctid，否则恢复后查不了
            "order_by": str(db.get("order_by", "ctid")),
            "max_features": int(db.get("max_features") or 0),
            "bounds": list(db.get("bounds") or []) or None,
            "wgs_bounds": list(db.get("wgs_bounds") or []) or None,
            "layer_name": name,
        }

    def _restore_session_layers(self) -> None:
        "从 session_state 恢复图层；只引用共享缓存，不复制文件。"
        if not self.persist or self.agent_db is None:
            return
        try:
            state = self.agent_db.session_state(self.session_id) or {}
        except Exception:
            state = {}
        descs = state.get("layers") or []
        if not descs:
            return
        descs = _migrate_layer_order(descs, state.get("layer_order"))
        self.store.clear(preserve_cache=True)
        errors: list[str] = []
        for d in descs:
            try:
                lid = str(d.get("id") or "")
                name = str(d.get("name") or "图层")
                if not lid:
                    continue
                if str(d.get("kind") or "vector") == "raster":
                    from app.raster import RasterInfo, RasterLayer
                    from app.raster import read_info
                    info_dict = d.get("info") or {}
                    path = str(d.get("path") or info_dict.get("path") or "")
                    if path and Path(path).is_file():
                        try:
                            info = read_info(path)
                        except Exception:
                            info = RasterInfo(**info_dict)
                    else:
                        info = RasterInfo(**info_dict)
                    lay = RasterLayer(
                        id=lid, name=name, info=info,
                        color=str(d.get("color") or "#8d897e"),
                        source=str(d.get("source") or ""),
                        parent=str(d.get("parent") or ""),
                        op=str(d.get("op") or "raster"),
                        created_at=float(d.get("created_at") or time.time()),
                        style=d.get("style"),
                        online=d.get("online"))
                else:
                    db = d.get("db") or {}
                    source_path = str(d.get("source_path") or "")
                    cache = str(d.get("cache_path") or "")
                    if db:
                        # 数据库图层：靠「连接名」找回连接，数据等渲染时再查。
                        # 连接被删了就报错跳过，不要拿空 spec 硬造一层。
                        spec = self._db_spec_from_descriptor(db, name)
                        if spec is None:
                            errors.append(f"{name}（连接「{db.get('conn_name') or '?'}」"
                                          "已不存在）")
                            continue
                        lay = Layer(
                            id=lid, name=name, gdf=None,
                            color=str(d.get("color") or "#2f6fed"),
                            source=str(d.get("source") or ""),
                            parent=str(d.get("parent") or ""),
                            op=str(d.get("op") or ""),
                            created_at=float(d.get("created_at") or time.time()),
                            db_spec=spec,
                            style=d.get("style"))
                    elif source_path and Path(source_path).exists():
                        # provider 恢复：只记源文件，不依赖全量缓存
                        lay = Layer(
                            id=lid, name=name, gdf=None,
                            color=str(d.get("color") or "#2f6fed"),
                            source=str(d.get("source") or ""),
                            parent=str(d.get("parent") or ""),
                            op=str(d.get("op") or ""),
                            created_at=float(d.get("created_at") or time.time()),
                            source_path=source_path,
                            source_layer=str(d.get("source_layer") or "") or None,
                            style=d.get("style"))
                    elif cache and Path(cache).is_file():
                        lay = Layer(
                            id=lid, name=name, gdf=None,
                            color=str(d.get("color") or "#2f6fed"),
                            source=str(d.get("source") or ""),
                            parent=str(d.get("parent") or ""),
                            op=str(d.get("op") or ""),
                            created_at=float(d.get("created_at") or time.time()),
                            cache_path=cache,
                            geom_hint=d.get("geom_hint") or "",
                            style=d.get("style"))
                    else:
                        errors.append(f"{name}（源文件和缓存都不存在）")
                        continue
                if not getattr(lay, "is_raster", False):
                    # 关窗前的会话把矢量元信息也存了 count；恢复时先用
                    # provider 文件头 parquet 元数据填 `_meta`，绝不要为了
                    # 图层列表里的「1,217 个要素」而去 `gpd.read_parquet()`，
                    # 那种缓存（几千万顶点）会把内存直接推到 GB 级。
                    # 数据库图层更不能在这里碰 provider：那是一次连库查询，
                    # 恢复会话时不联网也能把图层面板填出来。
                    pm: dict = {}
                    if getattr(lay, "db_spec", None):
                        db = d.get("db") or {}
                        pm = {"count": int(db.get("count") or 0),
                              "geomType": str(db.get("geom_type") or "Unknown"),
                              "crs": (f"EPSG:{db.get('srid')}" if db.get("srid")
                                      else "未定义"),
                              "crsName": (f"EPSG:{db.get('srid')}" if db.get("srid")
                                          else "未定义"),
                              "bounds": list(db.get("bounds") or []),
                              "fields": list(db.get("fields") or [])}
                    else:
                        try:
                            if lay.provider is not None:
                                pm = lay.provider.meta()
                        except Exception:
                            pm = {}
                    lay._meta = {
                        "id": lid,
                        "name": name,
                        "color": lay.color,
                        "count": int(d.get("count") or pm.get("count") or 0),
                        "geomType": str(pm.get("geomType") or lay.geom_hint or "Unknown"),
                        "crs": str(pm.get("crs") or "未定义"),
                        "crsName": str(pm.get("crsName") or pm.get("crs") or "未定义"),
                        "bounds": list(pm.get("bounds") or []),
                        "fields": list(pm.get("fields") or []),
                        "source": lay.source,
                        "parent": lay.parent,
                        "op": lay.op,
                    }
                self.store.layers[lid] = lay
                self.store._n += 1
            except Exception as e:  # noqa: BLE001
                errors.append(f"{d.get('name') or '?'}：{e}")
        # 注意必须在原 dict 上更新：MapView.visible 持有的是这个对象的引用，
        # 重新赋值会让地图继续读时 dict，复选框关了图层地图还在画。
        self.visible.clear()
        self.visible.update(
            {lid: bool((state.get("visible") or {}).get(lid, True))
             for lid in self.store.layers})
        cur = str(state.get("current_layer") or "")
        self.current_layer = cur if cur in self.store.layers else (
            next(reversed(self.store.layers), None) if self.store.layers else None)
        legend = state.get("legend") or {}
        if isinstance(legend, dict):
            self._apply_legend_prefs(legend.get("hidden"), legend.get("collapsed"))
        self.refresh_layers(fit=True)
        self._apply_legend_visibility()
        if errors:
            self.chat.add_agent("这些图层未能恢复：\n" + "\n".join(errors[:6]))

    def _workspace_sessions(self) -> list[dict]:
        """工作区的会话列表（含每个会话的图层引用）。"""
        now = time.time()
        if not self.persist or self.agent_db is None:
            return [{
                "id": self.session_id or "local",
                "title": "当前会话",
                "updated_at": now,
                "layer_count": len(self.store.layers),
                "layer_names": [l.name for l in self.store.layers.values()],
            }]
        out = []
        try:
            sessions = self.agent_db.list_sessions(self.project_id, limit=100)
        except Exception:
            sessions = []
        for s in sessions:
            try:
                st = self.agent_db.session_state(s.id) or {}
            except Exception:
                st = {}
            descs = st.get("layers") or []
            names = [str(d.get("name") or "") for d in descs if d.get("name")]
            if s.id == self.session_id:
                names = [l.name for l in self.store.layers.values()] or names
            out.append({
                "id": s.id,
                "title": str(s.title or "新会话"),
                "updated_at": s.updated_at,
                "layer_count": len(names),
                "layer_names": names,
            })
        return out

    def open_session(self, session_id: str) -> None:
        """打开工作区里的一个历史会话：恢复消息 + 同步恢复图层。"""
        if not self.persist or self.agent_db is None:
            return
        session_id = str(session_id or "")
        if not session_id or session_id == self.session_id:
            return
        if self.tasks.running_count or self.tasks.pending_count:
            QMessageBox.information(self, "任务执行中", "先等当前任务结束，再切换会话。")
            return
        sess = self.agent_db.get_session(session_id)
        if sess is None:
            return
        # 先把当前会话的图层状态和缓存落盘
        self._persist_state(force_cache=True)
        self.session_id = session_id
        if self.memory is not None:
            self.memory.session_id = session_id
        self.runtime.bind_session(self.project_id, session_id)
        try:
            state = self.agent_db.session_state(session_id) or {}
        except Exception:
            state = {}
        self.history = self.agent_db.latest_messages_text(session_id, 20)
        self.planner.memory.update(state.get("planner_memory") or {
            "last_tool": "", "last_args": {}, "last_layer": None,
            "last_plan": [], "last_lines": []})
        try:
            self.planner.llm_stats.update(state.get("llm_stats") or {})
        except Exception:
            pass
        # 会话里的大栅格如果没有金字塔，切过去前也询问一次
        raster_paths = [Path(str(d.get("path") or ""))
                        for d in (state.get("layers") or [])
                        if str(d.get("kind") or "") == "raster"
                        and d.get("path")]
        if raster_paths:
            self._maybe_offer_pyramids(raster_paths)
        self._pending_clarify = None
        self._clarify_answer = None
        self._last_auto_mode = ""
        self._tool_rerun_inflight = False
        self._last_run_id = ""
        self._live_plans.clear()
        self._live_thinking.clear()
        self._active_plan_uid = ""
        self.store.clear(preserve_cache=True)
        self.visible.clear()
        self.current_layer = None
        self.map.drop_cache()
        self.chat.clear()
        self._restore_chat()
        self._restore_session_layers()
        self.workspace.set_current(self.session_id)
        self.workspace.refresh()
        self._update_chat_metrics()
        self.set_status(f"已打开会话「{sess.title or '新会话'}」")

    def new_session(self) -> None:
        """新建会话；旧会话保留在工作区，图层缓存不删。"""
        if self.tasks.running_count or self.tasks.pending_count:
            QMessageBox.information(self, "任务执行中", "先等当前任务结束，再新建会话。")
            return
        if not self.persist or self.agent_db is None:
            self.clear_chat()
            return
        self._persist_state(force_cache=True)
        try:
            sess = self.agent_db.create_session(self.project_id, "新会话")
        except Exception as e:  # noqa: BLE001
            self._error("新建会话失败", str(e))
            return
        self.session_id = sess.id
        if self.memory is not None:
            self.memory.session_id = sess.id
        self.runtime.bind_session(self.project_id, sess.id)
        self.history = []
        self.planner.memory.update({"last_tool": "", "last_args": {}, "last_layer": None,
                                    "last_plan": [], "last_lines": []})
        try:
            self.planner.llm_stats.update({"calls": 0, "prompt_tokens": 0,
                                           "completion_tokens": 0,
                                           "cache_hit_tokens": 0, "seconds": 0.0})
        except Exception:
            pass
        self._pending_clarify = None
        self._clarify_answer = None
        self._last_auto_mode = ""
        self._tool_rerun_inflight = False
        self._last_run_id = ""
        self._live_plans.clear()
        self._live_thinking.clear()
        self._active_plan_uid = ""
        self.store.clear(preserve_cache=True)
        self.visible.clear()
        self.current_layer = None
        self.map.drop_cache()
        self.chat.clear()
        self._greet()
        self.refresh_layers()
        self.workspace.refresh()
        self.workspace.set_current(self.session_id)
        self._update_chat_metrics()
        self.set_status("已新建会话")

    def _sync_layer_registry(self) -> None:
        """把当前图层的元信息写入 project 层表；只写有变化的图层。"""
        if not self.persist or self.agent_db is None:
            return
        current = set(self.store.layers)
        for lid, lay in self.store.layers.items():
            try:
                meta = lay.meta()
            except Exception:
                continue
            sig = (lay.name, meta.get("color"), meta.get("count"), meta.get("crs"),
                   tuple(meta.get("fields") or []), getattr(lay, "cache_path", ""))
            if self._synced_layers.get(lid) == sig:
                continue
            try:
                self.agent_db.upsert_layer(LayerRecord(
                    id=lid, project_id=self.project_id, name=lay.name,
                    parent_id=getattr(lay, "parent", "") or "",
                    op=getattr(lay, "op", "") or "",
                    crs=str(meta.get("crs") or ""),
                    geom_type=str(meta.get("geomType") or ""),
                    feature_count=int(meta.get("count") or 0),
                    bounds=list(meta.get("bounds") or []),
                    fields=list(meta.get("fields") or []),
                    cache_path=getattr(lay, "cache_path", "") or "",
                    content_hash="",
                    created_by_run="",
                    created_at=float(getattr(lay, "created_at", time.time()))))
                self._synced_layers[lid] = sig
            except Exception:
                pass
        for lid in list(self._synced_layers):
            if lid not in current:
                try:
                    self.agent_db.mark_layer_deleted(lid)
                except Exception:
                    pass
                self._synced_layers.pop(lid, None)

    def _greet(self) -> None:
        self.chat.add_agent(
            "添加数据后，可以在下方用 @ 选择图层，再描述分析任务。\n"
            "例如：给学校生成 500 米缓冲区。")

    def _refresh_tools(self) -> None:
        from app.agent import TOOL_GROUP, TOOL_LABEL, TOOL_SPECS
        TOOL_SPEC_BY_NAME.clear()
        TOOL_SPEC_BY_NAME.update({t["name"]: t.get("desc", "") for t in TOOL_SPECS})
        TOOL_SPEC_GROUP.clear()
        TOOL_SPEC_GROUP.update(TOOL_GROUP)

        query = self.tool_search.text().strip().casefold()
        self.tool_tree.clear()
        total = 0
        for kind, sections in self._tool_tree():
            parent = QTreeWidgetItem([kind])
            for title, names in sections:
                matches = [name for name in names if not query or query in
                           f"{kind} {title} {name} {TOOL_LABEL.get(name, '')}".casefold()]
                if not matches:
                    continue
                group = QTreeWidgetItem([title])
                for name in matches:
                    leaf = QTreeWidgetItem([TOOL_LABEL.get(name, name)])
                    leaf.setData(0, Qt.UserRole, name)
                    leaf.setToolTip(0, TOOL_SPEC_BY_NAME.get(name, "") or name)
                    group.addChild(leaf)
                parent.addChild(group)
                total += len(matches)
            if parent.childCount():
                self.tool_tree.addTopLevelItem(parent)
                parent.setExpanded(True)
        if query:
            self.tool_tree.expandAll()
        self.tool_badge.setText(str(total))
        if query and not total:
            self.tool_tree.addTopLevelItem(QTreeWidgetItem(["没有匹配的工具"]))

    def _open_tool_tree_item(self, item, _column: int) -> None:
        tool = item.data(0, Qt.UserRole)
        if tool:
            self.open_direct_tool(str(tool))

    @staticmethod
    def _tool_tree(include_disabled: bool = False) -> list[tuple[str, list[tuple[str, list[str]]]]]:
        """返回两级工具分类：[("矢量", [("概览", [...]), ...]), ("栅格", [...])]。

        具体分类在 `app.tool_catalog.tool_tree()`，和 Agent 设置里的「工具」页
        共用同一份，避免两边显示的工具集合不一致。默认隐藏被停用的工具。
        """
        return tool_tree(include_disabled=include_disabled)

    @staticmethod
    def _tool_groups() -> list[tuple[str, list[str]]]:
        """扁平版分类（兼容旧调用/测试）：栅格分组加「栅格 · 」前缀区分。"""
        out: list[tuple[str, list[str]]] = []
        for kind, sections in MainWindow._tool_tree():
            for title, names in sections:
                label = title if kind == "矢量" else f"{kind} · {title}"
                out.append((label, names))
        return out

    def open_direct_tool(self, tool: str) -> None:
        """通过参数表单直接运行注册算子。"""
        from app.engine import OPERATIONS
        from app.agent import TOOL_LABEL
        operation = OPERATIONS.get(tool)
        if operation is None:
            QMessageBox.warning(self, "工具不可用", f"找不到算子 {tool}")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(TOOL_LABEL.get(tool, tool))
        dialog.setMinimumWidth(390)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        fields = {}
        layer_keys = {"layer", "other", "mask", "layer2", "join_layer", "raster",
                      "target", "target_layer"}
        for name, parameter in list(inspect.signature(operation).parameters.items())[1:]:
            if parameter.kind in (inspect.Parameter.VAR_POSITIONAL,
                                  inspect.Parameter.VAR_KEYWORD):
                continue
            if name in layer_keys and self.store.layers:
                widget = QComboBox()
                if parameter.default is not inspect.Parameter.empty:
                    widget.addItem("不指定", None)
                for layer in self.store.layers.values():
                    widget.addItem(layer.name, layer.id)
                if self.current_layer:
                    index = widget.findData(self.current_layer)
                    if index >= 0:
                        widget.setCurrentIndex(index)
            else:
                widget = QLineEdit()
                if parameter.default is not inspect.Parameter.empty and parameter.default is not None:
                    widget.setText(str(parameter.default))
                if parameter.default is inspect.Parameter.empty:
                    widget.setPlaceholderText("必填")
                else:
                    widget.setPlaceholderText("可选")
            widget.setAccessibleName(name)
            form.addRow(name, widget)
            fields[name] = (widget, parameter)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("运行")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.Accepted:
            return

        args = {}
        for name, (widget, parameter) in fields.items():
            if isinstance(widget, QComboBox):
                value = widget.currentData()
            else:
                raw = widget.text().strip()
                if not raw:
                    value = None
                else:
                    try:
                        value = json.loads(raw)
                    except ValueError:
                        value = raw
            if value is None:
                if parameter.default is inspect.Parameter.empty:
                    QMessageBox.warning(self, "缺少参数", f"请填写 {name}")
                    return
                continue
            args[name] = value

        label = TOOL_LABEL.get(tool, tool)
        self.chat.add_user(f"工具树 · {label}")
        chat = self.chat

        def job(token):
            steps, lines, layers = run_plan(
                self.store, [{"tool": tool, "args": args}], cancel_token=token)
            return {"user": label, "steps": steps, "lines": lines,
                    "layers": layers, "source": "tool_tree"}

        task = self.runtime.submit_run(job, kind="agent", label=label,
                                       priority=PRIORITY_CHAT)
        self._task_handlers[task.id] = {"kind": "agent", "user": label, "chat": chat}
        self._update_task_ui()

    def _insert_template(self, tool: str) -> None:
        cur = self.store.get(self.current_layer)
        lname = cur.name if cur else (next(iter(self.store.layers.values())).name
                                      if self.store.layers else "图层")
        other = next((l.name for l in self.store.layers.values() if l.name != lname), "边界")
        tpl = TOOL_TEMPLATES.get(tool, TOOL_LABEL_FALLBACK(tool))
        self.chat.input.setPlainText(tpl.replace("{L}", lname).replace("{O}", other))
        self.chat.input.setFocus()

    def add_online_map(self, cfg: dict) -> None:
        """登记一个在线底图图层，并放在图层栈最底部（底图不压住矢量）。"""
        from app.online_map import method_label, online_raster_info

        cfg = dict(cfg or {})
        info = online_raster_info(cfg)
        had_layers = bool(self.store.layers)
        lay = self.store.add_raster(
            info, str(cfg.get("name") or "在线地图"),
            source=str(cfg.get("url") or ""), op="online", online=cfg)
        # 新图层默认追加在列表尾部（图层面板里显示在最上面）。底图应该排在
        # 图层栈最下面，否则会盖住已有的地块 道路；这里把字典顺序调整一下。
        self.store.reorder([lay.id] + [lid for lid in self.store.layers if lid != lay.id])
        self.visible[lay.id] = True
        self.current_layer = lay.id
        self._push_undo({"kind": "add", "lids": [lay.id], "layers": [(lay.id, lay)]})
        self.refresh_layers(fit=not had_layers)
        self.chat.add_agent(
            f"已加载在线地图「{lay.name}」（{method_label(cfg.get('method'))}）。" 
            "它在图层面板里可以像普通底图一样显隐、缩放定位和删除。 ")
        self.set_status(f"已加载在线地图「{lay.name}。")
        self._persist_state()

    def on_send(self, text: str, display: str | None = None,
                _auto_tool_retry: bool = False) -> None:
        """处理一条用户输入。

        ``display`` 是给界面看的文本（默认跟 text 一样）。
        澄清场景下：发给模型的是「原始需求 + 问题的完整描述」，
        但界面上只需要显示用户点的那个选项，读起来才自然。
        """
        if not _auto_tool_retry:
            self._tool_rerun_inflight = False
        if self._clarify_answer is None:
            # 新提的需求：上一次澄清链里的「问了几遍」计数清零
            self._clarify_asked.clear()
        # 用户没点选项、直接在输入框回答：把旧问题卡落成“已回答”，
        # 下次恢复时不再是一张能点的过期待办。
        # 同时把「问题 + 这句回答」记成结构化澄清上下文；否则模型只看到
        # 「不需要要素」这种短句，不知道它在回答什么，就容易答非所问。
        pending = self._pending_clarify
        if pending is not None and self._clarify_answer is None:
            self._save_clarify_state(pending, "answered", None,
                                     "用户在输入框里回答了这个问题。")
            self._pending_clarify = None
            self._clarify_answer = {
                "question": str(pending.get("question") or ""),
                "options": list(pending.get("options") or []),
                "origin": str(pending.get("origin") or text),
                "answer": text, "answered": text,
            }
        self.chat.add_user(display if display is not None else text)
        sel_note = self._apply_selection_as_layer()
        cfg = load_cfg()
        current = self.current_layer
        if sel_note:
            # 让规划器/大模型知道现在有一层「只含选中的要素。
            text = f"（当前图层只包含我选中的 {sel_note} 个要素，下面的操作都作用于它）{text}"

        # ---------------------------------------------------------- @ 图层提及
        # 「对 @小区 做缓冲区」：@ 是*显式**指定，优先于当前选中图层。
        # 名字写错或指代不对，直接问用户，别猜。
        mention_ctx = ""
        mentions = resolve_mentions(parse_mentions(text), self.store)
        if mentions:
            amb = ambiguity_question(mentions)
            if amb is not None:
                # 刚才那一问用户已经答了一个具体图层名（问题卡的选项就是图层全名）：
                # 先拿答案把歧义落定，别再问一遍。不去认这一步的话，问句里那个
                # 「@短名字」永远对不上真实图层名，就会一直循环问同一个问题。
                answered = str((self._clarify_answer or {}).get("answer") or "")
                if answered and apply_choice(mentions, answered):
                    amb = ambiguity_question(mentions)
                if amb is not None:
                    asked = str((self._clarify_answer or {}).get("question") or "").strip()
                    if asked and asked == str(amb.get("question") or "").strip():
                        # 同一个歧义问第二遍了：停下来讲清楚，让用户点名，不再循环
                        names = "、".join(f"「{lay.name}」"
                                          for lay in (amb["mention"].candidates or [])[:4])
                        self.chat.add_agent(
                            f"还是没对上「{amb['mention'].name}」是哪一层（候选：{names}）。"
                            "在左侧图层列表点一下要用的那层，或用 @ 引用完整名字再说一次。")
                        return
                    # 有歧义，走澄清，让用户点选项
                    self._pending_clarify = {
                        "question": amb["question"],
                        "options": amb["options"],
                        "origin": text,
                    }
                    self.chat.add_clarify(amb["question"], amb["options"],
                                          self._on_clarify_picked)
                    return
            good = [m for m in mentions if m.resolved]
            if good:
                # 明确指定的图层优先当「当前图层。
                current = good[0].layer_id
                # @ 标记要去掉（模型看到 @ 会当成特段 token），
                # 但名字要留着 —— 规则引擎还得靠名字认图层。
                text = strip_mentions(text, mentions)
                # 单独告诉模型「用户点名了哪些图层」，它才不会换成相近的图层
                mention_ctx = mentions_note(mentions)
            else:
                # 全都没解析到：告诉用户，然后继续按原文走（可能是别的话题，
                text = strip_mentions(text, mentions)
                bad = not_found_note(mentions)
                if bad:
                    self.chat.add_agent(bad)
                    return
        # 澄清轮次：把上一轮的问题和这次的回答一起带给规划器，
        # 否则模型看到「道路」两个字，不知道用户到底想干什么。
        clarify_ctx = self._clarify_answer
        self._clarify_answer = None
        base_origin = str((clarify_ctx or {}).get("origin") or text)
        # history 里可能残留旧的澄清拼接块；内容字段也做一次统一，避免模型
        # 只拿到空 history 或指数级嵌套的用户消息。
        model_history = clean_history(self.history, limit=8)
        mem_parts: list[str] = []
        if self.memory is not None:
            try:
                summary = self.memory.summary(self.session_id)
            except Exception:                   # noqa: BLE001
                summary = ""
            if summary:
                mem_parts.append("会话摘要（用于延续当前任务）：\n" + summary[:1800])
            mem_ctx = self.memory.context(text)
            if mem_ctx:
                mem_parts.append(mem_ctx)
        mem_text = "\n\n".join(mem_parts)
        run_uid = f"run-{time.time_ns()}"
        # 这一轮的气泡/步骤都送回到发起的那个对话标签页（用户中途切走也不串）
        self._run_chats[run_uid] = self.chat
        # 不再读界面上的手动模式；交给 Platform 按任务复杂度自动路由。
        run_mode = "auto" if self.platform is not None else "workflow"
        if self.platform is not None:
            self.chat.set_mode_pending()
            try:
                ui = self.platform.store.config.setdefault("ui", {})
                ui["last_mode"] = "auto"
            except Exception:
                pass

        def job(token):
            self.planner.store = self.store
            # 「写一个算子：……」→ 走生成流程，不进规划器
            if self.planner.wants_new_operator(text):
                brief = self.planner.extract_operator_brief(text)
                res = {"op_gen": self.planner.gen_operator(brief, current, cfg),
                       "brief": brief, "group": "", "user": text,
                       "steps": [], "lines": [], "source": "gen", "note": ""}
                res["_run_uid"] = run_uid
                return res

            def on_event(kind: str, payload: dict) -> None:
                self.agent_event.emit(run_uid, kind, payload)

            # 统一起 Agent 闭环：闲聊 规划/执行/修复/澄清都在 run_agent 里
            confirm_enabled = (os.environ.get("GIS_AGENT_CONFIRM_STEPS", "1") != "0"
                               and cfg.get("confirm_steps", True) is not False)

            def confirm_step(info: dict):
                """后台执行线程等待主线程的确认弹窗。"""
                if token.is_set():
                    return ("cancel", "")
                gate = StepConfirmGate()
                self.agent_event.emit(run_uid, "confirm",
                                      {"gate": gate, "info": dict(info or {})})
                while not gate.wait(0.25):
                    if token.is_set():
                        return ("cancel", "")
                return (gate.action, gate.instruction)

            # 「多条候选选一条」（地名重名）走同一条跨线程通道。钩子装在本线程上
            # （threading.local），不影响主线程/其它任务。
            from app import place_lookup

            def ask_place(question: str, options: list):
                return self._ask_choice_sync(run_uid, question, options,
                                             token=token, title="选择地名")

            place_lookup.set_choice_hook(ask_place)
            try:
                if self.platform is not None:
                    try:
                        res = self.platform.run(
                            run_mode, text, store=self.store, planner=self.planner,
                            cfg=cfg, current=current, history=model_history,
                            on_event=on_event, cancel_token=token,
                            confirm_step=confirm_step if confirm_enabled else None,
                            memory_context=mem_text, clarify_context=clarify_ctx,
                            mention_context=mention_ctx,
                            allow_unconfirmed=not confirm_enabled,
                            last_mode=str(getattr(self, "_last_auto_mode", "") or ""))
                    except Exception as e:      # noqa: BLE001
                        if run_mode == "workflow":
                            raise
                        # 新模式失败时退回成熟的工作流，至少把这一轮需求做完；
                        # 错误原文留在 note 里，不让用户以为新模式静默成功了。
                        res = run_agent(self.store, self.planner, text, current, cfg,
                                        model_history, use_llm=is_ready(cfg),
                                        cancel_token=token, memory_context=mem_text,
                                        clarify_context=clarify_ctx,
                                        mention_context=mention_ctx,
                                        on_event=on_event,
                                        confirm_step=(confirm_step if confirm_enabled
                                                      else None))
                        res["note"] = ((res.get("note") or "") +
                                       f"\n自动模式运行失败，已回退工作流：{e}").strip()
                        res["mode"] = "workflow"
                        res["mode_fallback"] = "auto"
                else:
                    res = run_agent(self.store, self.planner, text, current, cfg,
                                    model_history, use_llm=is_ready(cfg),
                                    cancel_token=token, memory_context=mem_text,
                                    clarify_context=clarify_ctx,
                                    mention_context=mention_ctx,
                                    on_event=on_event,
                                    confirm_step=confirm_step if confirm_enabled else None)
            finally:
                place_lookup.clear_choice_hook()
            # 界面/落库保留用户实际看到的那句话；完整拼接文本只用于模型输入。
            res["user"] = display if display is not None else text
            res["_origin"] = base_origin
            res["_run_uid"] = run_uid
            res["source"] = res.get("planner") or "rule"
            # 模型请求写新算子 → 真的去写，然后把代码交给用户确认
            brief = res.get("new_operator")
            if brief:
                res["op_gen"] = self.planner.gen_operator(brief, current, cfg)
                res["brief"] = brief
            return res

        task = self.runtime.submit_run(job, kind="agent", label=text[:48],
                                       priority=PRIORITY_CHAT)
        self._task_handlers[task.id] = {"kind": "agent", "user": text,
                                        "chat": self.chat, "run_uid": run_uid}
        self._task_retry[task.id] = {"kind": "agent", "user": text}
        self._update_task_ui()

    def _on_task_event(self, task_id: str, event: str, payload) -> None:
        """主线程处理 TaskScheduler 事件。"""
        info = self._task_handlers.get(task_id) or {}
        chat = info.get("chat") or self.chat
        label = info.get("user") or ""
        task = self.tasks.get(task_id)
        if task is not None and task.run_id:
            self._last_run_id = task.run_id
        if event == "queued":
            self.set_status(f"任务排队中 · {label[:30]}")
        elif event == "started":
            self._exec_t0 = time.time()
            self._exec_timer.start()
            # 上一轮若异常中断，就地修改的旧数据还挂在 edit_log 上；
            # 丢掉，别让这一轮的撤销记录串到上一轮。
            self.store.take_edit_log()
            if info.get("kind") in ("agent", "opgen"):
                chat.add_typing()
                chat.set_typing_text("正在理解需求并生成计划…")
            self.set_status(f"正在执行 · {label[:30]}")
            self._update_task_ui()
        elif event == "cancel_requested":
            self.set_status("正在取消…（当前步骤跑完后停止）")
        elif event == "done":
            self._task_handlers.pop(task_id, None)
            kind = info.get("kind")
            if kind in ("agent", "opgen"):
                res = payload if isinstance(payload, dict) else {}
                self._on_plan_done(res, chat)
            elif kind == "export":
                try:
                    self._on_exported(Path(str(payload)))
                except Exception:
                    pass
            elif kind == "import":
                try:
                    self._on_loaded(payload)
                except Exception:
                    pass
            self._update_task_ui()
        elif event == "failed":
            self._task_handlers.pop(task_id, None)
            kind = info.get("kind")
            if kind in ("agent", "opgen"):
                self._on_plan_failed(str(payload or "任务失败"), chat)
            elif kind == "import":
                self._on_load_failed(str(payload or "载入失败"))
            else:
                self._set_busy(False)
                self._error("任务失败", str(payload or ""))
            self._update_task_ui()
        elif event == "cancelled":
            self._task_handlers.pop(task_id, None)
            chat.remove_typing()
            chat.set_tool_activity("", False)
            uid = self._active_plan_uid
            if uid:
                card = self._live_plans.pop(uid, None)
                self._live_thinking.pop(uid, None)
                if card is not None:
                    try:
                        card.fail("已取消")
                    except Exception:
                        pass
                self._active_plan_uid = ""
            kind = info.get("kind")
            if kind in ("agent", "opgen"):
                chat.add_agent("已取消当前任务。已生成的图层会保留。")
            self._run_chats.pop(str(info.get("run_uid") or ""), None)
            self.set_status("已取消")
            self._update_task_ui()

    def _update_task_ui(self) -> None:
        active = self.tasks.active_task
        pending = self.tasks.pending_count
        if active or pending:
            self.st_task_cancel.show()
            self.st_task_cancel.setEnabled(bool(active))
            extra = f"（排队 {pending}）" if pending else ""
            if active is not None:
                self.st_msg.setText(f"执行中{extra} · {active.label[:28]}")
            else:
                self.st_msg.setText(f"排队中{extra}")
        else:
            self.st_task_cancel.hide()
        try:
            self.chat.set_background_tasks(
                int(self.tasks.running_count), int(self.tasks.pending_count))
        except Exception:
            pass
        # 「有没有后台任务在跑」统一由调度器状态决定：
        # 队列里还有任务时不能把 busy 清掉，否则老代码（载入/清空/工具栏）
        # 会在任务还没跑完时就解除防护。
        busy = bool(active or pending)
        if busy != self._busy:
            self._set_busy(busy)
        # 地图顶部的任务通知同步刷新
        try:
            if getattr(self, "task_notice", None) is not None:
                self.task_notice.refresh()
        except Exception:
            pass
        if not busy:
            try:
                if getattr(self, "workspace", None) is not None:
                    self.workspace.refresh()
            except Exception:
                pass

    def _cancel_task(self, task_id: str) -> None:
        """任务中心的「取消」。"""
        task = self.tasks.get(task_id)
        if task is None:
            return
        pending = self._pending_confirm
        if pending is not None:
            gate, dlg = pending
            try:
                gate.resolve("cancel", "")
            except Exception:
                pass
            try:
                dlg.reject()
            except Exception:
                pass
            self._pending_confirm = None
        if task.status == "running":
            self.set_status("正在取消：当前步骤跑完后停止")
        self.runtime.cancel(task_id)
        self._update_task_ui()

    def _retry_task(self, task_id: str) -> None:
        """任务中心的「重试」：用同样的输入重新排一次。

        任务结束后 ``_task_handlers`` 会被清掉，所以重试所需的输入
        单独记在 ``_task_retry`` 里，直到用户主动重试或关窗。
        """
        info = self._task_retry.get(task_id) or self._task_handlers.get(task_id) or {}
        kind = info.get("kind")
        user = info.get("user") or ""
        self._task_handlers.pop(task_id, None)
        self._task_retry.pop(task_id, None)
        if kind == "agent" and user:
            self.on_send(user)
        elif kind == "opgen":
            self._run_operator_gen(user or "生成工具")
        else:
            self.set_status("这个任务不能直接重试，请重新操作一次")

    def _show_task_log(self, task_id: str) -> None:
        """任务中心的「日志」：展示这次 run 的完整事件流。"""
        if self.agent_db is None:
            self.set_status("这次运行没有可回放的日志")
            return
        run_id = ""
        task = self.tasks.get(task_id)
        if task is not None:
            run_id = task.run_id or ""
        if not run_id:
            # 任务已经不在内存里了（重启后），退而求其次找最近一次运行
            runs = self.agent_db.list_recent_runs(self.session_id, limit=50)
            run_id = runs[0].id if runs else ""
        if not run_id:
            self.set_status("这次运行没有可回放的日志")
            return
        try:
            events = self.agent_db.list_events(run_id)
            steps = self.agent_db.list_steps(run_id)
        except Exception:
            events, steps = [], []
        if not events and not steps:
            self.set_status("这次运行没有可回放的日志")
            return
        lines: list[str] = []
        if steps:
            lines.append("— 步骤 —")
            for s in steps:
                lines.append(f"{s.ordinal + 1}. {s.tool} [{s.status}] {s.message}")
        if events:
            lines.append("— 事件 —")
            for e in events:
                payload = e.payload or {}
                extra = payload.get("error") or payload.get("tool") or ""
                lines.append(f"{e.seq}. {e.type}" + (f"  {extra}" if extra else ""))
        dlg = QDialog(self)
        dlg.setWindowTitle("运行日志")
        dlg.resize(640, 460)
        vl = QVBoxLayout(dlg)
        edit = QPlainTextEdit()
        edit.setReadOnly(True)
        edit.setPlainText("\n".join(lines))
        vl.addWidget(edit)
        btn = QPushButton("关闭")
        btn.clicked.connect(dlg.accept)
        vl.addWidget(btn, 0, Qt.AlignRight)
        dlg.exec()

    def _cancel_active_task(self) -> None:
        task = self.tasks.active_task
        if task is None:
            return
        self.tasks.cancel(task.id)
        self.st_task_cancel.setEnabled(False)
        self.st_task_cancel.setText("正在停止…")
        self.set_status("正在取消：当前步骤跑完后停止")
        QTimer.singleShot(3000, lambda: self.st_task_cancel.setText("停止任务"))

    def _handle_step_confirm(self, payload: dict) -> None:
        """在主线程弹窗确认一步，后台 run_plan 线程在 gate 上等待。"""
        gate = payload.get("gate")
        info = payload.get("info") or {}
        if not isinstance(gate, StepConfirmGate) or gate.event.is_set():
            return
        if self._confirm_dialog is not None:
            gate.resolve("cancel", "")
            return
        idx = int(info.get("index") or 0)
        label = str(info.get("label") or info.get("tool") or "")
        self.set_status(f"等待确认 · 第 {idx + 1} 步 · {label}")
        dlg = StepConfirmDialog(info, self)
        self._confirm_dialog = dlg
        self._pending_confirm = (gate, dlg)
        try:
            accepted = dlg.exec()
        finally:
            self._confirm_dialog = None
            self._pending_confirm = None
        if gate.event.is_set():
            return
        if accepted == QDialog.Accepted:
            gate.resolve(dlg.action, dlg.instruction())
        else:
            gate.resolve("cancel", "")

    def _handle_choice(self, payload: dict) -> None:
        """主线程弹「多条里选一条」，后台（地名查询）线程在 gate 上等结果。"""
        gate = payload.get("gate")
        if not isinstance(gate, ChoiceGate) or gate.event.is_set():
            return
        question = str(payload.get("question") or "选一个：")
        options = payload.get("options") or []
        title = str(payload.get("title") or "选择一条")
        self.set_status(question[:60])
        dlg = ChoiceDialog(question, options, self, title=title)
        try:
            accepted = dlg.exec()
        finally:
            dlg.deleteLater()
        if gate.event.is_set():
            return
        gate.resolve(dlg.index() if accepted == QDialog.Accepted else None)

    def _ask_choice_sync(self, run_uid: str, question: str, options: list,
                         token=None, title: str = "选择一条") -> int | None:
        """后台线程用：把问题发给主线程弹窗，等用户点完再继续。"""
        if token is not None and token.is_set():
            return None
        gate = ChoiceGate()
        self.agent_event.emit(run_uid, "choice",
                              {"gate": gate, "question": question,
                               "options": list(options or []), "title": title})
        while not gate.wait(0.25):
            if token is not None and token.is_set():
                return None
        return gate.index

    def _on_agent_event(self, uid: str, kind: str, payload) -> None:
        """后台 Agent 的规划/步骤流事件（主线程执行）。"""
        chat = self._chat_for_uid(uid)
        payload = payload if isinstance(payload, dict) else {}
        if kind == "confirm":
            self._handle_step_confirm(payload)
            return
        if kind == "choice":
            self._handle_choice(payload)
            return
        if kind == "mode":
            label = str(payload.get("mode_label") or payload.get("mode") or "")
            agent = str(payload.get("agent") or "")
            reason = str(payload.get("mode_reason") or "")
            auto = bool(payload.get("auto"))
            prefix = "自动选择 · " if auto else ""
            chat.set_typing_text(
                f"{prefix}{label}模式 · {agent or '智能体'} 正在规划…")
            if auto:
                chat.show_mode(str(payload.get("mode") or ""), reason)
                chat.add_trace(
                    f"自动选择 · {label}模式" + (f" · {reason}" if reason else ""))
            else:
                chat.add_trace(f"智能体 · {agent or '默认'} · {label}模式")
            self.set_status(f"{prefix}{label}模式 · 正在理解需求")
            return
        if kind == "milestones":
            items = payload.get("milestones") or []
            if items:
                chat.add_trace("拆出 %d 个里程碑 · %s" % (
                    len(items), " [".join(str(m.get("title") or "") for m in items)))
            note = str(payload.get("note") or "")
            if note:
                chat.add_trace(note[:300])
            return
        if kind == "thought":
            text = str(payload.get("text") or "").strip()
            if text:
                chat.add_trace(f"思考 · {text[:300]}")
            return
        if kind == "thinking":
            # 推理模型的思考过程：对话里给一块可折叠的「思考过程」，
            # 轨迹页仍旧留一行摘要（排查时按时间线看更清楚）。
            text = str(payload.get("text") or "").strip()
            if not text:
                return
            card = self._live_thinking.get(uid)
            if card is None:
                card = chat.add_thinking(text)
                self._live_thinking[uid] = card
            else:
                card.append(text)
            chat.add_trace(f"思考过程 · {len(text)} 字")
            return
        if kind == "replanned":
            items = payload.get("milestones") or []
            chat.add_trace("重规划剩余工作 · %d 个里程碑" % len(items))
            return
        if kind == "tool":
            title = str(payload.get("title") or payload.get("name") or "工具")
            status = str(payload.get("status") or "")
            msg = str(payload.get("message") or "")
            if status == "running":
                chat.set_tool_activity(title, True)
                chat.add_trace(f"调用工具 · {title}")
            elif status in ("ok", "error", "denied", "skip"):
                chat.set_tool_activity("", False)
                verb = {"ok": "完成", "error": "失败", "denied": "被拒绝",
                        "skip": "跳过"}.get(status, status)
                chat.add_trace(f"{verb} · {title}" + (f" · {msg[:160]}" if msg else ""))
                self._update_chat_metrics()
            return
        if kind == "run_finished":
            status = str(payload.get("status") or "")
            if status in ("failed", "cancelled"):
                self.set_status("本轮运行结束" + ("（失败）" if status == "failed" else "（已取消）"))
            return
        if kind == "milestone":
            idx = int(payload.get("index") or 0)
            title = str(payload.get("title") or "里程碑")
            status = str(payload.get("status") or "")
            card = self._live_plans.get(uid)
            if card is not None and uid in self._milestone_uids:
                try:
                    card.update_step(idx, {
                        "tool": "milestone", "label": title,
                        "detail": str(payload.get("objective") or ""),
                        "status": status,
                        "message": str(payload.get("error") or ""),
                    })
                except Exception:
                    pass
            if status == "running":
                total = int(payload.get("total") or 0)
                chat.set_typing_text(
                    f"长规划 · 里程碑 {idx + 1}/{total}：{title}")
                self.set_status(f"长规划 · {idx + 1}/{total} · {title[:24]}")
                chat.add_trace(f"里程碑 {idx + 1}/{total} · {title}")
            elif status in ("done", "failed", "replanned"):
                verb = {"done": "完成", "failed": "失败", "replanned": "已重规划"}[status]
                tail = str(payload.get("error") or "")
                chat.add_trace(f"里程碑{verb} · {title}" +
                                    (f" · {tail[:120]}" if tail else ""))
            return
        if kind == "plan":
            plan = payload.get("plan") or []
            if not plan:
                return
            milestone_mode = (payload.get("mode") == "long_plan"
                              or bool(payload.get("milestone_mode")))
            card = PlanCard(plan, str(payload.get("source") or ""), self,
                            title_text="里程碑计划" if milestone_mode else "工具调用计划")
            self._live_plans[uid] = card
            self._active_plan_uid = uid
            if milestone_mode:
                self._milestone_uids.add(uid)
            chat.remove_typing()
            chat.add_plan(card)
            chat.add_trace(
                ("里程碑计划 · " if milestone_mode else "规划完成 · ")
                + " [".join(str(s.get("label") or s.get("tool") or "")
                            for s in plan)
            )
            self.set_status(f"{'里程碑' if milestone_mode else '计划'}已生成 · "
                            f"{len(plan)} 步，开始执行")
            self._update_chat_metrics()
        elif kind == "step":
            # 长规划的计划卡放的是里程碑，工具步骤只在轨迹里展示，
            # 否则步骤 index 会把里程碑行覆盖掉。
            if uid not in self._milestone_uids:
                card = self._live_plans.get(uid)
                if card is not None:
                    try:
                        card.update_step(int(payload.get("index") or 0), payload)
                    except Exception:
                        pass
            status = str(payload.get("status") or "")
            label = str(payload.get("label") or payload.get("tool") or "工具")
            if status == "running":
                chat.set_tool_activity(label, True)
                chat.add_trace(f"调用工具 · {label}")
            elif status == "confirm":
                chat.set_tool_activity(f"等待确认 · {label}", True)
                chat.add_trace(f"等待确认 · {label}")
            elif status in ("ok", "parent", "error", "spec", "cancelled"):
                chat.set_tool_activity("", False)
                tail = str(payload.get("message") or "")
                verb = {"ok": "完成", "parent": "完成", "error": "失败",
                        "spec": "跳过", "cancelled": "已取消"}.get(status, "完成")
                chat.add_trace(
                    f"{verb} · {label}"
                    + (f" · {tail[:120]}" if tail else ""))
                self._update_chat_metrics()

    def _update_chat_metrics(self) -> None:
        """Harness 底栏：轮数 / 步数 / tok/s / 总 token / 缓存命中 / 上下文占比。"""
        turns = steps = 0
        secondary = self.chat is not getattr(self, "_default_chat", None)
        if (self.persist and self.agent_db is not None and self.session_id
                and not secondary):
            try:
                turns = self.agent_db.count_user_messages(self.session_id)
                steps = self.agent_db.count_session_steps(self.session_id)
            except Exception:
                pass
        else:
            turns = sum(1 for m in self.history if m.get("role") == "user")
        stats = getattr(self.planner, "llm_stats", {}) or {}
        pt = int(stats.get("prompt_tokens") or 0)
        ct = int(stats.get("completion_tokens") or 0)
        secs = float(stats.get("seconds") or 0)
        cache = int(stats.get("cache_hit_tokens") or 0)
        tok_s = (ct / secs) if secs > 0 else 0.0
        cache_pct = (cache / pt * 100.0) if pt > 0 else None
        ctx = min(100.0, (pt + ct) / 128000.0 * 100.0) if (pt + ct) else 0.0
        self.chat.set_stats(turns, steps, tok_s, pt + ct, cache_pct, ctx)

    def toggle_chat_panel(self, show: bool | None = None, save: bool = True) -> None:
        """收起 / 展开右侧对话面板。

        和左栏那些开关同一套手感：`show=True/False` 指定状态，不传就取反。
        收起后地图吃满整行，右缘留一条通高的「对话」竖条点回来；
        状态写进本地设置，下次打开保持。
        """
        panel = getattr(self, "chat_panel", None)
        if panel is None:
            return
        want = (not panel.isVisible()) if show is None else bool(show)
        panel.setVisible(want)
        handle = getattr(self, "chat_handle", None)
        if handle is not None:
            handle.setVisible(want)
        switch = getattr(self, "chat_switch", None)
        if switch is not None:
            switch.blockSignals(True)
            switch.setChecked(want)
            switch.blockSignals(False)
        self._sync_min_window_width()
        if save:
            try:
                cfg = load_cfg()
                cfg["chat_panel_hidden"] = not want
                save_cfg(cfg)
            except Exception:      # noqa: BLE001
                pass
        if getattr(self, "st_msg", None) is not None:   # 构造期还没有状态栏
            self.set_status("已展开对话面板" if want
                            else "已收起对话面板，可通过顶栏「助手」开关展开")


    def _take_thinking(self, uid: str) -> str:
        """取走本轮累积的思考过程文本（对话里的卡片保留显示）。"""
        card = self._live_thinking.pop(uid, None)
        try:
            return str(card.text()) if card is not None else ""
        except Exception:
            return ""

    def _finish_live_plan(self, uid: str, failed: bool = False,
                          cancelled: bool = False) -> None:
        card = self._live_plans.pop(uid, None)
        # 思考卡已经显示在对话里，只是不再接受这一轮的后续追加
        self._live_thinking.pop(uid, None)
        if card is not None:
            try:
                if cancelled:
                    card.fail("用户取消")
                else:
                    card.finish(failed=failed)
            except Exception:
                pass
        if self._active_plan_uid == uid:
            self._active_plan_uid = ""

    def _tick_exec(self) -> None:
        """每秒刷一次「正在执行… Ns」，让长算子看起来是在干活而不是卡死。"""
        if not self.tasks.running_count:
            self._exec_timer.stop()
            return
        sec = int(time.time() - self._exec_t0)
        self.chat.set_typing_text(f"正在理解需求并生成计划… {sec}s")
        self.set_status(f"Agent 正在执行… {sec}s")

    def _show_clarify(self, clarify: dict, origin: str, res: dict) -> None:
        """渲染澄清问题，让用户点选项回答，然后带着答案重新规划。

        这一步是「大模型负责理解自然语言」的关键闭环：
        模型发现图层/字段有歧义时不该硬猜，而是把选择权交回用户；
        用户点完，模型拿到「原始需求 + 用户的回答」重新出计划。
        """
        question = str(clarify.get("question") or "需要确认一下：")
        options = [str(o) for o in (clarify.get("options") or []) if str(o).strip()]
        # 同一个问题反复问 = 死循环（用户点了选项，又拿着同样的信息问一遍）。
        # 第二遍还问得出，说明答案没被当回事：不再往对话里堆卡片，停下来讲清楚。
        key = (question.strip(), tuple(o.strip() for o in options))
        self._clarify_asked[key] = int(self._clarify_asked.get(key, 0)) + 1
        if self._clarify_asked[key] > 2:
            self._pending_clarify = None
            self.set_status("等你补充信息")
            self.chat.add_agent(
                "这个问题已经问过两遍、答案也给了，还是回到同一问，先停在这里。"
                "换个说法描述一下要做什么，或在左侧图层列表里点选要用的图层。")
            return
        self._pending_clarify = {"question": question, "options": options,
                                 "origin": origin}
        self.chat.add_clarify(question, options, self._on_clarify_picked)
        msg = self._remember(origin, question, clarify={
            "question": question, "options": options,
            "state": "open", "chosen": None, "note": "",
        }, thinking=str(res.get("thinking") or "") or None)
        if msg is not None:
            self._pending_clarify["message_id"] = msg.id
        self.set_status("需要你确认一下")
        self._refresh_planner_state(res.get("source"))

    def _save_clarify_state(self, pending: dict, state: str,
                            chosen: str | None = None, note: str = "") -> None:
        mid = str(pending.get("message_id") or "")
        if not (mid and self.persist and self.agent_db is not None):
            return
        try:
            self.agent_db.update_part(mid, "clarify", {
                "question": str(pending.get("question") or ""),
                "options": list(pending.get("options") or []),
                "state": state, "chosen": chosen, "note": note,
            })
        except Exception:
            pass

    def _on_clarify_picked(self, option: str) -> None:
        """用户点了某个澄清选项：把答案送回 Agent 重新规划。"""
        pending = self._pending_clarify or {}
        self._save_clarify_state(pending, "picked", option,
                                 "已选好，按这个答案继续。")
        self._pending_clarify = None
        origin = pending.get("origin") or ""
        question = pending.get("question") or ""
        # 答案本身要完整——只发「道路」模型不知道是在回答哪一个问题，
        # 所以把「原始需求+ 刚才问的 + 用户的回答」拼成一条完整指令，
        # 并把结构化的澄清上下文一起交给规划器。
        if origin:
            text = clarify_prompt(origin, question, option)
        else:
            text = option
        self._clarify_answer = {
            "question": question, "options": pending.get("options") or [],
            "origin": origin, "answer": option, "answered": option,
        }
        # 界面只显示用户点的那个选项；发给模型的是拼好的完整上下文。
        # （on_send 内部会 add_user，这里别重复 add。）
        self.on_send(text, display=option)

    def _on_plan_done(self, res: dict, chat: "ChatPanel | None" = None) -> None:
        chat = chat or self._chat_for_uid(str(res.get("_run_uid") or ""))
        self._exec_timer.stop()
        chat.remove_typing()
        chat.set_tool_activity("", False)
        # 注意：这里不直接 _set_busy(False)——队列里可能还有别的任务，
        # busy 状态统一用_update_task_ui() 按调度器状态维护。
        user = res.get("user") or ""
        steps = res.get("steps") or []
        lines = res.get("lines") or []
        uid = str(res.get("_run_uid") or "")
        # 思考过程已经以卡片形式显示在对话里了；这里取走文本，落库供重启回放。
        thinking = self._take_thinking(uid)
        res["thinking"] = thinking
        actual_mode = str(res.get("mode") or "")
        if actual_mode:
            self._last_auto_mode = actual_mode
            chat.show_mode(actual_mode, str(res.get("mode_reason") or ""))
            try:
                if self.platform is not None:
                    self.platform.store.config.setdefault("ui", {})[
                        "last_mode"] = actual_mode
            except Exception:                   # noqa: BLE001
                pass
        else:
            # 写算子等旁路没有走模式运行时，别把「正在判断…」留在输入框上。
            chat.reset_mode()
        plan_state = None
        if uid:
            # 先把计划卡最终状态取下来，再 _finish_live_plan() 把它件 live 表里摘掉，
            # 否则重启后只剩结果文字，看不到「哪一步失败了」。
            live = self._live_plans.get(uid)
            if live is not None:
                try:
                    plan_state = live.to_state()
                except Exception:
                    plan_state = None
            self._finish_live_plan(
                uid, failed=any(s.get("status") in ("error", "failed") for s in steps),
                cancelled=bool(res.get("cancelled")))
        self._milestone_uids.discard(uid)

        # 把这次运行的步骤落库（可回放，
        self._record_run_steps(res, steps)

        # 先抽取记忆（偏好/图层事实/工作流），再展示结果
        if self.memory is not None and res.get("op_gen") is None:
            try:
                self.memory.observe_turn(user, res, session_id=self.session_id)
            except Exception:
                pass
            # 消息够了就压缩一次会话摘要
            try:
                self.memory.maybe_summarize(self.session_id)
            except Exception:
                pass

        # 生成算子：先给用户看代码，确认后才入库
        if res.get("op_gen") is not None:
            # 模型先解释了「为什么要新写算子」，把这段话也显示出来，
            # 否则用户只看到一个代码弹窗，不知道这是回应他的哪个诉求。
            why = (res.get("reply") or "").strip()
            if why:
                chat.add_agent(why)
            if res.get("rerun"):
                chat.add_agent(
                    "现有工具库没有能直接完成这个任务的工具；已生成一个新工具。"
                    "请检查下面的代码，确认是否保存这个工具；保存后会自动用它重跑原任务。")
            self._handle_operator_gen(
                res.get("op_gen") or {}, res.get("brief") or user,
                group=res.get("group") or "", rerun=res.get("rerun") or "")
            return

        # 纯对话 澄清：直接回一句，不进步骤卡片
        if res.get("chat"):
            reply = res["chat"]
            chat.add_agent(reply)
            self._remember(user, reply, thinking=thinking or None)
            self._refresh_planner_state(res.get("source"))
            return

        # 澄清：把问题 + 可点选项渲染出来，用户点一下就带答案重新规则
        clarify = res.get("clarify")
        if clarify:
            self._show_clarify(clarify, str(res.get("_origin") or user), res)
            return

        if not steps:
            reply = (res.get("reply") or res.get("note") or "").strip()
            # 大模型 解析器给了自然语言说明就用它，别再甩模板
            reply = reply or ("这句我还拆不出可执行的步骤。可以这样描述：\n"
                              "· 对「图层名」做 500 米缓冲区\n"
                              "· 用「边界」裁剪「地块」\n"
                              "· 按「类型」融合后统计各类面积")
            # 大模型*出过错*（超时 额度/返回不合法）但规则引擎兜住了，
            # 要如实告诉用户「这次走的是规则引擎」，否则用户会以不
            # 自然语言理解成功，下一次换个说法就又不灵了。
            # 注意：只能用 llm_error 判定 —— note 既可能是错误，
            # 也可能是模型给的正常回复，不能一概当成错误提示。
            # reply 里通常已经带着错误原文（run_agent 把 note 拼进去了），
            # 所以只在没包含时才补，避免同一句话说两遍。
            err = (res.get("llm_error") or "").strip()
            if err and res.get("source") != "llm" and err not in reply:
                reply = f"（{err}）\n{reply}"
            chat.add_agent(reply)
            self._remember(user, reply, thinking=thinking or None)
            self._refresh_planner_state(res.get("source"))
            return
        err = sum(1 for s in steps if s.get("status") == "error")
        head = f"执行了 {len(steps)} 步" + (f"，其中 {err} 步失败" if err else "，全部成功") + "。"
        body = "\n".join(f"{i + 1}. {l}" for i, l in enumerate(lines))
        text = res.get("reply") or ((res.get("note") + "\n" if res.get("note") else "") + head + "\n" + body)
        chat.add_agent(text, steps)
        self._remember(user, text, steps=steps, plan=plan_state,
                       thinking=thinking or None)

        changed = [s["layer"] for s in steps if s.get("layer")]
        created = [s["layer"] for s in steps
                   if s.get("layer") and not s.get("edited")]
        if created:
            acts = [(m["id"], self.store.get(m["id"])) for m in created]
            acts = [(lid, lay) for lid, lay in acts if lay is not None]
            if acts:
                self._push_undo({"kind": "add", "lids": [lid for lid, _ in acts], "layers": acts})
        # 就地修改（修复/字段计算/投影…）：原图层被改了，旧数据进撤销栈，
        # 地图的渲染缓存要丢掉，否则画面上还是老几何。
        edits = self.store.take_edit_log()
        if edits:
            self._push_undo({"kind": "edit", "items": edits})
            for it in edits:
                self.map.drop_cache(it["id"])
        if changed:
            self.current_layer = changed[-1]["id"]
        self.refresh_layers()
        # highlight 算子只改 store 里的高亮集合，不产新图层 —— 
        # 这里把集合同步到地图，让用户真的看到高亮。
        self._sync_highlight_to_map()
        located = self._sync_locate_to_map()
        if changed:
            self.map.fit_layer(changed[-1]["id"])
        gdb_step = next((s for s in steps
                         if s.get("tool") == "export_gdb"
                         and (s.get("data") or {}).get("path")), None)
        if gdb_step is not None:
            gone = Path(gdb_step["data"]["path"])
            self.set_status(f"已导出 {gdb_step['data'].get('count', 1)} 个图层 → {gone.name}")
        elif created:
            self.set_status(f"完成 {len(steps)} 步，生成 {len(created)} 个图层")
        elif edits:
            self.set_status(f"完成 {len(steps)} 步，就地修改「{edits[-1]['name']}」"
                            "（可撤销）")
        elif changed:
            self.set_status(f"完成 {len(steps)} 步，更新 {len(changed)} 个图层")
        elif located:
            self.set_status(f"已定位到 {located}")
        else:
            n = self.map.highlight_set_count()
            if n:
                self.set_status(f"完成 {len(steps)} 步，高亮 {n} 个要素")
            else:
                self.set_status(f"完成 {len(steps)} 步")
        self._refresh_planner_state(res.get("source"))
        self._update_chat_metrics()
        self._run_chats.pop(uid, None)

    def _sync_highlight_to_map(self) -> None:
        """把 store 里的高亮集合同步到地图视图。"""
        try:
            self.map.clear_highlight_set()
            for lid, (idx, color) in (self.store.highlights or {}).items():
                if idx:
                    self.map.set_highlight_set(lid, idx, color)
        except Exception:
            pass

    def _sync_locate_to_map(self) -> str:
        """把 store 里的地名定位同步到地图：插标记（必要时把视图移过去）。

        只在**本次运行真的定位过**（locate_seq 变了）时移动视图，否则用户
        手动平移缩放后，下一轮随便什么操作都会把视图拽回去。
        返回定位到的地名（给状态栏用）；没定位就返回空串。
        """
        info = getattr(self.store, "locate", None)
        try:
            seq = int(getattr(self.store, "locate_seq", 0) or 0)
        except (TypeError, ValueError):
            seq = 0
        fresh = bool(info) and seq != int(getattr(self, "_locate_seq", 0) or 0)
        try:
            self.map.set_locate(info)
            if fresh:
                self.map.focus_locate()
        except Exception:
            return ""
        if seq:
            self._locate_seq = seq
        if not info:
            return ""
        return str(info.get("hierarchy") or info.get("name") or "")

    def _record_run_steps(self, res: dict, steps: list[dict]) -> None:
        """把这次运行的步骤写进 DB（steps 表 + step.finished 事件）。

        找不到对应 run 时静默跳过——持久化是加分项，不该因为它让主流程失败。
        """
        if self.agent_db is None or not steps:
            return
        run_id = res.get("run_id") or self._last_run_id
        if not run_id:
            return
        try:
            for s in steps:
                layer = s.get("layer") or {}
                self.runtime.record_step(run_id, {
                    "tool": s.get("tool") or "",
                    "args": s.get("args") or {},
                    "message": s.get("message") or "",
                    "warnings": s.get("warnings") or [],
                    "data": s.get("data") or {},
                    "layer": layer.get("id") if isinstance(layer, dict) else None,
                }, status=str(s.get("status") or "ok"))
        except Exception:
            pass

    def _on_plan_failed(self, msg: str, chat: "ChatPanel | None" = None) -> None:
        chat = chat or self.chat
        self._exec_timer.stop()
        chat.remove_typing()
        chat.set_tool_activity("", False)
        uid = self._active_plan_uid
        if uid:
            card = self._live_plans.pop(uid, None)
            self._live_thinking.pop(uid, None)
            if card is not None:
                try:
                    card.fail(msg)
                except Exception:
                    pass
            self._active_plan_uid = ""
        self._set_busy(False)
        chat.add_agent(f"执行出错：{msg}")
        self.set_status("出错")
        for _uid, _panel in list(self._run_chats.items()):
            if _panel is chat:
                self._run_chats.pop(_uid, None)

    # ================================================================== 其它动作
    def locate_layer(self, layer_id: str) -> None:
        self.current_layer = layer_id
        self.refresh_layers()
        self.map.fit_layer(layer_id)

    def open_table(self, layer_id: str) -> None:
        lay = self.store.get(layer_id)
        if lay is None:
            return
        if getattr(lay, "is_raster", False):
            # 栅格没有属性表，但有元信息；给个直接的说明比弹空表好
            if getattr(lay, "online", None):
                from app.online_map import method_label
                cfg = lay.online
                extras = []
                params = cfg.get("params") or {}
                headers = cfg.get("headers") or {}
                if isinstance(params, dict) and params:
                    extras.append(f"自定义参数：{len(params)} 项")
                if isinstance(headers, dict) and headers:
                    extras.append(f"自定义请求头：{len(headers)} 项")
                if cfg.get("token"):
                    token_key = str(cfg.get("token_key") or "").strip()
                    extras.append("Token：已配置" +
                                  (f"（参数名 {token_key}）" if token_key else ""))
                extra_text = ("\n" + "\n".join(extras)) if extras else ""
                display_url = str(cfg.get("url") or "")
                token_value = str(cfg.get("token") or "")
                if len(token_value) >= 4:
                    # 用户若把 Token 直接写进地址，信息框里也不露出明文。
                    # 太短的值不做替换，避免把地址里的普通字符全打成星号。
                    display_url = display_url.replace(token_value, "***")
                QMessageBox.information(
                    self, f"在线地图 · {lay.name}",
                    f"加载方式：{method_label(cfg.get('method'))}\n"
                    f"地址：{display_url}\n"
                    f"坐标系：{lay.info.crs_name}{extra_text}\n\n"
                    "在线底图由网络瓦片/服务实时渲染，没有本地属性表。 ")
                return
            i = lay.info
            QMessageBox.information(
                self, f"栅格信息 · {lay.name}",
                f"尺寸：{i.width} × {i.height} 像元\n"
                f"波段：{i.bands}（{(i.dtypes or [''])[0]}）\n"
                f"坐标系：{i.crs_name}\n"
                f"范围：{tuple(round(v, 4) for v in (i.bounds or ()))}\n"
                f"驱动：{i.driver}\n"
                f"概览：{('、'.join(str(x) for x in (i.overviews or ())) or '无')}\n\n"
                "栅格没有属性表。 ")
            return

        def pick(pos_idx: int) -> None:
            # 点表格一行：地图上高亮该要素并缩放到它
            self.map.set_select_target(layer_id)
            self.map.highlight_feature(layer_id, pos_idx)
            self.map.zoom_to_feature(layer_id, pos_idx)
            self.set_status(f"「{lay.name}」第 {pos_idx + 1} 个要素")

        self._table_dlg = TableDialog(lay, self, on_pick=pick)
        self._table_dlg.exec()
        self._table_dlg = None

    def _export_raster(self, lay) -> None:
        """栅格导出 = 复制原始文件（不支持重投影/裁剪导出）。"""
        if getattr(lay, "online", None):
            self.chat.add_agent(
                f"「{lay.name}」是在线地图，没有本地原文件可导出；"
                "可以用「导出当前视图」保存屏幕上的画面。 ")
            self.set_status("在线地图不支持导出原文件")
            return
        src = Path(lay.info.path)
        default = str(Path.home() / src.name)
        path, _ = QFileDialog.getSaveFileName(self, "导出栅格", default,
                                              f"*{src.suffix}")
        if not path:
            return
        dest = Path(path if path.lower().endswith(src.suffix.lower()) else path + src.suffix)
        try:
            shutil.copyfile(src, dest)
            # 金字塔是单独的外部文件；不一起复制，导出的图会丢失加速结果
            ovr = Path(str(src) + ".ovr")
            if ovr.is_file():
                shutil.copyfile(ovr, Path(str(dest) + ".ovr"))
        except Exception as e:  # noqa: BLE001
            self._error("导出失败", str(e))
            return
        self.set_status(f"已导出栅格：{dest.name}")
        self.chat.add_agent(f"栅格已导出到 {dest}")

    def export_layer(self, layer_id: str, fmt: str | None = None) -> None:
        lay = self.store.get(layer_id)
        if lay is None:
            return
        if getattr(lay, "is_raster", False):
            self._export_raster(lay)
            return
        if fmt is None:
            menu = QMenu(self)
            for label, f in (("GeoJSON (.geojson)", "geojson"), ("GeoPackage (.gpkg)", "gpkg"),
                             ("Esri FileGDB (.gdb)", "gdb"),
                             ("Shapefile (.zip)", "shp"), ("CSV 属性表 (.csv)", "csv")):
                menu.addAction(label, lambda _=False, ff=f: self.export_layer(layer_id, ff))
            menu.exec(self.map.mapToGlobal(self.map.rect().center()))
            return
        fmt = str(fmt or "").lstrip(".").lower()
        fmt = {"chip": "shp", "zip": "shp", "filegdb": "gdb"}.get(fmt, fmt)
        ext = {"geojson": ".geojson", "gpkg": ".gpkg", "gdb": ".gdb",
               "shp": ".zip", "csv": ".csv"}.get(fmt)
        if ext is None:
            return
        default = str(Path.home() / f"{lay.name}{ext}")
        path, _ = QFileDialog.getSaveFileName(self, "导出图层", default,
                                              f"*{ext}")
        if not path:
            return
        dest = Path(path if path.lower().endswith(ext) else path + ext)

        def job(token):
            # 只读任务：拿一件 gdf 快照，和 Agent 任务并发跑也不会互相污染
            gdf = lay.gdf
            token.raise_if_cancelled()
            return write_layer_file(gdf, lay.name, fmt, dest)

        # 导出走调度器：分析中也能排队，不会覆盖_worker 导致线程崩溃
        task = self.runtime.submit_run(job, kind="export",
                                       label=f"导出 {lay.name}",
                                       priority=PRIORITY_EXPORT)
        self._task_handlers[task.id] = {"kind": "export", "user": lay.name}
        self._update_task_ui()

    def _on_exported(self, path: Path) -> None:
        self.set_status(f"已导出 {path.name}")
        QMessageBox.information(self, "导出完成", f"已保存到：\n{path}")

    def open_in_explorer(self, path: str) -> None:
        """在资源管理器里定位导出结果（.gdb 是文件夹，直接打开它）。"""
        p = Path(str(path or "")).expanduser()
        try:
            if p.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
            elif p.exists():
                # /select, 会选中文件本身，比只打开目录更好找
                subprocess.Popen(["explorer", "/select,", str(p)])
            elif p.parent.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))
        except Exception:      # noqa: BLE001
            pass

    def open_flow_design(self) -> None:
        """顶栏「流程设计」：可视化编排矢量数据处理流程（也支持 Agent 自动搭图）。"""
        dlg = FlowDesignDialog(self, store=self.store, planner=self.planner, win=self)
        self._flow_dialog = dlg
        try:
            dlg.exec()
        finally:
            self._flow_dialog = None

    def open_agent_settings(self, tab: str | None = None) -> None:
        """头部唯一的设置入口：模型 / 记忆 / 技能 / 工具 / 通用。

        ``tab`` 指定打开时停在哪一页（"模型" / "记忆" …）—— 记忆按钮虽然从顶栏
        拿掉了，但 `open_memory_panel` 之类的旧入口还能直接跳到对应页。
        """
        dlg = AgentSettingsDialog(self, memory=self.memory, tab=tab,
                                  platform=self.platform)
        # 设置里删掉 / 停用工具后，左栏工具库要立刻跟着变；不用用户关掉窗口再刷新。
        dlg.tools_changed.connect(self._apply_tool_settings)
        accepted = dlg.exec() == QDialog.Accepted
        if accepted:
            # 模型页可能改过接口；顶栏虽然不再有状态胶囊，聊天区标题那行要跟着刷新。
            self._refresh_planner_state()
            if self.platform is not None:
                try:
                    self.platform.reload()
                except Exception:
                    pass
            self.chat.reset_mode()
            self._apply_render_backend()
            self._apply_low_memory()
            if dlg.new_tool_requested:
                # 生成工具有自己的弹窗流程，等设置窗口关掉再走，避免两层模态叠在一起。
                QTimer.singleShot(0, self.prompt_new_operator)

    def _apply_low_memory(self) -> None:
        """设置页保存后立刻生效（不用重启）。"""
        on = bool(load_cfg().get("low_memory"))
        if self.map.set_low_memory(on):
            self.set_status(f"低内存模式已{'开启' if on else '关闭'}", 4000)

    def _apply_render_backend(self) -> None:
        """按设置切地图渲染后端（CPU / GPU），并给一句看得见的反馈。

        GPU 只在真能建出 GL 上下文时生效；建不出来（远程桌面、无明显 GPU）
        就退回 CPU 并说明，避免用户以为「勾了 GPU 却没变」。
        """
        want = load_cfg().get("map_backend") or "cpu"
        try:
            got = self.map.set_render_backend(want)
        except Exception as e:      # noqa: BLE001
            self.set_status(f"切换渲染后端失败：{e}")
            return
        if want == "gl" and got != "gl":
            self.set_status("这台机器用不了 GPU 渲染，已退回 CPU 光栅")
        else:
            self.set_status("地图渲染后端：" + ("GPU（OpenGL）" if got == "gl" else "CPU 光栅"))

    def _apply_tool_settings(self) -> None:
        """把设置页保存的「停用工具」同步到运行时，并刷新左栏工具库。"""
        try:
            tool_prefs.set_disabled(load_cfg().get("tools_disabled") or [])
        except Exception:
            pass
        self._refresh_tools()

    def _enable_tool_after_install(self, name: str) -> None:
        """新建/重装工具后保证它是启用的。

        边界情况：用户曾停用某个自定义工具，删掉后大模型又生成了一个同名工具
        —— 如果只沿用停用列表，新工具会一出生就被隐藏，用户找不到还得再进设置翻。
        """
        tool_prefs.enable(name)
        try:
            cfg = load_cfg()
            old = list(cfg.get("tools_disabled") or [])
            keep = [n for n in old if n != name]
            if len(keep) != len(old):
                cfg["tools_disabled"] = keep
                save_cfg(cfg)
        except Exception:
            pass

    def open_settings(self) -> None:
        """模型接口设置：现在就是 Agent 设置的「模型」页（保留方法给旧调用方）。"""
        self.open_agent_settings(tab="模型")

    def open_memory_panel(self) -> None:
        """记忆管理：现在就是 Agent 设置的「记忆」页（保留方法给旧调用方）。"""
        if self.memory is None:
            QMessageBox.information(
                self, "记忆管理",
                "当前没有启用持久化，记忆功能不可用。\n"
                "（正常启动桌面端时是开启的；测试环境默认关闭。）")
            return
        self.open_agent_settings(tab="记忆")

    def _remember(self, user: str, reply: str, *, steps: list[dict] | None = None,
                  plan: dict | None = None,
                  clarify: dict | None = None,
                  thinking: str | None = None) -> Message | None:
        """记下这一轮对话：内存 history 给模型，SQLite 给下次启动。

        ``plan`` / ``clarify`` 是结构化卡片数据，作为 assistant 消息的 part
        与文本一起落库；重启时由 `_restore_chat()` 按原顺序重建成卡片。
        ``thinking`` 只落库给界面回放，**不进** history —— 思考过程再喂回
        模型只会浪费上下文，还会让它跟着自己的旧思路打转。
        只传文本的旧调用行为不变。
        """
        if user:
            self.history.append({"role": "user", "content": user})
        if reply:
            self.history.append({"role": "assistant", "content": reply})
        if len(self.history) > 20:
            del self.history[:-20]
        out: Message | None = None
        if self.persist and self.agent_db is not None:
            try:
                if user:
                    self.agent_db.append_text(self.session_id, "user", user)
                parts: list[Part] = []
                if thinking:
                    parts.append(Part(type="thinking", content={"text": thinking}))
                if plan:
                    parts.append(Part(type="plan", content=plan))
                if reply:
                    parts.append(Part(type="text", content={"text": reply}))
                if steps:
                    clean = [PlanCard._public_step(s) for s in steps
                             if isinstance(s, dict)]
                    if clean:
                        parts.append(Part(type="steps", content={"steps": clean}))
                if clarify:
                    parts.append(Part(type="clarify", content=clarify))
                if parts:
                    out = self.agent_db.append_message(
                        self.session_id, "assistant", parts)
                sess = self.agent_db.get_session(self.session_id)
                if user and sess is not None and sess.title in ("新会话", "新会话"):
                    self.agent_db.touch_session(self.session_id, title=user[:30])
                else:
                    self.agent_db.touch_session(self.session_id)
                self._persist_state()
            except Exception:
                pass
        self._update_chat_metrics()
        return out

    def _refresh_planner_state(self, source: str | None = None) -> None:
        """刷新「现在走大模型还是规则引擎」的显示。

        顶栏的状态胶囊已经拿掉了：聊天区标题那行（`chat.set_planner`）一直显示着
        同样的信息，没必要两处重复。`_refresh_planner_pill` 是旧名字，保留成别名。
        """
        cfg = load_cfg()
        ready = is_ready(cfg)
        state = explain(cfg)
        if source == "llm" or ready:
            self.chat.set_planner("大模型规划 · 已接入", True)
        else:
            self.chat.set_planner("规则引擎 · 离线可用", False)
        # 把「为什么没走大模型」写在悬浮提示里，省得用户以不 key 白配了
        try:
            self.chat.planner_label.setToolTip(state)
        except Exception:
            pass
        try:
            self.chat._refresh_model_button()
        except Exception:
            pass

    #: 兼容旧调用名
    _refresh_planner_pill = _refresh_planner_state

    # ================================================================== 自定义算子
    def prompt_new_operator(self) -> None:
        """工具库右上角「＋ 新建工具」：输入一段算法描述 + 选个分组。"""
        if not is_ready(load_cfg()):
            QMessageBox.information(
                self, "需要大模型",
                "按描述生成工具需要接入大模型：\n先到「模型设置」填好 API Key（默认用 DeepSeek）。")
            return
        dlg = NewToolDialog(self, group_choices=tool_prefs.group_choices())
        if dlg.exec() != QDialog.Accepted:
            return
        text, group = dlg.value()
        if not text:
            return
        # 弹窗里可能刚新建了分组；这里再登记一次并落盘（幂等），
        # 保证关掉程序再打开、或在另一处新建工具时还能选到它。
        self._save_tool_group(group)
        self.chat.add_user("生成工具：" + text)
        self._run_operator_gen(text, group=group)

    def _save_tool_group(self, group: str) -> None:
        """把一个分组（可能是刚建的）登记到 tool_prefs 并写进 settings.json。"""
        name = " ".join(str(group or "").split())
        if not name:
            return
        try:
            tool_prefs.add_group(name)
        except ValueError:
            return
        try:
            cfg = load_cfg()
            groups = tool_prefs.custom_groups()
            if cfg.get("tool_groups") != groups:
                cfg["tool_groups"] = groups
                save_cfg(cfg)
        except Exception:
            pass

    def _run_operator_gen(self, brief: str, group: str = "") -> None:
        """后台调用大模型生成算子，完成后弹预览。

        ``group`` 是用户在输入弹窗里选的分组，一路带到最终落盘。
        """
        def job(token):
            self.planner.store = self.store
            return {"op_gen": self.planner.gen_operator(brief, self.current_layer, load_cfg()),
                    "brief": brief, "group": group, "user": "", "steps": [], "lines": [],
                    "source": "gen", "note": ""}

        task = self.runtime.submit_run(job, kind="opgen", label="生成工具",
                                       priority=PRIORITY_OPGEN)
        self._task_handlers[task.id] = {"kind": "opgen", "user": "生成工具"}
        self._task_retry[task.id] = {"kind": "opgen", "user": brief}
        self._update_task_ui()

    def _handle_operator_gen(self, res: dict, brief: str, group: str = "",
                             rerun: str = "") -> None:
        """展示生成的工具：代码可改，确认后落盘并注册。"""
        spec = res.get("spec") or {}
        # 输入弹窗里选的分组作为预览弹窗的默认值（用户仍可在预览里改）
        if group:
            spec.setdefault("group", group)
        if res.get("error"):
            msg = res["error"]
            raw = res.get("raw")
            self.chat.add_agent("没能生成工具：" + msg + ("\n\n模型原始输出：\n" + raw if raw else ""))
            # 代码已经生成出来了，只是没过安全检查 —— 那就让用户看到并改，
            # 总比丢一句「没通过检查」就结束强。
            if not spec.get("code"):
                return
        elif not spec:
            self.chat.add_agent("没能生成工具：模型没有返回代码。")
            return
        dlg = OperatorDialog(spec, self, group_choices=tool_prefs.group_choices())
        if dlg.exec() != QDialog.Accepted:
            self.chat.add_agent("已取消，工具没有保存。")
            return
        spec = dlg.value()
        try:
            spec = custom_ops.save(spec)
            custom_ops.install(spec)
        except Exception as e:
            self.chat.add_agent(f"保存失败：{e}")
            return
        self._save_tool_group(spec.get("group"))
        self._enable_tool_after_install(spec["name"])
        self._refresh_tools()
        try:
            self.workspace.refresh()
        except Exception:
            pass
        params = "、".join(spec.get("params") or {}) or "layer"
        self.chat.add_agent(
            f"已加入工具库：「{spec['title']}」（{spec['name']}）。\n"
            f"参数：{params}。\n"
            f"直接说需求就能用它，比如「对地块做{spec['title']}」。")
        self.set_status(f"新工具已就绪：{spec['title']}")
        # 模型是因为「现有工具不足」才要求新建的：装上以后自动把原任务再跑一遍，
        # 而不是让用户自己复制原话重发。只自动重试一次，避免模型反复要求新工具。
        if rerun and not self._tool_rerun_inflight:
            self._tool_rerun_inflight = True
            self.chat.add_agent("工具库已补上，正在用它重新执行原任务…")
            QTimer.singleShot(
                0, lambda: self.on_send(rerun, display="↻ 重新执行原任务",
                                        _auto_tool_retry=True))



    def _set_busy(self, busy: bool, text: str = "", cursor: bool = True) -> None:
        """只表示「界面忙」：状态文字 + 忙碌光标。

        **不要**在这里暂停地图渲染/构建：Agent 执行、导出也走这个函数，
        暂停了地图就会在任务期间冻住（用户说的「执行任务阻塞渲染」就是这个）。
        只有真正在解析文件的 `_load_files` 才会显式调用 `map.set_loading()`。

        `cursor=False` 用于「后台在算、界面照常可用」的场景（Agent 执行）：
        给整窗套一个转圈光标，会让人以为程序卡死了。
        """
        self._busy = busy
        self.chat.set_busy(busy)
        if busy:
            if cursor and not self._cursor_pushed:
                QApplication.setOverrideCursor(Qt.BusyCursor)
                self._cursor_pushed = True
        elif self._cursor_pushed:
            QApplication.restoreOverrideCursor()
            self._cursor_pushed = False
        if text:
            self.set_status(text)
        if not busy:
            self.set_status("就绪")

    def _error(self, title: str, msg: str) -> None:
        self.set_status("出错")
        QMessageBox.critical(self, title, msg)

    # ================================================================== 拖放
    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        # 无边框窗口没有系统边框：设上 WS_THICKFRAME 后，nativeEvent 回报的
        # HTLEFT/HTTOP 才能真正进入系统的拖拽缩放循环（见 add_thick_frame）。
        add_thick_frame(self)
        # 窗口第一次显示时布局才算得出来，这时再把左栏上下高度摆一次，
        # 免得构造期 setSizes 的「想要的值」和实际可用高度差太多。
        if not getattr(self, "_split_restored", True):
            self._split_restored = True
            self._restore_sidebar_split()
        QTimer.singleShot(60, self.map.fit_all)

    def dragEnterEvent(self, e):  # noqa: N802
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):  # noqa: N802
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.load_paths(paths)


def TOOL_LABEL_FALLBACK(tool: str) -> str:
    """没有预置模板时的说法（自定义算子走这里）。"""
    from app.agent import TOOL_LABEL
    return f"对「{{L}}」做{TOOL_LABEL.get(tool, tool)}"
