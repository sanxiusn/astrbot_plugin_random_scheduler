# -*- coding: utf-8 -*-
"""面板可见性验证：用 AstrBot 真实的 PluginPageService 扫描插件目录。

这一步验证的是「WebUI 里到底能不能看到这个面板」——
用框架自己的发现逻辑，而不是我们自己猜目录名。

为什么要做版本兼容（这是 CI 红过一次的原因）
  AstrBot 4.27.x：常量叫 PLUGIN_PAGE_ROOT_DIR_NAME  = "pages"（字符串）
  AstrBot 4.29+ ：常量叫 PLUGIN_PAGE_ROOT_DIR_NAMES = ("views", "pages")（元组）
写死单数名的话，在 4.29+ 上 import 会直接 ImportError。
所以这里先探测框架里到底有哪些常量，再决定用哪个。

用法：
  python test_page_discovery.py                     # 自动找 AstrBot
  python test_page_discovery.py "path/to/backend/app"  # 显式指定
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _plugin_path import isolate_astrbot_root  # noqa: E402

isolate_astrbot_root()  # 别让 AstrBot 往仓库里写 data/
from _plugin_path import PLUGIN_DIR, require_astrbot_app  # noqa: E402

ASTRBOT_APP = (
    Path(sys.argv[1]).resolve()
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir()
    else require_astrbot_app()
)
sys.path.insert(0, str(ASTRBOT_APP))

PAGE_DIR = "scheduler"
"""本插件的面板目录名（在 pages/ 或 views/ 下面）。"""

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


def resolve_page_dir_names(module) -> tuple[list[str], str]:
    """探测框架认可的页面根目录名，返回 (候选名列表, 探测到的方式)。

    新版是元组 PLUGIN_PAGE_ROOT_DIR_NAMES，老版是字符串 PLUGIN_PAGE_ROOT_DIR_NAME。
    两个都读不到就退回 ("pages",) —— 至少不会崩。
    """
    names = getattr(module, "PLUGIN_PAGE_ROOT_DIR_NAMES", None)
    if isinstance(names, (tuple, list)) and names:
        return list(names), "PLUGIN_PAGE_ROOT_DIR_NAMES（4.29+ 复数元组）"

    single = getattr(module, "PLUGIN_PAGE_ROOT_DIR_NAME", None)
    if isinstance(single, str) and single:
        return [single], "PLUGIN_PAGE_ROOT_DIR_NAME（4.27.x 单数字符串）"

    return ["pages"], "都没找到，回退默认 pages"


async def main() -> int:
    import astrbot  # noqa: F401
    from astrbot.dashboard.services import plugin_page_service as pps

    PluginPageService = pps.PluginPageService
    entry_file_name = getattr(pps, "PLUGIN_PAGE_ENTRY_FILE_NAME", "index.html")
    dir_names, how = resolve_page_dir_names(pps)

    print(f"\nAstrBot {astrbot.__version__}")
    print(f"目录名探测方式：{how}")
    print(f"框架认可的页面目录：{dir_names}")
    print(f"入口文件名：{entry_file_name}")

    print("\n[1] 插件目录里确实有框架要找的目录")
    # 插件实际用的是 pages/；框架只要认可它就行（新版 views/pages 都认）
    actual_root = PLUGIN_DIR / "pages"
    check(
        "pages/ 被当前框架认可",
        "pages" in dir_names,
        f"框架只认 {dir_names}，而插件用的是 pages/",
    )
    check("pages/ 真实存在", actual_root.is_dir(), str(actual_root))
    entry = actual_root / PAGE_DIR / entry_file_name
    check(f"{PAGE_DIR}/{entry_file_name} 存在", entry.is_file(), str(entry))
    if dir_names and dir_names[0] != "pages":
        print(f"       注：框架首选 {dir_names[0]}/，pages/ 作为别名同样可被发现")

    print("\n[2] 用真实 PluginPageService 扫描")
    service = PluginPageService.__new__(PluginPageService)
    plugin_meta = SimpleNamespace(
        name="astrbot_plugin_random_scheduler",
        root_dir_name=PLUGIN_DIR.name,
        display_name="随机定时任务",
        i18n={},
    )

    # 直接给出根目录，绕开 StarMetadata 的运行时依赖。
    # 新版签名是 def get_plugin_root_dir(self, plugin)，老版相同，
    # 这里都按单参数覆盖。
    def fake_root(plugin):
        return PLUGIN_DIR.resolve()

    service.get_plugin_root_dir = fake_root

    try:
        pages = await service.discover_plugin_pages(plugin_meta)
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL 扫描异常：{type(exc).__name__}: {exc}")
        return 1

    check("扫描到至少 1 个页面", len(pages) >= 1, str([p.name for p in pages]))
    names = [p.name for p in pages]
    check(f"包含 {PAGE_DIR}", PAGE_DIR in names, str(names))
    if PAGE_DIR in names:
        page = next(p for p in pages if p.name == PAGE_DIR)
        check("entry_file 正确", page.entry_file == entry_file_name, str(page.entry_file))

    print("\n[3] i18n 元数据能读到标题")
    from astrbot.core.star.star_manager import PluginManager

    loader = getattr(PluginManager, "_load_plugin_i18n", None)
    if loader is None:
        print("  skip 当前 AstrBot 没有 _load_plugin_i18n，跳过标题检查")
    else:
        i18n = loader(str(PLUGIN_DIR))
        check("读到 i18n", bool(i18n), str(list(i18n)))
        zh = i18n.get("zh-CN") or {}
        get_by_path = getattr(PluginPageService, "get_by_path", None)
        if get_by_path is None:
            print("  skip 当前 AstrBot 没有 get_by_path，跳过标题检查")
        else:
            # 新版 i18n 键用 views.，老版用 pages.；两个键插件都写了，
            # 这里逐个试，只要有一个能读到标题就算通过。
            titles = {}
            for prefix in ("views", "pages"):
                key = f"{prefix}.{PAGE_DIR}.title"
                titles[key] = get_by_path(zh, key)
            hit = {k: v for k, v in titles.items() if v}
            check("至少一个 i18n 键有标题", bool(hit), str(titles))
            check("标题是中文可读文本", "任务面板" in hit.values(), str(hit))

    print("\n[4] 静态资源能被读取（页面里引用的文件都在）")
    html = entry.read_text(encoding="utf-8")
    for asset in ("app.js", "style.css"):
        check(f"index.html 引用 {asset}", asset in html, html[:120])
        check(f"{asset} 真实存在", (entry.parent / asset).is_file())

    print("\n[5] HTML 里没有会破坏 iframe 的东西")
    check(
        "没有使用 history routing 的绝对根路径",
        'src="/' not in html and 'href="/' not in html,
        "存在以 / 开头的资源路径，会绕过 path token",
    )
    check(
        "没有内联脚本直接摸 window.parent",
        "window.parent" not in html and "document.cookie" not in html,
    )

    print("\n" + "=" * 60)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("面板发现测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
