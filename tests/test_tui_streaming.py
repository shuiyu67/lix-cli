"""TUI 流式显示测试：引擎回调 → 实时气泡 → 逐段增长。

引擎侧的分时到达由 tests/test_streaming.py 覆盖（真实 SSE + 时间戳断言）。
本文件补最后一环：``eng.stream_callback`` 被调用时，TUI 气泡是否**当场**增长，
而不是等整轮结束才一次性出现。

断言策略：
  在 process_conversation 还在跑的时候轮询 ``app._stream_widget`` 的文本，
  若中途出现过「一」而最终是「一二三」，说明确实是增量渲染。
"""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lix_core.model_conn import ModelConnection  # noqa: E402
from lix_core.tui import LixTUI, TEXTUAL_AVAILABLE  # noqa: E402

pytestmark = pytest.mark.skipif(not TEXTUAL_AVAILABLE, reason="textual 未安装")

PIECES = ("一", "二", "三")
GAP = 0.45


class _MockEngine:
    name = "openai"
    model = "mock-stream"
    last_prompt_tokens = 0

    def context_window(self):
        return 128000

    def max_input_tokens(self):
        return 128000


class _MockMgr:
    tools = []


class _NoSessions:
    def list_sessions(self):
        return []


class _StreamCli:
    """process_conversation 里手动触发 TUI 注入的 stream_callback。"""

    def __init__(self):
        self.engines = {"openai": _MockEngine()}
        self.current_engine = self.engines["openai"]
        self.liugin_manager = _MockMgr()
        self.shared_conversation_history = []
        self.liugin_commands = {}
        self.tui_output_callback = None
        self.session_manager = _NoSessions()
        self.plan_mode = False
        self.current_plan = ""
        self.deltas_sent = []

    def get_current_engine_name(self):
        return "openai"

    def switch_engine(self, name):
        return name in self.engines

    def process_conversation(self, user_input):
        self.shared_conversation_history.append({"role": "user", "content": user_input})
        cb = getattr(self.current_engine, "stream_callback", None)
        assert cb is not None, "TUI 必须在开跑前注入 stream_callback"
        for piece in PIECES:
            cb(piece)
            self.deltas_sent.append((time.monotonic(), piece))
            time.sleep(GAP)
        self.shared_conversation_history.append(
            {"role": "assistant", "content": "".join(PIECES)}
        )


def _txt(w):
    return str(getattr(w, "content", "") or getattr(w, "renderable", "") or "")


async def _drive():
    cli = _StreamCli()
    app = LixTUI(cli)
    snapshots = []
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.query_one("#user-input").text = "流式测试"
        app.action_send_message()

        # 在生成过程中狂采样气泡文本
        for _ in range(100):
            await pilot.pause(0.1)
            w = getattr(app, "_stream_widget", None)
            if w is not None:
                snapshots.append(_txt(w))
            if not app.is_generating:
                # 高负载下 TypewriterBubble 定时器可能滞后，补采尾帧保证终态完整
                for _tail in range(3):
                    await pilot.pause(0.15)
                    w = getattr(app, "_stream_widget", None)
                    if w is not None:
                        snapshots.append(_txt(w))
                break
        await pilot.pause(0.2)

    return cli, snapshots, _txt(getattr(app, "_stream_widget", None))


def test_tui_stream_bubble_grows_incrementally():
    cli, snapshots, final = asyncio.run(_drive())

    assert len(cli.deltas_sent) == len(PIECES), "三个增量应全部发出"

    uniq = []
    for s in snapshots:
        if not uniq or uniq[-1] != s:
            uniq.append(s)

    assert uniq, "流式过程中应至少采到一次气泡快照（气泡被创建过）"
    assert "一" in uniq[0], f"首个快照应只含第一段，实际 {uniq[0]!r}"
    assert "三" not in uniq[0], f"首个快照不该已经有最后一段，实际 {uniq[0]!r}"
    assert len(uniq) >= 3, f"气泡应分多次增长，实际只有 {len(uniq)} 个状态: {uniq}"
    assert any("二" in s for s in uniq[:-1]), "中间态应出现过『一二』这类中间内容"
    assert final == "".join(PIECES), f"结束态应为完整文本，实际 {final!r}"


