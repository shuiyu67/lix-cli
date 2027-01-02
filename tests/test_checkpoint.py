"""会话检查点与回退测试（C3）。"""
import json
from types import SimpleNamespace

from lix_core.orchestration import (CHECKPOINT_VERSION, Checkpoint,
                                    CheckpointStore, Verdict, CheckResult)


def _outcome(rid, status="done", verdict_status="pass", model="m-a"):
    v = Verdict(role_id=rid, status=verdict_status,
                checks=[CheckResult("self_check", "true", 0, "")]) if verdict_status else None
    return SimpleNamespace(role_id=rid, status=status, model=model,
                           output=f"产物-{rid}", verdict=v)


def test_only_mechanically_verified_roles_become_checkpoint():
    store = CheckpointStore()
    cp = store.save("s1", 1, [_outcome("r1", "done", "pass"),
                              _outcome("r2", "done", "unverified"),
                              _outcome("r3", "failed", None)])
    assert cp is not None
    assert cp.verified_roles == ["r1"]
    assert "r1" in cp.artifacts and "r2" not in cp.artifacts
    # 凭据等敏感字段绝不进入检查点
    blob = json.dumps(cp.to_dict(), ensure_ascii=False)
    assert "api_key" not in blob and "base_url" not in blob


def test_unverified_only_creates_no_checkpoint():
    store = CheckpointStore()
    assert store.save("s1", 1, [_outcome("r1", "done", "unverified")]) is None
    assert store.latest("s1") is None


def test_version_mismatch_is_rejected():
    assert Checkpoint.from_dict({"version": "other/9"}) is None
    assert Checkpoint.from_dict({}) is None
    assert Checkpoint.from_dict({"version": CHECKPOINT_VERSION, "checkpoint_id": "x",
                                 "session_id": "s1", "created_at": 1,
                                 "plan_revision": 1}) is not None


def test_persistence_and_rollback_without_auto_revision(tmp_path):
    store = CheckpointStore(persist=True, base_dir=str(tmp_path))
    cp1 = store.save("s1", 1, [_outcome("r1", "done", "pass", "m-a")])
    cp2 = store.save("s1", 2, [_outcome("r1", "done", "pass", "m-a"),
                               _outcome("r2", "done", "pass", "m-b")])
    # 新会话重新加载
    reloaded = CheckpointStore(persist=True, base_dir=str(tmp_path))
    items = reloaded.list("s1")
    assert len(items) == 2
    assert reloaded.latest("s1").checkpoint_id == cp2.checkpoint_id
    back = reloaded.rollback(cp1.checkpoint_id, "s1")
    assert back is not None and back.verified_roles == ["r1"]
    assert reloaded.rollback("cp-does-not-exist", "s1") is None
