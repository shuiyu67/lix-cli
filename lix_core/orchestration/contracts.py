"""编排层契约（A1/A2/A4）：纯数据结构，零 IO、零依赖。

所有 dataclass 是 SPEC §5.1/§6.1/§5.5 的落点，执行器、预算守卫、事件日志只依赖这里。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Optional


# ── §5.1 并发执行器数据结构 ─────────────────────────────────────────────

@dataclass(frozen=True)
class ToolCallSpec:
    index: int            # 在本轮 tool_calls 中的原始下标，回填顺序的唯一依据
    call_id: str          # 模型给的 tool_call id
    tool_name: str
    arguments: dict
    tier: str             # safety.tier_of() 结果："read"|"write"|"exec"


@dataclass
class ToolInvocationContext:
    """单次调用的媒体隔离上下文（§5.4）。worker 内绑定，线程复用无残留。"""
    call_id: str
    caps: dict = field(default_factory=lambda: {"image": False, "audio": False, "video": False})
    protocol: str = "openai_chat"
    deadline: float = 0.0          # monotonic 绝对时刻
    cancel_event: threading.Event = field(default_factory=threading.Event)
    pending_media: list = field(default_factory=list)
    cap_sources: dict = field(default_factory=dict)


@dataclass
class ToolOutcome:
    index: int
    call_id: str
    ok: bool                      # 四个事实各自上报，绝不互相吞并
    timed_out: bool = False
    cancelled: bool = False
    result_text: str = ""
    media_parts: list = field(default_factory=list)
    error_code: Optional[str] = None   # timeout|cancelled|denied|invalid_input|upstream_error|conflict
    duration_ms: int = 0


@dataclass
class BatchResult:
    outcomes: dict                  # index -> ToolOutcome，必有全部下标（含被取消项）
    batch_wall_ms: int = 0
    concurrency_used: int = 0


# ── §5.5 批级取消 ───────────────────────────────────────────────────────

class BatchCancelToken:
    """包装 _tui_cancel / 预算触发取消事件：每阶段间与每个 future 提交前检查。"""

    def __init__(self, cancel_event: Optional[threading.Event] = None):
        self._event = cancel_event or threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    @property
    def event(self) -> threading.Event:
        return self._event


# ── §6.1 四级时间预算 ───────────────────────────────────────────────────

@dataclass(frozen=True)
class BudgetSpec:
    """frozen 预算规格。所有字段秒；0 = 该级关闭。"""
    session_budget_sec: int = 1800   # 会话总时长
    task_budget_sec: int = 900       # 单条用户请求时长
    turn_budget_sec: int = 120       # 单轮（一次模型调用 + 其工具批）
    tool_budget_sec: int = 45        # 单个工具调用
    warn_before_sec: int = 30        # 触发前告警提前量
    finalize_turns: int = 1          # 预算触发后允许的收尾动作轮数（固定 1）


@dataclass
class BudgetSnapshot:
    """某时刻四级预算的剩余快照（单调不减不回退）。"""
    session_remaining: float
    task_remaining: float
    turn_remaining: float
    tool_remaining: float
    finalizing: bool = False          # 是否已进入 FINALIZING

    def min_remaining(self) -> float:
        """生效 deadline 恒取各活跃级别的最小剩余值（§6.2 优先级）。"""
        vals = [v for v in (self.session_remaining, self.task_remaining,
                            self.turn_remaining, self.tool_remaining) if v > 0]
        return min(vals) if vals else float("inf")


@dataclass
class BudgetEvent:
    """预算事件：trigger_level 取 session/task/turn/tool，用于收尾消息与事件日志。"""
    trigger_level: str
    used_sec: float
    budget_sec: float
    trigger_round: int
    detail: dict = field(default_factory=dict)
