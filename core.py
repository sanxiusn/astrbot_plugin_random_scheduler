# -*- coding: utf-8 -*-
"""随机定时任务 —— 调度核心（纯标准库，可离线单测）。

设计目标
--------
1. **任意频率**：
   - ``interval`` 模式：每次执行结束后，在 [最小间隔, 最大间隔] 内均匀随机取下一次时间。
   - ``daily`` 模式：每天在允许时段内随机撒 N 个互不重复的时刻（可设最小间隔防扎堆）。
2. **任意某段时间到某段时间**：
   - ``start_at`` / ``end_at``：绝对起止区间（可只写一头），支持 "2026-12-01"、"12-01 08:30"、"08:30"。
   - ``active_windows``：每日允许时段，如 "08:00-12:00,14:00-23:30"，支持跨午夜 "22:00-02:00"。
   - ``days_of_week``：星期过滤，如 "1-5" / "mon,wed" / "周一,周三"。
3. 所有取点都保证落在允许区间内，且不与本次计划的其它点撞车（min_gap）。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from datetime import date, datetime, time, timedelta

FULL_DAY = ((time(0, 0), time(23, 59, 59)),)
"""未配置 active_windows 时的默认全天时段。"""

_WIN_RE = re.compile(
    r"^(\d{1,2})(?::(\d{1,2}))?(?::(\d{1,2}))?\s*(?:-|~|—|–|至|到)\s*"
    r"(\d{1,2})(?::(\d{1,2}))?(?::(\d{1,2}))?$"
)

_DAY_NAMES = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2, "thu": 3, "thur": 3, "thurs": 3,
    "thursday": 3, "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
    "周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4,
    "周六": 5, "周日": 6, "周天": 6,
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
}

_WEEKDAY_CN = ("一", "二", "三", "四", "五", "六", "日")


# --------------------------------------------------------------------------- #
# 时间工具
# --------------------------------------------------------------------------- #
def dt_of(ts: float, tz=None) -> datetime:
    if tz is not None:
        return datetime.fromtimestamp(ts, tz)
    return datetime.fromtimestamp(ts)


def now_ts(tz=None) -> float:
    if tz is not None:
        return datetime.now(tz).timestamp()
    return datetime.now().timestamp()


def fmt_ts(ts: float | None, tz=None, with_year: bool = False) -> str:
    if ts is None:
        return "—"
    d = dt_of(ts, tz)
    return d.strftime("%Y-%m-%d %H:%M:%S" if with_year else "%m-%d %H:%M:%S")


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d}天")
    if h:
        parts.append(f"{h}小时")
    if m:
        parts.append(f"{m}分")
    if s and not parts:
        parts.append(f"{s}秒")
    return "".join(parts) or "0秒"


def parse_dt(raw, tz=None, end_of_day: bool = False) -> float | None:
    """解析人写的时间；失败返回 None。

    支持：``2026-12-01``、``2026-12-01 08:30``、``2026/12/01 08:30``、
    ``12-01 08:30``、``12-01``、``08:30``、``20261201``。
    只写日期且 ``end_of_day=True`` 时取当天 23:59:59（用于结束时间）。
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s in ("-", "无", "none", "null"):
        return None
    s = s.replace("T", " ").replace("年", "-").replace("月", "-").replace("日", " ")
    s = re.sub(r"\s+", " ", s).strip()

    now = dt_of(now_ts(tz), tz)
    date_only_fmts = {"%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%m-%d", "%m/%d"}
    fmts = (
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M", "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d",
        "%m-%d %H:%M", "%m/%d %H:%M", "%m-%d", "%m/%d", "%H:%M",
    )
    for fmt in fmts:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if fmt in ("%m-%d", "%m/%d", "%m-%d %H:%M", "%m/%d %H:%M"):
            dt = dt.replace(year=now.year)
        elif fmt == "%H:%M":
            dt = datetime.combine(now.date(), dt.time())
        if fmt in date_only_fmts and end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59)
        if tz is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.timestamp()
    return None