def test_stream_discard_removes_bubble():
    """chunk=None：这一轮其实是工具调用，已流出的正文必须整块丢掉。"""
    cli = _StreamCli()
    app = LixTUI(cli)

    async def _run():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._tui_stream_delta("我先解释一下")
            await pilot.pause(0.15)
            assert getattr(app, "_stream_widget", None) is not None, "先有气泡"

            app._tui_stream_delta(None)
            await pilot.pause(0.15)
            assert getattr(app, "_stream_widget", None) is None, "丢弃后气泡应卸载"
            assert getattr(app, "_stream_buf", "") == "", "缓冲应清空"

    asyncio.run(_run())


# ══════════════════════════════════════════════════════════
#  端到端：本地 SSE 服务器（逐帧 0.25s）→ 真 ModelConnection → 真 TUI 气泡
# ══════════════════════════════════════════════════════════

class _SlowSSE(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    frames = ("一", "二", "三")
    delay = 0.25

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for p in self.frames:
            payload = ("data: " + json.dumps({"choices": [{"delta": {"content": p}}]},
                                             ensure_ascii=False) + "\n\n").encode()
            self.wfile.write(b"%X\r\n" % len(payload) + payload + b"\r\n")
            self.wfile.flush()
            time.sleep(self.delay)
        done = b"data: [DONE]\n\n"
        self.wfile.write(b"%X\r\n" % len(done) + done + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


@pytest.fixture()
def slow_sse():
    srv = HTTPServer(("127.0.0.1", 0), _SlowSSE)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


class _RealEngineCli(_StreamCli):
    """current_engine 换成真 ModelConnection，TUI 会自己挂 stream_callback。"""

    def __init__(self, base_url):
        super().__init__()
        self.current_engine = ModelConnection(
            name="probe",
            entry={"name": "probe", "base_url": base_url, "api_key": "k", "model": "m"},
        )

    def process_conversation(self, user_input):
        self.shared_conversation_history.append({"role": "user", "content": user_input})
        out = self.current_engine.generate_response(user_input)
        self.shared_conversation_history.append({"role": "assistant", "content": out})


def test_end_to_end_upstream_stream_shows_up_in_bubble(slow_sse):
    """上游逐帧推 → 引擎 SSE 解析 → TUI 气泡逐段长。全链路，无 mock。"""
    cli = _RealEngineCli(slow_sse)
    app = LixTUI(cli)
    stamps = []

    async def _run():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#user-input").text = "端到端流式"
            app.action_send_message()
            for _ in range(120):
                await pilot.pause(0.1)
                w = getattr(app, "_stream_widget", None)
                if w is not None:
                    txt = _txt(w)
                    if not stamps or stamps[-1][1] != txt:
                        stamps.append((time.monotonic(), txt))
                if not app.is_generating:
                    # 生成结束后再留 2 帧让 TypewriterBubble 推完终帧，避免高负载下早退
                    for _tail in range(2):
                        await pilot.pause(0.15)
                        w = getattr(app, "_stream_widget", None)
                        if w is not None:
                            txt = _txt(w)
                            if not stamps or stamps[-1][1] != txt:
                                stamps.append((time.monotonic(), txt))
                    break
            await pilot.pause(0.25)

    asyncio.run(_run())

    # TypewriterBubble 创建瞬间为空、由自己的定时器推进首帧；
    # 该空帧不是可见文本，跳过后再校验逐帧增长
    seen_texts = [t for _, t in stamps if t]
    assert seen_texts, "应采到流式气泡"
    assert seen_texts[0] == "一", f"首帧应只含第一段，实际 {seen_texts[0]!r}"
    assert seen_texts[-1] == "一二三", f"终帧应完整，实际 {seen_texts[-1]!r}"
    assert len(seen_texts) >= 3, f"应分 ≥3 次增长，实际 {seen_texts}"

    if len(stamps) >= 2:
        span = stamps[-1][0] - stamps[0][0]
        assert span >= 0.3, f"气泡增长应跨时间，实际跨度仅 {span:.3f}s（疑似一次性渲染）"
