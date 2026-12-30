"""2D/3D 切换的界面回归：按钮、栈页、失败回退。

用法：.venv/Scripts/python.exe tools/test_map3d_ui.py
默认（offscreen）验证「没有 OpenGL 上下文时退回二维」；桌面会话下验证真正进入三维。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.raster import read_info
from native.app import MainWindow

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1100, 760)
    win.show()
    info = read_info(ROOT / "samples" / "raster" / "dem.tif")
    dem = win.store.add_raster(info, "DEM 高程")
    win.visible[dem.id] = True
    win.refresh_layers(fit=True)
    QTest.qWait(120)

    check("3D 按钮存在且未选中", (win.btn3d.isChecked(), win.btn3d.text()), (False, "3D"))
    win.btn3d.click()
    QTest.qWait(700)

    if app.platformName() in ("offscreen", "minimal"):
        # 没有 GL：必须自动退回二维，不能留下空白页 / 勾着按钮
        check("无 GL 时退回二维", win.map3d_active, False)
        check("按钮取消勾选", win.btn3d.isChecked(), False)
        check("栈回到二维页", win.map_stack.currentIndex(), 0)
        check("状态栏说明原因", "三维渲染不可用" in win.st_msg.text(), True)
    else:
        check("进入三维", win.map3d_active, True)
        check("当前是三维页", win.map_stack.currentIndex(), 1)
        check("控件上下文有效", bool(win.map3d and win.map3d.isValid()), True)
        check("场景已构建", bool(win.map3d and win.map3d.scene_model()), True)
        check("无 GL 错误", win.map3d.gl_error() if win.map3d else "?", "")
        win.btn3d.click()
        QTest.qWait(100)
        check("退出三维", (win.map3d_active, win.map_stack.currentIndex()), (False, 0))

    win.close()
    app.quit()
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
