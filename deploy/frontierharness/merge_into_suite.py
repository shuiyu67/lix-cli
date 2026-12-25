"""把 lix-agent.json 合并进 frontier-harness-eval 仓库的 suites/baseten-eval.json。

上游 scripts/run_baseten_eval.py 直接读 suites/baseten-eval.json 的原文做
`{model_id}` / `{alias}` 文本替换，所以这里只改 agents 数组，其余保持原样。

用法：
    python deploy/frontierharness/merge_into_suite.py --repo /path/to/frontier-harness-eval
    python deploy/frontierharness/merge_into_suite.py --repo /path/to/frontier-harness-eval --check
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AGENT_JSON = HERE / "lix-agent.json"
SUITE_REL = Path("suites") / "baseten-eval.json"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, help="frontier-harness-eval 仓库根目录")
    ap.add_argument("--agent", default=str(AGENT_JSON), help="agent 定义 JSON")
    ap.add_argument("--check", action="store_true", help="只检查是否已合并，不写文件")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    suite_path = repo / SUITE_REL
    if not suite_path.is_file():
        print(f"找不到 {suite_path}（--repo 应指向 frontier-harness-eval 仓库根目录）", file=sys.stderr)
        return 1

    agent = json.loads(Path(args.agent).read_text(encoding="utf-8"))
    harness = agent["kwargs"]["harness"]

    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    agents = suite.get("agents")
    if not isinstance(agents, list):
        print("suite 里没有 agents 数组", file=sys.stderr)
        return 1

    existing = [i for i, a in enumerate(agents)
                if (a.get("kwargs") or {}).get("harness") == harness
                and "import_path" in a]
    if args.check:
        print("已合并" if existing else "未合并")
        return 0 if existing else 2

    if existing:
        agents[existing[0]] = agent
        for i in reversed(existing[1:]):
            del agents[i]
        action = "更新"
    else:
        agents.append(agent)
        action = "新增"

    suite["agents"] = agents

    # harbor 0.24.x（uv.lock 锁定的版本）解析包数据集时只认 ref、忽略 version，
    # 会把 v1.1.0 静默回退到 latest（只有 20 个 task 的旧快照）。改用 ref 字段，
    # 0.24 与 0.31 都支持。
    for ds in suite.get("datasets") or []:
        if "version" in ds and "ref" not in ds:
            ds["ref"] = ds.pop("version")
            print(f"dataset {ds.get('name')}: version -> ref ({ds['ref']})")

    suite_path.write_text(json.dumps(suite, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{action} harness={harness} -> {suite_path}")
    print(f"agents 数量: {len(agents)}")

    # 顺手校验：uploads 的源文件是否就位（上游 launcher 缺文件会静默跳过该 agent）
    for src in (agent.get("kwargs", {}).get("uploads") or {}):
        p = repo / src
        print(f"  upload {src}: {'OK' if p.is_file() else 'MISSING（需先拷贝 tarball 到 jobs/）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
