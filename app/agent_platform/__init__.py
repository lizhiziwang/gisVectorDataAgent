"""空间智能体平台（与 Qt 无关）。

对外入口：``from app.agent_platform import Platform``。
"""
from .models import (AgentProfile, DatasetMeta, KnowledgeBase, KnowledgeDoc, MCPServer,
                     ModelProfile, MODE_DESCRIPTIONS, MODE_LABELS, MODES,
                     RemoteChannel, RunRecord, SecurityPolicy)
from .router import ModeDecision, choose_mode
from .service import Platform

__all__ = [
    "Platform", "AgentProfile", "ModelProfile", "MCPServer", "KnowledgeBase",
    "KnowledgeDoc", "DatasetMeta", "RemoteChannel", "SecurityPolicy", "RunRecord",
    "MODES", "MODE_LABELS", "MODE_DESCRIPTIONS", "ModeDecision", "choose_mode",
]
