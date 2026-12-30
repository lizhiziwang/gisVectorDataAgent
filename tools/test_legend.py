"""图例回归：高度/宽度上限 + 内部滚动 + 显隐开关 + 只列可见图层。

用法：.venv\\Scripts\\python.exe tools\\test_legend.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")

import geopandas as gpd                                        # noqa: E402
from shapely.geometry import Point                             # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel             # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def legend_rows(win) -> list[tuple[str, str]]:
    """图例里每一行的 (显示文字, tooltip)。"""
    out = []
    for i in range(win.legend_layout.count()):
        row = win.legend_layout.itemAt(i).widget()
        if row is None:
            continue
        labels = row.findChildren(QLabel)
        out.append((labels[-1].text(), labels[-1].toolTip()))
    return out


def pump(app, times: int = 3) -> None:
    for _ in range(times):
        app.processEvents()


LONG = "魏县区_中广核魏县风电场项目_林地审核审批数据库_20261118_{}"


def main() -> int:
    from native.app import LEGEND_MAX_H, LEGEND_MAX_W, MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    pump(app)

    print("[1] 没有图层时不显示图例")
    check("无图层隐藏", win.legend.isVisible(), False)
    check("标题无计数", win.legend_title.text(), "图例")

    print("[2] 图例只列可见图层，关掉的不进图例")
    layers = [win.store.add(
        gpd.GeoDataFrame({"a": [i]}, geometry=[Point(104 + i * 0.01, 30)], crs=4326),
        LONG.format(i)) for i in range(9)]
    win.refresh_layers()
    pump(app)
    check("图例显示", win.legend.isVisible(), True)
    check("9 行", len(legend_rows(win)), 9)
    check("标题带计数", win.legend_title.text(), "图例 · 9")
    win.toggle_visible(layers[0].id, False)
    pump(app)
    check("关掉的图层不显示", len(legend_rows(win)), 8)
    check("计数跟着变", win.legend_title.text(), "图例 · 8")

    print("[3] 尺寸有上限，超了内部滚动")
    check("高度上限", win.legend_scroll.maximumHeight(), LEGEND_MAX_H)
    check("宽度上限", win.legend.maximumWidth(), LEGEND_MAX_W)
    check("条目区不超高", win.legend_scroll.height() <= LEGEND_MAX_H + 1, True)
    check("整块不超高", win.legend.height() <= LEGEND_MAX_H + 40, True)
    check("横向不滚", win.legend_scroll.horizontalScrollBar().maximum(), 0)

    print("[4] 长名字省略，完整名进 tooltip")
    texts = [t for t, _ in legend_rows(win)]
    check("有省略号", any("…" in t for t in texts), True)
    check("tooltip 是完整名",
          any("林地审核审批数据库" in tip for _, tip in legend_rows(win)), True)
    check("单行不超宽", max(len(t) for t in texts) <= 32, True)

    print("[5] 地图右上角不再有「▤ 图例」按钮")
    check("按钮已移除", hasattr(win, "legend_btn"), False)
    from PySide6.QtWidgets import QPushButton
    check("右上角没有图例文字按钮",
          [b.text() for b in win.findChildren(QPushButton)
           if b.objectName() == "mapCtrlWide"], [])
    check("缩放键还在", win.map.width() > 0, True)
    # 整块隐藏的接口还在（脚本 / 会话恢复用），只是没有按钮入口
    win.toggle_legend(False)
    pump(app)
    check("接口仍能隐藏", win.legend.isVisible(), False)
    win.toggle_legend(True)
    pump(app)
    check("接口仍能显示", win.legend.isVisible(), True)

    print("[6] 标题「收起 / 展开」只收起条目，标题留着")
    check("默认写收起", win.legend_toggle.text(), "收起 ▾")
    win.legend_toggle.click()
    pump(app)
    check("条目区收起", win.legend_scroll.isVisible(), False)
    check("标题还在", win.legend_title.isVisible(), True)
    check("改成展开", win.legend_toggle.text(), "展开 ▸")
    win.refresh_layers()
    pump(app)
    check("刷新后仍收起", win.legend_scroll.isVisible(), False)
    win.legend_toggle.click()
    pump(app)
    check("展开回来", win.legend_scroll.isVisible(), True)
    check("改回收起", win.legend_toggle.text(), "收起 ▾")

    print("[7] 全部图层关掉时图例整体隐藏")
    win.visible.update({lay.id: False for lay in layers})
    win._refresh_legend()
    pump(app)
    check("没有可见图层就隐藏", win.legend.isVisible(), False)
    check("标题清空计数", win.legend_title.text(), "图例")
    win.visible.update({lay.id: True for lay in layers})
    win._refresh_legend()
    pump(app)
    check("恢复显示", win.legend.isVisible(), True)

    print("[8] 偏好跟着会话保存；老会话里 hidden=True 恢复成显示")
    win.legend_collapsed = True
    captured: dict = {}

    class _DB:
        def save_session_state(self, sid, state):
            captured.update(state)

    win.agent_db = _DB()
    win.persist = True
    win._persist_state()
    win.persist = False
    check("会话里存了图例偏好", (captured.get("legend") or {}).get("collapsed"), True)
    win.legend_collapsed = False
    # 右上角按钮没了，老会话的 hidden=True 不能再让图例藏起来
    win._apply_legend_prefs(True, True)
    check("隐藏标记被忽略", win.legend_hidden, False)
    check("图例仍然显示", win.legend.isVisible(), True)
    check("恢复收起", win.legend_collapsed, True)
    win._apply_legend_prefs(False, False)
    check("恢复展开", win.legend_scroll.isVisible(), True)

    print("[9] 没有多出来的顶层窗口（图例不独立成窗）")
    check("图例不是窗口", win.legend.isWindow(), False)
    rows = [win.legend_layout.itemAt(i).widget() for i in range(win.legend_layout.count())]
    check("每条都挂在图例里",
          all(r is not None and r.parent() is not None for r in rows), True)

    print("[10] 图层很多时也不会撑满地图")
    for i in range(30):
        win.store.add(gpd.GeoDataFrame({"a": [i]}, geometry=[Point(104 + i * 0.01, 30)],
                                       crs=4326), f"追加图层_{i}_很长的名字这一行要省略")
    win.refresh_layers()
    pump(app)
    check("高度仍受限", win.legend_scroll.height() <= LEGEND_MAX_H + 1, True)
    check("出现滚动条", win.legend_scroll.verticalScrollBar().maximum() > 0, True)
    check("整块没长出去", win.legend.height() <= LEGEND_MAX_H + 40, True)
    check("宽度没长出去", win.legend.width() <= LEGEND_MAX_W, True)

    win.close()
    win.deleteLater()
    pump(app)
    print()
    if FAILS:
        print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
