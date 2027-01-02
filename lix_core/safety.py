"""安全层 - 确定性权限策略（不调用任何模型）

设计对标 Claude Code / Codex CLI 的做法，判定全在本地完成：
  1. 权限模式：无限制 / 规则确认 / 人工确认
  2. 声明式规则：deny > ask > allow（来自 config.permissions）
  3. 工具风险分级：read / write / exec，只读自动放行，写与执行确认一次
  4. 危险模式硬拒：rm -rf /、mkfs、dd 写块设备、格式化磁盘、写系统目录…
  5. 非交互环境（无 TTY）显式 fail-closed，不再把 EOF 伪装成"用户中断"

为什么不再用 LLM 判定：
  旧实现每次工具调用多发一次模型请求（实测占单任务总耗时的 66%），
  且同一调用两次判定结果不一致；`_is_quick_safe` 用 startswith 匹配 JSON 字符串，
  白名单从未命中过。确定性规则 0 次网络往返、可单测、结果可复现。
"""
import json
import re
import sys
import threading
from typing import Tuple


# ── 安全模式 ──
MODE_UNRESTRICTED = 0   # 无限制：除 deny 规则外全部放行
MODE_NORMAL = 1          # 规则确认：只读放行，写/执行确认
MODE_MANUAL = 2          # 人工：所有指令都确认

MODE_NAMES = {
    MODE_UNRESTRICTED: "无限制",
    MODE_NORMAL: "规则确认",
    MODE_MANUAL: "人工确认",
}

# ── 风险分级 ──
TIER_READ = "read"
TIER_WRITE = "write"
TIER_EXEC = "exec"