def parse_windows(raw) -> tuple[tuple[time, time], ...]:
    """解析每日允许时段；空值 => 全天。跨午夜时段（22:00-02:00）原样保留。"""
    if raw is None or not str(raw).strip():
        return FULL_DAY
    out = []
    text = str(raw).strip()
    text = text.replace("全天", "").replace("all", "").replace("ALL", "")
    for part in re.split(r"[,;，；、\s]+", text):
        if not part:
            continue
        m = _WIN_RE.match(part)
        if not m:
            continue
        try:
            a = time(int(m.group(1)), int(m.group(2) or 0), min(int(m.group(3) or 0), 59))
            b = time(int(m.group(4)), int(m.group(5) or 0), min(int(m.group(6) or 0), 59))
        except ValueError:
            continue
        if a == b:
            b = time(23, 59, 59)
        out.append((a, b))
    return tuple(out) or FULL_DAY


def parse_days(raw) -> set[int] | None:
    """解析星期过滤，返回 Python weekday 集合（周一=0）。空 => 不限制。"""
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s or s in ("*", "all", "每天", "全周", "不限"):
        return None
    picked: set[int] = set()
    for part in re.split(r"[,;，；\s]+", s):
        if not part:
            continue
        if "-" in part or "~" in part:
            lo, _, hi = re.split(r"([-~])", part, maxsplit=1)
            try:
                a, b = int(lo), int(hi)
            except ValueError:
                continue
            if 1 <= a <= 7 and 1 <= b <= 7:
                for n in range(a, b + 1):
                    picked.add((n - 1) % 7)
            continue
        if part.isdigit():
            n = int(part)
            if n == 0:
                picked.add(6)
            elif 1 <= n <= 7:
                picked.add(n - 1)
            continue
        if part in _DAY_NAMES:
            picked.add(_DAY_NAMES[part])
    return picked or None


def days_text(dow) -> str:
    if not dow:
        return "每天"
    ordered = sorted(set(dow))
    if len(ordered) == 7:
        return "每天"
    return "周" + "、".join(_WEEKDAY_CN[i] for i in ordered)


def weekday_ok(day: date, dow: set[int] | None) -> bool:
    return True if not dow else day.weekday() in dow


def in_windows(dt: datetime, windows) -> bool:
    t = dt.time()
    for a, b in windows:
        if a <= b:
            if a <= t <= b:
                return True
        elif t >= a or t <= b:
            return True
    return False


def day_segments(day: date, windows, tz=None) -> list[tuple[float, float]]:
    """某一天所有允许时段对应的 (起, 止) epoch 区间；跨午夜段延伸到次日。"""
    base = datetime.combine(day, time(0, 0))
    if tz is not None:
        base = base.replace(tzinfo=tz)
    segs: list[tuple[float, float]] = []
    for a, b in windows:
        s = base.replace(hour=a.hour, minute=a.minute, second=min(a.second, 59))
        e = base.replace(hour=b.hour, minute=b.minute, second=min(b.second, 59))
        if a > b:
            e += timedelta(days=1)
        if e <= s:
            e = s + timedelta(seconds=60)
        segs.append((s.timestamp(), e.timestamp()))
    segs.sort()
    return segs


def segments_between(lo: float, hi: float, windows, tz=None, dow=None,
                     horizon_days: int = 40) -> list[tuple[float, float]]:
    """[lo, hi] 与「允许时段 ∩ 允许星期」的交集区间列表。"""
    lo, hi = float(lo), float(hi)
    if hi <= lo:
        return []
    out: list[tuple[float, float]] = []
    day0 = dt_of(lo, tz).date()
    last_day = dt_of(hi, tz).date()
    day = day0
    guard = 0
    while day <= last_day + timedelta(days=1) and guard <= horizon_days + 2:
        guard += 1
        if weekday_ok(day, dow):
            for s, e in day_segments(day, windows, tz):
                a, b = max(s, lo), min(e, hi)
                if b > a:
                    out.append((a, b))
        day += timedelta(days=1)
    out.sort()
    return out


def segment_of(ts: float, windows, tz=None) -> tuple[float, float] | None:
    d = dt_of(ts, tz)
    for s, e in day_segments(d.date(), windows, tz):
        if s <= ts < e:
            return s, e
    return None


