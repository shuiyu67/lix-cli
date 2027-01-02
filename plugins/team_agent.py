"""Team Agent 命令族（C1，SPEC §8）。

按 Liugin 契约提供 command_handler(args)，进入 cli.liugin_commands，
TUI 与 CLI 斜杠路径均可用。无 emoji，TUI 输出沿用 9.6.1 现有几何符号与文字体系。

非 TTY/headless：需交互的子命令报错 TEAM_NON_INTERACTIVE 退出码 2；
--format json 输出同 schema JSON，退出码 0/2。
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from typing import List, Optional

_TEAM_ERRORS = (
    "TEAM_DISABLED", "TEAM_PROBE_FAILED", "TEAM_NO_HEALTHY_MODELS",
    "TEAM_INSUFFICIENT_MODELS", "TEAM_INVALID_SELECTION", "TEAM_PLAN_STALE",
    "TEAM_PLAN_NOT_CONFIRMED", "TEAM_PLAN_INVALID", "TEAM_ROLE_FAILED",
    "TEAM_BUDGET_EXCEEDED", "TEAM_ENGINE_AUTH_FAILED", "TEAM_STATE_CONFLICT",
    "TEAM_IN_PROGRESS", "TEAM_NON_INTERACTIVE",
)


def _is_non_tty() -> bool:
    return not sys.stdout.isatty()


def _err(code: str, msg: str) -> str:
    return f"[{code}] {msg}"


class TeamAgentPlugin:
    """Team Agent 编排的斜杠命令入口。持有会话级状态机/规划器/引擎池/协调器。"""

    def __init__(self):
        self.cli = None
        self.state = None
        self.planner = None
        self.pool = None
        self.coordinator = None
        self.probe_results = []
        self.selected_models = []
        self.event_log = None
        self.cost_guard = None
        self.checkpoint_store = None

    def set_cli(self, cli):
        self.cli = cli
        if cli is not None:
            cli.team_agent = self  # C2 面板读取 Team 状态的单一入口
        if cli is not None and hasattr(cli, "register_liugin_command"):
            cli.register_liugin_command("team", self.command_handler)

    def cleanup(self) -> None:
        if self.pool is not None:
            self.pool.dispose_all()

    # ── 插件框架契约（team_agent 是 /team 斜杠命令插件，不作为独立工具暴露） ──
    def execute(self, args) -> str:
        if isinstance(args, dict):
            return self.command_handler(str(args.get("args", args.get("command", ""))))
        return self.command_handler(str(args or ""))

    def get_tool_info(self) -> dict:
        return {
            "name": "team_agent",
            "description": "Team Agent 多模型多角色编排，通过 /team 命令族使用",
            "keywords": ["team", "agent", "multi-model", "coordinator"],
            "commands": ["/team"],
        }

    # ── 命令分发 ──────────────────────────────────────────────────────────
    def command_handler(self, args: str) -> str:
        try:
            return self._inner(args)
        except Exception as exc:
            return _err("TEAM_PROBE_FAILED", f"{type(exc).__name__}: {str(exc)[:120]}")

    def _inner(self, args: str) -> str:
        raw = (args or "").strip()
        try:
            tokens = shlex.split(raw, posix=(os.name != "nt"))
        except ValueError:
            tokens = raw.split()
        sub = tokens[0].lower() if tokens else "on"
        rest = tokens[1:]
        # 保留子命令之后的原始参数串：模型名可含空格，/team models 按逗号切原始串
        raw_rest = raw[len(tokens[0]):].strip() if tokens else ""

        if sub in ("on", ""):
            return self._enable()
        if sub == "probe":
            return self._probe(rest)
        if sub == "models":
            return self._models(rest, raw_rest)
        if sub == "plan":
            return self._plan(rest)
        if sub == "status":
            return self._status(rest)
        if sub == "off":
            return self._off()
        return _err("TEAM_PROBE_FAILED", f"未知子命令: {sub}。用法: /team on|probe|models|plan|status|off")

    # ── /team 开启 ────────────────────────────────────────────────────────
    def _enable(self) -> str:
        if self.state is not None and self.state.is_enabled():
            return _err("TEAM_IN_PROGRESS", f"Team 已开启（状态 {self.state.state}）")
        if self.cli is None:
            return _err("TEAM_DISABLED", "Team Agent 未装配")
        self._init_team()
        self.state.enable()
        # 开启即自动探测
        self.probe_results = self.coordinator.probe.probe_all()
        return self._format_probe_summary(self.probe_results)

    def _init_team(self) -> None:
        from lix_core.orchestration import (CheckpointStore, Coordinator,
                                            CostGuard, EventLog, MechanicalVerdict,
                                            ModelProbe, RoleEnginePool, TeamPlanner,
                                            TeamStateMachine, resolve_team_budget)
        cli = self.cli
        self.state = TeamStateMachine()
        cfg = {}
        try:
            from lix_core.config import get_system_config
            cfg = get_system_config("team", {}) or {}
        except Exception:
            cfg = {}
        max_models = int(cfg.get("max_models", 0) or 0)
        self.pool = RoleEnginePool(cli, max_models=max_models)
        self.pool.set_session(self.state.session_id)
        self.planner = TeamPlanner(self.state.session_id, [])
        self.event_log = getattr(cli, "event_log", None) or EventLog()
        self.cost_guard = CostGuard(resolve_team_budget(cfg))
        self.checkpoint_store = CheckpointStore(persist=bool(cfg.get("persist_checkpoints", False)))
        self.coordinator = Coordinator(
            cli, self.state, self.planner, self.pool,
            MechanicalVerdict(), max_workers=int(cfg.get("max_workers", 4) or 4),
            cost_guard=self.cost_guard, event_log=self.event_log,
            checkpoint_store=self.checkpoint_store)
        self.coordinator.probe = ModelProbe(cli)

    # ── /team probe ───────────────────────────────────────────────────────
    def _probe(self, rest: List[str]) -> str:
        if self.state is None or not self.state.is_enabled():
            return _err("TEAM_DISABLED", "先执行 /team 开启")
        refresh = "--refresh" in rest
        as_json = "--format" in rest and "json" in rest
        if refresh and self.state.state == "PROBING":
            return _err("TEAM_IN_PROGRESS", "探测进行中，稍后或 --refresh 重试")
        self.probe_results = self.coordinator.probe.probe_all()
        if not self.probe_results:
            return _err("TEAM_PROBE_FAILED", "注册表无模型可探测")
        if as_json:
            return json.dumps([self._probe_to_dict(r) for r in self.probe_results],
                              ensure_ascii=False)
        return self._format_probe_summary(self.probe_results)

    @staticmethod
    def _probe_to_dict(r) -> dict:
        return {
            "name": r.name, "source": r.source, "health": r.health,
            "health_detail": r.health_detail, "capabilities": r.capabilities,
            "cost_tier": r.cost_tier, "latency_ms": r.latency_ms,
            "probed_at": r.probed_at,
        }

    def _format_probe_summary(self, results) -> str:
        lines = [f"Team 探测（{len(results)} 个模型）:"]
        for r in results:
            cap_bits = [f"{k}={v}" for k, v in r.capabilities.items()
                        if v not in (False, None, "unknown")]
            lines.append(
                f"  - {r.name} [{r.source}] 健康={r.health} 成本={r.cost_tier} "
                f"延迟={r.latency_ms.get('total')}ms"
                + (f" 能力: {', '.join(cap_bits)}" if cap_bits else ""))
            if r.health_detail.get("error_code"):
                lines.append(f"      错误码: {r.health_detail['error_code']}")
        healthy = [r for r in results if r.health == "healthy"]
        if not healthy:
            lines.append(_err("TEAM_NO_HEALTHY_MODELS", "无健康模型，保持单模型模式"))
        elif len(healthy) < 2:
            lines.append(_err("TEAM_INSUFFICIENT_MODELS",
                              f"健康模型 {len(healthy)} 个 < 2，保持单模型模式"))
        return "\n".join(lines)

    # ── /team models ──────────────────────────────────────────────────────
    def _models(self, rest: List[str], raw_rest: Optional[str] = None) -> str:
        if self.state is None or not self.state.is_enabled():
            return _err("TEAM_DISABLED", "先执行 /team 开启")
        raw_arg = raw_rest if raw_rest is not None else " ".join(rest)
        if not raw_arg.strip():
            # 查看模式
            healthy = [r for r in self.probe_results if r.health == "healthy"]
            lines = [f"可选健康模型（{len(healthy)}）:"]
            for r in healthy:
                mark = "已选" if r.name in self.selected_models else "未选"
                lines.append(f"  - {r.name} [{r.source}] {mark}")
            lines.append(f"当前已选: {self.selected_models or '（无）'}")
            return "\n".join(lines)
        # 带参选择：模型名可含空格（如 "Lix auto 4019"），按原始参数串逗号切
        names = [n.strip().strip('"\'')
                 for n in raw_arg.split(",") if n.strip().strip('"\'')]
        valid = [r.name for r in self.probe_results]
        invalid = [n for n in names if n not in valid]
        if invalid:
            return _err("TEAM_INVALID_SELECTION",
                       f"无效模型名: {', '.join(invalid)}。用 /team probe 查看合法名")
        if _is_non_tty():
            return _err("TEAM_NON_INTERACTIVE", "非 TTY 环境选择需交互，请用 /team models 无参查看")
        self.selected_models = names
        self.planner.replace_enabled_models(names)
        stale = self.planner.get_plan()
        lines = [f"已选择模型: {', '.join(names)}"]
        if stale is not None and stale.stale:
            lines.append(_err("TEAM_PLAN_STALE", "改选后旧 plan 已失效，用 /team plan 重新生成并确认"))
        return "\n".join(lines)

    # ── /team plan ─────────────────────────────────────────────────────────
    def _plan(self, rest: List[str]) -> str:
        if self.state is None or not self.state.is_enabled():
            return _err("TEAM_DISABLED", "先执行 /team 开启")
        if "--confirm" in rest:
            plan = self.planner.get_plan()
            if plan is None:
                return _err("TEAM_PLAN_INVALID", "无 plan，先 /team plan --edit 生成")
            if plan.stale:
                return _err("TEAM_PLAN_STALE", "plan 已失效，重新生成后再确认")
            self.planner.confirm(plan)
            self.state.plan_ready()
            header = f"[Team] 职能分配表已确认（{len(plan.roles)} 个角色），开始按依赖分派。"
            return header + "\n" + self._dispatch(plan)
        if "--edit" in rest:
            if _is_non_tty():
                return _err("TEAM_NON_INTERACTIVE", "非 TTY 环境编辑需交互，请进 TUI")
            # MVP：用默认角色模板生成草稿 plan
            try:
                plan = self._make_default_plan()
                return f"已生成 plan 草稿（{len(plan.roles)} 角色，未确认）:\n" + self._format_plan(plan)
            except Exception as e:
                return _err("TEAM_PLAN_INVALID", str(e))
        plan = self.planner.get_plan()
        if plan is None:
            return _err("TEAM_PLAN_INVALID", "尚无 plan，用 /team plan --edit 生成")
        return self._format_plan(plan)

    def _dispatch(self, plan) -> str:
        """按确认后的 plan 分派并输出固定结构汇总（D4/D5）。"""
        self.coordinator.dispatch(plan)
        summary = self.coordinator.last_summary
        return summary.format_text() if summary is not None else "无角色产出"

    def _make_default_plan(self):
        models = self.selected_models or [r.name for r in self.probe_results if r.health == "healthy"]
        roles = []
        for i, m in enumerate(models[:2] if len(models) >= 2 else models):
            roles.append({
                "role_id": f"r{i + 1}",
                "name": "实现" if i == 0 else "审查",
                "duty": "角色职责（可改写）",
                "model": m,
                "depends_on": [],
                "output_type": "diff",
                "tool_tier": "write" if i == 0 else "read",
                "budget": {"max_calls": 8, "sec": 600},
                "fallback": {"model": models[-1] if len(models) > 1 else m, "retry": 1},
                "self_check_cmd": "",
                "capability_note": "general",
            })
        try:
            return self.planner.new_plan(roles)
        except Exception as e:
            return _err("TEAM_PLAN_INVALID", str(e))

    @staticmethod
    def _format_plan(plan) -> str:
        lines = [f"plan（{plan.session_id}） 确认={plan.confirmed} 修订={plan.revision}"
                 + (" [失效]" if plan.stale else "")]
        lines.append(f"已选模型: {', '.join(plan.enabled_models)}")
        lines.append("角色:")
        for r in plan.roles:
            lines.append(f"  - {r.role_id} {r.name} 模型={r.model} "
                         f"依赖={r.depends_on or '无'} 自检={r.self_check_cmd or '（空）'}")
        return "\n".join(lines)

    # ── /team status ──────────────────────────────────────────────────────
    def _status(self, rest: List[str]) -> str:
        if self.state is None:
            return _err("TEAM_DISABLED", "Team 未开启")
        as_json = "--format" in rest and "json" in rest
        snapshot = {
            "session_id": self.state.session_id,
            "state": self.state.state,
            "selected_models": self.selected_models,
            "active_roles": self.pool.active_models if self.pool else [],
            "plan_confirmed": bool(self.planner and self.planner.get_plan() and
                                  self.planner.get_plan().confirmed),
            "degraded_level": (self.coordinator.last_summary.degraded_level
                               if self.coordinator and self.coordinator.last_summary else ""),
            "cost": (self.cost_guard.usage.to_dict() if self.cost_guard else None),
            "checkpoint_count": (len(self.checkpoint_store.list(self.state.session_id))
                                 if self.checkpoint_store else 0),
        }
        if as_json:
            return json.dumps(snapshot, ensure_ascii=False)
        lines = [f"Team 状态: {snapshot['state']}（会话 {snapshot['session_id'][:8]}）"]
        lines.append(f"已选模型: {snapshot['selected_models'] or '（无）'}")
        lines.append(f"活跃角色 engine: {snapshot['active_roles'] or '（无）'}")
        lines.append(f"plan 已确认: {snapshot['plan_confirmed']}")
        if snapshot["degraded_level"]:
            lines.append(f"降级层级: {snapshot['degraded_level']}")
        if snapshot["cost"] is not None:
            lines.append(self.cost_guard.format())
        return "\n".join(lines)

    # ── /team off ──────────────────────────────────────────────────────────
    def _off(self) -> str:
        if self.state is None:
            return _err("TEAM_DISABLED", "Team 未开启，无需关闭")
        self.state.disable()
        if self.pool is not None:
            self.pool.dispose_all()
        return "Team 已关闭，角色 engine 已销毁，回到单模型路径"


# 插件框架按 Plugin/Liugin 类名发现插件（test_plugins.py 契约）
Liugin = TeamAgentPlugin
Plugin = TeamAgentPlugin
