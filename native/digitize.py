from __future__ import annotations

from math import dist

import shapely
from shapely.geometry import LineString, MultiLineString, MultiPoint, MultiPolygon, Point, Polygon, box
from PySide6.QtCore import QEvent, QObject, QRectF, QPointF, QRunnable, QSize, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QActionGroup, QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QMessageBox, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from .digitize_geometry import SnapIndex, geometry_paths, replace_path
from .icons import digitize_icon
from .proj import project, unproject


FAMILIES = {"Point": ("点", Point, MultiPoint, 1),
            "LineString": ("线", LineString, MultiLineString, 2),
            "Polygon": ("面", Polygon, MultiPolygon, 3)}


class Digitizer(QObject):
    index_ready = Signal(int, object, str)

    def __init__(self, window, bar):
        super().__init__(window)
        self.window = window
        self.bar = bar
        self.canvas = window.map
        self.layer = None
        self.frame = None
        self.mode = "draw"
        self.draft = []
        self.history = []
        self.row = None
        self._paths_key = None
        self._selected_paths = []
        self._double_release = False
        self.vertex = None
        self.dragging = False
        self.move_anchor = None
        self.hover = None
        self.preview = []
        self.snap_mark = None
        self.index = None
        self.generation = 0
        self.building = False
        self.index_note = ""
        self.timer = QTimer(self, singleShot=True, interval=180)
        self.timer.timeout.connect(self._build_index)
        self.index_ready.connect(self._receive_index)
        self.canvas.viewChanged.connect(self.invalidate)
        self.canvas.installEventFilter(self)
        self.canvas.digitizer = self

        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(2)

        self.title = QLabel()
        self.title.setObjectName("digitizeLayer")
        layout.addWidget(self.title)
        self._separator(layout)

        self._draw_icons = {kind: digitize_icon(name, 16) for kind, name in (
            ("Point", "point"), ("LineString", "line"), ("Polygon", "polygon"))}
        self.draw = self._button(layout, "绘制", "polygon",
                                 lambda: self.set_mode("draw"), checkable=True)
        self.vertices = self._button(layout, "顶点", "vertices",
                                     lambda: self.set_mode("vertices"), checkable=True)
        self.vertices.setToolTip("选择要素并编辑顶点")
        self._separator(layout)

        self.snap = self._button(layout, "捕捉", "snap", self._snap_changed, checkable=True)
        self.snap.setChecked(True)
        self.snap_mode = "both"
        menu = QMenu(self.snap)
        choices = QActionGroup(menu)
        for name, mode in (("顶点和边", "both"), ("仅顶点", "vertex"), ("仅边", "edge")):
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(mode == self.snap_mode)
            choices.addAction(action)
            action.triggered.connect(lambda _checked, value=mode: self._set_snap_mode(value))
        self.snap.setMenu(menu)
        self.snap.setPopupMode(QToolButton.MenuButtonPopup)
        self.snap.setToolTip("捕捉可见图层 · 当前类型：顶点和边")
        self.trace = self._button(layout, "沿边跟踪", "trace",
                                  self._trace_changed, checkable=True)
        self.trace.setToolTip("捕捉起点和终点，沿已有连通边绘制（T）")
        self._separator(layout)

        self.complete = self._button(layout, "完成", "commit", self.finish)
        self.complete.setToolTip("完成当前要素（Enter）")
        self.hint = QLabel()
        self.hint.setObjectName("digitizeHint")
        layout.addWidget(self.hint)
        layout.addStretch(1)
        close = self._button(layout, "退出编辑", "close", self.stop)
        close.setToolButtonStyle(Qt.ToolButtonIconOnly)
        close.setFixedWidth(26)
        bar.hide()

    @staticmethod
    def _separator(layout):
        separator = QFrame()
        separator.setObjectName("digitizeSeparator")
        separator.setFixedSize(1, 16)
        layout.addWidget(separator, 0, Qt.AlignVCenter)

    @staticmethod
    def _button(layout, name, icon, callback, checkable=False):
        button = QToolButton()
        button.setText(name)
        button.setAccessibleName(name)
        button.setToolTip(name)
        button.setIcon(digitize_icon(icon, 16))
        button.setIconSize(QSize(16, 16))
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        button.setFixedHeight(26)
        button.setFocusPolicy(Qt.StrongFocus)
        button.setCursor(Qt.PointingHandCursor)
        button.setObjectName("digitizeButton")
        button.setCheckable(checkable)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def toggle(self):
        if self.layer is not None:
            self.stop()
        else:
            self.start()

    def start(self, new=False):
        self.window.edit_button.setChecked(self.layer is not None)
        if self.window._busy:
            self.window.set_status("当前任务完成后可编辑要素")
            return
        layer = self.window.store.layers.get(self.window.current_layer)
        if new or layer is None or getattr(layer, "is_raster", False):
            layer = self._new_layer()
            if layer is None:
                return
        if layer.db_spec:
            self.window.set_status("请先复制数据库图层，再编辑工作副本")
            return
        try:
            frame = layer.gdf
            if frame.crs is None:
                raise ValueError("图层缺少坐标系，请先定义图层坐标系")
            from pyproj import Transformer
            self.to_map = Transformer.from_crs(frame.crs, 4326, always_xy=True)
            self.from_map = Transformer.from_crs(4326, frame.crs, always_xy=True)
        except Exception as error:
            self.window._error("无法开始编辑", str(error))
            return
        if self.window.map_compare.active:
            self.window._exit_map_compare()
        if not self.window.visible.get(layer.id, True):
            self.window.toggle_visible(layer.id, True)
        self.layer, self.frame = layer, frame
        self._paths_key = None
        self._selected_paths = []
        self.bar.show()
        self.window.edit_button.setChecked(True)
        self.title.setText(layer.name if len(layer.name) <= 15 else layer.name[:14] + "…")
        self.title.setToolTip(layer.name)
        self.canvas.setCursor(Qt.CrossCursor)
        self.set_mode("draw" if self._family() else "vertices")
        self.invalidate(reset=True)

    def _new_layer(self):
        from app.engine import op_create_layer
        dialog = QDialog(self.window)
        dialog.setWindowTitle("新建绘制图层")
        form = QFormLayout(dialog)
        name = QLineEdit("绘制图层")
        geometry = QComboBox()
        for label, value in (("点", "point"), ("线", "line"), ("面", "polygon")):
            geometry.addItem(label, value)
        form.addRow("名称", name)
        form.addRow("几何类型", geometry)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return None
        layer = op_create_layer(self.window.store, name.text(), geometry.currentData()).layer
        self.window.visible[layer.id] = True
        self.window.current_layer = layer.id
        self.window._push_undo({"kind": "add", "lids": [layer.id], "layers": [(layer.id, layer)]})
        self.window.refresh_layers()
        return layer

    def stop(self):
        self.layer = self.frame = None
        self.cancel(clear_selection=True)
        self.timer.stop()
        self.generation += 1
        self.index = None
        self.index_note = ""
        self.bar.hide()
        self.window.edit_button.setChecked(False)
        self.canvas.unsetCursor()

    def cancel(self, clear_selection=False):
        had_draft = bool(self.draft or self.dragging or self.row is not None)
        self.draft.clear()
        self.history.clear()
        self.vertex = self.hover = self.snap_mark = None
        self.preview = []
        self.dragging = False
        self.move_anchor = None
        if clear_selection or self.mode == "vertices":
            self.row = None
            self._paths_key = None
            self._selected_paths = []
        self._update_controls()
        self.canvas.update()
        return had_draft

    def undo_draft(self):
        if not self.history:
            return False
        del self.draft[self.history.pop():]
        self.preview = []
        self._update_controls()
        self.canvas.update()
        return True

    def set_mode(self, mode):
        self.cancel(clear_selection=True)
        self.mode = mode
        self._update_controls()
        self.canvas.setFocus()
        self.window.set_status(
            "左键落点，右键或回车完成 · Esc 取消当前绘制" if mode == "draw"
            else "点击要素显示顶点，拖动顶点 · 双击边添加顶点 · 右键编辑属性或删除")

    def _update_controls(self):
        family = self._family() if self.layer is not None else None
        label = "绘制" + (FAMILIES[family][0] if family else "")
        self.draw.setText(label)
        self.draw.setToolTip(label)
        self.draw.setAccessibleName(label)
        if family:
            self.draw.setIcon(self._draw_icons[family])
        self.draw.setEnabled(family is not None)
        self.draw.setChecked(self.mode == "draw")
        self.vertices.setChecked(self.mode == "vertices")
        self.trace.setEnabled(self.mode == "draw" and self.snap.isChecked())
        self.complete.setEnabled(bool(self.draft))
        self.hint.setText("左键落点 · 右键完成" if self.mode == "draw"
                          else "拖动顶点 · 右键操作")

    def _set_snap_mode(self, mode):
        self.snap_mode = mode
        label = {"both": "顶点和边", "vertex": "仅顶点", "edge": "仅边"}[mode]
        self.snap.setToolTip(f"捕捉可见图层 · 当前类型：{label}")
        self.snap.setChecked(True)
        self._snap_changed()

    def _snap_changed(self):
        if not self.snap.isChecked():
            self.trace.setChecked(False)
        self._update_controls()
        self.invalidate(reset=True)

    def _trace_changed(self):
        self.invalidate(reset=True)

    def invalidate(self, reset=False):
        if self.layer is None:
            return
        self.generation += 1
        if reset:
            self.index = self.snap_mark = None
            self.preview = []
        self.index_note = ""
        if self.snap.isChecked():
            self.timer.start()
        self.canvas.update()

    def _build_index(self):
        if self.building or not self.snap.isChecked() or self.layer is None:
            return
        sources = []
        for layer in self.window.store.layers.values():
            if getattr(layer, "is_raster", False) or not self.window.visible.get(layer.id, True):
                continue
            frame = layer._gdf
            provider = layer.provider if frame is None else None
            if frame is not None or provider is not None:
                sources.append((frame, provider))
        pad = 48
        west, north = self.canvas.screen_to_lonlat(-pad, -pad)
        east, south = self.canvas.screen_to_lonlat(self.canvas.width() + pad,
                                                  self.canvas.height() + pad)
        generation = self.generation
        trace = self.trace.isChecked()
        ready = self.index_ready
        self.building = True

        def work():
            index, message = None, ""
            try:
                index = SnapIndex(sources, (west, south, east, north), trace)
                if index.errors:
                    message = index.errors[0]
            except Exception as error:
                message = str(error)
            try:
                ready.emit(generation, index, message)
            except RuntimeError:
                pass

        QThreadPool.globalInstance().start(QRunnable.create(work))

    def _receive_index(self, generation, index, message):
        self.building = False
        if self.layer is None or not self.snap.isChecked():
            return
        if generation != self.generation:
            self.timer.start()
            return
        self.index = index
        self.index_note = message
        if message:
            self.window.set_status(message)
        self.canvas.update()

    def sync_layer(self):
        if self.layer is None:
            return
        live = self.window.store.layers.get(self.layer.id)
        if (live is not self.layer or self.window.current_layer != self.layer.id
                or not self.window.visible.get(self.layer.id, True)
                or self.layer._gdf is not self.frame):
            self.stop()
        else:
            self.invalidate(reset=True)

    def _coord(self, pos):
        return ((pos.x() - self.canvas.tx) / self.canvas.scale,
                (pos.y() - self.canvas.ty) / self.canvas.scale)

    def _screen(self, point):
        return QPointF(point[0] * self.canvas.scale + self.canvas.tx,
                       point[1] * self.canvas.scale + self.canvas.ty)

    def _target(self, pos, do_trace=False):
        point = self._coord(pos)
        index = self.index
        self.snap_mark = None
        matched = None
        if self.snap.isChecked() and index is not None:
            west, south, east, north = index.bbox
            lon, lat = unproject(*point)
            if west <= lon <= east and south <= lat <= north:
                point, matched = index.snap(point, 10 / self.canvas.scale, self.snap_mode)
                self.snap_mark = point if matched else None
        if do_trace and matched and self.draft and self.trace.isChecked() and index.with_trace:
            path = index.trace(self.draft[-1], point, 1e-10)
            if path:
                return path[1:]
        return [point]

    def _paths(self):
        if self.row is None:
            return []
        key = (id(self.frame), self.row)
        if self._paths_key != key:
            geom = self.frame.geometry.iloc[self.row]
            self._selected_paths = [
                [project(*self.to_map.transform(*coord[:2])) for coord in path]
                for path in geometry_paths(geom)]
            self._paths_key = key
        return self._selected_paths

    def _pick(self, pos):
        x, y = self._coord(pos)
        radius = 9 / self.canvas.scale
        west, south = unproject(x - radius, y + radius)
        east, north = unproject(x + radius, y - radius)
        bounds = self.from_map.transform_bounds(west, south, east, north)
        rows = self.frame.sindex.query(box(*bounds))
        if not len(rows):
            return None
        subset = self.frame.geometry.iloc[rows]
        transformer = self.to_map

        def to_world(xs, ys):
            lon, lat = transformer.transform(xs, ys)
            import numpy as np
            return ((np.asarray(lon) + 180) / 360,
                    0.5 - np.arcsinh(np.tan(np.radians(np.clip(lat, -85.05, 85.05))))
                    / (2 * np.pi))

        geoms = shapely.transform(subset.values, to_world, interleaved=False)
        distances = shapely.distance(geoms, Point(x, y))
        order = sorted((float(d), -int(row)) for d, row in zip(distances, rows)
                       if d <= radius)
        return -order[0][1] if order else None

    def _nearest_vertex(self, pos):
        point = self._coord(pos)
        candidates = [(dist(point, coord), i, j)
                      for i, path in enumerate(self._paths()) for j, coord in enumerate(path)]
        if candidates:
            distance, i, j = min(candidates)
            if distance <= 8 / self.canvas.scale:
                return i, j
        return None

    def _family(self):
        kind = self.layer.geom_hint or self.layer.meta().get("geomType", "")
        if kind in FAMILIES:
            return kind
        if kind in ("Empty", "Unknown"):
            return "Polygon"
        return None

    def _add_point(self, pos):
        family = self._family()
        if family is None:
            self.window.set_status("混合几何图层可编辑已有要素，请在单一类型图层绘制")
            return
        path = self._target(pos, do_trace=family != "Point")
        if self.draft and self.draft[-1] == path[-1]:
            return
        self.history.append(len(self.draft))
        self.draft.extend(path)
        self.preview = []
        self._update_controls()
        self.canvas.update()
        if family == "Point":
            self.finish()

    def finish(self):
        if not self.draft or self.layer is None:
            return
        if self.window._busy:
            self.window.set_status("当前任务完成后可提交绘制")
            return
        family = self._family()
        _, build, multi, minimum = FAMILIES[family]
        if len(set(self.draft)) < minimum:
            self.window.set_status(f"绘制{FAMILIES[family][0]}至少需要 {minimum} 个不同的点")
            return
        if self.frame.geometry.has_z.any() or self.frame.geometry.has_m.any():
            self.window.set_status("带高程或测量值的图层需要保留维度，请在二维图层绘制")
            return
        try:
            coords = [self.from_map.transform(*unproject(*point), errcheck=True)
                      for point in self.draft]
            geom = build(coords[0] if family == "Point" else coords)
        except (ValueError, RuntimeError) as error:
            self.window.set_status(f"无法在图层坐标系中绘制：{error}")
            return
        original = next((g for g in self.frame.geometry if g is not None and not g.is_empty), None)
        if original is not None and original.geom_type.startswith("Multi"):
            geom = multi([geom])
        if geom.is_empty or not geom.is_valid:
            self.window.set_status("绘制的几何无效，请撤回顶点后重试")
            return
        layer, frame = self.layer, self.frame
        attrs = self._attributes(None)
        if attrs is None or self.layer is not layer or self.frame is not frame:
            return
        import geopandas as gpd
        import pandas as pd
        column = frame.geometry.name
        row = gpd.GeoDataFrame([{**attrs, column: geom}], geometry=column, crs=frame.crs)
        try:
            for name, value in attrs.items():
                dtype = frame[name].dtype
                if value is None and getattr(dtype, "kind", "") in "biu":
                    dtype = frame[name].convert_dtypes().dtype
                row[name] = pd.Series([value], dtype=dtype)
            out = pd.concat([frame, row], ignore_index=True)
        except (TypeError, ValueError, OverflowError) as error:
            self.window._error("属性无效", str(error))
            return
        self._commit(out, "已添加要素")
        self.cancel()

    def _attributes(self, row):
        columns = self.frame.drop(columns=self.frame.geometry.name)
        if not len(columns.columns):
            return {}
        dialog = QDialog(self.window)
        dialog.setWindowTitle("要素属性")
        dialog.resize(420, min(480, 100 + 34 * len(columns.columns)))
        layout = QVBoxLayout(dialog)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        form = QFormLayout(body)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        edits = {}
        import pandas as pd
        from pandas.api import types
        for name in columns:
            field = columns[name]
            original = field.iloc[row] if row is not None else None
            text = "" if not pd.api.types.is_scalar(original) or pd.isna(original) else str(original)
            edit = QLineEdit(text)
            edit.setPlaceholderText("空值")
            form.addRow(str(name), edit)
            edits[name] = (edit, text, original, field.dtype)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        while dialog.exec() == QDialog.Accepted:
            attrs = {}
            try:
                for name, (edit, text, original, dtype) in edits.items():
                    raw = edit.text()
                    if row is not None and raw == text:
                        continue
                    if not raw:
                        attrs[name] = None
                    elif types.is_bool_dtype(dtype):
                        values = {"true": True, "false": False, "1": True, "0": False}
                        if raw.lower() not in values:
                            raise ValueError("请输入 true 或 false")
                        attrs[name] = values[raw.lower()]
                    elif types.is_integer_dtype(dtype):
                        attrs[name] = int(raw)
                    elif types.is_float_dtype(dtype):
                        attrs[name] = float(raw)
                    elif types.is_datetime64_any_dtype(dtype):
                        attrs[name] = pd.Timestamp(raw)
                    else:
                        attrs[name] = raw
                return attrs
            except (TypeError, ValueError) as error:
                QMessageBox.warning(dialog, "属性无效", f"{name}：{error}")
        return None

    def _commit(self, out, message):
        layer = self.layer
        if (layer is None or self.window._busy or layer._gdf is not self.frame
                or self.window.store.layers.get(layer.id) is not layer):
            self.window.set_status("图层状态已改变，请重新开始编辑")
            return
        old = self.frame
        layer.gdf = self.frame = out
        if len(out) == 0 and not layer.geom_hint:
            kinds = {g.geom_type.removeprefix("Multi") for g in old.geometry if g is not None}
            if len(kinds) == 1:
                layer.geom_hint = kinds.pop()
        self.window._push_undo({"kind": "edit", "items": [
            {"id": layer.id, "name": layer.name, "old": old, "new": out}]})
        self.window.map.clear_selection()
        self.window.map.clear_highlight()
        self.window.map.drop_cache(layer.id)
        self.window.refresh_layers()
        self.window.set_status(message)

    def _modify_vertex(self, action, pos=None, split=None):
        geom = self.frame.geometry.iloc[self.row]
        if geom.has_m:
            self.window.set_status("带测量值的几何暂不支持顶点修改")
            return
        index, vertex = self.vertex
        coords = list(geometry_paths(geom))[index]
        closed = geom.geom_type in ("Polygon", "MultiPolygon")
        if closed:
            coords.pop()
            vertex %= len(coords)
        if action == "delete":
            minimum = 3 if closed else 2
            if len(coords) <= minimum:
                self.window.set_status("已达到几何的最少顶点数")
                return
            coords.pop(vertex)
        else:
            if action == "move":
                point = self._target(pos)[0]
                xy = self.from_map.transform(*unproject(*point), errcheck=True)
                coords[vertex] = (*xy, *coords[vertex][2:])
            else:
                next_vertex = (vertex + 1) % len(coords)
                a, b = coords[vertex], coords[next_vertex]
                coords.insert(vertex + 1, tuple(x + split * (y - x) for x, y in zip(a, b)))
        if closed:
            coords.append(coords[0])
        new = replace_path(geom, index, coords)
        if new.is_empty or not new.is_valid:
            self.window.set_status("操作会产生无效几何，未修改要素")
            return
        out = self.frame.copy()
        out.iat[self.row, out.columns.get_loc(out.geometry.name)] = new
        self.vertex = None
        self._commit(out, {"move": "已移动顶点", "insert": "已添加顶点",
                           "delete": "已删除顶点"}[action])

    def _insert_vertex(self, pos):
        if self.row is None:
            self.row = self._pick(pos)
        if self.row is None:
            return
        query = Point(self._coord(pos))
        paths = self._paths()
        hits = [(query.distance(LineString([a, b])), i, j)
                for i, path in enumerate(paths) for j, (a, b) in enumerate(zip(path, path[1:]))]
        if hits:
            distance, i, j = min(hits)
            if distance <= 8 / self.canvas.scale:
                a, b = paths[i][j:j + 2]
                edge = LineString([a, b])
                if edge.length:
                    fraction = edge.project(query, normalized=True)
                    if 0 < fraction < 1:
                        self.vertex = (i, j)
                        self._modify_vertex("insert", split=fraction)

    def _feature_menu(self, pos, global_pos):
        if self.row is None:
            self.row = self._pick(pos)
        if self.row is None:
            return
        self.vertex = self._nearest_vertex(pos)
        menu = QMenu(self.canvas)
        menu.addAction("编辑属性", self._edit_attributes)
        menu.addAction("移动要素", lambda: self._start_move(pos))
        geom = self.frame.geometry.iloc[self.row]
        if self.vertex is not None and geom.geom_type not in ("Point", "MultiPoint"):
            menu.addAction("删除顶点", lambda: self._modify_vertex("delete"))
        menu.addSeparator()
        menu.addAction("删除要素", self._delete_feature)
        menu.exec(global_pos)
        self.canvas.update()

    def _start_move(self, pos):
        geom = self.frame.geometry.iloc[self.row]
        if geom.has_m:
            self.window.set_status("带测量值的几何暂不支持移动")
            return
        self.move_anchor = self._coord(pos)
        self.window.set_status("移动鼠标预览，单击放置要素 · Esc 取消")

    def _move_feature(self, pos):
        geom = self.frame.geometry.iloc[self.row]
        target = self._target(pos)[0]
        offset = tuple(b - a for a, b in zip(self.move_anchor, target))
        self.move_anchor = None
        if offset == (0, 0):
            return

        def shift(xs, ys):
            lon, lat = self.to_map.transform(xs, ys, errcheck=True)
            coords = [project(x, y) for x, y in zip(lon, lat)]
            result = [unproject(x + offset[0], y + offset[1]) for x, y in coords]
            return self.from_map.transform(*zip(*result), errcheck=True)

        def shift_with_z(xs, ys, zs):
            x, y = shift(xs, ys)
            return x, y, zs

        try:
            moved = shapely.transform(geom, shift_with_z if geom.has_z else shift,
                                      include_z=geom.has_z, interleaved=False)
        except (ValueError, RuntimeError) as error:
            self.window.set_status(f"无法移动要素：{error}")
            return
        if not moved.is_valid:
            self.window.set_status("移动会产生无效几何，未修改要素")
            return
        out = self.frame.copy()
        out.iat[self.row, out.columns.get_loc(out.geometry.name)] = moved
        self.vertex = None
        self._commit(out, "已移动要素")

    def _edit_attributes(self):
        if len(self.frame.columns) <= 1:
            self.window.set_status("图层没有可编辑的属性字段")
            return
        layer, frame = self.layer, self.frame
        attrs = self._attributes(self.row)
        if attrs and self.layer is layer and self.frame is frame:
            out = self.frame.copy()
            for key, value in attrs.items():
                if value is None:
                    kind = out[key].dtype.kind
                    if kind in "biu" and not out[key].isna().any():
                        out[key] = out[key].convert_dtypes()
                try:
                    out.iat[self.row, out.columns.get_loc(key)] = value
                except (TypeError, ValueError, OverflowError) as error:
                    self.window._error("属性无效", str(error))
                    return
            self._commit(out, "已更新属性")

    def _delete_feature(self):
        layer, frame = self.layer, self.frame
        if QMessageBox.question(self.window, "删除要素", "删除当前要素？可以撤销。") != QMessageBox.Yes:
            return
        if self.layer is not layer or self.frame is not frame:
            return
        keep = [True] * len(self.frame)
        keep[self.row] = False
        self.row = self.vertex = None
        self._commit(self.frame.iloc[keep].reset_index(drop=True), "已删除要素")

    def eventFilter(self, watched, event):
        if watched is not self.canvas or self.layer is None:
            return False
        kind = event.type()
        if kind == QEvent.Type.Resize:
            self.invalidate()
            return False
        if kind == QEvent.Type.KeyPress:
            if event.key() == Qt.Key_Escape:
                if not self.cancel():
                    self.stop()
                return True
            if self.mode == "draw" and event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.finish()
                return True
            if self.mode == "draw" and event.key() == Qt.Key_Backspace and self.undo_draft():
                return True
            if event.key() == Qt.Key_T and self.trace.isEnabled() and not event.modifiers():
                self.trace.click()
                return True
        if kind == QEvent.Type.Leave:
            self.snap_mark = self.hover = None
            self.preview = []
            self.canvas.update()
        if self.window._busy:
            return False
        if kind == QEvent.Type.ContextMenu:
            return True
        if kind == QEvent.Type.MouseMove and not event.buttons() & Qt.MiddleButton:
            self.hover = event.position()
            self.preview = self._target(self.hover, do_trace=self.mode == "draw")
            self.canvas.update()
            return False
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                        QEvent.Type.MouseButtonDblClick):
            return False
        button = event.button()
        if button not in (Qt.LeftButton, Qt.RightButton):
            return False
        self.canvas.setFocus()
        pos = event.position()
        if kind == QEvent.Type.MouseButtonDblClick:
            self._double_release = True
            if self.mode == "vertices" and button == Qt.LeftButton:
                self.dragging = False
                self._insert_vertex(pos)
            return True
        if kind == QEvent.Type.MouseButtonPress and button == Qt.LeftButton:
            self._double_release = False
            if self.mode == "vertices" and self.move_anchor is None:
                vertex = self._nearest_vertex(pos)
                if vertex is None:
                    self.row = self._pick(pos)
                    vertex = self._nearest_vertex(pos)
                self.vertex = vertex
                self.dragging = vertex is not None
                self.drag_start = pos
                self.canvas.update()
            return True
        if kind == QEvent.Type.MouseButtonRelease:
            if self._double_release:
                self._double_release = False
                return True
            if self.mode == "draw":
                if button == Qt.LeftButton:
                    self._add_point(pos)
                else:
                    self.finish()
            elif self.move_anchor is not None:
                if button == Qt.LeftButton:
                    self._move_feature(pos)
                else:
                    self.move_anchor = None
                self.canvas.update()
            elif button == Qt.RightButton:
                self._feature_menu(pos, event.globalPosition().toPoint())
            elif self.dragging:
                self.dragging = False
                if (pos - self.drag_start).manhattanLength() >= 2:
                    self._modify_vertex("move", pos)
        return True

    def paint(self, painter):
        if self.layer is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        orange = QColor("#b0522f")
        blue = QColor("#187f79")
        painter.setPen(QPen(orange, 2))
        if self.mode == "draw":
            points = [self._screen(p) for p in self.draft]
            preview = [self._screen(p) for p in self.preview]
            if points and preview:
                trail = QPolygonF([points[-1], *preview])
                painter.setPen(QPen(QColor("#ffffff"), 4, Qt.SolidLine, Qt.RoundCap))
                painter.drawPolyline(trail)
                painter.setPen(QPen(blue if self.trace.isChecked() and self.snap_mark
                                    else orange, 2, Qt.DashLine, Qt.RoundCap))
                painter.drawPolyline(trail)
            if points:
                painter.setPen(QPen(orange, 2))
                if self._family() == "Polygon" and len(points) + len(preview) >= 3:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(201, 100, 66, 32))
                    painter.drawPolygon(QPolygonF(points + preview))
                    painter.setPen(QPen(orange, 1, Qt.DashLine))
                    painter.drawLine((preview or points)[-1], points[0])
                painter.setPen(QPen(orange, 2))
                painter.drawPolyline(QPolygonF(points))
                painter.setBrush(QColor("#ffffff"))
                for point in points:
                    painter.drawEllipse(point, 2.5, 2.5)
        else:
            for i, path in enumerate(self._paths()):
                points = [self._screen(p) for p in path]
                if self.move_anchor is not None and self.preview:
                    offset = self._screen(self.preview[-1]) - self._screen(self.move_anchor)
                    points = [p + offset for p in points]
                if self.dragging and self.vertex and i == self.vertex[0] and self.preview:
                    j = self.vertex[1]
                    points[j] = self._screen(self.preview[-1])
                    if len(path) > 2 and path[0] == path[-1] and j in (0, len(path) - 1):
                        points[len(path) - 1 - j] = points[j]
                painter.setPen(QPen(orange, 2))
                painter.drawPolyline(QPolygonF(points))
                painter.setBrush(QColor("#ffffff"))
                for point in points:
                    painter.drawEllipse(point, 3, 3)
        if self.snap_mark is not None:
            painter.setPen(QPen(blue, 2))
            painter.setBrush(Qt.NoBrush)
            point = self._screen(self.snap_mark)
            painter.drawRect(QRectF(point.x() - 5, point.y() - 5, 10, 10))
        painter.restore()
