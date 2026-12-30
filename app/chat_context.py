"""对话上下文清理。

历史里曾经把「原始需求 + 对刚才问题的回答」反复拼接，且内存里写成了
`count` 字段，导致模型拿到的 history 为空或指数级膨胀。这里做两件事：

1. ``clean_history`` 统一兼容 ``content`` / ``count``，并去掉追加的澄清块；
2. ``clarify_prompt`` 只拼一次「原始需求 + 当前问题 + 回答」，避免下一次
   澄清把旧问题再嵌套进去。
"""
from __future__ import annotations

_MARKER = "\n（对刚才的问题「"


def strip_clarify(text: str) -> str:
    """去掉消息末尾追加的澄清问答块，保留用户真正说过的那句话。"""
    raw = str(text or "")
    idx = raw.find(_MARKER)
    if idx >= 0:
        raw = raw[:idx]
    return raw.strip()


def clarify_prompt(origin: str, question: str, answer: str) -> str:
    """构造一条给模型的澄清回答；origin 必须已经是不带追加块的原始需求。"""
    origin = strip_clarify(origin) or "（未提供原始需求）"
    q = " ".join(str(question or "").split())
    a = " ".join(str(answer or "").split())
    return f"{origin}\n（对刚才的问题「{q}」，我的回答是：{a}）"


def clean_history(history: list[dict] | None, limit: int = 8) -> list[dict]:
    """给模型用的最近历史：字段统一、去澄清拼接、去连续重复。"""
    out: list[dict] = []
    for item in list(history or [])[-max(1, int(limit or 8)):]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = item.get("content")
        if not content:
            # 兼容旧版内存 history 的 ``count`` 字段
            content = item.get("count") or item.get("text") or ""
        content = str(content or "")
        if role == "user":
            content = strip_clarify(content)
        content = content.strip()
        if not content:
            continue
        content = content[:1600]
        if out and out[-1].get("role") == role and out[-1].get("content") == content:
            continue
        out.append({"role": role, "content": content})
    return out
