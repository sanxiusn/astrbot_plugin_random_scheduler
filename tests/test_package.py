# -*- coding: utf-8 -*-
"""插件包完整性自测：metadata / _conf_schema / 真 AstrBotConfig 解析。

用法：
  python test_package.py "E:/AstrBot/backend/app"
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import isolate_astrbot_root  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/
from _plugin_path import PLUGIN_DIR as PKG  # noqa: E402
from _plugin_path import require_astrbot_app  # noqa: E402

# 兼容源码部署与 pip 安装；两条路都走不通才跳过
ASTRBOT_APP = (
    Path(sys.argv[1]).resolve()
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir()
    else require_astrbot_app()
)
sys.path.insert(0, str(ASTRBOT_APP))

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


def main() -> int:
    # 独立存储文件，避免和别的测试互相污染
    import os
    import tempfile

    os.environ["RANDOM_SCHED_STORE"] = str(
        Path(tempfile.gettempdir()) / f"rt_package_{os.getpid()}.json"
    )

    print("\n[1] 文件齐全")
    for fn in ("main.py", "core.py", "store.py", "engine.py", "api.py", "__init__.py",
               "metadata.yaml", "_conf_schema.json"):
        check(fn, (PKG / fn).is_file())
    check("requirements.txt 可选", True)

    print("\n[1b] 面板资源齐全")
    page_root = PKG / "pages" / "scheduler"
    check("pages/scheduler/index.html", (page_root / "index.html").is_file())
    check("pages/scheduler/app.js", (page_root / "app.js").is_file())
    check("pages/scheduler/style.css", (page_root / "style.css").is_file())
    index_html = (page_root / "index.html").read_text(encoding="utf-8")
    check("入口引用了 app.js", "app.js" in index_html)
    check("入口引用了 style.css", "style.css" in index_html)
    check("脚本是 module 类型（bridge 注入后才运行）",
          'type="module"' in index_html, index_html[:200])
    check("没有写死 /api/ 绝对路径",
          "/api/v1" not in index_html and "/api/v1" not in (page_root / "app.js").read_text(encoding="utf-8"))

    app_js = (page_root / "app.js").read_text(encoding="utf-8")
    check("兼容两种 bridge 全局名",
          "AstrBotPluginView" in app_js and "AstrBotPluginPage" in app_js)
    # 实际调用点形如 api("tasks") / post("task/save")，应全部是相对 endpoint
    import re as _re

    calls = _re.findall(r'\b(?:api|post)\(\s*"([^"]+)"', app_js)
    check("找到 endpoint 调用点", bool(calls), str(calls))
    check("endpoint 都不带前导斜杠",
          all(not c.startswith("/") for c in calls), str([c for c in calls if c.startswith("/")]))
    check("endpoint 都不含插件名前缀",
          all("astrbot_plugin" not in c for c in calls),
          str([c for c in calls if "astrbot_plugin" in c]))
    check("没有把 query 拼进 endpoint",
          all("?" not in c for c in calls), str([c for c in calls if "?" in c]))

    for locale in ("zh-CN.json", "en-US.json"):
        p = PKG / ".astrbot-plugin" / "i18n" / locale
        check(f"i18n/{locale}", p.is_file())
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            title = ((data.get("pages") or {}).get("scheduler") or {}).get("title")
            check(f"i18n/{locale} 有 scheduler 标题", bool(title), str(title))

    print("\n[2] metadata.yaml")
    try:
        import yaml

        meta = yaml.safe_load((PKG / "metadata.yaml").read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"  FAIL 解析失败 {exc}")
        return 1
    check("name 与目录名一致", meta.get("name") == PKG.name, str(meta.get("name")))
    check("有 display_name", bool(meta.get("display_name")))
    check("有 desc", bool(meta.get("desc")))
    check("version 语义化", str(meta.get("version", "")).count(".") >= 2, str(meta.get("version")))
    check("有 author", bool(meta.get("author")))
    check("astrbot_version 约束", ">=" in str(meta.get("astrbot_version", "")),
          str(meta.get("astrbot_version")))
    check("声明支持平台可选", True)

    print("\n[3] _conf_schema.json 结构")
    schema = json.loads((PKG / "_conf_schema.json").read_text(encoding="utf-8"))
    allowed = {"string", "text", "int", "float", "bool", "object", "list", "dict",
               "template_list", "file"}
    bad_types = [
        (k, v.get("type")) for k, v in schema.items()
        if isinstance(v, dict) and v.get("type") not in allowed
    ]
    check("顶层类型都合法", not bad_types, str(bad_types))
    check("顶层都带 description", all("description" in v for v in schema.values()))
    tl = schema.get("tasks", {})
    check("tasks 是 template_list", tl.get("type") == "template_list", str(tl.get("type")))
    check("有 2 个模板", len(tl.get("templates", {})) == 2, str(list(tl.get("templates", {}))))
    for tkey, tmpl in tl.get("templates", {}).items():
        check(f"模板 {tkey} 有 name", bool(tmpl.get("name")))
        items = tmpl.get("items", {})
        check(f"模板 {tkey} 有 items", bool(items))
        bad = [(k, v.get("type")) for k, v in items.items() if v.get("type") not in allowed]
        check(f"模板 {tkey} 字段类型合法", not bad, str(bad))
        no_default = [k for k, v in items.items() if "default" not in v]
        check(f"模板 {tkey} 字段都有默认值", not no_default, str(no_default))
        display = tmpl.get("display_item")
        check(f"模板 {tkey} display_item 存在",
              (not display) or display in items, str(display))

    print("\n[4] 真 AstrBotConfig 能建出默认配置")
    from astrbot.core.config.astrbot_config import AstrBotConfig

    tmp = HERE / "_tmp_cfg"
    tmp.mkdir(exist_ok=True)
    schema_dict = json.loads((PKG / "_conf_schema.json").read_text(encoding="utf-8"))
    cfg_path = tmp / "astrbot_plugin_random_scheduler_config.json"
    try:
        cfg = AstrBotConfig(config_path=str(cfg_path), schema=schema_dict)
        check("tasks 默认是空列表", cfg.get("tasks") == [], str(cfg.get("tasks")))
        check("default_mode 默认 interval", cfg.get("default_mode") == "interval")
        check("default_interval_min 默认 30", cfg.get("default_interval_min_minutes") == 30,
              str(cfg.get("default_interval_min_minutes")))
        check("timezone 默认为空", cfg.get("timezone") == "")
        check("default_umo 默认空", cfg.get("default_umo") == "")

        print("\n[5] 模板实例写进配置后能读回")
        cfg["tasks"] = [
            {
                "__template_key": "daily_random",
                "name": "每天聊两句",
                "enabled": True,
                "umo": "aiocqhttp:FriendMessage:10001",
                "prompt_variants": "说点轻松的\n问我今天怎么样",
                "prompt": "",
                "times_per_day": 4,
                "min_gap_minutes": 90,
                "active_windows": "09:00-23:00",
                "days_of_week": "1-7",
                "start_at": "",
                "end_at": "",
                "max_runs": 0,
                "prefix": "",
                "send_message": True,
                "use_agent_loop": True,
                "provider_id": "",
                "persona_id": "",
                "system_prompt": "",
            }
        ]
        cfg.save_config()
        reloaded = AstrBotConfig(config_path=str(cfg_path), schema=schema_dict)
        item = (reloaded.get("tasks") or [{}])[0]
        check("回读 tasks[0].name", item.get("name") == "每天聊两句", str(item.get("name")))
        check("回读 times_per_day", item.get("times_per_day") == 4, str(item.get("times_per_day")))
        check("回读布尔", item.get("use_agent_loop") is True, str(item.get("use_agent_loop")))

        print("\n[6] 插件吃这份配置能起任务")
        sys.path.insert(0, str(HERE))
        import test_integration as ti

        pkg = ti.load_plugin_pkg()
        ctx = ti.FakeContext()
        plugin = pkg.RandomSchedulerPlugin(context=ctx, config=reloaded)
        tasks = plugin.all_tasks()
        check("解析出 1 个任务", len(tasks) == 1, str([t["name"] for t in tasks]))
        t = tasks[0]
        check("mode=daily", t["mode"] == "daily", t["mode"])
        check("每天 4 次", t["times_per_day"] == 4, str(t["times_per_day"]))
        check("最小间隔 90 分", t["min_gap"] == 5400.0, str(t["min_gap"]))
        check("时段解析", len(t["windows"]) == 1, str(t["windows"]))
        check("提示词池 2 条", len(t["prompt_variants"]) == 2, str(t["prompt_variants"]))
        check("走主智能体", t["use_agent_loop"] is True)

        print("\n[7] daily 任务真能排出时刻")
        from astrbot_plugin_random_scheduler import core

        nxt, patch = core.compute_next_run(t, {}, core.now_ts(plugin.tz), plugin.tz)
        check("排出了下次时间", nxt is not None, str(nxt))
        check("掷了 4 个当日时刻", len(patch.get("day_slots") or []) == 4,
              str(len(patch.get("day_slots") or [])))
        check("都在 9-23 点",
              all(9 <= core.dt_of(s, plugin.tz).hour < 24 for s in (patch.get("day_slots") or [])))
        asyncio.run(plugin.terminate())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            Path(os.environ["RANDOM_SCHED_STORE"]).unlink(missing_ok=True)
        except Exception:
            pass

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("包完整性测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
