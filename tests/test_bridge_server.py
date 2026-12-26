"""Lix Bridge（Operit2 手机端通道）服务端测试。

用真实 WebSocket 连接跑通：鉴权、ping/status、流式 delta、工具事件、
notice、done、文件上传内联、忙拒绝、取消、token 过短拒绝。
"""
import base64
import json
import socket
import threading
import time

import pytest

from lix_core import bridge_server
from lix_core.bridge_server import BridgeServer, _save_upload

ws_sync = pytest.importorskip("websockets.sync.client")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _FakeEngine:
    """最小引擎替身：记录回调被调用的情况。"""

    def __init__(self):
        self.stream_callback = None
        self.thinking_delta_callback = None
        self.truncation_notice = None

    def consume_truncation_notice(self):
        n, self.truncation_notice = self.truncation_notice, None
        return n


class _FakeCLI:
    """最小 CLI 替身：process_conversation 按固定剧本发事件。"""

    def __init__(self, script=None, block_event=None, notice=None):
        self.current_engine = _FakeEngine()
        self.shared_conversation_history = []
        self.tool_event_callback = None
        self._tui_cancel = None
        self.script = script if script is not None else ["你", "好"]
        self.block_event = block_event
        self.started = threading.Event()
        self.notice = notice
        self.seen_inputs = []
        self.tool_calls = []
        self.cancel_seen = False

    def process_conversation(self, text):
        self.seen_inputs.append(text)
        self.shared_conversation_history.append({"role": "user", "content": text})
        self.started.set()
        if self.block_event is not None:
            self.block_event.wait(timeout=10)
        for piece in self.script:
            if self._tui_cancel is not None and self._tui_cancel.is_set():
                self.cancel_seen = True
                return
            cb = self.current_engine.stream_callback
            if cb:
                cb(piece)
            time.sleep(0.01)
        tcb = self.current_engine.thinking_delta_callback
        if tcb:
            tcb("先想一下")
        if self.tool_event_callback:
            self.tool_event_callback({"tool": "run_cmd", "args": "ls", "status": "calling", "result": ""})
            self.tool_event_callback({"tool": "run_cmd", "args": "ls", "status": "success", "result": "a.txt"})
        if self.notice:
            self.current_engine.truncation_notice = self.notice
        self.shared_conversation_history.append(
            {"role": "assistant", "content": "".join(self.script) or "（空）"})


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge_server, "FILES_DIR", str(tmp_path / "files"))
    srv = BridgeServer(_FakeCLI(), _free_port())
    assert srv.start(token="secret-token-1")
    yield srv
    srv.stop()


def _connect(port, token):
    ws = ws_sync.connect(f"ws://127.0.0.1:{port}/", open_timeout=5)
    ws.send(json.dumps({"type": "auth", "token": token}))
    return ws


def _recv(ws, timeout=5):
    return json.loads(ws.recv(timeout=timeout))


def _until(ws, pred, timeout=5):
    """读到满足 pred 的帧为止，返回途中所有帧。"""
    frames = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        f = _recv(ws, timeout=max(0.1, deadline - time.time()))
        frames.append(f)
        if pred(f):
            return frames
    raise AssertionError(f"超时未收到目标帧，已收到: {frames}")


# ── 配置与启动 ──

def test_start_rejects_short_token(capsys):
    srv = BridgeServer(_FakeCLI(), _free_port())
    assert srv.start(token="1234") is False
    out = capsys.readouterr().out
    assert "至少 8" in out
    assert srv.running is False


def test_get_status_shape(server):
    st = server.get_status()
    assert st["running"] is True
    assert st["mode"] == "bridge"
    assert st["port"] == server.port
    assert st["clients"] == 0
    assert st["busy"] is False


