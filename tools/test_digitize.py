from __future__ import annotations

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["GIS_AGENT_PERSIST"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import geopandas as gpd
from PySide6.QtCore import QEventLoop, QPoint, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox
from shapely.geometry import LineString, MultiPolygon, Polygon

from app.engine import op_create_layer
from app.storage import AgentStore
from native.app import MainWindow
from native.digitize_geometry import SnapIndex, geometry_paths, replace_path
from native.proj import project


def wait(milliseconds):
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def until(predicate):
    for _ in range(40):
        if predicate():
            return
        wait(80)
    assert predicate(), "地图编辑状态等待超时"


def click(lon, lat, button=Qt.LeftButton):
    QTest.mouseClick(window.map, button, pos=screen(lon, lat))


def screen(lon, lat):
    return window.map.lonlat_to_screen(lon, lat).toPoint()


def select(layer):
    if editor.layer:
        editor.stop()
    window.current_layer = layer.id
    window.refresh_layers()


def enter_value(text):
    def fill():
        dialog = app.activeModalWidget()
        assert isinstance(dialog, QDialog)
        dialog.findChild(QLineEdit).setText(text)
        dialog.accept()

    QTimer.singleShot(40, fill)


app = QApplication([])
window = MainWindow()
window.resize(1280, 760)
window.show()
editor = window.digitizer
wait(180)

with TemporaryDirectory() as folder:
    root = Path(folder)
    source = root / "reference.geojson"
    gpd.GeoDataFrame(geometry=[
        LineString([(0, 0), (0, .01)]),
        LineString([(0, .01), (.01, .01)]),
    ], crs=4326).to_file(source)
    original = source.read_bytes()
    reference = window.store.add_source(source, "参考线")
    line = op_create_layer(window.store, "跟踪结果", "line", 3857).layer
    select(line)
    window.map.fit_bounds(-.002, -.002, .012, .012)
    window.edit_button.click()
    assert editor.layer is line and editor.bar.isVisible()
    editor.trace.click()
    until(lambda: editor.index is not None and editor.index.with_trace)
    assert reference._gdf is None
    click(0, .003)
    QTest.mouseMove(window.map, screen(.007, .01))
    assert len(editor.preview) == 2
    click(.007, .01)
    click(.007, .01, Qt.RightButton)
    traced = line.gdf.geometry.iloc[0]
    assert len(traced.coords) == 3 and abs(traced.coords[1][0]) < 1e-6
    assert line.gdf.crs.to_epsg() == 3857

    editor.vertices.click()
    editor.snap.click()
    corner = screen(0, .01)
    moved = corner + QPoint(22, -20)
    QTest.mousePress(window.map, Qt.LeftButton, pos=corner)
    QTest.mouseMove(window.map, moved)
    QTest.mouseRelease(window.map, Qt.LeftButton, pos=moved)
    assert not traced.equals_exact(line.gdf.geometry.iloc[0], 1e-6)
    window.undo()
    assert traced.equals_exact(line.gdf.geometry.iloc[0], 1e-6)
    assert editor.layer is line
    window.redo()
    assert not traced.equals_exact(line.gdf.geometry.iloc[0], 1e-6)
    editor.row = 0
    before = line.gdf.geometry.iloc[0]
    editor._start_move(screen(0, .003))
    QTest.mouseClick(window.map, Qt.LeftButton, pos=screen(.001, .003))
    assert not before.equals_exact(line.gdf.geometry.iloc[0], 1e-6)

    point = op_create_layer(window.store, "绘制点", "point", fields=["名称"]).layer
    select(point)
    window.edit_button.click()
    enter_value("学校")
    click(.003, .003)
    assert len(point.gdf) == 1 and point.gdf.iloc[0]["名称"] == "学校"
    editor.vertices.click()
    click(.003, .003)
    enter_value("小学")
    editor._edit_attributes()
    assert point.gdf.iloc[0]["名称"] == "小学"
    with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
        editor._delete_feature()
    assert point.gdf.empty
    window.undo()
    assert point.gdf.iloc[0]["名称"] == "小学"
    window.redo()
    assert point.gdf.empty

    polygon = op_create_layer(window.store, "绘制面", "polygon").layer
    select(polygon)
    window.edit_button.click()
    click(.002, .002)
    click(.003, .002)
    QTest.keyClick(window.map, Qt.Key_Backspace)
    assert len(editor.draft) == 1
    click(.004, .002)
    click(.004, .004)
    QTest.keyClick(window.map, Qt.Key_Return)
    assert len(polygon.gdf) == 1 and polygon.gdf.geometry.iloc[0].is_valid
    click(.006, .006)
    QTest.keyClick(window.map, Qt.Key_Escape)
    assert not editor.draft and len(polygon.gdf) == 1
    editor.vertices.click()
    middle = screen(.003, .002)
    QTest.mouseDClick(window.map, Qt.LeftButton, pos=middle)
    assert len(polygon.gdf.geometry.iloc[0].exterior.coords) == 5
    editor.row = 0
    editor.vertex = 0, 1
    editor._modify_vertex("delete")
    assert len(polygon.gdf.geometry.iloc[0].exterior.coords) == 4
    select(reference)
    window.edit_button.click()
    editor.vertices.click()
    click(0, .01)
    assert editor.row is not None
    editor._start_move(screen(0, .01))
    click(.001, .01)
    assert reference.source_path is None
    assert source.read_bytes() == original

    # 在独立临时会话中复开已编辑的几何，以及删除后仍保留类型的空点图层。
    editor.stop()
    database = AgentStore(root / "agent.db")
    workspace_project = database.ensure_default_project()
    window.agent_db = database
    window.project_id = workspace_project.id
    window.session_id = database.create_session(workspace_project.id, "测试").id
    window.store.cache_dir = root
    window.persist = True
    window._persist_state(force_cache=True)
    window._restore_session_layers()
    assert len(window.store.layers[line.id].gdf) == 1
    assert window.store.layers[point.id].geom_hint == "Point"
    assert window.store.layers[point.id].gdf.empty
    assert len(window.store.layers[polygon.id].gdf) == 1
    window.close()
    database.close()

a = Polygon([(0, 0), (5, 0), (5, 5), (0, 5)],
            [[(1, 1), (2, 1), (2, 2), (1, 2)]])
b = Polygon([(6, 6), (8, 6), (8, 8), (6, 8)])
parts = MultiPolygon([a, b])
hole = list(geometry_paths(parts))[1]
hole[1] = (2.5, 1)
edited = replace_path(parts, 1, hole)
assert edited.is_valid and edited.geoms[0].exterior.equals(a.exterior)
assert edited.geoms[1].equals(b)

network = gpd.GeoDataFrame(geometry=[
    LineString([(0, 0), (1, 0)]),
    LineString([(.5, -.5), (.5, .5)]),
    LineString([(0, .8), (1, .8)]),
], crs=4326)
index = SnapIndex([(network, None)], (-1, -1, 2, 2), with_trace=True)
assert len(index.trace(project(.1, 0), project(.5, .1), 1e-10)) == 3
assert index.trace(project(.1, 0), project(.5, .8), 1e-10) == []
assert index.snap(project(.5, .49), .0001, "vertex")[1] == "vertex"
assert index.snap(project(.2, .01), .0001, "edge")[1] == "edge"

print("PASS 点线面绘制、跨图层捕捉与跟踪、顶点编辑、属性与删除、撤销重做、会话恢复")
