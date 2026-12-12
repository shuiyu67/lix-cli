"""工具执行顺序回归：参数校验必须早于安全审查。

旧顺序（safety.check → 校验）导致缺 content 时返回「操作被拒绝」，
模型把格式问题当权限问题，只能反问用户；schema 回执永远走不到。
"""
import os
import subprocess
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import lix_core.safety as safety_mod
from lix_core.safety import MODE_NORMAL, get_safety


@pytest.fixture()
def cli(monkeypatch):
    monkeypatch.setattr(safety_mod, "_stdin_is_tty", lambda: False)  # 模拟非交互
    get_safety().set_mode(MODE_NORMAL)
    get_safety().set_permissions(allow=[], ask=[], deny=[])
    get_safety().clear_session_allow()
    from lix_core.cli_core import AICLI
    return AICLI()


def test_missing_content_reports_content_not_denial(cli):
    out = cli._execute_tool_by_name("file_manager", {"operation": "write", "path": "x.py"})
    assert "content" in out
    assert "被拒绝" not in out
    assert "无 TTY" not in out


def test_missing_command_reports_command(cli):
    out = cli._execute_tool_by_name("cmd_executor", {})
    assert "command" in out
    assert "被拒绝" not in out


def test_unknown_tool_reports_not_found(cli):
    out = cli._execute_tool_by_name("no_such_tool", {})
    assert "未找到工具" in out


def test_invalid_enum_lists_options(cli):
    out = cli._execute_tool_by_name("file_manager", {"operation": "nonsense", "path": "x"})
    assert "取值非法" in out
    assert "可选值" in out


def test_operation_alias_not_rejected(cli):
    """file_manager 的 create/save 是 write 的别名，不应被判成非法枚举。"""
    out = cli._execute_tool_by_name("file_manager", {"operation": "create", "path": "x.py"})
    assert "取值非法" not in out
    assert "缺少必填参数: content" in out


def test_readonly_tool_runs_without_confirmation(cli):
    out = cli._execute_tool_by_name("file_manager", {"operation": "read", "path": "README.md"})
    assert "无 TTY" not in out
    assert "被拒绝" not in out


# ── 安全层不再发模型请求，也就不可能把审查推理喷到屏幕 ──

class _CountingEngine:
    def __init__(self):
        self.calls = 0

    @property
    def name(self):
        return "counting"

    def _fc_supported(self):
        return True

    def generate_response(self, *a, **k):
        self.calls += 1
        print("[思考] 这段推理不该出现在工具调用路径上")
        return "{}"


def test_safety_never_calls_engine(cli, capsys):
    engine = _CountingEngine()
    cli.current_engine = engine
    for args in (
        {"operation": "read", "path": "README.md"},
        {"operation": "write", "path": "x.py"},
        {"operation": "write", "path": "x.py", "content": "print(1)"},
    ):
        cli._execute_tool_by_name("file_manager", args)
    assert engine.calls == 0, "安全层不应再调用模型做风险判定"
    assert "[思考]" not in capsys.readouterr().out


# ── 空字符串是合法取值（写空文件），不能报「缺少必填参数」──

def test_empty_content_is_allowed(cli):
    """实测：写 pkg/__init__.py 传 content="" 被拒，模型只能改成空行 → 产物不是空文件。"""
    assert cli.liugin_manager.validate_args(
        "file_manager", {"operation": "write", "path": "x.py", "content": ""}) == ""


def test_empty_path_is_still_missing(cli):
    """空 path 不能放行：会退化成「当前目录」，写到意料之外的地方。"""
    err = cli.liugin_manager.validate_args(
        "file_manager", {"operation": "write", "path": "", "content": "x"})
    assert "缺少必填参数" in err and "path" in err


def test_writing_empty_file_really_produces_empty_file(cli, tmp_path):
    get_safety().set_permissions(allow=["file_manager"], ask=[], deny=[])
    target = tmp_path / "pkg" / "__init__.py"
    target.parent.mkdir()
    out = cli._execute_tool_by_name(
        "file_manager", {"operation": "write", "path": str(target), "content": ""})
    assert "已写入" in out, out
    assert target.exists() and target.read_text(encoding="utf-8") == ""
# ── 回执措辞必须按错误码走，不能靠文本关键词猜 ──

def test_business_failure_does_not_claim_arg_error(cli):
    """cmd 自己输出「无效开关」时，模型被告知"你参数写错了"，会反复重调同一条命令。"""
    out = cli.liugin_manager._arg_error_receipt("file_manager", '无效开关 - "/"。', 300)
    assert out == '无效开关 - "/"。'


def test_param_error_still_gets_schema_hint(cli):
    out = cli.liugin_manager._arg_error_receipt(
        "file_manager", "不支持的操作 'nonsense'", 102)
    assert "参数格式问题" in out
    assert "file_manager 的正确参数" in out


def test_error_code_passes_through_skill_wrapper(cli):
    """SkillResult -> ToolResult 曾把错误码一律改成 300，参数类信息全丢。"""
    r = cli.liugin_manager.execute("file_manager", {"operation": "nonsense", "path": "x"})
    assert r.success is False
    assert r.error_code == 102, f"期望 UNSUPPORTED_OP(102)，实际 {r.error_code}"
    assert "参数格式问题" in r.error_message