def test_global_helpers_expose_status(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge_server, "FILES_DIR", str(tmp_path / "files"))
    monkeypatch.setattr(bridge_server, "_bridge_server", None)
    port = _free_port()
    assert bridge_server.get_bridge_status() == {"running": False}
    assert bridge_server.start_bridge_server(_FakeCLI(), "secret-token-1", port) is True
    try:
        st = bridge_server.get_bridge_status()
        assert st["running"] is True and st["port"] == port
        assert bridge_server.get_bridge_server() is not None
    finally:
        bridge_server.stop_bridge_server()
    assert bridge_server.get_bridge_status()["running"] is False


# ── 鉴权 ──

def test_auth_failed_with_wrong_token(server):
    ws = ws_sync.connect(f"ws://127.0.0.1:{server.port}/", open_timeout=5)
    ws.send(json.dumps({"type": "auth", "token": "wrong-token"}))
    f = _recv(ws)
    assert f["type"] == "auth_failed"
    with pytest.raises(Exception):
        ws.recv(timeout=2)
    ws.close()


def test_auth_ok_and_ping_status(server):
    ws = _connect(server.port, "secret-token-1")
    ok = _recv(ws)
    assert ok["type"] == "auth_ok"
    assert "version" in ok and ok["busy"] is False
    ws.send(json.dumps({"type": "ping"}))
    assert _recv(ws) == {"type": "pong"}
    ws.send(json.dumps({"type": "status"}))
    st = _recv(ws)
    assert st["type"] == "status_result"
    assert st["clients"] == 1
    assert st["version"] == ok["version"]
    ws.close()
    time.sleep(0.1)
    assert server.get_status()["clients"] == 0


def test_invalid_json_gets_error_frame(server):
    ws = _connect(server.port, "secret-token-1")
    assert _recv(ws)["type"] == "auth_ok"
    ws.send("not json")
    f = _recv(ws)
    assert f["type"] == "error"
    assert "JSON" in f["message"]
    ws.close()


# ── 对话与流式事件 ──

def test_message_streams_deltas_tools_notice_and_done(server):
    server.cli.notice = "回答被截断"
    ws = _connect(server.port, "secret-token-1")
    assert _recv(ws)["type"] == "auth_ok"
    ws.send(json.dumps({"id": "r1", "type": "message", "content": "帮我看看", "files": []}))
    frames = _until(ws, lambda f: f["type"] == "done", timeout=8)

    types = [f["type"] for f in frames]
    assert types[0] == "ack"
    assert frames[0]["id"] == "r1"
    deltas = [f["delta"] for f in frames if f["type"] == "delta"]
    assert deltas == ["你", "好"]
    assert all(f["id"] == "r1" for f in frames)

    thinking = [f for f in frames if f["type"] == "thinking"]
    assert thinking and thinking[0]["delta"] == "先想一下"

    tools = [f for f in frames if f["type"] == "tool"]
    assert [t["status"] for t in tools] == ["calling", "success"]
    assert tools[1]["tool"] == "run_cmd" and tools[1]["result"] == "a.txt"

    notices = [f for f in frames if f["type"] == "notice"]
    assert notices and "截断" in notices[0]["message"]

    done = frames[-1]
    assert done["content"] == "你好"

    # 送进 process_conversation 的文本带手机端标记
    assert "帮我看看" in server.cli.seen_inputs[0]
    assert "Operit2" in server.cli.seen_inputs[0]

    # 一轮结束后回调被还原，忙标志释放
    assert server.cli.current_engine.stream_callback is None
    assert server.cli.tool_event_callback is None
    assert server.get_status()["busy"] is False
    ws.close()


def test_message_without_engine_reports_error(server):
    server.cli.current_engine = None
    ws = _connect(server.port, "secret-token-1")
    assert _recv(ws)["type"] == "auth_ok"
    ws.send(json.dumps({"id": "r1", "type": "message", "content": "hi"}))
    f = _until(ws, lambda x: x["type"] == "error", timeout=5)[-1]
    assert "模型" in f["message"]
    assert server.get_status()["busy"] is False
    ws.close()


