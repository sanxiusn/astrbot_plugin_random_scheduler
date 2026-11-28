# -*- coding: utf-8 -*-
"""面板后端接口测试：直接调用 DashboardApi 的 handler，验证读写与校验。

不需要浏览器，也不需要 Dashboard —— 用一个假的 request 上下文喂进
astrbot.api.web.request 的 contextvar，走真实的请求解析路径。

用法：
  python test_dashboard.py "path/to/AstrBot/backend/app"
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from starlette.datastructures import Headers, QueryParams

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import isolate_astrbot_root  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/

ASTRBOT_APP = Path(
    os.environ.get("ASTRBOT_APP")
    or (sys.argv[1] if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else r"E:\AstrBot\backend\app")
)
if not (ASTRBOT_APP / "astrbot").is_dir():
    print(f"[skip] 没找到 AstrBot 源码目录：{ASTRBOT_APP}")
    sys.exit(2)
sys.path.insert(0, str(ASTRBOT_APP))

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


# --------------------------------------------------------------------------- #
# 假请求上下文
# --------------------------------------------------------------------------- #
class FakeURL:
    def __init__(self, qs: str):
        self.query = qs
        self.path = "/api/v1/plugins/extensions/astrbot_plugin_random_scheduler/test"
        self.scheme = "http"
        self.netloc = "127.0.0.1"

    def __str__(self):
        return f"{self.scheme}://{self.netloc}{self.path}" + (f"?{self.query}" if self.query else "")


class FakeClient:
    host = "127.0.0.1"
    port = 12345


class FakeStarletteRequest:
    """模拟 Starlette Request 中 PluginRequest 真正会用到的那几个属性/方法。"""

    def __init__(self, qs: str, body: bytes, method: str):
        self.method = method
        self.url = FakeURL(qs)
        self.headers = Headers({"content-type": "application/json"})
        self.cookies = {}
        self.client = FakeClient()
        self.path_params = {}
        self.query_params = QueryParams(qs)
        self.scope = {"type": "http", "method": method, "path": self.url.path}
        self._body = body

    async def body(self):
        return self._body

    async def json(self):
        """PluginRequest.json() 会直接转发到这里；解析失败要抛异常。"""
        if not self._body:
            raise ValueError("empty body")
        return json.loads(self._body.decode("utf-8"))

    async def form(self):
        raise RuntimeError("form 在测试里不支持")


async def call(api, handler_name: str, query=None, body=None, method="GET"):
    """在请求上下文里执行一个 handler，返回 (status, json)。"""
    from astrbot.api.web import PluginRequest, bind_request_context

    body = b"" if body is None else json.dumps(body).encode("utf-8")
    qs = urlencode(query or {}, doseq=True)
    raw = FakeStarletteRequest(qs, body, method)
    req = PluginRequest(
        raw,
        path_params={},
        plugin_name="astrbot_plugin_random_scheduler",
        username="tester",
    )
    handler = getattr(api, handler_name)
    with bind_request_context(req):
        resp = await handler()
    payload = json.loads(resp.body.decode("utf-8")) if resp.body else {}
    return resp.status_code, payload


# --------------------------------------------------------------------------- #
async def main() -> int:
    import astrbot  # noqa: F401

    print(f"\nAstrBot {astrbot.__version__}")

    store_file = Path(tempfile.gettempdir()) / f"rt_dashboard_{os.getpid()}.json"
    store_file.unlink(missing_ok=True)
    os.environ["RANDOM_SCHED_STORE"] = str(store_file)

    sys.path.insert(0, str(HERE))
    import test_integration as ti  # 复用假 Context 与事件构造

    pkg = ti.load_plugin_pkg()
    Plugin = pkg.RandomSchedulerPlugin
    ctx = ti.FakeContext()
    plugin = Plugin(context=ctx, config={})
    await plugin.initialize()

    from astrbot_plugin_random_scheduler.api import DashboardApi

    api = DashboardApi(plugin)

    print("\n[1] 路由注册")
    routes = api.routes()
    check("注册 7 个接口", len(routes) == 7, str([r[0] for r in routes]))
    for route, _handler, methods, _desc in routes:
        check(f"  {route} 带插件名前缀",
              route.startswith("/astrbot_plugin_random_scheduler/"), route)
        check(f"  {route} 只用 GET/POST",
              all(m in ("GET", "POST") for m in methods), str(methods))
    check("插件侧已挂上接口", plugin._api is not None)

    print("\n[2] overview 空状态")
    status, body = await call(api, "overview")
    check("200", status == 200, str(status))
    check("任务数 0", body.get("task_count") == 0, str(body))
    check("带时区", bool(body.get("timezone")), str(body.get("timezone")))
    check("带服务器时间", bool(body.get("server_time")))
    check("调度器运行中", body.get("scheduler_running") is True)

    print("\n[3] 通过面板创建任务")
    raw = {
        "name": "面板任务",
        "umo": "aiocqhttp:FriendMessage:123456",
        "prompt": "现在是 {time}，说句话",
        "mode": "interval",
        "interval_min_minutes": 20,
        "interval_max_minutes": 40,
        "active_windows": "09:00-22:00",
        "days_of_week": "1-5",
        "send_message": True,
    }
    status, body = await call(api, "save_task", body={"raw": raw}, method="POST")
    check("200", status == 200, str(body))
    check("created=True", body.get("created") is True, str(body)[:200])
    tid = body.get("id")
    check("返回了 id", bool(tid), str(tid))
    check("返回任务视图", bool(body.get("task")), str(body.get("task"))[:100])

    print("\n[4] 列表能看到它")
    status, body = await call(api, "list_tasks")
    tasks = body.get("tasks") or []
    check("列表 1 条", len(tasks) == 1, str([t.get("name") for t in tasks]))
    t = tasks[0]
    check("名称正确", t.get("name") == "面板任务", str(t.get("name")))
    check("有下次触发时间", bool(t.get("next_run_at")), str(t.get("next_run_at")))
    check("落点在工作日时段内", _in_window(t.get("next_run_at"), plugin), str(t.get("next_run_text")))
    check("raw 字段齐全", "interval_min_minutes" in t.get("raw", {}), str(list(t.get("raw", {}))[:5]))
    check("raw 还原分钟数", t["raw"]["interval_min_minutes"] == 20, str(t["raw"].get("interval_min_minutes")))
    check("raw 还原时段", t["raw"]["active_windows"] == "09:00-22:00", str(t["raw"].get("active_windows")))
    check("raw 还原星期", t["raw"]["days_of_week"] == "1,2,3,4,5", str(t["raw"].get("days_of_week")))

    print("\n[5] 详情 + 执行记录字段")
    status, body = await call(api, "get_task", query={"id": tid})
    check("200", status == 200, str(status))
    check("含 runs 字段", "runs" in body, str(list(body))[:120])
    check("含最后错误字段", "last_error" in body)

    print("\n[6] 编辑任务")
    status, body = await call(
        api, "save_task",
        body={"id": tid, "raw": {**raw, "interval_min_minutes": 5, "interval_max_minutes": 6}},
        method="POST",
    )
    check("200", status == 200, str(body))
    check("created=False", body.get("created") is False, str(body)[:150])
    status, body = await call(api, "get_task", query={"id": tid})
    check("间隔已更新", body["raw"]["interval_min_minutes"] == 5, str(body["raw"].get("interval_min_minutes")))
    nxt = body.get("next_run_at")
    check("改完重排了下次时间", bool(nxt))
    # 注意：若当前不在「工作日 09:00-22:00」内，合法结果就是顺延到下一个窗口，
    # 所以这里验证的是「落在允许窗口内」，而不是「一定在 5~6 分钟内」。
    check("新落点仍在允许窗口内", _in_window(nxt, plugin), str(body.get("next_run_text")))
    if _in_window(_now(plugin), plugin):
        check("在窗口内时确实按 5~6 分钟排",
              4.5 * 60 <= (nxt - _now(plugin)) <= 6.5 * 60,
              f"{(nxt - _now(plugin)) / 60:.2f} 分钟")
    else:
        print("       （当前不在允许时段内，已正确顺延到下一个窗口）")

    print("\n[7] 参数校验")
    status, body = await call(api, "save_task", body={"raw": {**raw, "prompt": "", "prompt_variants": ""}}, method="POST")
    check("空提示词被拦", status == 400 and "提示词" in body.get("message", ""), str(body))

    status, body = await call(api, "save_task", body={"raw": {**raw, "active_windows": "25:99-99:99"}}, method="POST")
    check("坏时段被拦", status == 400, str(body)[:150])

    status, body = await call(api, "save_task", body={"raw": {**raw, "start_at": "2027-06-01", "end_at": "2027-01-01"}}, method="POST")
    check("起止倒置被拦", status == 400 and "早于" in body.get("message", ""), str(body))

    status, body = await call(api, "save_task", body={"raw": {**raw, "interval_min_minutes": 90, "interval_max_minutes": 10}}, method="POST")
    check("最长<最短被拦", status == 400, str(body)[:150])

    status, body = await call(api, "save_task", body={"raw": {**raw, "umo": ""}}, method="POST")
    check("空会话被拦", status == 400 and "会话" in body.get("message", ""), str(body))

    status, body = await call(api, "get_task", query={"id": "不存在的任务"})
    check("不存在的任务 404", status == 404, str(status))

    print("\n[8] 数值越界自动收敛（不报错）")
    status, body = await call(
        api, "save_task",
        body={"raw": {**raw, "name": "越界测试", "times_per_day": 99999, "max_runs": -5}},
        method="POST",
    )
    check("越界值被收敛而非报错", status == 200, str(body)[:200])
    if status == 200:
        status2, detail = await call(api, "get_task", query={"id": body["id"]})
        check("times_per_day 收敛到 144",
              detail["raw"]["times_per_day"] == 144, str(detail["raw"].get("times_per_day")))
        check("max_runs 收敛到 0",
              detail["raw"]["max_runs"] == 0, str(detail["raw"].get("max_runs")))
        await call(api, "task_action", body={"id": body["id"], "action": "delete"}, method="POST")

    print("\n[9] 任务操作")
    status, body = await call(api, "task_action", body={"id": tid, "action": "pause"}, method="POST")
    check("暂停成功", status == 200 and body.get("paused") is True, str(body))
    status, body = await call(api, "get_task", query={"id": tid})
    check("暂停后无下次时间", body.get("next_run_at") is None, str(body.get("next_run_at")))

    status, body = await call(api, "task_action", body={"id": tid, "action": "resume"}, method="POST")
    check("恢复成功", status == 200, str(body))
    status, body = await call(api, "get_task", query={"id": tid})
    check("恢复后有下次时间", bool(body.get("next_run_at")))

    status, body = await call(api, "task_action", body={"id": tid, "action": "reroll"}, method="POST")
    check("重掷成功", status == 200, str(body))

    status, body = await call(api, "task_action", body={"id": tid, "action": "disable"}, method="POST")
    check("停用成功", status == 200, str(body))
    status, body = await call(api, "get_task", query={"id": tid})
    check("停用后 enabled=False", body.get("enabled") is False, str(body.get("enabled")))
    await call(api, "task_action", body={"id": tid, "action": "enable"}, method="POST")

    status, body = await call(api, "task_action", body={"id": tid, "action": "run_now"}, method="POST")
    check("立刻执行返回 started", status == 200 and body.get("started") is True, str(body))
    check("立刻执行不阻塞请求", status == 200)
    # 等后台任务跑完，避免影响后续清理
    for _ in range(40):
        if not plugin.is_running_manually(tid):
            break
        await asyncio.sleep(0.2)
    check("后台执行最终结束", not plugin.is_running_manually(tid))
    check("执行结果已推送", len(ctx.sent) >= 1, str(ctx.sent[:1]))

    status, body = await call(api, "task_action", body={"id": tid, "action": "乱写"}, method="POST")
    check("未知操作 400", status == 400, str(body))

    print("\n[10] 试算接口")
    status, body = await call(
        api, "preview",
        body={"raw": {**raw, "interval_min_minutes": 30, "interval_max_minutes": 60}},
        method="POST",
    )
    check("200", status == 200, str(body)[:150])
    check("给出多个样本", len(body.get("samples") or []) >= 2, str(len(body.get("samples") or [])))
    check("样本都在时段内",
          all(_in_window(s["at"], plugin) for s in body["samples"]),
          str([s["text"] for s in body["samples"]]))
    check("带计划描述", bool(body.get("schedule")), str(body.get("schedule"))[:80])

    # daily 模式试算应一次给出当天多个时刻
    status, body = await call(
        api, "preview",
        body={"raw": {**raw, "mode": "daily", "times_per_day": 3, "min_gap_minutes": 60}},
        method="POST",
    )
    check("daily 试算给多个时刻", len(body.get("samples") or []) >= 2, str(len(body.get("samples") or [])))

    status, body = await call(
        api, "preview",
        body={"raw": {**raw, "end_at": "2020-01-01"}},
        method="POST",
    )
    check("过期结束时间给出空原因", not body.get("samples") and bool(body.get("empty_reason")),
          str(body)[:150])

    print("\n[11] meta 接口")
    status, body = await call(api, "meta")
    check("200", status == 200, str(status))
    check("含模式列表", len(body.get("modes") or []) == 2, str(body.get("modes")))
    check("含已知会话", isinstance(body.get("known_umos"), list), str(body.get("known_umos")))
    check("含时区", bool(body.get("timezone")), str(body.get("timezone")))

    print("\n[12] 静态任务不可通过面板删除")
    # 换一个干净的存储文件，否则会读到上一段测试创建的运行时任务
    static_store = Path(tempfile.gettempdir()) / f"rt_dashboard_static_{os.getpid()}.json"
    static_store.unlink(missing_ok=True)
    os.environ["RANDOM_SCHED_STORE"] = str(static_store)

    static_plugin = Plugin(
        context=ti.FakeContext(),
        config={"tasks": [{
            "__template_key": "interval_random",
            "name": "配置任务X",
            "umo": "aiocqhttp:FriendMessage:999",
            "prompt": "配置提示词",
            "interval_min_minutes": 10,
            "interval_max_minutes": 20,
        }]},
    )
    await static_plugin.initialize()
    static_tid = static_plugin.all_tasks()[0]["id"]
    api2 = DashboardApi(static_plugin)
    status, body = await call(api2, "task_action", body={"id": static_tid, "action": "delete"}, method="POST")
    check("静态任务删除被拒", status == 400 and "配置" in body.get("message", ""), str(body))
    status, body = await call(api2, "list_tasks")
    check("静态任务可被列出", len(body.get("tasks") or []) == 1, str(len(body.get("tasks") or [])))
    check("静态任务标记来源", body["tasks"][0].get("source") == "config", str(body["tasks"][0].get("source")))
    await static_plugin.terminate()
    static_store.unlink(missing_ok=True)
    os.environ["RANDOM_SCHED_STORE"] = str(store_file)

    print("\n[13] 删除后列表为空")
    status, body = await call(api, "task_action", body={"id": tid, "action": "delete"}, method="POST")
    check("删除成功", status == 200, str(body))
    status, body = await call(api, "list_tasks")
    check("列表已空", len(body.get("tasks") or []) == 0, str(len(body.get("tasks") or [])))

    await plugin.terminate()
    store_file.unlink(missing_ok=True)

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("面板接口测试全部通过")
    return 0


def _now(plugin) -> float:
    from astrbot_plugin_random_scheduler import core

    return core.now_ts(plugin.tz)


def _in_window(ts, plugin) -> bool:
    """落点必须在 09:00-22:00 且周一至周五。"""
    if not ts:
        return False
    from astrbot_plugin_random_scheduler import core

    dt = core.dt_of(ts, plugin.tz)
    if not (9 <= dt.hour < 22):
        return False
    return dt.weekday() in {0, 1, 2, 3, 4}


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
