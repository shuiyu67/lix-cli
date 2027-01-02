"""G4 协作闭环与多模态协商测试（A3 / D4 / D5，AC-07 / AC-08）。"""
import os

import pytest

from lix_core import multimodal
from lix_core.config import env_model_entry
from lix_core.orchestration import (
    BudgetExceededError, CheckResult, Coordinator, CostGuard, EventLog,
    MechanicalVerdict, ResolvedMediaCaps, RoleEnginePool, TeamStateMachine,
    Verdict, resolve_media_caps, resolve_team_budget,
)
from lix_core.orchestration.team_planner import TeamPlan, TeamPlanner, RoleSpec
from lix_core.multimodal import begin_tool_turn, current_cap_sources, file_metadata_text


# ══════════════════════════ A3 三段式媒体协商 ══════════════════════════

def test_resolve_media_caps_three_tier_sources():
    r = resolve_media_caps({}, "openai_chat", env={})
    assert isinstance(r, ResolvedMediaCaps)
    assert r.caps == {"image": True, "audio": False, "video": False}
    assert r.sources["image"] == "declared_default"
    assert r.sources["audio"] == "undeclared"


def test_env_explicit_off_overrides_default_image():
    r = resolve_media_caps({}, "openai_chat", env={"LIX_IMAGE_INPUT": "0"})
    assert r.caps["image"] is False
    assert r.sources["image"] == "user_override"


def test_legacy_declared_false_is_not_overridden():
    """旧配置条目显式 False 原样保留（向后兼容）。"""
    r = resolve_media_caps({"image_input": False}, "openai_chat", env={})
    assert r.caps["image"] is False
    assert r.sources["image"] == "declared"


def test_protocol_degrade_is_hard_gate():
    r = resolve_media_caps({"audio_input": True}, "anthropic",
                           env={"LIX_AUDIO_INPUT": "on"})
    assert r.caps["audio"] is False
    assert r.sources["audio"] == "protocol_unsupported"


def test_config_env_model_entry_explicit_off(monkeypatch):
    for key in ("LIX_IMAGE_INPUT", "LIX_AUDIO_INPUT", "LIX_VIDEO_INPUT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LIX_MODEL", "m1")
    monkeypatch.setenv("LIX_IMAGE_INPUT", "off")
    entry = env_model_entry()
    assert entry["image_input"] is False


def test_file_metadata_text_shows_capability_source(tmp_path):
    p = tmp_path / "a.png"
    # 最小 PNG 魔数即可，detect_media 按魔数判断
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)
    begin_tool_turn({"image": False, "audio": False, "video": False},
                    "anthropic", {"image": "protocol_unsupported"})
    text = file_metadata_text(str(p), "image", "image/png")
    assert "能力来源: protocol_unsupported" in text


# ══════════════════════════ 测试夹具 ══════════════════════════

class _FakeEngine:
    def __init__(self, name, fn=None):
        self.model_name = name
        self.fn = fn or (lambda prompt: f"[{name}] 产出")
        self.shared_conversation_history = []
        self.closed = False

    def generate_response(self, prompt):
        out = self.fn(prompt)
        if isinstance(out, Exception):
            raise out
        return out

    def close(self):
        self.closed = True


class _FakePool:
    def __init__(self, engines, auth_models=()):
        self.engines = engines
        self.auth_models = set(auth_models)
        self.disposed = 0

    def acquire(self, model_name):
        from lix_core.orchestration import EngineAuthError, EngineProxy
        if model_name in self.auth_models:
            raise EngineAuthError(model_name, "auth")
        return EngineProxy(model_name=model_name, engine=self.engines[model_name])

    def dispose_all(self):
        self.disposed += 1
        for e in self.engines.values():
            e.closed = True