def test_busy_rejects_second_message():
    port = _free_port()
    gate = threading.Event()
    cli = _FakeCLI(script=["ok"], block_event=gate)
    srv = BridgeServer(cli, port)
    assert srv.start(token="secret-token-1")
    try:
        ws = _connect(port, "secret-token-1")
        assert _recv(ws)["type"] == "auth_ok"
        ws.send(json.dumps({"id": "a", "type": "message", "content": "第一条"}))
        assert _recv(ws)["type"] == "ack"
        # 等 worker 真正进入对话
        deadline = time.time() + 3
        while not cli.seen_inputs and time.time() < deadline:
            time.sleep(0.02)
        assert cli.seen_inputs, "第一条消息未开始处理"
        assert srv.get_status()["busy"] is True

        ws.send(json.dumps({"id": "b", "type": "message", "content": "第二条"}))
        frames = _until(ws, lambda f: f["type"] == "error", timeout=5)
        err = frames[-1]
        assert err["id"] == "b"
        assert "正在处理上一条消息" in err["message"]

        gate.set()
        done = _until(ws, lambda f: f["type"] == "done", timeout=5)[-1]
        assert done["content"] == "ok"
        ws.close()
    finally:
        srv.stop()


# ── 取消 ──

@pytest.mark.parametrize("frame", [{"type": "cancel", "id": "r1"}, {"type": "cancel"}])
def test_cancel_sets_cli_cancel_event(frame):
    port = _free_port()
    gate = threading.Event()
    cli = _FakeCLI(script=["a", "b", "c"], block_event=gate)
    cli.shared_conversation_history.append({"role": "assistant", "content": "上轮回答"})
    srv = BridgeServer(cli, port)
    assert srv.start(token="secret-token-1")
    try:
        ws = _connect(port, "secret-token-1")
        assert _recv(ws)["type"] == "auth_ok"
        ws.send(json.dumps({"id": "r1", "type": "message", "content": "长任务"}))
        assert _recv(ws)["type"] == "ack"
        assert cli.started.wait(timeout=3)
        ws.send(json.dumps(frame))
        assert cli._tui_cancel.wait(timeout=3), "cancel 帧没有设置取消事件"
        gate.set()
        done = _until(ws, lambda f: f["type"] == "done", timeout=5)[-1]
        assert done == {"type": "done", "id": "r1", "cancelled": True, "content": ""}
        assert cli.cancel_seen is True
        assert cli._tui_cancel is None  # 结束后还原
        assert srv.get_status()["busy"] is False
        ws.send(json.dumps({"id": "r2", "type": "message", "content": "下一条"}))
        assert _until(ws, lambda f: f["type"] == "done")[-1]["content"] == "abc"
        ws.close()
    finally:
        gate.set()
        srv.stop()


def test_cancel_requires_same_connection_and_request(server):
    gate = server.cli.block_event = threading.Event()
    owner = _connect(server.port, "secret-token-1")
    other = _connect(server.port, "secret-token-1")
    try:
        assert _recv(owner)["type"] == _recv(other)["type"] == "auth_ok"
        owner.send(json.dumps({"id": "r1", "type": "message", "content": "长任务"}))
        assert _recv(owner)["type"] == "ack"
        assert server.cli.started.wait(timeout=3)
        for ws, fields in [(other, {"id": "r1"}), (other, {}), (owner, {"id": "旧请求"})]:
            ws.send(json.dumps({"type": "cancel", **fields}))
            ws.send(json.dumps({"type": "ping"}))  # 确保 cancel 已被处理
            assert _recv(ws)["type"] == "pong"
            assert not server.cli._tui_cancel.is_set()
        gate.set()
        assert _until(owner, lambda f: f["type"] == "done")[-1]["content"] == "你好"
    finally:
        gate.set()
        owner.close()
        other.close()


