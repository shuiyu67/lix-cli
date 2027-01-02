"""Codex 风格持续模式（Persistent Mode）的 harness 通用实现。

设计要点（不依赖任何特定模型的服务端 reasoning_effort=persistent）：
1. 系统提示注入一段持续模式指令（锚定 Codex 同款开头 "You are now in persistent mode for this session."），
   给出目标、截止时间、预算与完成契约（必须先跑验证拿证据，再调 goal complete）。
2. 主循环接管：模型没调工具就收尾、且未声明完成时，由 harness 注入 continuation 用户消息续跑，
   不受普通模式 3 次 nudge 上限限制；达到截止时间或 token 预算硬顶立即收尾，防失控烧钱。
3. 状态按工作目录落盘（默认 ~/.lix/persistent/<cwd_hash>.json，可用 LIX_PERSISTENT_STATE 指定路径），
   支持跨进程恢复与持久状态查看。
4. 权限与安全分级完全不变：本模块不授予任何额外文件/命令权限，也不绕过 safety.check。

与极简模式的关系：两者正交，可单独开启也可叠加。极简模式单独使用时严格只有 shell + str_replace_editor
两个工具；叠加持续模式时额外下发 1 个目标控制工具 goal（status/complete/rest/block），不经过插件系统。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import time
from typing import Optional, Tuple

GOAL_TOOL_NAME = "goal"

# 非交互默认预算：用户拍板「非交互用默认 2h」
DEFAULT_BUDGET_SECONDS = 2 * 3600
MIN_BUDGET_SECONDS = 10.0
MAX_BUDGET_SECONDS = 30 * 24 * 3600.0  # 硬顶最多 30 天，防误传天文数字

MIN_REST_SECONDS = 5.0
MAX_REST_SECONDS = 3600.0
DEFAULT_REST_SECONDS = 60.0

GOAL_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": GOAL_TOOL_NAME,
        "description": (
            "持续模式（Persistent Mode）目标状态控制。action=status 查询当前目标与剩余预算；"
            "action=complete 仅在验收标准全部满足且已用真实运行/测试验证后调用（必须提供 evidence）；"
            "action=rest 等待后台长任务/定时检查（不消耗模型 token，到点自动唤醒继续）；"
            "action=block 遇到只能由人类提供的凭据/决策等硬阻塞时暂停自动续跑并交给用户。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "complete", "rest", "block"],
                    "description": "操作类型",
                },
                "evidence": {
                    "type": "string",
                    "description": "complete 时必填：实际运行过的测试/命令/检查及结果摘要，证明目标已达成",
                },
                "summary": {
                    "type": "string",
                    "description": "complete 时的交付总结（改了哪些文件、完成了什么）",
                },
                "seconds": {
                    "type": "number",
                    "description": "rest 时的等待秒数，范围 5~3600，默认 60",
                },
                "reason": {
                    "type": "string",
                    "description": "block 时的具体阻塞原因与需要用户提供的内容",
                },
            },
            "required": ["action"],
        },
    },
}


# ── 时长与预算解析 ──

_NUM = r"(\d+(?:\.\d+)?)"

_CN_HOUR = {"一": 1, "两": 2, "二": 2, "半": 0.5}


def parse_duration(text: str) -> Optional[float]:
    """解析人类可读时长为秒：2h / 30m / 90s / 1.5小时 / 30分钟 / 半小时 / 2小时30分钟 / 1h30m。

    纯数字不带单位时返回 None（由上层决定默认值或报错），避免把 '30' 误当 30 小时或 30 秒。
    """
    if not text or not isinstance(text, str):
        return None
    s = text.strip().lower()
    if s in ("半小时", "半个小时"):
        return 1800.0
    for ch, val in _CN_HOUR.items():
        if s == ch + "小时" or s == ch + "个钟":
            return float(val) * 3600.0
    total = 0.0
    matched = False
    # 1h30m / 2小时30分钟 组合
    pattern = re.compile(_NUM + r"\s*(h|hr|hrs|hour|hours|小时|m|min|mins|minute|minutes|分钟|s|sec|seconds|秒)")
    pos = 0
    for m in pattern.finditer(s):
        # 只允许片段之间是空白/和/逗号，拒绝把 'v1.5h' 之类误吃
        between = s[pos:m.start()].strip(" ,，和+")
        if between:
            return None
        val = float(m.group(1))
        unit = m.group(2)
        if unit.startswith("h") or unit in ("小时",):
            total += val * 3600.0
        elif unit.startswith("m") or unit == "分钟":
            total += val * 60.0
        else:
            total += val
        pos = m.end()
        matched = True
    if not matched or s[pos:].strip(" ,，和+。"):
        return None
    if total <= 0:
        return None
    return min(MAX_BUDGET_SECONDS, max(1.0, total))


_TOKEN_RE_LIST = (
    # tokens=50w / token: 500k / 词元 100000
    re.compile(r"(?:tokens?|词元)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(w|万|k|千|m|百万)?", re.IGNORECASE),
    # 50w token / 500k tokens
    re.compile(r"(\d+(?:\.\d+)?)\s*(w|万|k|千|m|百万)\s*(?:tokens?|词元)", re.IGNORECASE),
)
_UNIT_MULT = {"": 1, "w": 10000, "万": 10000, "k": 1000, "千": 1000, "m": 1000000, "百万": 1000000}


def parse_budget_spec(text: str) -> Tuple[Optional[float], int, str]:
    """解析预算字符串，返回 (时长秒或 None, token 上限(0=不限), 剩余目标文本)。

    例：
      '2h 修复登录测试'          -> (7200, 0, '修复登录测试')
      '30m token=50w 跑完迁移'   -> (1800, 500000, '跑完迁移')
      '1.5h'                    -> (5400, 0, '')
    """
    if not text or not isinstance(text, str):
        return None, 0, ""
    s = text.strip()
    max_tokens = 0
    for rx in _TOKEN_RE_LIST:
        m = rx.search(s)
        if m:
            mult = _UNIT_MULT.get((m.group(2) or "").lower(), 1)
            max_tokens = int(float(m.group(1)) * mult)
            s = (s[:m.start()] + " " + s[m.end():]).strip()
            break

    budget = None
    # 只把开头的时长当预算（/goal 2h 目标 / /persistent 30m），避免把目标正文里的「300秒超时」误吃成预算
    m = re.search(
        r"(半小时|半个小时|一个小时|一小时|两小时|二小时|\d+(?:\.\d+)?\s*(?:h|hrs?|hours?|小时|m|mins?|分钟|s|secs?|秒)(?:\s*\d+(?:\.\d+)?\s*(?:m|min|分钟|s|秒))?)",
        s,
        flags=re.IGNORECASE,
    )
    if m and m.start() <= 2:  # 只把开头的时长当预算，避免把目标正文里的「300秒超时」误吃成预算
        budget = parse_duration(m.group(1))
        if budget is not None:
            s = (s[:m.start()] + " " + s[m.end():]).strip(" :：,，-—")
    return budget, max(0, max_tokens), s


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def is_persistent_env_enabled() -> bool:
    val = os.environ.get("LIX_PERSISTENT", "").strip().lower()
    if val in ("1", "true", "yes", "on", "persistent"):
        return True
    return os.environ.get("LIX_PROFILE", "").strip().lower() in ("persistent", "goal")


def default_state_path() -> str:
    custom = os.environ.get("LIX_PERSISTENT_STATE", "").strip()
    if custom:
        return custom
    try:
        cwd_key = os.path.realpath(os.getcwd())
    except OSError:
        cwd_key = "default"
    digest = hashlib.sha1(cwd_key.encode("utf-8", "replace")).hexdigest()[:12]
    return os.path.join(os.path.expanduser("~"), ".lix", "persistent", f"{digest}.json")


# ── 持久目标状态 ──

class PersistentGoal:
    """持续模式目标与预算状态（可落盘恢复）。"""

    def __init__(self, path: Optional[str] = None):
        self.path = path or default_state_path()
        self.active = False
        self.goal = ""
        self.started_at = 0.0
        self.deadline_ts = 0.0
        self.budget_seconds = float(DEFAULT_BUDGET_SECONDS)
        self.max_tokens = 0  # 0 表示不按 token 硬顶
        self.used_tokens = 0
        self.api_calls = 0
        self.continuations = 0
        self.completed = False
        self.paused = False
        self.stop_reason = ""
        self.pending_rest = 0.0
        self.last_summary = ""
        self.block_reason = ""

    # ── 生命周期 ──

    def enable(self, goal: str = "", budget_seconds: float = DEFAULT_BUDGET_SECONDS,
               max_tokens: int = 0, keep_goal: bool = False):
        now = time.time()
        budget = float(budget_seconds or DEFAULT_BUDGET_SECONDS)
        budget = max(MIN_BUDGET_SECONDS, min(MAX_BUDGET_SECONDS, budget))
        new_goal = (goal or "").strip()
        self.goal = new_goal or (self.goal if keep_goal else "")
        self.active = True
        self.started_at = now
        self.deadline_ts = now + budget
        self.budget_seconds = budget
        self.max_tokens = max(0, int(max_tokens or 0))
        self.used_tokens = 0
        self.api_calls = 0
        self.continuations = 0
        self.completed = False
        self.paused = False
        self.stop_reason = ""
        self.pending_rest = 0.0
        self.last_summary = ""
        self.block_reason = ""
        self.save()
        return self

    def disable(self, reason: str = "user_off"):
        self.active = False
        self.paused = False
        self.pending_rest = 0.0
        if not self.completed:
            self.stop_reason = reason
        self.save()

    def is_running(self) -> bool:
        return bool(self.active and not self.completed and not self.paused)

    # ── 预算 ──

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline_ts - time.time())

    def budget_exceeded(self) -> Optional[str]:
        if not self.active or self.completed:
            return None
        if time.time() >= self.deadline_ts:
            self.stop_reason = "budget_time"
            self.active = False
            self.save()
            return "time"
        if self.max_tokens > 0 and self.used_tokens >= self.max_tokens:
            self.stop_reason = "budget_tokens"
            self.active = False
            self.save()
            return "tokens"
        return None

    def record_usage(self, prompt_tokens=None, completion_tokens=None, total_tokens=None):
        self.api_calls += 1
        tok = total_tokens
        if not tok:
            try:
                if prompt_tokens:
                    tok = int(prompt_tokens) + int(completion_tokens or 0)
            except (TypeError, ValueError):
                tok = None
        try:
            if tok and int(tok) > 0:
                self.used_tokens += int(tok)
        except (TypeError, ValueError):
            pass

    # ── 序列化与落盘 ──

    def to_dict(self) -> dict:
        return {
            "version": 1,
            "active": self.active,
            "goal": self.goal,
            "started_at": self.started_at,
            "deadline_ts": self.deadline_ts,
            "budget_seconds": self.budget_seconds,
            "max_tokens": self.max_tokens,
            "used_tokens": self.used_tokens,
            "api_calls": self.api_calls,
            "continuations": self.continuations,
            "completed": self.completed,
            "paused": self.paused,
            "stop_reason": self.stop_reason,
            "pending_rest": self.pending_rest,
            "last_summary": self.last_summary,
            "block_reason": self.block_reason,
        }

    def from_dict(self, data: dict):
        if not isinstance(data, dict):
            return
        for key in self.to_dict().keys():
            if key in data:
                setattr(self, key, data[key])
        # 类型收敛，防手改 JSON 后运行报错
        for f in ("started_at", "deadline_ts", "budget_seconds", "pending_rest"):
            setattr(self, f, float(getattr(self, f) or 0.0))
        for f in ("max_tokens", "used_tokens", "api_calls", "continuations"):
            setattr(self, f, int(getattr(self, f) or 0))
        for f in ("active", "completed", "paused"):
            setattr(self, f, bool(getattr(self, f)))

    def save(self, path: Optional[str] = None):
        target = path or self.path
        try:
            os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
            tmp = f"{target}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
            os.replace(tmp, target)
        except OSError as exc:
            # 铁律：不静默吞异常，落盘失败记 stderr 警告但不打断对话
            try:
                import sys
                print(f"[持续模式警告] 目标状态落盘失败 ({target}): {exc}", file=sys.stderr)
            except Exception:
                pass

    def load(self, path: Optional[str] = None) -> bool:
        target = path or self.path
        try:
            with open(target, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return False
            self.from_dict(data)
            return True
        except (OSError, ValueError, TypeError):
            return False

    def summary_text(self) -> str:
        if not self.active and not self.goal and not self.completed:
            return "当前未开启持续模式。"
        status = "进行中" if self.is_running() else (
            "已完成" if self.completed else ("已暂停(等用户)" if self.paused else f"已结束({self.stop_reason or 'off'})")
        )
        deadline_utc = datetime.datetime.fromtimestamp(
            self.deadline_ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if self.deadline_ts else "-"
        tok_part = f"{self.used_tokens}" + (f" / {self.max_tokens}" if self.max_tokens else "") + " tokens"
        return (
            f"持续模式状态：{status}\n"
            f"目标：{self.goal or '（未显式设定，取本轮任务）'}\n"
            f"截止时间：{deadline_utc}（剩余 {format_duration(self.remaining_seconds())} / 预算 {format_duration(self.budget_seconds)}）\n"
            f"用量：{tok_part}，API 请求 {self.api_calls} 次，自动续跑 {self.continuations} 次\n"
            f"已设权限/安全规则保持不变。" + (f"\n阻塞原因：{self.block_reason}" if self.block_reason else "")
        )


# ── 提示词构建 ──

def build_persistent_system_block(state: PersistentGoal, now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    deadline_utc = datetime.datetime.fromtimestamp(
        state.deadline_ts or (now + state.budget_seconds), tz=datetime.timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S UTC")
    goal_text = (state.goal or "").strip() or "完成用户当前提出的任务目标（含用户明确写出的完成/停止条件）"
    tok_limit = f"{state.max_tokens}" if state.max_tokens else "未设 token 硬顶"
    return (
        "\n\n【Persistent Mode / 持续模式】\n"
        "You are now in persistent mode for this session.\n"
        f"- 当前持续目标 (Active goal): {goal_text}\n"
        f"- 任务截止时间 (Deadline): {deadline_utc}（剩余约 {format_duration(max(0.0, (state.deadline_ts or now) - now))}）。"
        f"token 预算上限：{tok_limit}，已用约 {state.used_tokens}。"
        "用户明确设定的时间限制或停止条件优先级最高；到截止时间或 token 预算硬顶会被系统强制停止。\n"
        "- 持续推进，不要在第一个“看起来差不多”的结果上就停手：主动检查还有哪些子目标没做、哪里还能验证得更扎实。"
        "但反过来说，如果用户给了明确停止条件（例如“测试一通过就停”），条件达成且验证通过后就必须停，不要画蛇添足。\n"
        "- 严格守住范围与禁区：用户明确不能改的文件/目录/测试绝不改；不要顺手做大范围无关重构；"
        "你原有的安全分级、沙箱与审批设置完全不变，持续模式不会给你额外权限。\n"
        "- 完成契约（最重要）：只有用真实工具运行验证拿到证据后，才能声明完成。"
        "确认全部验收标准满足后，调用 goal 工具 action='complete' 并填上 evidence（跑了什么命令/测试、结果如何）与 summary，"
        "随后给出最终交付汇报；若模型没有 function calling 能力，则在正文末尾输出 <goal_complete> 标记。"
        "没验证过或只完成一部分时，绝不要调用 complete 或输出 <goal_complete>。\n"
        "- 不要重复做已经验证完成的工作：每次接续先看现状与已有产物，再挑下一个最具体的动作直接调用工具执行。\n"
        "- 等待外部长任务（编译、训练、下载、后台服务）：可调用 goal 工具 action='rest'、seconds=N（5~3600 秒）进入 Resting，"
        "这段时间不消耗模型 token，到点会自动唤醒你继续检查。\n"
        "- 真正卡死、必须人类提供凭据或拍板时：调用 goal 工具 action='block' 写明 reason，或直接向用户说明具体需要什么。"
    )


def continuation_prompt(state: PersistentGoal) -> str:
    state.continuations += 1
    state.save()
    tok_info = f"{state.used_tokens}" + (f"/{state.max_tokens}" if state.max_tokens else "") + " tokens"
    return (
        f"[持续模式自动续跑 #{state.continuations}] 你刚才结束了输出，但尚未通过 goal complete 声明并证明目标完成。\n"
        f"- 持续目标：{state.goal or '完成本轮任务并通过验证'}\n"
        f"- 剩余时间预算：约 {format_duration(state.remaining_seconds())}；已用 token：{tok_info}。\n"
        "现在请按证据审计进度：对照目标与验收标准检查哪些已完成、哪些还没验证或有缺口，"
        "立刻使用工具执行下一个具体步骤（不要重复已经验证完成的工作，不要只复述计划）。\n"
        "只有全部验收标准都有真实运行证据支撑时，才调用 goal(action='complete', evidence=..., summary=...)"
        "（无 FC 时输出 <goal_complete>）；只有遇到必须人类介入的硬阻塞才调用 goal(action='block', reason=...)。"
    )


def rest_wakeup_hint(state: PersistentGoal, slept_seconds: float) -> str:
    """Resting 结束后追加进 goal rest 工具回执/系统上下文用的唤醒提示（不额外塞 user 消息破坏 FC 序列）。"""
    return (
        f"\n[持续模式 Resting 结束] 已休息等待约 {format_duration(slept_seconds)}（未消耗模型 token）。"
        f"当前距离预算截止还剩约 {format_duration(state.remaining_seconds())}。"
        "请立即用工具检查刚才在等的后台任务/编译/测试/外部状态是否有变化，并继续推进目标。"
    )


def build_goal_tool_result(state: PersistentGoal, args: dict) -> str:
    """执行 goal 控制工具并更新状态（纯内存 + 状态落盘，无副作用权限）。"""
    action = str((args or {}).get("action") or "status").strip().lower()
    if action == "status":
        return state.summary_text()
    if action == "complete":
        evidence = str((args or {}).get("evidence") or "").strip()
        summary = str((args or {}).get("summary") or "").strip()
        if not evidence or len(evidence) < 6:
            return (
                "[未标记完成] 调用 goal complete 必须提供真实验证证据 evidence"
                "（例如具体执行了哪条测试命令及通过结果、或产物的实际检查数据）。"
                "请先运行验证拿到证据后再调用 complete。"
            )
        state.completed = True
        state.active = False  # 目标达成即结束持续模式自动续跑（保留 completed 标志供外层收尾）
        state.stop_reason = "completed"
        state.last_summary = summary
        state.pending_rest = 0.0
        state.save()
        return (
            "目标已标记为完成（证据已记录）。请现在直接输出最终交付总结，向用户汇报完成内容与验证结果，"
            "不要再发起新的工具调用。"
        )
    if action == "rest":
        raw_s = args.get("seconds")
        try:
            secs = float(raw_s) if raw_s is not None else DEFAULT_REST_SECONDS
        except (TypeError, ValueError):
            secs = DEFAULT_REST_SECONDS
        secs = max(MIN_REST_SECONDS, min(MAX_REST_SECONDS, secs))
        secs = min(secs, state.remaining_seconds()) if state.remaining_seconds() > 0 else secs
        state.pending_rest = secs
        state.save()
        return f"已安排进入 Resting（等待约 {format_duration(secs)}，期间不消耗模型 token，到点自动继续检查）。"
    if action == "block":
        reason = str((args or {}).get("reason") or "需要用户提供额外信息").strip()
        state.paused = True
        state.block_reason = reason
        state.pending_rest = 0.0
        state.save()
        return f"已暂停自动续跑并等待用户介入。请向用户清楚说明阻塞点：{reason}"
    return f"未知的 goal action: {action}。可用值：status / complete / rest / block。"
