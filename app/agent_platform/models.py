"""空间智能体平台的数据模型。

这一层刻意不依赖 Qt、不依赖 GeoPandas：配置、运行记录、消息体都是纯数据，
后续可以搬到 CLI / HTTP / 远程通道，界面只是其中一个订阅方。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

MODES = ("workflow", "long_plan", "loop")
MODE_LABELS = {
    "workflow": "工作流",
    "long_plan": "长规划",
    "loop": "循环推理",
}
MODE_DESCRIPTIONS = {
    "workflow": "把需求编译成算子 DAG / 步骤链，一次规划、按序执行；适合边界清楚的分析任务。",
    "long_plan": "先拆目标、里程碑和验收条件，再逐段执行；失败时允许重规划；适合多阶段项目。",
    "loop": "模型在「思考 → 调用工具 → 观察结果」之间循环，边做边调整；适合需要探索的任务。",
}

SKILL_CATEGORIES = {
    "gis": "GIS 通用",
    "business": "业务场景",
    "third_party": "第三方",
}

POLICIES = ("allow", "ask", "deny")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def now() -> float:
    return time.time()


def _list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


@dataclass
class ModelProfile:
    id: str = field(default_factory=lambda: new_id("model"))
    name: str = "默认模型"
    provider: str = "openai"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    api_format: str = "openai_chat"
    temperature: float = 0.2
    max_tokens: int = 4096
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "ModelProfile":
        data = dict(data or {})
        return cls(
            id=str(data.get("id") or new_id("model")),
            name=str(data.get("name") or "默认模型"),
            provider=str(data.get("provider") or "openai"),
            base_url=str(data.get("base_url") or ""),
            api_key=str(data.get("api_key") or ""),
            model=str(data.get("model") or ""),
            api_format=str(data.get("api_format") or "openai_chat"),
            temperature=float(data.get("temperature", 0.2) or 0.2),
            max_tokens=int(data.get("max_tokens", 4096) or 4096),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass
class AgentProfile:
    id: str = field(default_factory=lambda: new_id("agent"))
    name: str = "工作流智能体"
    mode: str = "workflow"
    description: str = ""
    model_id: str = ""
    skill_ids: list[str] = field(default_factory=list)
    tool_ids: list[str] = field(default_factory=list)
    max_steps: int = 12
    system_prompt: str = ""
    permissions: dict[str, str] = field(default_factory=dict)
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "AgentProfile":
        data = dict(data or {})
        mode = str(data.get("mode") or "workflow")
        if mode not in MODES:
            mode = "workflow"
        return cls(
            id=str(data.get("id") or new_id("agent")),
            name=str(data.get("name") or MODE_LABELS.get(mode, mode)),
            mode=mode,
            description=str(data.get("description") or ""),
            model_id=str(data.get("model_id") or ""),
            skill_ids=[str(x) for x in _list(data.get("skill_ids"))],
            tool_ids=[str(x) for x in _list(data.get("tool_ids"))],
            max_steps=max(1, int(data.get("max_steps", 12) or 12)),
            system_prompt=str(data.get("system_prompt") or ""),
            permissions={str(k): str(v) for k, v in
                         (data.get("permissions") or {}).items()},
            enabled=bool(data.get("enabled", True)),
        )


@dataclass
class MCPServer:
    id: str = field(default_factory=lambda: new_id("mcp"))
    name: str = "MCP Server"
    transport: str = "http"          # http / sse / stdio
    url: str = ""
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    description: str = ""
    enabled: bool = False
    tools: list[dict] = field(default_factory=list)
    last_error: str = ""
    last_seen: float = 0.0

    @classmethod
    def from_dict(cls, data: dict) -> "MCPServer":
        data = dict(data or {})
        transport = str(data.get("transport") or "http").lower()
        return cls(
            id=str(data.get("id") or new_id("mcp")),
            name=str(data.get("name") or "MCP Server"),
            transport=(transport if transport in ("http", "sse", "stdio")
                       else "http"),
            url=str(data.get("url") or ""),
            command=str(data.get("command") or ""),
            args=[str(x) for x in _list(data.get("args"))],
            env={str(k): str(v) for k, v in (data.get("env") or {}).items()},
            headers={str(k): str(v) for k, v in (data.get("headers") or {}).items()},
            description=str(data.get("description") or ""),
            enabled=bool(data.get("enabled", False)),
            tools=[dict(x) for x in _list(data.get("tools")) if isinstance(x, dict)],
            last_error=str(data.get("last_error") or ""),
            last_seen=float(data.get("last_seen", 0) or 0),
        )


@dataclass
class KnowledgeDoc:
    id: str = field(default_factory=lambda: new_id("doc"))
    title: str = "未命名文档"
    text: str = ""
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "KnowledgeDoc":
        data = dict(data or {})
        return cls(
            id=str(data.get("id") or new_id("doc")),
            title=str(data.get("title") or "未命名文档"),
            text=str(data.get("text") or ""),
            tags=[str(x) for x in _list(data.get("tags"))],
        )


@dataclass
class KnowledgeBase:
    id: str = field(default_factory=lambda: new_id("kb"))
    name: str = "知识库"
    description: str = ""
    enabled: bool = True
    docs: list[KnowledgeDoc] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "KnowledgeBase":
        data = dict(data or {})
        return cls(
            id=str(data.get("id") or new_id("kb")),
            name=str(data.get("name") or "知识库"),
            description=str(data.get("description") or ""),
            enabled=bool(data.get("enabled", True)),
            docs=[KnowledgeDoc.from_dict(x) for x in _list(data.get("docs"))
                  if isinstance(x, dict)],
        )


@dataclass
class RemoteChannel:
    id: str = field(default_factory=lambda: new_id("remote"))
    name: str = "远控通道"
    kind: str = "webhook"            # webhook / websocket / mcp_remote
    endpoint: str = ""
    token: str = ""
    events: list[str] = field(default_factory=lambda: ["run.started", "run.finished"])
    enabled: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> "RemoteChannel":
        data = dict(data or {})
        return cls(
            id=str(data.get("id") or new_id("remote")),
            name=str(data.get("name") or "远控通道"),
            kind=str(data.get("kind") or "webhook"),
            endpoint=str(data.get("endpoint") or ""),
            token=str(data.get("token") or ""),
            events=[str(x) for x in _list(data.get("events"))],
            enabled=bool(data.get("enabled", False)),
        )


@dataclass
class DatasetMeta:
    """图层 / 数据集的业务元数据。

    不替代图层自身的技术元信息（CRS、字段、要素数），而是补充
    「这份数据是什么、谁维护、能用在哪些业务、口径从哪来」。
    """
    id: str = field(default_factory=lambda: new_id("meta"))
    name: str = "数据集"
    kind: str = "vector"             # vector / raster / table / service
    layer_id: str = ""
    crs: str = ""
    source: str = ""
    owner: str = ""
    tags: list[str] = field(default_factory=list)
    description: str = ""
    updated_at: float = field(default_factory=now)
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> "DatasetMeta":
        data = dict(data or {})
        return cls(
            id=str(data.get("id") or new_id("meta")),
            name=str(data.get("name") or "数据集"),
            kind=str(data.get("kind") or "vector"),
            layer_id=str(data.get("layer_id") or ""),
            crs=str(data.get("crs") or ""),
            source=str(data.get("source") or ""),
            owner=str(data.get("owner") or ""),
            tags=[str(x) for x in _list(data.get("tags")) if str(x).strip()],
            description=str(data.get("description") or ""),
            updated_at=float(data.get("updated_at") or now()),
            extra=dict(data.get("extra") or {}),
        )


@dataclass
class SecurityPolicy:
    default: str = "ask"             # allow / ask / deny
    tool_policies: dict[str, str] = field(default_factory=dict)
    allowed_paths: list[str] = field(default_factory=list)
    max_steps: int = 12
    audit: bool = True
    confirm_write: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "SecurityPolicy":
        data = dict(data or {})
        default = str(data.get("default") or "ask")
        if default not in POLICIES:
            default = "ask"
        return cls(
            default=default,
            tool_policies={str(k): str(v) for k, v in
                           (data.get("tool_policies") or {}).items()},
            allowed_paths=[str(x) for x in _list(data.get("allowed_paths"))],
            max_steps=max(1, int(data.get("max_steps", 12) or 12)),
            audit=bool(data.get("audit", True)),
            confirm_write=bool(data.get("confirm_write", True)),
        )


@dataclass
class RunRecord:
    id: str = field(default_factory=lambda: new_id("run"))
    created_at: float = field(default_factory=now)
    mode: str = "workflow"
    agent_id: str = ""
    user: str = ""
    status: str = "running"          # running / succeeded / failed / cancelled
    reply: str = ""
    steps: int = 0
    error: str = ""
    elapsed_ms: int = 0
    labels: dict[str, str] = field(default_factory=dict)   # {"model": "...", "model_id": "..."}

    @classmethod
    def from_dict(cls, data: dict) -> "RunRecord":
        data = dict(data or {})
        return cls(
            id=str(data.get("id") or new_id("run")),
            created_at=float(data.get("created_at", now()) or now()),
            mode=str(data.get("mode") or "workflow"),
            agent_id=str(data.get("agent_id") or ""),
            user=str(data.get("user") or ""),
            status=str(data.get("status") or "running"),
            reply=str(data.get("reply") or ""),
            steps=int(data.get("steps", 0) or 0),
            error=str(data.get("error") or ""),
            elapsed_ms=int(data.get("elapsed_ms", 0) or 0),
            labels={str(k): str(v) for k, v in (data.get("labels") or {}).items()},
        )


def to_dict(obj: Any) -> dict:
    if hasattr(obj, "__dataclass_fields__"):
        return asdict(obj)
    return dict(obj or {})
