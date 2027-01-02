"""Lix Link 2.0 兼容层测试（B1-B3，SPEC §9 / AC-11）。"""
import uuid

from lix_core.orchestration import (
    CAP_BATCH_FANOUT, CAP_RECONNECT_RESUME, CapabilityNegotiation, EventLog,
)
from lix_link.compat import LinkGatewayAdapter


def _caps_payload(exts=(CAP_BATCH_FANOUT, CAP_RECONNECT_RESUME), max_fanout=4):
    return {"capabilities": {"protocol_ext": list(exts), "max_fanout": max_fanout,
                             "models": [], "tool_categories": []}}


def test_b1_capability_negotiation_additive_and_1x_fallback():
    gw = LinkGatewayAdapter()
    # 1.0 对端未携带 capabilities -> 协商交集为空，按 1.0 现行为
    p = gw.hello_payload({"unknown_key": "ignored"})
    assert p["capabilities"]["protocol_ext"] == []
    assert p["capabilities"]["max_fanout"] == 0
    # 2.0 对端声明两项 -> 交集生效
    peer = CapabilityNegotiation.from_payload(_caps_payload())
    negotiated = gw.local_caps.negotiate(peer)
    assert negotiated.supports(CAP_BATCH_FANOUT)
    assert negotiated.supports(CAP_RECONNECT_RESUME)


def test_b3_fanout_parallel_and_identical_root():
    calls = []

    def submitter(**kw):
        calls.append(kw)
        return {"task_id": str(uuid.uuid4()), "root_task_id": kw["root_task_id"],
                "status": "SUCCEEDED", "summary": "一致结论"}

    gw = LinkGatewayAdapter(submitter=submitter)
    peers = {t: _caps_payload() for t in ("dev-a", "dev-b", "dev-c")}
    report = gw.submit_fanout(["dev-a", "dev-b", "dev-c"], "请分析",
                              peer_caps=peers)
    assert report.degraded_to_serial is False
    assert len(report.per_target) == 3
    roots = {c["root_task_id"] for c in calls}
    assert len(roots) == 1 and report.root_task_id in roots
    ids = [r["task_id"] for r in report.per_target]
    assert len(set(ids)) == 3, "每目标独立 task_id"
    assert report.unresolved_conflicts == []


def test_b3_fanout_degrades_to_serial_on_1x_peer():
    order = []

    def submitter(**kw):
        order.append(kw["target"])
        return {"task_id": "t-" + kw["target"], "status": "SUCCEEDED",
                "summary": f"结论-{kw['target']}"}

    gw = LinkGatewayAdapter(submitter=submitter)
    report = gw.submit_fanout(["a", "b"], "任务")
    assert report.degraded_to_serial is True
    assert order == ["a", "b"], "1.0 不支持时逐端串行"
    assert len(report.unresolved_conflicts) == 2, "冲突结论并列，不静默取其一"
    assert {c["source_device"] for c in report.unresolved_conflicts} == {"a", "b"}


def test_b2_resume_dedup_and_terminal_never_reexecuted():
    status_calls = []
    events = {"t-1": [{"seq": 1, "status": "RUNNING"}, {"seq": 2, "status": "RUNNING"}],
              "t-2": [{"seq": 1, "status": "FAILED"}]}

    def tasks_fn():
        return [
            {"task_id": "t-1", "root_task_id": "root", "status": "RUNNING"},
            {"task_id": "t-2", "root_task_id": "root", "status": "SUCCEEDED"},
        ]

    def status_fn(tid):
        status_calls.append(tid)
        return {"task_id": tid, "status": "RUNNING" if tid == "t-1" else "SUCCEEDED"}

    log = EventLog()
    gw = LinkGatewayAdapter(status_fn=status_fn, events_fn=lambda tid, since: events[tid],
                            tasks_fn=tasks_fn, event_log=log)
    r1 = gw.resume_pending("root")
    assert len(r1.restored_tasks) == 1
    assert r1.unchanged_terminal == 1
    assert status_calls == ["t-1"], "终态任务绝不重新执行/查询"
    assert len(r1.replayed_events) == 2
    r2 = gw.resume_pending("root")
    assert r2.skipped_duplicates == 2, "同 (task_id, seq) 去重不重复重放"
    assert len(r2.replayed_events) == 0
    assert any(e["payload"].get("event") == "link_resume" for e in log.by_kind("team_event"))


def test_b3_result_id_idempotent_dedup():
    gw = LinkGatewayAdapter()
    assert gw.record_result("res-1", "t-1", {"summary": "ok"}) is True
    assert gw.record_result("res-1", "t-1", {"summary": "ok"}) is False
    assert gw.record_result("res-2", "t-1", {"summary": "ok2"}) is True
