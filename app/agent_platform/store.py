"""平台配置与运行记录的持久化。

平台配置是一份 JSON（默认 data/platform.json），保存模型、智能体、知识库、
MCP 服务器、远控通道和安全策略；运行记录单独写 runs.jsonl，避免配置频繁重写。
数据目录不可写时（只读安装 / 沙箱）退回内存，界面仍可浏览默认配置。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from ..config import ROOT, load_cfg
from .models import (AgentProfile, DatasetMeta, KnowledgeBase, KnowledgeDoc, MCPServer,
                     ModelProfile, RemoteChannel, RunRecord, SecurityPolicy,
                     new_id, to_dict)

DEFAULT_DIR = ROOT / "data"
ENV_DIR = "GIS_AGENT_PLATFORM_DIR"


def _load_legacy_cfg() -> dict:
    try:
        return load_cfg()
    except Exception:                           # noqa: BLE001
        return {}


def _seed_model() -> ModelProfile:
    cfg = _load_legacy_cfg()
    return ModelProfile(
        id="model-default",
        name="默认模型",
        provider="openai",
        base_url=str(cfg.get("base_url") or ""),
        api_key=str(cfg.get("api_key") or ""),
        model=str(cfg.get("model") or ""),
        api_format=str(cfg.get("api_format") or "openai_chat"),
        enabled=bool(cfg.get("enabled", True)),
    )


def _seed_agents() -> list[AgentProfile]:
    return [
        AgentProfile(
            id="agent-workflow", name="工作流智能体", mode="workflow",
            description="一次规划、按步骤执行；适合边界清楚的分析任务。",
            model_id="model-default", skill_ids=["*"], tool_ids=["*"], max_steps=16,
        ),
        AgentProfile(
            id="agent-long", name="长规划智能体", mode="long_plan",
            description="拆目标与里程碑，逐段执行，失败时重规划；适合多阶段项目。",
            model_id="model-default", skill_ids=["*"], tool_ids=["*"], max_steps=12,
        ),
        AgentProfile(
            id="agent-loop", name="循环推理智能体", mode="loop",
            description="思考 → 调工具 → 观察 → 再思考；适合需要探索和校正的任务。",
            model_id="model-default", skill_ids=["*"], tool_ids=["*"], max_steps=8,
            permissions={"mcp.*": "ask", "export_*": "ask", "*": "allow"},
        ),
    ]


def _seed_mcp() -> list[MCPServer]:
    return [
        MCPServer(
            id="mcp-geoserver", name="GeoServer MCP", transport="http",
            url="http://127.0.0.1:8080/geoserver/mcp",
            description=(
                "GeoServer 3 自带的 MCP 端点：图层/工作区/样式/图层组管理、WFS 查询、"
                "WMS 出图、切片任务。地址就是 /geoserver/mcp（流式 HTTP），"
                "受 GeoServer 安全保护，要在「请求头 JSON」里填 Basic 凭据"
                "（默认 admin/geoserver → Basic YWRtaW46Z2Vvc2VydmVy）；"
                "/geoserver/web、/geoserver/rest 是网页和 REST，别填。"),
            enabled=False,
        ),
        MCPServer(
            id="mcp-qgis", name="QGIS MCP", transport="stdio",
            command="qgis-mcp", args=[],
            description="调用本机 QGIS Processing 算法（需安装 qgis-mcp 并加入 PATH）。",
            enabled=False,
        ),
    ]


def _seed_knowledge() -> list[KnowledgeBase]:
    docs = [
        KnowledgeDoc(
            id="doc-metrics", title="空间分析常用口径",
            tags=["面积", "缓冲区", "坐标系", "叠加"],
            text=(
                "面积统计前先确认坐标系：4326 的度不能直接当平方米，应投影到 CGCS2000 3 度带"
                "或 Web Mercator 后再算面积。缓冲区距离单位与图层 CRS 一致；对经纬度数据按米缓冲时"
                "先投影。叠加分析优先用空间连接保留属性，再按分组字段汇总。统计结果要说明"
                "使用的字段、分组口径和单位。"),
        ),
        KnowledgeDoc(
            id="doc-geoserver", title="GeoServer 发布与 WFS 查询",
            tags=["GeoServer", "WFS", "WMS", "发布"],
            text=(
                "GeoServer MCP 通常提供工作区、数据存储、图层发布与 WFS 查询能力。发布前确认"
                "工作区存在、数据存储连接可用、图层名不与已有资源冲突。WFS 查询要带类型名、"
                "bbox 和最大要素数，避免一次拉取整层。涉及写操作（发布/删除）应先确认。"),
        ),
        KnowledgeDoc(
            id="doc-qgis", title="QGIS 处理算法与图层约定",
            tags=["QGIS", "Processing", "算法"],
            text=(
                "QGIS MCP 通过 Processing 算法执行栅格/矢量处理。调用前确认算法 id、输入图层、"
                "输出路径和参数名；输出尽量写临时 GeoPackage，再由 GIS Agent 载入。"
                "QGIS 算法对 CRS 和字段类型敏感，失败时先看算法日志里的参数校验信息。"),
        ),
        KnowledgeDoc(
            id="doc-safety", title="工具调用安全约定",
            tags=["安全", "权限", "确认"],
            text=(
                "只读分析可直接执行；发布、删除、覆盖、导出到工作区外、远程 MCP 写操作"
                "必须二次确认。不在提示词里传递 API Key；连接信息由平台配置注入。"
                "所有工具调用写入审计日志，包含智能体、工具、参数摘要、结果状态和耗时。"),
        ),
    ]
    return [KnowledgeBase(
        id="kb-default", name="GIS 规范与业务知识",
        description="空间分析口径、GeoServer/QGIS 接入、安全约定。",
        docs=docs,
    )]


def default_config() -> dict:
    model = _seed_model()
    return {
        "version": 1,
        "models": [to_dict(model)],
        "agents": [to_dict(a) for a in _seed_agents()],
        "knowledge_bases": [to_dict(kb) for kb in _seed_knowledge()],
        "metadata": [],
        "mcp_servers": [to_dict(s) for s in _seed_mcp()],
        "remote_channels": [],
        "skill_overrides": {},          # skill id/name -> enabled
        "security": to_dict(SecurityPolicy()),
        "ui": {"last_mode": "workflow", "last_agent": "agent-workflow"},
    }


class PlatformStore:
    def __init__(self, root: Path | str | None = None, load: bool = True):
        env_root = os.environ.get(ENV_DIR)
        self.root = Path(root or env_root or DEFAULT_DIR)
        self.path = self.root / "platform.json"
        self.runs_path = self.root / "runs.jsonl"
        self.config: dict = default_config()
        self.last_error = ""
        self._lock = threading.RLock()
        self._runs: list[dict] = []
        if load:
            self.reload()

    # -------------------------------------------------------------- 配置
    def reload(self) -> dict:
        if not self.path.is_file():
            return self.config
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.config = self.normalize(raw)
        except Exception as e:                  # noqa: BLE001
            self.last_error = f"读取平台配置失败：{e}"
        return self.config

    def normalize(self, raw: dict) -> dict:
        base = default_config()
        out = dict(base)
        out.update({k: v for k, v in (raw or {}).items() if v is not None})
        out["models"] = [to_dict(ModelProfile.from_dict(x))
                         for x in _list_dicts(out.get("models"))] or base["models"]
        out["agents"] = [to_dict(AgentProfile.from_dict(x))
                         for x in _list_dicts(out.get("agents"))]
        if not out["agents"]:
            out["agents"] = base["agents"]
        out["knowledge_bases"] = [to_dict(KnowledgeBase.from_dict(x))
                                  for x in _list_dicts(out.get("knowledge_bases"))]
        out["mcp_servers"] = [to_dict(MCPServer.from_dict(x))
                              for x in _list_dicts(out.get("mcp_servers"))]
        out["metadata"] = [to_dict(DatasetMeta.from_dict(x))
                           for x in _list_dicts(out.get("metadata"))]
        out["remote_channels"] = [to_dict(RemoteChannel.from_dict(x))
                                  for x in _list_dicts(out.get("remote_channels"))]
        sec = SecurityPolicy.from_dict(out.get("security") or {})
        out["security"] = to_dict(sec)
        if not isinstance(out.get("skill_overrides"), dict):
            out["skill_overrides"] = {}
        if not isinstance(out.get("ui"), dict):
            out["ui"] = {"last_mode": "workflow", "last_agent": "agent-workflow"}
        # 每个模式至少有一个可用智能体，自动路由才不会指向空对象
        modes = {str(a.get("mode")) for a in out["agents"]}
        for profile in _seed_agents():
            if profile.mode not in modes:
                out["agents"].append(to_dict(profile))
        return out

    def save(self) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.config, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self.path)

    # -------------------------------------------------------------- 对象
    def models(self) -> list[ModelProfile]:
        return [ModelProfile.from_dict(x) for x in self.config.get("models") or []]

    def agents(self) -> list[AgentProfile]:
        return [AgentProfile.from_dict(x) for x in self.config.get("agents") or []]

    def knowledge_bases(self) -> list[KnowledgeBase]:
        return [KnowledgeBase.from_dict(x)
                for x in self.config.get("knowledge_bases") or []]

    def mcp_servers(self) -> list[MCPServer]:
        return [MCPServer.from_dict(x) for x in self.config.get("mcp_servers") or []]

    def remote_channels(self) -> list[RemoteChannel]:
        return [RemoteChannel.from_dict(x)
                for x in self.config.get("remote_channels") or []]

    def metadata(self) -> list[DatasetMeta]:
        return [DatasetMeta.from_dict(x)
                for x in self.config.get("metadata") or []]

    def security(self) -> SecurityPolicy:
        return SecurityPolicy.from_dict(self.config.get("security") or {})

    # 写回单个对象：UI 用字典编辑，保存前统一序列化
    def upsert(self, section: str, obj: dict, key: str = "id") -> dict:
        items = [dict(x) for x in self.config.get(section) or []]
        oid = str(obj.get(key) or "")
        if not oid:
            oid = new_id(section[:3] or "item")
            obj = {**obj, key: oid}
        for i, item in enumerate(items):
            if str(item.get(key)) == oid:
                items[i] = {**item, **obj}
                break
        else:
            items.append(dict(obj))
        self.config[section] = items
        return dict(obj)

    def remove(self, section: str, oid: str) -> bool:
        items = [x for x in self.config.get(section) or [] if str(x.get("id")) != oid]
        changed = len(items) != len(self.config.get(section) or [])
        self.config[section] = items
        return changed

    # -------------------------------------------------------------- 运行记录
    def append_run(self, record: RunRecord | dict) -> None:
        data = to_dict(record) if not isinstance(record, dict) else dict(record)
        with self._lock:
            self._runs.append(data)
            self._runs = self._runs[-300:]
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                with self.runs_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(data, ensure_ascii=False) + "\n")
            except Exception as e:              # noqa: BLE001
                self.last_error = f"写运行记录失败：{e}"

    def recent_runs(self, limit: int = 80) -> list[RunRecord]:
        rows: list[dict] = []
        try:
            if self.runs_path.is_file():
                lines = self.runs_path.read_text(encoding="utf-8",
                                                 errors="replace").splitlines()[-max(1, limit):]
                for line in lines:
                    try:
                        item = json.loads(line)
                        if isinstance(item, dict):
                            rows.append(item)
                    except Exception:           # noqa: BLE001
                        continue
        except Exception:                       # noqa: BLE001
            rows = list(self._runs[-max(1, limit):])
        if not rows:
            rows = list(self._runs[-max(1, limit):])
        return [RunRecord.from_dict(x) for x in rows]


def _list_dicts(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [dict(x) for x in value if isinstance(x, dict)]
