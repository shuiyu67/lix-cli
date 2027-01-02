"""会话内存环形事件缓冲（A4，SPEC §11）。

事件结构 {ts, kind, payload}；kind ∈ tool_start|tool_end|batch_summary|budget_warn|
budget_finalized|team_event。上限 5000 条（建议值），满了丢弃最旧。
极简模式下照常记录（日志不是面板，不违反白名单纪律）。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Dict, List

MAX_EVENTS = 5000

KINDS = ("tool_start", "tool_end", "batch_summary", "budget_warn",
         "budget_finalized", "team_event")


class EventLog:
    """线程安全的会话内事件环形缓冲。"""

    def __init__(self, max_events: int = MAX_EVENTS):
        self._events: deque[Dict[str, Any]] = deque(maxlen=max_events)
        self._lock = threading.Lock()

    def emit(self, kind: str, payload: Dict[str, Any] | None = None) -> None:
        assert kind in KINDS, f"非法事件类型: {kind!r}（合法: {KINDS}）"
        ev = {"ts": time.time(), "kind": kind, "payload": payload or {}}
        with self._lock:
            self._events.append(ev)

    def events(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def by_kind(self, kind: str) -> List[Dict[str, Any]]:
        with self._lock:
            return [e for e in self._events if e["kind"] == kind]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
