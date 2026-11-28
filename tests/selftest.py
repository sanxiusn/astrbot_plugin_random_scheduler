# -*- coding: utf-8 -*-
"""离线自测：不依赖 AstrBot，直接跑 core 的调度算法。

用法： python selftest.py
"""

from __future__ import annotations

import importlib.util
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import PLUGIN_DIR  # noqa: E402

# core.py 是纯标准库的，可以脱离 AstrBot 单独加载（插件包 __init__ 会拉 astrbot）
_spec = importlib.util.spec_from_file_location("rt_core", PLUGIN_DIR / "core.py")
core = importlib.util.module_from_spec(_spec)
sys.modules["rt_core"] = core
_spec.loader.exec_module(core)

TZ = ZoneInfo("Asia/Shanghai")
FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


def ts(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp()


def show(t: float) -> str:
    return core.fmt_ts(t, TZ, with_year=True)


# --------------------------------------------------------------------------- #
print("\n[1] 时间解析")
check("2026-12-01", core.fmt_ts(core.parse_dt("2026-12-01", TZ), TZ, True) == "2026-12-01 00:00:00")
check("2026-12-01 08:30", core.fmt_ts(core.parse_dt("2026-12-01 08:30", TZ), TZ, True) == "2026-12-01 08:30:00")
check("end_of_day", core.fmt_ts(core.parse_dt("2026-12-01", TZ, True), TZ, True) == "2026-12-01 23:59:59")
check("08:30 今天", core.dt_of(core.parse_dt("08:30", TZ), TZ).hour == 8)
check("空值", core.parse_dt("", TZ) is None)

print("\n[2] 时段解析")
w = core.parse_windows("08:00-12:00,14:00-23:30")
check("两段", len(w) == 2, str(w))
check("08:00 在内", core.in_windows(datetime(2026, 1, 1, 8, 0, tzinfo=TZ), w))
check("13:00 不在内", not core.in_windows(datetime(2026, 1, 1, 13, 0, tzinfo=TZ), w))
check("23:00 在内", core.in_windows(datetime(2026, 1, 1, 23, 0, tzinfo=TZ), w))
cross = core.parse_windows("22:00-02:00")
check("跨午夜 23:00", core.in_windows(datetime(2026, 1, 1, 23, 0, tzinfo=TZ), cross))
check("跨午夜 01:00", core.in_windows(datetime(2026, 1, 1, 1, 0, tzinfo=TZ), cross))
check("跨午夜 12:00 外", not core.in_windows(datetime(2026, 1, 1, 12, 0, tzinfo=TZ), cross))
check("空 => 全天", len(core.parse_windows("")) == 1)

print("\n[3] 星期解析")
check("1-5", core.parse_days("1-5") == {0, 1, 2, 3, 4}, str(core.parse_days("1-5")))
check("6,7", core.parse_days("6,7") == {5, 6})
check("周一,周三", core.parse_days("周一,周三") == {0, 2})
check("mon", core.parse_days("mon") == {0})
check("空 => 不限", core.parse_days("") is None)

print("\n[4] interval 模式：取值必然落在区间与时段内，且分布铺开")
task = core.normalize_task(
    {
        "name": "测间隔",
        "mode": "interval",
        "interval_min_minutes": 20,
        "interval_max_minutes": 120,
        "active_windows": "08:00-12:00,14:00-22:00",
        "days_of_week": "1-5",
    },
    TZ,
)
rng = random.Random(20261128)
now = ts("2026-11-30 09:00")  # 周一
bad, samples = 0, []
for _ in range(400):
    t, _ = core.compute_next_run(task, {}, now, TZ, rng)
    if t is None:
        bad += 1
        continue
    samples.append(t)
    if not (now + 20 * 60 - 1 <= t <= now + 120 * 60 + 1):
        print("    越界:", show(t))
        bad += 1
    elif not core.in_windows(core.dt_of(t, TZ), task["windows"]):
        print("    出窗:", show(t))
        bad += 1
    elif core.dt_of(t, TZ).weekday() not in task["days_of_week"]:
        print("    错日:", show(t))
        bad += 1
check("400 次全部合法", bad == 0, f"bad={bad}")
spread = max(samples) - min(samples)
check("分布有铺开（跨度>50分钟）", spread > 3000, f"spread={spread/60:.1f}min")
check("不总是同一个值", len({round(s / 60) for s in samples}) > 50)

print("\n[5] interval 模式：区间内没有允许时段时，顺延到下一个窗口内随机")
late = core.normalize_task(
    {"name": "夜间", "interval_min_minutes": 5, "interval_max_minutes": 10, "active_windows": "22:00-23:00"},
    TZ,
)
t, _ = core.compute_next_run(late, {}, ts("2026-12-01 03:00"), TZ, rng)
check("从凌晨顺延到 22 点后", t is not None and core.dt_of(t, TZ).hour >= 22, show(t) if t else "None")

print("\n[6] daily 模式：每天 N 次、互不重复、间隔达标、全部在窗口内")
daily = core.normalize_task(
    {
        "name": "每日三次",
        "mode": "daily",
        "times_per_day": 3,
        "min_gap_minutes": 90,
        "active_windows": "09:00-21:00",
    },
    TZ,
)
_, patch = core.compute_next_run(daily, {}, ts("2026-12-01 00:00"), TZ, rng)
slots = patch.get("day_slots") or []
check("排出 3 个时刻", len(slots) == 3, str([show(s) for s in slots]))
check("都在 9-21 点", all(9 <= core.dt_of(s, TZ).hour < 21 for s in slots))
gaps = [b - a for a, b in zip(slots, slots[1:])]
check("相邻间隔 >= 90 分", all(g >= 90 * 60 for g in gaps), str([round(g / 60) for g in gaps]))
check("严格递增", slots == sorted(slots))

print("\n[7] daily 模式：跑完当天剩余时刻后跳到明天")
state = {"day_key": core.dt_of(slots[0], TZ).date().isoformat(), "day_slots": slots}
after_first = slots[0] + 1
t2, patch2 = core.compute_next_run(daily, state, after_first, TZ, rng)
check("下一个是当天第二个", t2 == slots[1], f"{show(t2)} vs {show(slots[1])}")
state2 = {**state, **patch2}
t3, patch3 = core.compute_next_run(daily, state2, slots[2] + 1, TZ, rng)
check("第二次跨天", t3 is not None and core.dt_of(t3, TZ).date() > core.dt_of(slots[2], TZ).date(), show(t3) if t3 else "None")

print("\n[8] 边界条件")
check("end_at 之后不再触发",
      core.compute_next_run({**task, "end_ts": ts("2026-11-30 09:01")}, {}, ts("2026-11-30 09:00"), TZ, rng)[0] is None)
check("start_at 之前不外泄",
      (lambda r: r[0] is not None and r[0] >= ts("2026-12-05 00:00"))(
          core.compute_next_run({**task, "start_ts": ts("2026-12-05 00:00")}, {}, ts("2026-11-30 09:00"), TZ, rng)))
check("max_runs 用尽后停止",
      core.compute_next_run({**task, "max_runs": 3}, {"run_count": 3}, ts("2026-11-30 09:00"), TZ, rng)[0] is None)
check("disabled 不触发",
      core.compute_next_run({**task, "enabled": False}, {}, ts("2026-11-30 09:00"), TZ, rng)[0] is None)
check("paused 不触发",
      core.compute_next_run(task, {"paused": True}, ts("2026-11-30 09:00"), TZ, rng)[0] is None)
check("空星期集合视为不限",
      core.compute_next_run({**task, "days_of_week": set()}, {}, ts("2026-11-30 09:00"), TZ, rng)[0] is not None)

print("\n[9] 提示词随机与占位符")
pt = {**task, "prompt": "默认", "prompt_variants": ["A {time}", "B {date}", "C {weekday}"]}
picked = {core.random_prompt(pt, now, TZ, rng) for _ in range(200)}
check("三条都能抽到", len(picked) == 3, str(picked))
check("占位符已替换", all("{" not in p for p in picked), str(picked))

print("\n[10] 归一化与指纹")
n1 = core.normalize_task({"name": "x", "interval_min_minutes": "40", "interval_max_minutes": ""}, TZ)
check("字符串数字", n1["interval_min"] == 2400.0 and n1["interval_max"] == 10800.0,
      f"{n1['interval_min']}/{n1['interval_max']}")
check("指纹稳定", core.task_signature(n1) == core.task_signature(dict(n1)))
check("参数变了指纹变", core.task_signature(n1) != core.task_signature({**n1, "interval_max": 9999.0}))

print("\n[11] 汇总描述")
desc = core.describe_task(n1, TZ)
check("描述含间隔和时段", "分钟" in desc and "时段" in desc, desc)

print("\n" + "=" * 60)
if FAILS:
    print(f"失败 {len(FAILS)} 项：{FAILS}")
    sys.exit(1)
print("全部通过")
