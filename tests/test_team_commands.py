"""Team 命令族测试（C1，SPEC §8 / AC-04/AC-05/AC-10）。

覆盖：开启/关闭、probe、models 选择与非法名、plan 确认与失效、status、
错误码（TEAM_DISABLED/TEAM_INVALID_SELECTION/TEAM_PLAN_STALE/TEAM_NON_INTERACTIVE）。
"""
import json
from pathlib import Path

from plugins.team_agent import TeamAgentPlugin
from lix_core.orchestration import ModelProbeResult

ROOT = Path(__file__).resolve().parents[1]


def _probe_result(name, health="healthy", source="config"):
    return ModelProbeResult(
        name=name, source=source, health=health,
        health_detail={"http_status": 200 if health == "healthy" else None,
                       "parse_ok": health == "healthy", "auth_ok": health == "healthy",
                       "error_code": None if health == "healthy" else "UPSTREAM_ERROR"},
        capabilities={"max_input": 8192, "max_output": 4096, "protocol": "openai_chat",
                      "image_input": True, "audio_input": False, "video_input": False,
                      "tool_calling": True},
        cost_tier="unknown", latency_ms={"ttfb": None, "total": 50},
        probed_at=0,
    )


def _plugin(cli=None, enabled=("m-a", "m-b")):
    p = TeamAgentPlugin()
    p.cli = cli
    p._init_team()
    p.planner.replace_enabled_models(list(enabled))
    return p


def test_enable_and_probe_summary():
    p = _plugin()
    p.state.enable()
    p.probe_results = [_probe_result("m-a"), _probe_result("m-b", "unavailable")]
    out = p._format_probe_summary(p.probe_results)
    assert "m-a" in out and "m-b" in out
    assert "健康=healthy" in out


def test_disabled_error_codes():
    p = TeamAgentPlugin()
    p.cli = None
    assert "TEAM_DISABLED" in p.command_handler("probe")
    assert "TEAM_DISABLED" in p.command_handler("models")
    assert "TEAM_DISABLED" in p.command_handler("plan")
    assert "TEAM_DISABLED" in p.command_handler("off")  # 未开启时 off


def test_models_invalid_selection():
    p = _plugin()
    p.state.enable()
    p.probe_results = [_probe_result("m-a"), _probe_result("m-b")]
    out = p.command_handler("models m-x,m-a")
    assert "TEAM_INVALID_SELECTION" in out


def test_models_with_spaces_in_name(monkeypatch):
    """模型名含空格（如 Lix auto 4019）时 /team models 仍可正确选中。"""
    p = _plugin()
    p.state.enable()
    monkeypatch.setattr("plugins.team_agent._is_non_tty", lambda: False)
    p.probe_results = [_probe_result("Lix auto 4019"), _probe_result("Lix auto 4019 A")]
    out = p.command_handler("models Lix auto 4019,Lix auto 4019 A")
    assert "已选择模型" in out and "TEAM_INVALID_SELECTION" not in out
    assert p.selected_models == ["Lix auto 4019", "Lix auto 4019 A"]


def test_models_valid_selection_stale(monkeypatch):
    p = _plugin()
    p.state.enable()
    p.probe_results = [_probe_result("m-a"), _probe_result("m-b")]
    # 先生成一个 plan 再改选 -> 触发 stale（mock 为交互环境）
    monkeypatch.setattr("plugins.team_agent._is_non_tty", lambda: False)
    p.planner.new_plan([{"role_id": "r1", "name": "实现", "duty": "d", "model": "m-a",
                         "depends_on": [], "output_type": "diff", "tool_tier": "write",
                         "budget": {"max_calls": 8, "sec": 600},
                         "fallback": {"model": "m-b", "retry": 1},
                         "self_check_cmd": "", "capability_note": "general"}])
    p.selected_models = ["m-a", "m-b"]
    out = p.command_handler("models m-a,m-b")
    assert "已选择模型" in out


def test_plan_confirm_flow():
    p = _plugin()
    p.state.enable()
    p.planner.new_plan([{"role_id": "r1", "name": "实现", "duty": "d", "model": "m-a",
                         "depends_on": [], "output_type": "diff", "tool_tier": "write",
                         "budget": {"max_calls": 8, "sec": 600},
                         "fallback": {"model": "m-b", "retry": 1},
                         "self_check_cmd": "", "capability_note": "general"}])
    p.selected_models = ["m-a", "m-b"]
    out = p.command_handler("plan --confirm")
    assert "职能分配表已确认" in out
    assert "各角色结论" in out and "验证方式" in out
    assert p.state.state in ("ACTIVE", "DEGRADED")


