"""三种智能体模式的运行时。

workflow  —— 复用成熟的 Planner / run_agent 闭环（规划 → 执行 → 观察 → 修复）。
             它是「一次规划、按序执行」的工作流；后续可把线性计划编译成 DAG，
             但执行语义、确认、撤销登记都保持一致。

long_plan —— 先让模型拆「目标 + 里程碑 + 验收条件」，再逐段调用工作流；
             里程碑失败时允许重规划剩余部分。没有模型时按分句降级。

loop      —— 模型在「思考 → 调工具 → 观察」之间循环，直到给出 final。
             工具来自统一工具层：内置 GIS 算子、系统工具、MCP 工具。

所有模式都输出与 run_agent 兼容的 {reply, steps, lines, layers, ...}，
主窗口不需要知道模式细节。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from ..agent import _emit, _iter_json_objects, run_agent
from ..chat_context import clarify_prompt
from ..config import is_ready
from .models import (AgentProfile, MODE_LABELS, ModelProfile, RunRecord,
                     SecurityPolicy, new_id)
from .security import SecurityManager
from .tools import ToolCatalog, ToolDescriptor

MAX_CONTEXT_CHARS = 5200
MAX_TOOL_PROMPT = 12


def _json_obj(text: str) -> dict | None:
    """从模型输出里取出一个动作对象（tool / final / clarify）。

    不能只试「整段」和「第一个 { 到最后一个 }」：兼容端点会在正文里拼多段
    内容——多个 JSON 对象、``<system_warning>`` 之类的提示、代码围栏。
    贪婪截取会把它们连成一个非法 JSON，于是报「模型没有返回合法 JSON 动作」。
    这里用括号配对逐个解析候选，优先取带 action 的（同分取靠后的，通常是最新
    修正后的那个动作）。
    """
    text = (text or "").strip()
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except Exception:                           # noqa: BLE001
        pass
    best: dict | None = None
    best_score = -1
    for cand in _iter_json_objects(text):
        try:
            data = json.loads(cand)
        except Exception:                       # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        if data.get("action"):
            score = 2
        elif any(k in data for k in ("tool", "reply", "question", "clarify")):
            score = 1
        else:
            score = 0
        if score >= best_score:
            best, best_score = data, score
    if best is not None:
        return best
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            return data if isinstance(data, dict) else None
        except Exception:                       # noqa: BLE001
            return None
    return None



def _error(out: Any) -> str:
    if isinstance(out, dict) and out.get("__error__"):
        return str(out.get("__error__"))
    return ""


def _content(out: Any) -> str:
    if isinstance(out, tuple) and out:
        return str(out[0] or "")
    if isinstance(out, str):
        return out
    return ""


def _finish(out: Any) -> str:
    """取出 finish_reason（stop / length / …）。"""
    if isinstance(out, tuple) and len(out) > 1:
        return str(out[1] or "")
    return ""


#: 模型没给合法 JSON 时贴回去的纠正提示
_JSON_NUDGE = (
    "上一条不是合法的 JSON 动作。现在只输出一个 JSON 对象，"
    '形如 {"action":"tool","tool":"工具名","args":{...},"thought":"为什么"} '
    '或 {"action":"final","reply":"给用户的答复"}；'
    "不要解释、不要 markdown 代码块、不要在 JSON 前后加任何文字。"
)


def _bad_json_error(content: str, finish: str) -> str:
    """把「不是合法 JSON 动作」说清楚：是被截断了，还是模型就写了人话。

    只回一句「没有返回合法 JSON」既定位不了问题，也没法让用户判断要不要重试。
    """
    text = (content or "").strip()
    truncated = str(finish or "").strip().lower() in ("length", "max_tokens")
    if not text:
        if truncated:
            return "模型把 token 预算全花在思考上了，正文是空的（finish=length）"
        return "模型返回了空内容"
    snippet = re.sub(r"\s+", " ", text)[:120]
    tip = "（输出被截断，finish=length）" if truncated else ""
    return f"模型没有返回合法 JSON 动作{tip}：{snippet}"



def _merge_cfg(cfg: dict, profile: ModelProfile | None) -> dict:
    out = dict(cfg or {})
    if profile is None or not profile.enabled:
        return out
    if profile.base_url:
        out["base_url"] = profile.base_url
    if profile.api_key:
        out["api_key"] = profile.api_key
    if profile.model:
        out["model"] = profile.model
    if profile.api_format:
        out["api_format"] = profile.api_format
    out["temperature"] = profile.temperature
    out["max_tokens"] = profile.max_tokens
    return out


def _layer_lines(store) -> str:
    rows = []
    for lay in store.layers.values():
        try:
            meta = lay.meta()
        except Exception:                       # noqa: BLE001
            meta = {}
        kind = "栅格" if getattr(lay, "is_raster", False) else "矢量"
        fields = meta.get("fields") or meta.get("columns") or []
        rows.append(f"- {lay.name}（{lay.id}）：{kind}，{meta.get('count', '?')} 要素，"
                    f"CRS {meta.get('crs') or '未知'}"
                    + (f"，字段：{'、'.join(str(f) for f in list(fields)[:30])}" if fields else ""))
    return "\n".join(rows) or "（空）"


class PlatformAgentRunner:
    def __init__(self, platform):
        self.platform = platform
        self.security = platform.security
        self.tools = platform.tools
        self.knowledge = platform.knowledge
        self.skills = platform.skills

    # ------------------------------------------------------------ 入口
    def run(self, mode: str, text: str, *, store, planner, cfg: dict,
            current: str | None, history: list[dict],
            on_event=None, cancel_token=None, confirm_step=None,
            memory_context: str = "", clarify_context: dict | None = None,
            mention_context: str = "", agent: AgentProfile | None = None,
            mode_reason: str = "", mode_requested: str = "",
            allow_unconfirmed: bool = False) -> dict:
        profile = agent or self.platform.agent_for_mode(mode)
        if profile is None:
            profile = AgentProfile(mode=mode)
        mode = profile.mode if profile.mode in MODE_LABELS else mode
        cfg = _merge_cfg(cfg, self.platform.model_for(profile))
        self._emit(on_event, "mode", {
            "mode": mode, "mode_label": MODE_LABELS.get(mode, mode),
            "mode_reason": mode_reason, "mode_requested": mode_requested or mode,
            "auto": bool(mode_reason) or mode_requested == "auto",
            "agent": profile.name, "agent_id": profile.id,
            "model": cfg.get("model") or "",
        })
        t0 = time.time()
        record = RunRecord(mode=mode, agent_id=profile.id, user=text[:500],
                           labels={"model": str(cfg.get("model") or "")})
        try:
            if mode == "long_plan":
                res = self._run_long_plan(
                    text, store=store, planner=planner, cfg=cfg, current=current,
                    history=history, on_event=on_event, cancel_token=cancel_token,
                    confirm_step=confirm_step, memory_context=memory_context,
                    clarify_context=clarify_context, mention_context=mention_context,
                    profile=profile)
            elif mode == "loop":
                res = self._run_loop(
                    text, store=store, planner=planner, cfg=cfg, current=current,
                    history=history, on_event=on_event, cancel_token=cancel_token,
                    confirm_step=confirm_step, memory_context=memory_context,
                    clarify_context=clarify_context, mention_context=mention_context,
                    profile=profile)
            else:
                res = self._run_workflow(
                    text, store=store, planner=planner, cfg=cfg, current=current,
                    history=history, on_event=on_event, cancel_token=cancel_token,
                    confirm_step=confirm_step, memory_context=memory_context,
                    clarify_context=clarify_context, mention_context=mention_context,
                    profile=profile, allow_unconfirmed=allow_unconfirmed)
            res.setdefault("mode", mode)
            res["mode"] = mode
            res["mode_label"] = MODE_LABELS.get(mode, mode)
            res["agent_id"] = profile.id
            res["agent_name"] = profile.name
            record.status = ("cancelled" if res.get("cancelled")
                             else "failed" if res.get("error") else "succeeded")
            record.reply = str(res.get("reply") or "")[:600]
            record.steps = len(res.get("steps") or [])
            record.error = str(res.get("error") or "")
            return res
        except Exception as e:                  # noqa: BLE001 - 运行记录要留下失败
            record.status = "failed"
            record.error = str(e)[:500]
            raise
        finally:
            record.elapsed_ms = int((time.time() - t0) * 1000)
            try:
                self.platform.store.append_run(record)
            except Exception:                   # noqa: BLE001
                pass
            self.platform.audit({
                "type": "run.finished", "run_id": record.id, "mode": mode,
                "agent_id": profile.id, "status": record.status,
                "steps": record.steps, "elapsed_ms": record.elapsed_ms,
                "user": text[:160],
            })
            self._emit(on_event, "run_finished", {
                "run_id": record.id, "mode": mode, "status": record.status,
                "elapsed_ms": record.elapsed_ms, "steps": record.steps,
            })

    @staticmethod
    def _emit(on_event, kind: str, payload: dict) -> None:
        if on_event is None:
            return
        try:
            on_event(kind, payload)
        except Exception:                       # noqa: BLE001
            pass

    @classmethod
    def _emit_thinking(cls, on_event, planner, *, stage: str = "",
                       mode: str = "", turn: int = 0) -> str:
        """把模型这次的思考过程推给界面（推理模型才有）。

        取不到就什么也不发，界面端不会出现空的「思考过程」卡片。
        """
        text = str(getattr(planner, "last_reasoning", "") or "").strip()
        if text:
            cls._emit(on_event, "thinking", {
                "text": text, "stage": stage, "mode": mode, "turn": turn})
        return text

    # ------------------------------------------------------------ 工作流
    def _step_guard(self, profile, confirm_step, allow_unconfirmed: bool = False):
        """工作流执行前的平台安全闸门，不弹窗。

        循环推理在 ``_run_loop`` 里自己做完整授权；工作流走成熟 ``run_agent``，
        这里把同一套工具启用、`tool_ids`、安全策略和写入路径检查套到每一步。
        ``ask`` 只有在有确认通道时才放行；如果用户在设置里明确关闭了逐步确认，
        调用方会传 ``allow_unconfirmed``，此时不再把整条工作流按拒绝处理。
        """
        def guard(info: dict) -> tuple[str, str]:
            name = str((info or {}).get("tool") or "")
            args = dict((info or {}).get("args") or {})
            descriptor = self.tools.find(name, profile)
            if descriptor is None:
                return ("error", f"工具「{name}」未启用，或不在当前智能体的授权范围。")
            policy, reason = self.security.authorize(profile, name, args)
            if policy == "deny":
                return ("error", f"安全策略拒绝「{name}」：{reason}")
            if (policy == "ask" and confirm_step is None
                    and not descriptor.read_only and not allow_unconfirmed):
                return ("error", f"「{name}」需要人工确认，但当前没有确认通道，"
                                 "已按拒绝处理。可在 Agent 设置里开启逐步确认。")
            if not descriptor.read_only:
                for key in ("path", "out", "output", "dst", "destination",
                            "output_path", "file"):
                    value = args.get(key)
                    if value and not self.security.path_allowed(str(value)):
                        return ("error", f"写入路径不在白名单：{value}")
            return ("run", "")

        return guard

    def _run_workflow(self, text: str, *, store, planner, cfg, current, history,
                      on_event, cancel_token, confirm_step, memory_context,
                      clarify_context, mention_context, profile,
                      allow_unconfirmed: bool = False) -> dict:
        # 工作流走成熟的 Planner；把平台的分层技能/知识追加到记忆上下文，
        # 让旧规划器也能看到业务场景和第三方接入说明（不必改 run_agent 的签名）。
        extra = "\n\n".join(x for x in (
            self.skills.context(text, profile.skill_ids),
            self.knowledge.context(text, limit=2)) if x)
        mem = (memory_context + "\n\n" + extra).strip() if extra else memory_context
        res = run_agent(
            store, planner, text, current, cfg, history,
            use_llm=is_ready(cfg), cancel_token=cancel_token,
            memory_context=mem, clarify_context=clarify_context,
            mention_context=mention_context, on_event=on_event,
            confirm_step=confirm_step,
            guard_step=self._step_guard(profile, confirm_step, allow_unconfirmed))
        if extra and not res.get("steps"):
            res.setdefault("skill_context", extra[:1200])
        res["engine"] = "plan"
        return res

    # ------------------------------------------------------------ 长规划
    def _milestones(self, text: str, *, store, planner, cfg, profile,
                    history, context: str) -> tuple[list[dict], str]:
        if is_ready(cfg):
            prompt = (
                "你是 GIS 项目的长规划器。把用户目标拆成 2~6 个可独立执行的里程碑。\n"
                "每个里程碑必须有明确产出，按依赖排序；不要写具体工具参数，"
                "执行阶段会再生成计划。\n"
                "只输出 JSON，不要 markdown：\n"
                '{"goal":"一句话目标","milestones":[{"title":"短标题",'
                '"objective":"这一步要完成什么，给执行智能体看",'
                '"done_when":"可检查的完成条件"}],"reply":"给用户的一句规划说明"}\n\n'
                f"当前图层：\n{_layer_lines(store)}\n\n"
                f"领域上下文：\n{context[:MAX_CONTEXT_CHARS]}\n\n"
                f"最近对话：{json.dumps(history[-4:], ensure_ascii=False)[:1200]}"
            )
            out = planner._call_llm(
                cfg, [{"role": "system", "content": "你是严谨的空间分析项目规划器。"},
                      {"role": "user", "content": prompt + "\n\n用户目标：" + text}],
                json_mode=True, max_tokens=1200, timeout=60, attempts=2)
            err = _error(out)
            data = _json_obj(_content(out))
            if data and isinstance(data.get("milestones"), list):
                items = []
                for raw in data["milestones"][:6]:
                    if not isinstance(raw, dict):
                        continue
                    title = str(raw.get("title") or "").strip()
                    objective = str(raw.get("objective") or title).strip()
                    if not objective:
                        continue
                    items.append({"title": title or objective[:24],
                                  "objective": objective,
                                  "done_when": str(raw.get("done_when") or "").strip(),
                                  "status": "pending"})
                if items:
                    return items, str(data.get("reply") or "")
            if err:
                # 模型失败时保留错误说明，最终 reply 里如实告诉用户
                return self._offline_milestones(text), f"长规划模型不可用（{err}），已按分句降级。"
        return self._offline_milestones(text), ""

    @staticmethod
    def _offline_milestones(text: str) -> list[dict]:
        pieces = [p.strip(" ，。；;,.、\n\t") for p in
                  re.split(r"[。；;\n]+|(?:然后|接着|再|最后|并且|同时)", text)
                  if p and p.strip(" ，。；;,.、\n\t")]
        pieces = [p for p in pieces if len(p) >= 4][:5]
        if not pieces:
            pieces = [text.strip()[:80]]
        return [{"title": f"第 {i + 1} 步：{p[:18]}", "objective": p,
                 "done_when": "产出可检查的图层或结论", "status": "pending"}
                for i, p in enumerate(pieces)]

    def _replan(self, text: str, *, remaining, failed, error, store, planner, cfg,
                context: str) -> list[dict]:
        if not is_ready(cfg):
            return []
        prompt = (
            "长规划执行中某个里程碑失败。请只重规划「剩余工作」，不要重复已完成的。\n"
            "输出 JSON：{\"milestones\":[{\"title\":\"\",\"objective\":\"\","
            "\"done_when\":\"\"}],\"note\":\"为什么这样调整\"}\n\n"
            f"总目标：{text}\n失败里程碑：{json.dumps(failed, ensure_ascii=False)}\n"
            f"错误：{error}\n已完成：{json.dumps(remaining, ensure_ascii=False)[:800]}\n"
            f"当前图层：\n{_layer_lines(store)}\n领域上下文：\n{context[:2000]}"
        )
        out = planner._call_llm(
            cfg, [{"role": "system", "content": "你是空间分析项目重规划器。"},
                  {"role": "user", "content": prompt}],
            json_mode=True, max_tokens=900, timeout=45, attempts=1)
        data = _json_obj(_content(out))
        items = []
        for raw in (data or {}).get("milestones") or []:
            if not isinstance(raw, dict):
                continue
            obj = str(raw.get("objective") or "").strip()
            if not obj:
                continue
            items.append({"title": str(raw.get("title") or obj[:24]),
                          "objective": obj,
                          "done_when": str(raw.get("done_when") or ""),
                          "status": "pending"})
        return items[:4]

    def _run_long_plan(self, text: str, *, store, planner, cfg, current, history,
                       on_event, cancel_token, confirm_step, memory_context,
                       clarify_context, mention_context, profile) -> dict:
        plan_text = text
        if clarify_context:
            answer = (clarify_context.get("answer")
                      or clarify_context.get("answered") or "")
            origin = str(clarify_context.get("origin") or "")
            question = str(clarify_context.get("question") or "")
            if origin and answer:
                plan_text = clarify_prompt(origin, question, answer)
        context = "\n\n".join(x for x in (
            self.skills.context(text, profile.skill_ids),
            self.knowledge.context(text, limit=2)) if x)
        milestones, plan_note = self._milestones(
            plan_text, store=store, planner=planner, cfg=cfg, profile=profile,
            history=history, context=context)
        self._emit_thinking(on_event, planner, stage="milestones", mode="long_plan")
        self._emit(on_event, "milestones", {"milestones": milestones,
                                            "note": plan_note})
        self._emit(on_event, "plan", {"plan": [
            {"tool": "milestone", "label": m["title"], "detail": m["objective"]}
            for m in milestones], "source": "llm" if is_ready(cfg) else "rule",
            "mode": "long_plan"})

        all_steps: list[dict] = []
        all_lines: list[str] = []
        all_layers: list[dict] = []
        replans = 1
        idx = 0
        while idx < len(milestones):
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            ms = milestones[idx]
            ms["status"] = "running"
            self._emit(on_event, "milestone", {
                "index": idx, "total": len(milestones), "title": ms["title"],
                "objective": ms["objective"], "status": "running"})
            def sub_event(kind: str, payload: dict) -> None:
                # 里程碑计划卡只认里程碑事件；子运行的 plan/step index 不能覆盖它。
                if kind == "plan":
                    return
                if kind == "step" and isinstance(payload, dict):
                    payload = {**payload, "milestone": ms["title"]}
                self._emit(on_event, kind, payload)

            try:
                sub_memory = (memory_context + "\n\n" + context).strip() if context else memory_context
                sub = run_agent(
                    store, planner, ms["objective"], current, cfg, history,
                    use_llm=is_ready(cfg), cancel_token=cancel_token,
                    memory_context=sub_memory, clarify_context=clarify_context,
                    mention_context=mention_context, on_event=sub_event,
                    confirm_step=confirm_step)
            except Exception as e:              # noqa: BLE001
                sub = {"reply": "", "steps": [], "lines": [f"里程碑失败：{e}"],
                       "error": str(e)}
            if sub.get("cancelled"):
                sub["milestones"] = milestones
                sub["mode"] = "long_plan"
                return sub
            if sub.get("clarify"):
                # 需要用户回答时立刻交还问题，不要带着猜测继续跑
                sub["milestones"] = milestones
                sub["mode"] = "long_plan"
                return sub
            steps = sub.get("steps") or []
            for step in steps:
                step = dict(step)
                step["milestone"] = ms["title"]
                all_steps.append(step)
            all_lines.extend(str(x) for x in (sub.get("lines") or []))
            all_layers.extend(sub.get("layers") or [])
            err = sub.get("error") or next(
                (s.get("message") for s in steps if s.get("status") == "error"), "")
            if err and replans > 0 and is_ready(cfg):
                replans -= 1
                extra = self._replan(
                    text, remaining=[m for m in milestones[idx + 1:]],
                    failed=ms, error=str(err), store=store, planner=planner,
                    cfg=cfg, context=context)
                if extra:
                    ms["status"] = "replanned"
                    milestones = milestones[:idx + 1] + extra
                    self._emit(on_event, "replanned", {
                        "after": idx, "milestones": milestones,
                        "note": "里程碑失败，已重规划剩余工作。"})
                    idx += 1
                    continue
            ms["status"] = "done" if not err else "failed"
            ms["error"] = str(err or "")
            self._emit(on_event, "milestone", {
                "index": idx, "total": len(milestones), "title": ms["title"],
                "status": ms["status"], "error": str(err or ""),
                "steps": len(steps)})
            current = _last_layer_id(steps) or current
            idx += 1

        done = sum(1 for m in milestones if m.get("status") == "done")
        head = (plan_note + "\n" if plan_note else "") + \
            f"长规划完成 {done}/{len(milestones)} 个里程碑。"
        body = "\n".join(
            f"{i + 1}. [{'完成' if m.get('status') == 'done' else m.get('status', '待执行')}] "
            f"{m['title']}" + (f"：{m.get('error')}" if m.get("error") else "")
            for i, m in enumerate(milestones))
        lines = "\n".join(all_lines[-40:])
        reply = head + "\n" + body + (("\n\n" + lines) if lines else "")
        return {"reply": reply, "steps": all_steps, "lines": all_lines,
                "layers": all_layers or [l.meta() for l in store.layers.values()],
                "milestones": milestones, "planner": "platform",
                "note": plan_note, "source": "llm" if is_ready(cfg) else "rule"}

    # ------------------------------------------------------------ 循环推理
    def _loop_system(self, text: str, *, store, profile, context: str) -> str:
        tools = self.tools.for_agent(profile)[:MAX_TOOL_PROMPT * 3]
        tool_rows = [t.to_prompt() for t in tools]
        return (
            "你是空间分析循环推理智能体。你每一轮只能输出一个 JSON 对象，不要 markdown。\n"
            "可选动作：\n"
            '{"action":"tool","tool":"工具名","args":{...},"thought":"为什么这样做"}\n'
            '{"action":"final","reply":"给用户的最终答复"}\n'
            '{"action":"clarify","question":"需要用户确认的问题","options":["选项A","选项B"]}\n'
            "规则：\n"
            "1. 先确认图层和字段，再算；字段名不确定时用 sys.layer_describe。\n"
            "2. 一次只调一个工具，拿到观察后再决定下一步。\n"
            "3. 不要编造工具结果；失败就换参数或说明原因。\n"
            "4. 需要业务口径/平台规范时用 sys.knowledge_search。\n"
            f"5. 最多 {profile.max_steps} 步。\n\n"
            f"当前图层：\n{_layer_lines(store)}\n\n"
            f"领域上下文：\n{context[:MAX_CONTEXT_CHARS]}\n\n"
            f"可用工具（{len(tool_rows)} 个）：\n"
            + json.dumps(tool_rows, ensure_ascii=False)[:24000]
        )

    def _run_loop(self, text: str, *, store, planner, cfg, current, history,
                  on_event, cancel_token, confirm_step, memory_context,
                  clarify_context, mention_context, profile) -> dict:
        if not is_ready(cfg):
            res = run_agent(
                store, planner, text, current, cfg, history, use_llm=False,
                cancel_token=cancel_token, memory_context=memory_context,
                clarify_context=clarify_context, mention_context=mention_context,
                on_event=on_event, confirm_step=confirm_step)
            res["note"] = (res.get("note") or "") + \
                "\n没有配置大模型，循环推理已回退为规则工作流；接上模型后可逐步探索。"
            res["loop_fallback"] = True
            return res

        context = "\n\n".join(x for x in (
            self.skills.context(text, profile.skill_ids),
            self.knowledge.context(text, limit=2)) if x)
        system = self._loop_system(text, store=store, profile=profile, context=context)
        if clarify_context:
            answer = (clarify_context.get("answer")
                      or clarify_context.get("answered") or "")
            system += (
                "\n\n用户刚才已回答了一个澄清问题，不要再重复问：\n"
                f"最初需求：{clarify_context.get('origin') or ''}\n"
                f"刚才的问题：{clarify_context.get('question') or ''}\n"
                f"用户的回答：{answer}\n")
        messages: list[dict] = [{"role": "system", "content": system},
                                {"role": "user", "content": text}]
        steps: list[dict] = []
        lines: list[str] = []
        layers: list[dict] = []
        state: dict = {"last_id": current}
        max_steps = max(1, min(profile.max_steps,
                              self.platform.store.security().max_steps or profile.max_steps))
        llm_error = ""
        for turn in range(max_steps):
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            content, action = "", None
            # 第一次 + 不合法时纠正一次：模型偶尔先写一段人话，或者推理模型
            # 把 max_tokens 全花在思考上导致正文为空——直接终止整轮太浪费，
            # 把原话贴回去要求「只输出一个 JSON 对象」通常就能接上。
            for attempt in range(2):
                out = planner._call_llm(cfg, messages, json_mode=True,
                                        max_tokens=1200 * (attempt + 1),
                                        timeout=60, attempts=1)
                err = _error(out)
                if err:
                    llm_error = err
                    break
                content = _content(out)
                action = _json_obj(content)
                if action is not None:
                    break
                llm_error = _bad_json_error(content, _finish(out))
                if attempt == 0:
                    if content.strip():
                        messages.append({"role": "assistant",
                                         "content": content[:1200]})
                    messages.append({"role": "user", "content": _JSON_NUDGE})
            if action is None:
                if not llm_error:
                    llm_error = "模型没有返回合法 JSON 动作"
                break

            # 模型这一轮的思考过程（推理模型的 reasoning_content）先给界面看，
            # 再执行动作；这样用户能看到「为什么调这个工具」的来龙去脉。
            self._emit_thinking(on_event, planner, stage="loop", mode="loop",
                                turn=turn + 1)
            kind = str(action.get("action") or "").strip().lower()
            if kind == "clarify":
                q = str(action.get("question") or "").strip()
                opts = [str(x) for x in (action.get("options") or []) if str(x).strip()]
                if q:
                    return {"reply": "", "steps": steps, "lines": lines,
                            "clarify": {"question": q, "options": opts[:6]},
                            "planner": "platform", "source": "llm",
                            "layers": layers or [l.meta() for l in store.layers.values()]}
            if kind == "final":
                reply = str(action.get("reply") or "").strip()
                if not reply:
                    reply = "已完成本轮工具调用。"
                return {"reply": reply, "steps": steps, "lines": lines,
                        "layers": layers or [l.meta() for l in store.layers.values()],
                        "planner": "platform", "source": "llm",
                        "loop_turns": turn + 1, "note": ""}
            tool_name = str(action.get("tool") or "").strip()
            args = action.get("args") if isinstance(action.get("args"), dict) else {}
            thought = str(action.get("thought") or "").strip()
            if thought:
                self._emit(on_event, "thought", {"turn": turn + 1, "text": thought[:500]})
            if not tool_name:
                llm_error = "模型动作里没有 tool"
                break
            tool = self.tools.find(tool_name, profile)
            if tool is None:
                observation = f"未知工具「{tool_name}」；可用工具见系统说明。"
                lines.append(observation)
                messages.append({"role": "assistant", "content": content[:1200]})
                messages.append({"role": "user", "content": "观察：" + observation})
                continue
            policy, reason = self.security.authorize(profile, tool.name, args)
            if policy != "deny" and not tool.read_only:
                for key in ("path", "out", "output", "dst", "destination",
                            "output_path", "file"):
                    value = args.get(key)
                    if value and not self.security.path_allowed(str(value)):
                        policy, reason = "deny", f"写入路径不在白名单：{value}"
                        break
            if policy == "deny":
                observation = f"安全策略拒绝调用「{tool.title}」（{reason}）。"
                lines.append(observation)
                self._emit(on_event, "tool", {"name": tool.name, "title": tool.title,
                                              "status": "denied", "message": observation})
                messages.append({"role": "assistant", "content": content[:1200]})
                messages.append({"role": "user", "content": "观察：" + observation})
                continue
            if policy == "ask":
                decision = self._confirm(confirm_step, tool, args, reason)
                if decision == "cancel":
                    return {"reply": "已取消本轮工具调用。", "steps": steps,
                            "lines": lines, "cancelled": True,
                            "planner": "platform", "source": "llm",
                            "layers": layers or [l.meta() for l in store.layers.values()]}
                if decision == "skip":
                    observation = f"用户跳过了「{tool.title}」。"
                    lines.append(observation)
                    messages.append({"role": "assistant", "content": content[:1200]})
                    messages.append({"role": "user", "content": "观察：" + observation})
                    continue
            self._emit(on_event, "tool", {"name": tool.name, "title": tool.title,
                                          "status": "running", "args": args,
                                          "turn": turn + 1})
            self.platform.audit({"type": "tool.call", "tool": tool.name,
                                 "agent_id": profile.id, "args": args,
                                 "policy": policy, "reason": reason})
            observed = self.tools.execute(
                tool.name, args, store=store, state=state,
                knowledge=self.knowledge)
            if isinstance(observed.get("state"), dict):
                state = observed["state"]
            for step in observed.get("steps") or []:
                step = dict(step)
                step["turn"] = turn + 1
                steps.append(step)
            layers.extend(observed.get("layers") or [])
            lines.extend(str(x) for x in (observed.get("lines") or []) if x)
            observation = str(observed.get("message") or "").strip()
            self._emit(on_event, "tool", {
                "name": tool.name, "title": tool.title,
                "status": "ok" if observed.get("ok") else "error",
                "message": observation[:600], "turn": turn + 1})
            self.platform.audit({"type": "tool.result", "tool": tool.name,
                                 "ok": bool(observed.get("ok")),
                                 "message": observation[:300]})
            messages.append({"role": "assistant", "content": content[:1200]})
            messages.append({"role": "user", "content":
                             "观察：" + (observation[:2500] or "（无输出）")})
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
        # 没得到 final：给出已完成的部分，而不是假装成功
        if llm_error:
            # 有明确原因就直说原因（是调用失败、还是模型没按格式回），
            # 别再笼统地说「达到步数上限」，否则用户不知道该不该重试。
            summary = f"循环推理被中断（第 {len(steps) + 1} 步之前）。\n原因：{llm_error}"
        else:
            summary = "循环推理达到步数上限，模型没有给出最终答复。"
        if lines:
            summary += "\n\n已完成：\n" + "\n".join(lines[-8:])
        return {"reply": summary, "steps": steps, "lines": lines,
                "layers": layers or [l.meta() for l in store.layers.values()],
                "planner": "platform", "source": "llm", "note": llm_error,
                "loop_turns": max_steps}

    @staticmethod
    def _confirm(confirm_step, tool: ToolDescriptor, args: dict,
                 reason: str) -> str:
        if confirm_step is None:
            # 没有确认通道：写操作询问型策略按拒绝处理，避免静默放行
            return "skip"
        info = {"index": 0, "local_index": 0, "total": 1, "tool": tool.name,
                "label": tool.title, "detail": f"循环推理请求调用工具（{reason}）",
                "args": dict(args or {}),
                "step": {"tool": tool.name, "args": dict(args or {})},
                "previous": []}
        try:
            decision = confirm_step(info)
        except Exception:                       # noqa: BLE001
            return "skip"
        action = str(decision[0]) if isinstance(decision, (tuple, list)) and decision else str(decision)
        return action if action in ("run", "skip", "cancel") else "skip"


def _last_layer_id(steps: list[dict]) -> str | None:
    for step in reversed(steps or []):
        layer = step.get("layer")
        if isinstance(layer, dict) and layer.get("id"):
            return str(layer["id"])
    return None
