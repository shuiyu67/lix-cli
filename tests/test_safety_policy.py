"""确定性安全策略回归测试。

覆盖：只读放行 / 写与执行确认 / 危险模式硬拒 / 非交互 fail-closed /
判定可复现 / JSON 字符串参数（旧调用方）与 dict 参数（FC 路径）一致。
全程不触网络、不加载引擎。
"""
import pytest

import lix_core.safety as safety_mod
from lix_core.safety import (
    MODE_MANUAL,
    MODE_NORMAL,
    MODE_UNRESTRICTED,
    SafetyLayer,
    danger_reason,
    op_of,
    tier_of,
)


def _layer(mode=MODE_NORMAL, allow=None, ask=None, deny=None):
    s = SafetyLayer()
    s.set_permissions(allow=allow, ask=ask, deny=deny)
    s.mode = mode
    return s


# ── 操作词解析：这是旧实现 `startswith(JSON)` 失效的根因 ──

def test_op_of_reads_structured_keys():
    assert op_of({"operation": "read", "path": "a.py"}) == "read"
    assert op_of({"action": "remember", "content": "x"}) == "remember"
    assert op_of({"command": "rm -rf /", "timeout": 5}) == "rm"


def test_op_of_parses_json_string():
    assert op_of('{"operation": "write", "path": "a.py"}') == "write"
    assert op_of("reset --hard HEAD") == "reset"
    assert op_of("") == ""


# ── 风险分级 ──

def test_tier_read_ops():
    assert tier_of("file_manager", {"operation": "read", "path": "a"}) == "read"
    assert tier_of("file_manager", {"operation": "list", "path": "."}) == "read"
    assert tier_of("code_editor", {"operation": "read_range", "path": "a"}) == "read"
    assert tier_of("git_tools", {"operation": "status"}) == "read"
    assert tier_of("cmd_executor", {"command": "ls -la"}) == "exec"


def test_tier_write_ops():
    assert tier_of("file_manager", {"operation": "write", "path": "a"}) == "write"
    assert tier_of("code_editor", {"operation": "edit", "path": "a"}) == "write"
    assert tier_of("git_tools", {"operation": "push"}) == "write"


def test_tier_git_branch_guard_escalates():
    # branch 单独是只读，带 -d 是删除
    assert tier_of("git_tools", {"operation": "branch"}) == "read"
    assert tier_of("git_tools", {"operation": "branch", "args": "-d old"}) == "write"


def test_tier_unknown_tool_is_write():
    assert tier_of("mystery_tool", {"x": 1}) == "write"


# ── 危险模式 ──

@pytest.mark.parametrize("cmd", [
    "rm -rf /",
    "rm -rf ~",
    "sudo rm -rf /*",
    "mkfs.ext4 /dev/sda1",
    "dd if=/dev/zero of=/dev/sda",
    "format c:",
    "shutdown /s /t 0",
    "git push --force origin main",
])
def test_danger_reason_hits(cmd):
    assert danger_reason("cmd_executor", {"command": cmd}) != ""


def test_danger_reason_allows_normal_rm():
    # 删构建目录不是危险操作，只是写操作
    assert danger_reason("file_manager", {"operation": "delete", "path": "build"}) == ""


def test_danger_blocks_in_normal_mode():
    s = _layer()
    ok, msg = s.check("cmd_executor", {"command": "rm -rf /"})
    assert ok is False
    assert "危险" in msg


def test_danger_blocks_even_in_manual_mode():
    s = _layer(mode=MODE_MANUAL)
    ok, msg = s.check("cmd_executor", {"command": "mkfs.ext4 /dev/sda1"})
    assert ok is False
    assert "危险" in msg


def test_danger_bypassed_in_unrestricted():
    # 无限制模式是用户显式选择退出，危险模式不再拦（与 --dangerously-skip 语义一致）
    s = _layer(mode=MODE_UNRESTRICTED)
    ok, _ = s.check("cmd_executor", {"command": "rm -rf /"})
    assert ok is True


# ── 读写分级：只读不再需要确认 ──

def test_read_auto_passes_without_prompt():
    s = _layer()
    s._ask_user_confirm = lambda *a, **k: (False, "SHOULD_NOT_BE_CALLED")
    assert s.check("file_manager", {"operation": "read", "path": "a.py"}) == (True, "")
    assert s.check("git_tools", {"operation": "status"}) == (True, "")
    assert s.check("code_editor", {"operation": "read_range", "path": "a.py"}) == (True, "")


def test_write_asks_once():
    s = _layer()
    called = []
    s._ask_user_confirm = lambda *a, **k: (called.append(a[0]) or (True, "ok"))
    ok, _ = s.check("file_manager", {"operation": "write", "path": "a.py"})
    assert ok is True
    assert called == ["file_manager"]


def test_exec_asks_once():
    s = _layer()
    called = []
    s._ask_user_confirm = lambda *a, **k: (called.append(a[0]) or (True, "ok"))
    s.check("cmd_executor", {"command": "python -V"})
    assert called == ["cmd_executor"]


