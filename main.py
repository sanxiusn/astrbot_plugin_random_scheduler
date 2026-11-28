# -*- coding: utf-8 -*-
"""astrbot_plugin_random_scheduler —— 随机时间定时任务。

让智能体在「任意频率、任意时段」里随机时刻被唤醒干活：
不是固定 cron，而是每次都在你划定的时间窗里随机取一个点。

指令（默认唤醒前缀 /）::

    /rt list                     查看任务与下次随机时间
    /rt add 名称 | 提示词        快速新建
    /rt add -h                   查看全部参数
    /rt run <ID>                 立刻执行一次（不影响既定计划）
    /rt pause <ID> / resume <ID> 暂停 / 继续
    /rt del <ID>                 删除
    /rt next <ID>                重新掷一次下次时间
    /rt show <ID>                任务详情与最近记录

WebUI 里也可以用 template_list 直接配置静态任务。
"""

from __future__ import annotations

import asyncio
import shlex
from zoneinfo import ZoneInfo

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from . import core
from .engine import SchedulerRuntime
from .store import TaskStore, slugify

PLUGIN_NAME = "astrbot_plugin_random_scheduler"
PLUGIN_VERSION = "1.1.0"

HELP_TEXT = """【随机定时任务】让智能体在任意频率、任意时段内随机时刻干活

/rt list — 任务列表与下次触发时间
/rt add 名称 | 提示词 — 快速新建（默认 30~90 分钟一次，全天）
/rt add -h — 查看全部参数说明
/rt show <ID> — 任务详情 + 最近执行记录
/rt run <ID> [提示词] — 立刻跑一次（不改变既定计划）
/rt pause <ID> / /rt resume <ID> — 暂停 / 继续
/rt next <ID> — 重新掷一次下次触发时间
/rt test <ID> — 只算下一次落在什么时候（不执行）
/rt del <ID> — 删除任务
/rt panel — 获取可视化面板地址

参数（/rt add 时用 -k v 形式，也可在面板或配置里直接填）：
  -n 名称            -p 提示词（多条用 || 分隔，每次随机抽一条）
  -mode interval|daily    默认 interval
  -min 分钟 -max 分钟     interval 模式的最短 / 最长间隔
  -times 次数 -gap 分钟   daily 模式：每天几次、同日最小间隔
  -win 08:00-12:00,14:00-23:00   每日允许时段，可跨午夜 22:00-02:00
  -days 1-5 或 周一,周三          星期过滤
  -start 2026-12-01 或 "12-01 08:00"
  -end "2027-01-01 00:00"
  -runs 20                        累计次数上限，0=不限
  -umo platform:type:session      目标会话，默认当前会话
  -prefix "【提醒】"               消息前缀
  -agent 1                        1=走主智能体（带工具/人格/记忆）
  -persona <人格ID> -provider <模型ID> -sys "附加系统提示词"
"""

_FLAGS = {
    "-n": "name", "--name": "name",
    "-p": "prompt", "--prompt": "prompt",
    "-mode": "mode", "--mode": "mode",
    "-min": "interval_min_minutes", "--min": "interval_min_minutes",
    "-max": "interval_max_minutes", "--max": "interval_max_minutes",
    "-times": "times_per_day", "--times": "times_per_day",
    "-gap": "min_gap_minutes", "--gap": "min_gap_minutes",
    "-win": "active_windows", "--win": "active_windows",
    "-days": "days_of_week", "--days": "days_of_week",
    "-start": "start_at", "--start": "start_at",
    "-end": "end_at", "--end": "end_at",
    "-runs": "max_runs", "--runs": "max_runs",
    "-umo": "umo", "--umo": "umo",
    "-prefix": "prefix", "--prefix": "prefix",
    "-agent": "use_agent_loop", "--agent": "use_agent_loop",
    "-persona": "persona_id", "--persona": "persona_id",
    "-provider": "provider_id", "--provider": "provider_id",
    "-sys": "system_prompt", "--sys": "system_prompt",
    "-send": "send_message", "--send": "send_message",
}

