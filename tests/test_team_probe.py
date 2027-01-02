"""Team Agent 探测测试（D1，SPEC §7.2 / AC-04）。

覆盖：四维探测、失败隔离（单模型异常不影响其余）、密钥不回显、健康模型筛选。
"""
import json
import urllib.request
import urllib.error
from unittest.mock import patch

from lix_core.orchestration import ModelProbe, ModelProbeResult, redact_probe_result


def _make_entry(name, base_url="http://fake.local/v1", api_key="sk-secret-xyz", **extra):
    e = {"name": name, "base_url": base_url, "api_key": api_key, "model": name}
    e.update(extra)
    return e


def _stub_list_models(monkeypatch, entries):
    monkeypatch.setattr("lix_core.model_registry.list_models",
                        lambda *a, **k: (entries, None))


def test_redact_probe_result_never_carries_secrets(monkeypatch):
    """密钥绝不回显：结果字段白名单构造，无 api_key/base_url。"""
    _stub_list_models(monkeypatch, [_make_entry("m1")])
    probe = ModelProbe(cli=None)
    results = probe.probe_all()
    assert len(results) == 1
    r = results[0]
    blob = json.dumps(r.__dict__, ensure_ascii=False, default=str)
    assert "sk-secret-xyz" not in blob, "api_key 不得出现在探测结果"
    assert "base_url" not in blob or "fake.local" not in blob, "base_url 不得回显"


def test_capabilities_from_config_not_inferred(monkeypatch):
    """能力全部来自配置声明，绝不自报、绝不按名字推断。"""
    entry = _make_entry("m1", max_input=2048, image_input=True, protocol="openai_chat")
    _stub_list_models(monkeypatch, [entry])
    probe = ModelProbe(cli=None)
    # 屏蔽真实网络探测，直接测字段构造
    with patch.object(ModelProbe, "_probe_one", return_value=redact_probe_result(entry)):
        results = probe.probe_all()
    r = results[0]
    assert r.capabilities["max_input"] == 2048
    assert r.capabilities["image_input"] is True
    assert r.capabilities["audio_input"] == "unknown", "未声明字段不得推断，应为 unknown"


def test_single_model_failure_isolated(monkeypatch):
    """单模型异常只标 unavailable，不影响其余。"""
    entries = [_make_entry("good1", base_url="http://127.0.0.1:1/v1"),
               _make_entry("bad1", base_url="http://127.0.0.1:1/v1"),
               _make_entry("good2", base_url="http://127.0.0.1:1/v1")]
    _stub_list_models(monkeypatch, entries)
    probe = ModelProbe(cli=None)

    def fake_probe_one(entry, source):
        if entry["name"] == "bad1":
            raise RuntimeError("boom")
        r = redact_probe_result(entry, source)
        r.health = "healthy"
        r.health_detail = {"http_status": 200, "parse_ok": True, "auth_ok": True,
                           "error_code": None}
        return r

    with patch.object(ModelProbe, "_probe_one", side_effect=fake_probe_one):
        results = probe.probe_all()
    by_name = {r.name: r for r in results}
    assert by_name["bad1"].health == "unavailable"
    assert by_name["good1"].health == "healthy"
    assert by_name["good2"].health == "healthy"


def test_healthy_models_filter():
    from lix_core.orchestration import ModelProbeResult
    def mk(name, health):
        return ModelProbeResult(name=name, source="config", health=health,
                                health_detail={}, capabilities={}, cost_tier="unknown",
                                latency_ms={}, probed_at=0)
    results = [mk("a", "healthy"), mk("b", "unavailable"), mk("c", "healthy")]
    probe = ModelProbe(cli=None)
    healthy = probe.healthy_models(results)
    assert [r.name for r in healthy] == ["a", "c"]
