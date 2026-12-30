"""空间智能体平台门面：把配置、技能、知识、工具、安全和三种模式装在一起。

界面只依赖这个对象：
    platform = Platform()
    res = platform.run("auto", text, store=..., planner=..., cfg=...)
    platform.save()

它不 import Qt；测试可以在临时目录构造一个完全独立的平台。
"""
from __future__ import annotations

import time
from pathlib import Path

from ..config import ROOT, is_ready
from .agents import PlatformAgentRunner
from .knowledge import KnowledgeIndex
from .mcp import MCPManager
from .models import (AgentProfile, DatasetMeta, MODES, MODE_LABELS, ModelProfile,
                     SecurityPolicy, to_dict)
from .remote import RemoteBridge
from .router import ModeDecision, choose_mode
from .security import SecurityManager
from .skill_catalog import SkillCatalog
from .store import PlatformStore
from .tools import ToolCatalog


class Platform:
    def __init__(self, root: Path | str | None = None,
                 skills_root: Path | str | None = None):
        self.store = PlatformStore(root)
        self.skills = SkillCatalog(skills_root or (ROOT / "skills"),
                                   disabled=self._disabled_skills())
        self.knowledge = KnowledgeIndex(self.store.knowledge_bases(),
                                       root=self.store.root)
        self.mcp = MCPManager(self.store.mcp_servers())
        self.tools = ToolCatalog(self.store, self.mcp, metadata=self.meta_for)
        self.remote = RemoteBridge(self.store.remote_channels())
        self.security = SecurityManager(
            self.store.security(),
            root=self.store.root if self.store.root else None)
        self.runner = PlatformAgentRunner(self)

    # ------------------------------------------------------------ 读取
    def _disabled_skills(self) -> set[str]:
        disabled = set()
        try:
            from ..config import load_cfg
            cfg = load_cfg()
            if not cfg.get("skills_enabled", True):
                disabled.add("*")
            disabled.update(str(x) for x in (cfg.get("skills_disabled") or []))
        except Exception:                       # noqa: BLE001
            pass
        overrides = self.store.config.get("skill_overrides") or {}
        for key, value in overrides.items():
            if not value:
                disabled.add(str(key))
            else:
                disabled.discard(str(key))
        # 单独勾选某个技能时，允许绕过旧的「技能总开关」；
        # 否则平台页里的勾选看起来永远不生效。
        if any(bool(v) for v in overrides.values()):
            disabled.discard("*")
        return disabled

    def reload(self) -> "Platform":
        self.skills.disabled = self._disabled_skills()
        self.skills.refresh()
        self.knowledge.replace(self.store.knowledge_bases())
        self.mcp.replace(self.store.mcp_servers())
        self.tools.mcp = self.mcp
        self.remote.replace(self.store.remote_channels())
        self.security.replace(self.store.security())
        return self

    def save(self) -> None:
        self.store.config["ui"] = {
            **dict(self.store.config.get("ui") or {}),
        }
        try:
            self.store.save()
        finally:
            # 磁盘写失败（只读安装/沙箱）也要让本次会话立即用上新配置；
            # 错误继续抛给界面提示，但运行时不回退到旧值。
            self.reload()

    # ------------------------------------------------------------ 生命周期
    def close(self) -> None:
        try:
            self.mcp.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self.remote.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self.knowledge.close()
        except Exception:                       # noqa: BLE001
            pass

    # ------------------------------------------------------------ 智能体 / 模型
    def agents(self) -> list[AgentProfile]:
        return self.store.agents()

    def agent(self, agent_id: str | None) -> AgentProfile | None:
        if agent_id:
            for agent in self.store.agents():
                if agent.id == agent_id:
                    return agent
        return None

    def agent_for_mode(self, mode: str) -> AgentProfile | None:
        last = str((self.store.config.get("ui") or {}).get("last_agent") or "")
        if last:
            chosen = self.agent(last)
            if chosen is not None and chosen.mode == mode and chosen.enabled:
                return chosen
        for agent in self.store.agents():
            if agent.mode == mode and agent.enabled:
                return agent
        for agent in self.store.agents():
            if agent.mode == mode:
                return agent
        return None

    def mode_for_agent(self, agent_id: str | None) -> str:
        agent = self.agent(agent_id)
        return agent.mode if agent is not None else "workflow"

    def model_for(self, agent: AgentProfile | None) -> ModelProfile | None:
        if agent is None or not agent.model_id:
            return None
        for model in self.store.models():
            if model.id == agent.model_id:
                return model
        return None

    def model_ready(self, agent: AgentProfile | None, cfg: dict) -> bool:
        model = self.model_for(agent)
        merged = dict(cfg or {})
        if model is not None and model.enabled:
            if model.api_key:
                merged["api_key"] = model.api_key
            if model.model:
                merged["model"] = model.model
        return is_ready(merged)

    # ------------------------------------------------------------ 元数据
    def metadata(self) -> list[DatasetMeta]:
        return self.store.metadata()

    def meta_for(self, *, layer_id: str = "", name: str = "") -> DatasetMeta | None:
        """按图层 id 或名称找业务元数据；名称匹配只做精确匹配，避免误配。"""
        for meta in self.store.metadata():
            if layer_id and meta.layer_id == layer_id:
                return meta
            if name and meta.name == name:
                return meta
        return None

    def capture_layer_metadata(self, store, result: dict, mode: str) -> None:
        """把本次运行新生成的图层登记成元数据（已存在则只更新 CRS/名称）。

        运行失败或只聊天时没有新图层，不会写任何东西。
        """
        if store is None or not isinstance(result, dict):
            return
        existing = {m.layer_id for m in self.store.metadata() if m.layer_id}
        changed = False
        for step in result.get("steps") or []:
            layer = step.get("layer") if isinstance(step, dict) else None
            if not isinstance(layer, dict):
                continue
            lid = str(layer.get("id") or "")
            name = str(layer.get("name") or "")
            if not lid or lid in existing:
                continue
            try:
                live = store.get(lid)
                live_meta = live.meta() if live is not None else {}
            except Exception:                   # noqa: BLE001
                live = None
                live_meta = {}
            self.store.config.setdefault("metadata", []).append(to_dict(DatasetMeta(
                name=name or lid,
                kind="raster" if getattr(live, "is_raster", False) else "vector",
                layer_id=lid, crs=str(live_meta.get("crs") or ""),
                source=f"{self.mode_label(mode)}运行生成",
                owner="Agent", tags=[mode],
                description=f"由{mode}模式生成的结果图层，要素数 "
                            f"{live_meta.get('count', '?')}。",
            )))
            existing.add(lid)
            changed = True
        if changed:
            # 运行结束顺手落盘；失败不阻断结果返回
            try:
                self.store.save()
            except Exception:                   # noqa: BLE001
                pass

    # ------------------------------------------------------------ 运行
    def route_mode(self, text: str, *, last_mode: str | None = None,
                   clarify: bool = False) -> ModeDecision:
        """按任务复杂度自动选择工作模式；界面不用再手动选。"""
        return choose_mode(text, last_mode=last_mode, clarify=clarify)

    def run(self, mode: str, text: str, **kwargs) -> dict:
        requested = str(mode or "auto").strip() or "auto"
        last_mode = str(kwargs.pop("last_mode", "") or "")
        decision: ModeDecision | None = None
        if requested == "auto":
            decision = self.route_mode(
                text, last_mode=last_mode,
                clarify=bool(kwargs.get("clarify_context")))
            mode = decision.mode
        elif requested not in MODES:
            # 旧调用/拼错模式名仍然按原来的保守行为走工作流，不猜。
            mode = "workflow"
            requested = "workflow"
        if mode not in MODES:
            mode = "workflow"
        agent = self.agent_for_mode(mode)
        self.remote.send("run.started", {
            "mode": mode, "text": str(text)[:120],
            "reason": decision.reason if decision else "",
            "agent": agent.id if agent else "",
        })
        try:
            result = self.runner.run(
                mode, text, mode_reason=(decision.reason if decision else ""),
                mode_requested=requested, **kwargs)
        except Exception as e:
            self.remote.send("run.finished", {"mode": mode, "status": "failed",
                                              "error": str(e)[:300]})
            raise
        if decision is not None:
            result["mode_requested"] = "auto"
            result["mode_auto"] = True
            result["mode_reason"] = decision.reason
            result["mode_complexity"] = decision.complexity
        try:
            self.capture_layer_metadata(kwargs.get("store"), result, mode)
        except Exception:                       # noqa: BLE001
            pass
        status = ("cancelled" if result.get("cancelled") else
                  "failed" if result.get("error") else "succeeded")
        self.remote.send("run.finished", {
            "mode": mode, "status": status,
            "reason": decision.reason if decision else "",
            "steps": len(result.get("steps") or []),
            "reply": str(result.get("reply") or "")[:200],
        })
        return result

    # ------------------------------------------------------------ MCP
    def refresh_mcp(self, server_id: str) -> list[dict]:
        try:
            tools = self.tools.refresh_mcp(server_id)
        except Exception as e:                  # noqa: BLE001 - 失败原因要留在列表里
            self._save_mcp_state(server_id, [], str(e))
            raise
        self._save_mcp_state(server_id, tools, "")
        return tools

    def _save_mcp_state(self, server_id: str, tools: list[dict],
                        error: str) -> None:
        """把「工具数 / 上次错误」写回配置，列表里能直接看到为什么连不上。"""
        for raw in self.store.config.get("mcp_servers") or []:
            if str(raw.get("id")) != server_id:
                continue
            raw["tools"] = list(tools)
            raw["last_error"] = error[:500]
            raw["last_seen"] = time.time()
            break
        try:
            self.store.save()
        except Exception:                       # noqa: BLE001
            pass
        self.reload()

    def mcp_error(self, server_id: str) -> str:
        server = self.tools.mcp_server(server_id)
        return server.last_error if server is not None else ""

    # ------------------------------------------------------------ 统计 / 记录
    def stats(self) -> dict:
        return {
            "agents": len(self.store.agents()),
            "models": len(self.store.models()),
            "kbs": len(self.store.knowledge_bases()),
            "docs": sum(len(kb.docs) for kb in self.store.knowledge_bases()),
            "mcp": len(self.store.mcp_servers()),
            "mcp_enabled": sum(1 for s in self.store.mcp_servers() if s.enabled),
            "channels": len(self.store.remote_channels()),
            "metadata": len(self.store.metadata()),
            "skills": len(self.skills.all()),
            "tools": len(self.tools.all()),
            "kb_backend": self.knowledge.status().get("backend", ""),
            "kb_chunks": self.knowledge.status().get("chunks", 0),
        }

    def recent_runs(self, limit: int = 80):
        return self.store.recent_runs(limit)

    def recent_audit(self, limit: int = 100):
        return self.security.recent_audit(limit)

    def audit(self, event: dict) -> None:
        self.security.audit(event)

    def mode_label(self, mode: str) -> str:
        return MODE_LABELS.get(mode, mode)
