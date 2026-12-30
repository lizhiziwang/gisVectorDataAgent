"""界面主题：参照 Claude Code 桌面端的视觉语言重做。

设计要点（都是 Claude Code 那边的做法）：
· **近乎单色**：暖白纸色底 + 近黑文字，全界面只有一处强调色（陶土橙）；
· **少边框、无阴影**：分隔靠 1px 暖灰细线，容器不用大圆角卡片；
· **对话不像气泡**：助手回复是纯文本段落，用户消息是一块浅色底块；
· **工具调用收成一行**：状态点 + 名称 + 耗时，细节缩进在下面（可折叠）；
· **输入区是一个整体**：圆角容器里放输入框 + 圆形发送键。
"""

COLORS = {
    "bg": "#faf9f5",          # 纸白
    "bg2": "#f3f1ea",         # 侧栏 / 浅填充
    "panel": "#ffffff",
    "line": "#e7e3d8",        # 暖灰细线
    "line2": "#d8d3c4",
    "ink": "#1f1e1d",
    "ink2": "#43413c",
    "muted": "#6f6c64",
    "faint": "#9a968c",
    "accent": "#c96442",      # 陶土橙（文字/描边）
    "accent_fill": "#d97757", # 陶土橙（填充）
    "accent_weak": "#f6ece6",
    "ok": "#3f7d58",
    "warn": "#a9762b",
    "err": "#b04a3f",
}

