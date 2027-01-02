"""Coordinator：分派、汇总、降级编排（§7.5-§7.6，D4/D5）。

- 无依赖子任务并行，有依赖按 DAG 拓扑序；每角色独立 engine、独立历史
- 同一子任务最多 3 轮修订、连续 2 轮无进展停止并升级用户
- 汇总固定结构：各角色结论（含分歧并列 + 分歧模型标注）+ 未覆盖项 + 验证方式
- 三级降级：L1 单角色 fallback 重试 <=1 -> L2 整体降级（>50% 失败 / Coordinator 失败 /
  预算耗尽，停新分派 + 产物 + 失败清单 + dispose_all）-> L3 准入拦截
- 禁用「已全部验证」表述；unverified 禁止标 pass
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .cost_guard import BudgetExceededError, CostGuard
from .engine_pool import EngineAuthError, RoleEnginePool
from .event_log import EventLog
from .mechanical_verdict import MechanicalVerdict, Verdict
from .team_planner import TeamPlan, TeamPlanner, TeamPlanError
from .team_state import TeamStateMachine

MAX_ROLE_REVISIONS = 3
MAX_STALL_ROUNDS = 2
BANNED_PHRASE = "已全部验证"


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
    attempted_models: List[str] = field(default_factory=list)
    note: str = ""


@dataclass
class TeamSummary:
    role_outcomes: List[RoleOutcome]
    uncovered: List[str]
    validation: str
    degraded: bool
    degraded_reason: str
    degraded_level: str = ""           # "" | "L2" | "L3"
    divergences: List[str] = field(default_factory=list)
    completed_artifacts: List[str] = field(default_factory=list)
    failed_list: List[str] = field(default_factory=list)
    cost_text: str = ""
    text: str = ""

    def format_text(self) -> str:
        """统一对外交付文本（固定结构：各角色结论 + 未覆盖项 + 验证方式）。"""
        return self.text or "无角色产出"


class Coordinator:
    def __init__(self, cli, state: TeamStateMachine, planner: TeamPlanner,
                 pool: RoleEnginePool, verdict_engine: MechanicalVerdict,
                 max_workers: int = 4, cost_guard: Optional[CostGuard] = None,
                 event_log: Optional[EventLog] = None,
                 checkpoint_store=None):
        self.cli = cli
        self.state = state
        self.planner = planner
        self.pool = pool
        self.verdict_engine = verdict_engine
        self.max_workers = max_workers
        self.cost_guard = cost_guard or CostGuard()
        self.event_log = event_log
        self.checkpoint_store = checkpoint_store
        self.last_summary: Optional[TeamSummary] = None

    def _emit(self, payload: Dict[str, Any]) -> None:
        if self.event_log is not None:
            self.event_log.emit("team_event", payload)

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
        enabled = set(plan.enabled_models)
        try:
            self.state.active()
        except AssertionError:
            pass
        self._emit({"event": "dispatch_start", "session_id": plan.session_id,
                    "roles": list(plan_roles.keys())})

        outcomes: Dict[str, RoleOutcome] = {}
        try:
            remaining = list(plan_roles.keys())
            while remaining:
                indep = [rid for rid in remaining
                         if not plan_roles[rid].depends_on
                         or all(d not in remaining for d in plan_roles[rid].depends_on)]
                if not indep:
                    for rid in remaining:
                        outcomes[rid] = RoleOutcome(
                            role_id=rid, model=plan_roles[rid].model,
                            status="failed", output="依赖成环，无法分派",
                            verdict=None, revisions=0, stalled=False, fallback_used=False,
                            attempted_models=[], note="依赖成环")
                    break
                with ThreadPoolExecutor(max_workers=min(self.max_workers, len(indep))) as ex:
                    futures = {ex.submit(self._run_role, plan_roles[rid], enabled): rid
                               for rid in indep}
                    for fut in as_completed(futures):
                        rid = futures[fut]
                        try:
                            outcomes[rid] = fut.result()
                        except BudgetExceededError:
                            # 预算耗尽立即停止新分派，进入 L2
                            self._emit({"event": "budget_exceeded", "role_id": rid,
                                        "cost": self.cost_guard.usage.to_dict()})
                            for pending in indep:
                                if pending not in outcomes:
                                    outcomes[pending] = RoleOutcome(
                                        role_id=pending, model=plan_roles[pending].model,
                                        status="failed", output="TEAM_BUDGET_EXCEEDED：预算耗尽，停止分派",
                                        verdict=None, revisions=0, stalled=False,
                                        fallback_used=False, attempted_models=[],
                                        note="TEAM_BUDGET_EXCEEDED")
                            break
                        except Exception as e:
                            outcomes[rid] = RoleOutcome(
                                role_id=rid, model=plan_roles[rid].model,
                                status="failed", output=f"分派异常: {str(e)[:200]}",
                                verdict=None, revisions=0, stalled=False,
                                fallback_used=False, attempted_models=[], note="Coordinator 异常")
                if any(o.note == "TEAM_BUDGET_EXCEEDED" for o in outcomes.values()):
                    break
                for rid in indep:
                    if rid in remaining:
                        remaining.remove(rid)
        except Exception as e:
            # Coordinator 整体失败 -> L2
            self._L2_degrade(f"Coordinator 失败: {str(e)[:160]}", list(outcomes.values()))
            self.last_summary = self.summarize(list(outcomes.values()), "L2",
                                               f"Coordinator 失败: {str(e)[:160]}")
            self._maybe_checkpoint(plan, list(outcomes.values()))
            return list(outcomes.values())

        result = [outcomes[rid] for rid in plan_roles if rid in outcomes]
        if self.should_degrade(result):
            reason = "失败角色超过 50%" if result else "无角色产出"
            self._L2_degrade(reason, result)
            self.last_summary = self.summarize(result, "L2", reason)
        else:
            self.last_summary = self.summarize(result)
        self._maybe_checkpoint(plan, result)
        return result

    def _maybe_checkpoint(self, plan: TeamPlan, outcomes: List[RoleOutcome]) -> None:
        """C3：仅通过机械验证的角色状态进入检查点，不自动重跑失败项。"""
        if self.checkpoint_store is not None:
            self.checkpoint_store.save(plan.session_id, plan.revision, outcomes)

    def _L2_degrade(self, reason: str, outcomes: List[RoleOutcome]) -> None:
        """L2 整体降级：写状态机事件 + EventLog + dispose_all。"""
        affected = [o.role_id for o in outcomes if o.status in ("failed", "degraded")]
        try:
            self.state.degrade(reason, {"affected_roles": affected,
                                        "completed": [o.role_id for o in outcomes
                                                      if o.status == "done"]})
        except AssertionError:
            pass
        self.pool.dispose_all()
        self._emit({"event": "L2_degrade", "reason": reason,
                    "affected_roles": affected,
                    "completed_artifacts": [o.role_id for o in outcomes
                                            if o.status == "done" and o.output]})

    # ── 单角色执行 + L1 fallback ─────────────────────────────────────────
    def _run_role(self, role: Any, enabled_models: set) -> RoleOutcome:
        """单角色执行：acquire engine -> 真实调用 -> 机械裁定 -> 修订循环。"""
        revisions = 0
        stalled = False
        fallback_used = False
        last_output = ""
        prev_output = ""
        last_verdict = None
        attempted: List[str] = []
        current_model = role.model
        budget = role.budget or {}
        max_calls = int(budget.get("max_calls", 0) or 0)
        sec_limit = float(budget.get("sec", 0) or 0)
        started = time.monotonic()
        fb = role.fallback or {}
        fb_model = fb.get("model")
        fb_retry = int(fb.get("retry", 1) or 0)
        fb_allowed = bool(fb_model) and 0 < fb_retry <= 1 and fb_model in enabled_models

        while revisions < MAX_ROLE_REVISIONS:
            if max_calls > 0 and len(attempted) >= max_calls:
                return self._role_fail(role, current_model, attempted, revisions,
                                       stalled, fallback_used, "TEAM_BUDGET_EXCEEDED: 单角色调用上限",
                                       "degraded")
            if sec_limit > 0 and (time.monotonic() - started) > sec_limit:
                return self._role_fail(role, current_model, attempted, revisions,
                                       stalled, fallback_used, "TEAM_BUDGET_EXCEEDED: 单角色超时",
                                       "degraded")
            revisions += 1
            # L1：本轮先跑当前模型，失败时同轮内切换 fallback 最多 1 次（不额外占修订轮）
            chain = [current_model]
            if not fallback_used and fb_allowed:
                chain.append(fb_model)
            output = ""
            for model in chain:
                try:
                    proxy = self.pool.acquire(model)
                    attempted.append(model)
                    output = self._execute_role_task(proxy, role)
                    self.cost_guard.spend(model)
                    self.cost_guard.check_limit()
                    if model != role.model:
                        fallback_used = True
                        current_model = model
                    break
                except BudgetExceededError:
                    raise  # 预算耗尽走 L2 整体降级
                except Exception as e:
                    is_auth = isinstance(e, EngineAuthError)
                    code = "TEAM_ENGINE_AUTH_FAILED" if is_auth else type(e).__name__
                    if model == role.model and not fallback_used and fb_allowed:
                        fallback_used = True
                        current_model = fb_model
                        self._emit({"event": "L1_fallback", "role_id": role.role_id,
                                    "from": role.model, "to": fb_model, "reason": code})
                        continue
                    return self._role_fail(role, current_model, attempted, revisions,
                                           stalled, fallback_used,
                                           f"原模型未完成（{code}）: {str(e)[:160]}",
                                           "degraded" if is_auth else "failed")

            verdict = self._run_verdict(role, output)
            # 连续 2 轮无进展（产出未变化）停止并升级用户
            if revisions >= 2 and output == prev_output:
                stalled = True
                last_output, last_verdict = output, verdict
                break
            prev_output = output
            last_output, last_verdict = output, verdict
            if not role.self_check_cmd:
                # 无自检命令：标 unverified 即止，不重复调用烧 token，也不宣称已验证
                break
            if verdict.status == "pass":
                break

        note = ""
        if fallback_used:
            note = f"原模型未完成，由 fallback 模型 {current_model} 接管"
        if stalled:
            note = (note + "；" if note else "") + "连续 2 轮无进展，需人工介入"
        return RoleOutcome(role_id=role.role_id, model=current_model,
                           status="done", output=last_output,
                           verdict=last_verdict, revisions=revisions,
                           stalled=stalled, fallback_used=fallback_used,
                           attempted_models=attempted, note=note)

    @staticmethod
    def _role_fail(role, model, attempted, revisions, stalled,
                   fallback_used, reason, status) -> RoleOutcome:
        return RoleOutcome(role_id=role.role_id, model=model, status=status,
                           output=reason, verdict=None, revisions=revisions,
                           stalled=stalled, fallback_used=fallback_used,
                           attempted_models=attempted, note="原模型未完成")

    def _execute_role_task(self, proxy, role) -> str:
        """角色内真实调用独立 engine；角色历史独立，绝不写主会话历史。"""
        engine = proxy.engine
        prompt = (f"[Team 角色:{role.name}] 职责: {role.duty}。"
                  f"输出类型: {role.output_type}；工具权限级别: {role.tool_tier}。请产出对应成果。")
        generate = getattr(engine, "generate_response", None)
        if not callable(generate):
            raise RuntimeError("角色 engine 缺少 generate_response，无法执行")
        resp = generate(prompt)
        output = resp if isinstance(resp, str) else str(resp or "")
        # 独立历史
        hist = getattr(engine, "shared_conversation_history", None)
        if isinstance(hist, list):
            hist.extend([{"role": "user", "content": prompt},
                         {"role": "assistant", "content": output}])
        self._emit({"event": "role_call", "role_id": role.role_id,
                    "model": proxy.model_name, "tier": role.tool_tier,
                    "output_len": len(output)})
        return output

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
    def summarize(self, outcomes: List[RoleOutcome], degrade_level: str = "",
                  degrade_reason: str = "") -> TeamSummary:
        """固定结构：各角色结论（含分歧并列 + 分歧模型标注）+ 未覆盖项 + 验证方式。"""
        degraded = bool(degrade_level) or any(o.status in ("failed", "degraded") for o in outcomes)
        uncovered: List[str] = []
        failed_list: List[str] = []
        artifacts: List[str] = []
        lines: List[str] = ["各角色结论:"]

        for o in outcomes:
            lines.append(f"  [{o.role_id}] 模型={o.model} 状态={o.status} "
                         f"轮次={o.revisions} fallback={o.fallback_used}"
                         + (f" 尝试模型={','.join(o.attempted_models)}" if o.attempted_models else ""))
            if o.note:
                lines.append(f"    备注: {o.note}")
            if o.verdict:
                lines.append("    " + self.verdict_engine.summarize(o.verdict).replace("\n", "\n    "))
            if o.status in ("failed", "degraded"):
                uncovered.append(f"{o.role_id}: {o.status} - {o.output[:120]}")
                failed_list.append(f"{o.role_id}（{o.model}）: {o.output[:100]}")
            elif o.output:
                artifacts.append(f"{o.role_id}: {o.output[:160]}")
                lines.append(f"    产出: {o.output[:200]}")

        # 分歧并列：多个成功角色的结论不同，必须并列展示并标注分歧模型
        divergences: List[str] = []
        done = [o for o in outcomes if o.status == "done" and o.output.strip()]
        distinct = {o.output.strip() for o in done}
        if len(done) >= 2 and len(distinct) > 1:
            lines.append("  分歧并列（不静默取其一）:")
            for o in done:
                line = f"    模型={o.model} 角色={o.role_id} 结论={o.output.strip()[:160]}"
                divergences.append(line)
                lines.append(line)

        if not outcomes:
            uncovered.append("无角色产出")
        verified = sum(1 for o in outcomes if o.verdict and o.verdict.status == "pass")
        unverified = sum(1 for o in outcomes if not o.verdict or o.verdict.status == "unverified")
        validation = (f"机械裁定 + 角色自检（pass={verified}, unverified={unverified}；"
                      f"未验证项不视为通过）")
        lines.append("未覆盖项:")
        for u in (uncovered or ["（无）"]):
            lines.append(f"  - {u}")
        lines.append(f"验证方式: {validation}")
        cost_text = self.cost_guard.format()
        lines.append(cost_text)
        if degrade_level:
            lines.append(f"整体降级: {degrade_level} 原因={degrade_reason}")
            lines.append(f"受影响角色: {', '.join(failed_list) or '（无）'}")
            lines.append(f"已完成产物: {len(artifacts)} 项")
            for a in artifacts:
                lines.append(f"  - {a}")
            lines.append(f"失败清单: {len(failed_list)} 项")
            for f_item in (failed_list or ["（无）"]):
                lines.append(f"  - {f_item}")
        text = "\n".join(lines)
        assert BANNED_PHRASE not in text, "汇总禁止出现「已全部验证」表述"
        return TeamSummary(role_outcomes=outcomes, uncovered=uncovered,
                           validation=validation, degraded=degraded,
                           degraded_reason=degrade_reason, degraded_level=degrade_level,
                           divergences=divergences, completed_artifacts=artifacts,
                           failed_list=failed_list, cost_text=cost_text, text=text)

    # ── 整体降级判定（L2）────────────────────────────────────────────────
    def should_degrade(self, outcomes: List[RoleOutcome]) -> bool:
        """失败角色 > 50% 或 Coordinator 失败 -> 整体降级。"""
        if not outcomes:
            return True
        failed = sum(1 for o in outcomes if o.status in ("failed", "degraded"))
        return failed / len(outcomes) > 0.5