def test_cancel_during_upload_skips_conversation(server, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def slow_save(filename, data):
        entered.set()
        release.wait(timeout=5)
        return _save_upload(filename, data)

    monkeypatch.setattr(bridge_server, "_save_upload", slow_save)
    ws = _connect(server.port, "secret-token-1")
    try:
        assert _recv(ws)["type"] == "auth_ok"
        ws.send(json.dumps({
            "id": "r1", "type": "message", "content": "读附件",
            "files": [{"filename": "a.txt", "data": "YQ=="}],
        }))
        assert _recv(ws)["type"] == "ack"
        assert entered.wait(timeout=3)
        ws.send(json.dumps({"type": "cancel", "id": "r1"}))
        ws.send(json.dumps({"type": "status"}))
        assert _recv(ws)["busy"] is True
        release.set()
        assert _recv(ws) == {"type": "done", "id": "r1", "cancelled": True, "content": ""}
        assert server.cli.seen_inputs == []
        assert server.get_status()["busy"] is False
    finally:
        release.set()
        ws.close()


# ── 文件上传 ──

def test_save_upload_sanitizes_and_classifies(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge_server, "FILES_DIR", str(tmp_path))
    r = _save_upload("../../etc/passwd.txt", base64.b64encode(b"hi").decode())
    assert r["original_name"] == "passwd.txt"
    assert r["size"] == 2 and r["category"] == "file"
    assert ".." not in r["filename"] and "/" not in r["filename"]
    assert r["filename"].endswith("passwd.txt")
    assert open(r["path"], "rb").read() == b"hi"

    img = _save_upload("a/b/照片.PNG", base64.b64encode(b"x").decode())
    assert img["category"] == "image"
    assert img["original_name"] == "照片.PNG"

    dot = _save_upload(".bashrc", base64.b64encode(b"x").decode())
    assert dot["filename"].endswith("file_.bashrc")

    # 同一文件连续上传不互相覆盖
    a = _save_upload("same.txt", base64.b64encode(b"1").decode())
    b = _save_upload("same.txt", base64.b64encode(b"2").decode())
    assert a["path"] != b["path"]


def test_compose_input_inline_text_binary_and_image(tmp_path):
    monkeypatch_dir = tmp_path
    txt = monkeypatch_dir / "note.txt"
    txt.write_text("你好 world", encoding="utf-8")
    binp = monkeypatch_dir / "data.bin"
    binp.write_bytes(b"\x00\x01\x02")
    img = monkeypatch_dir / "pic.png"
    img.write_bytes(b"\x89PNG")

    out = BridgeServer._compose_input("看看这些", [
        {"path": str(txt), "original_name": "note.txt", "size": txt.stat().st_size, "category": "file"},
        {"path": str(binp), "original_name": "data.bin", "size": 3, "category": "file"},
        {"path": str(img), "original_name": "pic.png", "size": 4, "category": "image"},
    ])
    assert out.startswith("看看这些")
    assert "```\n你好 world\n```" in out
    assert "data.bin" in out and "二进制未内联" in out
    assert f"[图片已保存到 PC: {img}]" in out
    assert out.endswith("[此消息由 Operit2 手机端通过 Lix Bridge 发送]")

    assert BridgeServer._compose_input("", []) == ""
    only_file = BridgeServer._compose_input("", [
        {"path": str(txt), "original_name": "note.txt", "size": 3, "category": "file"}])
    assert only_file.startswith("[文件 note.txt 已保存到 PC:")


def test_message_with_files_saves_and_inlines(server):
    payload = base64.b64encode("手机里的文本".encode("utf-8")).decode()
    big = base64.b64encode(b"\x00" * 10).decode()
    ws = _connect(server.port, "secret-token-1")
    assert _recv(ws)["type"] == "auth_ok"
    ws.send(json.dumps({
        "id": "f1", "type": "message", "content": "读一下",
        "files": [
            {"filename": "memo.txt", "data": payload, "text": ""},
            {"filename": "raw.bin", "data": big, "text": ""},
        ],
    }))
    frames = _until(ws, lambda f: f["type"] == "done", timeout=8)
    assert frames[-1]["type"] == "done"
    sent = server.cli.seen_inputs[0]
    assert "手机里的文本" in sent
    assert "memo.txt" in sent and "raw.bin" in sent
    assert "二进制未内联" in sent
    saved = list((server.cli and __import__("pathlib").Path(bridge_server.FILES_DIR)).iterdir())
    assert len(saved) == 2
    ws.close()


def test_bad_base64_file_emits_notice_and_still_replies(server):
    ws = _connect(server.port, "secret-token-1")
    assert _recv(ws)["type"] == "auth_ok"
    ws.send(json.dumps({
        "id": "f2", "type": "message", "content": "带个坏文件",
        "files": [{"filename": "bad.bin", "data": "!!!not-base64!!!", "text": ""}],
    }))
    frames = _until(ws, lambda f: f["type"] == "done", timeout=8)
    assert any(f["type"] == "notice" and "保存失败" in f["message"] for f in frames)
    assert frames[-1]["content"] == "你好"
    ws.close()


# ── 工具事件钩子 ──

def test_emit_tool_event_guards():
    from lix_core.cli_base import BaseAICLI

    class _Dummy:
        tool_event_callback = None
        _emit_tool_event = BaseAICLI._emit_tool_event

    d = _Dummy()
    # 无回调时零开销、不报错
    d._emit_tool_event("t", {"a": 1}, "calling")

    seen = []
    d.tool_event_callback = seen.append
    d._emit_tool_event("read_file", {"path": "a.txt"}, "calling")
    d._emit_tool_event("read_file", "", "success", "x" * 1000)
    assert seen[0]["tool"] == "read_file" and '"path": "a.txt"' in seen[0]["args"]
    assert len(seen[1]["result"]) == 500

    # 回调抛异常不影响主流程
    d.tool_event_callback = lambda e: (_ for _ in ()).throw(RuntimeError("boom"))
    d._emit_tool_event("t", "", "success", "")


# ── /remote bridge 命令入口 ──

def test_remote_bridge_command_validates_args(capsys, monkeypatch):
    from lix_core.cli_clawli import ClawliMixin

    class _Cmd(ClawliMixin):
        pass

    c = _Cmd()
    c._handle_remote_command("bridge")
    out = capsys.readouterr().out
    assert "至少 8" in out and "用法" in out

    c._handle_remote_command("bridge short")
    assert "至少 8" in capsys.readouterr().out

    c._handle_remote_command("bridge 9081")
    out = capsys.readouterr().out
    assert "请设置 token" in out

    c._handle_remote_command("bridge notaport my-secret-token")
    assert "无效的端口" in capsys.readouterr().out


def test_remote_bridge_command_starts_and_stops(capsys, monkeypatch, tmp_path):
    from lix_core.cli_clawli import ClawliMixin

    monkeypatch.setattr(bridge_server, "FILES_DIR", str(tmp_path / "files"))
    monkeypatch.setattr(bridge_server, "_bridge_server", None)

    class _Cmd(ClawliMixin):
        pass

    c = _Cmd()
    port = _free_port()
    c._handle_remote_command(f"bridge {port} my-secret-token")
    out = capsys.readouterr().out
    assert "Operit2 手机端服务已启动" in out
    assert str(port) in out
    assert "lix_bridge" in out
    assert "my-secret-token" not in out  # token 不落明文
    try:
        st = bridge_server.get_bridge_status()
        assert st["running"] is True and st["port"] == port

        c._handle_remote_command("status")
        out = capsys.readouterr().out
        assert "Lix Bridge 状态: 运行中" in out
        assert str(port) in out
    finally:
        c._handle_remote_command("stop")
        capsys.readouterr()
    assert bridge_server.get_bridge_status()["running"] is False


def test_remote_help_mentions_bridge(capsys):
    from lix_core.cli_clawli import ClawliMixin

    class _Cmd(ClawliMixin):
        pass

    _Cmd()._handle_remote_command("")
    out = capsys.readouterr().out
    assert "/remote bridge <token>" in out
    assert "Operit2" in out