_CMD_NAMES = ("rt", "随机任务")


@register(
    PLUGIN_NAME,
    "散修",
    "随机时间定时任务：任意频率、任意时段内随机时刻唤醒智能体干活",
    PLUGIN_VERSION,
)
class RandomSchedulerPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.version = PLUGIN_VERSION
        self.config = config if config is not None else {}
        self.store = TaskStore(PLUGIN_NAME)
        self.tz = self._resolve_tz()
        self.default_umo = str(self._get("default_umo", "") or "").strip()
        self.runtime = SchedulerRuntime(self)
        self._synced = False
        self._manual_runs: dict[str, asyncio.Task] = {}
        self._api = None
        self._register_web_api()

    # ------------------------------------------------------------------ Web API
    def _register_web_api(self) -> None:
        """注册可视化面板所需的后端接口。失败不影响插件本身可用。"""
        try:
            from .api import DashboardApi
        except Exception as exc:  # noqa: BLE001
            logger.warning("随机定时任务：面板接口模块不可用（%s），将只支持指令。", exc)
            return
        try:
            self._api = DashboardApi(self)
            for route, handler, methods, desc in self._api.routes():
                self.context.register_web_api(route, handler, methods, desc)
            logger.info("随机定时任务：已注册 %d 个面板接口。", len(self._api.routes()))
        except Exception as exc:  # noqa: BLE001
            logger.warning("随机定时任务：注册面板接口失败（%s）。", exc)
            self._api = None

    # ------------------------------------------------------------------ 配置读取
    def _get(self, key: str, default=None):
        try:
            if key in self.config:
                return self.config[key]
        except Exception:
            pass
        return default

    def _resolve_tz(self):
        name = str(self._get("timezone", "") or "").strip()
        if not name:
            try:
                name = str(self.context.get_config().get("timezone") or "").strip()
            except Exception:
                name = ""
        if name:
            try:
                return ZoneInfo(name)
            except Exception:
                logger.warning("随机定时任务：时区 %s 无法识别，改用系统时区。", name)
        return None

    def _defaults_from_config(self) -> dict:
        return {
            "mode": self._get("default_mode", "interval"),
            "interval_min_minutes": self._get("default_interval_min_minutes", 30),
            "interval_max_minutes": self._get("default_interval_max_minutes", 90),
            "times_per_day": self._get("default_times_per_day", 2),
            "min_gap_minutes": self._get("default_min_gap_minutes", 30),
            "active_windows": self._get("default_active_windows", ""),
            "days_of_week": self._get("default_days_of_week", ""),
            "send_message": self._get("default_send_message", True),
            "use_agent_loop": self._get("default_use_agent_loop", False),
            "provider_id": self._get("provider_id", ""),
            "system_prompt": self._get("system_prompt", ""),
        }

    def defaults_from_config(self) -> dict:
        """给面板模块用的公开别名。"""
        return self._defaults_from_config()

    # ------------------------------------------------------------------ 生命周期
    async def initialize(self) -> None:
        self._sync_config_tasks()
        self.runtime.start()
        logger.info(
            "随机定时任务：已加载 %d 个任务，时区 %s。",
            len(self.all_tasks()),
            self.tz or "系统",
        )

    async def terminate(self) -> None:
        for run in list(self._manual_runs.values()):
            if run and not run.done():
                run.cancel()
        self._manual_runs.clear()
        await self.runtime.stop()

    # ------------------------------------------------------------------ 任务集合
    # WebUI 的 template_list 会把模板标识存成 __template_key，用它决定模式
    _TEMPLATE_MODE = {
        "interval_random": "interval",
        "daily_random": "daily",
    }

    def _config_tasks_raw(self) -> list[dict]:
        raw = self._get("tasks", [])
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            data = {k: v for k, v in item.items() if not str(k).startswith("__")}
            tkey = str(item.get("__template_key") or "").strip()
            if tkey and not str(data.get("mode") or "").strip():
                data["mode"] = self._TEMPLATE_MODE.get(tkey, "interval")
            out.append(data)
        return out

    def all_tasks(self) -> list[dict]:
        """配置里的静态任务 + 运行时任务，运行时同 ID 覆盖。"""
        merged: dict[str, dict] = {}
        for idx, raw in enumerate(self._config_tasks_raw()):
            task = core.normalize_task(
                raw, self.tz, source="config", index=idx,
                defaults=self._defaults_from_config(),
            )
            # 同名任务用序号区分，避免互相覆盖
            base = task["id"]
            n = 1
            while task["id"] in merged:
                n += 1
                task["id"] = f"{base}-{n}"
            merged[task["id"]] = task
        for tid, raw in self.store.tasks.items():
            task = core.normalize_task(
                raw, self.tz, source="runtime", index=0,
                defaults=self._defaults_from_config(),
            )
            task["id"] = tid
            merged[tid] = task
        return list(merged.values())

    def get_task(self, task_id: str) -> dict | None:
        for task in self.all_tasks():
            if task["id"] == task_id:
                return task
        return None

    def _sync_config_tasks(self) -> None:
        """给配置任务补运行状态（不动已有计数）。"""
        if self._synced:
            return
        self._synced = True
        now = core.now_ts(self.tz)
        for idx, raw in enumerate(self._config_tasks_raw()):
            task = core.normalize_task(
                raw, self.tz, source="config", index=idx,
                defaults=self._defaults_from_config(),
            )
            if not self.store.get_state(task["id"]):
                self.store.update_state(task["id"], created_at=now, run_count=0)
        self.store.save_state()

    # ------------------------------------------------------------------ 指令
    @filter.command("rt", alias={"随机任务"})
    async def rt(self, event: AstrMessageEvent):
        """随机定时任务主指令（/rt list、/rt add、/rt run …）。"""
        raw = self._strip_command(event.message_str or "")
        sub, _, rest = raw.partition(" ")
        try:
            reply = await self._dispatch_cmd(event, (sub or "list").strip().lower(), rest.strip())
        except Exception as exc:  # noqa: BLE001
            logger.error("随机定时任务指令出错：%s", exc, exc_info=True)
            reply = f"指令执行失败：{type(exc).__name__}: {exc}"
        yield event.plain_result(reply)

    @staticmethod
    def _strip_command(text: str) -> str:
        """去掉唤醒前缀与指令名，得到 "子指令 参数..."。"""
        s = (text or "").strip()
        for prefix in ("/", "!", "！", "#", "。"):
            if s.startswith(prefix):
                s = s[len(prefix):].lstrip()
                break
        for name in _CMD_NAMES:
            if s == name:
                return ""
            if s.startswith(name + " ") or s.startswith(name + "\u3000"):
                return s[len(name):].strip()
        return s

    async def _dispatch_cmd(self, event: AstrMessageEvent, sub: str, rest: str) -> str:
        if sub in ("", "list", "ls", "列表", "l"):
            return self._cmd_list()
        if sub in ("add", "new", "添加", "a"):
            return self._cmd_add(event, rest)
        if sub in ("del", "delete", "rm", "删除", "d"):
            return self._cmd_delete(rest)
        if sub in ("pause", "stop", "暂停", "p"):
            return self._cmd_pause(rest, paused=True)
        if sub in ("resume", "start", "继续", "r"):
            return self._cmd_pause(rest, paused=False)
        if sub in ("next", "roll", "重掷"):
            return self._cmd_next(rest)
        if sub in ("run", "now", "执行"):
            return await self._cmd_run(event, rest)
        if sub in ("test", "试算", "calc"):
            return self._cmd_test(rest)
        if sub in ("show", "info", "详情"):
            return self._cmd_show(rest)
        if sub in ("panel", "面板", "ui", "web"):
            return self._cmd_panel()
        if sub in ("help", "帮助", "h", "?"):
            return HELP_TEXT
        return f"未知子指令 {sub!r}。\n\n{HELP_TEXT}"

    # ---------------------------------------------------------------- panel
    def _cmd_panel(self) -> str:
        tasks = self.all_tasks()
        api_ok = self._api is not None
        lines = [
            "【可视化面板】",
            "AstrBot WebUI → 插件 → 随机定时任务 → 点击「面板」标签页",
        ]
        if not api_ok:
            lines.append(
                "\n⚠ 后端接口未注册成功，面板会加载失败。"
                "请检查日志里「注册面板接口失败」的报错，并确认 AstrBot 版本 ≥ 4.5.7。"
            )
        else:
            lines.append(f"\n✅ 已注册 7 个接口，可管理 {len(tasks)} 个任务")
        lines.append(
            "\n在面板里可以：查看所有任务的下次触发时间、"
            "可视化编辑计划（间隔/时段/星期/起止）、"
            "试算未来几次落点、暂停恢复、立刻执行、删除。"
        )
        return "\n".join(lines)

    # ---------------------------------------------------------------- list
    def _cmd_list(self) -> str:
        tasks = self.all_tasks()
        if not tasks:
            return (
                "还没有任务。\n"
                "用 `/rt add 名称 | 提示词` 建一个，或 `/rt add -h` 看全部参数。\n"
                "例：/rt add 早安 | 现在是 {time}，说一句早安 -min 20 -max 90 -win 07:00-10:00"
            )
        now = core.now_ts(self.tz)
        tasks.sort(key=lambda t: self.store.get_state(t["id"]).get("next_run_at") or 9e18)
        lines = [f"随机定时任务（{len(tasks)} 个，时区 {self.tz or '系统'}）"]
        for task in tasks:
            tid = task["id"]
            state = self.store.get_state(tid)
            flag = "⏸" if state.get("paused") else ("✅" if task.get("enabled") else "🚫")
            nxt = state.get("next_run_at")
            when = (
                f"{core.fmt_ts(nxt, self.tz)}（{core.fmt_duration(nxt - now)}后）"
                if nxt else "无后续计划"
            )
            runs = state.get("run_count", 0)
            cap = f"/{task['max_runs']}" if task.get("max_runs") else ""
            lines.append(
                f"{flag} [{tid}] {task['name']}（已跑 {runs}{cap}）\n"
                f"    {core.describe_task(task, self.tz, state)}\n"
                f"    下次：{when}"
            )
        lines.append("详情 /rt show <ID>；参数 /rt add -h")
        return "\n".join(lines)

    # ---------------------------------------------------------------- add
    def create_task(self, raw: dict) -> tuple[str, dict | None, str]:
        """从原始参数建任务。返回 (task_id, task, 错误信息)。"""
        task = core.normalize_task(
            raw, self.tz, source="runtime", index=len(self.all_tasks()),
            defaults=self._defaults_from_config(),
        )
        task.pop("id", None)
        if not str(raw.get("prompt") or "").strip() and not task.get("prompt_variants"):
            return "", None, "缺少提示词。"
        if task["start_ts"] and task["end_ts"] and task["start_ts"] >= task["end_ts"]:
            return "", None, "开始时间必须早于结束时间。"
        if raw.get("active_windows") and task["windows"] == core.FULL_DAY:
            bad = str(raw.get("active_windows")).strip()
            if any(ch.isdigit() for ch in bad):
                return "", None, f"时段 {bad!r} 解析失败，格式示例：08:00-12:00,14:00-23:00"
        if raw.get("days_of_week") and task["days_of_week"] is None:
            bad = str(raw.get("days_of_week")).strip()
            if any(ch.isdigit() for ch in bad):
                return "", None, f"星期 {bad!r} 解析失败，示例：1-5 或 周一,周三"

        base = slugify(task["name"])
        tid, n = base, 1
        while tid in self.store.tasks or any(t["id"] == tid for t in self.all_tasks()):
            n += 1
            tid = f"{base}-{n}"

        self.store.put_task(tid, raw)
        self.store.update_state(tid, run_count=0, created_at=core.now_ts(self.tz))
        self.store.save_state()
        self.runtime.reschedule(tid)
        return tid, self.get_task(tid) or task, ""

    # ---------------------------------------------------------------- 面板/指令共用
    def update_task(self, task_id: str, raw_patch: dict) -> tuple[bool, str]:
        """修改已有任务。只覆盖 patch 里出现的字段，其余保持原样。"""
        task = self.get_task(task_id)
        if not task:
            return False, f"找不到任务 {task_id}"

        if task.get("source") != "runtime":
            return False, (
                f"[{task_id}] 来自 WebUI 配置（静态任务），"
                "请在插件配置里修改，或先在面板里另存为新任务"
            )

        existing = self.store.get_task(task_id) or {}
        merged = {**existing}
        for key, value in (raw_patch or {}).items():
            if key in ("id", "_id", "source", "umo_locked"):
                continue
            merged[key] = value

        # 校验：用合并后的参数走一遍归一化
        probe = core.normalize_task(
            merged, self.tz, source="runtime", index=0,
            defaults=self._defaults_from_config(),
        )
        if not str(merged.get("prompt") or "").strip() and not probe.get("prompt_variants"):
            return False, "提示词不能为空"
        if probe["start_ts"] and probe["end_ts"] and probe["start_ts"] >= probe["end_ts"]:
            return False, "开始时间必须早于结束时间"

        windows_raw = str(merged.get("active_windows") or "").strip()
        if windows_raw and probe["windows"] == core.FULL_DAY and any(
            ch.isdigit() for ch in windows_raw
        ):
            return False, f"每日时段 {windows_raw!r} 无法解析"

        self.store.put_task(task_id, merged)
        self.store.save_state()
        # 参数变了：清掉当日掷点缓存并重排
        self.store.update_state(task_id, day_slots=[], day_key=None, exhausted=False)
        self.runtime.reschedule(task_id)
        return True, "已保存"

    def delete_task(self, task_id: str) -> tuple[bool, str]:
        task = self.get_task(task_id)
        if not task:
            return False, f"找不到任务 {task_id}"
        if task.get("source") != "runtime":
            return False, f"[{task_id}] 来自 WebUI 配置，请到插件配置里删除"
        if self.store.delete_task(task_id):
            self._manual_runs.pop(task_id, None)
            self.runtime.kick()
            return True, f"已删除任务 {task_id}"
        return False, f"删除失败：{task_id} 不是运行时任务"

    def set_paused(self, task_id: str, paused: bool) -> bool:
        if not self.get_task(task_id):
            return False
        self.store.update_state(task_id, paused=paused, exhausted=False)
        if paused:
            self.store.update_state(task_id, next_run_at=None)
            self.store.save_state()
            self.runtime.kick()
        else:
            self.store.save_state()
            self.runtime.reschedule(task_id)
        return True

    def reroll(self, task_id: str) -> bool:
        if not self.get_task(task_id):
            return False
        self.store.update_state(task_id, day_slots=[], day_key=None, exhausted=False)
        self.store.save_state()
        self.runtime.reschedule(task_id)
        return True

    def start_manual_run(self, task_id: str) -> bool:
        """后台跑一次手动执行，立刻返回，避免面板请求超时。"""
        running = self._manual_runs.get(task_id)
        if running and not running.done():
            return False
        task = self.get_task(task_id)
        if not task:
            return False

        async def _runner() -> None:
            try:
                await self.runtime.run_task(task, reason="manual")
            except Exception as exc:  # noqa: BLE001
                logger.warning("面板手动执行 %s 失败：%s", task_id, exc)
            finally:
                self._manual_runs.pop(task_id, None)

        try:
            self._manual_runs[task_id] = asyncio.create_task(
                _runner(), name=f"rt-manual-{task_id}"
            )
        except RuntimeError:
            return False
        return True

    def is_running_manually(self, task_id: str) -> bool:
        run = self._manual_runs.get(task_id)
        return bool(run and not run.done())

    def summarize_new_task(self, tid: str, task: dict) -> str:
        state = self.store.get_state(tid)
        nxt = state.get("next_run_at")
        return (
            f"已创建任务 [{tid}] {task['name']}\n"
            f"{core.describe_task(task, self.tz, state)}\n"
            f"下次触发：{core.fmt_ts(nxt, self.tz)}"
            + (
                f"（{core.fmt_duration(nxt - core.now_ts(self.tz))}后）"
                if nxt else "（当前参数下已无可行时刻）"
            )
        )

    def _cmd_add(self, event: AstrMessageEvent, rest: str) -> str:
        rest = (rest or "").strip()
        if not rest or rest in ("-h", "--help", "help", "?"):
            return HELP_TEXT

        raw: dict = {"umo": event.unified_msg_origin}
        text = rest

        # 支持 "名称 | 提示词 ..." 简写：竖线前是名字，后面继续解析参数
        if not rest.startswith("-") and "|" in rest:
            head, _, tail = rest.partition("|")
            raw["name"] = head.strip()
            text = tail.strip()

        try:
            tokens = shlex.split(text)
        except ValueError:
            tokens = text.split()

        i = 0
        loose: list[str] = []
        while i < len(tokens):
            tok = tokens[i]
            key = _FLAGS.get(tok)
            if key is None:
                loose.append(tok)
                i += 1
                continue
            if i + 1 >= len(tokens):
                return f"参数 {tok} 缺少取值。\n\n{HELP_TEXT}"
            raw[key] = tokens[i + 1]
            i += 2

        # 位置参数：第一个零散词当名字，零散词整体兜底当提示词
        if loose and not str(raw.get("name") or "").strip():
            raw["name"] = loose[0]
        if not str(raw.get("prompt") or "").strip() and loose:
            raw["prompt"] = " ".join(loose).strip()

        prompt = str(raw.get("prompt") or "").strip()
        if not prompt:
            return (
                "缺少提示词。\n"
                "用法：/rt add 名称 | 提示词 [-min 30 -max 90 ...]\n"
                "或：/rt add -n 名称 -p \"提示词\" -min 30 -max 90"
            )

        # 多条提示词：用 || 或换行分隔
        if "||" in prompt:
            variants = [v.strip() for v in prompt.split("||") if v.strip()]
            raw["prompt_variants"] = "\n".join(variants)
            raw["prompt"] = variants[0]

        tid, task, err = self.create_task(raw)
        if err:
            return err
        return self.summarize_new_task(tid, task)

    # ---------------------------------------------------------------- 其它
    def _cmd_delete(self, rest: str) -> str:
        tid = (rest or "").strip().split(" ")[0]
        if not tid:
            return "用法：/rt del <ID>"
        if self.store.delete_task(tid):
            self.runtime.kick()
            return f"已删除任务 [{tid}]。"
        if self.get_task(tid):
            return f"[{tid}] 来自 WebUI 配置，请到插件配置里删除。"
        return f"找不到任务 [{tid}]。"

    def _cmd_pause(self, rest: str, paused: bool) -> str:
        tid = (rest or "").strip().split(" ")[0]
        if not tid:
            return f"用法：/rt {'pause' if paused else 'resume'} <ID>"
        if not self.get_task(tid):
            return f"找不到任务 [{tid}]。"
        self.store.update_state(tid, paused=paused, exhausted=False)
        if paused:
            self.store.update_state(tid, next_run_at=None)
        self.store.save_state()
        if paused:
            self.runtime.kick()
            return f"已暂停 [{tid}]，不会再有新的触发。"
        self.runtime.reschedule(tid)
        nxt = self.store.get_state(tid).get("next_run_at")
        return f"已恢复 [{tid}]，下次触发：{core.fmt_ts(nxt, self.tz)}"

    def _cmd_next(self, rest: str) -> str:
        tid = (rest or "").strip().split(" ")[0]
        if not tid:
            return "用法：/rt next <ID>"
        task = self.get_task(tid)
        if not task:
            return f"找不到任务 [{tid}]。"
        self.store.update_state(tid, day_slots=[], day_key=None, exhausted=False)
        self.store.save_state()
        self.runtime.reschedule(tid)
        nxt = self.store.get_state(tid).get("next_run_at")
        return f"[{tid}] 重新掷点：{core.fmt_ts(nxt, self.tz)}"

    async def _cmd_run(self, event: AstrMessageEvent, rest: str) -> str:
        parts = (rest or "").strip().split(" ", 1)
        tid = parts[0] if parts and parts[0] else ""
        override = parts[1].strip() if len(parts) > 1 else ""
        if not tid:
            return "用法：/rt run <ID> [临时提示词]"
        task = self.get_task(tid)
        if not task:
            return f"找不到任务 [{tid}]。"
        if not task.get("umo"):
            task = {**task, "umo": event.unified_msg_origin}
        record = await self.runtime.run_task(task, reason="manual", prompt=override or None)
        head = "执行成功" if record.get("ok") else "执行结束但有错误"
        body = record.get("text") or record.get("error") or "（无内容）"
        return (
            f"{head}｜[{tid}] 方式 {record.get('mode') or '—'}"
            f"｜耗时 {record.get('elapsed', '?')}s\n{body[:1500]}"
        )

    def _cmd_test(self, rest: str) -> str:
        tid = (rest or "").strip().split(" ")[0]
        if not tid:
            return "用法：/rt test <ID>"
        task = self.get_task(tid)
        if not task:
            return f"找不到任务 [{tid}]。"
        now = core.now_ts(self.tz)
        nxt, patch = core.compute_next_run(task, self.store.get_state(tid), now, self.tz)
        if not nxt:
            return (
                f"[{tid}] 按当前参数算不出后续触发时刻"
                "（检查时段 / 星期 / 结束时间 / 次数上限）。"
            )
        extra = ""
        if patch.get("day_slots"):
            extra = "\n当日掷点：" + "、".join(
                core.fmt_ts(s, self.tz) for s in patch["day_slots"]
            )
        return (
            f"[{tid}] 下一次会落在：{core.fmt_ts(nxt, self.tz)}"
            f"（{core.fmt_duration(nxt - now)}后）{extra}"
        )

    def _cmd_show(self, rest: str) -> str:
        tid = (rest or "").strip().split(" ")[0]
        if not tid:
            return "用法：/rt show <ID>"
        task = self.get_task(tid)
        if not task:
            return f"找不到任务 [{tid}]。"
        state = self.store.get_state(tid)
        nxt = state.get("next_run_at")
        lines = [
            f"[{tid}] {task['name']}",
            f"来源：{task.get('source')}｜启用：{'是' if task.get('enabled') else '否'}"
            f"｜暂停：{'是' if state.get('paused') else '否'}",
            f"计划：{core.describe_task(task, self.tz, state)}",
            f"会话：{task.get('umo') or self.default_umo or '（未绑定）'}",
            f"提示词：{(task.get('prompt') or '')[:200]}",
        ]
        if task.get("prompt_variants"):
            lines.append(f"随机提示词池：{len(task['prompt_variants'])} 条")
        manual = state.get("manual_count", 0)
        lines.append(
            f"已执行：{state.get('run_count', 0)} 次"
            + (f"（另有 {manual} 次手动）" if manual else "")
            + f"｜下次：{core.fmt_ts(nxt, self.tz)}"
        )
        if state.get("last_error"):
            lines.append(f"上次错误：{state['last_error'][:200]}")
        runs = self.store.last_runs(tid, 5)
        if runs:
            lines.append("最近记录：")
            for r in runs:
                mark = "✅" if r.get("ok") else "❌"
                lines.append(
                    f"  {mark} {core.fmt_ts(r.get('at'), self.tz)} {r.get('mode') or ''} "
                    f"{(r.get('text') or r.get('error') or '')[:60]}"
                )
        return "\n".join(lines)

    # ---------------------------------------------------------------- LLM 工具
    @filter.llm_tool(name="random_schedule_task")
    async def llm_create_task(
        self,
        event: AstrMessageEvent,
        name: str,
        prompt: str,
        mode: str = "interval",
        interval_min_minutes: int = 30,
        interval_max_minutes: int = 90,
        times_per_day: int = 2,
        min_gap_minutes: int = 30,
        active_windows: str = "",
        days_of_week: str = "",
        start_at: str = "",
        end_at: str = "",
        max_runs: int = 0,
        use_agent_loop: bool = False,
    ):
        """创建一个随机时间定时任务：到点后让智能体按 prompt 干活，触发时刻在你划定的范围内随机。

        Args:
            name(string): 任务名称，简短好记，如「早安播报」
            prompt(string): 到点时要智能体做什么。可用占位符 {time} {date} {datetime} {weekday}。多条用 || 分隔，每次随机抽一条
            mode(string): interval=每轮在最短/最长间隔间随机；daily=每天在时段内随机撒 N 个时刻
            interval_min_minutes(number): interval 模式最短间隔（分钟）
            interval_max_minutes(number): interval 模式最长间隔（分钟）
            times_per_day(number): daily 模式每天执行几次
            min_gap_minutes(number): 两次执行的最小间隔（分钟），daily 模式下是同一天各次之间
            active_windows(string): 每日允许时段，如 08:00-12:00,14:00-23:00，可跨午夜 22:00-02:00，留空为全天
            days_of_week(string): 星期过滤，如 1-5 表示周一到周五，6,7 表示周末，留空为每天
            start_at(string): 开始时间，如 2026-12-01 或 "12-01 08:00"，留空为立即生效
            end_at(string): 结束时间，到这个时间后不再触发，留空为永久
            max_runs(number): 累计执行次数上限，0 表示不限
            use_agent_loop(boolean): true=走完整主智能体（可调用工具、技能、人格），false=只做单次文本生成，更省 token
        """
        raw = {
            "name": name,
            "prompt": prompt,
            "mode": mode,
            "interval_min_minutes": interval_min_minutes,
            "interval_max_minutes": interval_max_minutes,
            "times_per_day": times_per_day,
            "min_gap_minutes": min_gap_minutes,
            "active_windows": active_windows,
            "days_of_week": days_of_week,
            "start_at": start_at,
            "end_at": end_at,
            "max_runs": max_runs,
            "use_agent_loop": use_agent_loop,
            "umo": event.unified_msg_origin,
        }
        if "||" in str(prompt):
            variants = [v.strip() for v in str(prompt).split("||") if v.strip()]
            raw["prompt_variants"] = "\n".join(variants)
            raw["prompt"] = variants[0]
        tid, task, err = self.create_task(raw)
        if err:
            return f"创建失败：{err}"
        return self.summarize_new_task(tid, task)

    @filter.llm_tool(name="random_schedule_list")
    async def llm_list_tasks(self, event: AstrMessageEvent):
        """列出所有随机定时任务，含各自的计划、已执行次数和下次触发时间。"""
        return self._cmd_list()

    @filter.llm_tool(name="random_schedule_control")
    async def llm_control_task(
        self,
        event: AstrMessageEvent,
        task_id: str,
        action: str,
    ):
        """管理某个随机定时任务：暂停、恢复、重新掷点、立刻执行、删除。

        Args:
            task_id(string): 任务 ID，可以从 random_schedule_list 的结果里看到
            action(string): pause=暂停；resume=继续；reroll=重新掷一次下次时间；run_now=立刻执行一次；delete=删除
        """
        act = str(action or "").strip().lower()
        task = self.get_task(task_id)
        if not task:
            return f"找不到任务 [{task_id}]。"
        if act in ("pause", "暂停"):
            return self._cmd_pause(task_id, paused=True)
        if act in ("resume", "继续", "恢复"):
            return self._cmd_pause(task_id, paused=False)
        if act in ("reroll", "roll", "重掷"):
            return self._cmd_next(task_id)
        if act in ("run_now", "run", "执行"):
            record = await self.runtime.run_task(task, reason="tool")
            return (
                f"已执行｜方式 {record.get('mode') or '—'}"
                f"｜耗时 {record.get('elapsed', '?')}s\n"
                f"{record.get('text') or record.get('error') or '（无内容）'}"
            )
        if act in ("delete", "删除"):
            return self._cmd_delete(task_id)
        return f"未知操作 {action!r}，可用：pause / resume / reroll / run_now / delete"
