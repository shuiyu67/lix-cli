"""Node 端到端联调 harness：起真实 BridgeServer，跑 test/e2e_node.mjs 连它。

用法（在工程根）：
    python integrations/operit2_lix_bridge/test/run_e2e.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, ROOT)

from lix_core import bridge_server  # noqa: E402
from lix_core.bridge_server import BridgeServer  # noqa: E402

TOKEN = "secret-token-1"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakeEngine:
    def __init__(self):
        self.stream_callback = None
        self.thinking_delta_callback = None
        self.notice = None

    def consume_truncation_notice(self):
        n, self.notice = self.notice, None
        return n


class FakeCLI:
    def __init__(self, record_path):
        self.current_engine = FakeEngine()
        self.shared_conversation_history = []
        self.tool_event_callback = None
        self._tui_cancel = None
        self.record_path = record_path
        self.inputs = []

    def process_conversation(self, text):
        self.inputs.append(text)
        with open(self.record_path, "w", encoding="utf-8") as f:
            json.dump(self.inputs, f, ensure_ascii=False)
        self.shared_conversation_history.append({"role": "user", "content": text})
        for piece in ["第一段", "第二段"]:
            if self.current_engine.stream_callback:
                self.current_engine.stream_callback(piece)
            time.sleep(0.02)
        if self.current_engine.thinking_delta_callback:
            self.current_engine.thinking_delta_callback("思考中…")
        if self.tool_event_callback:
            self.tool_event_callback({"tool": "run_cmd", "args": "ls", "status": "calling", "result": ""})
            self.tool_event_callback({"tool": "run_cmd", "args": "ls", "status": "success", "result": "a.txt"})
        self.current_engine.notice = "回答被截断"
        self.shared_conversation_history.append({"role": "assistant", "content": "第一段第二段"})


def main():
    tmp = tempfile.mkdtemp(prefix="lix_bridge_e2e_")
    files_dir = os.path.join(tmp, "files")
    record = os.path.join(tmp, "inputs.json")
    bridge_server.FILES_DIR = files_dir

    cli = FakeCLI(record)
    port = _free_port()
    srv = BridgeServer(cli, port)
    assert srv.start(token=TOKEN), "BridgeServer 启动失败"

    env = dict(os.environ)
    env["LIX_E2E_PORT"] = str(port)
    env["LIX_E2E_TOKEN"] = TOKEN
    try:
        proc = subprocess.run(
            ["node", os.path.join(HERE, "e2e_node.mjs")],
            cwd=os.path.join(HERE, ".."), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120,
        )
    finally:
        srv.stop()

    print(proc.stdout)
    if proc.stderr.strip():
        print("=== stderr ===")
        print(proc.stderr)

    extra_ok = True
    try:
        with open(record, encoding="utf-8") as f:
            inputs = json.load(f)
        first, second = inputs[0], inputs[1]
        assert "帮我看看项目" in first
        assert "Operit2 手机端通过 Lix Bridge" in first
        assert "请总结" in second
        assert "这是手机上的文件内容 12345" in second, second
        saved = os.listdir(files_dir)
        assert len(saved) == 1 and saved[0].endswith("e2e_upload_memo.txt"), saved
    except Exception as e:
        extra_ok = False
        print(f"FAIL 服务端收到的输入校验: {e!r}")

    ok = proc.returncode == 0 and extra_ok
    print("\nE2E " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
