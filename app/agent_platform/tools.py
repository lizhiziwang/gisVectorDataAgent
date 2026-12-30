"""统一工具层：内置 GIS 算子、系统工具、MCP 工具。

工具描述同时服务三种消费者：
  · 循环推理：把 `to_prompt()` 塞进模型上下文，模型返回 {"tool","args"}；
  · 工作流 / 长规划：仍走原有 Planner / run_plan；
  · 管理界面：列出工具、来源、权限与启用状态。

MCP 工具名统一为 ``mcp.<server_id>.<tool>``，避免与内置算子重名。
"""
from __future__ import annotations

import fnmatch
import json
import time
from dataclasses import dataclass, field
from typing import Any

from ..tool_registry import REGISTRY, get as registry_get
from .mcp import MCPError, MCPManager, tool_text
from .models import AgentProfile, MCPServer

READ_ONLY_HINTS = ("inspect", "profile", "describe", "list", "search", "query",
                   "highlight", "stats", "area_stats", "preview")


@dataclass
class ToolDescriptor:
    name: str
    title: str
    description: str
    kind: str = "builtin"            # builtin / system / mcp
    category: str = "GIS"
    schema: dict = field(default_factory=lambda: {"type": "object", "properties": {}})
    server_id: str = ""
    server_tool: str = ""
    read_only: bool = False
    enabled: bool = True

    def to_prompt(self, max_desc: int = 180, max_props: int = 24) -> dict:
        schema = self.schema or {}
        props = schema.get("properties") or {}
        if isinstance(props, dict) and len(props) > max_props:
            props = dict(list(props.items())[:max_props])
        return {
            "name": self.name,
            "title": self.title,
            "description": (self.description or "")[:max_desc],
            "read_only": self.read_only,
            "args": {"type": "object", "properties": props,
                     "required": schema.get("required") or []},
        }

    def to_dict(self) -> dict:
        return {"name": self.name, "title": self.title,
                "description": self.description, "kind": self.kind,
                "category": self.category, "schema": self.schema,
                "server_id": self.server_id, "server_tool": self.server_tool,
                "read_only": self.read_only, "enabled": self.enabled}


SYSTEM_TOOLS = [
    ToolDescriptor(
        name="sys.layer_list", title="列出图层",
        description="列出当前工程所有矢量/栅格图层的名称、类型、要素数和 CRS。"
                    "只读，不生成新图层。",
        kind="system", category="系统", read_only=True,
        schema={"type": "object", "properties": {}}),
    ToolDescriptor(
        name="sys.layer_describe", title="查看图层结构",
        description="返回指定图层的字段、类型、CRS、要素数和取值范围摘要。"
                    "在做字段统计/筛选前先用它确认字段名。",
        kind="system", category="系统", read_only=True,
        schema={"type": "object", "properties": {
            "layer": {"type": "string", "description": "图层名或图层 id"}},
            "required": ["layer"]}),
    ToolDescriptor(
        name="sys.knowledge_search", title="检索知识库",
        description="在已启用的知识库中检索空间分析口径、业务规范或第三方接入说明。"
                    "返回命中的标题、片段和来源知识库。",
        kind="system", category="系统", read_only=True,
        schema={"type": "object", "properties": {
            "query": {"type": "string", "description": "检索问题或关键词"},
            "limit": {"type": "integer", "description": "返回条数，默认 3，最多 8",
                      "minimum": 1, "maximum": 8}},
            "required": ["query"]}),
]


