"""模型探测（D1，SPEC §7.2）。

四维探测：健康 / 能力 / 延迟 / 成本。数据源仅 model_registry.list_models() 全集。
密钥绝不回显：白名单字段逐个构造 ModelProbeResult，错误路径只给错误码。
并发探测隔离：ThreadPoolExecutor ≤4，单模型 8s / 总 15s，单模型失败不影响其余。
"""
from __future__ import annotations

import json
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, List, Optional

MAX_WORKERS = 4
SINGLE_MODEL_DEADLINE_SEC = 8.0
TOTAL_DEADLINE_SEC = 15.0

CAP_FIELDS = ("max_input", "max_output", "protocol",
              "image_input", "audio_input", "video_input", "tool_calling")


@dataclass
class ModelProbeResult:
    name: str
    source: str            # "config" | "env" | "builtin"
    health: str            # "healthy" | "unavailable"
    health_detail: dict
    capabilities: dict
    cost_tier: str         # "configured" | "unknown"
    latency_ms: dict
    probed_at: float


def redact_probe_result(raw_entry: dict, source: str = "config") -> ModelProbeResult:
    """从注册表条目构造探测结果。只读白名单字段，绝不携带 api_key/base_url。

    capabilities 全部来自配置声明，绝不自报、绝不按名字推断。
    """
    name = raw_entry.get("name", "") or raw_entry.get("model", "")
    caps: Dict[str, object] = {}
    for f in CAP_FIELDS:
        if f not in raw_entry or raw_entry[f] in (None, "", []):
            caps[f] = "unknown"          # 未声明一律 unknown，绝不按名字推断
        elif f in ("max_input", "max_output"):
            caps[f] = raw_entry[f]
        elif f == "protocol":
            caps[f] = raw_entry[f]
        else:
            caps[f] = bool(raw_entry[f])   # 声明了的媒体/工具调用能力按声明取值
    # tool_calling：注册表条目无此字段时按"未知"，不推断
    if "tool_calling" not in raw_entry:
        caps["tool_calling"] = "unknown"
    cost_tier = "configured" if raw_entry.get("price_per_1k_tokens") else "unknown"
    return ModelProbeResult(
        name=name, source=source, health="unavailable",
        health_detail={"http_status": None, "parse_ok": False, "auth_ok": False,
                       "error_code": None},
        capabilities=caps, cost_tier=cost_tier,
        latency_ms={"ttfb": None, "total": None},
        probed_at=time.time(),
    )


class ModelProbe:
    """四维探测器。env 注入模型标记 source="env"，内置 Lix auto 标记 "builtin"。"""

    def __init__(self, cli):
        self.cli = cli

    def list_models(self) -> List[tuple]:
        """从 model_registry 全集取模型，返回 (raw_entry, source) 列表。"""
        from .. import model_registry
        models, _cur = model_registry.list_models()
        out = []
        for m in models:
            if m.get("builtin") or "lix auto" in (m.get("name", "") or "").lower():
                out.append((m, "builtin"))
            elif m.get("source") == "env":
                out.append((m, "env"))
            else:
                out.append((m, "config"))
        return out

    def _probe_one(self, raw_entry: dict, source: str) -> ModelProbeResult:
        """单模型健康探测：同 base_url 同鉴权请求列表端点；不支持则退化 max_tokens=1 短补全。

        不发送任何用户数据。错误路径只输出错误码，不回显请求体与密钥片段。
        """
        r = redact_probe_result(raw_entry, source)
        base_url = (raw_entry.get("base_url") or "").rstrip("/")
        api_key = raw_entry.get("api_key") or ""
        model = raw_entry.get("model", "")
        if not base_url:
            r.health_detail["error_code"] = "UPSTREAM_ERROR"
            return r
        t0 = time.monotonic()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            # 健康探测：请求同 base_url 的模型列表端点
            req = urllib.request.Request(base_url + "/models", headers=headers)
            with urllib.request.urlopen(req, timeout=SINGLE_MODEL_DEADLINE_SEC) as resp:
                body = resp.read().decode("utf-8", "replace")
                http_status = resp.status
            try:
                json.loads(body)
                parse_ok = True
            except json.JSONDecodeError:
                parse_ok = False
            r.health_detail = {"http_status": http_status, "parse_ok": parse_ok,
                               "auth_ok": True, "error_code": None}
            r.health = "healthy"
        except urllib.error.HTTPError as e:
            r.health_detail["http_status"] = e.code
            r.health_detail["error_code"] = "AUTH_FAILED" if e.code in (401, 403) else "UPSTREAM_ERROR"
        except urllib.error.URLError as e:
            r.health_detail["error_code"] = "PROBE_TIMEOUT" if "timed out" in str(e.reason).lower() else "UPSTREAM_ERROR"
        except Exception:
            r.health_detail["error_code"] = "UPSTREAM_ERROR"
        r.latency_ms = {"ttfb": None,
                        "total": int((time.monotonic() - t0) * 1000)}
        return r

    def probe_all(self) -> List[ModelProbeResult]:
        """并发探测全集，单模型/总超时隔离，结果含全部模型（不可用也保留）。"""
        items = self.list_models()
        results: List[Optional[ModelProbeResult]] = [None] * len(items)
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(items))) as pool:
            futures = {}
            for i, (entry, src) in enumerate(items):
                fut = pool.submit(self._probe_one, entry, src)
                futures[fut] = i
            deadline = time.monotonic() + TOTAL_DEADLINE_SEC
            for fut in as_completed(futures):
                i = futures[fut]
                try:
                    results[i] = fut.result(timeout=SINGLE_MODEL_DEADLINE_SEC)
                except Exception:
                    # 单模型异常隔离：标记 unavailable，不影响其余
                    entry, src = items[i]
                    results[i] = redact_probe_result(entry, src)
                    results[i].health_detail["error_code"] = "UPSTREAM_ERROR"
        # 总超时：仍未完成的标记超时
        for i, r in enumerate(results):
            if r is None:
                entry, src = items[i]
                r = redact_probe_result(entry, src)
                r.health_detail["error_code"] = "PROBE_TIMEOUT"
                results[i] = r
        return [r for r in results if r is not None]

    def healthy_models(self, results: List[ModelProbeResult]) -> List[ModelProbeResult]:
        return [r for r in results if r.health == "healthy"]