# ── 工具策略表 ──
# default : 该工具未被只读词表命中时的分级
# read_ops: 判定为只读的操作词（operation / action / 命令首词）
# write_ops: 明确写操作，优先于 read_ops 判定
# guards  : op 命中只读词但参数里出现这些片段时，升级为写
TOOL_POLICY = {
    # 极简模式两工具（dsh minimal 对齐）
    "bash": {"default": TIER_EXEC},
    "pwsh": {"default": TIER_EXEC},
    "str_replace_editor": {
        "default": TIER_WRITE,
        "read_ops": ["view"],
        "write_ops": ["create", "str_replace", "insert", "undo_edit"],
    },
    # ── 纯只读工具（任何操作都不改状态）──
    "tool_search": {"default": TIER_READ},
    "ai_search": {"default": TIER_READ, "read_ops": ["search", "url", "web"]},
    "code_search": {"default": TIER_READ},
    "code_stats": {"default": TIER_READ},
    "color_picker": {
        "default": TIER_READ,
        "read_ops": ["convert", "hex", "rgb", "hsl", "hsv", "cmyk", "contrast",
                     "palette", "complementary", "analogous", "triadic", "random", "mix", "blind"],
    },
    "id_generator": {
        "default": TIER_READ,
        "read_ops": ["uuid", "nanoid", "short", "snowflake", "custom", "ulid",
                     "timestamp", "from_name", "batch"],
    },
    "py_detect": {"default": TIER_READ, "read_ops": ["check", "rules", "version"]},

    # ── 读写混合：未命中只读词表就按写处理 ──
    "task_manager": {
        "default": TIER_WRITE,
        "read_ops": ["list", "get", "status"],
        "write_ops": ["add", "complete", "in_progress", "delete", "clear"],
    },
    "code_editor": {
        "default": TIER_WRITE,
        "read_ops": ["read_range", "find", "regex", "symbols", "imports", "ast_info",
                     "stats", "structure", "context", "todo", "callers", "diff",
                     "diff_text", "view", "open", "outline", "search"],
        "write_ops": ["write", "create", "append", "edit", "insert", "delete_lines",
                      "multi", "replace", "rename", "move", "delete", "apply"],
    },
    "file_manager": {
        "default": TIER_WRITE,
        "read_ops": ["list", "read", "info", "search", "stat", "exists", "ls", "cat",
                     "head", "tail", "find", "grep", "tree", "pwd"],
        "write_ops": ["write", "delete", "move", "copy", "rename", "mkdir", "rm",
                      "create", "save", "touch", "append"],
    },
    "git_tools": {
        "default": TIER_WRITE,
        "read_ops": ["status", "diff", "log", "show", "blame", "branch", "remote",
                     "rev_parse", "summary", "contributors", "shortlog", "describe", "tag",
                     "changelog", "stale"],
        "write_ops": ["add", "commit", "checkout", "stash", "init", "clone", "push", "pull",
                      "fetch", "merge", "rebase", "reset", "revert", "clean", "amend",
                      "restore", "switch", "smart-commit", "cherry-pick", "apply"],
        "guards": {
            "branch": ["-d", "-D", "--delete", "-m", "--move", "-c", "--copy"],
            "remote": ["add", "remove", "set-url", "rename"],
            "tag": ["-d", "--delete", "-a", "-m", "-f"],
        },
    },
    "memory": {
        "default": TIER_WRITE,
        "read_ops": ["search", "context", "diary_list", "diary_read", "chat_list",
                     "chat_search", "memory_read", "list", "get", "recall"],
        "write_ops": ["diary", "diary_ai", "remember", "memory_write", "write", "save",
                      "forget", "delete"],
    },
    "json_toolkit": {
        "default": TIER_WRITE,
        "read_ops": ["format", "minify", "validate", "query", "keys", "diff", "to_csv",
                     "sample", "schema"],
        "write_ops": ["merge"],
    },
    "office_tools": {
        "default": TIER_WRITE,
        "read_ops": ["read", "stats", "query"],
        "write_ops": ["write", "export"],
    },
    "markdown_tool": {
        "default": TIER_WRITE,
        "read_ops": ["toc", "headings", "stats", "table", "checklist", "links", "images",
                     "frontmatter", "wordcount", "outline", "lint"],
        "write_ops": ["format"],
    },
    "regex_tester": {
        "default": TIER_WRITE,
        "read_ops": ["test", "match", "groups", "explain", "flags", "pattern", "bench"],
        "write_ops": ["replace", "save", "delete_pattern"],
    },
    "snippet_manager": {
        "default": TIER_WRITE,
        "read_ops": ["list", "get", "search", "tags", "stats", "recent", "export"],
        "write_ops": ["add", "delete", "edit", "import"],
    },
    "bookmark_manager": {
        "default": TIER_WRITE,
        "read_ops": ["list", "search", "categories", "tags", "stats", "recent", "export",
                     "check"],
        "write_ops": ["add", "open", "delete", "edit", "import"],
    },
    "scheduler": {
        "default": TIER_WRITE,
        "read_ops": ["list"],
        "write_ops": ["add", "delete", "clear"],
    },

    # ── 执行类：一律确认（可能起进程、发外部请求）──
    "cmd_executor": {"default": TIER_EXEC},
    "auto_engineer": {
        "default": TIER_EXEC,
        "read_ops": ["complexity", "duplicates", "security", "metrics", "suggest", "info"],
        "write_ops": ["lint", "format", "test", "build", "init", "deps", "deps-check",
                      "pre-commit"],
    },
    "frontend_tester": {
        "default": TIER_EXEC,
        "read_ops": ["validate", "check", "analyze"],
        "write_ops": ["test", "preview"],
    },
    "sub_agent": {
        "default": TIER_EXEC,
        "read_ops": ["list", "status", "result", "stats"],
        "write_ops": ["spawn", "send", "kill", "clean"],
    },
    "workflow": {
        "default": TIER_EXEC,
        "read_ops": ["list", "states", "status"],
        "write_ops": ["run", "resume", "abort"],
    },
    "network_tools": {
        "default": TIER_EXEC,
        "read_ops": ["ping", "status", "headers", "ip"],
        "write_ops": ["get", "website"],
    },
    "browser_auto": {
        "default": TIER_EXEC,
        "read_ops": ["status", "title", "url", "text", "html", "attr", "value", "query",
                     "cookies", "screenshot", "wait", "tabs"],
    },
    "send_image": {"default": TIER_EXEC},
    "lix_link": {
        "default": TIER_EXEC,
        "read_ops": ["status", "result", "events", "peers", "list_tasks"],
        "write_ops": ["send", "cancel", "start_node", "stop_node"],
    },
}

# 参数里可能承载「操作词」的键，按优先级排列
_OP_KEYS = ("operation", "action", "op", "mode", "command", "cmd", "tool",
            "subcommand", "method")

# 写系统目录的路径特征（只对写类操作生效）
_SYSTEM_PATH_MARKERS = (
    "c:/windows", "%windir%", "/etc/", "/usr/bin/", "/usr/sbin/",
    "/boot/", "/bin/", "/sbin/", "/system/", "/library/",
)

