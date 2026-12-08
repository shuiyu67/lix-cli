"""真实模型端到端：切换工作区后，工具用相对路径落盘的位置必须跟着走。

用法: python _e2e_ws_live.py
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xcli_core.model_conn import ModelConnection
from xcli_core.cli_core import AICLI
from xcli_core.safety import get_safety, MODE_UNRESTRICTED

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_entry():
    cfg = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
    for _eng, body in cfg["api"]["engines"].items():
        for m in body.get("models", []):
            if m.get("api_key") and m.get("base_url") and m.get("model"):
                return m
    raise SystemExit("config.json 里没有可用的模型配置")


def main():
    entry = load_entry()
    print(f"[cfg] model={entry['model']}")

    engine = ModelConnection(name=entry.get("name", "e2e"), entry=entry)
    cli = AICLI()
    cli.current_engine = engine
    cli.tui_output_callback = lambda *a, **k: None
    get_safety().set_mode(MODE_UNRESTRICTED)

    work = os.path.join(ROOT, "_e2e_ws_live")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    path, err = cli.switch_workspace(work)
    if err:
        raise SystemExit(f"切换工作区失败: {err}")
    print(f"[ws] cwd={os.getcwd()}")
    print(f"[ws] db={cli.chat_history_dir}")

    prompt = (
        "调用 file_manager 工具，operation=write，path=ws_probe.txt，"
        "content=hello-ws。直接调用，不要解释。"
    )
    try:
        cli.process_conversation(prompt)
    except Exception as e:
        print(f"[err] {type(e).__name__}: {e}")

    target = os.path.join(work, "ws_probe.txt")
    stray = os.path.join(ROOT, "ws_probe.txt")
    print("\n[check] 文件在工作区:", os.path.exists(target))
    if os.path.exists(target):
        print("[check] 内容:", repr(open(target, encoding="utf-8").read()))
    print("[check] 未误落工程根:", not os.path.exists(stray))

    os.chdir(ROOT)
    cli.switch_workspace(ROOT)
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