def advance_to_window(ts: float, windows, tz=None, dow=None,
                      horizon_days: int = 40) -> float | None:
    """从 ts 起（含）找第一个落在允许时段且星期允许的时刻。"""
    d = dt_of(ts, tz).date()
    for i in range(horizon_days + 1):
        day = d + timedelta(days=i)
        if not weekday_ok(day, dow):
            continue
        for s, e in day_segments(day, windows, tz):
            if e <= ts:
                continue
            return max(s, ts)
    return None


def pick_interval_time(now: float, imin: float, imax: float, windows, tz=None,
                       dow=None, rng: random.Random | None = None) -> float | None:
    """interval 模式取点：优先在 [now+imin, now+imax] ∩ 允许时段的长度上均匀采样。"""
    rng = rng or random.Random()
    imin = max(1.0, float(imin))
    imax = max(imin, float(imax))
    lo, hi = now + imin, now + imax

    segs = segments_between(lo, hi, windows, tz, dow)
    total = sum(b - a for a, b in segs)
    if total > 1.0:
        r = rng.uniform(0.0, total)
        acc = 0.0
        for a, b in segs:
            length = b - a
            if r <= acc + length:
                return a + (r - acc)
            acc += length
        return segs[-1][1] - 1.0
    if segs:
        return segs[0][0]

    # 该区间内没有允许时段：退到下一个允许时段的开头，再在其内部随机
    anchor = advance_to_window(lo, windows, tz, dow)
    if anchor is None:
        return None
    seg = segment_of(anchor, windows, tz)
    span_end = min(seg[1], anchor + (hi - lo)) if seg else anchor + 60.0
    if span_end <= anchor:
        return anchor
    return anchor + rng.uniform(0.0, span_end - anchor)


def plan_day_slots(day: date, windows, tz, times: int, min_gap: float,
                   rng: random.Random, lo_ts: float | None = None,
                   hi_ts: float | None = None) -> list[float]:
    """在某天的允许时段里随机撒 times 个时刻，两两间隔 >= min_gap。"""
    times = max(0, int(times))
    if times <= 0:
        return []
    segs = day_segments(day, windows, tz)
    if lo_ts is not None:
        segs = [(max(s, lo_ts), e) for s, e in segs if e > lo_ts]
    if hi_ts is not None:
        segs = [(s, min(e, hi_ts)) for s, e in segs if s < hi_ts]
    segs = [(s, e) for s, e in segs if e - s >= 2.0]
    if not segs:
        return []
    total = sum(e - s for s, e in segs)
    if min_gap > 0 and times > 1:
        usable = total - (times - 1) * min_gap
        if usable <= 0:
            # 时段太窄，退化为均分
            min_gap = 0.0

    def _sample() -> float:
        r = rng.uniform(0.0, total)
        acc = 0.0
        for s, e in segs:
            length = e - s
            if r <= acc + length:
                return s + (r - acc)
            acc += length
        return segs[-1][1] - 1.0

    slots: list[float] = []
    for _ in range(times):
        for _attempt in range(120):
            p = _sample()
            if all(abs(p - q) >= min_gap for q in slots):
                slots.append(p)
                break
        else:
            # 实在放不下就放弃剩余名额，避免死循环
            break
    return sorted(slots)


