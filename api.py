# -*- coding: utf-8 -*-
"""可视化管理面板的后端 Web API。

AstrBot 的插件页面通过 ``window.AstrBotPluginPage`` / ``AstrBotPluginView`` bridge
调用这些接口。路由注册时必须以插件名开头，视图端只写相对 endpoint：

    后端注册：/astrbot_plugin_random_scheduler/tasks
    视图调用：bridge.apiGet("tasks")

本次只使用 GET / POST —— bridge 只提供 apiGet 与 apiPost，没有 PUT / DELETE。
因此「改」「删」都走 POST + action 字段，并且 id 一律用 query 或 body 传，
不放进路径片段（任务 ID 里可能含中文，放路径会有编码风险）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

from . import core

PLUGIN_NAME = "astrbot_plugin_random_scheduler"

# 表单提交允许触碰的字段（白名单，防止视图塞进奇怪的东西）
_EDITABLE = {
    "name", "enabled", "umo", "prompt", "prompt_variants", "system_prompt",
    "provider_id", "persona_id", "mode", "interval_min_minutes",
    "interval_max_minutes", "times_per_day", "min_gap_minutes",
    "active_windows", "days_of_week", "start_at", "end_at", "max_runs",
    "prefix", "send_message", "use_agent_loop",
}

_LIMITS = {
    "interval_min_minutes": (1, 10080),   # 一周
    "interval_max_minutes": (1, 10080),
    "times_per_day": (1, 144),
    "min_gap_minutes": (0, 10080),
    "max_runs": (0, 1000000),
}

_NUMERIC = {
    "interval_min_minutes", "interval_max_minutes", "times_per_day",
    "min_gap_minutes", "max_runs",
}

_MAX_PROMPT_LEN = 8000
_MAX_NAME_LEN = 60


def _num(value: Any, key: str, default: float) -> float:
    low, high = _LIMITS[key]
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    if parsed != parsed:  # NaN
        return float(default)
    return max(float(low), min(float(high), parsed))


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on", "是")


def _text(value: Any, limit: int = _MAX_PROMPT_LEN) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "\n".join(str(v).strip() for v in value if str(v).strip())[:limit]
    return str(value).strip()[:limit]


class DashboardApi:
    """面板后端。持有插件实例，所有读写都经过插件已有的方法。"""

    def __init__(self, plugin) -> None:
        self.plugin = plugin

    # ------------------------------------------------------------------ 注册
    def routes(self) -> list[tuple[str, Any, list[str], str]]:
        base = f"/{PLUGIN_NAME}"
        return [
            (f"{base}/overview", self.overview, ["GET"], "面板总览"),
            (f"{base}/tasks", self.list_tasks, ["GET"], "任务列表"),
            (f"{base}/task", self.get_task, ["GET"], "任务详情"),
            (f"{base}/task/save", self.save_task, ["POST"], "创建或更新任务"),
            (f"{base}/task/action", self.task_action, ["POST"], "任务操作"),
            (f"{base}/preview", self.preview, ["POST"], "试算下次触发时间"),
            (f"{base}/meta", self.meta, ["GET"], "可选项元数据"),
        ]

    # ------------------------------------------------------------------ 序列化
    def _raw_of(self, task: dict) -> dict:
        """把归一化任务还原成表单可编辑的原始字段。"""
        raw = {
            "name": task.get("name") or "",
            "enabled": bool(task.get("enabled", True)),
            "umo": task.get("umo") or "",
            "prompt": task.get("prompt") or "",
            "prompt_variants": "\n".join(task.get("prompt_variants") or []),
            "system_prompt": task.get("system_prompt") or "",
            "provider_id": task.get("provider_id") or "",
            "persona_id": task.get("persona_id") or "",
            "mode": task.get("mode") or "interval",
            "interval_min_minutes": round((task.get("interval_min") or 0) / 60, 2),
            "interval_max_minutes": round((task.get("interval_max") or 0) / 60, 2),
            "times_per_day": task.get("times_per_day"),
            "min_gap_minutes": round((task.get("min_gap") or 0) / 60, 2),
            "active_windows": ",".join(
                f"{a.strftime('%H:%M')}-{b.strftime('%H:%M')}"
                for a, b in (task.get("windows") or ())
            ) if task.get("windows") != core.FULL_DAY else "",
            "days_of_week": _days_text(task.get("days_of_week")),
            "start_at": _fmt_input(task.get("start_ts")),
            "end_at": _fmt_input(task.get("end_ts")),
            "max_runs": task.get("max_runs") or 0,
            "prefix": task.get("prefix") or "",
            "send_message": bool(task.get("send_message", True)),
            "use_agent_loop": bool(task.get("use_agent_loop", False)),
        }
        return raw

    def _task_payload(self, task: dict) -> dict:
        """给面板用的任务视图：状态 + 计划 + 原始字段。"""
        tid = task["id"]
        state = self.plugin.store.get_state(tid)
        tz = self.plugin.tz
        now = core.now_ts(tz)
        nxt = state.get("next_run_at")
        return {
            "id": tid,
            "name": task.get("name") or "",
            "source": task.get("source") or "runtime",
            "enabled": bool(task.get("enabled", True)),
            "paused": bool(state.get("paused")),
            "editable": task.get("source") == "runtime" or task.get("_config_index") is not None,
            "schedule": core.describe_task(task, tz, state),
            "mode": task.get("mode"),
            "umo": task.get("umo") or self.plugin.default_umo or "",
            "next_run_at": nxt,
            "next_run_text": core.fmt_ts(nxt, tz),
            "next_in_seconds": int(nxt - now) if nxt else None,
            "run_count": int(state.get("run_count", 0)),
            "manual_count": int(state.get("manual_count", 0)),
            "max_runs": int(task.get("max_runs") or 0),
            "last_run_at": state.get("last_run_at"),
            "last_run_text": core.fmt_ts(state.get("last_run_at"), tz),
            "last_ok": state.get("last_ok"),
            "last_error": state.get("last_error") or "",
            "exhausted": bool(state.get("exhausted")),
            "prompt": task.get("prompt") or "",
            "variant_count": len(task.get("prompt_variants") or []),
            "raw": self._raw_of(task),
        }

    # ------------------------------------------------------------------ 接口
    async def overview(self):
        tz = self.plugin.tz
        tasks = self.plugin.all_tasks()
        now = core.now_ts(tz)
        total_runs = 0
        upcoming: list[dict] = []
        for task in tasks:
            state = self.plugin.store.get_state(task["id"])
            total_runs += int(state.get("run_count", 0))
            nxt = state.get("next_run_at")
            if nxt and nxt >= now:
                upcoming.append({"id": task["id"], "name": task["name"], "at": nxt})
        upcoming.sort(key=lambda item: item["at"])
        return json_response(
            {
                "plugin_version": getattr(self.plugin, "version", "1.1.0"),
                "timezone": str(tz) if tz else "系统时区",
                "server_time": core.fmt_ts(now, tz, with_year=True),
                "server_ts": now,
                "task_count": len(tasks),
                "enabled_count": sum(
                    1
                    for t in tasks
                    if t.get("enabled")
                    and not self.plugin.store.get_state(t["id"]).get("paused")
                ),
                "total_runs": total_runs,
                "upcoming": [
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "at": item["at"],
                        "text": core.fmt_ts(item["at"], tz),
                    }
                    for item in upcoming[:5]
                ],
                "scheduler_running": bool(
                    getattr(self.plugin.runtime, "_running", False)
                ),
                "inflight": list(getattr(self.plugin.runtime, "inflight", {}) or {}),
            }
        )

    async def list_tasks(self):
        tz = self.plugin.tz
        now = core.now_ts(tz)
        payload = [self._task_payload(t) for t in self.plugin.all_tasks()]
        # 有下次时间的排前面，按时间升序；没有的排后面
        payload.sort(
            key=lambda item: (
                item["next_run_at"] is None,
                item["next_run_at"] or 0,
                item["name"],
            )
        )
        return json_response({"tasks": payload, "server_ts": now})

    async def get_task(self):
        task_id = (request.query.get("id") or "").strip()
        if not task_id:
            return error_response("缺少任务 ID")
        task = self.plugin.get_task(task_id)
        if not task:
            return error_response(f"找不到任务 {task_id}", status_code=404)
        payload = self._task_payload(task)
        payload["runs"] = [
            {
                **run,
                "at_text": core.fmt_ts(run.get("at"), self.plugin.tz),
            }
            for run in self.plugin.store.last_runs(task_id, 20)
        ]
        return json_response(payload)

    async def save_task(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象")

        raw_in = payload.get("raw") if isinstance(payload.get("raw"), dict) else payload
        clean = self._clean_raw(raw_in)
        if isinstance(clean, str):  # 校验失败
            return error_response(clean)

        task_id = str(payload.get("id") or clean.get("_id") or "").strip()
        clean.pop("_id", None)

        if task_id:
            existing = self.plugin.get_task(task_id)
            if not existing:
                return error_response(f"找不到任务 {task_id}", status_code=404)
            ok, message = self.plugin.update_task(task_id, clean)
            if not ok:
                return error_response(message)
            task = self.plugin.get_task(task_id)
            return json_response(
                {
                    "created": False,
                    "id": task_id,
                    "task": self._task_payload(task) if task else None,
                    "message": message or "已保存",
                }
            )

        tid, task, err = self.plugin.create_task(clean)
        if err:
            return error_response(err)
        return json_response(
            {
                "created": True,
                "id": tid,
                "task": self._task_payload(task) if task else None,
                "message": f"已创建任务 {tid}",
            }
        )

    async def task_action(self):
        payload = await request.json(default={})
        task_id = str(payload.get("id") or "").strip()
        action = str(payload.get("action") or "").strip().lower()
        if not task_id:
            return error_response("缺少任务 ID")
        task = self.plugin.get_task(task_id)
        if not task:
            return error_response(f"找不到任务 {task_id}", status_code=404)

        if action in ("pause", "resume"):
            paused = action == "pause"
            self.plugin.set_paused(task_id, paused)
            state = self.plugin.store.get_state(task_id)
            return json_response(
                {
                    "ok": True,
                    "paused": paused,
                    "message": "已暂停" if paused else "已恢复",
                    "next_run_text": core.fmt_ts(state.get("next_run_at"), self.plugin.tz),
                }
            )

        if action == "reroll":
            self.plugin.reroll(task_id)
            state = self.plugin.store.get_state(task_id)
            return json_response(
                {
                    "ok": True,
                    "message": "已重新掷点",
                    "next_run_text": core.fmt_ts(state.get("next_run_at"), self.plugin.tz),
                }
            )

        if action == "run_now":
            # 智能体执行可能跑几十秒，这里不阻塞请求：丢到后台，前端轮询状态
            started = self.plugin.start_manual_run(task_id)
            return json_response(
                {
                    "ok": True,
                    "started": started,
                    "message": "已开始执行，稍后刷新查看结果"
                    if started
                    else "该任务正在执行中，请稍候",
                }
            )

        if action == "delete":
            ok, message = self.plugin.delete_task(task_id)
            if not ok:
                return error_response(message)
            return json_response({"ok": True, "message": message})

        if action == "enable" or action == "disable":
            enabled = action == "enable"
            ok, message = self.plugin.update_task(task_id, {"enabled": enabled})
            if not ok:
                return error_response(message)
            return json_response({"ok": True, "message": message})

        return error_response(f"未知操作 {action!r}")

    async def preview(self):
        """试算：给一份 raw，返回它接下来会落在什么时间（不落库）。"""
        payload = await request.json(default={})
        raw_in = payload.get("raw") if isinstance(payload.get("raw"), dict) else payload
        clean = self._clean_raw(raw_in)
        if isinstance(clean, str):
            return error_response(clean)

        task = core.normalize_task(
            clean, self.plugin.tz, source="preview", index=0,
            defaults=self.plugin.defaults_from_config(),
        )
        now = core.now_ts(self.plugin.tz)
        samples: list[dict] = []
        state: dict = {}
        for _ in range(5):
            nxt, patch = core.compute_next_run(task, state, now, self.plugin.tz)
            if not nxt:
                break
            samples.append(
                {
                    "at": nxt,
                    "text": core.fmt_ts(nxt, self.plugin.tz),
                    "in_seconds": int(nxt - now),
                }
            )
            if task.get("mode") == "daily":
                # daily 模式下把当日剩余时刻一次列出来更有用
                for slot in sorted(float(x) for x in (patch.get("day_slots") or [])):
                    if slot <= nxt:
                        continue
                    samples.append(
                        {
                            "at": slot,
                            "text": core.fmt_ts(slot, self.plugin.tz),
                            "in_seconds": int(slot - now),
                        }
                    )
                break
            state = {}
            now = nxt + 1

        return json_response(
            {
                "schedule": core.describe_task(task, self.plugin.tz, {}),
                "samples": samples[:10],
                "empty_reason": ""
                if samples
                else "按当前参数算不出后续触发时刻（检查时段 / 星期 / 结束时间 / 次数上限）",
            }
        )

    async def meta(self):
        providers: list[dict] = []
        try:
            for prov in self.plugin.context.get_all_providers():
                meta_obj = prov.meta()
                providers.append(
                    {
                        "id": getattr(meta_obj, "id", "") or "",
                        "name": getattr(meta_obj, "model", "") or getattr(meta_obj, "id", ""),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("读取模型列表失败：%s", exc)

        personas: list[dict] = []
        try:
            mgr = getattr(self.plugin.context, "persona_manager", None)
            if mgr is not None:
                for persona in await mgr.get_all_personas():
                    personas.append(
                        {
                            "id": getattr(persona, "persona_id", ""),
                            "name": getattr(persona, "persona_id", ""),
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            logger.debug("读取人格列表失败：%s", exc)

        umos = sorted(
            {
                t.get("umo")
                for t in self.plugin.all_tasks()
                if t.get("umo")
            }
            | ({self.plugin.default_umo} if self.plugin.default_umo else set())
        )

        return json_response(
            {
                "providers": providers,
                "personas": personas,
                "known_umos": umos,
                "default_umo": self.plugin.default_umo,
                "timezone": str(self.plugin.tz) if self.plugin.tz else "",
                "timezone_presets": [
                    "Asia/Shanghai", "Asia/Tokyo", "Asia/Singapore",
                    "Europe/London", "America/New_York", "UTC",
                ],
                "modes": [
                    {"value": "interval", "label": "间隔随机", "hint": "每轮在最短/最长间隔之间随机"},
                    {"value": "daily", "label": "每日次数随机", "hint": "每天在时段内随机撒 N 个时刻"},
                ],
            }
        )

    # ------------------------------------------------------------------ 校验
    def _clean_raw(self, raw_in: dict) -> dict | str:
        """把视图传来的原始字段清洗成安全、可落库的 dict。"""
        if not isinstance(raw_in, dict):
            return "参数格式错误"

        clean: dict[str, Any] = {}
        for key in _EDITABLE:
            if key not in raw_in:
                continue
            value = raw_in[key]
            if key in _NUMERIC:
                clean[key] = _num(value, key, 0 if key == "max_runs" else 1)
            elif key in ("enabled", "send_message", "use_agent_loop"):
                clean[key] = _bool(value, key != "use_agent_loop")
            elif key == "prompt_variants":
                clean[key] = _text(value)
            elif key == "name":
                clean[key] = _text(value, _MAX_NAME_LEN)
            elif key == "mode":
                mode = str(value or "").strip().lower()
                clean[key] = "daily" if mode in ("daily", "day", "每日") else "interval"
            elif key in ("active_windows", "days_of_week", "start_at", "end_at",
                         "umo", "provider_id", "persona_id", "prefix"):
                clean[key] = _text(value, 500)
            else:
                clean[key] = _text(value)

        # —— 业务校验 ——
        if not clean.get("prompt") and not clean.get("prompt_variants"):
            return "提示词不能为空：请填写固定提示词，或至少一条随机提示词"

        windows_raw = str(clean.get("active_windows") or "").strip()
        if windows_raw:
            parsed = core.parse_windows(windows_raw)
            if parsed == core.FULL_DAY and any(ch.isdigit() for ch in windows_raw):
                return (
                    f"每日时段 {windows_raw!r} 无法解析，"
                    "格式示例：08:00-12:00,14:00-23:30"
                )

        days_raw = str(clean.get("days_of_week") or "").strip()
        if days_raw and core.parse_days(days_raw) is None and any(
            ch.isdigit() for ch in days_raw
        ):
            return f"星期 {days_raw!r} 无法解析，示例：1-5 或 周一,周三"

        start_ts = core.parse_dt(clean.get("start_at"), self.plugin.tz)
        end_ts = core.parse_dt(clean.get("end_at"), self.plugin.tz, end_of_day=True)
        if start_ts and end_ts and start_ts >= end_ts:
            return "开始时间必须早于结束时间"

        if clean.get("mode") == "daily":
            imin = float(clean.get("interval_min_minutes") or 30)
            imax = float(clean.get("interval_max_minutes") or 90)
            if imax < imin:
                clean["interval_max_minutes"] = imin
        elif float(clean.get("interval_max_minutes") or 0) < float(
            clean.get("interval_min_minutes") or 0
        ):
            return "最长间隔不能小于最短间隔"

        if not str(clean.get("umo") or "").strip() and not self.plugin.default_umo:
            return "请填写目标会话（platform:类型:会话ID），或在插件配置里设置默认会话"

        return clean


def _days_text(dow) -> str:
    if not dow:
        return ""
    return ",".join(str(i + 1) for i in sorted(dow))


def _fmt_input(ts) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
