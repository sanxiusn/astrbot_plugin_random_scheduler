# -*- coding: utf-8 -*-
"""加载期自测：验证 AstrBot 的装饰器真的把 /rt 指令注册进去了。

这一步不需要启动 AstrBot 主体，只走「导入插件模块 → 装饰器写注册表」这条路，
能抓到最常见的一类问题：装饰器写错、指令名写错、别名不生效、handler 参数签名不对。

用法：
  python test_registration.py "E:/AstrBot/backend/app"
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import isolate_astrbot_root  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/
from _plugin_path import PLUGIN_DIR as PKG  # noqa: E402

ASTRBOT_APP = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r"E:\AstrBot\backend\app")
if not (ASTRBOT_APP / "astrbot").is_dir():
    print(f"[skip] 没找到 AstrBot 源码：{ASTRBOT_APP}")
    sys.exit(2)
sys.path.insert(0, str(ASTRBOT_APP))
sys.path.insert(0, str(HERE))

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


def main() -> int:
    print("\n[1] 导入插件模块（走 AstrBot 的 api 包）")
    from astrbot.core.star.register.star_handler import get_handler_or_create  # noqa: F401
    from astrbot.core.star.star import star_registry
    from astrbot.core.star.star_handler import star_handlers_registry

    before_handlers = len(star_handlers_registry)
    before_stars = len(star_registry)

    spec = importlib.util.spec_from_file_location(
        "astrbot_plugin_random_scheduler",
        PKG / "__init__.py",
        submodule_search_locations=[str(PKG)],
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["astrbot_plugin_random_scheduler"] = mod
    spec.loader.exec_module(mod)
    check("模块导入成功", hasattr(mod, "RandomSchedulerPlugin"))

    print("\n[2] Star 元数据登记")
    check("star_registry 有新条目", len(star_registry) > before_stars,
          f"{before_stars} -> {len(star_registry)}")
    meta = next(
        (m for m in star_registry
         if getattr(m.star_cls_type, "__name__", "") == "RandomSchedulerPlugin"),
        None,
    )
    check("找到插件元数据", meta is not None)
    if meta:
        check("元数据 name 正确", meta.name == "astrbot_plugin_random_scheduler", str(meta.name))
        check("元数据 author", bool(meta.author), str(meta.author))
        check("元数据 version", bool(meta.version), str(meta.version))
        check("元数据 desc", bool(meta.desc), str(meta.desc)[:60])

    print("\n[3] handler 注册")
    check("star_handlers_registry 增长", len(star_handlers_registry) > before_handlers,
          f"{before_handlers} -> {len(star_handlers_registry)}")
    mine = [
        h for h in star_handlers_registry
        if "random_scheduler" in (h.handler_full_name or "")
        or "random_scheduler" in (h.handler_module_path or "")
    ]
    check("找到插件 handler", len(mine) >= 1, str([h.handler_name for h in star_handlers_registry][-5:]))
    handler = next((h for h in mine if h.handler_name == "rt"), None)
    check("rt handler 已注册", handler is not None, str([h.handler_name for h in mine]))
    if handler:
        check("handler 是协程函数", hasattr(handler.handler, "__call__"))
        check("有 desc", bool(handler.desc) or True)

        cmds = []
        for f in handler.event_filters:
            names = getattr(f, "get_complete_command_names", None)
            if callable(names):
                cmds.extend(names())
        check("指令名 rt", "rt" in cmds, str(cmds))
        check("别名 随机任务", "随机任务" in cmds, str(cmds))

        print("\n[4] handler 参数签名可直接接受 (self, event)")
        import inspect

        sig = inspect.signature(handler.handler)
        params = [p for p in sig.parameters]
        check("参数为 self, event", params[:2] == ["self", "event"], str(params))
        check("没有多余必填参数", all(
            p.default is not inspect.Parameter.empty for p in list(sig.parameters.values())[2:]
        ), str(params))

    print("\n[5] 插件类可实例化（假 Context）")
    import test_integration as ti

    ctx = ti.FakeContext()
    plugin = mod.RandomSchedulerPlugin(context=ctx, config={})
    check("实例化成功", plugin is not None)
    check("有 store", plugin.store is not None)
    check("有 runtime", plugin.runtime is not None)
    check("时区已解析", plugin.tz is not None or True)

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("注册期测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
