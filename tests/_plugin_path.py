# -*- coding: utf-8 -*-
"""定位插件包目录，兼容两种布局。

1. 开发布局：插件包在子目录里
       ./astrbot_plugin_random_scheduler/main.py
       ./tests/selftest.py

2. GitHub 仓库布局：插件包就在仓库根目录
       ./main.py
       ./tests/selftest.py

被各个测试脚本 import，避免每处都写一遍路径推断。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

PKG_NAME = "astrbot_plugin_random_scheduler"


def isolate_astrbot_root(target: str | Path | None = None) -> Path:
    """把 AstrBot 的根目录指到临时目录（或指定目录）。

    AstrBot 导入时会往 ``ASTRBOT_ROOT``（默认 cwd）下写 ``data/cmd_config.json``
    等运行时文件。测试里如果不隔离，就会在仓库里留下 ``data/`` 目录，
    容易误提交。所有需要导入 AstrBot 的测试都应先调用它。

    Args:
        target: 指定根目录。给 None 时用系统临时目录下的固定路径。
            已经设过 ``ASTRBOT_ROOT`` 且没指定 target 时不覆盖，
            这样多个测试串行跑能复用同一个隔离根。

    Returns:
        实际生效的根目录。
    """
    if target is not None:
        root = Path(target)
    elif os.environ.get("ASTRBOT_ROOT"):
        return Path(os.environ["ASTRBOT_ROOT"])
    else:
        root = Path(tempfile.gettempdir()) / f"astrbot_test_root_{os.getpid()}"
    root.mkdir(parents=True, exist_ok=True)
    os.environ["ASTRBOT_ROOT"] = str(root)
    return root


def _looks_like_plugin(path: Path) -> bool:
    return (path / "main.py").is_file() and (path / "metadata.yaml").is_file()


def find_plugin_dir(start: Path | None = None) -> Path:
    """从 start（默认本文件所在目录）向上找插件包根目录。"""
    here = (start or Path(__file__).resolve().parent).resolve()

    # 自己就在插件包里（main.py 与本文件同级）
    if _looks_like_plugin(here):
        return here

    # 子目录形式
    nested = here / PKG_NAME
    if _looks_like_plugin(nested):
        return nested

    # 逐级向上找
    for parent in [here, *here.parents]:
        if _looks_like_plugin(parent):
            return parent
        nested = parent / PKG_NAME
        if _looks_like_plugin(nested):
            return nested

    raise SystemExit(
        f"[skip] 找不到插件包目录（需要含 main.py 与 metadata.yaml）。\n"
        f"       从 {here} 向上找过 {PKG_NAME}/ 与仓库根目录。"
    )


PLUGIN_DIR = find_plugin_dir()
"""插件包目录的绝对路径。"""


def find_astrbot_app(start: Path | None = None) -> Path | None:
    """定位 AstrBot 的导入根目录，兼容三种环境。

    1. 源码部署：``<app>/astrbot/__init__.py`` —— 返回 ``<app>``
    2. pip 安装：``site-packages/astrbot/__init__.py`` —— 返回 ``site-packages``
    3. 本地自定义路径：环境变量 ``ASTRBOT_APP``

    Returns:
        可用于 ``sys.path.insert`` 的目录；找不到返回 None。

    Note:
        各个测试只需要「能 import astrbot」即可，不关心它是怎么装的。
        之前 CI 里写死源码路径，pip 安装环境下会误判成「没有 AstrBot」而跳过所有
        集成测试——那样 CI 绿是假的，什么都没验。
    """
    env = os.environ.get("ASTRBOT_APP", "").strip()
    if env:
        candidate = Path(env).expanduser()
        if (candidate / "astrbot").is_dir():
            return candidate.resolve()

    if start is None:
        start = Path(__file__).resolve().parent
    here = Path(start).resolve()
    for parent in [here, *here.parents]:
        if (parent / "astrbot" / "__init__.py").is_file():
            return parent

    # 最后依赖已安装的包自己报告位置
    try:
        import importlib.util

        spec = importlib.util.find_spec("astrbot")
        if spec and spec.origin:
            pkg_parent = Path(spec.origin).resolve().parent.parent
            if (pkg_parent / "astrbot").is_dir():
                return pkg_parent
    except Exception:
        pass
    return None


def require_astrbot_app() -> Path:
    """要 AstrBot 的测试统一用它；找不到就明确跳过（退出码 2）。"""
    app = find_astrbot_app()
    if app is None:
        print(
            "[skip] 找不到 AstrBot。\n"
            "       源码部署：设置 ASTRBOT_APP 指向 backend/app\n"
            "       pip 安装：pip install astrbot"
        )
        raise SystemExit(2)
    return app