def test_session_allow_skips_later_prompts():
    s = _layer()
    calls = []

    def fake_confirm(*a, **k):
        calls.append(1)
        s._session_allow.add(a[0])
        return True, "ok"

    s._ask_user_confirm = fake_confirm
    s.check("file_manager", {"operation": "write", "path": "a"})
    s.check("file_manager", {"operation": "write", "path": "b"})
    s.check("file_manager", {"operation": "delete", "path": "c"})
    assert len(calls) == 1


# ── 非交互环境 fail-closed（旧实现谎报「用户中断」）──

def test_non_interactive_returns_actionable_message(monkeypatch):
    monkeypatch.setattr(safety_mod, "_stdin_is_tty", lambda: False)
    s = _layer()
    ok, msg = s.check("file_manager", {"operation": "write", "path": "a"})
    assert ok is False
    assert "无 TTY" in msg
    assert "unrestricted" in msg
    assert "用户中断" not in msg


def test_non_interactive_names_the_denied_call(monkeypatch):
    """回执只说工具名时，模型不知道是哪一次调用被拒，会换路径瞎试。"""
    monkeypatch.setattr(safety_mod, "_stdin_is_tty", lambda: False)
    s = _layer()
    ok, msg = s.check("file_manager", {"operation": "write", "path": "C:////tmp////a.txt"})
    assert ok is False
    assert "operation=write" in msg and "a.txt" in msg, msg


def test_manual_mode_non_interactive_fails(monkeypatch):
    monkeypatch.setattr(safety_mod, "_stdin_is_tty", lambda: False)
    s = _layer(mode=MODE_MANUAL)
    ok, msg = s.check("file_manager", {"operation": "read", "path": "a"})
    assert ok is False
    assert "无 TTY" in msg


# ── 判定可复现：同输入 20 次同结果 ──

def test_verdict_is_deterministic():
    s = _layer()
    s._ask_user_confirm = lambda *a, **k: (False, "用户取消执行")
    first = s.check("file_manager", {"operation": "write", "path": "a.py"})
    for _ in range(19):
        assert s.check("file_manager", {"operation": "write", "path": "a.py"}) == first


def test_tier_and_danger_deterministic():
    args = {"command": "git push --force origin main"}
    results = {(tier_of("cmd_executor", args), danger_reason("cmd_executor", args))
               for _ in range(50)}
    assert len(results) == 1


# ── 旧调用方传 JSON 字符串，行为必须与 dict 一致 ──

def test_json_string_args_match_dict_args():
    s_dict = _layer()
    s_str = _layer()
    s_dict._ask_user_confirm = lambda *a, **k: (True, "ok")
    s_str._ask_user_confirm = lambda *a, **k: (True, "ok")
    a = s_dict.check("file_manager", {"operation": "write", "path": "a.py"})
    b = s_str.check("file_manager", '{"operation": "write", "path": "a.py"}')
    assert a == b


def test_permission_op_rule_matches_json_string():
    s = _layer(deny=["cmd_executor:rm"], mode=MODE_UNRESTRICTED)
    ok, msg = s.check("cmd_executor", '{"command": "rm -rf /tmp/x"}')
    assert ok is False
    assert "deny" in msg


# ── 危险模式不误伤：普通写操作仍可确认执行 ──

def test_normal_write_not_blocked_as_danger():
    s = _layer()
    s._ask_user_confirm = lambda *a, **k: (True, "ok")
    ok, _ = s.check("file_manager", {"operation": "write", "path": "hello.py"})
    assert ok is True


def test_system_dir_write_blocked():
    s = _layer()
    ok, msg = s.check("file_manager", {"operation": "write", "path": "C:\\Windows\\x.dll"})
    assert ok is False
    assert "系统目录" in msg


# ── 覆盖面：注册表里每个工具都必须有策略，每个操作词都必须显式分级 ──

def _registered_tools():
    from lix_core.cli_core import AICLI
    cli = AICLI()
    out = {}
    for t in cli.liugin_manager.tools:
        schema = (t.get('mcp_definition') or {}).get('inputSchema') or {}
        props = schema.get('properties') or {}
        spec = props.get('operation') or props.get('action') or {}
        out[t['name']] = list(spec.get('enum') or [])
    return out


def test_every_registered_tool_has_policy():
    from lix_core.safety import TOOL_POLICY
    tools = _registered_tools()
    missing = [n for n in tools if n not in TOOL_POLICY]
    assert not missing, f"这些工具没有风险策略，会退化成「未知工具一律确认」: {missing}"


def test_every_operation_explicitly_classified():
    from lix_core.safety import TOOL_POLICY
    gaps = []
    for name, ops in _registered_tools().items():
        pol = TOOL_POLICY.get(name) or {}
        known = set(pol.get("read_ops", [])) | set(pol.get("write_ops", []))
        for op in ops:
            if op not in known:
                gaps.append(f"{name}:{op}")
    assert not gaps, f"这些操作词没有显式分级（会落到默认层级）: {gaps}"


def test_diary_list_is_read_not_write():
    # "diary_list" 曾被前缀 "diary" 误判为写操作
    assert tier_of("memory", {"action": "diary_list"}) == "read"
    assert tier_of("memory", {"action": "diary"}) == "write"
