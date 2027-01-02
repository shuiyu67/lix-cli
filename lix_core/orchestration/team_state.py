"""Team 状态机与会话事件存储（D4/§7.5）。

状态迁移：DISABLED -> PROBING -> MODEL_SELECT -> ROLE_PLAN -> ACTIVE；
降级路径：ROLE_PLAN/ACTIVE -> DEGRADED -> DISABLED。
所有迁移事件与原因写入会话内存事件列表，禁止静默停留。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List

DISABLED = "DISABLED"
PROBING = "PROBING"
MODEL_SELECT = "MODEL_SELECT"
ROLE_PLAN = "ROLE_PLAN"
ACTIVE = "ACTIVE"
DEGRADED = "DEGRADED"

_ALL_STATES = (DISABLED, PROBING, MODEL_SELECT, ROLE_PLAN, ACTIVE, DEGRADED)


@dataclass
class StateEvent:
    from_state: str
    to_state: str
    reason: str
    ts: float = field(default_factory=time.time)
    detail: Dict[str, Any] = field(default_factory=dict)


class TeamStateMachine:
    def __init__(self):
        self.state = DISABLED
        self.session_id = str(uuid.uuid4())
        self.events: List[StateEvent] = []

    def _transition(self, to_state: str, reason: str, detail: Dict[str, Any] | None = None) -> StateEvent:
        assert to_state in _ALL_STATES, f"非法状态: {to_state}"
        ev = StateEvent(from_state=self.state, to_state=to_state,
                        reason=reason, detail=detail or {})
        self.events.append(ev)
        self.state = to_state
        return ev

    # ── 正向迁移 ────────────────────────────────────────────────────────
    def enable(self) -> StateEvent:
        """开启 Team：DISABLED -> PROBING。"""
        return self._transition(PROBING, "team enabled")

    def models_selected(self) -> StateEvent:
        """健康模型已选定：PROBING -> MODEL_SELECT。"""
        return self._transition(MODEL_SELECT, "models selected")

    def plan_ready(self) -> StateEvent:
        """plan 已确认：MODEL_SELECT -> ROLE_PLAN。"""
        return self._transition(ROLE_PLAN, "plan confirmed")

    def active(self) -> StateEvent:
        """角色分派执行中：ROLE_PLAN -> ACTIVE。"""
        return self._transition(ACTIVE, "dispatch started")

    # ── 降级与关闭 ──────────────────────────────────────────────────────
    def degrade(self, reason: str, detail: Dict[str, Any] | None = None) -> StateEvent:
        """整体降级：ROLE_PLAN/ACTIVE -> DEGRADED。"""
        return self._transition(DEGRADED, reason, detail)

    def disable(self) -> StateEvent:
        """关闭 Team：任意状态 -> DISABLED，并销毁全部角色 engine。"""
        return self._transition(DISABLED, "team disabled")

    # ── 查询 ────────────────────────────────────────────────────────────
    def is_enabled(self) -> bool:
        return self.state in (PROBING, MODEL_SELECT, ROLE_PLAN, ACTIVE)

    def event_history(self) -> List[StateEvent]:
        return list(self.events)
