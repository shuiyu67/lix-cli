"""A2 四级时间预算守卫测试（SPEC §6 / §17）。

覆盖：resolve_budget 显式解析与配置错误大声失败、四级触发、FINALIZING 状态、
收尾消息格式（禁止「已全部验证」表述）、env/CLI 优先级、LIX_BUDGET_DISABLED 全关。
"""
import pytest

from lix_core.orchestration import BudgetGuard, BudgetSpec, resolve_budget


# ── resolve_budget：显式解析 ──────────────────────────────────────────────

def test_resolve_budget_defaults_and_cli_override():
    spec = resolve_budget(env={})
    assert spec.session_budget_sec == 1800
    assert spec.task_budget_sec == 900
    assert spec.turn_budget_sec == 120
    assert spec.tool_budget_sec == 45

    spec2 = resolve_budget(cli_args={"budget_turn": 60, "budget_tool": 0}, env={})
    assert spec2.turn_budget_sec == 60
    assert spec2.tool_budget_sec == 0, "0=关闭该级"


def test_resolve_budget_env_override_and_cli_priority():
    env = {"LIX_BUDGET_SESSION": "3600", "LIX_BUDGET_TURN": "90"}
    spec = resolve_budget(env=env)
    assert spec.session_budget_sec == 3600
    assert spec.turn_budget_sec == 90
    # 优先级：env 注入（评测/覆盖用）最高，其次 CLI，config 最低
    spec2 = resolve_budget(cli_args={"budget_turn": 30}, env=env)
    assert spec2.turn_budget_sec == 90, "env 注入应优先于 CLI（SPEC §6.5 入口顺序 config→CLI→env）"
    spec3 = resolve_budget(cli_args={"budget_turn": 30}, env={})
    assert spec3.turn_budget_sec == 30, "无 env 时 CLI 生效"
    assert spec2.session_budget_sec == 3600


def test_resolve_budget_config_block_read():
    block = {"session_budget_sec": 7200, "turn_budget_sec": 200}
    spec = resolve_budget(config_block=block, env={})
    assert spec.session_budget_sec == 7200
    assert spec.turn_budget_sec == 200


def test_resolve_budget_disabled_flag_zeroes_all():
    env = {"LIX_BUDGET_DISABLED": "1", "LIX_BUDGET_TURN": "90"}
    spec = resolve_budget(env=env)
    assert spec.turn_budget_sec == 0
    assert spec.session_budget_sec == 0


def test_resolve_budget_config_errors_fail_loudly():
    """配置错误在加载时立即失败，指名字段、期望、实际。"""
    with pytest.raises(ValueError, match="session_budget_sec"):
        resolve_budget(config_block={"session_budget_sec": -5}, env={})
    with pytest.raises(ValueError, match="turn_budget_sec"):
        resolve_budget(config_block={"turn_budget_sec": 5}, env={})  # 低于下限 10
    with pytest.raises(ValueError, match="task_budget_sec"):
        resolve_budget(config_block={"task_budget_sec": "abc"}, env={})


# ── BudgetGuard：四级触发与状态 ───────────────────────────────────────────

def _guard(turn=10, task=0, session=0, tool=0, warn=2):
    return BudgetGuard(spec=BudgetSpec(
        session_budget_sec=session, task_budget_sec=task,
        turn_budget_sec=turn, tool_budget_sec=tool, warn_before_sec=warn))


def test_turn_budget_triggers_finalizing():
    g = _guard(turn=10)
    g.mark_session_start()
    g.mark_task_start()
    g.mark_turn_start()
    assert g.check_trigger() is None
    ev = g.check_trigger()
    assert ev is None and g.finalizing is False
    import time
    time.sleep(10.1)
    ev = g.check_trigger()
    assert ev is not None and ev.trigger_level == "turn"
    assert g.finalizing is True
    # 已触发后重复检查返回 None，状态不回退
    assert g.check_trigger() is None


def test_turn_budget_deadline_and_min_remaining():
    g = _guard(turn=10)
    g.mark_turn_start()
    snap = g.snapshot()
    assert snap.turn_remaining <= 10 and snap.min_remaining() <= 10
    dl = g.effective_deadline()
    assert dl > 0


def test_all_zero_budget_never_triggers():
    g = BudgetGuard(spec=BudgetSpec(session_budget_sec=0, task_budget_sec=0,
                                    turn_budget_sec=0, tool_budget_sec=0))
    g.mark_session_start()
    g.mark_task_start()
    g.mark_turn_start()
    import time
    time.sleep(0.1)
    assert g.check_trigger() is None
    assert g.finalizing is False


def test_warn_before_emits_once_per_level():
    # turn 预算小到能立即触发 warn（rem <= warn_before）
    g = _guard(turn=2, warn=2)
    g.mark_turn_start()
    ev1 = g.check_warn()
    assert ev1 is not None and ev1.trigger_level == "turn"
    # 同级别只告警一次
    assert g.check_warn() is None


def test_session_triggers_before_turn_when_configured():
    g = BudgetGuard(spec=BudgetSpec(session_budget_sec=5, task_budget_sec=0,
                                    turn_budget_sec=3600, tool_budget_sec=0))
    g.mark_session_start()
    g.mark_task_start()
    g.mark_turn_start()
    import time
    time.sleep(5.1)
    ev = g.check_trigger()
    assert ev is not None and ev.trigger_level == "session"


# ── 收尾消息（§6.3 格式与红线）────────────────────────────────────────────

def test_finalize_message_format_and_no_forbidden_wording():
    g = _guard(turn=5)
    g.mark_session_start()
    g.mark_task_start()
    g.mark_turn_start()
    import time
    time.sleep(5.1)
    g.check_trigger()
    msg = g.build_finalize_message(
        completed=["第 1 轮: 工具结果已回填"],
        unfinished=[{"id": "c9", "tool": "read_x", "state": "超时", "reason": "timeout"}])
    assert "[预算收尾]" in msg and "级别: turn" in msg
    assert "未完成项" in msg and "tool_call_id=c9" in msg
    # 红线：禁止「已全部验证」「已全部完成」表述
    assert "已全部验证" not in msg
    assert "已全部完成" not in msg
    assert "不自动续跑扣费" in msg
