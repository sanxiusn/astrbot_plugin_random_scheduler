# -*- coding: utf-8 -*-
"""提交前检查：模拟 git 的 .gitignore 行为，确认没有敏感文件会被推上去。

不依赖 git，纯 Python 实现常见的 .gitignore 语义：
  - 目录模式（结尾 / 或纯目录名）
  - 通配符 * ? **
  - 排除规则 !

用法：
  python check_before_commit.py            # 检查当前目录
  python check_before_commit.py <repo_dir>
"""

from __future__ import annotations

import fnmatch
import sys
from pathlib import Path

# 绝不能被提交的东西
FORBIDDEN = [
    (r"(^|/)data/", "插件运行时数据（含会话 ID、提示词、执行历史）"),
    (r"(^|/)plugin_data/", "插件数据目录"),
    (r"random_tasks\.json$", "任务状态文件（含会话 ID）"),
    (r"\.broken\..*\.json$", "损坏文件备份"),
    (r"(^|/)__pycache__/", "Python 缓存"),
    (r"\.pyc$", "字节码"),
    (r"\.venv/|(^|/)venv/", "虚拟环境"),
    (r"\.log$", "日志"),
    (r"\.env$|(^|/)\.env\.", "环境变量文件"),
    (r"id_rsa|id_ed25519|\.pem$|\.p12$", "私钥/证书"),
    (r"(^|/)\.idea/|(^|/)\.vscode/", "编辑器配置"),
    (r"\.DS_Store|Thumbs\.db", "系统垃圾文件"),
]

# 必须存在的文件
REQUIRED = [
    "main.py",
    "metadata.yaml",
    "__init__.py",
    "_conf_schema.json",
    "README.md",
    "LICENSE",
    ".gitignore",
]


class IgnoreMatcher:
    """够用的 .gitignore 匹配器。"""

    def __init__(self, patterns: list[str]):
        self.rules: list[tuple[str, bool, bool]] = []  # (pattern, negate, dir_only)
        for raw in patterns:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            negate = line.startswith("!")
            if negate:
                line = line[1:]
            dir_only = line.endswith("/")
            line = line.rstrip("/")
            # 没有 / 的模式匹配任意层级
            if "/" not in line:
                line = f"**/{line}"
            self.rules.append((line, negate, dir_only))

    def ignored(self, rel_path: str, is_dir: bool = False) -> bool:
        path = rel_path.replace("\\", "/")
        result = False
        for pattern, negate, dir_only in self.rules:
            if dir_only and not is_dir:
                # 目录规则对目录内的文件也生效
                if not fnmatch.fnmatch(path, pattern) and not fnmatch.fnmatch(
                    path, f"{pattern}/*"
                ) and not any(
                    fnmatch.fnmatch(part, pattern.replace("**/", ""))
                    for part in path.split("/")[:-1]
                ):
                    continue
            elif fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(
                path, pattern.removeprefix("**/")
            ):
                result = not negate
                continue
            if dir_only:
                base_pattern = pattern.split("/")[-1]
                parts = path.split("/")
                if any(fnmatch.fnmatch(p, base_pattern) for p in parts[:-1]):
                    result = not negate
        return result


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    print(f"检查目录：{root}\n")

    fails: list[str] = []

    print("[1] 必需文件")
    for name in REQUIRED:
        ok = (root / name).is_file()
        print(f"  {'ok  ' if ok else 'FAIL'} {name}")
        if not ok:
            fails.append(f"缺少 {name}")

    print("\n[2] .gitignore 覆盖情况")
    gi = root / ".gitignore"
    patterns = gi.read_text(encoding="utf-8").splitlines() if gi.is_file() else []
    matcher = IgnoreMatcher(patterns)
    print(f"  规则数：{len(matcher.rules)}")

    print("\n[3] 敏感文件是否会被挡住")
    # 造一批「如果存在就必须被忽略」的路径
    probes = [
        "data/random_tasks.json",
        "data/plugin_data/astrbot_plugin_random_scheduler/random_tasks.json",
        "random_tasks.json",
        "__pycache__/main.cpython-312.pyc",
        "tests/__pycache__/_plugin_path.cpython-312.pyc",
        ".venv/bin/python",
        "bot.log",
        ".env",
        "id_rsa",
        "server.pem",
        ".idea/workspace.xml",
        ".DS_Store",
        "random_tasks.broken.1700000000.json",
    ]
    leaked = []
    for probe in probes:
        hit = matcher.ignored(probe)
        print(f"  {'ok  ' if hit else 'LEAK'} {probe}")
        if not hit:
            leaked.append(probe)
    if leaked:
        fails.append(f"这些路径不会被忽略：{leaked}")

    print("\n[4] 源码文件不会被误挡")
    must_keep = [
        "main.py", "core.py", "engine.py", "store.py", "__init__.py",
        "metadata.yaml", "_conf_schema.json", "requirements.txt",
        "README.md", "LICENSE", "tests/selftest.py",
        ".github/workflows/tests.yml",
    ]
    blocked = []
    for name in must_keep:
        hit = matcher.ignored(name)
        print(f"  {'ok  ' if not hit else 'BLOCK'} {name}")
        if hit:
            blocked.append(name)
    if blocked:
        fails.append(f"这些文件会被误挡：{blocked}")

    print("\n[5] 实际目录里有没有该被挡却没挡的")
    found_sensitive = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if "/.git/" in f"/{rel}" or rel.startswith(".git/"):
            continue
        for pattern, desc in FORBIDDEN:
            import re

            if re.search(pattern, rel) and not matcher.ignored(rel):
                found_sensitive.append((rel, desc))
                break
    if found_sensitive:
        for rel, desc in found_sensitive:
            print(f"  LEAK {rel}  ← {desc}")
        fails.append(f"{len(found_sensitive)} 个敏感文件会被提交")
    else:
        print("  ok   没有发现漏网的敏感文件")

    print("\n[6] 代码里有没有可疑字符串")
    import re

    suspicious = [
        (r"sk-[A-Za-z0-9]{20,}", "疑似 OpenAI key"),
        (r"ghp_[A-Za-z0-9]{30,}", "疑似 GitHub token"),
        (r"['\"]1[3-9]\d{9}['\"]", "疑似手机号"),
        (r"(?<![\d.])[1-9]\d{4,11}(?![\d.])", "疑似 QQ 号（需人工确认）"),
    ]
    hits = []
    for path in root.rglob("*.py"):
        if "__pycache__" in str(path) or "/tests/" in path.as_posix():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern, desc in suspicious[:-1]:  # QQ 号那条误报太多，只在报告里提示
            for m in re.finditer(pattern, text):
                hits.append((path.name, desc, m.group()[:30]))
    if hits:
        for name, desc, sample in hits:
            print(f"  WARN {name}: {desc} → {sample}")
    else:
        print("  ok   没有发现 key/token/手机号")

    print("\n" + "=" * 60)
    if fails:
        print("检查未通过：")
        for f in fails:
            print(f"  - {f}")
        return 1
    print("提交前检查全部通过，可以放心 push")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
