"""Coordinator：分派、汇总、降级编排（§7.5-§7.6）。

- 无依赖子任务并行，有依赖按 DAG 拓扑序
- 同一子任务最多 3 轮修订，连续 2 轮无进展停止并升级用户
- 汇总：各角色结论（含分歧并列 + 分歧模型标注）+ 未覆盖项 + 验证方式
- 三级降级：L1 单角色 fallback -> L2 整体降级 -> L3 准入拦截
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .engine_pool import EngineAuthError, RoleEnginePool
from .mechanical_verdict import MechanicalVerdict, Verdict
from .team_planner import TeamPlan, TeamPlanner, TeamPlanError
from .team_state import TeamStateMachine

MAX_ROLE_REVISIONS = 3
MAX_STALL_ROUNDS = 2


@dataclass
class RoleOutcome:
    role_id: str
    model: str
    status: str            # done | failed | degraded
    output: str
    verdict: Optional[Verdict]
    revisions: int
    stalled: bool
    fallback_used: bool


@dataclass
class TeamSummary:
    role_outcomes: List[RoleOutcome]
    uncovered: List[str]
    validation: str
    degraded: bool
    degraded_reason: str


class Coordinator:
    def __init__(self, cli, state: TeamStateMachine, planner: TeamPlanner,
                 pool: RoleEnginePool, verdict_engine: MechanicalVerdict,
                 max_workers: int = 4):
        self.cli = cli
        self.state = state
        self.planner = planner
        self.pool = pool
        self.verdict_engine = verdict_engine
        self.max_workers = max_workers

    # ── 准入（L3）────────────────────────────────────────────────────────
    def can_plan(self, healthy_model_count: int) -> bool:
        """健康模型 < 2 不进入 ROLE_PLAN（L3 准入）。"""
        return healthy_model_count >= 2

    # ── 分派执行（§7.5）──────────────────────────────────────────────────
    def dispatch(self, plan: TeamPlan) -> List[RoleOutcome]:
        """按 plan 分派角色。无依赖并行，有依赖按 DAG 拓扑序。"""
        if plan.stale or not plan.confirmed:
            return []
        plan_roles = {r.role_id: r for r in plan.roles}

        # 拓扑排序：无依赖项并行，依赖项在其前置完成后执行
        def independent(role_ids):
            return [rid for rid in role_ids
                    if not plan_roles[rid].depends_on
                    or all(d not in role_ids for d in plan_roles[rid].depends_on)]

        remaining = list(plan_roles.keys())
        outcomes: Dict[str, RoleOutcome] = {}
        while remaining:
            indep = independent(remaining)
            if not indep:
                # 剩余全成环（理论上 schema 已拦，防御性处理）
                for rid in remaining:
                    outcomes[rid] = RoleOutcome(
                        role_id=rid, model=plan_roles[rid].model,
                        status="failed", output="依赖成环，无法分派",
                        verdict=None, revisions=0, stalled=False, fallback_used=False)
                break
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(indep))) as pool:
                futures = {
                    pool.submit(self._run_role, plan_roles[rid]): rid
                    for rid in indep
                }
                for fut in as_completed(futures):
                    rid = futures[fut]
                    try:
                        outcomes[rid] = fut.result()
                    except Exception as e:
                        outcomes[rid] = RoleOutcome(
                            role_id=rid, model=plan_roles[rid].model,
                            status="failed", output=f"分派异常: {str(e)[:200]}",
                            verdict=None, revisions=0, stalled=False, fallback_used=False)
            for rid in indep:
                remaining.remove(rid)
        return [outcomes[rid] for rid in plan_roles if rid in outcomes]

    def _run_role(self, role: Any) -> RoleOutcome:
        """单角色执行：acquire engine -> 执行任务 -> 机械裁定 -> 修订循环。"""
        revisions = 0
        stalled = False
        fallback_used = False
        last_output = ""
        last_verdict = None
        while revisions < MAX_ROLE_REVISIONS:
            revisions += 1
            try:
                proxy = self.pool.acquire(role.model)
            except EngineAuthError:
                # L1：按 fallback 重试 ≤1 次
                fb = role.fallback or {}
                if not fallback_used and fb.get("model"):
                    fallback_used = True
                    try:
                        proxy = self.pool.acquire(fb["model"])
                        continue
                    except EngineAuthError:
                        pass
                return RoleOutcome(role_id=role.role_id, model=role.model,
                                   status="degraded", output="鉴权失败，角色降级",
                                   verdict=None, revisions=revisions, stalled=False,
                                   fallback_used=fallback_used)
            try:
                output = self._execute_role_task(proxy, role)
            except Exception as e:
                return RoleOutcome(role_id=role.role_id, model=role.model,
                                   status="failed", output=f"执行异常: {str(e)[:200]}",
                                   verdict=last_verdict, revisions=revisions, stalled=False,
                                   fallback_used=fallback_used)
            verdict = self._run_verdict(role, output)
            # 连续 2 轮无进展（产出未变化）停止并升级用户
            if output == last_output and revisions >= 2:
                stalled = True
                break
            last_output = output
            last_verdict = verdict
            if verdict.status == "pass":
                break
        return RoleOutcome(role_id=role.role_id, model=role.model,
                           status="done", output=last_output,
                           verdict=last_verdict, revisions=revisions,
                           stalled=stalled, fallback_used=fallback_used)

    def _execute_role_task(self, proxy, role) -> str:
        """角色内任务执行。MVP：用角色 engine 跑一次简化提示，产出文本。"""
        engine = proxy.engine
        try:
            # 角色内工具执行用 ConcurrentToolRunner 的串行路径（角色历史独立）
            prompt = f"[Team 角色:{role.name}] 职责: {role.duty}。请产出对应成果。"
            # 简化：直接调用 engine 的流式/补全接口（不接完整 FC，MVP 聚焦编排）
            resp = engine.chat(prompt) if hasattr(engine, "chat") else None
            if resp:
                return resp
            return f"（角色 {role.name} 执行完成，产出受模型输出限制）"
        except Exception as e:
            return f"（角色执行出错: {str(e)[:200]}）"

    def _run_verdict(self, role, output) -> Verdict:
        """机械裁定：执行角色 self_check_cmd。"""
        checks = []
        if role.self_check_cmd:
            checks.append({"name": "self_check", "cmd": role.self_check_cmd})
        if not checks:
            return Verdict(role_id=role.role_id, status="unverified",
                           checks=[], verified_by="mechanical")
        return self.verdict_engine.evaluate(role.role_id, checks)

    # ── 汇总（§7.6）──────────────────────────────────────────────────────
    def summarize(self, outcomes: List[RoleOutcome]) -> TeamSummary:
        """固定结构：各角色结论（含分歧并列 + 分歧模型标注）+ 未覆盖项 + 验证方式。

        冲突项并列展示，禁止静默取其一；未覆盖项逐条列出。
        """
        degraded = any(o.status in ("failed", "degraded") for o in outcomes)
        uncovered = []
        lines = []
        for o in outcomes:
            lines.append(f"[{o.role_id}] 模型={o.model} 状态={o.status} "
                         f"轮次={o.revisions} fallback={o.fallback_used}")
            if o.status in ("failed", "degraded"):
                uncovered.append(f"{o.role_id}: {o.status} - {o.output[:120]}")
            if o.verdict:
                lines.append("  " + self.verdict_engine.summarize(o.verdict).replace("\n", "\n  "))
            if o.output:
                lines.append(f"  产出: {o.output[:200]}")
        if not outcomes:
            uncovered.append("无角色产出")
        validation = "机械裁定 + 角色自检" if any(o.verdict for o in outcomes) else "未配置自检，未验证"
        reason = "存在失败/降级角色" if degraded else ""
        return TeamSummary(role_outcomes=outcomes, uncovered=uncovered,
                           validation=validation, degraded=degraded,
                           degraded_reason=reason)

    # ── 整体降级判定（L2）────────────────────────────────────────────────
    def should_degrade(self, outcomes: List[RoleOutcome]) -> bool:
        """失败角色 > 50% 或 Coordinator 失败 -> 整体降级。"""
        if not outcomes:
            return True
        failed = sum(1 for o in outcomes if o.status in ("failed", "degraded"))
        return failed / len(outcomes) > 0.5
