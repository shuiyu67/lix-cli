"""Team 规划器（D3，SPEC §7.3）。

team_plan JSON schema 校验 + 规划生成/失效。
改选模型后旧 plan 整体失效（stale=True），必须重新确认。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


class TeamPlanError(Exception):
    """plan 校验失败，整体拒绝并带字段级错误。"""


@dataclass
class RoleSpec:
    role_id: str
    name: str
    duty: str
    model: str
    depends_on: List[str]
    output_type: str          # diff | report | artifact
    tool_tier: str           # read | write | exec
    budget: Dict[str, Any]
    fallback: Dict[str, Any]
    self_check_cmd: str
    capability_note: str     # general | declared


@dataclass
class TeamPlan:
    version: str
    session_id: str
    created_at: str
    confirmed: bool
    revision: int
    enabled_models: List[str]
    roles: List[RoleSpec]
    stale: bool = False
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return self.raw


_REQUIRED_ROLE_FIELDS = (
    "role_id", "name", "duty", "model", "depends_on", "output_type",
    "tool_tier", "budget", "fallback", "self_check_cmd", "capability_note",
)
_VALID_OUTPUT_TYPES = ("diff", "report", "artifact")
_VALID_TOOL_TIERS = ("read", "write", "exec")
_VALID_CAP_NOTES = ("general", "declared")


def validate_plan(plan_dict: Dict[str, Any]) -> List[str]:
    """校验 plan，返回字段级错误列表（空 = 合法）。整体拒绝式：任何错误都不放行。"""
    errors: List[str] = []
    if not isinstance(plan_dict, dict):
        return ["plan 必须是 JSON 对象"]
    for f in ("version", "session_id", "created_at", "enabled_models", "roles"):
        if f not in plan_dict:
            errors.append(f"缺必填字段: {f}")
    enabled = plan_dict.get("enabled_models") or []
    if not isinstance(enabled, list) or not enabled:
        errors.append("enabled_models 必须是非空列表")
    roles = plan_dict.get("roles") or []
    if not isinstance(roles, list) or not roles:
        errors.append("roles 必须是非空列表")
    role_ids = []
    for i, r in enumerate(roles):
        if not isinstance(r, dict):
            errors.append(f"roles[{i}] 必须是对象")
            continue
        for f in _REQUIRED_ROLE_FIELDS:
            if f not in r:
                errors.append(f"roles[{i}] 缺必填字段: {f}")
        rid = r.get("role_id")
        if rid:
            role_ids.append(rid)
        if r.get("model") and r["model"] not in enabled:
            errors.append(f"roles[{i}].model={r['model']} 不在 enabled_models")
        if r.get("output_type") and r["output_type"] not in _VALID_OUTPUT_TYPES:
            errors.append(f"roles[{i}].output_type 非法: {r['output_type']}")
        if r.get("tool_tier") and r["tool_tier"] not in _VALID_TOOL_TIERS:
            errors.append(f"roles[{i}].tool_tier 非法: {r['tool_tier']}")
        if r.get("capability_note") and r["capability_note"] not in _VALID_CAP_NOTES:
            errors.append(f"roles[{i}].capability_note 非法: {r['capability_note']}")
        fb = r.get("fallback") or {}
        if isinstance(fb, dict) and fb.get("retry", 0) > 1:
            errors.append(f"roles[{i}].fallback.retry 不得超过 1")
        if isinstance(fb, dict) and fb.get("model") and fb["model"] not in enabled:
            errors.append(f"roles[{i}].fallback.model 不在 enabled_models")
    # depends_on 成环检测
    for i, r in enumerate(roles):
        for dep in (r.get("depends_on") or []):
            if dep and dep not in role_ids:
                errors.append(f"roles[{i}].depends_on 引用未知 role_id: {dep}")
    if _has_cycle(roles, role_ids):
        errors.append("depends_on 存在环")
    return errors


def _has_cycle(roles: List[dict], role_ids: List[str]) -> bool:
    graph = {r.get("role_id"): list(r.get("depends_on") or []) for r in roles if r.get("role_id")}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {rid: WHITE for rid in graph}

    def dfs(rid):
        color[rid] = GRAY
        for dep in graph.get(rid, []):
            if dep not in graph:
                continue
            if color[dep] == GRAY:
                return True
            if color[dep] == WHITE and dfs(dep):
                return True
        color[rid] = BLACK
        return False

    for rid in list(graph):
        if color[rid] == WHITE and dfs(rid):
            return True
    return False


class TeamPlanner:
    """规划生成与失效管理。Coordinator 产出草稿，用户确认后生效。"""

    def __init__(self, session_id: str, enabled_models: List[str]):
        self.session_id = session_id
        self.enabled_models = list(enabled_models)
        self._plan: Optional[TeamPlan] = None

    def new_plan(self, roles: List[Dict[str, Any]]) -> TeamPlan:
        """按角色列表生成新 plan（confirmed=False）。"""
        plan_dict = {
            "version": "1.0",
            "session_id": self.session_id,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "confirmed": False,
            "revision": 1,
            "enabled_models": list(self.enabled_models),
            "roles": roles,
        }
        errors = validate_plan(plan_dict)
        if errors:
            raise TeamPlanError("; ".join(errors))
        self._plan = TeamPlan(
            version="1.0", session_id=self.session_id,
            created_at=plan_dict["created_at"], confirmed=False,
            revision=1, enabled_models=list(self.enabled_models),
            roles=[RoleSpec(**r) for r in roles], raw=plan_dict)
        return self._plan

    def confirm(self, plan: TeamPlan) -> TeamPlan:
        plan.confirmed = True
        plan.raw["confirmed"] = True
        return plan

    def mark_stale(self, plan: TeamPlan) -> TeamPlan:
        """改选模型后旧 plan 整体失效，必须重新生成并重新确认。"""
        plan.stale = True
        plan.raw["stale"] = True
        plan.confirmed = False
        plan.raw["confirmed"] = False
        plan.revision += 1
        plan.raw["revision"] = plan.revision
        return plan

    def get_plan(self) -> Optional[TeamPlan]:
        return self._plan

    def replace_enabled_models(self, models: List[str]) -> Optional[TeamPlan]:
        """改选模型：旧 plan 失效并返回（需重新生成确认）。"""
        self.enabled_models = list(models)
        if self._plan is not None:
            self.mark_stale(self._plan)
        return self._plan