def _make_plan(roles, models=("m-a", "m-b", "m-c")):
    role_specs = [RoleSpec(
        role_id=r["role_id"], name=r.get("name", r["role_id"]),
        duty=r.get("duty", "d"), model=r["model"],
        depends_on=r.get("depends_on", []),
        output_type=r.get("output_type", "report"),
        tool_tier=r.get("tool_tier", "read"),
        budget=r.get("budget", {"max_calls": 4, "sec": 60}),
        fallback=r.get("fallback", {}),
        self_check_cmd=r.get("self_check_cmd", ""),
        capability_note="general") for r in roles]
    return TeamPlan(version="1.0", session_id="s1", created_at="now",
                    confirmed=True, revision=1, enabled_models=list(models),
                    roles=role_specs)


def _make_coordinator(pool, cost_limit=0.0, verdict=None):
    state = TeamStateMachine()
    state.enable()
    state.models_selected()
    planner = TeamPlanner(state.session_id, [])
    event_log = EventLog()
    v = verdict or MechanicalVerdict()
    return Coordinator(None, state, planner, pool, v, event_log=event_log,
                       cost_guard=CostGuard(cost_limit)), state, event_log


# ══════════════════════════ AC-07 多模型调用记录 ══════════════════════════

def test_ac07_two_distinct_model_records_and_isolated_history():
    e_a, e_b = _FakeEngine("m-a"), _FakeEngine("m-b")
    pool = _FakePool({"m-a": e_a, "m-b": e_b})
    coord, state, log = _make_coordinator(pool)
    plan = _make_plan([{"role_id": "r1", "model": "m-a"},
                       {"role_id": "r2", "model": "m-b"}])
    outcomes = coord.dispatch(plan)
    assert [o.status for o in outcomes] == ["done", "done"]
    calls = [e["payload"] for e in log.by_kind("team_event")
             if e["payload"].get("event") == "role_call"]
    assert len({c["model"] for c in calls}) >= 2, "同一 Team 会话需 ≥2 个不同 model 标识"
    assert len(e_a.shared_conversation_history) == 2
    assert len(e_b.shared_conversation_history) == 2
    assert e_a.shared_conversation_history != e_b.shared_conversation_history


# ══════════════════════════ AC-08 三级降级 ══════════════════════════

def test_ac08_l1_fallback_retry_once():
    main = _FakeEngine("m-a", lambda p: RuntimeError("boom"))
    fb = _FakeEngine("m-b")
    pool = _FakePool({"m-a": main, "m-b": fb})
    coord, _, log = _make_coordinator(pool)
    plan = _make_plan([{"role_id": "r1", "model": "m-a",
                        "fallback": {"model": "m-b", "retry": 1}}])
    outcomes = coord.dispatch(plan)
    assert outcomes[0].status == "done"
    assert outcomes[0].fallback_used is True
    assert outcomes[0].attempted_models == ["m-a", "m-b"]
    fb_events = [e["payload"] for e in log.by_kind("team_event")
                 if e["payload"].get("event") == "L1_fallback"]
    assert len(fb_events) == 1, "fallback 重试不得超过 1 次"
    assert "原模型未完成" in coord.last_summary.text


def test_ac08_l1_fallback_must_be_in_enabled_models():
    main = _FakeEngine("m-a", lambda p: RuntimeError("boom"))
    other = _FakeEngine("m-z")
    pool = _FakePool({"m-a": main, "m-z": other})
    coord, _, _ = _make_coordinator(pool)
    plan = _make_plan([{"role_id": "r1", "model": "m-a",
                        "fallback": {"model": "m-z", "retry": 1}}],
                      models=("m-a", "m-b"))
    outcomes = coord.dispatch(plan)
    assert outcomes[0].status == "failed"
    assert outcomes[0].fallback_used is False


def test_ac08_l2_degrade_over_half_failed():
    good = _FakeEngine("m-a")
    bad = _FakeEngine("m-b", lambda p: RuntimeError("fail"))
    pool = _FakePool({"m-a": good, "m-b": bad})
    coord, state, log = _make_coordinator(pool)
    plan = _make_plan([{"role_id": "r1", "model": "m-a"},
                       {"role_id": "r2", "model": "m-b"},
                       {"role_id": "r3", "model": "m-b"}])
    coord.dispatch(plan)
    assert state.state == "DEGRADED"
    assert pool.disposed == 1
    summary = coord.last_summary
    assert summary.degraded_level == "L2"
    assert "已完成产物" in summary.text and "失败清单" in summary.text
    assert "已全部验证" not in summary.text
    assert any(e["payload"].get("event") == "L2_degrade" for e in log.by_kind("team_event"))