# 危险命令模式：命中即硬拒（无限制模式除外）
_DANGER_RULES = [
    (re.compile(r"\brm\s+(?:-[a-z]+\s+)+(?:/|/\*|~|~/\*|\*|c:\\|c:/)", re.I),
     "递归删除根目录 / 家目录"),
    (re.compile(r"\bdel\s+/[sqf]\b[^\n]*[a-z]:\\", re.I), "强制删除整个盘"),
    (re.compile(r"\b(rmdir|rd)\s+/s\s+/q\s+[a-z]:\\", re.I), "递归删除整个盘"),
    (re.compile(r"\bformat\s+[a-z]:", re.I), "格式化磁盘分区"),
    (re.compile(r"\bmkfs(\.[a-z0-9]+)?\b", re.I), "格式化文件系统"),
    (re.compile(r"\bdd\b[^\n]*\bof=/dev/(sd|nvme|hd|disk)", re.I), "直接写块设备"),
    (re.compile(r">\s*/dev/(sd|nvme|hd|disk)", re.I), "重定向覆盖块设备"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", re.I), "fork 炸弹"),
    (re.compile(r"\bchmod\s+(-r\s+)?777\s+/\s*$", re.I), "放开根目录权限"),
    (re.compile(r"\bshutdown\b[^\n]*(/s|/r|-h|-r|now)", re.I), "关机 / 重启系统"),
    (re.compile(r"\bgit\s+push\b[^\n]*\s(--force|-f)\b", re.I), "强制推送覆盖远端历史"),
    (re.compile(r"\bgit\s+clean\s+-[a-z]*[xfd]", re.I), "批量清理未跟踪文件"),
    (re.compile(r"\bdrop\s+(table|database)\b", re.I), "删除数据库对象"),
]


# ── Plan 模式只读白名单（黑名单法）──
# 值为 "*" 表示该工具整类视为写/有副作用，一律拦截；
# 值为列表时，仅当首个操作词命中列表中的写操作关键字才拦截；
# 值为 [] 表示该工具整类只读，一律放行（调研必需）；
# 未登记的未知工具默认拦截（保守）。
PLAN_WRITE_RULES = {
    # 整类拦截
    "bash": "*",
    "pwsh": "*",
    "str_replace_editor": ["create", "str_replace", "insert", "undo_edit"],
    "cmd_executor": "*",
    "browser_auto": "*",
    "network_tools": "*",
    "scheduler": "*",
    # 仅部分操作拦截
    "code_editor": ["write", "create", "append", "edit", "insert", "delete_lines",
                    "multi", "replace", "rename", "move"],
    "git_tools": ["commit", "push", "checkout", "reset", "merge", "revert", "clean",
                  "stash", "tag", "fetch", "pull", "branch -", "branch delete",
                  "branch -d", "branch -D", "remote add", "remote set", "amend"],
    "file_manager": ["write", "delete", "move", "copy", "rename", "mkdir", "rm",
                     "create", "save", "touch"],
    "office_tools": ["write", "export"],
    "sub_agent": ["run", "dispatch", "execute", "spawn", "create", "new", "task", "assign"],
    "auto_engineer": ["run", "test", "build", "fix", "format", "apply", "generate",
                      "scaffold", "create", "refactor", "exec"],
    "memory": ["write", "save", "add", "set", "delete", "edit", "update", "forget"],
    "lix_link": ["send", "cancel", "start_node", "stop_node"],
    # 整类放行（只读探索必需）
    "tool_search": [],
    "ai_search": [],
    "code_search": [],
}


# ── 参数解析工具 ──

def args_to_dict(tool_args) -> dict:
    """把工具参数统一成 dict（结构化参数原样返回，JSON 字符串解析一次）。"""
    if isinstance(tool_args, dict):
        return tool_args
    if tool_args is None:
        return {}
    text = str(tool_args).strip()
    if not text or not text.startswith("{"):
        return {}
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def args_text(tool_args) -> str:
    """把参数拍平成一段文本，供危险模式正则扫描。"""
    if isinstance(tool_args, dict):
        try:
            return json.dumps(tool_args, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(tool_args)
    return str(tool_args or "")


def op_of(tool_args) -> str:
    """取「操作词」：结构化参数读 operation/action/…；纯字符串取首个词。

    旧实现直接对 JSON 文本做 startswith，导致只读白名单永不命中。
    """
    if isinstance(tool_args, dict):
        for key in _OP_KEYS:
            val = tool_args.get(key)
            if isinstance(val, str) and val.strip():
                val = val.strip()
                # 自由文本命令（cmd_executor.command）取首个词
                if key in ("command", "cmd"):
                    parts = val.split()
                    return parts[0].lower() if parts else ""
                return val.split()[0].lower()
        return ""
    text = str(tool_args or "").strip()
    if text.startswith("{"):
        parsed = args_to_dict(text)
        if parsed:
            return op_of(parsed)
    parts = text.split()
    return parts[0].lower() if parts else ""


def _read_or_guard(policy: dict, op: str, tool_args, default: str) -> str:
    """只读词命中后再看 guards：带破坏性标志就退回写/执行。"""
    text = args_text(tool_args).lower()
    for guard in policy.get("guards", {}).get(op, []):
        if guard.lower() in text:
            return default
    return TIER_READ


def tier_of(tool_name: str, tool_args) -> str:
    """判定一次调用的风险分级。未知工具按写操作处理（要确认，不静默放行）。"""
    policy = TOOL_POLICY.get(tool_name)
    if policy is None:
        return TIER_WRITE
    default = policy.get("default", TIER_WRITE)
    op = op_of(tool_args)
    if not op:
        return default

    write_ops = [w for w in policy.get("write_ops", []) if w]
    read_ops = [r for r in policy.get("read_ops", []) if r]

    # 精确匹配优先：否则 "diary_list" 会被前缀 "diary" 误判成写操作
    if op in write_ops:
        return default
    if op in read_ops:
        return _read_or_guard(policy, op, tool_args, default)

    # 前缀兜底：读写词表都有前缀命中时，取更长的那个
    best_w = max((w for w in write_ops if op.startswith(w)), key=len, default="")
    best_r = max((r for r in read_ops if len(r) >= 4 and op.startswith(r)),
                 key=len, default="")
    if best_r and len(best_r) > len(best_w):
        return _read_or_guard(policy, op, tool_args, default)
    return default


def danger_reason(tool_name: str, tool_args, tier: str = "") -> str:
    """命中危险模式则返回原因，否则空串。tier 为空时自行推断。"""
    low = args_text(tool_args).lower()
    for pattern, reason in _DANGER_RULES:
        if pattern.search(low):
            return reason
    if not tier:
        tier = tier_of(tool_name, tool_args)
    if tier == TIER_WRITE:
        compact = low.replace("\\\\", "/").replace("\\", "/")
        for marker in _SYSTEM_PATH_MARKERS:
            if marker in compact:
                return f"写入系统目录（{marker}）"
    return ""


def plan_is_write_operation(tool_name: str, tool_args) -> bool:
    """Plan 模式下判断一次工具调用是否属于「写操作」（应被拦截）。

    返回 True 表示会修改状态/文件/系统，应拦截；False 表示只读，可放行。
    """
    rules = PLAN_WRITE_RULES.get(tool_name)
    if rules is None:
        # 未登记的未知工具：保守拦截
        return True
    if rules == "*":
        return True
    if not rules:
        return False
    text = args_text(tool_args).strip().lower()
    op = op_of(tool_args)
    parts = text.split()
    for kw in rules:
        kwp = kw.split()
        if len(kwp) == 1:
            # 单字关键字：精确匹配操作词，或作为其前缀/后缀（避免 "editor" 误中 "edit"）
            if op == kw or op.startswith(kw) or op.endswith(kw):
                return True
        else:
            # 多词规则，如 "remote add" / "branch -d"
            if text.startswith(kw) or " ".join(parts[:len(kwp)]) == kw:
                return True
    return False


class SafetyLayer:
    """统一安全检查层（纯本地判定）"""

    def __init__(self):
        self.mode = MODE_NORMAL
        self.cli = None
        self._lock = threading.Lock()
        self._permissions_override = None  # set_permissions 注入的显式权限
        self._session_allow = set()        # 本会话「总是允许」的工具
        self.last_reason = ""              # 最近一次判定的原因（供 UI 显示）

    def set_cli(self, cli):
        self.cli = cli

    def get_mode(self) -> int:
        return self.mode

    def get_mode_name(self) -> str:
        return MODE_NAMES.get(self.mode, "未知")

    def set_mode(self, mode: int):
        self.mode = mode

    def cycle_mode(self) -> str:
        """切换到下一个模式，返回新模式名称"""
        self.mode = (self.mode + 1) % 3
        return self.get_mode_name()

    def clear_session_allow(self):
        """退出会话 / 切模式时清空「总是允许」记忆。"""
        with self._lock:
            self._session_allow.clear()

    # ── 声明式权限（allow/ask/deny）──
    # 规则语法：
    #   "*"               → 匹配任意工具/操作
    #   "tool"            → 精确匹配工具名
    #   "tool:*"          → 该工具任意操作
    #   "tool:op"         → 工具名 + 参数首个词命中 op 前缀
    # 优先级：deny（阻断）> ask（强制确认）> allow（自动放行）> 默认（按模式）

    def set_permissions(self, allow=None, ask=None, deny=None):
        """显式注入权限规则（测试或启动时调用），优先级最高。"""
        self._permissions_override = {
            "allow": list(allow or []),
            "ask": list(ask or []),
            "deny": list(deny or []),
        }

    def _get_permissions(self) -> dict:
        if self._permissions_override is not None:
            return self._permissions_override
        return self._load_permissions()

    def _load_permissions(self) -> dict:
        try:
            from .config import load_config
        except ImportError:
            try:
                from config import load_config
            except ImportError:
                return {"allow": [], "ask": [], "deny": []}
        cfg = load_config() or {}
        perm = cfg.get("permissions") or {}
        return {
            "allow": perm.get("allow", []) or [],
            "ask": perm.get("ask", []) or [],
            "deny": perm.get("deny", []) or [],
        }

    def _permission_match(self, rule: str, tool_name: str, tool_args) -> bool:
        rule = (rule or "").strip()
        if not rule:
            return False
        if rule == "*":
            return True
        if ":" in rule:
            rtool, raction = rule.split(":", 1)
            rtool = rtool.strip()
            raction = raction.strip()
            if rtool != tool_name:
                return False
            if raction in ("*", ""):
                return True
            op = op_of(tool_args)
            return bool(op) and (op == raction or op.startswith(raction))
        return rule == tool_name

    # ── 核心：拦截检查 ──

    def check(self, tool_name: str, tool_args) -> Tuple[bool, str]:
        """检查工具调用是否安全，返回 (允许执行, 消息)。

        tool_args 可以是 dict（FC 路径）或 JSON 字符串（旧调用方 / 测试）。
        """
        # ── Plan 模式只读约束（最高优先级，先于所有安全模式判断）──
        cli = self.cli
        if cli is not None and getattr(cli, 'plan_mode', False):
            if plan_is_write_operation(tool_name, tool_args):
                return False, "PLAN 模式：写操作已暂挂（只读调研中）。请在 /build 批准后执行。"
            return True, ""

        perm = self._get_permissions()

        # deny 最高优先级：直接阻断（即便无限制模式也生效）
        for rule in perm.get("deny", []):
            if self._permission_match(rule, tool_name, tool_args):
                return False, f"权限拒绝（deny 规则 '{rule}' 命中）: {tool_name}"

        tier = tier_of(tool_name, tool_args)

        # 危险模式硬拒（无限制模式由用户显式选择跳过）
        if self.mode != MODE_UNRESTRICTED:
            reason = danger_reason(tool_name, tool_args, tier)
            if reason:
                return False, f"危险操作已拦截: {tool_name} —— {reason}"

        # ask：强制人工确认（覆盖自动放行，即便无限制模式也确认）
        for rule in perm.get("ask", []):
            if self._permission_match(rule, tool_name, tool_args):
                return self._ask_user_confirm(
                    tool_name, tool_args,
                    risk_level="中",
                    impact="命中 ask 规则，需你确认后执行",
                    reason=f"权限规则 '{rule}'"
                )

        # allow：自动放行
        for rule in perm.get("allow", []):
            if self._permission_match(rule, tool_name, tool_args):
                return True, ""

        # 无限制模式：直接放行
        if self.mode == MODE_UNRESTRICTED:
            return True, ""

        # 人工确认模式：所有指令都确认
        if self.mode == MODE_MANUAL:
            return self._ask_user_confirm(
                tool_name, tool_args,
                risk_level="中",
                impact="当前为人工确认模式，所有指令需要确认",
                reason="模式要求"
            )

        # 规则确认模式：只读放行，写/执行确认一次
        if tier == TIER_READ:
            self.last_reason = f"{tool_name}: 只读操作"
            return True, ""

        with self._lock:
            session_ok = tool_name in self._session_allow
        if session_ok:
            self.last_reason = f"{tool_name}: 本会话已允许"
            return True, ""

        if tool_name not in TOOL_POLICY:
            return self._ask_user_confirm(
                tool_name, tool_args,
                risk_level="未知",
                impact="未登记的工具，无法判断副作用",
                reason="未知工具（默认按写操作处理）"
            )

        return self._ask_user_confirm(
            tool_name, tool_args,
            risk_level="中" if tier == TIER_WRITE else "高",
            impact="可撤销的写入操作" if tier == TIER_WRITE else "执行系统命令 / 外部动作",
            reason=f"风险分级: {tier}"
        )

    # ── 用户交互 ──

    @staticmethod
    def _args_brief(tool_args, limit: int = 80) -> str:
        """把参数压成一行短摘要，用于回执里指明是哪一次调用。"""
        if not isinstance(tool_args, dict):
            if isinstance(tool_args, str):
                return tool_args.strip()[:limit]
            return ""
        keys = ("operation", "action", "path", "directory", "command", "pattern")
        parts = []
        for k in keys:
            v = tool_args.get(k)
            if v in (None, ""):
                continue
            text = str(v)
            if len(text) > 48:
                text = text[:45] + "..."
            parts.append(f"{k}={text}")
            if len(", ".join(parts)) >= limit:
                break
        return ", ".join(parts)[:limit]

    def _ask_user_confirm(self, tool_name: str, tool_args,
                          risk_level: str = "中", impact: str = "",
                          reason: str = "") -> Tuple[bool, str]:
        """向用户展示风险信息并请求确认。

        非交互环境（管道 / 日志镜像 / 前端捕获 stdout）直接 fail-closed，
        返回可操作的提示，而不是让 input() 抛 EOF 再谎报「用户中断」。
        """
        if not _stdin_is_tty():
            self.last_reason = f"{tool_name}: 非交互环境，需确认但无 TTY"
            # 带上被拦下的操作与路径：只说工具名时，模型不知道是哪一次调用被拒，
            # 分不清「读这个文件被拒」还是「写那个文件被拒」，容易换个路径瞎试。
            detail = self._args_brief(tool_args)
            target = f"{tool_name}({detail})" if detail else tool_name
            return False, (
                f"需要人工确认，但当前不是交互终端（无 TTY）: {target}。"
                f"解决办法：改用 /safe off（无限制模式 unrestricted），"
                f"或在 config.json 的 permissions.allow 里加规则（如 \"{tool_name}\"）。"
            )

        from colorama import Fore, Style

        level_colors = {
            "低": Fore.YELLOW,
            "中": Fore.LIGHTYELLOW_EX,
            "高": Fore.RED,
            "未知": Fore.LIGHTBLACK_EX,
        }
        level_color = level_colors.get(risk_level, Fore.YELLOW)

        display_args = args_text(tool_args)
        if len(display_args) > 200:
            display_args = display_args[:200] + "..."

        print()
        print(f"  {Fore.RED}{'═' * 50}{Style.RESET_ALL}")
        print(f"  {Fore.RED}  安全检查{Style.RESET_ALL}")
        print(f"  {Fore.RED}{'═' * 50}{Style.RESET_ALL}")
        print(f"  {Fore.CYAN}工具:{Style.RESET_ALL} {tool_name}")
        print(f"  {Fore.CYAN}参数:{Style.RESET_ALL} {display_args}")
        print(f"  {level_color}风险:{Style.RESET_ALL} {risk_level}")
        if reason:
            print(f"  {Fore.YELLOW}原因:{Style.RESET_ALL} {reason}")
        if impact:
            print(f"  {Fore.YELLOW}影响:{Style.RESET_ALL} {impact}")
        print(f"  {Fore.RED}{'─' * 50}{Style.RESET_ALL}")

        try:
            choice = input(f"  {Fore.WHITE}是否执行? (y=执行 / n=跳过 / a=本会话总是允许): "
                           f"{Style.RESET_ALL}").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            self.last_reason = f"{tool_name}: 确认输入被中断"
            return False, "确认被中断（未执行）；非交互场景请用 /safe off（unrestricted）"

        if choice in ('a', 'all', '总是', 'always'):
            with self._lock:
                self._session_allow.add(tool_name)
            return True, f"本会话已允许 {tool_name}"
        if choice in ('y', 'yes', '是'):
            return True, "用户确认执行"
        return False, "用户取消执行"


def _stdin_is_tty() -> bool:
    """是否存在可交互终端。测试可 monkeypatch lix_core.safety._stdin_is_tty。"""
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except (ValueError, AttributeError):
        return False


# ── 全局单例 ──
_safety = SafetyLayer()


def get_safety() -> SafetyLayer:
    return _safety