QSS = """
* { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif; }
QWidget { color: #1f1e1d; font-size: 12px; }
QMainWindow, #central { background: #faf9f5; }

QFrame#panel {
    background: #f3f1ea;
    border: none;
    border-right: 1px solid #e7e3d8;
    border-radius: 0px;
}
QFrame#chatPanel {
    background: #ffffff;
    border: none;
    border-left: 1px solid #e7e3d8;
}
QWidget#chatArea { background: transparent; }
/* 对话面板左边缘的拖拽把手：默认几乎看不见，悬停/拖动时才显形 */
QFrame#resizeHandle {
    background: transparent;
    border-left: 1px solid #e7e3d8;
}
QFrame#resizeHandle:hover { background: #f0ece1; border-left: 1px solid #d97757; }
/* 左栏「图层 / 工具库」之间的分隔条：平时就是那条 1px 细线，悬停才显形 */
QSplitter#sideSplit::handle:vertical {
    background: transparent;
    border-top: 1px solid #e7e3d8;
}
QSplitter#sideSplit::handle:vertical:hover {
    background: #f0ece1;
    border-top: 1px solid #d97757;
}
QTreeWidget#toolTree { background: transparent; border: none; padding: 2px 8px; }
QTreeWidget#toolTree::item { height: 25px; padding: 2px 4px; }
QTreeWidget#toolTree::item:hover { background: #f2efe6; }
QTreeWidget#toolTree::item:selected { background: #f6ece6; color: #a84c30; }
QFrame#actionSeparator { background: #e7e3d8; border: none; }
QFrame#digitizeBar { background: #f8f4ed; border-bottom: 1px solid #e7e3d8; }
QFrame#digitizeSeparator { background: #e2dbcd; border: none; }
QLabel#digitizeLayer { color: #43413c; font-weight: 600; padding: 0 4px; }
QLabel#digitizeHint { color: #6f6c64; font-size: 11px; padding-left: 4px; }
QToolButton#digitizeButton {
    background: transparent; color: #43413c; border: 1px solid transparent;
    border-radius: 5px; padding: 1px 4px; font-size: 12px;
}
QToolButton#digitizeButton:hover { background: #eee9de; }
QToolButton#digitizeButton:pressed { background: #e9e2d5; }
QToolButton#digitizeButton:focus { border-color: #c96442; }
QToolButton#digitizeButton:disabled { color: #a29a8b; }
QToolButton#digitizeButton:checked, QToolButton#actionButton:checked {
    background: #f6ece6; color: #a84c30; border-color: #e4c5b8;
}
QToolButton#digitizeButton[popupMode="1"] { padding-right: 15px; }
QToolButton#digitizeButton::menu-button { width: 13px; border: none; }
QFrame#actionBar { background: #faf9f5; border-bottom: 1px solid #e7e3d8; }
QToolButton#actionButton { background: transparent; border: 1px solid transparent;
    border-radius: 5px; padding: 1px 3px; color: #43413c; font-size: 11px; }
QToolButton#actionButton:hover { background: #f2efe6; }
QToolButton#actionButton:pressed { background: #eae6da; }
QToolButton#actionButton:focus { border-color: #c96442; }
QFrame#topbar { background: #faf9f5; border-bottom: 1px solid #e7e3d8; }
QLabel#brandTitle { font-size: 14px; font-weight: 600; color: #1f1e1d; }
QLabel#brandSub { font-size: 11px; color: #8d897e; }
QLabel#panelTitle {
    font-size: 11px; font-weight: 500; color: #6f6c64; letter-spacing: .6px;
}
QLabel#muted { color: #6f6c64; font-size: 11px; }
QLabel#tiny { color: #9a968c; font-size: 10px; }

QProgressBar#loadProg {
    background: #ece8db; border: none; border-radius: 2px;
}
QProgressBar#loadProg::chunk { background: #d97757; border-radius: 2px; }

QLabel#badge {
    background: #ece8db; color: #6f6c64; border-radius: 8px;
    padding: 0px 6px; font-size: 10px;
}

/* ---- 任务中心 ---- */
QFrame#taskCenter {
    background: #fbfaf6;
    border: none;
    border-bottom: 1px solid #e7e3d8;
}
QFrame#taskHead { background: #fbfaf6; border: none; }
QFrame#taskHead:hover { background: #f5f2e9; }
QLabel#taskHeadTitle { font-size: 11px; font-weight: 500; color: #6f6c64; }
QLabel#taskBadge {
    background: #f6ece6; color: #b0522f; border-radius: 8px;
    padding: 0px 6px; font-size: 10px;
}
QScrollArea#taskScroll { background: #fbfaf6; border: none; }
QWidget#taskBody { background: #fbfaf6; }
QFrame#taskRow {
    background: #fbfaf6;
    border: none;
    border-top: 1px solid #efece2;
}
QFrame#taskRow:hover { background: #f5f2e9; }
QLabel#taskDot { font-size: 12px; }
QLabel#taskTitle { font-size: 12px; color: #43413c; }
QLabel#taskSub { font-size: 10px; color: #9a968c; }

/* ---- 地图顶部任务通知 ---- */
QFrame#taskNotice {
    background: #fbfaf6;
    border: 1px solid #ddd8ca;
    border-radius: 10px;
}
QLabel#taskNoticeTitle { color: #43413c; font-size: 11px; font-weight: 600; }
QLabel#taskNoticeBadge {
    background: #f6ece6; color: #b0522f; border-radius: 7px;
    padding: 0px 6px; font-size: 10px;
}
QPushButton#taskNoticeClear {
    background: transparent; border: none; color: #8a8578;
    font-size: 10px; padding: 1px 4px;
}
QPushButton#taskNoticeClear:hover { color: #43413c; }
QFrame#taskNoticeRow { background: transparent; border: none; border-top: 1px solid #ece7db; }
QLabel#taskNoticeName { color: #1f1e1d; font-size: 12px; font-weight: 500; }
QLabel#taskNoticeSub { color: #8a8578; font-size: 10px; }
QPushButton#taskNoticeClose {
    background: transparent; border: none; color: #9a968c;
    font-size: 14px; padding: 0px;
}
QPushButton#taskNoticeClose:hover { color: #43413c; }

/* ---- 记忆管理面板 ---- */
QTreeWidget#memoryTree {
    background: #ffffff; border: 1px solid #e7e3d8; border-radius: 7px;
    font-size: 12px;
}
QTreeWidget#memoryTree::item { padding: 3px 2px; }
QTreeWidget#memoryTree::item:selected { background: #f6ece6; color: #1f1e1d; }

/* ---- 左栏：图层 / 工作区页签 ---- */
QTabWidget#sideTabs::pane { border: none; background: transparent; }
QTabWidget#sideTabs QTabBar::tab {
    background: transparent; color: #8a8578; border: none;
    padding: 5px 10px 4px 10px; font-size: 11px;
}
QTabWidget#sideTabs QTabBar::tab:selected {
    color: #1f1e1d; font-weight: 600;
    border-bottom: 2px solid #b0522f;
}
QTabWidget#sideTabs QTabBar::tab:hover { color: #43413c; }

/* ---- 左栏下半块：工具库 / 数据库页签（和上面一块同一套下划线样式） ---- */
QTabWidget#dataTabs::pane { border: none; background: transparent; }
QTabWidget#dataTabs QTabBar::tab {
    background: transparent; color: #8a8578; border: none;
    padding: 5px 10px 4px 10px; font-size: 11px;
}
QTabWidget#dataTabs QTabBar::tab:selected {
    color: #1f1e1d; font-weight: 600;
    border-bottom: 2px solid #b0522f;
}
QTabWidget#dataTabs QTabBar::tab:hover { color: #43413c; }

/* ---- 左栏：数据库连接 ---- */
QFrame#dbPanel { background: transparent; }
QLabel#dbEmpty { color: #8a8578; font-size: 11px; }
QToolButton#rowMenu {
    border: none; background: transparent; color: #8a8578;
    font-size: 14px; padding: 0px 3px; border-radius: 5px;
}
QToolButton#rowMenu:hover { background: #f2efe6; color: #43413c; }
QLineEdit#dbFilter {
    background: #f7f5ee; border: 1px solid #e7e3d8; border-radius: 6px;
    padding: 4px 7px; font-size: 11px; color: #43413c;
    min-height: 16px;
}
QLineEdit#dbFilter:focus { border-color: #c9bda8; }
/* 树背景透明：左栏窄，浅色底上一块纯白会像「挖了个洞」，空的时候尤其明显 */
QTreeWidget#dbTree {
    background: transparent; border: none; font-size: 11px; outline: none;
}
QTreeWidget#dbTree::item { padding: 3px 2px; border: none; }
QTreeWidget#dbTree::item:selected { background: #f1e7df; color: #1f1e1d; }
QTreeWidget#dbTree::item:hover { background: #f4efe6; }
QTreeWidget#dbTree QHeaderView { background: transparent; }
QTreeWidget#dbTree QHeaderView::section {
    background: transparent; border: none; border-bottom: 1px solid #e7e3d8;
    color: #a8a395; font-size: 10px; padding: 2px 4px 3px 4px;
}
/* 底栏（读表上限 + 提示）用一条细线和树分开 */
QFrame#dbFooter { background: transparent; border-top: 1px solid #e7e3d8; }
QFrame#workspace { background: transparent; }
QLineEdit#workspaceSearch {
    background: #f7f5ee; border: 1px solid #e7e3d8; border-radius: 6px;
    padding: 3px 7px; margin: 0px 10px 4px 10px; font-size: 11px;
    color: #43413c;
}
QLineEdit#workspaceSearch:focus { border-color: #c9bda8; }
QTreeWidget#workspaceTree {
    background: transparent; border: none; font-size: 11px;
    outline: none;
}
QTreeWidget#workspaceTree::item { padding: 2px 1px; }
QTreeWidget#workspaceTree::item:selected { background: #f6ece6; color: #1f1e1d; }
QTreeWidget#workspaceTree QHeaderView::section {
    background: transparent; border: none; border-bottom: 1px solid #e7e3d8;
    color: #8a8578; font-size: 10px; padding: 2px 4px;
}
QLabel#pill {
    background: transparent; color: #6f6c64; border: 1px solid #e0dbcd;
    border-radius: 11px; padding: 2px 10px; font-size: 11px;
}
QLabel#pillOn {
    background: #f6ece6; color: #b0522f; border: 1px solid #eccfc0;
    border-radius: 11px; padding: 2px 10px; font-size: 11px;
}

QPushButton {
    background: transparent; color: #43413c;
    border: 1px solid #ddd8ca; border-radius: 7px;
    padding: 4px 11px; font-size: 12px;
}
QPushButton:hover { background: #f2efe6; border-color: #cfc9b8; color: #1f1e1d; }
QPushButton:pressed { background: #eae6da; }
QPushButton:disabled { color: #b6b1a4; border-color: #ebe7db; }

QPushButton#primary {
    background: #d97757; color: #ffffff; border: 1px solid #d97757; font-weight: 500;
}
QPushButton#primary:hover { background: #c96442; border-color: #c96442; }
QPushButton#primary:disabled { background: #e8cec2; border-color: #e8cec2; color: #ffffff; }

QPushButton#send {
    background: #d97757; border: none; border-radius: 15px; padding: 0px;
}
QPushButton#send:hover { background: #c96442; }
QPushButton#send:pressed { background: #b85738; }
QPushButton#send:disabled { background: #eee7db; }

QPushButton#icon {
    padding: 0px; border-radius: 7px; font-size: 13px; color: #6f6c64;
    background: transparent; border: 1px solid transparent;
}
QPushButton#icon:hover { background: #f2efe6; border-color: #ddd8ca; }

/* 地图右上角 放大 / 缩小 / 全图：白底卡片，避免压在暖白地图上“消失” */
QPushButton#mapCtrl {
    padding: 0px; border-radius: 8px;
    font-size: 15px; font-weight: 500; color: #3f3d37;
    background: #f1ecdf; border: 1px solid #c6bead;
}
QPushButton#mapCtrl:hover {
    background: #e7e0d1; border-color: #b4ab98; color: #1f1e1d;
}
QPushButton#mapCtrl:pressed {
    background: #ddd5c4; border-color: #a99f8a;
}
QPushButton#mapCtrl:checked {
    background: #d97757; border-color: #c96442; color: #ffffff;
}
QWidget#compareHandle {
    background: #c6bead;
    border-left: 1px solid #faf9f5;
    border-right: 1px solid #faf9f5;
}
QWidget#compareHandle:hover { background: #d97757; }
QWidget#compareGuide {
    background: #d97757;
    border-radius: 1px;
}

QPushButton#ghost {
    border: 1px solid transparent; background: transparent; color: #43413c;
    padding: 4px 9px;
}
QPushButton#ghost:hover { background: #f2efe6; color: #1f1e1d; }
QPushButton#ghost:disabled { color: #b9b4a8; }
QPushButton#winCtrl, QPushButton#winClose {
    padding: 0px; border: none; border-radius: 7px;
    background: transparent; color: #6f6c64; font-size: 1px;
}
QFrame#winBox { background: transparent; border: none; }
QFrame#winSep { background: #e7e3d8; border: none; }

QLabel#toolGroup {
    color: #8d897e; font-size: 10px;
    padding: 12px 4px 3px 8px;      /* 左内边距对齐 chip 文字（chip: 1px 边框 + 7px 内边距） */
    border-top: 1px solid #efece1;
}
QLabel#toolGroup[first="1"] { padding-top: 2px; border-top: none; }
QPushButton#toolChip {
    text-align: left; padding: 3px 7px; font-size: 11px;
    background: transparent; border: 1px solid transparent; border-radius: 6px; color: #57544c;
}
QPushButton#toolChip:hover { background: #ece8db; color: #1f1e1d; }
QPushButton#toolChip:pressed { background: #e4dfd0; }

/* 工具库两级分类：矢量 / 栅格 → 功能分组，均可收缩 */
QFrame#toolKindCard {
    background: #fbfaf6;
    border: 1px solid #e7e3d8;
    border-radius: 9px;
}
QFrame#toolGroupCard { background: transparent; border: none; }
QPushButton#toolKindHeader {
    text-align: left;
    border: none;
    background: transparent;
    padding: 8px 9px 7px 9px;
    font-size: 12px;
    font-weight: 600;
    color: #43413c;
    border-radius: 8px;
}
QPushButton#toolKindHeader:hover { background: #f2efe6; }
QPushButton#toolGroupHeader {
    text-align: left;
    border: none;
    border-top: 1px solid #efece1;
    background: transparent;
    padding: 7px 6px 3px 11px;
    font-size: 10px;
    color: #8d897e;
}
QPushButton#toolGroupHeader:hover { color: #43413c; }
QWidget#toolKindBody, QWidget#toolGroupBody { background: transparent; }

QPushButton#chip {
    padding: 2px 9px; font-size: 11px; border-radius: 11px;
    background: transparent; border: 1px solid #e0dbcd; color: #6f6c64;
}
QPushButton#chip:hover { border-color: #cfc9b8; color: #1f1e1d; background: #f2efe6; }

/* 左栏下半块（工具库 / 数据库）页签右侧的收起按钮：小胶囊，不抢页签的戏 */
QWidget#panelToggleHost { background: transparent; }
QPushButton#panelToggle {
    padding: 0px 9px; font-size: 11px; border-radius: 10px;
    background: #f6f3eb; border: 1px solid #e6e1d3; color: #6f6c64;
}
QPushButton#panelToggle:hover {
    background: #f2efe6; border-color: #cfc9b8; color: #1f1e1d;
}
QPushButton#panelToggle:pressed { background: #ece7d8; color: #b0522f; }

/* 对话头部的「清空对话」药丸：和 panelToggle / 图例按钮同一套暖白配色，
   只是字更小一号，压在标题行里不抢戏。按下转陶土色，提示这是清理动作。 */
QPushButton#chatPill {
    padding: 0px 9px; font-size: 11px; border-radius: 10px;
    background: #f6f3eb; border: 1px solid #e6e1d3; color: #6f6c64;
}
QPushButton#chatPill:hover {
    background: #f2efe6; border-color: #cfc9b8; color: #1f1e1d;
}
QPushButton#chatPill:pressed { background: #ece7d8; color: #b0522f; }

QPushButton#tiny {
    padding: 1px 7px; font-size: 11px; border-radius: 5px;
    background: transparent; border: 1px solid transparent; color: #6f6c64;
}
QPushButton#tiny:hover { background: #f2efe6; color: #1f1e1d; border-color: #ddd8ca; }

QFrame#mapStart { background: #ffffff; border: 1px solid #d8d3c4; border-radius: 10px; }
QLabel#mapStartTitle { font-size: 18px; font-weight: 600; }
QPushButton#importPrimary {
    padding: 6px 14px; border-radius: 5px; font-weight: 600;
}
QPushButton#importPrimary { background: #a84c30; border: 1px solid #a84c30; color: white; }
QPushButton#importPrimary:hover { background: #903d25; }
QPushButton#addData { background: transparent; border: none; color: #6f6c64; padding: 4px 9px; font-size: 11px; }
QPushButton#addData:hover { background: #f6ece6; }
QPushButton#addData:focus { color: #913f28; text-decoration: underline; }
QPushButton#importPrimary:focus { border: 2px solid #65351f; }


QListWidget#layerList { background: transparent; border: none; outline: none; }
QListWidget#layerList::item {
    border-radius: 6px; margin: 0px 4px; padding: 0px;
    border: 1px solid transparent; border-left: 2px solid transparent;
}
QListWidget#layerList::item:hover { background: #ece8db; }
QListWidget#layerList::item:selected {
    background: #e9e4d6; border-left: 2px solid #d97757;
}

QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QWidget#chatMsgs { background: #ffffff; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #ddd8ca; border-radius: 5px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #c9c3b2; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #ddd8ca; border-radius: 5px; min-width: 28px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QFrame#composer {
    background: #ffffff; border: 1px solid #ddd8ca; border-radius: 14px;
}
QFrame#composer:focus-within { border-color: #d0c9b7; }
QTextEdit#chatInput {
    border: none; background: transparent; padding: 2px 0px; font-size: 13px;
}
QTextEdit#chatInput:focus { border: none; }

/* 右栏标签条：一个标签 = 一份对话或一个终端 */
QWidget#convTabBar { background: #fbfaf6; border-bottom: 1px solid #e7e3d8; }

QTabBar#convTabs { background: transparent; }
QTabBar#convTabs::tab {
    background: transparent; color: #7c786e; border: none;
    padding: 3px 8px; margin: 0 2px 4px 0; border-radius: 6px; font-size: 12px;
    min-width: 46px;
}
QTabBar#convTabs::tab:hover:!selected { background: #f0ece1; color: #43413c; }
QTabBar#convTabs::tab:selected { background: #f6ece6; color: #1f1e1d; }
QPushButton#tabAdd {
    background: transparent; border: none; border-radius: 5px;
    color: #8d897e; font-size: 13px; padding: 0;
}
QPushButton#tabAdd:hover { background: #ece8db; color: #1f1e1d; }
QToolButton#tabClose {
    background: transparent; border: none; color: #a8a294;
    font-size: 12px; padding: 0;
}
QToolButton#tabClose:hover { color: #d97757; }

/* 新建标签页的空白页 */
QWidget#emptyConvPage { background: #fbfaf6; }
QLabel#emptyConvTitle { font-size: 14px; font-weight: 600; color: #1f1e1d; }
QLabel#emptyConvHint { font-size: 11px; color: #8d897e; }
QPushButton#convChoice {
    background: #ffffff; border: 1px solid #ddd8ca; border-radius: 8px;
    color: #43413c; font-size: 12.5px;
}
QPushButton#convChoice:hover { background: #f6ece6; border-color: #d97757; color: #1f1e1d; }
QPushButton#convChoice:pressed { background: #f0e2d8; }

/* 终端页（真终端：ConPTY + 字符网格，shell 自己管提示符和颜色） */
QWidget#termPage { background: #fbfaf6; }
QLabel#termTitle { font-size: 12px; font-weight: 600; color: #1f1e1d; }
QComboBox#termShell { padding: 2px 8px; font-size: 11.5px; border-radius: 8px; }
QPushButton#termPill {
    padding: 0px 9px; font-size: 11px; border-radius: 10px;
    background: #f6f3eb; border: 1px solid #e6e1d3; color: #6f6c64;
}
QPushButton#termPill:hover {
    background: #f2efe6; border-color: #cfc9b8; color: #1f1e1d;
}
QPushButton#termPill:pressed { background: #ece7d8; color: #b0522f; }
QPushButton#termPill:disabled { color: #b9b3a4; border-color: #ece8db; }
QTextEdit#termView {
    background: #fbf9f3; border: 1px solid #e7e3d8; border-radius: 8px;
    color: #3b3833; padding: 4px 6px;
    /* 终端必须等宽：全站默认是雅黑，比例字体下网格列会歪、光标也会错位 */
    font-family: "Cascadia Mono", "Consolas", "Sarasa Mono SC", "Courier New", monospace;
    font-size: 10pt;
    selection-background-color: #f0dccd; selection-color: #1f1e1d;
}
QTextEdit#termView:focus { border-color: #d0c9b7; }

/* 输入框上方的拖高把手：平时一条细线，悬停显形（和左右两栏的竖把手同一套手感） */
QFrame#vResizeHandle {
    background: transparent;
    border-top: 1px solid #e7e3d8;
}
QFrame#vResizeHandle:hover {
    background: #f0ece1;
    border-top: 1px solid #d97757;
}

/* @ 图层补全弹窗 —— 和应用主体同一套配色（暖白 + 橙强调） */
QFrame#mentionPopup { background: transparent; }
/* 表面由 MentionPopup.paintEvent 自绘（圆角 + 描边 + 投影），
   这儿保持透明，别盖住自绘的那层 */
QFrame#mentionBox { background: transparent; border: none; }
QWidget#mentionHead { background: transparent; }
QLabel#mentionTitle {
    font-size: 11px; font-weight: 600; color: #6f6c64; letter-spacing: .3px;
}
QLabel#mentionCount { font-size: 10px; color: #9a968c; }
QWidget#mentionFoot { background: transparent; }
QLabel#mentionHint { font-size: 10px; color: #9a968c; }
QListWidget#mentionList {
    border: none; background: transparent; outline: none;
}
QListWidget#mentionList::item { border: none; }

QFrame#userBubble {
    background: #f0ece1; border: 1px solid #e5e0d2; border-radius: 10px;
}
QLabel#userText { color: #1f1e1d; font-size: 13px; }
QFrame#agentBubble { background: transparent; border: none; }
QLabel#agentText { color: #1f1e1d; font-size: 13px; }

/* ---- Agent 反问：一张卡问一件事，选项整行可点 ---- */
QFrame#clarifyCard {
    background: #fbf8f1;
    border: 1px solid #e4dccb;
    border-radius: 11px;
}
QFrame#clarifyCard[state="done"] {
    background: #f8f7f2;
    border-color: #e9e5da;
}
QLabel#clarifyDot { color: #d97757; font-size: 10px; }
QLabel#clarifyDot[state="done"] { color: #a8a497; }
QLabel#clarifyKicker {
    color: #a9502f; font-size: 10px; font-weight: 600; letter-spacing: .5px;
}
QLabel#clarifyKicker[state="done"] { color: #8a8578; font-weight: 500; }
QLabel#clarifyQuestion { color: #1f1e1d; font-size: 13px; }
QLabel#clarifyHint { color: #8a8578; font-size: 10px; }
QFrame#clarifyOption {
    background: #ffffff;
    border: 1px solid #e6dfcf;
    border-radius: 8px;
    outline: none;
}
QFrame#clarifyOption:hover { background: #fffdf7; border-color: #d9b7a4; }
QFrame#clarifyOption:focus { background: #fffdf7; border-color: #c96442; }
QFrame#clarifyOption[state="picked"] {
    background: #f6ece6; border-color: #ddb19a;
}
QFrame#clarifyOption[state="muted"] {
    background: transparent; border-color: #ece8dc;
}
QLabel#clarifyNum {
    background: #f0eada; color: #6f6c64; border-radius: 8px;
    font-size: 10px; font-weight: 600;
}
QLabel#clarifyNum[state="picked"] { background: #d97757; color: #ffffff; }
QLabel#clarifyNum[state="muted"] { background: #f2efe6; color: #b7b2a5; }
QLabel#clarifyOptText { color: #33312c; font-size: 12px; }
QLabel#clarifyOptText[state="picked"] { color: #96401f; font-weight: 500; }
QLabel#clarifyOptText[state="muted"] { color: #b7b2a5; }

/* ---- Harness 式对话顶栏 / 状态 ---- */
QTabBar#chatTabs::tab {
    background: transparent; color: #8a8578; border: none;
    padding: 4px 2px 5px 2px; margin-right: 16px; font-size: 12px;
}
QTabBar#chatTabs::tab:selected {
    color: #1f1e1d; font-weight: 600;
    border-bottom: 2px solid #b0522f;
}
QTabBar#chatTabs::tab:hover { color: #43413c; }
QPushButton#taskPill {
    background: #f6ece6; color: #b0522f; border: 1px solid #edd8cb;
    border-radius: 10px; padding: 2px 8px; font-size: 10px;
}
QPushButton#taskPill:hover { background: #f2e0d5; }
QFrame#toolActivity {
    background: #f7f4ec; border: 1px solid #ece7db; border-radius: 7px;
}
QLabel#toolSpinner { color: #b0522f; font-size: 12px; }
QLabel#toolActivityText { color: #6f6c64; font-size: 11px; }
QPushButton#modelPicker {
    background: transparent; color: #6f6c64; border: 1px solid #e7e3d8;
    border-radius: 8px; padding: 2px 7px; font-size: 10px;
}
QPushButton#modelPicker:hover { color: #1f1e1d; background: #f7f4ec; }
QLabel#modeAuto {
    background: #f7f4ec; color: #6f6c64; border: 1px solid #e7e3d8;
    border-radius: 8px; padding: 3px 8px; font-size: 10px;
}
QLabel#chatStats { color: #9a968c; font-size: 10px; }
QPlainTextEdit#traceView {
    background: #faf9f5; border: none; color: #57544c;
    font-size: 11px; padding: 10px 12px;
}
QLabel#stepConfirmHead { font-size: 14px; font-weight: 600; color: #1f1e1d; }
QLabel#stepConfirmDetail { color: #57544c; font-size: 12px; }
QPlainTextEdit#confirmArgs {
    background: #f3f1ea; border: 1px solid #e7e3d8; border-radius: 6px;
    color: #57544c; font-size: 11px; padding: 4px 6px;
}
QPlainTextEdit#confirmInput {
    background: #ffffff; border: 1px solid #d8d2c4; border-radius: 8px;
    color: #1f1e1d; font-size: 12px; padding: 5px 7px;
}
QPlainTextEdit#confirmInput:focus { border-color: #d97757; }
QListWidget#skillList {
    background: #faf9f5; border: 1px solid #e7e3d8; border-radius: 8px;
    padding: 3px;
}
QListWidget#skillList::item { border-bottom: 1px solid #efece1; }
QListWidget#skillList::item:selected { background: #f2eee3; color: #1f1e1d; }
QLabel#choiceHead { color: #1f1e1d; font-size: 13px; font-weight: 600; }
QListWidget#choiceList {
    background: #faf9f5; border: 1px solid #e7e3d8; border-radius: 8px;
    padding: 3px;
}
QListWidget#choiceList::item { padding: 7px 8px; border-bottom: 1px solid #efece1; }
QListWidget#choiceList::item:hover { background: #f2eee3; }
QListWidget#choiceList::item:selected { background: #f6ece6; color: #1f1e1d; }
QPlainTextEdit#skillBody {
    background: #ffffff; border: 1px solid #d8d2c4; border-radius: 8px;
    color: #1f1e1d; font-size: 12px; padding: 7px;
}
QPlainTextEdit#skillBody:focus { border-color: #d97757; }
QTabWidget#agentSettingsTabs::pane { border: 1px solid #e7e3d8; border-radius: 6px; }
QLabel#sectionTitle { color: #1f1e1d; font-size: 14px; font-weight: 600; }
QFrame#platformCard {
    background: #fbfaf6; border: 1px solid #e7e3d8; border-radius: 8px;
}
QFrame#platformStat {
    background: #f7f4ec; border: 1px solid #ece7db; border-radius: 8px;
}
QLabel#statNum { color: #a9502f; font-size: 18px; font-weight: 600; }
QListWidget#platformNav {
    background: #f7f4ec; border: 1px solid #e7e3d8; border-radius: 8px;
    padding: 4px; outline: none;
}
QListWidget#platformNav::item {
    color: #57544c; padding: 7px 8px; border-radius: 6px; margin: 1px 0;
}
QListWidget#platformNav::item:hover { background: #efe9dc; }
QListWidget#platformNav::item:selected { background: #e9dfd0; color: #1f1e1d; }
QListWidget#platformList {
    background: #faf9f5; border: 1px solid #e7e3d8; border-radius: 8px;
    padding: 3px;
}
QListWidget#platformList::item { padding: 6px; border-bottom: 1px solid #efece1; }
QListWidget#platformList::item:selected { background: #f2eee3; color: #1f1e1d; }
QTreeWidget#toolManagerTree {
    background: #faf9f5; border: 1px solid #e7e3d8; border-radius: 8px;
    padding: 3px; outline: none;
}
QTreeWidget#toolManagerTree::item {
    padding: 3px 2px; border-radius: 4px; min-height: 18px;
}
QTreeWidget#toolManagerTree::item:hover { background: #f3efe4; }
QTreeWidget#toolManagerTree::item:selected { background: #f2eee3; color: #1f1e1d; }
QTreeWidget#toolManagerTree QHeaderView::section {
    background: transparent; color: #9a968c; border: none;
    border-bottom: 1px solid #efece1; padding: 4px 4px; font-size: 10px;
}

QFrame#stepCard { background: transparent; border: none; }
QFrame#stepHead { background: transparent; border: none; }
QFrame#thinkCard {
    background: #f4f2ea; border: 1px dashed #ddd6c6; border-radius: 10px;
}
QLabel#thinkMark { color: #8d887c; font-size: 10px; }
QLabel#thinkTitle { color: #57544c; font-size: 12px; font-weight: 600; }
QLabel#thinkMeta { color: #9a968c; font-size: 10px; }
QScrollArea#thinkScroll { background: transparent; border: none; }
QScrollArea#thinkScroll > QWidget > QWidget { background: transparent; }
QLabel#thinkBody { color: #6f6c64; font-size: 11px; }
QFrame#planCard {
    background: #f7f5ee; border: 1px solid #e3ded0; border-radius: 10px;
}
QLabel#planTitle { color: #1f1e1d; font-size: 12px; font-weight: 600; }
QLabel#planSource {
    color: #6f6c64; font-size: 10px; background: #ece8dc;
    border-radius: 7px; padding: 1px 6px;
}
QLabel#planCount { color: #7d7a70; font-size: 10px; }
QLabel#planErr { color: #b04a3f; font-size: 10px; }
QFrame#planRow { background: transparent; border: none; border-top: 1px solid #ece7db; }
QLabel#planNum { color: #9a968c; font-size: 10px; }
QLabel#planName { color: #1f1e1d; font-size: 12px; font-weight: 500; }
QLabel#planDetail { color: #6f6c64; font-size: 11px; }
QLabel#planState { color: #7d7a70; font-size: 10px; }
QLabel#stepDot { font-size: 11px; color: #3f7d58; }
QLabel#stepDotErr { font-size: 11px; color: #b04a3f; }
QLabel#stepName { font-size: 12px; font-weight: 500; color: #1f1e1d; }
QLabel#stepOk { color: #7d7a70; font-size: 11px; }
QLabel#stepErr { color: #b04a3f; font-size: 11px; }
QLabel#stepBody { font-size: 12px; color: #57544c; }
QLabel#kv {
    background: #f6f4ec; color: #6f6c64; border-radius: 4px; padding: 1px 6px; font-size: 10px;
}
QLabel#warnBox {
    background: transparent; color: #8a6a2f; border-left: 2px solid #d8a54a;
    border-radius: 0px; padding: 1px 0px 1px 8px; font-size: 11px;
}
QLabel#plannerOn { color: #b0522f; font-size: 11px; }
QLabel#newLayerTag {
    color: #3f7d58; font-size: 11px;
}

QLabel#legendRow { font-size: 11px; color: #43413c; }
QLabel#legendHead { font-size: 11px; font-weight: 600; color: #6f6c64; }
QPushButton#legendToggle {
    padding: 0px 6px; border: none; border-radius: 5px;
    background: transparent; color: #8d897e; font-size: 11px;
}
QPushButton#legendToggle:hover { background: #ece5d6; color: #3f3d37; }
QScrollArea#legendScroll { background: transparent; border: none; }
QScrollArea#legendScroll > QWidget > QWidget { background: transparent; }
QScrollArea#legendScroll QScrollBar:vertical {
    width: 6px; background: transparent; margin: 0px;
}
QScrollArea#legendScroll QScrollBar::handle:vertical {
    background: #d8d2c4; border-radius: 3px; min-height: 18px;
}
QScrollArea#legendScroll QScrollBar::add-line:vertical,
QScrollArea#legendScroll QScrollBar::sub-line:vertical { height: 0px; }
QLabel#mapInfo {
    background: rgba(250,249,245,0.94); border: 1px solid #e7e3d8;
    border-radius: 7px; padding: 3px 8px; color: #6f6c64; font-size: 10px;
}
QFrame#legendBox, QFrame#infoBox {
    background: rgba(250,249,245,0.96); border: 1px solid #e7e3d8; border-radius: 8px;
}

QStatusBar { background: #faf9f5; border-top: 1px solid #e7e3d8; color: #8d897e; font-size: 11px; }
QStatusBar::item { border: none; }

QLineEdit, QComboBox {
    border: 1px solid #ddd8ca; border-radius: 7px; padding: 5px 9px;
    background: #ffffff; font-size: 12px; color: #1f1e1d;
}
QLineEdit:focus, QComboBox:focus { border-color: #d97757; }

QTableWidget {
    background: #ffffff; border: none; gridline-color: #f1efe6;
    font-size: 11px; selection-background-color: #f6ece6; selection-color: #1f1e1d;
}
QHeaderView::section {
    background: #f7f5ee; color: #6f6c64; border: none;
    border-bottom: 1px solid #e7e3d8; padding: 5px 8px; font-size: 11px; font-weight: 500;
}

QDialog { background: #faf9f5; }
QCheckBox { font-size: 12px; spacing: 6px; }
QToolTip {
    background: #1f1e1d; color: #faf9f5; border: none; padding: 5px 8px; font-size: 11px;
}
QMenu {
    background: #ffffff; border: 1px solid #e7e3d8; border-radius: 7px; padding: 4px;
}
QMenu::item { padding: 5px 18px 5px 12px; border-radius: 5px; font-size: 12px; }
QMenu::item:selected { background: #f2efe6; color: #1f1e1d; }
QProgressDialog { background: #faf9f5; }

/* 图层样式弹窗：分组框 / 滑块 / 数字框 */
QGroupBox {
    border: 1px solid #e7e3d8; border-radius: 8px; margin-top: 9px;
    font-size: 11px; color: #43413c; font-weight: 600; padding-top: 8px;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QSlider#styleSlider::groove:horizontal { height: 4px; background: #e7e3d8; border-radius: 2px; }
QSlider#styleSlider::sub-page:horizontal { background: #d97757; border-radius: 2px; }
QSlider#styleSlider::add-page:horizontal { background: #e7e3d8; border-radius: 2px; }
QSlider#styleSlider::handle:horizontal {
    width: 14px; height: 14px; margin: -5px 0; background: #ffffff;
    border: 1px solid #c9a08a; border-radius: 7px;
}
QSpinBox, QDoubleSpinBox {
    border: 1px solid #ddd8ca; border-radius: 6px; padding: 3px 6px;
    background: #ffffff; font-size: 12px; color: #1f1e1d;
}
QScrollArea { background: transparent; border: none; }
QWidget#styleBody { background: transparent; }
QPlainTextEdit#codeEditor {
    background: #1f1e1d; color: #ece9df; border-radius: 8px;
    border: 1px solid #33312c; padding: 8px;
}

"""
