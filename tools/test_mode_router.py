"""自动模式路由 + 对话上下文清理的纯逻辑回归（无 Qt / 不联网）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent_platform.router import choose_mode  # noqa: E402
from app.chat_context import clean_history, clarify_prompt, strip_clarify  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    print("[1] 自动模式按任务复杂度选择")
    check("简单单步", choose_mode("对道路做 100 米缓冲区").mode, "workflow")
    check("简单生成", choose_mode("帮我生成一个面图层").mode, "workflow")
    check("多阶段", choose_mode("先缓冲，再裁剪，最后统计面积").mode, "long_plan")
    check("批量报告", choose_mode("批量处理所有乡镇并生成报告").mode, "long_plan")
    check("探索排查", choose_mode("帮我看看道路数据有没有问题").mode, "loop")
    check("不确定", choose_mode("我不确定该用哪个字段，先检查一下").mode, "loop")
    check("澄清延续", choose_mode("不需要要素", last_mode="loop", clarify=True).mode,
          "loop")
    check("短句承接", choose_mode("继续按刚才的做", last_mode="long_plan").mode,
          "long_plan")
    check("补充参数承接", choose_mode("坐标系 4490", last_mode="long_plan").mode,
          "long_plan")
    check("解释句承接", choose_mode("我的意思是上述图层用 4490",
                                last_mode="workflow").mode, "workflow")

    print("[2] 澄清上下文只拼一次")
    origin = "给我生成一个全新的面图层"
    first = clarify_prompt(origin, "几何类型？", "面")
    second = clarify_prompt(origin, "坐标系？", "4490")
    check("不再嵌套旧问题", second.count("对刚才的问题"), 1)
    check("保留原始需求", origin in second, True)
    check("去掉追加块", strip_clarify(first), origin)

    print("[3] history 字段统一 / 去重")
    hist = [
        {"role": "user", "count": "旧消息"},
        {"role": "user", "content": first},
        {"role": "assistant", "content": "请选择"},
        {"role": "assistant", "content": "请选择"},
        {"role": "user", "content": "空面图层"},
    ]
    cleaned = clean_history(hist, limit=10)
    check("旧 count 兼容", cleaned[0]["content"], "旧消息")
    check("内容字段统一", all("content" in h for h in cleaned), True)
    check("去掉嵌套", all("对刚才的问题" not in h["content"] for h in cleaned), True)
    check("连续重复折叠", sum(1 for h in cleaned if h["content"] == "请选择"), 1)

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
