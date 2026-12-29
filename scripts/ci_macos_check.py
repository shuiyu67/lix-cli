#!/usr/bin/env python3
"""Lix CLI macOS compatibility checks (runs on GitHub Actions real macOS runners)."""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

results = []


def rec(name, ok, info=""):
    results.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" | {info}" if info else ""), flush=True)


WORK = tempfile.mkdtemp(prefix="lix-macos-test-")
DATA = os.path.join(WORK, "data")
os.makedirs(DATA, exist_ok=True)
os.environ["LIX_DATA_DIR"] = DATA
os.environ["LIX_CONFIG_FILE"] = os.path.join(DATA, "config.json")
os.environ["LIX_LOG_FILE"] = os.path.join(DATA, "lix.log")

# 1. platform
rec("M1 macOS kernel", platform.system() == "Darwin",
    f"{platform.platform()} machine={platform.machine()}")
bash_ver = subprocess.run(["/bin/bash", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
print(f"       system bash: {bash_ver}; default shell: {os.environ.get('SHELL')}", flush=True)

# 2. core deps
missing = []
for mod in ("colorama", "requests", "openai", "jedi", "textual", "rich", "websockets", "yaml"):
    try:
        __import__(mod)
    except Exception as e:
        missing.append(f"{mod}:{e}")
rec("M2 core dependencies import", not missing, ",".join(missing) or "8/8 ok")

# 3. core modules import (safe, non-privileged)
bad_mods = []
for mod in ("lix_core.cli_core", "lix_core.model_conn", "lix_core.model_registry",
            "lix_core.process_protection", "lix_core.notification", "platform_utils"):
    try:
        __import__(mod)
    except Exception as e:
        bad_mods.append(f"{mod}:{type(e).__name__}:{e}")
rec("M3 core modules import", not bad_mods, "; ".join(bad_mods)[:300] or "all ok")

from unified_tool_manager import UnifiedToolManager
tm = UnifiedToolManager()
tm.initialize(plugins_dir="plugins", skills_dir="skills")
tools_cnt = len(tm.get_openai_tools())
rec("M4 tool manager init", tools_cnt >= 15, f"{tools_cnt} tools")

# 5. shell command execution (must go through POSIX shell, no cmd.exe assumptions)
try:
    r = tm.execute("cmd_executor", {"command": "uname -s && echo $0"})
    out = str(getattr(r, "output", "") or r)
    rec("M5 cmd_executor POSIX shell", "Darwin" in out, out.strip().replace("\n", " ")[:120])
except Exception as e:
    rec("M5 cmd_executor POSIX shell", False, f"{type(e).__name__}: {e}")

# 6. file tools + code_editor
try:
    p = os.path.join(WORK, "sub", "hello.py")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    r1 = tm.execute("file_manager", {"operation": "write", "path": p, "content": "x = 1\ny = 2\n"})
    r2 = tm.execute("code_editor", {"operation": "edit", "path": p,
                                    "old_text": "y = 2", "new_text": "y = 42"})
    txt = open(p, encoding="utf-8").read()
    r3 = tm.execute("file_manager", {"operation": "list", "path": os.path.join(WORK, "sub"), "pattern": "*.py"})
    s3 = r3.to_string() if hasattr(r3, "to_string") else str(r3)
    rec("M6 file_manager + code_editor", "y = 42" in txt and r3.success and "hello.py" in s3,
        repr(txt))
except Exception as e:
    rec("M6 file_manager + code_editor", False, f"{type(e).__name__}: {e}")

# 7. local mock OpenAI -> headless tool call end-to-end
PORT = 18932
TARGET_FILE = os.path.join(WORK, "mock_e2e.txt")


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "mock-lix", "object": "model"}]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages", [])
        last = msgs[-1] if msgs else {}
        is_tool = last.get("role") == "tool"
        want_tool = (not is_tool) and "MAKE_FILE" in str(msgs)
        base = {"id": "c1", "object": "chat.completion.chunk", "created": int(time.time()), "model": "mock-lix"}
        args = json.dumps({"operation": "write", "path": TARGET_FILE, "content": "mac-e2e-ok\n"})
        reply = "MAC_MOCK_DONE" if is_tool else "MAC_MOCK_READY"
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit(o):
                self.wfile.write(("data: " + json.dumps(o) + "\n\n").encode("utf-8"))
                self.wfile.flush()

            if want_tool:
                emit({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [
                    {"index": 0, "id": "t1", "type": "function",
                     "function": {"name": "file_manager", "arguments": ""}}]}, "finish_reason": None}]})
                for i in range(0, len(args), 15):
                    emit({**base, "choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "function": {"arguments": args[i:i + 15]}}]}, "finish_reason": None}]})
                emit({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
            else:
                emit({**base, "choices": [{"index": 0, "delta": {"content": reply}, "finish_reason": None}]})
                emit({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        else:
            if want_tool:
                msg = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "t1", "type": "function", "function": {"name": "file_manager", "arguments": args}}]}
            else:
                msg = {"role": "assistant", "content": reply}
            self._json({"id": "c1", "object": "chat.completion", "created": int(time.time()), "model": "mock-lix",
                        "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if want_tool else "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}})


srv = ThreadingHTTPServer(("127.0.0.1", PORT), MockHandler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
env = dict(os.environ, OPENAI_BASE_URL=f"http://127.0.0.1:{PORT}/v1",
           OPENAI_API_KEY="mock", OPENAI_MODEL="mock-lix", PYTHONPATH=ROOT)
r = subprocess.run([sys.executable, os.path.join(ROOT, "ai_cli.py"), "--safe", "off", "--quiet",
                    "--prompt", "MAKE_FILE please"], cwd=WORK, env=env, capture_output=True, text=True, timeout=90)
got = open(TARGET_FILE).read() if os.path.exists(TARGET_FILE) else "NO_FILE"
rec("M7 headless agent tool-call e2e (mock)", r.returncode == 0 and got == "mac-e2e-ok\n",
    f"rc={r.returncode} file={got.strip()!r}")

# 8. online Lix auto activity gate (not-yet-open message) over HTTPS from macOS
from lix_core.model_conn import ModelConnection
c = ModelConnection("Lix auto", {"name": "Lix auto", "base_url": "https://api.yhdet.top/lix-auto/v1",
                                 "api_key": "", "model": "auto", "headers": {"X-Lix-Client": "lix-cli/9.4.2"}})
msg = c.generate_response("ping")
rec("M8 Lix auto online gate message", "未到活动时间" in str(msg) or "活动" in str(msg), str(msg)[:90])


# 9. TUI mount + model picker shows Lix auto
async def tui_test():
    from lix_core.cli_core import AICLI
    from lix_core.tui import LixTUI
    cli = AICLI()
    app = LixTUI(cli)
    async with app.run_test(size=(130, 38)) as pilot:
        import asyncio
        await pilot.pause(0.6)
        app._model_cmd("")
        await pilot.pause(0.5)
        svg = app.export_screenshot()
        txt = re.sub(r"\s+", " ", " ".join(re.findall(r">([^<>]+)</text>", svg)).replace("&#160;", " "))
        ok = "Lix auto" in txt
        rec("M9 TUI mount + /model picker Lix auto", ok, f"svg={len(svg)}B contains={ok}")


import asyncio
try:
    asyncio.run(tui_test())
except Exception as e:
    rec("M9 TUI mount + /model picker Lix auto", False, f"{type(e).__name__}: {e}")

srv.shutdown()
passed = sum(1 for _, ok in results if ok)
print(f"\n=== macOS SUMMARY ({platform.machine()}): {passed} PASS, {len(results) - passed} FAIL ===", flush=True)
sys.exit(0 if passed == len(results) else 1)