class ToolCatalog:
    def __init__(self, store, mcp: MCPManager | None = None, metadata=None):
        self.store = store
        self.mcp = mcp or MCPManager(store.mcp_servers())
        self.metadata = metadata
        self._system = {t.name: t for t in SYSTEM_TOOLS}

    # ------------------------------------------------------------ 发现
    def builtin(self) -> list[ToolDescriptor]:
        try:
            from ..tool_prefs import is_enabled
        except Exception:                       # noqa: BLE001
            is_enabled = lambda _name: True     # noqa: E731
        out: list[ToolDescriptor] = []
        for name, spec in REGISTRY.items():
            read_only = any(h in name for h in READ_ONLY_HINTS)
            out.append(ToolDescriptor(
                name=name, title=spec.title, description=spec.desc,
                kind="builtin", category=spec.group or "GIS",
                schema=spec.schema() if hasattr(spec, "schema") else
                {"type": "object", "properties": {}},
                read_only=read_only, enabled=bool(is_enabled(name))))
        return out

    def system(self) -> list[ToolDescriptor]:
        return list(self._system.values())

    def mcp_tools(self, include_disabled: bool = False) -> list[ToolDescriptor]:
        out: list[ToolDescriptor] = []
        for server in self.store.mcp_servers():
            if not server.enabled and not include_disabled:
                continue
            for raw in server.tools:
                name = str(raw.get("name") or "").strip()
                if not name:
                    continue
                schema = raw.get("inputSchema") or raw.get("schema") or {}
                if not isinstance(schema, dict):
                    schema = {}
                out.append(ToolDescriptor(
                    name=f"mcp.{server.id}.{name}", title=str(raw.get("title") or name),
                    description=str(raw.get("description") or "") or
                    f"{server.name} 提供的 MCP 工具",
                    kind="mcp", category="MCP", schema=schema,
                    server_id=server.id, server_tool=name,
                    read_only=False, enabled=bool(server.enabled)))
        return out

    def all(self, include_disabled: bool = False) -> list[ToolDescriptor]:
        tools = self.builtin() + self.system() + self.mcp_tools(include_disabled)
        if include_disabled:
            return tools
        return [t for t in tools if t.enabled]

    # ------------------------------------------------------------ 智能体视角
    @staticmethod
    def _allowed(name: str, selected: list[str]) -> bool:
        if not selected or "*" in selected:
            return True
        return any(name == pat or fnmatch.fnmatchcase(name, pat) for pat in selected)

    def for_agent(self, agent: AgentProfile | None,
                  include_disabled: bool = False) -> list[ToolDescriptor]:
        tools = self.all(include_disabled=include_disabled)
        if agent is None:
            return tools
        return [t for t in tools if self._allowed(t.name, agent.tool_ids)]

    def find(self, name: str, agent: AgentProfile | None = None) -> ToolDescriptor | None:
        for tool in self.for_agent(agent, include_disabled=True):
            if tool.name == name:
                return tool
        return None

    def mcp_server(self, server_id: str) -> MCPServer | None:
        for server in self.store.mcp_servers():
            if server.id == server_id:
                return server
        return None

    def refresh_mcp(self, server_id: str) -> list[dict]:
        server = self.mcp_server(server_id)
        if server is None:
            raise MCPError(f"没有这个 MCP 服务器：{server_id}")
        return self.mcp.refresh(server)

    # ------------------------------------------------------------ 执行
    def execute(self, name: str, args: dict | None, *,
                store=None, state: dict | None = None,
                knowledge=None, on_event=None) -> dict:
        """执行一个工具，返回统一的观察结果。

        ``layers`` 是本次新产生的图层 meta；``steps`` 是可直接交给
        对话面板渲染的步骤记录。异常不抛出，转成 ok=False 的观察。
        """
        args = dict(args or {})
        store = store or self.store
        tool = self.find(name)
        if tool is None:
            return {"ok": False, "message": f"未知工具：{name}", "steps": [], "layers": []}
        if tool.kind == "builtin":
            return self._exec_builtin(tool, args, store, state, on_event)
        if tool.kind == "mcp":
            return self._exec_mcp(tool, args)
        return self._exec_system(tool, args, store, knowledge)

    def _exec_builtin(self, tool: ToolDescriptor, args: dict, store,
                      state: dict | None, on_event) -> dict:
        from ..agent import run_plan
        spec = registry_get(tool.name)
        if spec is None:
            return {"ok": False, "message": f"内置算子不存在：{tool.name}",
                    "steps": [], "layers": []}
        clean, errors = spec.validate(args)
        if errors:
            return {"ok": False, "message": "；".join(errors), "steps": [], "layers": []}
        state = state if state is not None else {}
        t0 = time.time()
        try:
            steps, lines, new_layers = run_plan(
                store, [{"tool": tool.name, "args": clean}], state=state,
                on_event=None)
        except Exception as e:                  # noqa: BLE001
            return {"ok": False, "message": f"「{tool.title}」失败：{e}",
                    "steps": [], "layers": [], "state": state}
        ok = bool(steps and steps[-1].get("status") not in ("error", "cancelled")
                  and not state.get("error"))
        message = "\n".join(str(x) for x in lines if x).strip()
        if not message:
            message = f"「{tool.title}」完成" if ok else f"「{tool.title}」失败"
        return {"ok": ok, "message": message, "lines": lines, "steps": steps,
                "layers": new_layers, "state": state,
                "elapsed": round(time.time() - t0, 3)}

    def _exec_mcp(self, tool: ToolDescriptor, args: dict) -> dict:
        server = self.mcp_server(tool.server_id)
        if server is None:
            return {"ok": False, "message": f"MCP 服务器不存在：{tool.server_id}",
                    "steps": [], "layers": []}
        if not server.enabled:
            return {"ok": False, "message": f"MCP 服务器「{server.name}」未启用",
                    "steps": [], "layers": []}
        t0 = time.time()
        try:
            result = self.mcp.call(server, tool.server_tool, args)
        except Exception as e:                  # noqa: BLE001
            return {"ok": False, "message": f"MCP 调用失败：{e}",
                    "steps": [], "layers": [], "elapsed": round(time.time() - t0, 3)}
        text = tool_text(result) or "（MCP 没有返回文本内容）"
        is_error = bool(isinstance(result, dict) and result.get("isError"))
        step = {"tool": tool.name, "label": tool.title, "args": args,
                "status": "error" if is_error else "ok", "message": text[:2000],
                "warnings": [], "data": {"mcp": result} if isinstance(result, dict) else {},
                "elapsed": round(time.time() - t0, 3), "layer": None}
        return {"ok": not is_error, "message": text, "lines": [text],
                "steps": [step], "layers": [], "elapsed": step["elapsed"]}

    def _exec_system(self, tool: ToolDescriptor, args: dict, store, knowledge) -> dict:
        def meta_of(lid: str, name: str = ""):
            if self.metadata is None:
                return None
            try:
                return self.metadata(layer_id=lid, name=name)
            except Exception:                   # noqa: BLE001
                return None

        if tool.name == "sys.layer_list":
            rows = []
            for lid, lay in store.layers.items():
                try:
                    meta = lay.meta()
                except Exception:               # noqa: BLE001
                    meta = {}
                line = (f"- {lay.name}（{lid}）："
                        f"{'栅格' if getattr(lay, 'is_raster', False) else '矢量'}，"
                        f"{meta.get('count', '?')} 个要素，CRS {meta.get('crs') or '未知'}")
                row = meta_of(lid, getattr(lay, "name", ""))
                if row is not None:
                    tags = "、".join(row.tags)
                    line += f"；业务元数据：{row.description[:60]}"
                    if tags:
                        line += f"（{tags}）"
                rows.append(line)
            text = "\n".join(rows) or "当前工程还没有图层。"
            return {"ok": True, "message": text, "lines": [text], "steps": [], "layers": []}
        if tool.name == "sys.layer_describe":
            ref = str(args.get("layer") or "")
            lay = store.get(ref) if ref else None
            if lay is None:
                return {"ok": False, "message": f"找不到图层「{ref}」", "steps": [], "layers": []}
            try:
                meta = lay.meta()
            except Exception:                   # noqa: BLE001
                meta = {}
            fields = meta.get("fields") or meta.get("columns") or []
            bits = [f"图层：{lay.name}", f"CRS：{meta.get('crs') or '未知'}",
                    f"要素数：{meta.get('count', '?')}"]
            if fields:
                bits.append("字段：" + "、".join(str(f) for f in list(fields)[:60]))
            if getattr(lay, "is_raster", False):
                bits.append(f"栅格：{meta.get('width', '?')}×{meta.get('height', '?')}，"
                            f"波段 {meta.get('bands', '?')}")
            row = meta_of(getattr(lay, "id", ""), getattr(lay, "name", ""))
            if row is not None:
                bits.append(f"业务元数据：{row.description or '（无说明）'}")
                if row.source:
                    bits.append(f"来源：{row.source}")
                if row.tags:
                    bits.append("标签：" + "、".join(row.tags))
            text = "\n".join(bits)
            return {"ok": True, "message": text, "lines": [text], "steps": [], "layers": []}
        if tool.name == "sys.knowledge_search":
            query = str(args.get("query") or "")
            limit = max(1, min(8, int(args.get("limit", 3) or 3)))
            hits = knowledge.search(query, limit=limit) if knowledge is not None else []
            if not hits:
                text = "知识库没有命中；可以换关键词，或先在「平台 → 知识库」补充文档。"
                return {"ok": True, "message": text, "lines": [text], "steps": [],
                        "layers": [], "hits": []}
            text = "\n\n".join(f"【{h.title}】{h.snippet}" for h in hits)
            return {"ok": True, "message": text, "lines": [text], "steps": [],
                    "layers": [], "hits": [h.to_dict() for h in hits]}
        return {"ok": False, "message": f"系统工具未实现：{tool.name}",
                "steps": [], "layers": []}