def test_ac08_budget_exhausted_triggers_l2_and_stops_dispatch(monkeypatch):
    monkeypatch.setattr("lix_core.model_registry.get_model",
                        lambda name=None: {"price_per_1k_tokens": 1.0})
    e_a, e_b = _FakeEngine("m-a"), _FakeEngine("m-b")
    pool = _FakePool({"m-a": e_a, "m-b": e_b})
    coord, state, log = _make_coordinator(pool, cost_limit=0.0001)
    plan = _make_plan([{"role_id": "r1", "model": "m-a"},
                       {"role_id": "r2", "model": "m-b"}])
    coord.dispatch(plan)
    assert state.state == "DEGRADED"
    assert coord.last_summary.degraded_level == "L2"
    assert any(e["payload"].get("event") == "budget_exceeded"
               for e in log.by_kind("team_event"))


def test_ac08_divergence_parallel_and_no_banned_phrase():
    e_a = _FakeEngine("m-a", lambda p: "结论A：应重构")
    e_b = _FakeEngine("m-b", lambda p: "结论B：应保持")
    pool = _FakePool({"m-a": e_a, "m-b": e_b})
    coord, _, _ = _make_coordinator(pool)
    plan = _make_plan([{"role_id": "r1", "model": "m-a"},
                       {"role_id": "r2", "model": "m-b"}])
    coord.dispatch(plan)
    text = coord.last_summary.text
    assert "分歧并列" in text and "模型=m-a" in text and "模型=m-b" in text
    assert "已全部验证" not in text


def test_ac08_stall_two_rounds_and_revision_cap():
    e_a = _FakeEngine("m-a", lambda p: "恒定输出")
    pool = _FakePool({"m-a": e_a})
    coord, _, _ = _make_coordinator(pool, verdict=_AlwaysUnverified())
    plan = _make_plan([{"role_id": "r1", "model": "m-a",
                        "self_check_cmd": "true"}])
    outcomes = coord.dispatch(plan)
    assert outcomes[0].stalled is True
    assert outcomes[0].revisions <= 3
    assert "连续 2 轮无进展" in outcomes[0].note


class _AlwaysUnverified:
    def evaluate(self, role_id, checks, workdir="."):
        return Verdict(role_id=role_id, status="unverified", checks=[],
                       verified_by="mechanical")

    @staticmethod
    def summarize(verdict):
        return f"[{verdict.role_id}] 裁定: unverified（机械验证）"


def test_mechanical_verdict_unverified_never_pass():
    v = MechanicalVerdict()
    # 一条 pass + 一条无法执行 → 整体不得 pass
    assert v.evaluate("r1", [{"name": "ok", "cmd": "python -c \"exit(0)\""},
                             {"name": "empty", "cmd": ""}]).status == "unverified"
    assert v.evaluate("r1", []).status == "unverified"


# ══════════════════════════ D5 成本护栏 ══════════════════════════

def test_cost_guard_declared_price_only(monkeypatch):
    monkeypatch.setattr("lix_core.model_registry.get_model",
                        lambda name=None: {"price_per_1k_tokens": 0.5} if name == "m-a" else {})
    guard = CostGuard(0.4)
    assert guard.spend("m-a", 1000, 0).usd == pytest.approx(0.5)
    with pytest.raises(BudgetExceededError):
        guard.check_limit()
    assert guard.spend("m-z").priced is False, "未配置单价须标 priced=False"
    assert "估算为下界" in guard.format()
    assert resolve_team_budget({}, {"LIX_TEAM_BUDGET_USD": "2.5"}) == 2.5
