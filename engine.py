# -*- coding: utf-8 -*-
"""执行层：把「到点了」变成「智能体真的干了一件事」。

三种执行方式，按可用性自动降级：

1. ``main_agent``：复用 AstrBot 主智能体（人格 / 技能 / 工具 / 对话记忆全都在），
   用一个合成事件唤醒它 —— 效果和内置 cron 的 active_agent 任务一致。
2. ``tool_loop_agent``：直接让模型跑工具循环（带已启用工具）。
3. ``llm_generate``：纯一次性生成，没有任何工具，最稳。

无论哪条路径，最终都会把结果文本通过 ``context.send_message`` 推到目标任务会话。
"""

from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from datetime import datetime
from typing import Any

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.platform import (
    AstrBotMessage,
    AstrMessageEvent,
    MessageMember,
    PlatformMetadata,
)
from astrbot.core.message.components import Plain
from astrbot.core.platform.message_session import MessageSession

from . import core

try:  # 4.x 都有；缺了就用不到工具/人格，但不影响跑
    from astrbot.core.agent.tool import ToolSet  # type: ignore
except Exception:  # pragma: no cover
    ToolSet = None  # type: ignore


class TaskEvent(AstrMessageEvent):
    """合成事件：让工具、发送链、平台信息都「像真的」一样可用。"""

    def __init__(
        self,
        *,
        context,
        session: MessageSession,
        message: str,
        sender_id: str = "scheduler",
        sender_name: str = "随机定时任务",
        extras: dict[str, Any] | None = None,
        is_admin: bool = True,
    ) -> None:
        meta = PlatformMetadata(
            name=session.platform_name,
            description="random scheduler",
            id=session.platform_name,
        )
        msg_obj = AstrBotMessage()
        msg_obj.type = session.message_type
        msg_obj.self_id = sender_id
        msg_obj.session_id = session.session_id
        msg_obj.message_id = uuid.uuid4().hex
        msg_obj.sender = MessageMember(user_id=session.session_id, nickname=sender_name)
        msg_obj.message = [Plain(message)]
        msg_obj.message_str = message
        msg_obj.raw_message = message
        msg_obj.timestamp = int(time.time())
        super().__init__(message, msg_obj, meta, session.session_id)
        self.session = session
        self.context_obj = context
        self.is_at_or_wake_command = True
        self.is_wake = True
        self.call_llm = True
        self.role = "admin" if is_admin else "member"
        if extras:
            self._extras.update(extras)

    async def send(self, message: MessageChain) -> None:  # noqa: D102
        if message is None:
            return
        await self.context_obj.send_message(self.session, message)
        await super().send(message)

    async def send_streaming(self, generator, use_fallback: bool = False) -> None:  # noqa: D102
        async for chain in generator:
            await self.send(chain)


def make_session(umo: str) -> MessageSession | None:
    try:
        return MessageSession.from_str(umo)
    except Exception:
        return None


def make_event(context, umo: str, prompt: str,
               extras: dict | None = None) -> TaskEvent | None:
    session = make_session(umo)
    if session is None:
        return None
    return TaskEvent(context=context, session=session, message=prompt, extras=extras)


