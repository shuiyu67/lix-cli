"""四级时间预算守卫（A2，SPEC §6）。

职责：
- resolve_budget：配置入口优先级显式解析（config.json lix.budget 块 / CLI / env），
  配置错误在加载时立即失败（指名字段、期望、实际）。
- BudgetGuard：四级预算计时与触发判定，FINALIZING 状态机，本地确定性收尾消息
  （§6.3 格式，禁止「已全部验证」表述）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from .contracts import BudgetEvent, BudgetSpec, BudgetSnapshot

_ENV_MAP = {
    "session": ("LIX_BUDGET_SESSION", "session_budget_sec"),
    "task": ("LIX_BUDGET_TASK", "task_budget_sec"),
    "turn": ("LIX_BUDGET_TURN", "turn_budget_sec"),
    "tool": ("LIX_BUDGET_TOOL", "tool_budget_sec"),
}

_RANGES = {
    "session_budget_sec": (60, 14400),
    "task_budget_sec": (30, 7200),
    "turn_budget_sec": (10, 600),
    "tool_budget_sec": (5, 300),
}


def _resolve_int(raw, field_name: str, low: int, high: int) -> int:
    if raw is None:
        return 0
    if isinstance(raw, bool):
        raise ValueError(f"预算字段 {field_name} 期望整数秒，实际: bool")
    if isinstance(raw, int):
        v = raw
    else:
        s = str(raw).strip()
        try:
            v = int(s)
        except ValueError:
            raise ValueError(f"预算字段 {field_name} 期望整数秒，实际: {raw!r}")
    if v < 0:
        raise ValueError(f"预算字段 {field_name} 不能为负，实际: {v}")
    if v != 0 and not (low <= v <= high):
        raise ValueError(f"预算字段 {field_name} 超出范围 [{low}, {high}]（0=关闭），实际: {v}")
    return v


def resolve_budget(config_block: Dict[str, Any] | None = None,
                   cli_args: Dict[str, Any] | None = None,
                   env: Dict[str, str] | None = None) -> BudgetSpec:
    """显式解析预算规格：config 块 → CLI → env，优先级由调用方按入口传递顺序合并。

    config_block: config.json 的 lix.budget 块（可能为 None/空）
    cli_args: {"budget_session": int|None, ...} 命令行显式值
    env: 进程环境（默认 os.environ）
    """
    merged: Dict[str, Any] = {}
    if isinstance(config_block, dict):
        for k, v in config_block.items():
            if k in _RANGES:
                merged[k] = v
    if isinstance(cli_args, dict):
        for name, (_env, field) in _ENV_MAP.items():
            v = cli_args.get("budget_" + name)
            if v is not None:
                merged[field] = v
    import os
    for name, (env_key, field) in _ENV_MAP.items():
        raw = (env if env is not None else os.environ).get(env_key)
        if raw is not None and raw.strip() != "":
            merged[field] = raw

    if (env if env is not None else os.environ).get("LIX_BUDGET_DISABLED", "").strip() in ("1", "true", "yes", "on"):
        merged = {k: 0 for k in _RANGES}

    warn = merged.get("warn_before_sec", 30)
    if isinstance(warn, str):
        try:
            warn = int(warn)
        except ValueError:
            raise ValueError(f"预算字段 warn_before_sec 期望整数，实际: {warn!r}")
    finalize = merged.get("finalize_turns", 1)
    try:
        finalize = int(finalize)
    except (TypeError, ValueError):
        raise ValueError(f"预算字段 finalize_turns 期望整数，实际: {finalize!r}")

    # SPEC §6.1 建议默认值（未配置的字段取默认，配置为 0 显式关闭）
    def _get(field, default):
        return merged[field] if field in merged else default

    return BudgetSpec(
        session_budget_sec=_resolve_int(_get("session_budget_sec", 1800), "session_budget_sec", 60, 14400),
        task_budget_sec=_resolve_int(_get("task_budget_sec", 900), "task_budget_sec", 30, 7200),
        turn_budget_sec=_resolve_int(_get("turn_budget_sec", 120), "turn_budget_sec", 10, 600),
        tool_budget_sec=_resolve_int(_get("tool_budget_sec", 45), "tool_budget_sec", 5, 300),
        warn_before_sec=warn if 0 <= warn <= 300 else warn,
        finalize_turns=finalize,
    )


@dataclass
class BudgetGuard:
    """四级预算守卫。计时起点由调用方显式调用 mark_* 设定；快照只读。"""
    spec: BudgetSpec
    _t0: float = field(default=0.0, repr=False)
    _task_t0: Optional[float] = field(default=None, repr=False)
    _turn_t0: Optional[float] = field(default=None, repr=False)
    _warned: set = field(default_factory=set, repr=False)
    events: list = field(default_factory=list, repr=False)
    finalizing: bool = False

    # ── 计时入口（由 cli_core 在对应时机调用）─────────────────────────────
    def mark_session_start(self, now: Optional[float] = None) -> None:
        self._t0 = now or time.monotonic()
        self._task_t0 = None
        self._turn_t0 = None

    def mark_task_start(self, now: Optional[float] = None) -> None:
        self._task_t0 = now or time.monotonic()
        self._turn_t0 = None

    def mark_turn_start(self, now: Optional[float] = None) -> None:
        self._turn_t0 = now or time.monotonic()

    def now(self) -> float:
        return time.monotonic()

    # ── 快照与触发判定 ──────────────────────────────────────────────────
    def _remaining(self, t0: Optional[float], budget: int) -> float:
        if not budget or t0 is None:
            return float("inf")
        return budget - (time.monotonic() - t0)

    def snapshot(self) -> BudgetSnapshot:
        return BudgetSnapshot(
            session_remaining=self._remaining(self._t0, self.spec.session_budget_sec),
            task_remaining=self._remaining(self._task_t0, self.spec.task_budget_sec),
            turn_remaining=self._remaining(self._turn_t0, self.spec.turn_budget_sec),
            tool_remaining=float("inf"),   # 工具级剩余由执行器按调用提交时计算
            finalizing=self.finalizing,
        )

    def remaining(self, level: str) -> float:
        snap = self.snapshot()
        return {"session": snap.session_remaining, "task": snap.task_remaining,
                "turn": snap.turn_remaining, "tool": float("inf")}[level]

    def effective_deadline(self, now: Optional[float] = None) -> float:
        """生效 deadline 恒取各活跃级别的最小剩余值（§6.2）。"""
        snap = self.snapshot()
        rem = snap.min_remaining()
        return (now or time.monotonic()) + rem if rem != float("inf") else float("inf")

    def tool_deadline(self, now: Optional[float] = None) -> float:
        """单工具调用 deadline：min(tool_budget, turn/task/session 剩余)。"""
        now = now or time.monotonic()
        turn_left = self._remaining(self._turn_t0, self.spec.turn_budget_sec)
        task_left = self._remaining(self._task_t0, self.spec.task_budget_sec)
        session_left = self._remaining(self._t0, self.spec.session_budget_sec)
        vals = [v for v in (self.spec.tool_budget_sec, turn_left, task_left, session_left) if v > 0]
        return now + min(vals) if vals else float("inf")

    def check_warn(self) -> Optional[BudgetEvent]:
        """各级剩余 ≤ warn_before 且未告警过 → 产出一条 warning 事件（每级一次）。"""
        snap = self.snapshot()
        for level, rem in (("session", snap.session_remaining), ("task", snap.task_remaining),
                           ("turn", snap.turn_remaining)):
            budget = getattr(self.spec, level + "_budget_sec")
            if budget and 0 < rem <= self.spec.warn_before_sec and level not in self._warned:
                self._warned.add(level)
                ev = BudgetEvent(trigger_level=level, used_sec=budget - rem,
                                 budget_sec=budget, trigger_round=len(self.events),
                                 detail={"kind": "budget_warn"})
                self.events.append(ev)
                return ev
        return None

    def check_trigger(self) -> Optional[BudgetEvent]:
        """检查是否触发最终预算（session/task/turn）。已触发返回 None。"""
        if self.finalizing:
            return None
        snap = self.snapshot()
        for level, rem, t0, budget in (
            ("session", snap.session_remaining, self._t0, self.spec.session_budget_sec),
            ("task", snap.task_remaining, self._task_t0, self.spec.task_budget_sec),
            ("turn", snap.turn_remaining, self._turn_t0, self.spec.turn_budget_sec),
        ):
            if budget and t0 is not None and rem <= 0:
                self.finalizing = True
                ev = BudgetEvent(trigger_level=level, used_sec=time.monotonic() - t0,
                                 budget_sec=budget, trigger_round=len(self.events),
                                 detail={"kind": "budget_finalized"})
                self.events.append(ev)
                return ev
        return None

    # ── 收尾消息（§6.3 本地确定性产出，不发新模型请求）────────────────────
    def build_finalize_message(self, completed: list, unfinished: list) -> str:
        ev = self.events[-1] if self.events else None
        level = ev.trigger_level if ev else "turn"
        used = ev.used_sec if ev else 0
        budget = ev.budget_sec if ev else 0
        n = ev.trigger_round + 1 if ev else 1
        lines = [
            f"[预算收尾] 级别: {level} | 已用 {used:.0f}s / 预算 {budget}s | 触发轮次: 第 {n} 轮",
            "已完成:",
        ]
        for item in completed:
            lines.append(f"  - {item}")
        lines.append("未完成项:")
        for item in unfinished:
            if isinstance(item, dict):
                lines.append(
                    f"  - tool_call_id={item.get('id', '')} "
                    f"tool={item.get('tool', '')} "
                    f"状态: {item.get('state', '未开始')} 原因: {item.get('reason', '')}")
            else:
                lines.append(f"  - {item}")
        lines.append("下一步: 继续请重发任务（未完成项已列明，不自动续跑扣费）")
        return "\n".join(lines)
