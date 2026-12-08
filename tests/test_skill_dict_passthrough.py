"""Skill dict 直通契约测试

锁死三件事：
1. 工具参数全程是 dict，content 里的换行/引号不会被破坏
2. 传字符串会被明确拒绝，而不是静默丢字段
3. run() 把插件返回的 ToolResult 归一成 SkillResult，调用方取 .error 不会炸
"""
import os
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


@pytest.fixture(scope="module")
def mgr():
    import unified_tool_manager as utm
    m = utm.UnifiedToolManager()
    m.initialize()
    return m


def test_write_preserves_newlines_and_quotes(mgr, tmp_path):
    """content 走 dict 直通，换行和引号必须原样落盘"""
    f = tmp_path / "multi.txt"
    payload = 'line1\nline2\n  indented "quoted" \\backslash\\\n\n'
    res = mgr.execute("file_manager", {
        "operation": "write",
        "path": str(f),
        "content": payload,
    })
    assert res.success, res.error_message
    assert f.read_text(encoding="utf-8") == payload


def test_execute_rejects_string_args(mgr, tmp_path):
    """字符串入口已废弃：必须报错，且带上 schema 供模型自纠"""
    res = mgr.execute("file_manager", f"write {tmp_path / 'x.txt'} -c hi")
    assert not res.success
    assert "只接受结构化参数" in res.error_message
    assert "file_manager 的正确参数" in res.error_message
    assert "operation" in res.error_message


def test_missing_arg_error_carries_schema(mgr, tmp_path):
    """缺必填字段时，错误回执要带 schema + 重试指引，模型才能自己改对"""
    res = mgr.execute("file_manager", {"operation": "write", "path": str(tmp_path / "a.txt")})
    assert not res.success
    assert "content" in res.error_message
    assert "file_manager 的正确参数" in res.error_message
    assert "重新调用 file_manager" in res.error_message


def test_non_arg_error_has_no_schema_noise(mgr, tmp_path):
    """执行类错误（文件不存在）不该掺 schema，避免噪音"""
    res = mgr.execute("file_manager", {"operation": "read", "path": str(tmp_path / "nope.txt")})
    assert not res.success
    assert "file_manager 的正确参数" not in res.error_message


def test_execute_rejects_json_string(mgr, tmp_path):
    """即便是 JSON 字符串也拒绝：唯一合法入口是 dict"""
    res = mgr.execute("file_manager", '{"operation": "list", "path": "."}')
    assert not res.success
    assert "只接受结构化参数" in res.error_message


def test_handler_rejects_string(mgr):
    tool = mgr.get_tool("file_manager")
    res = tool["handler"]("list .")
    assert not res.success
    assert "只接受结构化参数" in res.error_message


def test_run_normalizes_toolresult(mgr, tmp_path):
    """file_manager.execute 返回 ToolResult，run() 必须归一成 SkillResult"""
    from skills.base import SkillResult
    tool = mgr.get_tool("file_manager")
    skill = tool["instance"]
    out = skill.run(operation="list", path=str(tmp_path))
    assert isinstance(out, SkillResult)
    assert out.success


def test_run_normalizes_failure_without_attribute_error(mgr, tmp_path):
    """失败分支也不能抛 AttributeError（曾因取 ToolResult.error 炸掉整条链路）"""
    from skills.base import SkillResult
    tool = mgr.get_tool("file_manager")
    skill = tool["instance"]
    out = skill.run(operation="write", path=str(tmp_path / "a.txt"))  # 缺 content
    assert isinstance(out, SkillResult)
    assert not out.success
    assert "content" in out.error


def test_mcp_call_passes_dict(mgr, tmp_path):
    f = tmp_path / "mcp.txt"
    out = mgr.mcp_call("file_manager", {"operation": "write", "path": str(f), "content": "mcp\nok"})
    assert out["isError"] is False
    assert f.read_text(encoding="utf-8") == "mcp\nok"


def test_no_tool_declares_legacy_string_args(mgr):
    """不允许再有「所有参数塞进一个 args 字符串」的工具定义

    git_tools 例外：它的 args 是 git 子命令的原生 flag 串（如 ``--oneline 3``），
    本来就是字符串，不是把结构化字段压扁的产物。
    """
    allowed = {"git_tools"}
    offenders = []
    for tool in mgr.tools:
        name = tool.get("name", "")
        if name in allowed:
            continue
        schema = (tool.get("mcp_definition") or {}).get("inputSchema") or {}
        props = schema.get("properties") or {}
        if set(props) == {"operation", "args"}:
            offenders.append(name)
    assert not offenders, f"这些工具还在用 operation+args 字符串协议: {offenders}"
