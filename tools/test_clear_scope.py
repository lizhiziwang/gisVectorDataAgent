"""「清空对话」不清图层、「清空全部图层」不动对话 —— 两者的边界。

背景：聊天头部那个 ⟲ 原本接到 `clear_all`，点一下把图层和对话一起清了；
用户只是想换个话题，图层列表却空了。现在拆成两个动作：

  · `clear_chat()`    —— ⟲ 按钮 / 换话题：清对话、开新会话，图层原样。
  · `clear_layers()`  —— 图层列表空白处右键：删全部图层，对话不动。

用法：python tools/test_clear_scope.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

import geopandas as gpd
from shapely.geometry import box

from native.app import MainWindow

FAILS = []


def check(name, got, want=True):
    ok = got == want
    print(f"  {'OK  ' if ok else 'FAIL'} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


app = QApplication(sys.argv)
win = MainWindow()
win.resize(1400, 900)
win.show()
for _ in range(12):
    app.processEvents()


def add_layers(n):
    for i in range(n):
        gdf = gpd.GeoDataFrame(
            {"n": [i]},
            geometry=[box(117 + i * 0.01, 27, 117.01 + i * 0.01, 27.01)],
            crs="EPSG:4326")
        win.store.add(gdf, f"图层{i + 1}", source="测试")
    win.refresh_layers()
    app.processEvents()


def chat_items():
    """对话区里除末尾 stretch 之外的控件数。"""
    return max(0, win.chat.msg_layout.count() - 1)


add_layers(3)
win.chat.add_agent("你好", None)
app.processEvents()
check("准备：3 个图层", len(win.store.layers), 3)
check("准备：列表 3 行", win.layer_list.count(), 3)
check("准备：对话有内容", chat_items() > 0, True)

print("[1] 点聊天头部的 ⟲ → 只清对话")
win.chat.clear_btn.click()
# 状态栏是同步写的；processEvents 之后会被渲染进度盖掉（后台合成队列还在跑）
check("状态提示", win.st_msg.text(), "已清空对话（图层保留）")
app.processEvents()
check("图层还在（store）", len(win.store.layers), 3)
check("图层还在（列表）", win.layer_list.count(), 3)
check("图层还在（图例）", win.legend_title.text(), "图例 · 3")
check("对话已清空（只剩问候）", chat_items(), 1)
check("地图仍有图层", len(getattr(win.map, "_layers", None) or win.store.layers), 3)

print("[2] 图层列表空白处右键 → 清空全部图层，对话不动")
win.chat.add_agent("这条要留下", None)
app.processEvents()
before_chat = chat_items()
real_q = QMessageBox.question
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
try:
    win.clear_layers()
    app.processEvents()
finally:
    QMessageBox.question = real_q
check("图层清空（store）", len(win.store.layers), 0)
check("图层清空（列表）", win.layer_list.count(), 0)
check("图例跟着空", win.legend_title.text(), "图例")
check("对话没被动", chat_items() == before_chat, True)
check("状态提示", "已清空 3 个图层" in win.st_msg.text(), True)

print("[3] 取消确认框 → 一个图层都不删")
add_layers(2)
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
try:
    win.clear_layers()
    app.processEvents()
finally:
    QMessageBox.question = real_q
check("取消后图层还在", len(win.store.layers), 2)

print("[4] 空白处右键菜单里有「清空全部图层」，行上右键没有")
blank_menu = win._empty_layer_menu()
blank_actions = [act.text() for act in blank_menu.actions()]
blank_enabled = [act.isEnabled() for act in blank_menu.actions()]
row_menu = win._layer_menu_actions(win.layer_list.item(0).data(Qt.UserRole))
row_actions = [act.text() for act in row_menu.actions()] if row_menu else []

check("空白处菜单只有清空图层项", blank_actions, ["清空全部图层（2 个）…"])
check("空白处菜单项可点", blank_enabled, [True])
check("行上的菜单不含清空全部图层",
      any("清空全部图层" in a for a in row_actions), False)
check("行上的菜单是单层菜单", "缩放到图层" in row_actions, True)

# 没有图层时那一项要灰掉
print("[5] 没有图层时那一项灰掉")
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
try:
    win.clear_layers()
    app.processEvents()
finally:
    QMessageBox.question = real_q
check("图层已空", len(win.store.layers), 0)
empty_menu = win._empty_layer_menu()
check("空列表文案不带数量", [a.text() for a in empty_menu.actions()],
      ["清空全部图层"])
check("空列表那一项灰掉", [a.isEnabled() for a in empty_menu.actions()], [False])

win.close()
print()
if FAILS:
    print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
    sys.exit(1)
print("结论: PASS")
sys.exit(0)
