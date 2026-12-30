"""自动工作模式路由。

用户不需要先选「工作流 / 长规划 / 循环推理」：输入一句话后，先按任务
的**阶段数、动作数、明确程度**判断复杂度，再交给对应智能体。

- ``workflow``：边界清楚、一次规划能做完（单个算子、短指令、问答）；
- ``long_plan``：多阶段/批量/报告/明确目标，需要先拆里程碑再逐段做；
- ``loop``：开放探索、数据体检、需要边看工具结果边调整的任务。

这是离线启发式，不额外发一次模型请求；理由会随结果返回，管理页/聊天里
可以看到「为什么选了这个模式」。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MODES = ("workflow", "long_plan", "loop")

_LONG_TERMS = (
    "全流程", "整体方案", "项目规划", "长规划", "里程碑", "分阶段", "分步骤",
    "批量", "批处理", "多个", "每个", "分别", "逐区", "逐镇", "逐街道",
    "对比", "汇总", "报告", "方案", "自动化", "迭代", "优化方案", "可研",
    "先", "然后", "接着", "再", "最后", "之后", "随后",
)
_LOOP_TERMS = (
    "看看", "看一下", "分析一下", "为什么", "怎么回事", "排查", "检查",
    "探索", "试试", "试一下", "调试", "异常", "有没有问题", "是否有问题",
    "边做边", "根据结果", "自动判断", "不确定", "不知道", "怎么处理",
    "找出", "定位问题", "体检", "评估一下",
)
_ACTION_TERMS = (
    "缓冲", "裁剪", "相交", "融合", "联合", "擦除", "统计", "汇总", "分组",
    "最近邻", "泰森", "凸包", "质心", "简化", "修复", "拆分", "字段", "筛选",
    "排序", "投影", "转换", "导出", "生成", "新建", "创建", "删除", "合并",
    "叠加", "距离", "面积", "长度", "栅格", "重采样", "计算", "对比",
)
_SEQ_RE = re.compile(r"(先|首先|然后|接着|再|最后|之后|随后|第一步|第二步|第三步)")
_CONTINUE_RE = re.compile(
    r"^(继续|接着|然后|再|基于|按刚才|就按|还是|上述|刚才|我的意思|我说的是|就是)")


@dataclass(frozen=True)
class ModeDecision:
    mode: str
    reason: str
    complexity: int = 0
    source: str = "auto"

    def to_dict(self) -> dict:
        return {"mode": self.mode, "reason": self.reason,
                "complexity": self.complexity, "source": self.source}


def _hits(text: str, terms: tuple[str, ...]) -> int:
    return sum(1 for term in terms if term in text)


def choose_mode(text: str, *, last_mode: str | None = None,
                clarify: bool = False) -> ModeDecision:
    """按任务复杂度选模式；不调用模型，结果可解释。"""
    raw = " ".join(str(text or "").split())
    if not raw:
        return ModeDecision("workflow", "空任务，按工作流处理", 0)
    if clarify:
        mode = last_mode if last_mode in MODES else "workflow"
        return ModeDecision(mode, "这是对上一轮澄清的回答，延续当前模式", 1,
                            "clarify")
    if last_mode in MODES and len(raw) <= 36 and _CONTINUE_RE.search(raw):
        return ModeDecision(last_mode, "短句承接上一轮任务，延续当前模式", 1,
                            "continue")

    seq = len(_SEQ_RE.findall(raw))
    actions = _hits(raw, _ACTION_TERMS)
    long_hits = _hits(raw, _LONG_TERMS)
    loop_hits = _hits(raw, _LOOP_TERMS)
    length = len(raw)
    complexity = min(3, actions // 2) + min(3, long_hits) + \
        min(2, seq) + (1 if length >= 80 else 0)

    # 很短、又没有新动作词的补充（“坐标系 4490”“就用面图层”），按上一轮
    # 的实际模式继续，避免一个补充参数把长规划/循环推理打回工作流。
    if (last_mode in MODES and length <= 24 and actions == 0
            and long_hits == 0 and loop_hits == 0):
        return ModeDecision(last_mode, "补充上一轮任务的细节，延续当前模式", 1,
                            "continue")

    # 明确的多阶段/批量目标：先拆里程碑，避免一次规划把中间产物挤爆。
    if long_hits >= 3 or seq >= 3 or (seq >= 2 and actions >= 2):
        return ModeDecision("long_plan", "任务包含多个阶段/批量目标，先拆里程碑",
                            complexity, "complexity")
    if length >= 120 and (actions >= 2 or long_hits >= 1):
        return ModeDecision("long_plan", "长目标且包含多个动作，适合长规划",
                            complexity, "complexity")
    # 开放式排查/探索：需要拿工具观察结果后再决定下一步。
    if loop_hits >= 1 and (length >= 12 or actions >= 1) and long_hits < 3:
        return ModeDecision("loop", "任务偏探索/排查，需要边看结果边调整",
                            max(1, complexity), "exploration")
    if long_hits >= 2 and actions >= 1:
        return ModeDecision("long_plan", "目标较完整且有多步动作，先做阶段规划",
                            complexity, "complexity")
    if seq >= 2 and actions >= 1:
        return ModeDecision("long_plan", "指令里有连续的先后步骤，按长规划推进",
                            complexity, "complexity")
    return ModeDecision("workflow", "单步或边界清晰，直接生成并执行计划",
                        complexity, "simple")
