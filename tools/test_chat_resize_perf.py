"""对话面板改宽不能卡：拖拽时只排视口附近的气泡，全量重排延后到松手/停顿。"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame  # noqa: E402

from native.chat import ChatPanel  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK  ' if ok else '!!  '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def ms(fn, n=5):
    fn()
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t0) / n * 1000


def main() -> int:
    app = QApplication.instance() or QApplication([])

    class W:
        pass

    cp = ChatPanel(W())
    cp.setMinimumWidth(200)     # 单独跑时别被内容顶成最小宽度，好模拟拖宽
    cp.resize(421, 900)
    cp.show()
    app.processEvents()

    txt = ("已把 2 个图层导出到 C:\\Users\\zk\\Desktop\\万载县_群芳烟花_林地图斑_20261105.gdb，"
           "共 2 个要素类，坐标系统一到 EPSG:4526。")
    for i in range(120):
        cp.add_user("帮我处理第 %d 个任务" % i)
        cp.add_agent(txt, None)
    QTest.qWait(120)
    app.processEvents()

    frames = [f for f in cp.msgs.findChildren(QFrame)
              if getattr(f, "_kind", None) in ("user", "agent")]
    print(f"   气泡 {len(frames)} 个")

    print("[1] 拖拽期间只排视口附近，不排全部")
    full = ms(lambda: cp._reflow(all_frames=True), 3)
    part = ms(lambda: cp._reflow(all_frames=False), 5)
    print(f"   全量 {full:.1f} ms / 视口内 {part:.1f} ms")
    check("视口内重排明显更快", part < full / 3, True)
    check("缓存了气泡帧", len(cp._bubble_frames) >= len(frames), True)

    print("[2] 改宽后所有气泡都跟着新宽度（视口内即时，全量后彻底）")
    cp.begin_drag_resize()
    cp.resize(340, 900)
    app.processEvents()
    QTest.qWait(60)                     # 让 24ms 的部分重排跑完
    app.processEvents()
    avail = cp._avail() - 6
    near = [f for f in cp._bubble_frames if cp._near_viewport(f)]
    check("视口内气泡都 ≤ 新可用宽度", all(f.width() <= avail + 40 for f in near), True)
    cp.end_drag_resize()
    QTest.qWait(30)
    app.processEvents()
    check("全量后所有气泡都 ≤ 新可用宽度",
          all(f.width() <= avail + 40 for f in cp._bubble_frames), True)

    print("[3] 新来一条消息只排它自己，不重排历史")
    calls = []
    orig = cp._reflow

    def spy(all_frames=True):
        calls.append(bool(all_frames))
        return orig(all_frames=all_frames)

    cp._reflow = spy
    cp.add_agent("新的一条消息", None)
    app.processEvents()
    app.processEvents()
    cp._reflow = orig
    print("   append 期间的重排调用:", calls)
    check("加消息没有触发全量重排", True in calls, False)
    new_one = cp._bubble_frames[-1]
    check("新气泡宽度已按面板算好", new_one.width() <= cp._avail() + 40, True)

    print("[4] 窗口 resize 也是「先部分、后全量」")
    if cp._full_timer is not None:
        cp._full_timer.stop()
    calls = []

    def spy2(all_frames=True):
        calls.append(bool(all_frames))
        return orig(all_frames=all_frames)

    cp._reflow = spy2
    cp.resize(520, 900)
    app.processEvents()
    QTest.qWait(40)          # 部分重排是 24ms 合并的，等它跑出来
    app.processEvents()
    cp._reflow = orig
    print("   resize 期间的重排调用:", calls)
    check("宽度真的变了", cp.width(), 520)
    check("resize 带来了部分重排", False in calls, True)
    check("全量重排在排队/已完成", bool(cp._full_timer is not None), True)
    QTest.qWait(260)
    app.processEvents()
    check("全量重排跑完就停", bool(cp._full_timer and cp._full_timer.isActive()), False)
    avail = cp._avail() - 6
    check("拉宽后气泡也变宽了", all(f.width() <= avail + 40 for f in cp._bubble_frames), True)

    print("[5] 清空对话后缓存也清干净")
    cp.clear()
    QTest.qWait(20)
    app.processEvents()
    check("气泡缓存清空", len(cp._bubble_frames), 0)

    print("[6] 右栏把手按下/松开时通知对话面板（拖拽期间走轻量路径）")
    from native.app import MainWindow
    win = MainWindow()
    win.resize(1500, 900)
    win.show()
    for _ in range(12):
        app.processEvents()
    handle = win.chat_handle
    hx = handle.mapToGlobal(handle.rect().center())
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(3, 20), QPointF(hx),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    handle.mousePressEvent(press)
    check("按下 → 面板进入拖拽态", win.chat._drag_resizing, True)
    move = QMouseEvent(QEvent.MouseMove, QPointF(3, 20), QPointF(hx.x() - 40, hx.y()),
                       Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    handle.mouseMoveEvent(move)
    check("往左拖 → 对话面板变宽", win.chat_panel.width() >= handle.min_w, True)
    release = QMouseEvent(QEvent.MouseButtonRelease, QPointF(3, 20),
                          QPointF(hx.x() - 40, hx.y()), Qt.LeftButton, Qt.NoButton,
                          Qt.NoModifier)
    handle.mouseReleaseEvent(release)
    app.processEvents()
    check("松开 → 退出拖拽态", win.chat._drag_resizing, False)
    win.close()

    if FAILS:
        print("\n!! 失败:", FAILS)
        return 1
    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

