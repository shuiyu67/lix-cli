"""极简模式（minimal tool profile，对齐 dsh Minimal）测试。"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lix_core import minimal_tools
from lix_core.minimal_tools import (
    EDITOR_TOOL_NAME,
    SHELL_TOOL_NAME,
    PersistentShell,
    StringReplaceEditor,
    is_minimal_enabled,
    minimal_system_prompt,
)
from lix_core.fc_tools import mcp_to_openai_tools


@pytest.fixture(autouse=True)
def _clean_minimal_env(monkeypatch):
    monkeypatch.delenv("LIX_MINIMAL", raising=False)
    monkeypatch.delenv("LIX_PROFILE", raising=False)
    monkeypatch.delenv("LIX_SYSTEM_PROMPT", raising=False)
    monkeypatch.setattr(sys, "argv", ["ai_cli.py"])
    yield


def test_enabled_flags(monkeypatch):
    assert not is_minimal_enabled()
    monkeypatch.setenv("LIX_MINIMAL", "1")
    assert is_minimal_enabled()
    monkeypatch.setenv("LIX_MINIMAL", "0")
    assert not is_minimal_enabled()
    monkeypatch.setenv("LIX_PROFILE", "minimal")
    assert is_minimal_enabled()
    monkeypatch.delenv("LIX_PROFILE")
    monkeypatch.setattr(sys, "argv", ["ai_cli.py", "--minimal"])
    assert is_minimal_enabled()
    monkeypatch.setattr(sys, "argv", ["ai_cli.py", "--profile", "minimal"])
    assert is_minimal_enabled()
    assert minimal_system_prompt() == "You are a helpful software engineer assistant."
    monkeypatch.setenv("LIX_SYSTEM_PROMPT", "CUSTOM PROMPT")
    assert minimal_system_prompt() == "CUSTOM PROMPT"


def test_manager_minimal_loads_only_two(monkeypatch):
    monkeypatch.setenv("LIX_MINIMAL", "1")
    from unified_tool_manager import UnifiedToolManager

    class _FakeCli:
        pass

    m = UnifiedToolManager(_FakeCli())
    m.initialize(os.path.join(ROOT, "plugins"), os.path.join(ROOT, "skills"))
    try:
        assert set(m._tools.keys()) == {SHELL_TOOL_NAME, EDITOR_TOOL_NAME}
        fc_tools = mcp_to_openai_tools(m)
        names = [t["function"]["name"] for t in fc_tools]
        assert sorted(names) == sorted([SHELL_TOOL_NAME, EDITOR_TOOL_NAME])
        assert "memory" not in names and "scheduler" not in names and "ai_search" not in names
        # 真实执行一次
        r = m.execute(EDITOR_TOOL_NAME, {"command": "view", "path": __file__})
        assert r.success
        assert "def test_" in str(r.data)
        r2 = m.execute("ai_search", {"query": "x"})
        assert not r2.success
    finally:
        m.shutdown()


def test_manager_default_unaffected(monkeypatch):
    from unified_tool_manager import UnifiedToolManager

    class _FakeCli:
        pass

    m = UnifiedToolManager(_FakeCli())
    m.initialize(os.path.join(ROOT, "plugins"), os.path.join(ROOT, "skills"))
    try:
        assert len(m._tools) > 10
        assert "file_manager" in m._tools and "cmd_executor" in m._tools
        assert EDITOR_TOOL_NAME not in m._tools
        fc_tools = mcp_to_openai_tools(m)
        names = [t["function"]["name"] for t in fc_tools]
        assert "memory" in names
    finally:
        m.shutdown()


def test_system_prompt_and_block_via_cli_object(monkeypatch, tmp_path):
    monkeypatch.setenv("LIX_MINIMAL", "1")
    from lix_core.cli_core import AICLI
    from lix_core.cli_tools import ToolMixin

    cli = AICLI.__new__(AICLI)
    cli.liugin_manager = None
    cli.memory_manager = None
    sp = cli._build_system_prompt("some tool prompts that must be ignored")
    assert sp == "You are a helpful software engineer assistant."
    assert cli.get_liugin_usage_prompts() == ""

    # FC 与文本兜底两条路径都拒绝非极简工具（含内置 memory）
    out = cli._execute_tool_by_name("memory", {"action": "search", "content": "x"})
    assert "极简模式" in out
    out2 = ToolMixin._process_tool_call_inner(
        cli, {"tool": "ai_search", "arguments": {"query": "x"}}, "ai_search")
    assert out2.get("success") is False and "极简模式" in out2.get("result", "")


def test_persistent_shell_cwd_env_and_timeout():
    sh = PersistentShell()
    try:
        out, rc = sh.run("echo hi_123" if os.name != "nt" else "Write-Output hi_123")
        assert rc == 0 and "hi_123" in out
        d = tempfile.mkdtemp(prefix="lix_ps_test_")
        if os.name == "nt":
            sh.run(f'Set-Location "{d}"')
            out2, rc2 = sh.run("(Get-Location).Path")
            assert rc2 == 0 and os.path.normcase(os.path.realpath(out2.strip())) == os.path.normcase(os.path.realpath(d))
            sh.run('$env:LIX_MIN_TEST = "abc42"')
            out3, _ = sh.run("Write-Output $env:LIX_MIN_TEST")
            assert "abc42" in out3
            slow = "Start-Sleep -Seconds 10"
        else:
            sh.run(f'cd "{d}"')
            out2, rc2 = sh.run("pwd")
            assert rc2 == 0 and os.path.realpath(out2.strip()) == os.path.realpath(d)
            sh.run("export LIX_MIN_TEST=abc42")
            out3, _ = sh.run("echo $LIX_MIN_TEST")
            assert "abc42" in out3
            slow = "sleep 10"
        t0 = time.time()
        with pytest.raises(TimeoutError):
            sh.run(slow, timeout=1.5)
        # Windows _kill_tree 的 taskkill /T 子进程超时上限为 10s，1.5+10 再留 3.5s 调度余量
        assert time.time() - t0 < 15
        out4, rc4 = sh.run("echo alive_again" if os.name != "nt" else "Write-Output alive_again")
        assert rc4 == 0 and "alive_again" in out4
    finally:
        sh.close()


def test_bash_driver_loop_works():
    """验证 POSIX bash 分支的驱动循环本身无语法/编码 bug（Windows 上用 Git Bash 二进制管道实测）。"""
    bash_bin = shutil.which("bash")
    if not bash_bin:
        pytest.skip("bash 不在 PATH")
    argv = [bash_bin, "--noprofile", "--norc", "-c", minimal_tools._BASH_DRIVER]
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    lines = []
    done = threading.Event()

    def _rd():
        buf = b""
        while True:
            c = p.stdout.read(1024)
            if not c:
                break
            buf += c
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                s = raw.decode("utf-8").rstrip("\r")
                lines.append(s)
                if "__LIX_DONE_tok1_0" in s:
                    done.set()
    threading.Thread(target=_rd, daemon=True).start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not any("__LIX_READY__" in l for l in lines):
            time.sleep(0.05)
        assert any("__LIX_READY__" in l for l in lines)
        cmd = "echo 中文测试 && printf 'line1\\nline2\\n'\n"
        b64 = base64.b64encode(cmd.encode("utf-8")).decode("ascii")
        p.stdin.write(f"tok1 {b64}\n".encode("ascii"))
        p.stdin.flush()
        assert done.wait(8)
        assert any("中文测试" in l for l in lines)
    finally:
        p.kill()
        p.wait(timeout=5)


def test_str_replace_editor_full_ops():
    ed = StringReplaceEditor()
    d = tempfile.mkdtemp(prefix="lix_ed_test_")
    fp = os.path.join(d, "demo.txt")
    # 空内容创建合法
    r = ed.handle({"command": "create", "path": fp, "file_text": ""})
    assert r.success
    # 重复创建拒绝
    assert not ed.handle({"command": "create", "path": fp, "file_text": "x"}).success
    # str_replace 删除内容 new_str="" 合法
    ed.handle({"command": "str_replace", "path": fp, "old_str": "abc", "new_str": ""})  # 未找到应失败
    fp2 = os.path.join(d, "demo2.txt")
    ed.handle({"command": "create", "path": fp2, "file_text": "alpha\nbeta\ngamma\n"})
    r = ed.handle({"command": "str_replace", "path": fp2, "old_str": "beta\n", "new_str": ""})
    assert r.success and open(fp2, encoding="utf-8").read() == "alpha\ngamma\n"
    # view_range
    v = ed.handle({"command": "view", "path": fp2, "view_range": [2, -1]})
    assert v.success and "gamma" in v.data and "alpha" not in v.data
    bad_v = ed.handle({"command": "view", "path": fp2, "view_range": [0, 2]})
    assert not bad_v.success
    # insert 行 0 插到开头 + undo 两步
    ed.handle({"command": "insert", "path": fp2, "insert_line": 0, "new_str": "top"})
    assert open(fp2, encoding="utf-8").read().startswith("top\n")
    ed.handle({"command": "undo_edit", "path": fp2})
    assert open(fp2, encoding="utf-8").read() == "alpha\ngamma\n"
    # undo create 删除文件
    ed.handle({"command": "undo_edit", "path": fp})
    assert not os.path.exists(fp)
    # CRLF 保留
    fp3 = os.path.join(d, "crlf.txt")
    with open(fp3, "wb") as f:
        f.write(b"one\r\ntwo\r\n")
    ed.handle({"command": "str_replace", "path": fp3, "old_str": "two", "new_str": "TWO"})
    assert b"one\r\nTWO\r\n" == open(fp3, "rb").read()


# ── 子进程端到端：假 FC 服务端 + ai_cli.py --minimal -p ──

def _text_resp(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


def _fc_resp(calls):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": cid, "type": "function",
                        "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}}
                       for cid, n, a in calls],
    }, "finish_reason": "tool_calls"}]}


def test_headless_cli_minimal_e2e(tmp_path):
    work = tmp_path / "ws"
    work.mkdir()
    target_file = str(work / "made_by_minimal.txt")
    step_cmd = (f'(Get-Content "{target_file}" -Raw)' if os.name == "nt"
                else f'cat "{target_file}"')

    script = [
        # 第一轮同时测试合法 editor 和非法 ai_search 工具
        _fc_resp([
            ("c1", EDITOR_TOOL_NAME, {"command": "create", "path": target_file, "file_text": "E2E_MINIMAL_OK\n"}),
            ("c2", "ai_search", {"query": "should be blocked"}),
        ]),
        _fc_resp([
            ("c3", SHELL_TOOL_NAME, {"command": step_cmd}),
        ]),
        _text_resp("FINAL_E2E_OK"),
    ]
    bodies = []
    idx = [0]
    outer_done = threading.Event()

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            body = json.loads(raw.decode("utf-8"))
            bodies.append(body)
            i = min(idx[0], len(script) - 1)
            idx[0] += 1
            data = json.dumps(script[i], ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    env = os.environ.copy()
    env.update({
        "LIX_BASE_URL": f"http://127.0.0.1:{port}/v1",
        "LIX_API_KEY": "sk-test-minimal",
        "LIX_MODEL": "fake-minimal-model",
        "LIX_CONFIG_FILE": str(tmp_path / "config.json"),
        "LIX_DATA_DIR": str(tmp_path / "data"),
        "LIX_HEADLESS": "1",
    })
    env.pop("LIX_MINIMAL", None)
    env.pop("LIX_PROFILE", None)
    try:
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "ai_cli.py"),
             "--profile", "minimal", "--safe", "off", "-p", "创建文件并读取内容"],
            cwd=str(work), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
    finally:
        srv.shutdown()
        srv.server_close()

    assert p.returncode == 0, f"stdout={p.stdout[-2000:]} stderr={p.stderr[-2000:]}"
    assert os.path.isfile(target_file), f"文件未生成，输出: {p.stdout[-1500:]}\n{p.stderr[-1500:]}"
    assert open(target_file, encoding="utf-8").read() == "E2E_MINIMAL_OK\n"
    assert "FINAL_E2E_OK" in p.stdout

    assert len(bodies) >= 3
    expected_tools = sorted([SHELL_TOOL_NAME, EDITOR_TOOL_NAME])
    for b in bodies:
        tnames = sorted(t["function"]["name"] for t in (b.get("tools") or []))
        assert tnames == expected_tools, f"下发的工具不纯净: {tnames}"
        sys_msgs = [m["content"] for m in b["messages"] if m.get("role") == "system"]
        assert sys_msgs, "缺少 system 消息"
        joined_sys = "\n".join(str(x) for x in sys_msgs)
        assert "You are a helpful software engineer assistant." in joined_sys
        assert "你是 Lix" not in joined_sys and "AGENT_RULES" not in joined_sys and "通用场景与工具路由" not in joined_sys

    # 非法工具 ai_search 的拒绝回执应作为 tool 消息回到后续请求里
    tool_texts = []
    for b in bodies[1:]:
        for m in b["messages"]:
            if m.get("role") == "tool":
                tool_texts.append(str(m.get("content", "")))
    assert any("极简模式" in t for t in tool_texts), f"未收到极简模式拦截回执: {tool_texts[:3]}"
    assert any("E2E_MINIMAL_OK" in t for t in tool_texts), f"shell 读取结果未回传: {tool_texts[-3:]}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process group isolation check")
def test_posix_shell_isolated_session_and_grandchild_cleanup():
    sh = PersistentShell()
    try:
        assert sh.kind == "bash"
        assert SHELL_TOOL_NAME == "bash"
        out, rc = sh.run("ps -o pgid= -p $$")
        assert rc == 0, out
        child_pgid = int(out.strip().splitlines()[-1].strip())
        assert child_pgid != os.getpgrp(), "持久 shell 必须与主进程分属不同进程组"
        assert "setlocale" not in out, out
        out2, rc2 = sh.run("sleep 300 & echo GPID=$!", timeout=10)
        idx = out2.find("GPID=")
        assert idx >= 0, out2
        digits = "".join(ch for ch in out2[idx + 5:] if ch.isdigit())
        gpid = int(digits)
        with pytest.raises(TimeoutError):
            sh.run("sleep 20", timeout=1.0)
        deadline = time.time() + 3.0
        gone = False
        while time.time() < deadline:
            try:
                os.kill(gpid, 0)
            except ProcessLookupError:
                gone = True
                break
            time.sleep(0.1)
        assert gone, f"后台孙进程 {gpid} 未被超时清理"
        out3, rc3 = sh.run("echo recovered_posix", timeout=10)
        assert rc3 == 0 and "recovered_posix" in out3
    finally:
        sh.close()


def test_shell_exit_command_reports_real_rc_and_recovers():
    sh = PersistentShell()
    try:
        out, rc = sh.run("exit 7", timeout=15)
        assert rc == 7, (rc, out)
        assert "已自动重置" in out or "exit" in out.lower(), out
        # 下一条命令必须自动开启可用的新会话
        out2, rc2 = sh.run("echo after_exit_ok", timeout=15)
        assert rc2 == 0 and "after_exit_ok" in out2, (rc2, out2)
    finally:
        sh.close()
