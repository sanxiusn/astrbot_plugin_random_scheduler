# -*- coding: utf-8 -*-
"""面板可见性验证：用 AstrBot 真实的 PluginPageService 扫描插件目录。

这一步验证的是「WebUI 里到底能不能看到这个面板」——
用框架自己的发现逻辑，而不是我们自己猜目录名。

你需要注意的是：不同 AstrBot 版本用的目录名不同
  4.27.x ： pages/
  更新版 ： views/（并兼容 pages/）
本插件用 pages/，两边都能被识别。

用法：
  python test_page_discovery.py "path/to/AstrBot/backend/app"
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import isolate_astrbot_root  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/
from _plugin_path import PLUGIN_DIR  # noqa: E402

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


async def main() -> int:
    import astrbot  # noqa: F401
    from astrbot.dashboard.services.plugin_page_service import (
        PLUGIN_PAGE_ENTRY_FILE_NAME,
        PLUGIN_PAGE_ROOT_DIR_NAME,
        PluginPageService,
    )

    print(f"\nAstrBot {astrbot.__version__}")
    print(f"框架使用的页面目录名：{PLUGIN_PAGE_ROOT_DIR_NAME}/")
    print(f"入口文件名：{PLUGIN_PAGE_ENTRY_FILE_NAME}")

    print("\n[1] 插件目录里确实有框架要找的目录")
    root = PLUGIN_DIR / PLUGIN_PAGE_ROOT_DIR_NAME
    check(f"{PLUGIN_PAGE_ROOT_DIR_NAME}/ 存在", root.is_dir(), str(root))
    entry = root / "scheduler" / PLUGIN_PAGE_ENTRY_FILE_NAME
    check(f"scheduler/{PLUGIN_PAGE_ENTRY_FILE_NAME} 存在", entry.is_file(), str(entry))
    # 同时保留 views/ 的兼容性说明（新版框架会优先/兼容读取）
    if PLUGIN_PAGE_ROOT_DIR_NAME == "pages":
        print("       注：新版 AstrBot 使用 views/ 并兼容 pages/，这里沿用 pages/ 以兼容 4.27.x")

    print("\n[2] 用真实 PluginPageService 扫描")
    service = PluginPageService.__new__(PluginPageService)
    plugin_meta = SimpleNamespace(
        name="astrbot_plugin_random_scheduler",
        root_dir_name=PLUGIN_DIR.name,
        display_name="随机定时任务",
        i18n={},
    )
    # get_plugin_root_dir 依赖这个私有字段
    try:
        service._get_plugin_root = None
    except Exception:
        pass

    # 直接给出根目录，绕开 StarMetadata 的运行时依赖
    async def fake_root(plugin):
        return PLUGIN_DIR.resolve()

    service.get_plugin_root_dir = lambda plugin: PLUGIN_DIR.resolve()

    try:
        pages = await service.discover_plugin_pages(plugin_meta)
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL 扫描异常：{type(exc).__name__}: {exc}")
        return 1

    check("扫描到至少 1 个页面", len(pages) >= 1, str([p.name for p in pages]))
    names = [p.name for p in pages]
    check("包含 scheduler", "scheduler" in names, str(names))
    if "scheduler" in names:
        page = next(p for p in pages if p.name == "scheduler")
        check("entry_file 正确", page.entry_file == PLUGIN_PAGE_ENTRY_FILE_NAME, str(page.entry_file))

    print("\n[3] i18n 元数据能读到标题")
    from astrbot.core.star.star_manager import PluginManager

    i18n = PluginManager._load_plugin_i18n(str(PLUGIN_DIR))
    check("读到 i18n", bool(i18n), str(list(i18n)))
    zh = i18n.get("zh-CN") or {}
    key = f"{PLUGIN_PAGE_ROOT_DIR_NAME}.scheduler.title"
    title = PluginPageService.get_by_path(zh, key)
    check(f"zh-CN {key} 有标题", bool(title), str(title))
    check("标题是中文可读文本", title == "任务面板", str(title))

    print("\n[4] 静态资源能被读取（页面里引用的文件都在）")
    html = entry.read_text(encoding="utf-8")
    for asset in ("app.js", "style.css"):
        check(f"index.html 引用 {asset}", asset in html, html[:120])
        check(f"{asset} 真实存在", (entry.parent / asset).is_file())

    print("\n[5] HTML 里没有会破坏 iframe 的东西")
    check("没有使用 history routing 的绝对根路径",
          'src="/' not in html and 'href="/' not in html,
          "存在以 / 开头的资源路径，会绕过 path token")
    check("没有内联脚本直接摸 window.parent",
          "window.parent" not in html and "document.cookie" not in html)

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("面板发现测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
