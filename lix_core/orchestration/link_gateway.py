"""Lix Link 2.0 协议接口（B1-B3，SPEC §9）。

仅定义协议与纯数据契约；实现在 lix_link/compat.py。
1.0 的协议名、9294/9295 端口、握手串、错误码、防环/跳数、离线队列 TTL 全部冻结；
2.0 全部走 auth.hello / auth.ok payload 中可选加法字段 capabilities。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

CAP_BATCH_FANOUT = "batch.fanout/1"
CAP_RECONNECT_RESUME = "reconnect.resume/1"
CAPABILITIES_KEY = "capabilities"

TERMINAL_STATES = frozenset(("SUCCEEDED", "FAILED", "TIMEOUT", "CANCELLED", "REJECTED"))
PENDING_STATES = frozenset(("PENDING", "RUNNING", "QUEUED", "DISPATCHED"))


@dataclass
class CapabilityNegotiation:
    """能力协商字段（auth.hello / auth.ok payload 可选加法项）。"""
    protocol_ext: List[str] = field(default_factory=list)
    max_fanout: int = 4
    models: List[str] = field(default_factory=list)
    tool_categories: List[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: Optional[dict]) -> "CapabilityNegotiation":
        raw = (payload or {}).get(CAPABILITIES_KEY)
        if not isinstance(raw, dict):
            # 未携带 capabilities：按 1.0 现行为（无扩展交集、不扇出）
            return cls(protocol_ext=[], max_fanout=0)
        try:
            max_fanout = max(0, int(raw.get("max_fanout", 0)))
        except (TypeError, ValueError):
            max_fanout = 4
        exts = raw.get("protocol_ext") or []
        return cls(protocol_ext=[str(x) for x in exts] if isinstance(exts, list) else [],
                   max_fanout=max_fanout,
                   models=list(raw.get("models") or []) if isinstance(raw.get("models"), list) else [],
                   tool_categories=(list(raw.get("tool_categories") or [])
                                    if isinstance(raw.get("tool_categories"), list) else []))

    def to_payload(self) -> Dict[str, Any]:
        return {CAPABILITIES_KEY: {
            "protocol_ext": list(self.protocol_ext),
            "max_fanout": self.max_fanout,
            "models": list(self.models),
            "tool_categories": list(self.tool_categories),
        }}

    def negotiate(self, peer: Optional["CapabilityNegotiation"]) -> "CapabilityNegotiation":
        """交集协商：对端未携带 capabilities 或交集为空 -> 全部按 1.0 现行为。"""
        if peer is None:
            return CapabilityNegotiation(protocol_ext=[], max_fanout=0)
        return CapabilityNegotiation(
            protocol_ext=[e for e in self.protocol_ext if e in peer.protocol_ext],
            max_fanout=min(self.max_fanout, peer.max_fanout),
            models=[m for m in self.models if m in peer.models],
            tool_categories=[c for c in self.tool_categories if c in peer.tool_categories],
        )

    def supports(self, ext: str) -> bool:
        return ext in self.protocol_ext


@dataclass
class FanoutReport:
    root_task_id: str
    per_target: List[Dict[str, Any]] = field(default_factory=list)
    unresolved_conflicts: List[Dict[str, Any]] = field(default_factory=list)
    degraded_to_serial: bool = False


@dataclass
class ResumeReport:
    root_task_id: str
    restored_tasks: List[Dict[str, Any]] = field(default_factory=list)
    replayed_events: List[Dict[str, Any]] = field(default_factory=list)
    skipped_duplicates: int = 0
    unchanged_terminal: int = 0


@runtime_checkable
class LinkGateway(Protocol):
    def submit_fanout(self, targets: List[str], prompt: str,
                      files: Optional[List[str]] = None,
                      timeout_sec: int = 300,
                      metadata: Optional[Dict[str, Any]] = None) -> FanoutReport: ...

    def resume_pending(self, root_task_id: str) -> ResumeReport: ...
