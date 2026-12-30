"""「平台」页：空间智能体平台的统一配置与管理界面。

挂在 Agent 设置里作为一个页签，避免再增加一个顶栏入口。左侧是平台模块导航，
右侧每个页面直接读写 app.agent_platform.Platform：

    概览 / 智能体 / AI 模型 / 知识库 / 元数据 / 工具与 MCP / 技能 / 远控通道 / 运行监控 / 安全

平台配置改动即时保存（data/platform.json）；保存失败时保留内存改动并提示，
不会因为只读安装把整个设置窗口弄崩。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
                               QSplitter, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from app.agent_platform.mcp import (PROBE_KIND_LABELS, basic_auth_header,
                                    probe_mcp_endpoints)
from app.agent_platform.models import (AgentProfile, DatasetMeta, MCPServer, ModelProfile,
                                       MODE_DESCRIPTIONS, MODE_LABELS, MODES,
                                       KnowledgeBase, KnowledgeDoc, RemoteChannel,
                                       SecurityPolicy, to_dict)

SECTIONS = ("概览", "智能体", "AI 模型", "知识库", "元数据", "工具与 MCP", "技能",
            "远控通道", "运行监控", "安全")
RUN_STATUS = {"running": "运行中", "succeeded": "成功", "failed": "失败",
              "cancelled": "已取消"}
META_KINDS = {"vector": "矢量", "raster": "栅格", "table": "属性表",
              "service": "服务"}


def _title(text: str, sub: str = "") -> QWidget:
    box = QWidget()
    vl = QVBoxLayout(box)
    vl.setContentsMargins(0, 0, 0, 4)
    vl.setSpacing(3)
    lab = QLabel(text)
    lab.setObjectName("sectionTitle")
    vl.addWidget(lab)
    if sub:
        hint = QLabel(sub)
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        vl.addWidget(hint)
    return box


def _cell(text) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text if text is not None else ""))
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setAlternatingRowColors(True)
    t.horizontalHeader().setStretchLastSection(True)
    return t


def _row_of(table: QTableWidget, key: str) -> str:
    row = table.currentRow()
    if row < 0:
        return ""
    item = table.item(row, 0)
    return str(item.data(Qt.UserRole) or "") if item is not None else ""


class PlatformPage(QWidget):
    changed = Signal()

    def __init__(self, platform=None, parent=None):
        super().__init__(parent)
        self.platform = platform
        self._kb_current = ""
        self._build()
        self.refresh()

    # ------------------------------------------------------------ 骨架
    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.nav = QListWidget()
        self.nav.setObjectName("platformNav")
        self.nav.setFixedWidth(142)
        for name in SECTIONS:
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, name)
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._show_section)
        root.addWidget(self.nav)

        right = QVBoxLayout()
        right.setSpacing(6)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.foot = QLabel("平台配置改动即时保存；写不进 data/ 时只在本次会话生效。")
        self.foot.setObjectName("muted")
        self.foot.setWordWrap(True)
        right.addWidget(self.foot)
        root.addLayout(right, 1)

        self._pages = {
            "概览": self._page_overview(),
            "智能体": self._page_agents(),
            "AI 模型": self._page_models(),
            "知识库": self._page_kb(),
            "元数据": self._page_metadata(),
            "工具与 MCP": self._page_tools(),
            "技能": self._page_skills(),
            "远控通道": self._page_remote(),
            "运行监控": self._page_monitor(),
            "安全": self._page_security(),
        }
        for name in SECTIONS:
            self.stack.addWidget(self._pages[name])
        self.nav.setCurrentRow(0)

    def _show_section(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            name = self.nav.item(index).text()
            if name == "运行监控":
                self._refresh_runs()
            elif name == "安全":
                self._refresh_audit()

    def _save(self, note: str = "已保存") -> bool:
        if self.platform is None:
            return False
        try:
            self.platform.save()
            self.foot.setText(f"{note} · {time.strftime('%H:%M:%S')}")
            self.changed.emit()
            return True
        except Exception as e:                  # noqa: BLE001
            self.foot.setText(f"配置只在本会话生效：{e}")
            return False

    def refresh(self) -> None:
        if self.platform is None:
            return
        self._refresh_overview()
        self._refresh_agents()
        self._refresh_models()
        self._refresh_kb()
        self._refresh_metadata()
        self._refresh_mcp()
        self._refresh_tools()
        self._refresh_skills()
        self._refresh_remote()
        self._refresh_runs()
        self._refresh_audit()
        self._refresh_security()

    # ------------------------------------------------------------ 概览
    def _page_overview(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("空间智能体平台",
                            "对话式 GIS 的意图理解、规划、工具调用与治理都收在这一层；"
                            "聊天时由 Agent 按任务复杂度自动选择工作流 / 长规划 / 循环推理。"))
        self.stat_box = QWidget()
        self.stat_grid = QGridLayout(self.stat_box)
        self.stat_grid.setContentsMargins(0, 6, 0, 8)
        self.stat_grid.setHorizontalSpacing(8)
        self.stat_grid.setVerticalSpacing(8)
        vl.addWidget(self.stat_box)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        for mode in MODES:
            card = QFrame()
            card.setObjectName("platformCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            name = QLabel(f"{MODE_LABELS[mode]}模式")
            name.setObjectName("panelTitle")
            cl.addWidget(name)
            desc = QLabel(MODE_DESCRIPTIONS[mode])
            desc.setObjectName("muted")
            desc.setWordWrap(True)
            cl.addWidget(desc)
            cl.addStretch(1)
            mode_row.addWidget(card, 1)
        vl.addLayout(mode_row)
        self.overview_runs = _table(["时间", "模式", "状态", "耗时", "需求"])
        self.overview_runs.setMaximumHeight(150)
        vl.addWidget(_title("最近运行"))
        vl.addWidget(self.overview_runs)
        vl.addStretch(1)
        return w

    def _stat(self, caption: str, value: str) -> QFrame:
        card = QFrame()
        card.setObjectName("platformStat")
        vl = QVBoxLayout(card)
        vl.setContentsMargins(10, 7, 10, 7)
        num = QLabel(value)
        num.setObjectName("statNum")
        cap = QLabel(caption)
        cap.setObjectName("muted")
        vl.addWidget(num)
        vl.addWidget(cap)
        return card

    def _refresh_overview(self) -> None:
        if self.platform is None:
            return
        stats = self.platform.stats()
        while self.stat_grid.count():
            item = self.stat_grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        cells = [
            ("智能体", stats["agents"]), ("模型", stats["models"]),
            ("知识库 / 文档", f"{stats['kbs']} / {stats['docs']}"),
            ("元数据", stats["metadata"]),
            ("工具", stats["tools"]), ("技能", stats["skills"]),
            ("MCP（已启用）", f"{stats['mcp']}（{stats['mcp_enabled']}）"),
            ("远控通道", stats["channels"]),
        ]
        for i, (cap, val) in enumerate(cells):
            self.stat_grid.addWidget(self._stat(cap, str(val)), i // 4, i % 4)
        if hasattr(self, "overview_runs"):
            runs = self.platform.recent_runs(6) if self.platform is not None else []
            self.overview_runs.setRowCount(0)
            for run in reversed(runs):
                r = self.overview_runs.rowCount()
                self.overview_runs.insertRow(r)
                when = time.strftime("%m-%d %H:%M", time.localtime(run.created_at))
                vals = [when, MODE_LABELS.get(run.mode, run.mode),
                        RUN_STATUS.get(run.status, run.status),
                        f"{run.elapsed_ms} ms", run.user[:36]]
                for c, v in enumerate(vals):
                    self.overview_runs.setItem(r, c, _cell(v))

    # ------------------------------------------------------------ 智能体
    def _page_agents(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("智能体",
                            "每个智能体绑定一种模式、一个模型和可用的技能/工具。"
                            "自动路由到某种模式时，会优先使用该模式下启用的当前智能体。"))
        self.agent_table = _table(["名称", "模式", "模型", "最大步数", "启用", "说明"])
        self.agent_table.doubleClicked.connect(lambda _i: self._edit_agent())
        vl.addWidget(self.agent_table, 1)
        row = QHBoxLayout()
        b_new = QPushButton("+ 新建智能体")
        b_new.setObjectName("primary")
        b_new.clicked.connect(lambda: self._edit_agent(new=True))
        b_edit = QPushButton("编辑")
        b_edit.setObjectName("ghost")
        b_edit.clicked.connect(self._edit_agent)
        b_del = QPushButton("删除")
        b_del.setObjectName("ghost")
        b_del.clicked.connect(self._delete_agent)
        b_default = QPushButton("设为当前")
        b_default.setObjectName("ghost")
        b_default.clicked.connect(self._set_default_agent)
        for b in (b_new, b_edit, b_del, b_default):
            row.addWidget(b)
        row.addStretch(1)
        self.agent_count = QLabel("")
        self.agent_count.setObjectName("muted")
        row.addWidget(self.agent_count)
        vl.addLayout(row)
        return w

    def _refresh_agents(self) -> None:
        if self.platform is None:
            return
        agents = self.platform.store.agents()
        models = {m.id: m.name for m in self.platform.store.models()}
        self.agent_table.setRowCount(0)
        for agent in agents:
            r = self.agent_table.rowCount()
            self.agent_table.insertRow(r)
            vals = [agent.name, MODE_LABELS.get(agent.mode, agent.mode),
                    models.get(agent.model_id, "跟随全局"), agent.max_steps,
                    "是" if agent.enabled else "否", agent.description]
            for c, v in enumerate(vals):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, agent.id)
                self.agent_table.setItem(r, c, item)
        if self.agent_table.horizontalHeader().count():
            self.agent_table.resizeColumnsToContents()
        self.agent_count.setText(f"{len(agents)} 个智能体")

    def _agent_dialog(self, agent: AgentProfile | None = None) -> dict | None:
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑智能体" if agent else "新建智能体")
        dlg.resize(560, 560)
        form = QFormLayout(dlg)
        name = QLineEdit(agent.name if agent else "新智能体")
        desc = QLineEdit(agent.description if agent else "")
        desc.setPlaceholderText("这个智能体擅长什么、什么时候用")
        mode = QComboBox()
        for key in MODES:
            mode.addItem(MODE_LABELS[key], key)
        if agent:
            mode.setCurrentIndex(max(0, mode.findData(agent.mode)))
        model = QComboBox()
        model.addItem("跟随全局模型", "")
        for m in self.platform.store.models() if self.platform else []:
            model.addItem(m.name, m.id)
        if agent and agent.model_id:
            idx = model.findData(agent.model_id)
            model.setCurrentIndex(idx if idx >= 0 else 0)
        steps = QSpinBox()
        steps.setRange(1, 60)
        steps.setValue(agent.max_steps if agent else 12)
        skills = QLineEdit(",".join(agent.skill_ids) if agent else "*")
        skills.setToolTip("逗号分隔技能 id/名称；* 表示全部启用技能")
        tools = QLineEdit(",".join(agent.tool_ids) if agent else "*")
        tools.setToolTip("逗号分隔工具名或通配符，例如 mcp.*；* 表示全部")
        enabled = QCheckBox("启用")
        enabled.setChecked(agent.enabled if agent else True)
        prompt = QPlainTextEdit(agent.system_prompt if agent else "")
        prompt.setPlaceholderText("可选：附加到系统提示词的角色/约束")
        prompt.setFixedHeight(72)
        perms = QPlainTextEdit(json.dumps(agent.permissions if agent else {},
                                          ensure_ascii=False, indent=2))
        perms.setFixedHeight(80)
        perms.setPlaceholderText('{"mcp.*": "ask", "*": "allow"}')
        form.addRow("名称", name)
        form.addRow("说明", desc)
        form.addRow("模式", mode)
        form.addRow("模型", model)
        form.addRow("最大步数", steps)
        form.addRow("技能", skills)
        form.addRow("工具", tools)
        form.addRow("启用", enabled)
        form.addRow("附加提示词", prompt)
        form.addRow("工具权限", perms)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return None
        try:
            perm = json.loads(perms.toPlainText() or "{}")
            if not isinstance(perm, dict):
                raise ValueError("工具权限必须是 JSON 对象")
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "权限格式不对", str(e))
            return None
        return {
            "id": agent.id if agent else "",
            "name": name.text().strip() or "未命名智能体",
            "mode": str(mode.currentData()),
            "description": desc.text().strip() or
            MODE_DESCRIPTIONS.get(str(mode.currentData()), ""),
            "model_id": str(model.currentData() or ""),
            "skill_ids": [x.strip() for x in skills.text().split(",") if x.strip()] or ["*"],
            "tool_ids": [x.strip() for x in tools.text().split(",") if x.strip()] or ["*"],
            "max_steps": int(steps.value()),
            "system_prompt": prompt.toPlainText().strip(),
            "permissions": perm,
            "enabled": enabled.isChecked(),
        }

    def _edit_agent(self, new: bool = False) -> None:
        if self.platform is None:
            return
        agent = None
        if not new:
            oid = _row_of(self.agent_table, "agent")
            agent = self.platform.agent(oid)
            if agent is None:
                return
        data = self._agent_dialog(agent)
        if data is None:
            return
        self.platform.store.upsert("agents", data)
        self._save("智能体已保存")
        self._refresh_agents()
        self._refresh_overview()

    def _delete_agent(self) -> None:
        if self.platform is None:
            return
        oid = _row_of(self.agent_table, "agent")
        if not oid:
            return
        agent = self.platform.agent(oid)
        if agent is None:
            return
        same_mode = [a for a in self.platform.store.agents() if a.mode == agent.mode]
        if len(same_mode) <= 1:
            QMessageBox.information(self, "至少保留一个",
                                    f"「{MODE_LABELS.get(agent.mode, agent.mode)}」模式"
                                    "至少要有一个智能体，否则对话里选不到。")
            return
        if QMessageBox.question(self, "删除智能体", "确定删除这个智能体？") != QMessageBox.Yes:
            return
        self.platform.store.remove("agents", oid)
        self._save("智能体已删除")
        self._refresh_agents()
        self._refresh_overview()

    def _set_default_agent(self) -> None:
        if self.platform is None:
            return
        oid = _row_of(self.agent_table, "agent")
        if not oid:
            return
        agent = self.platform.agent(oid)
        if agent is None:
            return
        ui = self.platform.store.config.setdefault("ui", {})
        ui["last_agent"] = oid
        # 不再把 last_mode 当成手动开关：模式由任务复杂度决定；
        # last_agent 只决定“同一模式下优先用哪个智能体”。
        self._save("已设为当前智能体（模式仍按任务自动选择）")
        try:
            win = self.window()
            if hasattr(win, "chat"):
                win.chat.reset_mode()
        except Exception:                       # noqa: BLE001
            pass

    # ------------------------------------------------------------ 模型
    def _page_models(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("AI 模型",
                            "平台内可保存多个模型配置。智能体可以各自绑定模型；"
                            "「应用到对话模型」会把当前行同步到全局模型设置。"))
        self.model_table = _table(["名称", "格式", "模型", "Base URL", "启用"])
        self.model_table.doubleClicked.connect(lambda _i: self._edit_model())
        vl.addWidget(self.model_table, 1)
        row = QHBoxLayout()
        b_new = QPushButton("+ 新建模型")
        b_new.setObjectName("primary")
        b_new.clicked.connect(lambda: self._edit_model(new=True))
        b_edit = QPushButton("编辑")
        b_edit.setObjectName("ghost")
        b_edit.clicked.connect(self._edit_model)
        b_del = QPushButton("删除")
        b_del.setObjectName("ghost")
        b_del.clicked.connect(self._delete_model)
        b_apply = QPushButton("应用到对话模型")
        b_apply.setObjectName("ghost")
        b_apply.clicked.connect(self._apply_model)
        for b in (b_new, b_edit, b_del, b_apply):
            row.addWidget(b)
        row.addStretch(1)
        self.model_count = QLabel("")
        self.model_count.setObjectName("muted")
        row.addWidget(self.model_count)
        vl.addLayout(row)
        return w

    def _refresh_models(self) -> None:
        if self.platform is None:
            return
        models = self.platform.store.models()
        self.model_table.setRowCount(0)
        for m in models:
            r = self.model_table.rowCount()
            self.model_table.insertRow(r)
            vals = [m.name, m.api_format, m.model or "—", m.base_url or "—",
                    "是" if m.enabled else "否"]
            for c, v in enumerate(vals):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, m.id)
                self.model_table.setItem(r, c, item)
        self.model_count.setText(f"{len(models)} 个模型配置")

    def _model_dialog(self, model: ModelProfile | None = None) -> dict | None:
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑模型" if model else "新建模型")
        dlg.resize(520, 380)
        form = QFormLayout(dlg)
        name = QLineEdit(model.name if model else "新模型")
        provider = QLineEdit(model.provider if model else "openai")
        base = QLineEdit(model.base_url if model else "")
        base.setPlaceholderText("https://api.deepseek.com/v1")
        key = QLineEdit(model.api_key if model else "")
        key.setEchoMode(QLineEdit.Password)
        model_name = QLineEdit(model.model if model else "")
        model_name.setPlaceholderText("deepseek-chat")
        fmt = QComboBox()
        for key_name, label in (("openai_chat", "OpenAI Chat"),
                                ("openai_response", "OpenAI Responses"),
                                ("anthropic", "Anthropic"),
                                ("gemini", "Gemini"),
                                ("ollama", "Ollama")):
            fmt.addItem(label, key_name)
        if model:
            fmt.setCurrentIndex(max(0, fmt.findData(model.api_format)))
        temp = QDoubleSpinBox()
        temp.setRange(0.0, 2.0)
        temp.setSingleStep(0.1)
        temp.setValue(model.temperature if model else 0.2)
        tokens = QSpinBox()
        tokens.setRange(256, 200000)
        tokens.setValue(model.max_tokens if model else 4096)
        enabled = QCheckBox("启用")
        enabled.setChecked(model.enabled if model else True)
        form.addRow("名称", name)
        form.addRow("提供方", provider)
        form.addRow("Base URL", base)
        form.addRow("API Key", key)
        form.addRow("模型名", model_name)
        form.addRow("接口格式", fmt)
        form.addRow("温度", temp)
        form.addRow("Max tokens", tokens)
        form.addRow("启用", enabled)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return None
        return {
            "id": model.id if model else "",
            "name": name.text().strip() or "未命名模型",
            "provider": provider.text().strip() or "openai",
            "base_url": base.text().strip(),
            "api_key": key.text(),
            "model": model_name.text().strip(),
            "api_format": str(fmt.currentData()),
            "temperature": float(temp.value()),
            "max_tokens": int(tokens.value()),
            "enabled": enabled.isChecked(),
        }

    def _edit_model(self, new: bool = False) -> None:
        if self.platform is None:
            return
        model = None
        if not new:
            oid = _row_of(self.model_table, "model")
            for m in self.platform.store.models():
                if m.id == oid:
                    model = m
                    break
            if model is None:
                return
        data = self._model_dialog(model)
        if data is None:
            return
        self.platform.store.upsert("models", data)
        self._save("模型已保存")
        self._refresh_models()
        self._refresh_overview()

    def _delete_model(self) -> None:
        if self.platform is None:
            return
        oid = _row_of(self.model_table, "model")
        if not oid:
            return
        if len(self.platform.store.models()) <= 1:
            QMessageBox.information(self, "至少保留一个", "平台至少需要一个模型配置。")
            return
        if QMessageBox.question(self, "删除模型", "确定删除这个模型配置？") != QMessageBox.Yes:
            return
        self.platform.store.remove("models", oid)
        for raw in self.platform.store.config.get("agents") or []:
            if str(raw.get("model_id")) == oid:
                raw["model_id"] = ""
        self._save("模型已删除")
        self._refresh_models()
        self._refresh_agents()
        self._refresh_overview()

    def _apply_model(self) -> None:
        if self.platform is None:
            return
        oid = _row_of(self.model_table, "model")
        model = next((m for m in self.platform.store.models() if m.id == oid), None)
        if model is None:
            return
        try:
            from app.config import load_cfg, save_cfg
            cfg = load_cfg()
            cfg.update({"base_url": model.base_url, "api_key": model.api_key,
                        "model": model.model, "api_format": model.api_format,
                        "enabled": bool(model.enabled)})
            save_cfg(cfg)
            self.foot.setText("已同步到全局对话模型；聊天标题栏会在关闭设置后刷新。")
            self.changed.emit()
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "同步失败", str(e))

    # ------------------------------------------------------------ 知识库
    def _page_kb(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("知识库",
                            "知识库参与长规划与循环推理的上下文召回；文档可以是规范、"
                            "字段口径、第三方接入说明。正文分块后用 sqlite-vec 做向量召回，"
                            "检索结果截断到预算再注入提示词。"))
        self.kb_backend = QLabel("")
        self.kb_backend.setObjectName("tiny")
        self.kb_backend.setWordWrap(True)
        vl.addWidget(self.kb_backend)
        body = QHBoxLayout()
        left = QVBoxLayout()
        self.kb_list = QListWidget()
        self.kb_list.setObjectName("platformList")
        self.kb_list.currentRowChanged.connect(self._select_kb)
        left.addWidget(self.kb_list, 1)
        kb_row = QHBoxLayout()
        for text, slot in (("+ 知识库", self._add_kb), ("删除", self._delete_kb)):
            b = QPushButton(text)
            b.setObjectName("primary" if text.startswith("+") else "ghost")
            b.clicked.connect(slot)
            kb_row.addWidget(b)
        left.addLayout(kb_row)
        body.addLayout(left, 1)
        right = QVBoxLayout()
        self.doc_table = _table(["标题", "标签", "字数"])
        self.doc_table.doubleClicked.connect(lambda _i: self._preview_doc())
        right.addWidget(self.doc_table, 1)
        doc_row = QHBoxLayout()
        b_add = QPushButton("+ 文档")
        b_add.setObjectName("primary")
        b_add.clicked.connect(self._add_doc)
        b_del = QPushButton("删除文档")
        b_del.setObjectName("ghost")
        b_del.clicked.connect(self._delete_doc)
        for b in (b_add, b_del):
            doc_row.addWidget(b)
        doc_row.addStretch(1)
        right.addLayout(doc_row)
        body.addLayout(right, 2)
        vl.addLayout(body, 2)

        search_row = QHBoxLayout()
        self.kb_search = QLineEdit()
        self.kb_search.setPlaceholderText("检索知识库，例如：GeoServer 发布 / 面积口径")
        self.kb_search.returnPressed.connect(self._search_kb)
        b_search = QPushButton("检索")
        b_search.setObjectName("ghost")
        b_search.clicked.connect(self._search_kb)
        search_row.addWidget(self.kb_search, 1)
        search_row.addWidget(b_search)
        vl.addLayout(search_row)
        self.kb_result = QPlainTextEdit()
        self.kb_result.setReadOnly(True)
        self.kb_result.setFixedHeight(92)
        self.kb_result.setPlaceholderText("检索结果会显示在这里。")
        vl.addWidget(self.kb_result)
        return w

    def _refresh_kb(self) -> None:
        if self.platform is None:
            return
        try:
            st = self.platform.knowledge.status()
            backend = str(st.get("backend") or "")
            if backend == "sqlite-vec":
                note = (f"sqlite-vec · {st.get('dim')} 维 · "
                        f"{st.get('docs')} 文档 / {st.get('chunks')} 分块")
            elif backend == "sqlite-numpy":
                note = (f"SQLite 向量 · NumPy 余弦兜底（装 sqlite-vec 可加速）· "
                        f"{st.get('docs')} 文档 / {st.get('chunks')} 分块")
            else:
                note = "词法兜底：知识库数据库不可写，本次会话仍可检索。"
            self.kb_backend.setText(note)
            self.kb_backend.setToolTip(str(st.get("error") or note))
        except Exception:                       # noqa: BLE001
            self.kb_backend.setText("")
        current = self._kb_current
        self.kb_list.blockSignals(True)
        self.kb_list.clear()
        for kb in self.platform.store.knowledge_bases():
            item = QListWidgetItem(f"{kb.name}（{len(kb.docs)}）")
            item.setData(Qt.UserRole, kb.id)
            self.kb_list.addItem(item)
            if kb.id == current:
                self.kb_list.setCurrentItem(item)
        self.kb_list.blockSignals(False)
        if self.kb_list.currentRow() < 0 and self.kb_list.count():
            self.kb_list.setCurrentRow(0)
        self._select_kb(self.kb_list.currentRow())

    def _current_kb(self) -> KnowledgeBase | None:
        if self.platform is None:
            return None
        row = self.kb_list.currentRow()
        if row < 0:
            return None
        item = self.kb_list.item(row)
        oid = str(item.data(Qt.UserRole) or "") if item else ""
        for kb in self.platform.store.knowledge_bases():
            if kb.id == oid:
                return kb
        return None

    def _select_kb(self, _row: int) -> None:
        kb = self._current_kb()
        self._kb_current = kb.id if kb else ""
        self.doc_table.setRowCount(0)
        if kb is None:
            return
        for doc in kb.docs:
            r = self.doc_table.rowCount()
            self.doc_table.insertRow(r)
            for c, v in enumerate((doc.title, "、".join(doc.tags), len(doc.text))):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, doc.id)
                self.doc_table.setItem(r, c, item)

    def _add_kb(self) -> None:
        if self.platform is None:
            return
        name, ok = QInputDialog.getText(self, "新建知识库", "名称：")
        if not ok or not name.strip():
            return
        kb = KnowledgeBase(name=name.strip(), description="")
        self.platform.store.upsert("knowledge_bases", to_dict(kb))
        self._save("知识库已新建")
        self._refresh_kb()
        self._refresh_overview()

    def _delete_kb(self) -> None:
        kb = self._current_kb()
        if kb is None:
            return
        if QMessageBox.question(self, "删除知识库",
                                f"确定删除「{kb.name}」及其中 {len(kb.docs)} 篇文档？") != QMessageBox.Yes:
            return
        self.platform.store.remove("knowledge_bases", kb.id)
        self._kb_current = ""
        self._save("知识库已删除")
        self._refresh_kb()
        self._refresh_overview()

    def _add_doc(self) -> None:
        kb = self._current_kb()
        if kb is None:
            QMessageBox.information(self, "先选知识库", "请先选择左侧知识库。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("添加文档")
        dlg.resize(560, 460)
        form = QFormLayout(dlg)
        title = QLineEdit()
        title.setPlaceholderText("例如：面积统计口径")
        tags = QLineEdit()
        tags.setPlaceholderText("逗号分隔，例如：面积,坐标系,CGCS2000")
        text = QPlainTextEdit()
        text.setPlaceholderText("粘贴规范、字段说明或第三方接入说明…")
        form.addRow("标题", title)
        form.addRow("标签", tags)
        form.addRow("正文", text)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return
        body = text.toPlainText().strip()
        if not body:
            QMessageBox.information(self, "正文为空", "文档正文不能为空。")
            return
        kb.docs.append(KnowledgeDoc(title=title.text().strip() or "未命名文档",
                                    text=body,
                                    tags=[x.strip() for x in tags.text().split(",")
                                          if x.strip()]))
        self.platform.store.upsert("knowledge_bases", to_dict(kb))
        self._save("文档已加入知识库")
        self._refresh_kb()
        self._refresh_overview()

    def _delete_doc(self) -> None:
        kb = self._current_kb()
        if kb is None:
            return
        row = self.doc_table.currentRow()
        if row < 0:
            return
        oid = str((self.doc_table.item(row, 0).data(Qt.UserRole)
                   if self.doc_table.item(row, 0) else "") or "")
        kb.docs = [d for d in kb.docs if d.id != oid]
        self.platform.store.upsert("knowledge_bases", to_dict(kb))
        self._save("文档已删除")
        self._refresh_kb()
        self._refresh_overview()

    def _preview_doc(self) -> None:
        kb = self._current_kb()
        row = self.doc_table.currentRow()
        if kb is None or row < 0:
            return
        oid = str((self.doc_table.item(row, 0).data(Qt.UserRole)
                   if self.doc_table.item(row, 0) else "") or "")
        doc = next((d for d in kb.docs if d.id == oid), None)
        if doc is None:
            return
        QMessageBox.information(self, doc.title,
                                (doc.text or "")[:6000] or "（空文档）")

    def _search_kb(self) -> None:
        if self.platform is None:
            return
        q = self.kb_search.text().strip()
        if not q:
            self.kb_result.setPlainText("")
            return
        hits = self.platform.knowledge.search(q, limit=5)
        if not hits:
            self.kb_result.setPlainText("没有命中。换关键词，或先补充文档。")
            return
        self.kb_result.setPlainText("\n\n".join(
            f"【{h.title}】{h.snippet}" for h in hits))

    # ------------------------------------------------------------ 元数据
    def _page_metadata(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("元数据",
                            "补充图层/数据集的业务含义、来源、责任人和标签。"
                            "系统工具 sys.layer_list / sys.layer_describe 会带上这些说明，"
                            "运行生成的新图层也会自动登记一条。"))
        row = QHBoxLayout()
        self.meta_search = QLineEdit()
        self.meta_search.setPlaceholderText("按名称 / 标签 / 说明筛选")
        self.meta_search.textChanged.connect(self._refresh_metadata)
        row.addWidget(self.meta_search, 1)
        vl.addLayout(row)
        self.meta_table = _table(["名称", "类型", "图层", "CRS", "来源", "标签", "说明"])
        self.meta_table.doubleClicked.connect(lambda _i: self._edit_meta())
        vl.addWidget(self.meta_table, 1)
        row = QHBoxLayout()
        b_new = QPushButton("+ 新建元数据")
        b_new.setObjectName("primary")
        b_new.clicked.connect(lambda: self._edit_meta(new=True))
        b_edit = QPushButton("编辑")
        b_edit.setObjectName("ghost")
        b_edit.clicked.connect(self._edit_meta)
        b_del = QPushButton("删除")
        b_del.setObjectName("ghost")
        b_del.clicked.connect(self._delete_meta)
        for b in (b_new, b_edit, b_del):
            row.addWidget(b)
        row.addStretch(1)
        self.meta_count = QLabel("")
        self.meta_count.setObjectName("muted")
        row.addWidget(self.meta_count)
        vl.addLayout(row)
        return w

    def _meta_items(self) -> list[DatasetMeta]:
        if self.platform is None:
            return []
        items = self.platform.metadata()
        q = self.meta_search.text().strip().lower()
        if not q:
            return items
        return [m for m in items
                if q in m.name.lower() or q in m.layer_id.lower()
                or q in m.description.lower() or q in m.source.lower()
                or any(q in t.lower() for t in m.tags)]

    def _refresh_metadata(self) -> None:
        if self.platform is None:
            return
        items = self._meta_items()
        self.meta_table.setRowCount(0)
        for meta in items:
            r = self.meta_table.rowCount()
            self.meta_table.insertRow(r)
            for c, v in enumerate((meta.name, META_KINDS.get(meta.kind, meta.kind),
                                    meta.layer_id or "—",
                                    meta.crs or "—", meta.source or "—",
                                    "、".join(meta.tags), meta.description[:80])):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, meta.id)
                self.meta_table.setItem(r, c, item)
        self.meta_count.setText(f"{len(items)} 条元数据")

    def _meta(self) -> DatasetMeta | None:
        oid = _row_of(self.meta_table, "meta")
        return next((m for m in self.platform.metadata() if m.id == oid), None) \
            if self.platform is not None else None

    def _edit_meta(self, new: bool = False) -> None:
        if self.platform is None:
            return
        meta = None if new else self._meta()
        if not new and meta is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("新建元数据" if new else "编辑元数据")
        dlg.resize(520, 420)
        form = QFormLayout(dlg)
        name = QLineEdit(meta.name if meta else "")
        name.setPlaceholderText("例如：2025 年现状地块")
        kind = QComboBox()
        for key, label in (("vector", "矢量"), ("raster", "栅格"),
                           ("table", "属性表"), ("service", "服务")):
            kind.addItem(label, key)
        if meta:
            kind.setCurrentIndex(max(0, kind.findData(meta.kind)))
        layer_id = QLineEdit(meta.layer_id if meta else "")
        layer_id.setPlaceholderText("图层 id 或名称；可留空")
        crs = QLineEdit(meta.crs if meta else "EPSG:4326")
        source = QLineEdit(meta.source if meta else "")
        owner = QLineEdit(meta.owner if meta else "")
        tags = QLineEdit("、".join(meta.tags) if meta else "")
        tags.setPlaceholderText("规划、现状、应急")
        desc = QPlainTextEdit(meta.description if meta else "")
        desc.setFixedHeight(84)
        desc.setPlaceholderText("业务含义、口径、使用限制…")
        form.addRow("名称", name)
        form.addRow("类型", kind)
        form.addRow("图层", layer_id)
        form.addRow("CRS", crs)
        form.addRow("来源", source)
        form.addRow("责任人", owner)
        form.addRow("标签", tags)
        form.addRow("说明", desc)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return
        raw = to_dict(meta) if meta else {}
        raw.update({
            "name": name.text().strip() or "数据集",
            "kind": str(kind.currentData()),
            "layer_id": layer_id.text().strip(),
            "crs": crs.text().strip(),
            "source": source.text().strip(),
            "owner": owner.text().strip(),
            "tags": [x.strip() for x in tags.text().replace(",", "、").split("、")
                     if x.strip()],
            "description": desc.toPlainText().strip(),
            "updated_at": time.time(),
        })
        self.platform.store.upsert("metadata", raw)
        self._save("元数据已保存")
        self._refresh_metadata()
        self._refresh_overview()

    def _delete_meta(self) -> None:
        meta = self._meta()
        if meta is None:
            return
        if QMessageBox.question(self, "删除元数据",
                                f"确定删除「{meta.name}」？不会删除图层本身。") != QMessageBox.Yes:
            return
        self.platform.store.remove("metadata", meta.id)
        self._save("元数据已删除")
        self._refresh_metadata()
        self._refresh_overview()

    # ------------------------------------------------------------ 工具与 MCP
    def _page_tools(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("工具与 MCP",
                            "内置 GIS 算子、系统工具和 MCP 工具统一出现在这里。"
                            "MCP 连接只在「测试连接」或循环推理真正调用时建立。"))
        tabs = QTabWidget()
        mcp_page = QWidget()
        ml = QVBoxLayout(mcp_page)
        self.mcp_table = _table(["名称", "传输", "地址 / 命令", "启用", "工具数", "状态"])
        self.mcp_table.doubleClicked.connect(lambda _i: self._edit_mcp())
        ml.addWidget(self.mcp_table, 1)
        row = QHBoxLayout()
        for text, slot, obj in (("+ MCP 服务器", lambda: self._edit_mcp(new=True), "primary"),
                                ("编辑", self._edit_mcp, "ghost"),
                                ("删除", self._delete_mcp, "ghost"),
                                ("测试连接", self._test_mcp, "ghost")):
            b = QPushButton(text)
            b.setObjectName(obj)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        ml.addLayout(row)
        tabs.addTab(mcp_page, "MCP 服务器")

        tool_page = QWidget()
        tl = QVBoxLayout(tool_page)
        self.tool_table = _table(["工具名", "名称", "来源", "分类", "启用"])
        tl.addWidget(self.tool_table, 1)
        trow = QHBoxLayout()
        self.tool_search = QLineEdit()
        self.tool_search.setPlaceholderText("筛选工具名 / 名称 / 分类")
        self.tool_search.textChanged.connect(lambda _t: self._refresh_tools())
        b_refresh = QPushButton("刷新")
        b_refresh.setObjectName("ghost")
        b_refresh.clicked.connect(self._refresh_tools)
        trow.addWidget(self.tool_search, 1)
        trow.addWidget(b_refresh)
        tl.addLayout(trow)
        tabs.addTab(tool_page, "工具清单")
        vl.addWidget(tabs, 1)
        return w

    def _refresh_mcp(self) -> None:
        if self.platform is None:
            return
        self.mcp_table.setRowCount(0)
        for server in self.platform.store.mcp_servers():
            r = self.mcp_table.rowCount()
            self.mcp_table.insertRow(r)
            where = server.url if server.transport in ("http", "sse") else " ".join(
                [server.command, *server.args]).strip()
            status = (server.last_error or
                      ("已缓存 %d 个工具" % len(server.tools) if server.tools else "未连接"))
            vals = [server.name, server.transport, where or "—",
                    "是" if server.enabled else "否", len(server.tools),
                    status.replace("\n", " ")[:80]]
            for c, v in enumerate(vals):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, server.id)
                self.mcp_table.setItem(r, c, item)

    def _refresh_tools(self) -> None:
        if self.platform is None:
            return
        q = (self.tool_search.text() if hasattr(self, "tool_search") else "").strip().lower()
        tools = self.platform.tools.all(include_disabled=True)
        self.tool_table.setRowCount(0)
        for tool in tools:
            hay = f"{tool.name} {tool.title} {tool.category}".lower()
            if q and q not in hay:
                continue
            r = self.tool_table.rowCount()
            self.tool_table.insertRow(r)
            for c, v in enumerate((tool.name, tool.title, tool.kind,
                                    tool.category, "是" if tool.enabled else "否")):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, tool.name)
                self.tool_table.setItem(r, c, item)

    def _mcp_server(self) -> MCPServer | None:
        if self.platform is None:
            return None
        oid = _row_of(self.mcp_table, "mcp")
        return next((s for s in self.platform.store.mcp_servers()
                     if s.id == oid), None)

    def _mcp_dialog(self, server: MCPServer | None = None) -> dict | None:
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑 MCP 服务器" if server else "新建 MCP 服务器")
        dlg.resize(560, 420)
        form = QFormLayout(dlg)
        name = QLineEdit(server.name if server else "GeoServer MCP")
        transport = QComboBox()
        transport.addItem("HTTP（远程 / 流式 HTTP）", "http")
        transport.addItem("SSE 事件流（旧版 HTTP）", "sse")
        transport.addItem("stdio（本地命令）", "stdio")
        if server:
            transport.setCurrentIndex(max(0, transport.findData(server.transport)))
        url = QLineEdit(server.url if server else "http://127.0.0.1:8080/geoserver/mcp")
        cmd_hint = QLabel(
            "HTTP 地址要填 MCP 服务自己的端点，不是网页：流式 HTTP 一般是 "
            "http://主机:端口/mcp，旧版 SSE 是 http://主机:端口/sse。"
            "GeoServer 3 自带 MCP 端点 http://主机:端口/geoserver/mcp"
            "（要 GeoServer 凭据，用右边的「Basic 认证…」生成请求头）；"
            "/geoserver/web、/geoserver/rest 是网页和 REST，别填它们。")
        cmd_hint.setObjectName("muted")
        cmd_hint.setWordWrap(True)
        command = QLineEdit(server.command if server else "qgis-mcp")
        args = QLineEdit(" ".join(server.args) if server else "")
        desc = QLineEdit(server.description if server else "")
        enabled = QCheckBox("启用")
        enabled.setChecked(server.enabled if server else False)
        headers = QPlainTextEdit(json.dumps(server.headers if server else {},
                                           ensure_ascii=False))
        headers.setFixedHeight(52)
        headers_row = QHBoxLayout()
        headers_row.addWidget(headers, 1)
        basic = QPushButton("Basic 认证…")
        basic.setFixedWidth(118)
        basic.setToolTip("填用户名/密码，自动写成 Authorization 请求头（GeoServer 的 "
                         "MCP 端点、REST 都要求它）")
        basic.clicked.connect(lambda: self._fill_basic_auth(headers))
        headers_row.addWidget(basic, 0, Qt.AlignTop)
        form.addRow("名称", name)
        form.addRow("传输", transport)
        url_row = QHBoxLayout()
        url_row.addWidget(url, 1)
        probe = QPushButton("自动探测")
        probe.setMinimumWidth(84)
        probe.setToolTip("在这台机器的这个地址上按常见路径（/mcp、/sse、/mcp/message…）"
                         "试一遍，看 MCP 端点到底是哪一个")
        probe.clicked.connect(lambda: self._probe_mcp_url(url, transport))
        url_row.addWidget(probe)
        form.addRow("HTTP URL", url_row)
        form.addRow("", cmd_hint)
        form.addRow("启动命令", command)
        form.addRow("命令参数", args)
        form.addRow("说明", desc)
        form.addRow("请求头 JSON", headers_row)
        form.addRow("启用", enabled)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return None
        try:
            hdr = json.loads(headers.toPlainText() or "{}")
            if not isinstance(hdr, dict):
                raise ValueError("请求头必须是 JSON 对象")
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "请求头格式不对", str(e))
            return None
        return {
            "id": server.id if server else "",
            "name": name.text().strip() or "MCP Server",
            "transport": str(transport.currentData()),
            "url": url.text().strip(),
            "command": command.text().strip(),
            "args": [x for x in args.text().split(" ") if x],
            "headers": hdr,
            "description": desc.text().strip(),
            "enabled": enabled.isChecked(),
            "tools": server.tools if server else [],
        }

    def _edit_mcp(self, new: bool = False) -> None:
        if self.platform is None:
            return
        server = None if new else self._mcp_server()
        if not new and server is None:
            return
        data = self._mcp_dialog(server)
        if data is None:
            return
        self.platform.store.upsert("mcp_servers", data)
        self._save("MCP 配置已保存")
        self._refresh_mcp()
        self._refresh_tools()
        self._refresh_overview()

    def _delete_mcp(self) -> None:
        server = self._mcp_server()
        if server is None:
            return
        if QMessageBox.question(self, "删除 MCP 服务器",
                                f"确定删除「{server.name}」？") != QMessageBox.Yes:
            return
        self.platform.store.remove("mcp_servers", server.id)
        self._save("MCP 服务器已删除")
        self._refresh_mcp()
        self._refresh_tools()
        self._refresh_overview()

    def _test_mcp(self) -> None:
        server = self._mcp_server()
        if server is None:
            return
        try:
            tools = self.platform.refresh_mcp(server.id)
            QMessageBox.information(self, "连接成功",
                                    f"「{server.name}」返回 {len(tools)} 个工具。")
        except Exception as e:                  # noqa: BLE001
            msg = str(e)
            if "要求认证" in msg and QMessageBox.question(
                    self, "连接失败",
                    msg[:1200] + "\n\n现在填 Basic 认证凭据并重试吗？") == QMessageBox.Yes:
                if self._apply_basic_auth(server):
                    self._refresh_mcp()
                    self._refresh_tools()
                    return
            QMessageBox.warning(self, "连接失败", msg[:1200])
        self._refresh_mcp()
        self._refresh_tools()

    def _ask_basic_auth(self) -> tuple[str, str] | None:
        """问用户名和密码（密码不回显）。"""
        user, ok = QInputDialog.getText(self, "Basic 认证", "用户名：", text="admin")
        if not ok or not user.strip():
            return None
        password, ok = QInputDialog.getText(self, "Basic 认证", "密码：",
                                            QLineEdit.Password)
        if not ok:
            return None
        return user.strip(), password

    def _fill_basic_auth(self, headers_edit: QPlainTextEdit) -> bool:
        """把 Basic 凭据写进「请求头 JSON」，已有请求头原样保留。"""
        creds = self._ask_basic_auth()
        if creds is None:
            return False
        try:
            data = json.loads(headers_edit.toPlainText() or "{}")
            if not isinstance(data, dict):
                data = {}
        except Exception:                       # noqa: BLE001
            data = {}
        data["Authorization"] = basic_auth_header(*creds)
        headers_edit.setPlainText(json.dumps(data, ensure_ascii=False))
        return True

    def _apply_basic_auth(self, server: MCPServer) -> bool:
        """给已保存的服务器补上 Basic 请求头，然后重新测试连接。"""
        creds = self._ask_basic_auth()
        if creds is None:
            return False
        headers = dict(server.headers or {})
        headers["Authorization"] = basic_auth_header(*creds)
        data = to_dict(server)
        data["headers"] = headers
        data["id"] = server.id
        self.platform.store.upsert("mcp_servers", data)
        self._save("已写入 Basic 认证请求头")
        try:
            tools = self.platform.refresh_mcp(server.id)
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "连接失败", str(e)[:1200])
            return True
        QMessageBox.information(self, "连接成功",
                                f"「{server.name}」返回 {len(tools)} 个工具，"
                                "凭据已保存在「请求头 JSON」里。")
        return True

    def _probe_mcp_url(self, url: QLineEdit, transport: QComboBox) -> None:
        """在地址上试常见 MCP 路径，找到就回填 URL 与传输。"""
        base = (url.text() or "").strip()
        if not base:
            QMessageBox.information(self, "自动探测",
                                    "先把地址填上，例如 http://127.0.0.1:8080"
                                    "（只填到端口也可以）。")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            hits = probe_mcp_endpoints(base)
        finally:
            QApplication.restoreOverrideCursor()
        lines = []
        for hit in hits:
            good = hit["kind"].startswith("mcp-")
            label = PROBE_KIND_LABELS.get(hit["kind"], hit["kind"])
            lines.append(f"{'✔' if good else '·'} {hit['url']} → {label}"
                         f"（{str(hit.get('detail') or '')[:60]}）")
        report = "\n".join(lines)
        found = [h for h in hits if h["kind"].startswith("mcp-")]
        if not found:
            QMessageBox.warning(
                self, "自动探测",
                "这些路径都没有 MCP 端点：\n\n" + report +
                "\n\n可能原因：MCP 服务没起、地址/端口不对，或 MCP 跑在 Docker 里"
                "但端口没有发布到宿主机（compose 里要有 ports:）。")
            return
        best = found[0]
        kind = PROBE_KIND_LABELS.get(best["kind"], best["kind"])
        if QMessageBox.question(
                self, "自动探测",
                report + f"\n\n用探测到的端点吗？\n{best['url']}\n传输：{kind}") != QMessageBox.Yes:
            return
        url.setText(best["url"])
        idx = transport.findData(best["transport"])
        if idx >= 0:
            transport.setCurrentIndex(idx)

    # ------------------------------------------------------------ 技能
    def _page_skills(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("技能",
                            "技能按 GIS 通用 / 业务场景 / 第三方分层，作为领域上下文注入"
                            "规划与循环推理；取消勾选只影响注入，不删除文件。"))
        self._building_skills = False
        self.skill_tree = QTreeWidget()
        self.skill_tree.setHeaderLabels(["技能", "说明"])
        self.skill_tree.setAlternatingRowColors(True)
        self.skill_tree.itemChanged.connect(self._on_skill_toggled)
        vl.addWidget(self.skill_tree, 1)
        row = QHBoxLayout()
        b_refresh = QPushButton("刷新")
        b_refresh.setObjectName("ghost")
        b_refresh.clicked.connect(self._refresh_skills)
        b_open = QPushButton("打开 skills 目录")
        b_open.setObjectName("ghost")
        b_open.clicked.connect(self._open_skills)
        b_reload = QPushButton("重新注入")
        b_reload.setObjectName("primary")
        b_reload.clicked.connect(self._save_skill_overrides)
        for b in (b_refresh, b_open, b_reload):
            row.addWidget(b)
        row.addStretch(1)
        self.skill_count = QLabel("")
        self.skill_count.setObjectName("muted")
        row.addWidget(self.skill_count)
        vl.addLayout(row)
        return w

    def _refresh_skills(self) -> None:
        if self.platform is None:
            return
        self._building_skills = True
        self.skill_tree.clear()
        by_cat = self.platform.skills.by_category()
        labels = {"gis": "GIS 通用", "business": "业务场景", "third_party": "第三方"}
        total = 0
        for key in ("gis", "business", "third_party"):
            items = by_cat.get(key) or []
            parent = QTreeWidgetItem([f"{labels[key]}（{len(items)}）", ""])
            f = parent.font(0)
            f.setBold(True)
            parent.setFont(0, f)
            parent.setFlags(parent.flags() & ~Qt.ItemIsUserCheckable)
            self.skill_tree.addTopLevelItem(parent)
            for skill in items:
                child = QTreeWidgetItem([skill.name, skill.summary])
                child.setData(0, Qt.UserRole, {"kind": "skill", "name": skill.name,
                                               "id": skill.id})
                child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                child.setCheckState(0, Qt.Checked if skill.enabled else Qt.Unchecked)
                child.setToolTip(0, skill.description or skill.path)
                parent.addChild(child)
                total += 1
            parent.setExpanded(True)
        self.skill_count.setText(f"{total} 个技能")
        self._building_skills = False

    def _on_skill_toggled(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._building_skills or self.platform is None:
            return
        data = item.data(0, Qt.UserRole)
        if not isinstance(data, dict) or data.get("kind") != "skill":
            return
        overrides = self.platform.store.config.setdefault("skill_overrides", {})
        overrides[str(data.get("name"))] = item.checkState(0) == Qt.Checked
        self._save("技能启用状态已保存")
        self._refresh_skills()

    def _save_skill_overrides(self) -> None:
        self._save("技能上下文已刷新")
        self._refresh_skills()

    def _open_skills(self) -> None:
        if self.platform is None:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.platform.skills.root)))

    # ------------------------------------------------------------ 远控通道
    def _page_remote(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("远控通道",
                            "把运行状态推给外部系统（webhook / websocket / 远程 MCP）。"
                            "通道默认只发送事件摘要，不发送图层数据和 API Key。"))
        self.remote_table = _table(["名称", "类型", "端点", "事件", "启用"])
        self.remote_table.doubleClicked.connect(lambda _i: self._edit_remote())
        vl.addWidget(self.remote_table, 1)
        row = QHBoxLayout()
        for text, slot, obj in (("+ 新建通道", lambda: self._edit_remote(new=True), "primary"),
                                ("编辑", self._edit_remote, "ghost"),
                                ("删除", self._delete_remote, "ghost"),
                                ("检查配置", self._check_remote, "ghost"),
                                ("发送测试", self._test_remote, "ghost")):
            b = QPushButton(text)
            b.setObjectName(obj)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        hint = QLabel("远程执行/审批通道需要在通道侧校验 token；平台只保存配置。")
        hint.setObjectName("muted")
        row.addWidget(hint)
        vl.addLayout(row)
        return w

    def _refresh_remote(self) -> None:
        if self.platform is None:
            return
        self.remote_table.setRowCount(0)
        for ch in self.platform.store.remote_channels():
            r = self.remote_table.rowCount()
            self.remote_table.insertRow(r)
            for c, v in enumerate((ch.name, ch.kind, ch.endpoint or "—",
                                    "、".join(ch.events), "是" if ch.enabled else "否")):
                item = _cell(v)
                if c == 0:
                    item.setData(Qt.UserRole, ch.id)
                self.remote_table.setItem(r, c, item)

    def _remote(self) -> RemoteChannel | None:
        if self.platform is None:
            return None
        oid = _row_of(self.remote_table, "remote")
        return next((c for c in self.platform.store.remote_channels()
                     if c.id == oid), None)

    def _edit_remote(self, new: bool = False) -> None:
        if self.platform is None:
            return
        ch = None if new else self._remote()
        if not new and ch is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("编排远控通道" if ch else "新建远控通道")
        dlg.resize(520, 320)
        form = QFormLayout(dlg)
        name = QLineEdit(ch.name if ch else "运行事件回调")
        kind = QComboBox()
        for key, label in (("webhook", "Webhook"), ("websocket", "WebSocket"),
                           ("mcp_remote", "远程 MCP")):
            kind.addItem(label, key)
        if ch:
            kind.setCurrentIndex(max(0, kind.findData(ch.kind)))
        endpoint = QLineEdit(ch.endpoint if ch else "")
        endpoint.setPlaceholderText("https://example.com/gis-agent/events")
        token = QLineEdit(ch.token if ch else "")
        token.setEchoMode(QLineEdit.Password)
        events = QLineEdit(",".join(ch.events) if ch else "run.started,run.finished")
        enabled = QCheckBox("启用")
        enabled.setChecked(ch.enabled if ch else False)
        form.addRow("名称", name)
        form.addRow("类型", kind)
        form.addRow("端点", endpoint)
        form.addRow("Token", token)
        form.addRow("订阅事件", events)
        form.addRow("启用", enabled)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return
        data = {
            "id": ch.id if ch else "",
            "name": name.text().strip() or "远控通道",
            "kind": str(kind.currentData()),
            "endpoint": endpoint.text().strip(),
            "token": token.text(),
            "events": [x.strip() for x in events.text().split(",") if x.strip()],
            "enabled": enabled.isChecked(),
        }
        self.platform.store.upsert("remote_channels", data)
        self._save("远控通道已保存")
        self._refresh_remote()
        self._refresh_overview()

    def _delete_remote(self) -> None:
        ch = self._remote()
        if ch is None:
            return
        self.platform.store.remove("remote_channels", ch.id)
        self._save("远控通道已删除")
        self._refresh_remote()
        self._refresh_overview()

    def _check_remote(self) -> None:
        ch = self._remote()
        if ch is None:
            return
        bits = []
        if not ch.endpoint.strip():
            bits.append("端点为空")
        if not ch.endpoint.startswith(("http://", "https://", "ws://", "wss://")):
            bits.append("端点建议使用 http(s):// 或 ws(s)://")
        if not ch.token.strip():
            bits.append("没有配置 Token，远程侧将无法校验来源")
        if not ch.events:
            bits.append("没有订阅事件")
        QMessageBox.information(self, "通道检查",
                                "\n".join(bits) if bits else "配置看起来完整。")

    def _test_remote(self) -> None:
        ch = self._remote()
        if ch is None or self.platform is None:
            return
        if not ch.endpoint.strip():
            QMessageBox.warning(self, "无法发送", "先填写端点。")
            return
        try:
            self.platform.remote.deliver(ch, "run.test",
                                         {"message": "来自空间智能体平台的测试事件"})
            QMessageBox.information(self, "已发送", "远端返回 2xx，测试成功。")
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "发送失败", str(e)[:800])

    # ------------------------------------------------------------ 运行监控
    def _page_monitor(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("运行监控",
                            "平台记录每次运行的耗时、步数、状态和工具审计；"
                            "数据来自 data/runs.jsonl 与 data/audit.jsonl。"))
        tabs = QTabWidget()
        run_page = QWidget()
        rl = QVBoxLayout(run_page)
        self.run_table = _table(["时间", "模式", "智能体", "状态", "步数", "耗时", "需求"])
        rl.addWidget(self.run_table, 1)
        row = QHBoxLayout()
        b_refresh = QPushButton("刷新")
        b_refresh.setObjectName("ghost")
        b_refresh.clicked.connect(self._refresh_runs)
        row.addWidget(b_refresh)
        row.addStretch(1)
        self.run_count = QLabel("")
        self.run_count.setObjectName("muted")
        row.addWidget(self.run_count)
        rl.addLayout(row)
        tabs.addTab(run_page, "运行记录")
        audit_page = QWidget()
        al = QVBoxLayout(audit_page)
        self.audit_table = _table(["时间", "类型", "工具", "状态", "摘要"])
        al.addWidget(self.audit_table, 1)
        arow = QHBoxLayout()
        b_ar = QPushButton("刷新")
        b_ar.setObjectName("ghost")
        b_ar.clicked.connect(self._refresh_audit)
        arow.addWidget(b_ar)
        arow.addStretch(1)
        al.addLayout(arow)
        tabs.addTab(audit_page, "审计日志")
        vl.addWidget(tabs, 1)
        return w

    def _refresh_runs(self) -> None:
        if self.platform is None:
            return
        runs = self.platform.recent_runs(120)
        self.run_table.setRowCount(0)
        for run in reversed(runs):
            r = self.run_table.rowCount()
            self.run_table.insertRow(r)
            when = time.strftime("%m-%d %H:%M:%S", time.localtime(run.created_at))
            vals = [when, MODE_LABELS.get(run.mode, run.mode), run.agent_id,
                    RUN_STATUS.get(run.status, run.status), run.steps,
                    f"{run.elapsed_ms} ms", run.user[:60]]
            for c, v in enumerate(vals):
                self.run_table.setItem(r, c, _cell(v))
        self.run_count.setText(f"{len(runs)} 条运行记录")

    def _refresh_audit(self) -> None:
        if self.platform is None:
            return
        rows = self.platform.recent_audit(150)
        self.audit_table.setRowCount(0)
        for row in reversed(rows):
            r = self.audit_table.rowCount()
            self.audit_table.insertRow(r)
            when = time.strftime("%m-%d %H:%M:%S",
                                 time.localtime(float(row.get("ts") or 0)))
            vals = [when, row.get("type") or "", row.get("tool") or "",
                    row.get("status") or ("ok" if row.get("ok") else ""),
                    str(row.get("message") or row.get("user") or "")[:100]]
            for c, v in enumerate(vals):
                self.audit_table.setItem(r, c, _cell(v))

    # ------------------------------------------------------------ 安全
    def _page_security(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(_title("安全",
                            "默认策略 + 按工具通配符覆盖；写操作在没有确认通道时按拒绝处理。"
                            "审计记录不写入 API Key / Token。"))
        form = QFormLayout()
        self.sec_default = QComboBox()
        for key, label in (("allow", "允许"), ("ask", "需要确认"), ("deny", "拒绝")):
            self.sec_default.addItem(label, key)
        self.sec_steps = QSpinBox()
        self.sec_steps.setRange(1, 80)
        self.sec_audit = QCheckBox("写审计日志")
        self.sec_confirm = QCheckBox("导出/发布等写操作至少确认一次")
        self.sec_paths = QPlainTextEdit()
        self.sec_paths.setFixedHeight(64)
        self.sec_paths.setPlaceholderText("每行一个允许写入的目录；留空表示不限制")
        self.sec_policies = QPlainTextEdit()
        self.sec_policies.setFixedHeight(110)
        self.sec_policies.setPlaceholderText('{"mcp.*": "ask", "export_*": "ask", "*": "allow"}')
        form.addRow("默认策略", self.sec_default)
        form.addRow("最大步数", self.sec_steps)
        form.addRow("", self.sec_audit)
        form.addRow("", self.sec_confirm)
        form.addRow("允许写入目录", self.sec_paths)
        form.addRow("工具策略 JSON", self.sec_policies)
        vl.addLayout(form)
        row = QHBoxLayout()
        b_save = QPushButton("保存安全策略")
        b_save.setObjectName("primary")
        b_save.clicked.connect(self._save_security)
        b_refresh = QPushButton("重新载入")
        b_refresh.setObjectName("ghost")
        b_refresh.clicked.connect(self._refresh_security)
        row.addWidget(b_save)
        row.addWidget(b_refresh)
        row.addStretch(1)
        self.sec_note = QLabel("")
        self.sec_note.setObjectName("muted")
        row.addWidget(self.sec_note)
        vl.addLayout(row)
        self.audit_hint = QPlainTextEdit()
        self.audit_hint.setReadOnly(True)
        self.audit_hint.setFixedHeight(100)
        self.audit_hint.setPlaceholderText("最近审计摘要")
        vl.addWidget(self.audit_hint)
        return w

    def _refresh_security(self) -> None:
        if self.platform is None:
            return
        sec = self.platform.store.security()
        idx = self.sec_default.findData(sec.default)
        self.sec_default.setCurrentIndex(idx if idx >= 0 else 1)
        self.sec_steps.setValue(sec.max_steps)
        self.sec_audit.setChecked(sec.audit)
        self.sec_confirm.setChecked(sec.confirm_write)
        self.sec_paths.setPlainText("\n".join(sec.allowed_paths))
        self.sec_policies.setPlainText(json.dumps(sec.tool_policies, ensure_ascii=False,
                                                  indent=2))
        rows = self.platform.recent_audit(8)
        self.audit_hint.setPlainText("\n".join(
            f"{time.strftime('%H:%M:%S', time.localtime(float(r.get('ts') or 0)))} · "
            f"{r.get('type') or ''} · {r.get('tool') or ''} · "
            f"{str(r.get('message') or r.get('user') or '')[:80]}" for r in reversed(rows))
            or "还没有审计记录。")

    def _save_security(self) -> None:
        if self.platform is None:
            return
        try:
            policies = json.loads(self.sec_policies.toPlainText() or "{}")
            if not isinstance(policies, dict):
                raise ValueError("工具策略必须是 JSON 对象")
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, "工具策略格式不对", str(e))
            return
        paths = [line.strip() for line in self.sec_paths.toPlainText().splitlines()
                 if line.strip()]
        sec = SecurityPolicy(
            default=str(self.sec_default.currentData()),
            tool_policies={str(k): str(v) for k, v in policies.items()},
            allowed_paths=paths,
            max_steps=int(self.sec_steps.value()),
            audit=self.sec_audit.isChecked(),
            confirm_write=self.sec_confirm.isChecked(),
        )
        self.platform.store.config["security"] = to_dict(sec)
        ok = self._save("安全策略已保存")
        self._refresh_security()
        self.sec_note.setText("已生效" if ok else "仅本次会话生效")

