"""真实模型端到端：验证 dict 直通后工具能被真实调用且内容无损。

用法: python _e2e_live.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xcli_core.model_conn import ModelConnection
from xcli_core.cli_core import AICLI
from xcli_core.safety import get_safety, MODE_UNRESTRICTED


def load_entry():
    cfg = json.load(open("config.json", encoding="utf-8"))
    for eng, body in cfg["api"]["engines"].items():
        for m in body.get("models", []):
            if m.get("api_key") and m.get("base_url") and m.get("model"):
                return m
    raise SystemExit("config.json 里没有可用的模型配置")


def main():
    entry = load_entry()
    print(f"[cfg] model={entry['model']} base={entry['base_url']}")

    engine = ModelConnection(name=entry.get("name", "e2e"), entry=entry)

    cli = AICLI()
    cli.current_engine = engine
    cli.tui_output_callback = lambda *a, **k: None
    get_safety().set_mode(MODE_UNRESTRICTED)

    d = tempfile.mkdtemp(prefix="e2e_live_")
    target = os.path.join(d, "notes.txt")
    payload = "OK"

    prompt = (
        f"严格两步：\n"
        f"第一步：调用 file_manager，arguments 只给 operation=write 和 path={target}，"
        f"故意不传 content。\n"
        f"第二步：如果工具返回错误，就按错误提示把 content 补成 OK 再调用一次。\n"
        f"两步都必须真实调用工具。"
    )

    print("[run] 发送请求...")
    cli.process_conversation(prompt)

    print("\n[check] 文件是否存在:", os.path.exists(target))
    if os.path.exists(target):
        got = open(target, encoding="utf-8").read()
        print("[check] 内容 repr:", repr(got))
        print("[check] 与期望完全一致:", got == payload)
    else:
        print("[check] 文件未创建 —— 工具没被执行")
        hist = getattr(cli, "shared_conversation_history", [])
        for h in hist[-6:]:
            print("  ", h.get("role"), str(h.get("content"))[:200])

    print("\n[history] 最后 8 条:")
    for h in getattr(cli, "shared_conversation_history", [])[-8:]:
        role = h.get("role")
        if h.get("tool_calls"):
            for t in h["tool_calls"]:
                print(f"  {role}: FC {t['function']['name']} arguments={t['function']['arguments']!r}")
        else:
            print(f"  {role}: {str(h.get('content'))[:160]!r}")


if __name__ == "__main__":
    main()
