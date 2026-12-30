"""安全策略：工具授权、路径白名单、审计。

策略匹配顺序（先命中先赢）：
  1. 智能体自己的 permissions（如 {"mcp.*": "ask", "*": "allow"}）
  2. 平台 security.tool_policies
  3. 平台默认策略（allow / ask / deny）

`ask` 只表示「需要确认」，不在这里弹窗：调用方（桌面确认对话框 / 远程审批）
负责把它变成一次人机确认。没有确认通道时，写操作应拒绝而不是静默放行。
"""
from __future__ import annotations

import fnmatch
import json
import threading
import time
from pathlib import Path
from typing import Any

from .models import AgentProfile, SecurityPolicy

SENSITIVE_KEYS = ("api_key", "apikey", "token", "password", "secret", "authorization")


class SecurityManager:
    def __init__(self, policy: SecurityPolicy | None = None, root: Path | str | None = None):
        self.policy = policy or SecurityPolicy()
        self.root = Path(root) if root else None
        self.audit_path = (self.root / "audit.jsonl") if self.root else None
        self._lock = threading.Lock()

    def replace(self, policy: SecurityPolicy) -> None:
        self.policy = policy

    # ------------------------------------------------------------ 授权
    def _policy_value(self, agent: AgentProfile | None, tool: str) -> tuple[str, str]:
        patterns: list[tuple[str, str]] = []
        if agent is not None:
            patterns.extend((str(k), str(v)) for k, v in agent.permissions.items())
        patterns.extend((str(k), str(v)) for k, v in self.policy.tool_policies.items())
        for pattern, value in patterns:
            if value not in ("allow", "ask", "deny"):
                continue
            if pattern == tool or fnmatch.fnmatchcase(tool, pattern):
                return value, f"命中规则 {pattern}"
        # 写类工具缺省更严格：即使默认 allow，导出/发布也至少问一次
        if self.policy.confirm_write and _looks_write(tool):
            default = "ask" if self.policy.default == "allow" else self.policy.default
        else:
            default = self.policy.default
        return default, f"默认策略 {default}"

    def authorize(self, agent: AgentProfile | None, tool: str,
                  args: dict | None = None) -> tuple[str, str]:
        value, reason = self._policy_value(agent, tool)
        if value == "deny":
            return "deny", reason
        if value == "ask":
            return "ask", reason
        return "allow", reason

    def path_allowed(self, path: str | Path) -> bool:
        if not self.policy.allowed_paths:
            return True
        try:
            target = Path(path).resolve()
        except Exception:                       # noqa: BLE001
            return False
        for root in self.policy.allowed_paths:
            try:
                target.relative_to(Path(root).resolve())
                return True
            except Exception:                   # noqa: BLE001
                continue
        return False

    # ------------------------------------------------------------ 审计
    @staticmethod
    def _clean(value: Any, depth: int = 0) -> Any:
        if depth > 4:
            return "…"
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if any(s in str(k).lower() for s in SENSITIVE_KEYS):
                    out[str(k)] = "***"
                else:
                    out[str(k)] = SecurityManager._clean(v, depth + 1)
            return out
        if isinstance(value, (list, tuple)):
            return [SecurityManager._clean(v, depth + 1) for v in value[:20]]
        if isinstance(value, str) and len(value) > 300:
            return value[:300] + "…"
        return value

    def audit(self, event: dict) -> None:
        if not self.policy.audit or self.audit_path is None:
            return
        row = {"ts": time.time(), **self._clean(event)}
        try:
            with self._lock:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:                       # noqa: BLE001 - 审计失败不阻断分析
            pass

    def recent_audit(self, limit: int = 100) -> list[dict]:
        if self.audit_path is None or not self.audit_path.is_file():
            return []
        try:
            lines = self.audit_path.read_text(encoding="utf-8",
                                              errors="replace").splitlines()[-max(1, limit):]
            out = []
            for line in lines:
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        out.append(item)
                except Exception:               # noqa: BLE001
                    continue
            return out
        except Exception:                       # noqa: BLE001
            return []


def _looks_write(tool: str) -> bool:
    name = tool.lower()
    return any(word in name for word in (
        "export", "save", "write", "delete", "remove", "publish", "upload",
        "create", "update", "clip", "buffer", "dissolve", "overlay", "join",
    ))
