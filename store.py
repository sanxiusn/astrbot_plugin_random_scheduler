# -*- coding: utf-8 -*-
"""任务与状态持久化。

设计要点
--------
- 落盘的是**用户原始输入**（raw），不是归一化后的结构。
  归一化永远在读取时用当前默认值重算，改默认配置能立刻生效，
  也避免 time 对象、set 这些不能 JSON 的类型混进文件。
- ``tasks``：任务定义。可以写在插件配置（WebUI 的 template_list）里，
  也可以用指令在运行时新增/修改；运行时任务存在 JSON 文件里，重启不丢。
- ``state``：每个任务的运行状态（下次触发时间、已执行次数、当日随机时刻缓存、最近记录）。

存储位置优先用 AstrBot 的插件数据目录 ``data/plugin_data/<插件名>/``，
取不到时退回插件自身目录。
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

STORE_VERSION = 1


def _resolve_data_dir(plugin_name: str = "astrbot_plugin_random_scheduler") -> Path:
    candidates: list[Path] = []
    try:  # 首选官方推荐路径
        from astrbot.core.utils.astrbot_path import (  # type: ignore
            get_astrbot_plugin_data_path,
        )

        candidates.append(Path(get_astrbot_plugin_data_path()) / plugin_name)
    except Exception:
        pass
    try:
        from astrbot.api.star import StarTools  # type: ignore

        candidates.append(Path(StarTools.get_data_dir(plugin_name)))
    except Exception:
        pass
    candidates.append(Path(__file__).resolve().parent / "data")

    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return path
        except Exception:
            continue
    return Path(__file__).resolve().parent


def short_id(prefix: str = "t") -> str:
    return f"{prefix}{uuid.uuid4().hex[:6]}"


def slugify(name: str, max_len: int = 20) -> str:
    s = re.sub(r"[\s/\\:*?\"<>|]+", "-", str(name or "")).strip("-")
    return s[:max_len] or "task"


def jsonable(obj):
    """递归转成可以 json.dump 的样子。"""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(jsonable(v) for v in obj)
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items() if not str(k).startswith("__")}
    return str(obj)


class TaskStore:
    """一个很薄的 JSON 存储层：读改写都在内存里做，落盘用原子替换。"""

    def __init__(
        self,
        plugin_name: str = "astrbot_plugin_random_scheduler",
        filename: str | None = None,
    ):
        self.plugin_name = plugin_name
        self.dir = _resolve_data_dir(plugin_name)
        # 测试时可用环境变量把存储重定向到临时文件，避免污染真实数据
        override = os.environ.get("RANDOM_SCHED_STORE")
        self.path = Path(override) if override else self.dir / (filename or "random_tasks.json")
        self.data: dict = {"version": STORE_VERSION, "tasks": {}, "state": {}}
        self.load()

    # ------------------------------------------------------------------ 读写
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception:
            # 文件损坏先备份，避免直接把用户旧数据覆盖掉
            try:
                self.path.replace(self.path.with_suffix(f".broken.{int(time.time())}.json"))
            except Exception:
                pass
            return
        if not isinstance(raw, dict):
            return
        tasks = raw.get("tasks")
        state = raw.get("state")
        self.data = {
            "version": int(raw.get("version") or STORE_VERSION),
            "tasks": tasks if isinstance(tasks, dict) else {},
            "state": state if isinstance(state, dict) else {},
        }

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(
                json.dumps(jsonable(self.data), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    # -------------------------------------------------- tasks
    @property
    def tasks(self) -> dict:
        return self.data["tasks"]

    def get_task(self, task_id: str) -> dict | None:
        raw = self.data["tasks"].get(task_id)
        return dict(raw) if isinstance(raw, dict) else None

    def put_task(self, task_id: str, raw: dict) -> None:
        """存原始输入（不是归一化结构），读取时再归一化。"""
        self.data["tasks"][task_id] = jsonable(raw)
        self.save()

    def delete_task(self, task_id: str) -> bool:
        existed = self.data["tasks"].pop(task_id, None) is not None
        self.data["state"].pop(task_id, None)
        if existed:
            self.save()
        return existed

    # -------------------------------------------------- state
    def get_state(self, task_id: str) -> dict:
        st = self.data["state"].get(task_id)
        return dict(st) if isinstance(st, dict) else {}

    def update_state(self, task_id: str, **fields) -> dict:
        st = self.data["state"].setdefault(task_id, {})
        st.update({k: jsonable(v) for k, v in fields.items()})
        return st

    def save_state(self) -> None:
        self.save()

    def append_run(self, task_id: str, record: dict, keep: int = 20) -> None:
        st = self.data["state"].setdefault(task_id, {})
        runs = st.get("runs")
        if not isinstance(runs, list):
            runs = []
        runs.append(jsonable(record))
        st["runs"] = runs[-keep:]

    def last_runs(self, task_id: str, limit: int = 5) -> list[dict]:
        runs = self.data["state"].get(task_id, {}).get("runs") or []
        return list(runs)[-limit:][::-1]