# --------------------------------------------------------------------------- #
# 执行器
# --------------------------------------------------------------------------- #
class TaskExecutor:
    def __init__(self, plugin) -> None:
        self.plugin = plugin
        self.context = plugin.context

    async def run(self, task: dict, prompt: str, reason: str = "schedule") -> dict:
        """执行一次任务，返回 {ok, text, mode, error, elapsed, prompt}。"""
        started = time.time()
        umo = task.get("umo") or self.plugin.default_umo
        record: dict = {
            "at": started,
            "ok": False,
            "mode": "",
            "text": "",
            "error": "",
            "prompt": prompt,
            "reason": reason,
            "elapsed": 0.0,
        }
        if not umo:
            record["error"] = "任务没有绑定会话（umo 为空）"
            return record

        event = make_event(
            self.context,
            umo,
            prompt,
            extras={"random_scheduler": {"task_id": task.get("id"), "reason": reason}},
        )
        if event is None:
            record["error"] = f"无法解析会话 {umo!r}（应为 platform:type:session）"
            return record

        text, mode, error = "", "", ""
        try:
            text, mode = await self._dispatch(task, event, prompt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "随机定时任务 %s 执行失败：%s", task.get("id"), error, exc_info=True
            )

        text = (text or "").strip()
        if text and task.get("send_message", True) and not getattr(event, "_has_send_oper", False):
            prefix = task.get("prefix") or ""
            try:
                await self.context.send_message(umo, MessageChain([Plain(f"{prefix}{text}")]))
            except Exception as exc:  # noqa: BLE001
                error = error or f"发送失败：{type(exc).__name__}: {exc}"
                logger.warning("随机定时任务 %s 发送失败：%s", task.get("id"), exc)
        if not text and not error:
            error = "智能体没有返回任何内容"

        record.update(
            ok=bool(text) and not error,
            mode=mode,
            text=text,
            error=error,
            elapsed=round(time.time() - started, 2),
        )
        return record

    # ---------------------------------------------------------------- 分流
    async def _dispatch(self, task: dict, event: TaskEvent, prompt: str) -> tuple[str, str]:
        errors: list[str] = []
        for name, fn in self._candidates(task):
            try:
                text = await fn(task, event, prompt)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
                logger.info("随机定时任务降级（%s 失败）：%s", name, exc)
                continue
            if text and text.strip():
                return text.strip(), name
            errors.append(f"{name}: 空回复")
        raise RuntimeError("；".join(errors) or "没有可用的执行方式")

    def _candidates(self, task: dict):
        out = []
        if task.get("use_agent_loop"):
            out.append(("main_agent", self._run_main_agent))
            out.append(("tool_loop_agent", self._run_tool_loop))
        else:
            out.append(("llm_generate", self._run_llm))
            out.append(("tool_loop_agent", self._run_tool_loop))
        out.append(("llm_generate", self._run_llm))
        seen, uniq = set(), []
        for name, fn in out:
            if name in seen:
                continue
            seen.add(name)
            uniq.append((name, fn))
        return uniq

    # ---------------------------------------------------------------- 公共
    async def _provider_id(self, task: dict, umo: str) -> str:
        pid = task.get("provider_id") or ""
        if pid:
            return pid
        return await self.context.get_current_chat_provider_id(umo)

    async def _persona_prompt(self, task: dict) -> str:
        pid = task.get("persona_id") or ""
        if not pid:
            return ""
        mgr = getattr(self.context, "persona_manager", None)
        if mgr is None:
            return ""
        try:
            persona = mgr.get_persona_v3_by_id(pid)
            if isinstance(persona, dict) and persona.get("prompt"):
                return str(persona["prompt"])
        except Exception:
            pass
        try:
            persona = await mgr.get_persona(pid)
            return str(getattr(persona, "system_prompt", "") or "")
        except Exception:
            return ""

    def _system_prompt(self, task: dict, persona_prompt: str) -> str:
        parts = []
        base = (task.get("system_prompt") or "").strip()
        if base:
            parts.append(base)
        if persona_prompt:
            parts.append(f"# 人格设定\n{persona_prompt}")
        parts.append(
            "你正在执行一条到点触发的定时任务，不是普通聊天。"
            "直接完成任务并给出结果，不要寒暄、不要反问，除非确实缺少必要信息。"
        )
        return "\n\n".join(parts)

    # ---------------------------------------------------------------- 三种实现
    async def _run_llm(self, task: dict, event: TaskEvent, prompt: str) -> str:
        umo = event.unified_msg_origin
        prov_id = await self._provider_id(task, umo)
        persona_prompt = await self._persona_prompt(task)
        resp = await self.context.llm_generate(
            chat_provider_id=prov_id,
            prompt=prompt,
            system_prompt=self._system_prompt(task, persona_prompt),
        )
        return getattr(resp, "completion_text", "") or ""

    async def _run_tool_loop(self, task: dict, event: TaskEvent, prompt: str) -> str:
        if ToolSet is None:
            raise RuntimeError("当前 AstrBot 版本没有 ToolSet，跳过工具循环")
        umo = event.unified_msg_origin
        prov_id = await self._provider_id(task, umo)
        persona_prompt = await self._persona_prompt(task)
        tools = None
        try:
            full = self.context.get_llm_tool_manager().get_full_tool_set()
            active = [t for t in list(full) if getattr(t, "active", True)]
            tools = ToolSet(active)
        except Exception:
            tools = None
        resp = await self.context.tool_loop_agent(
            event=event,
            chat_provider_id=prov_id,
            prompt=prompt,
            system_prompt=self._system_prompt(task, persona_prompt),
            tools=tools,
            max_steps=12,
            tool_call_timeout=90,
        )
        return getattr(resp, "completion_text", "") or ""

    async def _run_main_agent(self, task: dict, event: TaskEvent, prompt: str) -> str:
        """复用主智能体：人格、技能、工具、对话历史全部按正常聊天来。"""
        from astrbot.core.astr_main_agent import (
            MainAgentBuildConfig,
            _get_session_conv,
            build_main_agent,
        )
        from astrbot.core.astr_main_agent_resources import (
            PROACTIVE_AGENT_CRON_WOKE_SYSTEM_PROMPT,
        )
        from astrbot.core.provider.entities import ProviderRequest
        from astrbot.core.tools.message_tools import SendMessageToUserTool
        from astrbot.core.utils.history_saver import persist_agent_history

        umo = event.unified_msg_origin
        cfg = self.context.get_config(umo=umo) or {}
        provider_settings = cfg.get("provider_settings", {}) or {}
        config = MainAgentBuildConfig(
            tool_call_timeout=provider_settings.get("tool_call_timeout", 120),
            llm_safety_mode=False,
            streaming_response=False,
            provider_settings=provider_settings,
            computer_use_runtime=cfg.get("computer_use_runtime", "local"),
        )
        note = {
            "id": task.get("id"),
            "name": task.get("name"),
            "type": "random_scheduler",
            "description": task.get("prompt") or "",
            "note": prompt,
            "run_started_at": datetime.now().isoformat(timespec="seconds"),
            "session": umo,
            "schedule": core.describe_task(task, self.plugin.tz),
        }
        req = ProviderRequest()
        req.prompt = prompt
        conv = await _get_session_conv(event=event, plugin_context=self.context)
        req.conversation = conv
        try:
            req.contexts = json.loads(conv.history or "[]")
        except Exception:
            req.contexts = []
        if task.get("system_prompt"):
            req.system_prompt += f"\n{task['system_prompt']}\n"
        req.system_prompt += PROACTIVE_AGENT_CRON_WOKE_SYSTEM_PROMPT.format(
            cron_job=json.dumps(note, ensure_ascii=False)
        )
        if req.func_tool is None and ToolSet is not None:
            req.func_tool = ToolSet()
        try:
            req.func_tool.add_tool(
                self.context.get_llm_tool_manager().get_builtin_tool(SendMessageToUserTool)
            )
        except Exception:
            pass

        built = await build_main_agent(
            event=event,
            plugin_context=self.context,
            config=config,
            req=req,
        )
        if built is None:
            raise RuntimeError("主智能体构建失败（可能没有可用模型）")
        runner = built.agent_runner
        async for _ in runner.step_until_done(24):
            pass
        llm_resp = runner.get_final_llm_resp()
        text = getattr(llm_resp, "completion_text", "") if llm_resp else ""
        try:
            await persist_agent_history(
                self.context.conversation_manager,
                event=event,
                req=req,
                summary_note=f"[随机定时任务 {task.get('name')}] {text}",
            )
        except Exception:
            pass
        return text or ""


