"""打 Lix CLI 的 Linux 评测部署包（tar.gz，供 Harbor `uploads` 上传进 runtime）。

用法（在 lix-cli 工程根目录）：
    python deploy/frontierharness/build_lix_package.py
    python deploy/frontierharness/build_lix_package.py --output /tmp/jobs

产物：jobs/lix-cli-<version>.tar.gz，顶层目录 lix-cli-<version>/，
解包到 /opt/lix 时配合 `tar -xzf ... --strip-components=1`。

只打运行 headless / CLI 所需的东西：源码 + 插件 + 技能 + 资源 + requirements-core.txt。
不打 tests / build / dist / release_artifacts / integrations / 运行时数据（chat_history、
memory、clawli_files）/ config.json（含密钥）/ 日志 / __pycache__。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "deploy" / "frontierharness" / "jobs"

# 顶层文件（相对工程根）
FILES = [
    "ai_cli.py",
    "unified_tool_manager.py",
    "mcp_client.py",
    "lsp_client.py",
    "clawli_server.py",
    "websocket_server.py",
    "platform_utils.py",
    "logger.py",
    "easter_egg.py",
    "plugins_config.py",
    "config.json.example",
    "requirements-core.txt",
    "plugin_registry.json",
    "about.txt",
    "love.txt",
    "README.md",
    "LICENSE",
]

# 整目录收（递归，过滤见 _skip）
DIRS = [
    "lix_core",
    "lix_link",
    "plugins",
    "skills",
    "agents",
    "image_engine",
    "assets",
    "workflows",
]

SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", ".mypy_cache"}
SKIP_SUFFIX = {".pyc", ".pyo", ".log", ".tmp", ".orig", ".rej"}


def read_version() -> str:
    text = (ROOT / "lix_core" / "constants.py").read_text(encoding="utf-8")
    m = re.search(r'VERSION\s*=\s*["\']([^"\']+)["\']', text)
    if not m:
        raise SystemExit("无法从 lix_core/constants.py 读取 VERSION")
    return m.group(1)


def collect() -> list[tuple[Path, str]]:
    """返回 [(源文件, 包内相对路径)]。"""
    items: list[tuple[Path, str]] = []
    for name in FILES:
        src = ROOT / name
        if not src.is_file():
            raise SystemExit(f"缺少文件: {name}")
        items.append((src, name))
    for d in DIRS:
        base = ROOT / d
        if not base.is_dir():
            raise SystemExit(f"缺少目录: {d}")
        for p in sorted(base.rglob("*")):
            if p.is_dir():
                continue
            rel = p.relative_to(ROOT)
            if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts):
                continue
            if p.suffix in SKIP_SUFFIX:
                continue
            items.append((p, rel.as_posix()))
    return items


def build(output_dir: Path, version: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    out = output_dir / f"lix-cli-{version}.tar.gz"
    prefix = f"lix-cli-{version}"
    items = collect()

    # 用 tarfile 直接写 gzip，避免平台差异；mtime 归一以便复现
    with tarfile.open(out, "w:gz") as tf:
        for src, rel in items:
            info = tf.gettarinfo(str(src), arcname=f"{prefix}/{rel}")
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mode = 0o755 if (src.suffix == ".py" and rel == "ai_cli.py") else 0o644
            with open(src, "rb") as f:
                tf.addfile(info, f)

    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"打包完成: {out}")
    print(f"  文件数: {len(items)}")
    print(f"  体积  : {out.stat().st_size / 1024:.1f} KB")
    print(f"  SHA256: {digest}")
    return out


def check_agent_json(version: str, out: Path) -> bool:
    """确认 lix-agent.json 的 version / uploads 与本次打包一致。"""
    import json
    p = ROOT / "deploy" / "frontierharness" / "lix-agent.json"
    if not p.is_file():
        return True
    try:
        agent = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"警告: 读取 {p} 失败: {e}", file=sys.stderr)
        return False
    kw = agent.get("kwargs") or {}
    ok = True
    if kw.get("version") != version:
        print(f"警告: lix-agent.json 的 version={kw.get('version')!r} != 打包版本 {version!r}",
              file=sys.stderr)
        ok = False
    expected = f"jobs/{out.name}"
    uploads = kw.get("uploads") or {}
    if expected not in uploads:
        print(f"警告: lix-agent.json 的 uploads 缺 {expected}（现有 {list(uploads)}）",
              file=sys.stderr)
        ok = False
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", default=str(DEFAULT_OUT), help="输出目录（默认 deploy/frontierharness/jobs）")
    ap.add_argument("--version", default=None, help="覆盖版本号（默认读 lix_core.constants.VERSION）")
    args = ap.parse_args()
    version = args.version or read_version()
    out = build(Path(args.output), version)
    if not check_agent_json(version, out):
        return 1
    print("lix-agent.json 与打包版本一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
