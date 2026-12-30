"""大矢量图层短距离平移复用完整帧，且缓冲区包含屏幕外的实际要素。"""
import os
from pathlib import Path
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import shapely

from app.engine import Layer
from native.mapview import MapView


class RoadSource:
    count = 460_000
    path = "roads.shp"
    wgs_bounds_hint = (-30, -30, 30, 30)

    def meta(self):
        return {"count": self.count, "geomType": "LineString"}

    def iter_bbox(self, bbox, **_kwargs):
        # The eastern line initially lies outside the screen but inside the buffer.
        lines = [[(7, -5), (7, 5)], [(22, -5), (22, 5)]]
        for line in lines:
            if bbox[0] <= line[0][0] <= bbox[2]:
                yield shapely.linestrings([line])


app = QApplication([])
view = MapView()
view.resize(640, 480)
view.show()
# Keep the test on the streamed vector path instead of a pre-built wide view.
view._maybe_start_lod = lambda *_: None
layer = Layer("roads", "道路", _provider=RoadSource())
view.set_layers([layer])
view.set_view(5760, -2560, -2640)
view._start_render()


def pump_until(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert predicate()


try:
    pump_until(view._frame_usable)
    assert view._frame_view[3] > view.width()
    edge = view.lonlat_to_screen(22, 0).toPoint()
    assert edge.x() > view.width()

    epoch = view._epoch
    start = QPoint(420, 220)
    end = start - QPoint(55, 0)
    QTest.mousePress(view, Qt.LeftButton, pos=start)
    QTest.mouseMove(view, end)
    QTest.mouseRelease(view, Qt.LeftButton, pos=end)
    app.processEvents()
    assert view._frame_usable() and view._epoch == epoch
    assert not view._render_timer.isActive()
    # The cached image contains the revealed road, rather than just a wider blank margin.
    visible = view.lonlat_to_screen(22, 0).toPoint()
    assert visible.x() < view.width()
    tile_x = round(visible.x() + view._frame_view[1] - view.tx)
    tile_y = round(visible.y() + view._frame_view[2] - view.ty)
    image = view._frame.toImage()
    assert any(image.pixelColor(x, tile_y).alpha() > 0 for x in range(tile_x - 2, tile_x + 3))

    view.zoom_at(1.25)
    assert not view._frame_usable()
    pump_until(lambda: view._epoch > epoch and view._frame_usable())
    assert view._frame_view[0] == view.scale
    print("PASS 大线图层平移复用、边缘要素与缩放后重绘")
finally:
    view.close()
