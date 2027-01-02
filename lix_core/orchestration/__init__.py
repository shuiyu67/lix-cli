"""编排层（v10.0.0）：并发执行、预算守卫、媒体协商、事件日志、Team Agent。

仅包装配，不在此做任何执行逻辑（code-organization §4）。
"""
from .contracts import (BatchCancelToken, BatchResult, ToolCallSpec,
                        ToolInvocationContext, ToolOutcome, BudgetSpec,
                        BudgetSnapshot, BudgetEvent)
from .event_log import EventLog
from .budget_guard import BudgetGuard, resolve_budget
from .media_negotiator import MediaNegotiator, resolve_media_caps
from .concurrent_runner import ConcurrentToolRunner
from .model_probe import ModelProbe, ModelProbeResult, redact_probe_result
from .engine_pool import RoleEnginePool, EngineProxy, EngineAuthError
from .team_planner import TeamPlanner, TeamPlan, TeamPlanError, validate_plan
from .team_state import TeamStateMachine, StateEvent
from .mechanical_verdict import MechanicalVerdict, Verdict, CheckResult
from .coordinator import Coordinator, TeamSummary, RoleOutcome

__all__ = [
    "BatchCancelToken", "BatchResult", "ToolCallSpec", "ToolInvocationContext",
    "ToolOutcome", "BudgetSpec", "BudgetSnapshot", "BudgetEvent",
    "EventLog", "BudgetGuard", "resolve_budget",
    "MediaNegotiator", "resolve_media_caps", "ConcurrentToolRunner",
    "ModelProbe", "ModelProbeResult", "redact_probe_result",
    "RoleEnginePool", "EngineProxy", "EngineAuthError",
    "TeamPlanner", "TeamPlan", "TeamPlanError", "validate_plan",
    "TeamStateMachine", "StateEvent",
    "MechanicalVerdict", "Verdict", "CheckResult",
    "Coordinator", "TeamSummary", "RoleOutcome",
]
