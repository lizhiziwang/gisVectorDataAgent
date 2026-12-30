"""对话面板收起状态的持久化：关掉再开还是收起的，展开后配置项要清掉。

用法：python tools/test_chat_panel_state.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GIS_AGENT_PERSIST", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

import native.app as app_mod
from native.app import MainWindow

FAILS = []


def check(name, got, want=True):
    ok = got == want
    print(f"  {'OK  ' if ok else 'FAIL'} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


app = QApplication(sys.argv)
real_load, real_save = app_mod.load_cfg, app_mod.save_cfg
store = {"chat_panel_hidden": True}


def fake_load():
    cfg = dict(real_load())
    cfg.update(store)
    return cfg


def fake_save(cfg):
    store.clear()
    store.update(cfg)


app_mod.load_cfg, app_mod.save_cfg = fake_load, fake_save
try:
    win = MainWindow()
    win.resize(1400, 880)
    win.show()
    for _ in range(12):
        app.processEvents()
    print("[1] 上次是收起的 → 启动就收起")
    check("面板隐藏", win.chat_panel.isVisible(), False)
    check("右缘窄条在", win.chat_rail.isVisible(), True)
    check("拖拽把手也藏了", win.chat_handle.isVisible(), False)

    print("[2] 点窄条展开 → 配置项清掉")
    win.chat_rail.click()
    for _ in range(8):
        app.processEvents()
    check("面板回来了", win.chat_panel.isVisible(), True)
    check("窄条藏起来", win.chat_rail.isVisible(), False)
    check("配置里没有 chat_panel_hidden", "chat_panel_hidden" in store, False)

    print("[3] 再收起 → 写进配置")
    win.toggle_chat_panel(False)
    for _ in range(8):
        app.processEvents()
    check("面板收起", win.chat_panel.isVisible(), False)
    check("配置记了一笔", bool(store.get("chat_panel_hidden")), True)

    print("[4] 配置归一化：坏值当展开")
    from app.config import normalize
    check("1 → True", normalize({"chat_panel_hidden": 1}).get("chat_panel_hidden"), True)
    check("缺省 → False", normalize({}).get("chat_panel_hidden"), False)
    check("'x' → True（非空即真）",
          normalize({"chat_panel_hidden": "x"}).get("chat_panel_hidden"), True)
    win.close()
finally:
    app_mod.load_cfg, app_mod.save_cfg = real_load, real_save

print()
if FAILS:
    print(f"结论: FAIL（{len(FAILS)} 项）：" + "、".join(FAILS))
    sys.exit(1)
print("结论: PASS")
sys.exit(0)