# --------------------------------------------------------------------------- #
# 调度循环
# --------------------------------------------------------------------------- #
class SchedulerRuntime:
    """单协程调度器：算最近触发点 → 到点并发执行 → 执行完立刻重排。"""

    def __init__(self, plugin) -> None:
        self.plugin = plugin
        self.store = plugin.store
        self.executor = TaskExecutor(plugin)
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._running = False
        self._inflight: dict[str, asyncio.Task] = {}
        self._rng = random.Random()

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="random_scheduler_loop")
        logger.info("随机定时任务调度器已启动。")

    async def stop(self) -> None:
        self._running = False
        self._wake.set()
        task, self._task = self._task, None
        for inflight in list(self._inflight.values()):
            inflight.cancel()
        self._inflight.clear()
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        logger.info("随机定时任务调度器已停止。")

    def kick(self) -> None:
        """让调度器立刻重算（增删改任务后调用）。"""
        self._wake.set()

    @property
    def inflight(self) -> dict[str, asyncio.Task]:
        return self._inflight

    # ---------------------------------------------------------------- 主循环
    async def _loop(self) -> None:
        try:
            await asyncio.sleep(3)  # 给 AstrBot 留点启动时间
        except asyncio.CancelledError:
            return
        while self._running:
            try:
                delay = self._tick()
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.error("随机定时任务调度循环异常：%s", exc, exc_info=True)
                delay = 30.0
            self._wake.clear()
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=max(1.0, min(float(delay), 300.0))
                )
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                return

    def _tick(self) -> float:
        """跑一轮：把到点的任务丢出去执行，返回距下一个触发点的秒数。"""
        tz = self.plugin.tz
        now = core.now_ts(tz)
        next_at: float | None = None
        for task in self.plugin.all_tasks():
            tid = task["id"]
            if not task.get("enabled", True):
                continue
            state = self.store.get_state(tid)
            if state.get("paused"):
                continue
            if tid in self._inflight and not self._inflight[tid].done():
                continue
            due = state.get("next_run_at")
            if not due:
                # 已判定「再也排不出时刻」且参数没变，就不要反复重算写盘
                if state.get("exhausted") and state.get("sig") == core.task_signature(task):
                    continue
                self._reschedule(task, state, now)
                state = self.store.get_state(tid)
                due = state.get("next_run_at")
            if not due:
                continue
            if due <= now:
                # 先清空 next_run_at 占位，避免并发重复触发
                self.store.update_state(tid, next_run_at=None)
                self.store.save_state()
                worker = asyncio.create_task(
                    self._execute(task, "schedule"), name=f"rt-run-{tid}"
                )
                self._inflight[tid] = worker
                worker.add_done_callback(lambda _f, _t=tid: self._inflight.pop(_t, None))
                continue
            if next_at is None or due < next_at:
                next_at = due
        if next_at is None:
            return 120.0
        return max(1.0, next_at - core.now_ts(tz))

    async def _execute(self, task: dict, reason: str, prompt: str | None = None) -> dict:
        """执行 + 记录 +（仅调度触发时）重排。"""
        tz = self.plugin.tz
        now = core.now_ts(tz)
        prev_next = self.store.get_state(task["id"]).get("next_run_at")
        text_prompt = (
            prompt if prompt is not None else core.random_prompt(task, now, tz, self._rng)
        )
        logger.info(
            "随机定时任务 [%s] 触发（%s）：%s",
            task.get("name") or task.get("id"),
            reason,
            text_prompt[:80],
        )
        try:
            record = await self.executor.run(task, text_prompt, reason=reason)
        except asyncio.CancelledError:
            if reason == "schedule":
                self.store.update_state(task["id"], next_run_at=core.now_ts(self.plugin.tz) + 60)
                self.store.save_state()
            raise
        except Exception as exc:  # noqa: BLE001
            record = {
                "ok": False,
                "mode": "",
                "text": "",
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed": 0.0,
            }

        state = self.store.get_state(task["id"])
        # 只有调度触发的执行才消耗次数上限；手动执行只留痕，不动配额
        run_count = int(state.get("run_count", 0)) + (1 if reason == "schedule" else 0)
        manual_count = int(state.get("manual_count", 0)) + (0 if reason == "schedule" else 1)
        self.store.update_state(
            task["id"],
            run_count=run_count,
            manual_count=manual_count,
            last_run_at=now,
            last_ok=bool(record.get("ok")),
            last_error=record.get("error") or "",
        )
        self.store.append_run(
            task["id"],
            {
                "at": now,
                "ok": bool(record.get("ok")),
                "mode": record.get("mode"),
                "error": record.get("error"),
                "prompt": text_prompt[:200],
                "text": (record.get("text") or "")[:200],
                "elapsed": record.get("elapsed"),
                "reason": reason,
            },
        )
        if reason == "schedule":
            self.reschedule(task["id"])
        else:
            # 手动执行不改变既定计划；只在原本没有计划时补一个
            if not prev_next and not self.store.get_state(task["id"]).get("next_run_at"):
                self.reschedule(task["id"])
            else:
                self.store.update_state(task["id"], next_run_at=prev_next)
                self.store.save_state()
        return record

    # ---------------------------------------------------------------- 重排
    def _reschedule(self, task: dict, state: dict, now: float) -> None:
        tz = self.plugin.tz
        sig = core.task_signature(task)
        fresh = dict(state)
        if fresh.get("sig") != sig:
            fresh.pop("day_slots", None)
            fresh.pop("day_key", None)
        nxt, patch = core.compute_next_run(task, fresh, now, tz, self._rng)
        fields = {
            "sig": sig,
            "next_run_at": nxt,
            "updated_at": now,
            "exhausted": nxt is None,
        }
        fields.update(patch)
        self.store.update_state(task["id"], **fields)
        self.store.save_state()

    def reschedule(self, task_id: str) -> None:
        task = self.plugin.get_task(task_id)
        if not task:
            return
        state = self.store.get_state(task_id)
        if task.get("mode") == "interval":
            state.pop("day_slots", None)
            state.pop("day_key", None)
        self._reschedule(task, state, core.now_ts(self.plugin.tz))
        self.kick()

    # ---------------------------------------------------------------- 对外
    async def run_task(self, task: dict, reason: str = "manual",
                       prompt: str | None = None) -> dict:
        """手动立刻执行一次（不改变既定计划）。"""
        return await self._execute(task, reason, prompt)
