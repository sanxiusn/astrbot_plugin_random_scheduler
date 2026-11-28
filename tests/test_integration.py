# -*- coding: utf-8 -*-
"""集成自测：把插件真装进 AstrBot 4.27 的 API 里跑一遍。

不启动完整 AstrBot，而是：
  - 用真的 `astrbot.api.star.Star` / `filter.command` 装饰器加载插件
  - 塞一个假 Context（llm_generate 返回定值，send_message 收集结果）
  - 跑指令、跑调度循环、验证消息真的被推出去

用法（需要 AstrBot 源码目录）：
  python test_integration.py "E:/AstrBot/backend/app"
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import PLUGIN_DIR, isolate_astrbot_root  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/

# 允许被别的测试模块 import：优先环境变量，其次命令行参数
ASTRBOT_APP = Path(
    os.environ.get("ASTRBOT_APP")
    or (sys.argv[1] if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else r"E:\AstrBot\backend\app")
)
if not (ASTRBOT_APP / "astrbot").is_dir():
    print(f"[skip] 没找到 AstrBot 源码目录：{ASTRBOT_APP}")
    if __name__ == "__main__":
        sys.exit(2)
    raise SystemExit(2)
sys.path.insert(0, str(ASTRBOT_APP))

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


# --------------------------------------------------------------------------- #
# 假 Context
# --------------------------------------------------------------------------- #
class FakeProviderResp:
    def __init__(self, text: str) -> None:
        self.completion_text = text
        self.role = "assistant"


class FakeContext:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.llm_calls: list[dict] = []
        self.registered_web_apis: list[tuple] = []
        self.cfg = {
            "timezone": "Asia/Shanghai",
            "provider_ltm_settings": {},
            "provider_settings": {"tool_call_timeout": 60},
            "computer_use_runtime": "none",
        }
        self.persona_manager = SimpleNamespace(
            get_persona_v3_by_id=lambda pid: {"prompt": f"人格{pid}"} if pid else None,
            get_all_personas=self._fake_personas,
        )
        self.conversation_manager = SimpleNamespace()
        self.platform_manager = SimpleNamespace(platform_insts=[], get_insts=lambda: [])

    async def _fake_personas(self):
        return []

    def register_web_api(self, route, view_handler, methods, desc):
        """对齐 AstrBot Context 的真实签名（相同路由+方法则覆盖）。"""
        for idx, api in enumerate(self.registered_web_apis):
            if api[0] == route and methods == api[2]:
                self.registered_web_apis[idx] = (route, view_handler, methods, desc)
                return
        self.registered_web_apis.append((route, view_handler, methods, desc))

    def get_all_providers(self):
        return []

    def get_config(self, umo=None):
        return self.cfg

    async def get_current_chat_provider_id(self, umo: str) -> str:
        return "fake-provider"

    def get_llm_tool_manager(self):
        raise RuntimeError("测试环境没有工具管理器")

    async def llm_generate(self, *, chat_provider_id, prompt=None, system_prompt=None, **kw):
        self.llm_calls.append(
            {"provider": chat_provider_id, "prompt": prompt, "system": system_prompt}
        )
        return FakeProviderResp(f"（模拟回复）{prompt}")

    async def send_message(self, session, chain):
        text = "".join(
            getattr(c, "text", "") for c in getattr(chain, "chain", [])
        )
        self.sent.append((str(session), text))
        return True


# --------------------------------------------------------------------------- #
# 加载插件包
# --------------------------------------------------------------------------- #
def load_plugin_pkg():
    pkg_name = "astrbot_plugin_random_scheduler"
    spec = importlib.util.spec_from_file_location(
        pkg_name,
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = mod
    sys.path.insert(0, str(HERE))
    spec.loader.exec_module(mod)
    return mod


async def main() -> int:
    print("\n[0] 导入 AstrBot 与插件包")
    import astrbot  # noqa: F401
    from astrbot.api.star import Star

    print(f"  AstrBot {astrbot.__version__}")
    pkg = load_plugin_pkg()
    Plugin = pkg.RandomSchedulerPlugin
    check("插件类继承了 Star", issubclass(Plugin, Star))
    check("插件文件名可解析", hasattr(Plugin, "rt"))

    # 独立存储，避免污染真实数据、也避免和别的测试串味
    import tempfile

    store_file = Path(tempfile.gettempdir()) / f"rt_integration_{os.getpid()}.json"
    store_file.unlink(missing_ok=True)
    os.environ["RANDOM_SCHED_STORE"] = str(store_file)

    ctx = FakeContext()
    plugin = Plugin(context=ctx, config={})
    check("数据文件路径可重定向", str(plugin.store.path) == str(store_file), str(plugin.store.path))

    await plugin.initialize()

    print("\n[1] /rt add 建任务")
    ev = make_event("/rt add 早安播报 | 现在是 {time}，说句早安 -min 1 -max 2")
    reply = await run_cmd(plugin, ev)
    check("创建成功", "已创建任务" in reply, reply[:200])
    tasks = plugin.all_tasks()
    check("落库 1 个任务", len(tasks) == 1, str(tasks))
    tid = tasks[0]["id"]
    check("ID 由名称生成", tid.startswith("早安播报"), tid)
    check("提示词写入", "说句早安" in tasks[0]["prompt"], tasks[0]["prompt"])
    check("间隔写入", tasks[0]["interval_min"] == 60.0 and tasks[0]["interval_max"] == 120.0,
          f"{tasks[0]['interval_min']}/{tasks[0]['interval_max']}")
    state = plugin.store.get_state(tid)
    check("已排下次时间", bool(state.get("next_run_at")), str(state))
    nxt = state["next_run_at"]
    now = time.time()
    check("下次时间落在 1~2 分钟内", now + 55 <= nxt <= now + 125,
          f"{(nxt - now) / 60:.2f}min")

    print("\n[2] /rt list 与 /rt show")
    reply = await run_cmd(plugin, make_event("/rt list"))
    check("列表含任务名", "早安播报" in reply, reply[:300])
    check("列表含下次时间", "下次" in reply)
    reply = await run_cmd(plugin, make_event(f"/rt show {tid}"))
    check("详情含计划", "计划" in reply and "间隔" in reply or "分钟" in reply, reply[:300])

    print("\n[3] 时段/星期参数解析")
    reply = await run_cmd(
        plugin,
        make_event("/rt add 夜间 -min 5 -max 8 -win 22:00-02:00 -days 1-5 -p 夜间任务"),
    )
    check("夜间任务创建成功", "已创建任务" in reply, reply[:300])
    night = [t for t in plugin.all_tasks() if t["name"] == "夜间"][0]
    check("跨午夜时段", len(night["windows"]) == 1 and night["windows"][0][0].hour == 22,
          str(night["windows"]))
    check("星期过滤", night["days_of_week"] == {0, 1, 2, 3, 4}, str(night["days_of_week"]))

    print("\n[4] 参数错误处理")
    reply = await run_cmd(plugin, make_event("/rt add -min 5"))
    check("缺提示词有提示", "缺少提示词" in reply, reply[:200])
    reply = await run_cmd(plugin, make_event("/rt add 缺提示词 -min 5"))
    check("位置参数兜底成提示词", "已创建任务" in reply and "缺提示词" in reply, reply[:200])
    reply = await run_cmd(plugin, make_event("/rt add -start 2026-12-05 -end 2026-12-01 -p x"))
    check("起止倒置被拦", "开始时间必须早于结束时间" in reply, reply[:200])
    reply = await run_cmd(plugin, make_event("/rt add 坏时段 -p x -win 25:99-99:99"))
    check("坏时段被拦", "解析失败" in reply, reply[:200])
    # 清掉这条兜底任务，避免影响后面的静态配置测试
    for t in plugin.all_tasks():
        if t["name"] in ("缺提示词", "坏时段"):
            plugin.store.delete_task(t["id"])

    print("\n[5] /rt test 只算不跑")
    before = len(ctx.llm_calls)
    reply = await run_cmd(plugin, make_event(f"/rt test {tid}"))
    check("试算给出时间", "下一次会落在" in reply, reply[:200])
    check("试算未调模型", len(ctx.llm_calls) == before)

    print("\n[6] /rt run 立刻执行 + 主动推送")
    ctx.sent.clear()
    reply = await run_cmd(plugin, make_event(f"/rt run {tid}"))
    check("执行成功", "执行成功" in reply, reply[:300])
    check("模型被调用 1 次", len(ctx.llm_calls) == before + 1)
    check("结果推送出去", len(ctx.sent) == 1, str(ctx.sent[:2]))
    check("推送到当前会话", ctx.sent and ctx.sent[0][0] == ev.unified_msg_origin, str(ctx.sent[:1]))
    check("消息带模拟回复", "模拟回复" in ctx.sent[0][1] if ctx.sent else False,
          str(ctx.sent[:1]))
    check("提示词占位符已替换", "{time}" not in (ctx.llm_calls[-1]["prompt"] or ""),
          str(ctx.llm_calls[-1]["prompt"]))
    check("系统提示含定时说明", "定时任务" in (ctx.llm_calls[-1]["system"] or ""),
          str(ctx.llm_calls[-1]["system"])[:100])

    print("\n[7] 调度循环真的会自动触发")
    # 造一个 1 秒后就要触发的任务
    plugin.store.update_state(tid, next_run_at=time.time() + 1)
    plugin.store.save_state()
    ctx.sent.clear()
    calls_before = len(ctx.llm_calls)
    for _ in range(40):
        await asyncio.sleep(0.25)
        if len(ctx.llm_calls) > calls_before:
            break
    check("到点自动执行", len(ctx.llm_calls) > calls_before, str(len(ctx.llm_calls)))
    check("自动执行后重排", plugin.store.get_state(tid).get("next_run_at") is not None)
    check("自动执行推送消息", len(ctx.sent) >= 1, str(ctx.sent[:1]))
    check("调度执行计数 +1", plugin.store.get_state(tid).get("run_count", 0) == 1,
          str(plugin.store.get_state(tid).get("run_count")))
    check("手动执行不计入配额", plugin.store.get_state(tid).get("manual_count", 0) >= 1,
          str(plugin.store.get_state(tid).get("manual_count")))

    print("\n[8] pause / resume / next / del")
    reply = await run_cmd(plugin, make_event(f"/rt pause {tid}"))
    check("暂停提示", "已暂停" in reply, reply[:150])
    check("暂停后榜无时间", plugin.store.get_state(tid).get("next_run_at") is None)
    reply = await run_cmd(plugin, make_event(f"/rt resume {tid}"))
    check("恢复后有时间", plugin.store.get_state(tid).get("next_run_at") is not None, reply[:150])
    reply = await run_cmd(plugin, make_event(f"/rt next {tid}"))
    check("重掷成功", "重新掷点" in reply, reply[:150])
    reply = await run_cmd(plugin, make_event(f"/rt del {tid}"))
    check("删除成功", "已删除" in reply, reply[:150])
    check("删除后查不到", plugin.get_task(tid) is None)

    print("\n[9] 配置里的静态任务也能跑")
    await plugin.terminate()
    # 换一个干净的存储，只留配置任务，验证纯净的静态配置路径
    store_file.unlink(missing_ok=True)
    static_cfg = {
        "timezone": "Asia/Shanghai",
        "default_umo": "fake_platform:FriendMessage:12345",
        "tasks": [
            {
                "__template_key": "interval_random",
                "name": "配置任务",
                "enabled": True,
                "umo": "",
                "prompt": "配置提示词",
                "prompt_variants": "第一条\n第二条\n第三条",
                "interval_min_minutes": 10,
                "interval_max_minutes": 20,
                "active_windows": "09:00-18:00",
                "days_of_week": "1-5",
                "min_gap_minutes": 5,
                "max_runs": 0,
                "send_message": True,
                "use_agent_loop": False,
            }
        ],
    }
    ctx2 = FakeContext()
    cfg_plugin = Plugin(context=ctx2, config=static_cfg)
    await cfg_plugin.initialize()
    tasks = cfg_plugin.all_tasks()
    check("读到 1 个配置任务", len(tasks) == 1, str([t["name"] for t in tasks]))
    t = tasks[0]
    check("__template_key 被剔除", t["name"] == "配置任务", t.get("name"))
    check("随机提示词池解析为 3 条", len(t["prompt_variants"]) == 3, str(t["prompt_variants"]))
    check("默认会话回落", cfg_plugin.default_umo == "fake_platform:FriendMessage:12345")

    ctx2.sent.clear()
    rec = await cfg_plugin.runtime.run_task(t, reason="manual")
    check("配置任务手动跑通", rec.get("ok"), str(rec)[:300])
    check("配置任务用了随机提示词",
          rec.get("prompt") in ("第一条", "第二条", "第三条"), str(rec.get("prompt")))
    check("推送到默认会话", ctx2.sent and "12345" in ctx2.sent[0][0], str(ctx2.sent[:1]))
    await cfg_plugin.terminate()

    print("\n[10] 坏会话不炸")
    bad = {**t, "umo": "这不是合法会话"}
    rec = await cfg_plugin.runtime.run_task(bad, reason="manual")
    check("坏会话被记录为错误", not rec.get("ok") and "无法解析会话" in rec.get("error", ""),
          str(rec)[:200])

    print("\n[11] LLM 工具：智能体自己能建任务")
    ctx.sent.clear()
    out = await run_tool(plugin, "random_schedule_task", {
        "name": "工具建的任务",
        "prompt": "现在是 {time}，随便说句",
        "mode": "daily",
        "times_per_day": 2,
        "min_gap_minutes": 60,
        "active_windows": "10:00-20:00",
        "days_of_week": "1-5",
    })
    check("工具建任务成功", "已创建任务" in out, out[:300])
    tool_tasks = [t for t in plugin.all_tasks() if t["name"] == "工具建的任务"]
    check("任务真的落库", len(tool_tasks) == 1, str([t["name"] for t in plugin.all_tasks()]))
    if tool_tasks:
        tt = tool_tasks[0]
        check("工具传的 mode 生效", tt["mode"] == "daily", tt["mode"])
        check("工具传的时段生效", len(tt["windows"]) == 1 and tt["windows"][0][0].hour == 10,
              str(tt["windows"]))
        check("工具建的任务绑定当前会话", tt["umo"] == ev.unified_msg_origin, str(tt["umo"]))

        out = await run_tool(plugin, "random_schedule_list", {})
        check("工具能列任务", "工具建的任务" in out and "下次" in out, out[:200])

        out = await run_tool(plugin, "random_schedule_control", {
            "task_id": tt["id"], "action": "pause",
        })
        check("工具能暂停", "已暂停" in out, out[:150])
        check("暂停后无下次时间", plugin.store.get_state(tt["id"]).get("next_run_at") is None)

        out = await run_tool(plugin, "random_schedule_control", {
            "task_id": tt["id"], "action": "resume",
        })
        check("工具能恢复", "已恢复" in out, out[:150])

        out = await run_tool(plugin, "random_schedule_control", {
            "task_id": tt["id"], "action": "run_now",
        })
        check("工具能立刻执行", "已执行" in out, out[:200])
        check("立刻执行有推送", len(ctx.sent) >= 1, str(ctx.sent[:1]))

        out = await run_tool(plugin, "random_schedule_control", {
            "task_id": tt["id"], "action": "delete",
        })
        check("工具能删除", "已删除" in out, out[:150])

    out = await run_tool(plugin, "random_schedule_task", {"name": "x", "prompt": ""})
    check("工具拦空提示词", "创建失败" in out and "提示词" in out, out[:200])
    out = await run_tool(plugin, "random_schedule_control", {
        "task_id": "不存在", "action": "pause",
    })
    check("工具查不到任务有提示", "找不到任务" in out, out[:150])

    print("\n[12] 手动执行不改变既定计划")
    tid2, task2, err = plugin.create_task({
        "name": "计划稳定", "prompt": "测试", "interval_min_minutes": 60,
        "interval_max_minutes": 61, "umo": ev.unified_msg_origin,
    })
    check("建任务成功", not err and bool(tid2), err)
    before_next = plugin.store.get_state(tid2).get("next_run_at")
    await plugin.runtime.run_task(task2, reason="manual")
    after_next = plugin.store.get_state(tid2).get("next_run_at")
    check("手动执行后下次时间不变", before_next == after_next,
          f"{before_next} -> {after_next}")

    await plugin.terminate()
    store_file.unlink(missing_ok=True)

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("集成测试全部通过")
    return 0


async def run_tool(plugin, name: str, args: dict) -> str:
    """直接调 LLM 工具函数（绕过模型，验证工具逻辑本身）。"""
    fn = {
        "random_schedule_task": plugin.llm_create_task,
        "random_schedule_list": plugin.llm_list_tasks,
        "random_schedule_control": plugin.llm_control_task,
    }[name]
    ev = make_event("/noop")
    result = await fn(ev, **args)
    return str(result)


async def run_cmd(plugin, event) -> str:
    """跑一次 /rt 指令，收集所有纯文本回复。"""
    text = ""
    async for result in plugin.rt(event):
        for comp in getattr(result, "chain", []) or []:
            text += getattr(comp, "text", "") or ""
        text += getattr(result, "text", "") or ""
    return text


def make_event(text: str):
    from astrbot.api.event import AstrMessageEvent, MessageChain
    from astrbot.api.platform import AstrBotMessage, MessageMember, MessageType, PlatformMetadata
    from astrbot.core.message.components import Plain

    umo_platform = "aiocqhttp"
    session_id = "987654"

    class _Ev(AstrMessageEvent):
        async def send(self, message: MessageChain) -> None:
            self.sent_text = "".join(getattr(c, "text", "") for c in message.chain)

        async def send_streaming(self, generator, use_fallback=False):
            async for chain in generator:
                await self.send(chain)

    meta = PlatformMetadata(name=umo_platform, description="test", id=umo_platform)
    msg = AstrBotMessage()
    msg.type = MessageType.FRIEND_MESSAGE
    msg.self_id = "bot"
    msg.session_id = session_id
    msg.message_id = "1"
    msg.sender = MessageMember(user_id=session_id, nickname="测试者")
    msg.message = [Plain(text)]
    msg.message_str = text
    msg.raw_message = text
    msg.timestamp = int(time.time())
    ev = _Ev(text, msg, meta, session_id)
    ev.role = "admin"
    ev.is_at_or_wake_command = True
    ev.is_wake = True
    return ev


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130)
