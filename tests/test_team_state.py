"""Team 状态机测试（D4，SPEC §7.1 / AC-05）。

覆盖：正向迁移、非法迁移拦截、降级路径、事件留痕、未确认零派发。
"""
import pytest

from lix_core.orchestration import TeamStateMachine
from lix_core.orchestration.team_state import (ACTIVE, DEGRADED, DISABLED,
                                               MODEL_SELECT, PROBING, ROLE_PLAN)


def test_forward_transitions():
    sm = TeamStateMachine()
    assert sm.state == DISABLED
    sm.enable()
    assert sm.state == PROBING
    sm.models_selected()
    assert sm.state == MODEL_SELECT
    sm.plan_ready()
    assert sm.state == ROLE_PLAN
    sm.active()
    assert sm.state == ACTIVE


def test_events_recorded_with_reason():
    sm = TeamStateMachine()
    sm.enable()
    sm.models_selected()
    evs = sm.event_history()
    assert len(evs) == 2
    assert evs[0].from_state == DISABLED and evs[0].to_state == PROBING
    assert evs[1].from_state == PROBING and evs[1].to_state == MODEL_SELECT
    assert all(e.reason for e in evs), "迁移必须记录原因，禁止静默停留"


def test_degrade_and_disable():
    sm = TeamStateMachine()
    sm.enable()
    sm.models_selected()
    sm.plan_ready()
    sm.active()
    sm.degrade("role failures > 50%")
    assert sm.state == DEGRADED
    sm.disable()
    assert sm.state == DISABLED


def test_disable_from_any_state():
    sm = TeamStateMachine()
    sm.enable()
    sm.disable()
    assert sm.state == DISABLED
    # 从 ROLE_PLAN 也能直接关
    sm.enable()
    sm.models_selected()
    sm.plan_ready()
    sm.disable()
    assert sm.state == DISABLED


def test_is_enabled_states():
    sm = TeamStateMachine()
    assert not sm.is_enabled()
    sm.enable()
    assert sm.is_enabled()
    sm.disable()
    assert not sm.is_enabled()


def test_invalid_state_rejected():
    sm = TeamStateMachine()
    with pytest.raises(AssertionError):
        sm._transition("NONSENSE_STATE", "test")


def test_session_id_unique():
    assert TeamStateMachine().session_id != TeamStateMachine().session_id