def test_plan_confirm_without_plan():
    p = _plugin()
    p.state.enable()
    out = p.command_handler("plan --confirm")
    assert "TEAM_PLAN_INVALID" in out


def test_plan_stale_rejects_confirm():
    p = _plugin()
    p.state.enable()
    plan = p.planner.new_plan([{"role_id": "r1", "name": "实现", "duty": "d", "model": "m-a",
                                "depends_on": [], "output_type": "diff", "tool_tier": "write",
                                "budget": {"max_calls": 8, "sec": 600},
                                "fallback": {"model": "m-b", "retry": 1},
                                "self_check_cmd": "", "capability_note": "general"}])
    p.selected_models = ["m-a", "m-b"]
    p.planner.confirm(plan)
    p.planner.replace_enabled_models(["m-a", "m-c"])
    out = p.command_handler("plan --confirm")
    assert "TEAM_PLAN_STALE" in out


def test_status_json_output():
    p = _plugin()
    p.state.enable()
    p.selected_models = ["m-a"]
    out = p.command_handler("status --format json")
    assert out.startswith("{"), f"status 应输出纯 JSON，实际: {out[:300]}"
    data = json.loads(out)
    assert data["state"] == "PROBING"
    assert data["selected_models"] == ["m-a"]


def test_off_disposes_engines():
    p = _plugin()
    p.state.enable()
    out = p.command_handler("off")
    assert "已关闭" in out or "已销毁" in out
    assert p.state.state == "DISABLED"


def test_no_healthy_models_error():
    p = _plugin()
    p.state.enable()
    p.probe_results = [_probe_result("m-a", "unavailable"),
                       _probe_result("m-b", "unavailable")]
    out = p._format_probe_summary(p.probe_results)
    assert "TEAM_NO_HEALTHY_MODELS" in out


def test_insufficient_models_error():
    p = _plugin()
    p.state.enable()
    p.probe_results = [_probe_result("m-a"), _probe_result("m-b", "unavailable")]
    out = p._format_probe_summary(p.probe_results)
    assert "TEAM_INSUFFICIENT_MODELS" in out


def test_probe_json_output(monkeypatch):
    p = _plugin()
    p.state.enable()
    # mock 探测：返回预设结果，避免真实网络请求
    monkeypatch.setattr(p.coordinator.probe, "probe_all",
                        lambda: [_probe_result("m-a"), _probe_result("m-b")])
    out = p.command_handler("probe --format json")
    data = json.loads(out)
    assert isinstance(data, list) and len(data) == 2
    assert data[0]["name"] == "m-a"
    assert "health" in data[0] and "capabilities" in data[0]


def test_unknown_subcommand():
    p = _plugin()
    p.state.enable()
    out = p.command_handler("bogus")
    assert "TEAM_PROBE_FAILED" in out or "未知子命令" in out


def test_unified_manager_registers_team_command(tmp_path):
    """统一工具管理器必须加载命令型插件并注册 /team，且不把它塞进模型工具表。"""
    import shutil
    import unified_tool_manager

    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    shutil.copy2(ROOT / "plugins" / "team_agent.py", plugins_dir / "team_agent.py")
    (tmp_path / "plugins_config.py").write_text(
        "ENABLE_TEAM_AGENT = True\n", encoding="utf-8")

    class StubCli:
        def __init__(self):
            self.liugin_commands = {}

        def register_liugin_command(self, name, handler):
            self.liugin_commands[name] = handler

    cli = StubCli()
    um = unified_tool_manager.UnifiedToolManager(cli)
    um._load_plugins(str(plugins_dir))
    assert "team" in cli.liugin_commands
    assert "team_agent" not in um._tools
    assert "TEAM_DISABLED" in cli.liugin_commands["team"]("status")


def test_default_team_agent_enabled_in_real_plugins():
    """产品默认：Team Agent 不隐藏，真实 plugins 目录加载即注册 /team。"""
    import unified_tool_manager

    cfg = (ROOT / "plugins_config.py").read_text(encoding="utf-8")
    assert "ENABLE_TEAM_AGENT = True" in cfg

    class StubCli:
        def __init__(self):
            self.liugin_commands = {}

        def register_liugin_command(self, name, handler):
            self.liugin_commands[name] = handler

    cli = StubCli()
    um = unified_tool_manager.UnifiedToolManager(cli)
    um._load_plugins(str(ROOT / "plugins"))
    assert "team" in cli.liugin_commands
