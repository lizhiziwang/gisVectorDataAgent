"""在真实 OpenGL 上校验多采样边缘、中间帧与连续绘制。"""
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "windows" if sys.platform == "win32" else "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QApplication

from native.glraster import GLTarget


app = QApplication([])
target = GLTarget(96, 64, 1.25)
if not target.ok:
    print(f"SKIP OpenGL 多采样不可用：{target.why}")
    sys.exit(0)

try:
    assert target.fbo.format().samples() >= 2
    frames = []

    def draw(painter, snapshot):
        painter.setPen(QPen(QColor("#2f6fed"), 1.0))
        painter.drawLine(QPointF(3, 3), QPointF(80, 43.5))
        frames.append(snapshot())
        painter.fillRect(QRectF(25, 50, 14, 6), QColor("#c96442"))

    final = target.paint(draw)
    assert final is not None and frames[0] is not None
    middle = frames[0]
    assert middle.width() == 120 and middle.height() == 80
    assert middle.devicePixelRatio() == final.devicePixelRatio() == 1.25
    assert any(0 < middle.pixelColor(x, y).alpha() < 255
               for x in range(middle.width()) for y in range(middle.height()))
    assert middle.pixelColor(39, 65).alpha() == 0
    assert final.pixelColor(39, 65).name() == "#c96442"
    target.resize(80, 50, 1)
    cleared = target.paint(lambda _painter, _snapshot: None)
    assert cleared is not None and cleared.width() == 80
    assert cleared.pixelColor(35, 25).alpha() == 0
    print(f"PASS OpenGL {target.fbo.format().samples()}× MSAA、连续绘制和尺寸变化")
finally:
    target.release()
