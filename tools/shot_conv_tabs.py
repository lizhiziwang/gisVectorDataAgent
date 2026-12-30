"""右栏标签页：默认对话 / 空白页 / 终端，真实字体、不上屏。"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ["GIS_AGENT_PERSIST"] = "0"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
import native.app as app_mod  # noqa: E402

# 截图别跟着本机设置跑（用户拖过的面板/输入框高度会让整页比例失真）
_real_load = app_mod.load_cfg
_fixed = {"chat_panel_width": 470, "chat_input_height": 60,
          "left_panel_width": 272, "flow_chat_input_height": 64}


def _fake_load():
    cfg = dict(_real_load())
    for k in _fixed:
        cfg.pop(k, None)
    cfg.update(_fixed)
    return cfg


app_mod.load_cfg = _fake_load
app_mod.save_cfg = lambda cfg: None

from native.app import MainWindow  # noqa: E402

win = MainWindow()
win.setAttribute(Qt.WA_DontShowOnScreen, True)
win.resize(1500, 900)
win.show()
for _ in range(12):
    app.processEvents()

win.chat.add_user("把项目红线和林地图斑导出一份新的 gdb 到桌面")
win.chat.add_agent("已把 2 个图层导出到桌面同一个 .gdb，坐标系统一到 EPSG:4526。")
for _ in range(6):
    app.processEvents()


def shot(name: str) -> None:
    for _ in range(6):
        app.processEvents()
    # 光标在闪，截图时强制亮着（不然可能拍到「灭」的那一帧）
    for page in list(getattr(win, "_conv_pages", [])):
        panel = page.get("panel")
        if hasattr(panel, "view"):
            panel.view._caret_on = True
            panel.view.viewport().update()
    app.processEvents()
    out = ROOT / "tmp" / name
    win.chat_panel.grab().save(str(out))
    print("saved", out)


# 1) 空白标签页：让你选对话还是终端
win.tab_add.click()
shot("conv_tab_empty.png")

# 2) 新建终端：真跑一条命令
win.conv_stack.currentWidget().term_btn.click()
for _ in range(6):
    app.processEvents()
term = win.conv_stack.currentWidget()
end = time.time() + 25
while time.time() < end and term._init_pending:
    app.processEvents()
    time.sleep(0.02)
time.sleep(0.4)
term.run("cd data")
time.sleep(0.9)
term.run("dir flows -Name")
end = time.time() + 20
while time.time() < end:                       # 等提示符回来，别抓在重绘中间
    app.processEvents()
    text = term.screen.plain_text()
    if text.rstrip().endswith(">") and "修复" in text:
        break
    time.sleep(0.05)
time.sleep(0.5)
for _ in range(8):
    app.processEvents()
shot("conv_tab_terminal.png")

# 2b) 换个 shell：独立装的 bash 也能开（Tab 补全见 test_terminal [15]）
ids = [term.shell_box.itemData(i) for i in range(term.shell_box.count())]
if "bash" in ids:
    term.select_shell("bash")
    end = time.time() + 25
    while time.time() < end and term._init_pending:
        app.processEvents()
        time.sleep(0.02)
    time.sleep(0.4)
    term.run("cd data && pwd && ls flows")
    end = time.time() + 15
    while time.time() < end:
        app.processEvents()
        if "flows" in term.screen.plain_text().split("ls flows", 1)[-1]:
            break
        time.sleep(0.05)
    time.sleep(0.4)
    for _ in range(8):
        app.processEvents()
    shot("conv_tab_bash.png")

# 2c) 整窗看一眼：标签条 + 终端在地图旁边
for _ in range(6):
    app.processEvents()
win.grab().save(str(ROOT / "tmp" / "conv_window_terminal.png"))
print("saved", ROOT / "tmp" / "conv_window_terminal.png")

# 3) 再建一个对话标签，看标签条上的三个页
win.tab_add.click()
for _ in range(4):
    app.processEvents()
win.conv_stack.currentWidget().chat_btn.click()
for _ in range(10):
    app.processEvents()
win.chat.add_user("这个标签页里再聊一件事")
win.chat.add_agent("好，这个对话和「空间分析助手」各聊各的，图层共用。")
shot("conv_tabs.png")

print("tabs:", [win.conv_tabs.tabText(i) for i in range(win.conv_tabs.count())])
win.close()
