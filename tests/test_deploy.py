# -*- coding: utf-8 -*-
"""端到端部署验证：把插件装进 AstrBot 插件目录，走真实加载流程。

它做的事：
  1. 准备一个隔离的 AstrBot 根目录（默认在临时目录，绝不碰你真实的 ~/.astrbot）
  2. 把插件包复制到 <root>/data/plugins/
  3. 用真实的加载逻辑加载（导入 + 实例化 + initialize）
  4. 检查指令注册、任务调度、持久化文件落盘位置、面板接口注册
  5. 结束时整棵临时目录一起删掉

用法：
  python test_deploy.py "path/to/AstrBot/backend/app"

  # 想让它用你真实安装的 AstrBot 根目录（会先备份、结束时还原）：
  python test_deploy.py "path/to/AstrBot/backend/app" --root "C:/Users/me/.astrbot"

安全说明
--------
默认行为是「沙箱模式」：自己造一个空的数据根目录，跑完删掉。
只有你显式传 --root 时才会碰真实目录，而且会：
  - 把已有插件目录改名为 <name>.bak_test（不删除）
  - 结束时无论成功失败都还原（用 try/finally 兜底）
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import isolate_astrbot_root, require_astrbot_app  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/
from _plugin_path import PLUGIN_DIR as PKG  # noqa: E402

PKG_NAME = "astrbot_plugin_random_scheduler"

args = [a for a in sys.argv[1:] if not a.startswith("--")]
KEEP = "--keep" in sys.argv

# --root <path>：显式指定要使用的 AstrBot 根目录；不给就自建沙箱
EXPLICIT_ROOT = ""
if "--root" in sys.argv:
    idx = sys.argv.index("--root")
    if idx + 1 < len(sys.argv):
        EXPLICIT_ROOT = sys.argv[idx + 1]

ASTRBOT_APP = (
    Path(args[0]).resolve()
    if args and Path(args[0]).is_dir()
    else require_astrbot_app()
)

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


def build_sandbox_root() -> Path:
    """造一个最小可用的 AstrBot 根目录（有 data/ 就够）。

    优先建在系统临时目录；如果那里不可写（某些受限环境会拒绝 mkdir），
    退回仓库外的 ``.test_sandbox/``，并在收尾时清掉。
    """
    candidates = [
        Path(tempfile.gettempdir()) / f"astrbot_deploy_sandbox_{os.getpid()}",
        Path(__file__).resolve().parent.parent / ".test_sandbox",
    ]
    last_error: Exception | None = None
    for root in candidates:
        try:
            (root / "data" / "plugins").mkdir(parents=True, exist_ok=True)
            (root / "data" / "config").mkdir(parents=True, exist_ok=True)
            return root
        except OSError as exc:
            last_error = exc
            continue
    raise SystemExit(f"[skip] 无法创建测试沙箱目录：{last_error}")


async def main() -> int:
    sandbox: Path | None = None

    if EXPLICIT_ROOT:
        ASTRBOT_ROOT = Path(EXPLICIT_ROOT).expanduser()
        print(f"\n⚠ 使用你指定的真实 AstrBot 根目录：{ASTRBOT_ROOT}")
        print("  已有同名插件会被改名为 .bak_test，结束时自动还原")
        if not (ASTRBOT_ROOT / "data").is_dir():
            print(f"[skip] {ASTRBOT_ROOT} 下没有 data 目录，不像 AstrBot 根目录")
            return 2
    else:
        sandbox = build_sandbox_root()
        ASTRBOT_ROOT = sandbox
        # 关键：AstrBot 的数据路径读的是 ASTRBOT_ROOT，必须把它指到沙箱，
        # 否则插件数据会写到另一个临时目录（虽然也不是真实目录，但对不上账）
        isolate_astrbot_root(sandbox)
        print(f"\n沙箱模式：{ASTRBOT_ROOT}")
        print("  这是临时目录，跑完自动删除，不会影响你已安装的插件")

    if EXPLICIT_ROOT:
        # 显式用真实根目录时也要让 AstrBot 认这个路径
        isolate_astrbot_root(ASTRBOT_ROOT)

    print(f"源码目录：{ASTRBOT_APP}")
    if not ASTRBOT_APP.is_dir():
        print("[skip] 没有 AstrBot 源码")
        if sandbox:
            shutil.rmtree(sandbox, ignore_errors=True)
        return 2

    plugin_dir = ASTRBOT_ROOT / "data" / "plugins" / PKG_NAME
    existed_before = plugin_dir.exists()
    backup = plugin_dir.with_name(PKG_NAME + ".bak_test")
    data_file_holder: list[Path] = []

    try:
        print("\n[1] 复制插件包")
        if existed_before:
            print(f"  注意：{plugin_dir} 已存在，先备份为 {backup.name}")
            shutil.rmtree(backup, ignore_errors=True)
            shutil.move(str(plugin_dir), str(backup))
        shutil.copytree(
            PKG, plugin_dir,
            ignore=shutil.ignore_patterns("__pycache__", "data", ".ruff_cache"),
        )
        check("目录已就位", plugin_dir.is_dir())
        check("main.py 在", (plugin_dir / "main.py").is_file())
        check("metadata.yaml 在", (plugin_dir / "metadata.yaml").is_file())

        sys.path.insert(0, str(ASTRBOT_APP))
        sys.path.insert(0, str(ASTRBOT_ROOT / "data" / "plugins"))
        sys.path.insert(0, str(HERE))

        print("\n[2] 按 AstrBot 的模块路径导入")
        import importlib

        mod = importlib.import_module(PKG_NAME)
        check("模块导入成功", hasattr(mod, "RandomSchedulerPlugin"))
        check("模块路径符合规范", mod.__name__ == PKG_NAME, mod.__name__)

        from astrbot.core.star.star import star_registry

        meta = next(
            (m for m in star_registry
             if getattr(m.star_cls_type, "__name__", "") == "RandomSchedulerPlugin"), None
        )
        check("已登记到 star_registry", meta is not None)
        if meta:
            check("name 与目录一致", meta.name == PKG_NAME, str(meta.name))

        print("\n[3] 实例化 + initialize（真调度器起来）")
        import test_integration as ti

        ctx = ti.FakeContext()
        cfg = {}
        cfg_file = ASTRBOT_ROOT / "data" / "config" / f"{PKG_NAME}_config.json"
        if cfg_file.is_file():
            # AstrBot 的配置文件常带 BOM，统一用 utf-8-sig 读
            cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
            print(f"  读到已有配置：{cfg_file}")
        plugin = mod.RandomSchedulerPlugin(context=ctx, config=cfg)
        await plugin.initialize()
        check("插件实例化成功", plugin is not None)
        check("调度器已启动",
              plugin.runtime._task is not None and not plugin.runtime._task.done())

        print("\n[4] 真实数据路径")
        data_file = plugin.store.path
        data_file_holder.append(data_file)
        check("数据文件在 plugin_data 下", "plugin_data" in str(data_file), str(data_file))
        check("数据目录存在", data_file.parent.is_dir(), str(data_file.parent))
        if sandbox:
            check("数据落在沙箱内，未污染真实环境",
                  str(data_file).startswith(str(sandbox)), str(data_file))

        print("\n[5] 建任务 → 触发 → 推送 → 落盘")
        ev = ti.make_event("/rt add 部署验证 | 测试一次 {time} -min 1 -max 2")
        reply = await ti.run_cmd(plugin, ev)
        check("指令建任务成功", "已创建任务" in reply, reply[:200])
        tasks = plugin.all_tasks()
        check("任务已加载", len(tasks) >= 1, str([t["name"] for t in tasks]))
        check("数据文件已落盘", data_file.is_file(), str(data_file))
        if data_file.is_file():
            stored = json.loads(data_file.read_text(encoding="utf-8-sig"))
            check("落盘含 tasks", bool(stored.get("tasks")),
                  str(list(stored.get("tasks", {}))[:3]))
            check("落盘含 state", bool(stored.get("state")))

        ctx.sent.clear()
        rec = await plugin.runtime.run_task(tasks[-1], reason="manual")
        check("手动执行跑通", rec.get("ok"), str(rec)[:250])
        check("消息推送出去", len(ctx.sent) >= 1, str(ctx.sent[:1]))

        print("\n[6] 重载后状态还在（模拟重启）")
        await plugin.terminate()
        plugin2 = mod.RandomSchedulerPlugin(context=ti.FakeContext(), config=cfg)
        await plugin2.initialize()
        names = [t["name"] for t in plugin2.all_tasks()]
        check("重启后任务还在", "部署验证" in names, str(names))
        if "部署验证" in names:
            t2 = [t for t in plugin2.all_tasks() if t["name"] == "部署验证"][0]
            check("重启后下次时间已重排",
                  plugin2.store.get_state(t2["id"]).get("next_run_at") is not None)
        await plugin2.terminate()

        print("\n[7] 面板接口已注册")
        from astrbot_plugin_random_scheduler.api import DashboardApi

        api = DashboardApi(plugin)
        expected_routes = {r[0] for r in api.routes()}
        registered = {r[0] for r in ctx.registered_web_apis}
        check("接口全部注册到 Context", expected_routes <= registered,
              str(sorted(expected_routes - registered)))
        check("插件侧 _api 已就绪", plugin._api is not None)
        check("面板目录在插件里",
              (plugin_dir / "pages" / "scheduler" / "index.html").is_file())
        check("i18n 在插件里",
              (plugin_dir / ".astrbot-plugin" / "i18n" / "zh-CN.json").is_file())

    finally:
        # 无论上面哪一步炸了，都要把现场还原
        print("\n[8] 收尾")
        if EXPLICIT_ROOT:
            if KEEP:
                print(f"  已保留安装：{plugin_dir}（--keep）")
                for f in data_file_holder:
                    if f.is_file():
                        f.unlink()
                print("  清掉了本次测试产生的任务数据")
            else:
                shutil.rmtree(plugin_dir, ignore_errors=True)
                if existed_before and backup.exists():
                    shutil.move(str(backup), str(plugin_dir))
                    print(f"  已还原原插件目录：{plugin_dir.name}")
                for f in data_file_holder:
                    if f.is_file():
                        try:
                            f.unlink()
                        except OSError:
                            pass
                check("已卸载", not plugin_dir.exists())
            # 还原后不应残留备份
            if existed_before and not plugin_dir.exists() and backup.exists():
                print(f"  ⚠ 备份仍存在，请手动检查：{backup}")
        if sandbox:
            # 先退出可能还占着句柄的模块引用，再整棵删
            shutil.rmtree(sandbox, ignore_errors=True)
            print(f"  已删除沙箱：{sandbox}")

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("部署验证全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
