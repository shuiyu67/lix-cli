"""流式（SSE）行为测试：真增量到达、FC 丢弃、失败降级。"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from xcli_core.model_conn import ModelConnection


class _SSEHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    frames = []
    delay = 0.12
    fail_stream = False

    def log_message(self, *a):
        pass

    def _chunk(self, payload: bytes):
        self.wfile.write(b"%X\r\n" % len(payload) + payload + b"\r\n")
        self.wfile.flush()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")

        if body.get("stream") and self.fail_stream:
            payload = b'{"error": "boom"}'
            self.send_response(500)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if not body.get("stream"):
            payload = json.dumps({"choices": [{"message": {"content": "非流式回复"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for f in self.frames:
            self._chunk(("data: " + json.dumps(f, ensure_ascii=False) + "\n\n").encode())
            time.sleep(self.delay)
        self._chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


@pytest.fixture()
def sse():
    servers = []

    def _factory(frames=None, pieces=("一", "二", "三"), delay=0.12, fail_stream=False):
        if frames is None:
            frames = [{"choices": [{"delta": {"content": p}}]} for p in pieces]
        H = type("H", (_SSEHandler,), {"frames": list(frames), "delay": delay,
                                       "fail_stream": fail_stream})
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return "http://127.0.0.1:%d/v1" % srv.server_address[1]

    yield _factory
    for s in servers:
        s.shutdown()


def _conn(base):
    return ModelConnection(name="t", entry={"name": "t", "base_url": base,
                                            "api_key": "k", "model": "m"})


def test_stream_arrives_incrementally(sse):
    base = sse(pieces=("一", "二", "三"), delay=0.15)
    seen = []
    t0 = time.time()
    c = _conn(base)
    c.stream_callback = lambda ch: seen.append((time.time() - t0, ch))
    out = c.generate_response("hi")

    assert out == "一二三"
    assert [ch for _, ch in seen] == ["一", "二", "三"]
    span = seen[-1][0] - seen[0][0]
    assert span >= 0.2, f"增量未分时到达，跨度仅 {span:.3f}s"


def test_stream_fc_discards_streamed_text(sse):
    frames = [
        {"choices": [{"delta": {"content": "我先调用工具"}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1",
                                                "function": {"name": "code_editor",
                                                             "arguments": ""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
            "arguments": '{"action": "use_tool", "tool": "code_editor", "args": "structure ."}'}}]}}]},
    ]
    base = sse(frames=frames, delay=0.05)
    seen = []
    c = _conn(base)
    c.stream_callback = lambda ch: seen.append(ch)
    out = c.generate_response("hi")

    assert "_fc" in out, "流式里出现 tool_calls 时必须返回 FC 结构"
    assert "code_editor" in out
    assert seen[-1] is None, "应通过 on_delta(None) 通知调用方丢弃已流出正文"


def test_stream_failure_falls_back(sse):
    base = sse(fail_stream=True)
    c = _conn(base)
    seen = []
    c.stream_callback = lambda ch: seen.append(ch)
    out = c.generate_response("hi")

    assert out == "非流式回复", "流式失败必须降级成一次性请求"
    assert seen == []