# --------------------------------------------------------------------------- #
# 任务归一化
# --------------------------------------------------------------------------- #
def _to_float(raw: dict, key: str, default: float) -> float:
    v = raw.get(key, None)
    if v is None or v == "":
        return float(default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def _to_int(raw: dict, key: str, default: int) -> int:
    return int(_to_float(raw, key, float(default)))


def _truthy(raw: dict, key: str, default: bool) -> bool:
    v = raw.get(key, default)
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", "y", "是", "开"):
        return True
    if s in ("0", "false", "no", "off", "n", "否", "关"):
        return False
    return default


_TASK_DEFAULTS = {
    "mode": "interval",
    "interval_min_minutes": 60.0,
    "interval_max_minutes": 180.0,
    "times_per_day": 2,
    "min_gap_minutes": 30.0,
    "active_windows": "",
    "days_of_week": "",
    "start_at": "",
    "end_at": "",
    "max_runs": 0,
    "prefix": "",
    "send_message": True,
    "use_agent_loop": False,
}


def normalize_task(raw: dict, tz=None, source: str = "config", index: int = 0,
                   defaults: dict | None = None) -> dict:
    """把配置/指令里的原始任务整理成调度器内部结构。"""
    merged = dict(_TASK_DEFAULTS)
    if defaults:
        merged.update({k: v for k, v in defaults.items() if v is not None})
    merged.update({k: v for k, v in (raw or {}).items() if v is not None})

    name = str(merged.get("name") or "").strip() or f"任务{index + 1}"
    mode_raw = str(merged.get("mode") or "interval").strip().lower()
    mode = "daily" if mode_raw in ("daily", "day", "quota", "每天", "每日", "每日次数") else "interval"

    imin = max(1.0, _to_float(merged, "interval_min_minutes", 60.0) * 60.0)
    imax = max(imin, _to_float(merged, "interval_max_minutes", 180.0) * 60.0)

    return {
        "id": str(merged.get("id") or "").strip() or _slug(name, index),
        "name": name,
        "enabled": _truthy(merged, "enabled", True),
        "source": source,
        "umo": str(merged.get("umo") or "").strip(),
        "prompt": str(merged.get("prompt") or "").strip(),
        "prompt_variants": [
            ln.strip() for ln in str(merged.get("prompt_variants") or "").splitlines() if ln.strip()
        ],
        "system_prompt": str(merged.get("system_prompt") or "").strip(),
        "provider_id": str(merged.get("provider_id") or "").strip(),
        "persona_id": str(merged.get("persona_id") or "").strip(),
        "mode": mode,
        "interval_min": imin,
        "interval_max": imax,
        "times_per_day": max(1, _to_int(merged, "times_per_day", 2)),
        "min_gap": max(0.0, _to_float(merged, "min_gap_minutes", 30.0) * 60.0),
        "windows": parse_windows(merged.get("active_windows")),
        "days_of_week": parse_days(merged.get("days_of_week")),
        "start_ts": parse_dt(merged.get("start_at"), tz, end_of_day=False),
        "end_ts": parse_dt(merged.get("end_at"), tz, end_of_day=True),
        "max_runs": max(0, _to_int(merged, "max_runs", 0)),
        "send_message": _truthy(merged, "send_message", True),
        "prefix": str(merged.get("prefix") or ""),
        "use_agent_loop": _truthy(merged, "use_agent_loop", False),
    }


def _slug(name: str, index: int) -> str:
    """由名称生成稳定 ID：只依赖名字，配置列表顺序变化不会让任务换身份。"""
    base = re.sub(r"[\s/\\:*?\"<>|]+", "-", name).strip("-")
    base = base[:24] or f"task{index + 1}"
    h = hashlib.md5(str(name).encode("utf-8")).hexdigest()[:4]
    return f"{base}-{h}"


def task_signature(task: dict) -> str:
    """关键调度参数指纹：变化了就重算下次触发时间。"""
    payload = {
        "mode": task.get("mode"),
        "imin": task.get("interval_min"),
        "imax": task.get("interval_max"),
        "times": task.get("times_per_day"),
        "gap": task.get("min_gap"),
        "windows": [(a.isoformat(), b.isoformat()) for a, b in task.get("windows") or ()],
        "dow": sorted(task.get("days_of_week") or []),
        "start": task.get("start_ts"),
        "end": task.get("end_ts"),
        "max_runs": task.get("max_runs"),
        "enabled": task.get("enabled"),
        "umo": task.get("umo"),
        "mode2": task.get("use_agent_loop"),
    }
    return hashlib.md5(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]


# --------------------------------------------------------------------------- #
# 下一次执行时刻
# --------------------------------------------------------------------------- #
def compute_next_run(task: dict, state: dict | None, now: float, tz=None,
                     rng: random.Random | None = None) -> tuple[float | None, dict]:
    """返回 (下一次执行 epoch 秒 或 None, 需要合并进 state 的字段)。"""
    state = state or {}
    rng = rng or random.Random()

    if not task.get("enabled", True) or state.get("paused"):
        return None, {}

    max_runs = int(task.get("max_runs") or 0)
    if max_runs > 0 and int(state.get("run_count", 0)) >= max_runs:
        return None, {}

    start_ts = task.get("start_ts")
    end_ts = task.get("end_ts")
    if end_ts is not None and now >= end_ts:
        return None, {}

    base = float(now) if start_ts is None else max(float(now), float(start_ts))
    windows = task.get("windows") or FULL_DAY
    dow = task.get("days_of_week")

    if task.get("mode") == "daily":
        times = max(1, int(task.get("times_per_day") or 1))
        min_gap = float(task.get("min_gap") or 0.0)
        today = dt_of(base, tz).date()
        lo = base + 1.0
        for i in range(0, 62):
            day = today + timedelta(days=i)
            if not weekday_ok(day, dow):
                continue
            key = day.isoformat()
            cached = state.get("day_slots") or []
            if state.get("day_key") == key and cached:
                slots = [float(x) for x in cached if float(x) >= lo]
            else:
                slots = plan_day_slots(day, windows, tz, times, min_gap, rng,
                                       lo_ts=lo, hi_ts=end_ts)
            slots = sorted(x for x in slots if x >= lo and (end_ts is None or x <= end_ts))
            if slots:
                return slots[0], {"day_key": key, "day_slots": slots}
        return None, {}

    imin = max(1.0, float(task.get("interval_min") or 60.0))
    imax = max(imin, float(task.get("interval_max") or imin))
    cand = pick_interval_time(base, imin, imax, windows, tz, dow, rng)
    if cand is None:
        return None, {}
    if end_ts is not None and cand > end_ts:
        return None, {}
    return cand, {}


def random_prompt(task: dict, now: float, tz=None, rng: random.Random | None = None) -> str:
    """随机取一条提示词（有 prompt_variants 时优先），并替换占位符。"""
    rng = rng or random.Random()
    variants = task.get("prompt_variants") or []
    text = rng.choice(variants) if variants else (task.get("prompt") or "")
    d = dt_of(now, tz)
    mapping = {
        "{time}": d.strftime("%H:%M"),
        "{time_full}": d.strftime("%H:%M:%S"),
        "{date}": d.strftime("%Y-%m-%d"),
        "{datetime}": d.strftime("%Y-%m-%d %H:%M:%S"),
        "{weekday}": _WEEKDAY_CN[d.weekday()],
        "{task_name}": str(task.get("name") or ""),
        "{task_id}": str(task.get("id") or ""),
    }
    for k, v in mapping.items():
        text = text.replace(k, v)
    return text.strip()


def describe_task(task: dict, tz=None, state: dict | None = None) -> str:
    """人类可读的任务摘要（一句）。"""
    state = state or {}
    if task.get("mode") == "daily":
        sched = f"每天 {task.get('times_per_day')} 次（最小间隔 {int((task.get('min_gap') or 0) // 60)} 分）"
    else:
        sched = (
            f"每 {int((task.get('interval_min') or 0) // 60)}"
            f"~{int((task.get('interval_max') or 0) // 60)} 分钟 1 次"
        )
    win = ", ".join(_fmt_win(a, b) for a, b in (task.get("windows") or FULL_DAY))
    bits = [sched, f"时段 {win}", days_text(task.get("days_of_week"))]
    if task.get("start_ts"):
        bits.append(f"起 {fmt_ts(task['start_ts'], tz)}")
    if task.get("end_ts"):
        bits.append(f"止 {fmt_ts(task['end_ts'], tz)}")
    if task.get("max_runs"):
        bits.append(f"限 {state.get('run_count', 0)}/{task['max_runs']} 次")
    return " · ".join(bits)


def _fmt_win(a: time, b: time) -> str:
    return f"{a.strftime('%H:%M')}-{b.strftime('%H:%M')}"
