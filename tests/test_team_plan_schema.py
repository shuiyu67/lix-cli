"""Team plan schema 测试（D3，SPEC §7.3 / AC-06）。

覆盖：必填字段、model 不在 enabled_models、depends_on 成环、fallback.retry>1、
改选失效（stale）、确认流程、能力 unknown 约束。
"""
import pytest

from lix_core.orchestration import TeamPlanError, TeamPlanner, validate_plan


def _role(rid, model="m-a", **extra):
    r = {
        "role_id": rid, "name": "实现", "duty": "职责",
        "model": model, "depends_on": [], "output_type": "diff",
        "tool_tier": "write", "budget": {"max_calls": 8, "sec": 600},
        "fallback": {"model": "m-b", "retry": 1},
        "self_check_cmd": "", "capability_note": "general",
    }
    r.update(extra)
    return r


def _plan(roles, enabled=None):
    return {
        "version": "1.0", "session_id": "s1", "created_at": "2027-01-02T00:00:00",
        "confirmed": False, "revision": 1,
        "enabled_models": enabled or ["m-a", "m-b"],
        "roles": roles,
    }


def test_valid_plan_passes():
    errors = validate_plan(_plan([_role("r1"), _role("r2", "m-b")]))
    assert errors == []


def test_missing_required_field():
    p = _plan([_role("r1")])
    del p["version"]
    errors = validate_plan(p)
    assert any("version" in e for e in errors)


def test_model_not_in_enabled_models():
    errors = validate_plan(_plan([_role("r1", "m-x")], enabled=["m-a", "m-b"]))
    assert any("不在 enabled_models" in e for e in errors)


def test_depends_on_cycle_rejected():
    roles = [_role("r1", depends_on=["r2"]), _role("r2", depends_on=["r1"])]
    errors = validate_plan(_plan(roles))
    assert any("环" in e for e in errors)


def test_fallback_retry_exceeds():
    errors = validate_plan(_plan([_role("r1", fallback={"model": "m-b", "retry": 2})]))
    assert any("retry" in e for e in errors)


def test_fallback_model_not_enabled():
    errors = validate_plan(_plan([_role("r1", fallback={"model": "m-x", "retry": 1})]))
    assert any("fallback.model" in e for e in errors)


def test_invalid_output_type():
    errors = validate_plan(_plan([_role("r1", output_type="bogus")]))
    assert any("output_type" in e for e in errors)


def test_invalid_tool_tier():
    errors = validate_plan(_plan([_role("r1", tool_tier="bogus")]))
    assert any("tool_tier" in e for e in errors)


def test_depends_on_unknown_role():
    errors = validate_plan(_plan([_role("r1", depends_on=["r-missing"])]))
    assert any("未知 role_id" in e for e in errors)


def test_planner_new_plan_and_confirm():
    planner = TeamPlanner("s1", ["m-a", "m-b"])
    plan = planner.new_plan([_role("r1"), _role("r2", "m-b")])
    assert plan.confirmed is False
    planner.confirm(plan)
    assert plan.confirmed is True


def test_planner_invalid_plan_raises():
    planner = TeamPlanner("s1", ["m-a"])
    with pytest.raises(TeamPlanError):
        # model m-b 不在 enabled_models
        planner.new_plan([_role("r1", "m-b")])


def test_model_reselection_marks_stale():
    planner = TeamPlanner("s1", ["m-a", "m-b"])
    plan = planner.new_plan([_role("r1")])
    planner.confirm(plan)
    assert plan.confirmed is True
    # 改选模型 -> 旧 plan 失效
    planner.replace_enabled_models(["m-a", "m-c"])
    assert plan.stale is True
    assert plan.confirmed is False


def test_planner_replace_without_plan_returns_none():
    planner = TeamPlanner("s1", ["m-a"])
    planner.replace_enabled_models(["m-b"])
    assert planner.get_plan() is None
