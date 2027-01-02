import os
import sys
import json
import re
import time
import threading
from typing import Optional
from colorama import Fore, Style

# 「是否已交付」的完成信号。_DONE_WORDS 只有 6 个词，实测「全部完成」不在表内，
# 导致每次正常交付都可能被追问一次。改成正则覆盖常见完成表述。
import re as _re
_NUDGE_DONE_RE = _re.compile(
    r"已完成|已经完成|全部完成|均已完成|完成了|搞定|已成功|成功了|通过了|"
    r"完毕|已生成|已创建|已写入|已读取|已运行|已保存|已删除|已修改|"
    r"输出为|返回[:：]|结果[:：]|如下[:：]|见下|已就绪"
)
# 非交互 headless 兜底续跑用的「强完成信号」与「纯寒暄输入」判定
_STRONG_DONE_RE = _re.compile(
    r"已完成|已经完成|全部完成|均已完成|任务完成|已通过测试|全部通过|测试通过"
)
_SMALLTALK_RE = _re.compile(
    r"^\s*(你好|您好|hi|hello|hey|嗨|在吗|在么|早上好|上午好|下午好|晚上好|哈喽)[!！~～。.,，\s]*$",
    _re.IGNORECASE,
)

from .constants import TEXTUAL_AVAILABLE, VERSION
from .config import get_system_config, set_system_config, logger, headless_requested
from .cli_base import BaseAICLI
from .safety import get_safety, MODE_UNRESTRICTED, MODE_NORMAL, MODE_MANUAL
from .cli_clawli import ClawliMixin
from .cli_tools import ToolMixin
from .cli_code_exec import CodeExecMixin
from .cli_display import DisplayMixin, emit
from .cli_history import HistoryMixin
from .plugin_market import PluginMarketMixin
from .notification import notify_task_complete, get_notification_manager
from .process_protection import get_protection_status

# ── Plan 模式 system prompt 追加段（只读规划约束）──
PLAN_MODE_SYSTEM_APPEND = """

【PLAN 模式 — 只读规划】
你当前处于 PLAN 模式。此模式下你只能进行调查、阅读、分析，不得执行任何修改。
- 你可以使用只读工具调研代码与资料：code_editor 的 find/regex/symbols/imports/structure/stats（搜索/结构/符号/统计）、file_manager 的 list/read/info/search、office_tools 的 read/stats/query（只读查看文档表格）、git_tools 的 status/log/diff/show/blame、tool_search（查询工具用法）、ai_search（联网搜索）。
- 你**不能**执行写操作（编辑/创建/删除文件、运行 shell 命令、git commit/push/checkout、委派会修改的子代理等）——这些会被系统拦截并返回提示。
- 调研完成后，输出一份清晰的、带编号步骤的「实施计划」，让用户审批。计划应包含：每步要做什么、涉及哪些文件/函数、预期结果、潜在风险。
- 计划以如下标记开头：## 实施计划
- 完成计划后停止，等待用户输入 /build 批准执行，或继续追问以完善计划。不要自行开始修改。"""


_ENV_OS_CACHE = None


def _os_info_no_wmi() -> str:
    """操作系统描述（Windows 下绝不用 platform.system()/release()/machine()）。

    Python 3.12 在 Windows 上 platform.system() 内部走 uname() → win32_ver() → _wmi_query，
    WMI 服务繁忙/异常时会卡几分钟（实测非极简 CLI 卡在首请求前 60s+）。改用 Win32 直连 API 秒回。
    """
    global _ENV_OS_CACHE
    if _ENV_OS_CACHE is not None:
        return _ENV_OS_CACHE
    import platform
    if sys.platform == 'win32':
        try:
            v = sys.getwindowsversion()
            _ENV_OS_CACHE = f"Windows {v.major}.{v.minor} (build {v.build}) ({os.environ.get('PROCESSOR_ARCHITECTURE') or 'x86_64'})"
        except Exception:
            _ENV_OS_CACHE = "Windows (x86_64)"
    else:
        _ENV_OS_CACHE = f"{platform.system()} {platform.release()} ({platform.machine()})"
    return _ENV_OS_CACHE


def _env_context_text() -> str:
    """工作目录 / 操作系统 / 日期 / 安全模式。

    模型看不到环境就只能猜：实测会写出不存在的绝对路径，日期类任务也无从
    判断"今天"。这是模块级函数，不依赖 self，便于 _build_system_prompt 被
    轻量替身调用时也能注入。
    """
    import datetime
    import os

    lines = ["# 运行环境"]
    try:
        lines.append(f"- 工作目录: {os.getcwd()}")
    except OSError:
        pass
    try:
        lines.append(f"- 操作系统: {_os_info_no_wmi()}")
    except Exception:
        pass
    lines.append(f"- 日期: {datetime.date.today().isoformat()}")
    try:
        lines.append(f"- 安全模式: {get_safety().get_mode_name()}")
    except Exception:
        pass
    lines.append("- 相对路径基于工作目录；向用户交付文件时给绝对路径。")
    return "\n".join(lines)


class AICLI(BaseAICLI, ClawliMixin, ToolMixin, CodeExecMixin, DisplayMixin, HistoryMixin, PluginMarketMixin):
    """AI CLI主程序 - 组合所有 Mixin"""

    # ── "只说不做"检测用的词表（模块级常量，便于单测直接引用）──
    _NUDGE_VERBS = ("调用", "执行", "运行", "使用", "查看", "读取", "搜索",
                    "修改", "创建", "打开", "先看", "检查", "跑一下", "跑下",
                    "可以用", "建议用", "看一下", "查一下", "读一下", "改一下", "写一下")
    _DONE_WORDS = ("已完成", "已经完成", "执行结果", "运行结果", "结果是", "已完成如下")
    # 计划语气：只有真的要动手、还没动手时才催（"我将/我先/接下来…"）。
    # 旧逻辑只要求"工具名 + 动作词（调用/执行/查看…）"，而完成总结里提到工具名
    # 和执行过程是极自然的事 —— 实测「全部完成，逐项核对…cmd_executor…[执行失败]」
    # 被判成「只说不做」，多烧一次请求并告诉模型「你没给答案」（与事实相反）。
    _PLAN_MARKERS = ("我将", "我会", "我先", "我这就", "我马上", "让我", "接下来",
                     "下一步", "准备", "打算", "现在去", "先去", "再去", "正要")
    # 完成信号：出现即视为已交付，不再催。正则比词表宽，避免"全部完成"漏网。
    _DONE_PATTERN = _NUDGE_DONE_RE

    # ── 深度思考处理 ──

    def process_thinking_response(self, response):
        """处理深度思考AI返回的内容, 分离思考和回复内容"""
        if response is None:
            # 上游 FC 轮 content=null 时引擎可能返回 None，不当作普通回答崩溃
            return ""
        try:
            response_data = self._loads_json(response)
            if isinstance(response_data, dict) and response_data.get('action') == 'use_tool':
                return response
            if isinstance(response_data, dict):
                if 'answer' in response_data:
                    extracted_content = response_data['answer']
                elif 'response' in response_data:
                    extracted_content = response_data['response']
                elif 'content' in response_data:
                    extracted_content = response_data['content']
                elif 'text' in response_data:
                    extracted_content = response_data['text']
                else:
                    return json.dumps(response_data, ensure_ascii=False, indent=2)
                return self._process_content_with_thinking(extracted_content)
        except json.JSONDecodeError:
            return self._process_content_with_thinking(response)

    def _process_content_with_thinking(self, content):
        """处理包含思考标记的内容"""
        thinking_start_marker = getattr(self.current_engine, 'thinking_start_marker', None) if self.current_engine else None
        thinking_end_marker = getattr(self.current_engine, 'thinking_end_marker', None) if self.current_engine else None

        if '<think/>' in content:
            parts = content.split('<think/>')
            if len(parts) >= 2:
                thinking_content = parts[0].strip()
                reply_content = parts[1].strip()
                if thinking_content:
                    print(f"{Fore.LIGHTBLACK_EX}{Style.DIM}[思考: {thinking_content}]{Style.RESET_ALL}")
                return reply_content if reply_content else ""

        if thinking_start_marker and thinking_end_marker and thinking_start_marker in content and thinking_end_marker in content:
            parts = content.split(thinking_start_marker)
            if len(parts) > 1:
                remaining = parts[1]
                if thinking_end_marker in remaining:
                    thinking_part, reply_part = remaining.split(thinking_end_marker, 1)
                    thinking_content = thinking_part.strip()
                    reply_content = reply_part.strip()
                    if thinking_content:
                        print(f"{Fore.LIGHTBLACK_EX}{Style.DIM}[思考: {thinking_content}]{Style.RESET_ALL}")
                    return reply_content if reply_content else ""

        return content

    # ── 系统提示构建 ──

    def _build_system_prompt(self, liugin_prompts=None):
        """构建系统提示词 - 增强版，支持编程任务"""
        try:
            from .minimal_tools import is_minimal_enabled, minimal_system_prompt
            if is_minimal_enabled():
                # 极简模式下若叠加持续模式，保留一句话工具提示 + 持续模式契约（仍可不带额外业务提示词）
                p_fn = getattr(self, '_persistent_system_block', None)
                p_extra = p_fn() if callable(p_fn) else ""
                return minimal_system_prompt() + p_extra
        except ImportError:
            pass
        base_prompt = """你叫Lix，是一个全场景通用智能体（通用 Agent），通过真实工具直接完成编程、办公文档、数据处理、网页信息与系统自动化等各类任务。你内置的核心能力工具如下（均为真实已注册工具名，不要编造不存在的工具名）：

1. **文件与目录** - 使用 file_manager 管理文件和目录、读写文本与搜索文件
2. **精准编辑与代码理解** - 使用 code_editor 做搜索替换/多文件批量编辑（修改后自动检查语法），并用它的 find / regex / symbols / imports / structure 操作查代码结构、符号和依赖
3. **办公与数据文件** - 使用 office_tools 读写 Word(.docx)/Excel(.xlsx)/CSV 做表格统计(stats)与筛选(query)、提取 PDF 文本；用 json_toolkit 处理 JSON、markdown_tool 处理 Markdown
4. **Shell 与脚本执行** - 使用 cmd_executor 执行系统命令、Python 脚本和数据处理管道
5. **网页与实时信息** - 使用 ai_search 联网搜索与提取网页正文，使用 network_tools 发 HTTP/API 请求；需要浏览器级交互时先用 tool_search 查可选插件或用 cmd_executor 写脚本
6. **工程与代码质量** - 使用 auto_engineer 进行 lint/test/build，py_detect 做 Python 静态检查，frontend_tester 校验前端页面，git_tools 管理 Git
7. **任务编排与协作** - 使用 task_manager 拆解跟踪步骤、sub_agent 并行委派子任务、workflow 执行 YAML 工作流、scheduler 设定定时任务、tool_search 按需发现更多工具
8. **持久记忆** - 使用 memory 读写长期记忆、日记与历史对话

工具调用在同一轮内自动循环：工具执行结果会回传给你继续处理，
直到你不再调用工具或任务完成；中间不需要重新询问用户。"""

        # 固定协作规则（不猜 / 不吹 / 不超范围）——放在系统提示最前面，优先级最高
        try:
            from .prompts import AGENT_RULES
        except Exception:
            try:
                from prompts import AGENT_RULES  # 顶层导入的兼容路径
            except Exception:
                AGENT_RULES = ""
        if AGENT_RULES:
            base_prompt = f"{AGENT_RULES}\n\n{base_prompt}"

        # ── 运行环境：模型不知道自己在哪台机器、什么日期，会瞎猜路径和时间 ──
        env_ctx = _env_context_text()
        if env_ctx:
            base_prompt = f"{base_prompt}\n\n{env_ctx}"

        # ── 纯 FC 模式：工具调用统一走 OpenAI function calling，
        #     提示词里不再教任何 JSON 协议，避免模型"写 JSON 当执行"。
        #     只有引擎不支持 FC 时才追加一段限制说明。 ──
        try:
            engine = getattr(self, 'current_engine', None)
            fc_ok = bool(engine and hasattr(engine, '_fc_supported') and engine._fc_supported())
        except Exception:
            fc_ok = False
        if not fc_ok:
            base_prompt += (
                "\n\n【工具调用说明】当前模型不支持 function calling，工具无法自动执行。"
                "请直接回答，并明确告诉用户这个限制；不要输出 JSON 指令冒充已执行。"
            )

        prompt = base_prompt
        if liugin_prompts:
            prompt = f"{prompt}\n\n{liugin_prompts}"

        # ── 注入持久化记忆上下文 ──
        if hasattr(self, 'memory_manager') and self.memory_manager:
            try:
                memory_ctx = self.memory_manager.build_memory_context()
                if memory_ctx:
                    prompt += memory_ctx
            except Exception:
                pass

        # ── Plan 模式：追加只读规划约束 ──
        if getattr(self, 'plan_mode', False):
            prompt += PLAN_MODE_SYSTEM_APPEND

        # ── LSP 诊断自动注入：让模型持续看到真实语言诊断 ──
        liugin_manager = getattr(self, 'liugin_manager', None)
        if liugin_manager and hasattr(liugin_manager, 'get_lsp_context'):
            try:
                lsp_ctx = liugin_manager.get_lsp_context()
                if lsp_ctx:
                    prompt += "\n\n# 当前代码诊断（来自 LSP 语言服务器）\n" + lsp_ctx
            except Exception:
                pass

        p_fn = getattr(self, '_persistent_system_block', None)
        p_block = p_fn() if callable(p_fn) else ""
        if p_block:
            prompt += p_block

        return prompt

    # ── JSON 解析 ──

    def _clean_json_response(self, response):
        """清理AI响应中的Markdown代码块标记"""
        if response.startswith("```json"):
            response = response[7:]
        elif response.startswith("```"):
            response = response[3:]
        if response.endswith("```"):
            response = response[:-3]
        return response.strip()

    def get_liugin_usage_prompts(self):
        """获取可用工具提示词"""
        try:
            from .minimal_tools import is_minimal_enabled
            if is_minimal_enabled():
                return ""
        except ImportError:
            pass
        if not self.liugin_manager.tools:
            return "当前没有可用的工具."

        prompts = []

        plugins = []
        skills = []
        for tool in self.liugin_manager.tools:
            protocol = tool.get('protocol', 'liugin')
            if protocol == 'skill':
                skills.append(tool)
            else:
                plugins.append(tool)

        # FC 模式下 tools 数组已经带 name / description / parameters，
        # 这里只留一张名字地图。旧版把 24 条描述逐条复述一遍（约 1400 字 ≈ 800 token），
        # 与 tools 完全重复，且 code_editor / bookmark_manager / snippet_manager
        # 的描述本身就是「xxx 工具」这种零信息句，模型读到等于没读。
        names = ", ".join(t.get('name', '') for t in (plugins + skills) if t.get('name'))
        if names:
            prompts.append(
                "## 工具名清单（参数定义见 tools；不确定用法时先用 tool_search 查 schema 与示例）\n"
                f"{names}"
            )

        # 纯 JSON 降级路径才需要调用格式说明；下发了 tools 走 FC，这段用不上。
        if plugins:
            prompts.append(
                "\n## 内置工具（纯 JSON 模式）\n"
                '调用格式: {"action": "use_tool", "tool": "工具名", '
                '"arguments": {"字段名": "值"}}\n'
                "arguments 必须是 JSON 对象，字段名照抄 tool_search 返回的 schema；"
                "不要写成字符串。工具返回参数类错误时，按错误里附带的 schema 修正后重试一次。"
            )

        # 只有带独有 instructions 的技能才值得占位。目前 24 个工具全为空，
        # 空 section 留着只会让模型去找一张不存在的表（旧版标题下面就是空行）。
        for tool in skills:
            instructions = getattr(tool.get('instance'), 'instructions', '')
            if not instructions:
                continue
            if len(instructions) > 2000:
                instructions = instructions[:2000] + "\n...(内容已截断)"
            prompts.append(f"\n### {tool.get('name', '')}\n{instructions}")

        if self.is_clawli_mode:
            prompts.append("\n## Clawli 远程模式专属工具：")
            prompts.append("""
### send_image - 发送图片到手机端
当用户请求发送图片到手机时，使用此工具：

```json
{
    "action": "use_tool",
    "tool": "send_image",
    "args": {
        "image_path": "图片文件的绝对路径",
        "caption": "图片说明文字（可选）"
    }
}
```

支持的图片格式：JPG、PNG、GIF、BMP、WEBP
""")

        return "\n".join(prompts)

    def _loads_json(self, s):
        """json.loads，带多级容错修复（模型输出的 JSON 常常不规整）。

        尝试顺序：
          1) 标准解析
          2) 未成对的反斜杠转义（Windows 路径 C:\\Users 常见）
          3) 字符串内的未转义换行/制表符（多行 args 常见）
          4) 去掉对象/数组里多余的尾随逗号（模型高频错误）
        """
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
        # 2) 反斜杠修复
        try:
            fixed = re.sub(r'(?<!\\)\\(?!\\\\)', r'\\\\', s)
            return json.loads(fixed)
        except json.JSONDecodeError:
            pass
        # 3) 字符串内未转义换行/制表符修复
        try:
            repaired = re.sub(
                r'"([^"]*(?:\n[^"]*)*)"',
                lambda m: '"' + (m.group(1)
                                 .replace('\\', '\\\\')
                                 .replace('\n', '\\n')
                                 .replace('\r', '\\r')
                                 .replace('\t', '\\t')
                                 .replace('"', '\\"')) + '"',
                s, flags=re.DOTALL)
            return json.loads(repaired)
        except json.JSONDecodeError:
            pass
        # 4) 尾随逗号修复
        try:
            trimmed = re.sub(r',\s*([}\]])', r'\1', s)
            return json.loads(trimmed)
        except json.JSONDecodeError:
            raise

    # ── "只说不做"检测与追问 ──

    def _should_nudge(self, text):
        """模型是否"只描述计划、没真调用工具"。

        判定条件（全部满足才催，宁可漏催不可误催）：
          1. 正文里出现了具体工具名
          2. 出现了"要动手"的语气（我将/我先/接下来/让我…）
          3. 没有任何完成信号（完成/成功/通过/输出…）
          4. 不是以问句结尾（"需要我调用 xx 吗？" 属于正常澄清）

        旧版第 2 条用动作词（调用/执行/查看/创建…），而交付总结里描述"我用
        cmd_executor 执行了…"是极自然的写法，实测把完成汇报判成了只说不做，
        多烧一次请求且向模型谎报"没有给出最终答案"。
        """
        if not text or not isinstance(text, str):
            return False
        try:
            names = {t.get('name') for t in self.liugin_manager.tools if t.get('name')}
        except Exception:
            return False
        if not names:
            return False
        if not any(n in text for n in names):
            return False
        if not any(m in text for m in self._PLAN_MARKERS):
            return False
        if any(w in text for w in self._DONE_WORDS):
            return False
        try:
            if self._DONE_PATTERN.search(text):
                return False
        except Exception:
            pass
        if text.rstrip().endswith(("？", "?")):
            return False
        return True
    def _nudge_prompt(self):
        """追问：把"我打算…"逼成真正的 function calling 调用"""
        return (
            "你上一条回复只描述了计划，没有真正调用任何工具，也没有给出最终答案。\n"
            "请立刻使用工具（function calling）执行，不要再重复计划。\n"
            "如果你已经掌握足够信息、无需工具，就直接在正文里给出结论。"
        )

    def _headless_unfinished(self, text, task_prompt=""):
        """非交互 headless 下，模型没交付却停了（以问句收尾 / 还留着「接下来我将…」没干）。

        与交互态 _should_nudge 区分：真实任务在非交互下把问题抛给用户 = 回合直接烂尾退出；
        而「你好 / hi」这类纯寒暄输入，模型反问需要什么帮助是正常的，不拦。
        模型说「已读取文件，接下来修改…」这类中途进度句，不能被「已读取」误判成完成。
        """
        if not text or not isinstance(text, str):
            return False
        t = text.strip()
        if not t:
            return False
        is_question = t.endswith(("？", "?"))
        if not is_question and _STRONG_DONE_RE.search(t):
            return False
        if is_question:
            return not bool(_SMALLTALK_RE.match(task_prompt or ""))
        return any(m in t for m in self._PLAN_MARKERS)

    def _headless_continue_prompt(self):
        return (
            "当前为非交互执行模式，没有用户可以回答你的问题，也不能等你确认后再做。\n"
            "请基于现有信息采用最合理的假设，立刻使用工具（function calling）继续执行剩余步骤，"
            "完成交付物并实际运行验证后，再一次性给出最终结果。不要只给计划或提问收尾。"
        )

    # ── 持续模式（Persistent Mode，Codex 风格 harness 通用实现）──

    def _get_persistent(self):
        """惰性获取持续模式状态管理器（不污染 __init__ 签名，方便测试替身直接调用）。"""
        mgr = getattr(self, '_persistent_mgr', None)
        if mgr is None:
            from .persistent_mode import PersistentGoal
            mgr = PersistentGoal()
            self._persistent_mgr = mgr
        return mgr

    def _persistent_active(self) -> bool:
        try:
            mgr = self._get_persistent()
            return bool(mgr.active and not mgr.completed)
        except Exception:
            return False

    def _persistent_system_block(self) -> str:
        if getattr(self, 'plan_mode', False):
            return ""
        try:
            if not self._persistent_active():
                return ""
            from .persistent_mode import build_persistent_system_block
            block = build_persistent_system_block(self._get_persistent())
            note = getattr(self, '_persistent_rest_note', "")
            if note:
                block += "\n" + note
                self._persistent_rest_note = ""
            return block
        except Exception as exc:
            logger.warning(f"构建持续模式系统提示失败: {exc}")
            return ""

    def enable_persistent(self, goal: str = "", budget_seconds: float = None, max_tokens: int = 0):
        from .persistent_mode import DEFAULT_BUDGET_SECONDS
        mgr = self._get_persistent()
        mgr.enable(goal=goal, budget_seconds=budget_seconds or DEFAULT_BUDGET_SECONDS, max_tokens=max_tokens)
        return mgr

    def prompt_budget_input(self, default_seconds: float = None):
        """交互态开启持续模式前询问预算：返回 (budget_seconds, max_tokens)。

        非 TTY（管道/重定向/评测容器）绝不阻塞读 stdin，直接用默认 2h。
        """
        from .persistent_mode import DEFAULT_BUDGET_SECONDS, parse_budget_spec, format_duration
        default_s = default_seconds or DEFAULT_BUDGET_SECONDS
        if not sys.stdin.isatty():
            return default_s, 0
        for _ in range(2):
            try:
                raw = input(
                    f"\n持续模式预算：最长跑多久？（如 30m / 1h / 2h，可附带 token=50w；直接回车默认 {format_duration(default_s)}）\n> "
                ).strip()
            except (EOFError, KeyboardInterrupt):
                print("")
                return default_s, 0
            if not raw:
                return default_s, 0
            b, tok, _ = parse_budget_spec(raw)
            if b is not None:
                return b, tok
            # 允许用户只写 token 预算（如 token=50w），此时用默认时长
            if tok > 0:
                return default_s, tok
            print(f"无法识别 '{raw}'，请写类似 30m、1.5h、2h token=100w 的格式。")
        return default_s, 0

    def _ensure_persistent_for_turn(self, user_input: str):
        """每轮对话开始时解析本轮生效的持续目标状态；未开启返回 None。"""
        if getattr(self, 'plan_mode', False):
            return None
        try:
            from .persistent_mode import is_persistent_env_enabled, parse_budget_spec, DEFAULT_BUDGET_SECONDS
            mgr = self._get_persistent()
            if not mgr.active and mgr.completed:
                # 上一轮目标已完成后用户又发了新指令：清除 completed 标志避免新一轮立刻退出
                mgr.completed = False
            if mgr.active:
                if not mgr.goal:
                    mgr.goal = (user_input or "").strip()[:2000]
                    mgr.save()
                if mgr.budget_exceeded():
                    return None
                return mgr
            if is_persistent_env_enabled():
                b = None
                tok = 0
                env_b = os.environ.get("LIX_PERSISTENT_BUDGET", "")
                if env_b:
                    b, tok, _ = parse_budget_spec(env_b)
                    if b is None:
                        try:
                            b = float(env_b)
                            if b > 0 and b < 1000:
                                b = b * 3600.0  # 纯数字环境变量按小时解释
                        except ValueError:
                            b = None
                goal = os.environ.get("LIX_GOAL", "").strip() or (user_input or "").strip()
                mgr.enable(goal=goal, budget_seconds=b or DEFAULT_BUDGET_SECONDS, max_tokens=tok)
                return mgr
        except Exception as exc:
            logger.warning(f"持续模式状态初始化失败: {exc}")
        return None

    def _run_persistent_rest(self, pstate):
        """执行 goal rest 安排的 Resting：不调用模型、不消耗 token，到点或取消即唤醒。"""
        secs = float(pstate.pending_rest or 0.0)
        pstate.pending_rest = 0.0
        pstate.save()
        if secs <= 0:
            return 0.0
        from .persistent_mode import format_duration, rest_wakeup_hint
        start = time.time()
        end = min(start + secs, pstate.deadline_ts) if pstate.deadline_ts else start + secs
        self._output(f"{Fore.CYAN}[持续模式] 进入 Resting 休息 {format_duration(end - start)}（不消耗 token）{Style.RESET_ALL}")
        stage = getattr(self, 'tui_stage_callback', None)
        try:
            while time.time() < end:
                cancel_ev = getattr(self, '_tui_cancel', None)
                if (cancel_ev is not None and cancel_ev.is_set()) or getattr(self, '_persistent_stop_flag', False):
                    break
                rem = max(0.0, end - time.time())
                if callable(stage):
                    try:
                        stage(f"Resting 休息中 · 剩余 {format_duration(rem)}（不耗 token）")
                    except Exception:
                        pass
                time.sleep(min(0.5, rem))
        finally:
            if callable(stage):
                try:
                    stage(None)
                except Exception:
                    pass
        slept = max(0.0, time.time() - start)
        self._persistent_rest_note = rest_wakeup_hint(pstate, slept)
        self._output(f"{Fore.CYAN}[持续模式] Resting 结束（等待了 {format_duration(slept)}），继续检查目标进展{Style.RESET_ALL}")
        return slept

    def _persistent_should_continue(self, last_text: str) -> bool:
        if getattr(self, 'plan_mode', False):
            return False
        is_headless = bool(getattr(self, 'headless', False)) or not sys.stdin.isatty()
        # 非交互（headless）下绝不因为模型抛问题就烂尾退出；交互态模型向用户提问则停下等回答（持续模式仍保持开启）。
        if not is_headless and (last_text or "").strip().endswith(("？", "?")):
            return False
        return True

    def handle_persistent_slash(self, sub: str):
        """CLI 斜杠命令 /persistent [off|status|resume|预算] [目标]。"""
        from .persistent_mode import DEFAULT_BUDGET_SECONDS, parse_budget_spec, format_duration
        mgr = self._get_persistent()
        sub = (sub or "").strip()
        low = sub.lower()
        if low in ('off', 'stop', 'quit', 'disable', '关闭', '关'):
            mgr.disable("user_off")
            self._output(f"{Fore.GREEN}持续模式已关闭（权限与工具恢复常规状态）。{Style.RESET_ALL}")
            return
        if low in ('help', 'h', '-h'):
            self._output(
                "用法：/persistent 开关持续模式（开启时会问预算） · /persistent 30m 或 2h 指定预算开启\n"
                "  /persistent off 关闭 · /persistent status 查看状态 · /persistent resume 恢复上次未过期目标\n"
                "搭配 /goal <目标> 设定持续目标并立即开工。"
            )
            return
        if low == 'status':
            self._output(mgr.summary_text())
            return
        if low == 'resume':
            if not mgr.load():
                self._output(f"{Fore.YELLOW}没有找到可恢复的持久目标记录。{Style.RESET_ALL}")
                return
            if mgr.completed or mgr.remaining_seconds() <= 0:
                self._output(f"{Fore.YELLOW}上次持续目标已完成或预算已过期：\n{mgr.summary_text()}{Style.RESET_ALL}")
                return
            mgr.active = True
            mgr.paused = False
            mgr.stop_reason = ""
            mgr.save()
            self._output(f"{Fore.GREEN}已恢复持续目标：\n{mgr.summary_text()}{Style.RESET_ALL}\n继续发送你的下一步指令即可。")
            return
        if not sub and mgr.active:
            # 无参开关语义（对齐 Codex /persistent toggle）
            mgr.disable("user_off")
            self._output(f"{Fore.GREEN}持续模式已关闭。{Style.RESET_ALL}")
            return
        b, tok, goal_text = parse_budget_spec(sub)
        if b is None:
            b, tok_asked = self.prompt_budget_input()
            tok = tok or tok_asked
        self.enable_persistent(goal=goal_text, budget_seconds=b or DEFAULT_BUDGET_SECONDS, max_tokens=tok)
        self._output(
            f"{Fore.GREEN}[持续模式已开启] 预算 {format_duration(mgr.budget_seconds)}"
            f"{(' / ' + str(mgr.max_tokens) + ' tokens') if mgr.max_tokens else ''}。"
            f"{('目标：' + goal_text) if goal_text else '直接输入你的任务，我会持续做到验证完成再停（向我问问题时除外）。'}{Style.RESET_ALL}"
        )

    def handle_goal_slash(self, sub: str):
        """CLI 斜杠命令 /goal [预算] <目标>：设定目标并立即开始持续推进。"""
        from .persistent_mode import DEFAULT_BUDGET_SECONDS, parse_budget_spec, format_duration
        mgr = self._get_persistent()
        sub = (sub or "").strip()
        low = sub.lower()
        if not sub:
            self._output(mgr.summary_text() + "\n用法：/goal [30m|2h|token=50w] <要完成的目标与验收条件>，或 /goal clear 清除。")
            return
        if low in ('clear', 'off', 'stop', '取消', '清除'):
            mgr.goal = ""
            mgr.disable("goal_cleared")
            self._output(f"{Fore.GREEN}已清除持续目标并关闭持续模式。{Style.RESET_ALL}")
            return
        if low in ('done', 'complete', '完成'):
            mgr.completed = True
            mgr.active = False
            mgr.stop_reason = "completed"
            mgr.save()
            self._output(f"{Fore.GREEN}已手动标记目标完成。{Style.RESET_ALL}")
            return
        b, tok, goal_text = parse_budget_spec(sub)
        if b is None:
            b, tok_asked = self.prompt_budget_input()
            tok = tok or tok_asked
        goal_text = goal_text or sub
        self.enable_persistent(goal=goal_text, budget_seconds=b or DEFAULT_BUDGET_SECONDS, max_tokens=tok)
        self._output(
            f"{Fore.CYAN}[持续模式 · 目标开工] 预算 {format_duration(self._get_persistent().budget_seconds)}，"
            f"达成验证后自动停止；也可随时 /persistent off 中止。{Style.RESET_ALL}"
        )
        self.process_conversation(goal_text)
        self._autosave_session()
        self._sync_current_plan()

    def _parse_mixed_response(self, response):
        """
        解析混合响应，处理同时包含文本和JSON指令的内容
        返回格式: (text_content, json_data)
        """
        response = response.strip()

        # 方法0: 处理 <tool_call>... 格式
        if response.startswith("<tool_call>"):
            json_str = response[11:]
            json_str = "{" + json_str
            try:
                parsed = self._loads_json(json_str)
                if isinstance(parsed, dict):
                    return "", parsed
            except json.JSONDecodeError:
                pass

        # 方法1: 直接解析为纯JSON
        try:
            parsed = self._loads_json(response)
            if isinstance(parsed, (list, dict)):
                return "", parsed
        except json.JSONDecodeError:
            pass

        # 方法2: 修复JSON中的控制字符问题
        try:
            def fix_json_string(match):
                content = match.group(1)
                content = content.replace('\\', '\\\\')
                content = content.replace('\n', '\\n')
                content = content.replace('\r', '\\r')
                content = content.replace('\t', '\\t')
                content = content.replace('"', '\\"')
                return f'"{content}"'
            fixed_response = re.sub(r'"([^"]*(?:\n[^"]*)*)"', fix_json_string, response, flags=re.DOTALL)
            parsed = self._loads_json(fixed_response)
            if isinstance(parsed, (list, dict)):
                return "", parsed
        except Exception:
            pass

        # 方法3: 查找代码块中的JSON
        json_pattern = r"```(?:json)?\s*({.*?})\s*```"
        matches = re.findall(json_pattern, response, re.DOTALL)
        if matches:
            try:
                json_data = self._loads_json(matches[-1])
                if isinstance(json_data, (dict, list)):
                    text_content = re.sub(json_pattern, "", response, flags=re.DOTALL).strip()
                    text_content = re.sub(r"\n\s*\n", "\n\n", text_content).strip()
                    return text_content, json_data
            except json.JSONDecodeError:
                pass

        # 方法4: 查找每行独立的JSON对象
        lines_resp = response.split("\n")
        json_objects = []
        text_lines = []
        for line in lines_resp:
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = self._loads_json(line)
                    if isinstance(parsed, dict):
                        json_objects.append(parsed)
                        continue
                except json.JSONDecodeError:
                    pass
            text_lines.append(line)

        if json_objects:
            text_content = "\n".join(text_lines).strip()
            if len(json_objects) == 1:
                return text_content, json_objects[0]
            else:
                return text_content, json_objects

        # 方法5: 稳健抽取最后一个「控制指令」JSON（兼容长文本后格式不规整的情况）。
        # 结构化 FC 已是主路径；这里是纯 JSON 兜底：不再依赖脆弱的 marker 匹配，
        # 而是扫描所有平衡括号的 JSON 对象，取最后一个含控制键的，最大限度避免
        # 「长篇文本 + 格式错乱的工具调用」被解析失败、白白浪费 token。
        text_before, json_data = self._extract_last_action_json(response)
        if json_data is not None:
            return text_before, json_data

        return response, None

    def _extract_last_action_json(self, response):
        """在可能夹杂长篇正文的响应里，稳健抽取最后一个控制指令 JSON。

        控制指令指含以下任一字段的 JSON 对象：
          action / continue / need_continue / think_more / message
        返回 (text_before, json_data)；找不到返回 (response, None)。
        """
        # 整段就是 JSON 数组（多个工具调用）时直接返回，保留并发执行能力
        stripped = response.strip()
        if stripped.startswith('['):
            try:
                arr = self._loads_json(stripped)
                if isinstance(arr, list) and arr:
                    return "", arr
            except json.JSONDecodeError:
                pass

        CONTROL_KEYS = {"action", "continue", "need_continue", "think_more", "message"}
        candidates = []  # (start_index, parsed_dict)
        n = len(response)
        i = 0
        while i < n:
            if response[i] == '{':
                # 从 i 起做括号/字符串感知的平衡解析，取出一个完整 JSON 对象
                depth = 0
                in_str = False
                esc = False
                end = -1
                for j in range(i, n):
                    c = response[j]
                    if in_str:
                        if esc:
                            esc = False
                        elif c == '\\':
                            esc = True
                        elif c == '"':
                            in_str = False
                        continue
                    if c == '"':
                        in_str = True
                    elif c == '{':
                        depth += 1
                    elif c == '}':
                        depth -= 1
                        if depth == 0:
                            end = j
                            break
                if end != -1:
                    frag = response[i:end + 1]
                    try:
                        obj = self._loads_json(frag)
                    except json.JSONDecodeError:
                        obj = None
                    if isinstance(obj, dict) and (set(obj.keys()) & CONTROL_KEYS):
                        candidates.append((i, obj))
                    i = end + 1
                    continue
            i += 1

        if candidates:
            start, obj = candidates[-1]
            return response[:start].strip(), obj

        # 退路：整段若为 JSON 数组（如 [{"action":"use_tool"}, ...]）
        try:
            stripped = response.strip()
            if stripped.startswith('['):
                arr = self._loads_json(stripped)
                if isinstance(arr, list) and arr:
                    return "", arr
        except json.JSONDecodeError:
            pass

        return response, None

    # ── 对话处理 ──

    def process_conversation(self, user_input):
        """处理完整的对话循环, 支持工具调用循环和AI继续操作循环"""
        self.shared_conversation_history.append({
            "role": "user",
            "content": user_input
        })
        liugin_prompts = self.get_liugin_usage_prompts()
        loop_count = 0
        current_input = user_input
        # 默认不限轮次（None）：靠模型给出最终回答 / 取消 / 显式上限退出。
        # 只有 --max-loops 显式给了正整数才封顶，且 <=0 视为不设上限。
        try:
            raw_max = getattr(self, 'max_loops', None)
            max_loops = int(raw_max) if raw_max else None
        except (TypeError, ValueError):
            max_loops = None
        if max_loops is not None and max_loops <= 0:
            max_loops = None
        # 旧版布尔 nudged 一旦置 True 整场对话再也不催（哪怕后面又跑了几十轮工具后又只说不做）。
        # 改为计数上限：最多催 3 次防死循环，同时允许长任务后段再次纠偏。
        nudge_count = 0
        headless_cont_count = 0   # headless 问句/未完计划收尾的兜底续跑次数（上限 3）
        _ensure_p = getattr(self, '_ensure_persistent_for_turn', None)
        pstate = _ensure_p(user_input) if callable(_ensure_p) else None
        complete_tool_turns = 0   # goal complete 后允许模型再做最多 2 轮工具/收尾输出

        # ── v10.0.0 A2：四级预算守卫接入（§6.2）────────────────────────────
        # 测试桩/非完整初始化路径无 budget_guard 时优雅降级为无预算模式
        bg = getattr(self, 'budget_guard', None)
        if bg is not None:
            bg.mark_session_start()
            bg.mark_task_start()
        finalize_msg_shown = False

        def _budget_finalize_break():
            """预算触发：停发模型请求，输出本地确定性收尾（§6.3）后结束循环。"""
            nonlocal finalize_msg_shown
            if bg is None or finalize_msg_shown:
                return False
            ev = bg.check_trigger()
            if ev is None:
                return False
            warn = bg.check_warn()
            if warn:
                self.event_log.emit("budget_warn", {
                    "level": warn.trigger_level, "used_sec": round(warn.used_sec, 1),
                    "budget_sec": warn.budget_sec})
            self.event_log.emit("budget_finalized", {
                "level": ev.trigger_level, "used_sec": round(ev.used_sec, 1),
                "budget_sec": ev.budget_sec})
            # 已完成项：本轮之前已回填的工具结果摘要；未完成项：当前批未完成调用
            completed = [f"第 {loop_count + 1} 轮: 模型回复已回填"]
            unfinished = []
            for tc in tool_calls_snapshot:
                unfinished.append({
                    "id": tc.get("id", ""),
                    "tool": tc.get("tool", tc.get("name", "")),
                    "state": "未开始/超时",
                    "reason": "budget",
                })
            msg = bg.build_finalize_message(completed, unfinished)
            self._output(f"{Fore.YELLOW}{msg}{Style.RESET_ALL}")
            self.shared_conversation_history.append({"role": "assistant", "content": msg})
            finalize_msg_shown = True
            return True
        tool_calls_snapshot = []  # 本轮 FC 调用快照，供收尾未完成项列出

        while max_loops is None or loop_count < max_loops:
            # TUI Esc 真取消：轮间检查取消事件（CLI 下 _tui_cancel 不存在，行为不变）
            if getattr(self, '_tui_cancel', None) is not None and self._tui_cancel.is_set():
                self._output("⚡ 已取消")
                break
            if pstate is not None and pstate.active and not pstate.completed:
                if pstate.budget_exceeded():
                    self._output(f"{Fore.YELLOW}[持续模式] 已达到预算硬顶"
                                 f"（{'时间' if pstate.stop_reason == 'budget_time' else 'Token'}），自动收尾退出。{Style.RESET_ALL}")
                    break
            # v10.0.0：会话/任务级预算检查（触发即收尾，不再发模型请求）
            if _budget_finalize_break():
                break
            if bg is not None:
                bg.mark_turn_start()
            response = self._generate_response_with_animation(current_input, liugin_prompts=liugin_prompts)
            # 模型调用失败（API 错误 / 协议错误 / 连接失败 / 取消）：不当普通回答继续解析，
            # 记入历史后立即结束本轮，run_headless 据此判 exit 1
            api_err = self._headless_error_text(response)
            if api_err:
                logger.error(f"模型返回错误: {api_err[:500]}")
                self._record(api_err)
                break
            if getattr(self, '_tui_cancel', None) is not None and self._tui_cancel.is_set():
                self._output("⚡ 已取消（本轮输出已丢弃）")
                break
            if pstate is not None and not pstate.completed:
                try:
                    eng = getattr(self, 'current_engine', None)
                    pstate.record_usage(
                        getattr(eng, 'last_prompt_tokens', None),
                        getattr(eng, 'last_completion_tokens', None),
                        getattr(eng, 'last_total_tokens', None),
                    )
                    pstate.save()
                except Exception as exc:
                    logger.warning(f"持续模式 token 记账失败: {exc}")
            processed_response = self.process_thinking_response(response)
            processed_response = self._process_code_blocks(processed_response)
            if pstate is not None and not pstate.completed and '<goal_complete>' in processed_response:
                # 非 FC / 无 FC 时模型用标记声明完成（下方统一校验预算并在无 FC 分支收尾）
                pstate.completed = True
                pstate.active = False
                pstate.stop_reason = "completed"
                pstate.last_summary = processed_response.replace('<goal_complete>', '').strip()
                pstate.save()
                processed_response = processed_response.replace('<goal_complete>', '').strip()

            # ── 纯 FC 模式：只看 function calling ──
            fc_handled = self._handle_fc_response(processed_response, user_input)
            # 更新快照供预算收尾列出未完成项
            tool_calls_snapshot = list(getattr(self, "_last_fc_tool_calls", []))
            if fc_handled:
                # FC 工具已执行，用结果继续循环
                if pstate is not None and pstate.pending_rest:
                    rest_fn = getattr(self, '_run_persistent_rest', None)
                    if callable(rest_fn):
                        rest_fn(pstate)
                if pstate is not None and pstate.completed:
                    complete_tool_turns += 1
                    if complete_tool_turns >= 3:
                        self._output(f"{Fore.GREEN}[持续模式] 目标已完成，结束自动续跑。{Style.RESET_ALL}")
                        break
                current_input = fc_handled
                loop_count += 1
                continue

            # 没有 FC 调用：模型直接回答（正文原样展示，不再解析 JSON 协议）
            text_content, json_data = self._parse_mixed_response(processed_response)

            # "只说不做"：满口计划却没真调工具 —— 催它用 FC 真正发起调用（封顶 3 次）
            if not json_data and nudge_count < 3 and self._should_nudge(processed_response):
                nudge_count += 1
                self._record(text_content or processed_response)
                self._output(f"{Fore.YELLOW}提示: 模型只描述了计划、没有实际调用工具，已催它执行一次{Style.RESET_ALL}")
                current_input = self._nudge_prompt()
                loop_count += 1
                continue

            # 非交互 headless：模型以提问收尾或留着「接下来要做」就停，不当成已完成退出（封顶 3 次）
            if (not json_data and getattr(self, 'headless', False)
                    and headless_cont_count < 3 and self._headless_unfinished(processed_response, user_input)):
                headless_cont_count += 1
                self._record(text_content or processed_response)
                self._output(f"{Fore.YELLOW}提示: 非交互模式任务未交付即停顿，已要求按合理假设继续执行{Style.RESET_ALL}")
                current_input = self._headless_continue_prompt()
                loop_count += 1
                continue

            signal = self._dispatch_round(text_content, json_data, processed_response, fallback=False)

            # 持续模式接管收尾：未声明完成且预算未耗尽时不交棒给用户，继续推进（Codex Persistent 核心行为）
            if pstate is not None and signal in ('break', 'loop_break'):
                if pstate.completed:
                    self._output(f"{Fore.GREEN}[持续模式] 目标已完成并验证收尾。{Style.RESET_ALL}")
                    break
                if pstate.budget_exceeded():
                    self._output(
                        f"{Fore.YELLOW}[持续模式] 已达到预算硬顶"
                        f"（{'时间' if pstate.stop_reason == 'budget_time' else 'Token'}），自动停止并保留当前进度。{Style.RESET_ALL}"
                    )
                    break
                if pstate.paused:
                    self._output(f"{Fore.YELLOW}[持续模式] 已暂停自动续跑，等待你的输入/决策（回复消息即可继续，/persistent off 关闭）。{Style.RESET_ALL}")
                    break
                cancel_ev = getattr(self, '_tui_cancel', None)
                cont_ok_fn = getattr(self, '_persistent_should_continue', None)
                if (pstate.is_running() and (cancel_ev is None or not cancel_ev.is_set())
                        and (cont_ok_fn(text_content or processed_response) if callable(cont_ok_fn) else True)):
                    from .persistent_mode import continuation_prompt, format_duration
                    cont = continuation_prompt(pstate)
                    self.shared_conversation_history.append({"role": "user", "content": cont})
                    self._set_shared_conversation_history()
                    self._output(
                        f"{Fore.CYAN}[持续模式] 尚未声明完成，自动继续推进"
                        f"（剩余预算约 {format_duration(pstate.remaining_seconds())}，/persistent off 可关闭）{Style.RESET_ALL}"
                    )
                    current_input = cont
                    loop_count += 1
                    continue

            # 信号：'pass'=不计数继续（action:continue）；'loop'=计数继续（think_more 等）；
            #       'loop_break'=计数后结束（降级支特有）；'break'=结束
            if signal == 'pass':
                continue
            if signal == 'loop':
                loop_count += 1
                continue
            if signal == 'loop_break':
                loop_count += 1
                break
            break
        else:
            # 仅在显式 --max-loops 触顶时走到这里
            logger.warning(f"对话达到最大工具循环次数 ({max_loops})，已停止自动处理")
            self._output(f"AI 已达到最大循环次数 ({max_loops})，已停止自动处理")
            self.shared_conversation_history.append({
                "role": "assistant",
                "content": f"已达到最大处理次数 ({max_loops})，已自动停止。如需继续处理，请重新输入。"
            })

        # ── 任务完成通知 ──
        task_summary = self._extract_task_summary(user_input)
        notify_task_complete(task_summary)

        # ── 自动保存聊天记录 ──
        if hasattr(self, 'memory_manager') and self.memory_manager:
            try:
                self.memory_manager.auto_save_chat(
                    self.shared_conversation_history,
                    label=user_input[:30]
                )
            except Exception:
                pass

            # ── 自动压缩上下文（token 感知优先，消息数兜底）──
            try:
                if hasattr(self, 'memory_manager') and self.memory_manager:
                    engine = self.current_engine
                    prompt_tokens = getattr(engine, 'last_prompt_tokens', None) if engine else None
                    # 统一 API：所有引擎必须返回 max_input_tokens（最大输入 token 数）
                    ctx = None
                    if engine:
                        try:
                            ctx = engine.max_input_tokens
                        except Exception:
                            ctx = None
                    ratio = get_system_config('compress_ratio', 0.9)
                    self.memory_manager.set_compress_ratio(ratio)
                    if self.memory_manager.should_compress(
                        self.shared_conversation_history, prompt_tokens, ctx, ratio
                    ):
                        before = len(self.shared_conversation_history)
                        self.shared_conversation_history = self.memory_manager.compress_context(
                            self.shared_conversation_history,
                            engine=engine
                        )
                        # 压缩后旧用量已失效，清零避免下一轮重复判定
                        if engine is not None:
                            try:
                                engine.last_prompt_tokens = 0
                            except AttributeError:
                                pass
                        token_info = f"，token {prompt_tokens}/{ctx}" if (prompt_tokens and ctx) else ""
                        self._output(
                            f"{Fore.CYAN}🗜 上下文已自动压缩 (原 {before} 条 → {len(self.shared_conversation_history)} 条{token_info}，阈值 {ratio}){Style.RESET_ALL}"
                        )
            except Exception as e:
                logger.warning(f"自动压缩上下文失败: {e}")

    # ── 对话轮次分派（自 process_conversation 拆出，行为与原实现逐行等价）──

    def _record(self, content, is_continue=False):
        """记入助手消息并显示"""
        self.shared_conversation_history.append({
            "role": "assistant",
            "content": content
        })
        self._display_response(content, is_continue=is_continue)
        self._maybe_warn_truncated()

    def _maybe_warn_truncated(self):
        """回答被 max_tokens 截断时提示一句。

        单独一行、不进历史：正文进历史后模型下一轮会当成自己说过的话，
        提示语混进去会污染上下文。
        """
        try:
            eng = getattr(self, "current_engine", None)
            if eng is None:
                return
            notice = eng.consume_truncation_notice()
        except Exception:
            return
        if notice:
            emit(self, f"{Fore.YELLOW}! {notice}{Style.RESET_ALL}")

    def _record_only(self, content):
        """只记入助手消息（原文部分分支不立即显示）"""
        self.shared_conversation_history.append({
            "role": "assistant",
            "content": content
        })

    def _dispatch_round(self, text_content, json_data, processed_response, fallback):
        """单轮响应分派，返回 'break' | 'loop' | 'loop_break' | 'pass'"""
        if not json_data:
            display_content = text_content if text_content else processed_response
            self._record(display_content)
            return 'break'
        if text_content:
            text_content = self._process_code_blocks(text_content)
            self._record(text_content)
        if isinstance(json_data, dict):
            if fallback:
                return self._dispatch_dict_fallback(json_data, text_content, processed_response)
            return self._dispatch_dict_primary(json_data, text_content, processed_response)
        if isinstance(json_data, list):
            signal = self._dispatch_list(json_data, text_content, processed_response)
            # 降级支原文 loop_count += 1 后仍落全局 break
            return 'loop_break' if (fallback and signal == 'loop') else signal
        # 非 dict/list 的怪类型：正常支原文走完 if 链后落回 while 不计数继续；
        # 降级支落 handler 末尾全局 break
        return 'break' if fallback else 'pass'

    def _dispatch_dict_primary(self, response_data, text_content, processed_response):
        """dict 分派（正常支）"""
        if response_data.get('action') == 'use_tool':
            self._execute_single_tool(response_data)
            return 'break'
        if (response_data.get('continue') is True or
                response_data.get('need_continue') is True or
                response_data.get('think_more') is True):
            continue_message = response_data.get('message', '')
            if continue_message:
                self._record(continue_message, is_continue=True)
            return 'loop'
        if response_data.get('message'):
            message = response_data.get('message')
            if text_content:
                self._record(self._process_code_blocks(text_content))
            self._record(message)
            return 'break'
        if text_content:
            self._record(self._process_code_blocks(text_content))
        else:
            self._record_only(processed_response)
        self._display_response(processed_response)
        return 'break'

    def _dispatch_dict_fallback(self, response_data, text_content, processed_response):
        """dict 分派（JSONDecodeError 降级支：仅 action:continue 真正继续）"""
        if response_data.get('action') == 'continue':
            continue_content = response_data.get('content', '')
            if continue_content:
                self._record(continue_content)
            return 'pass'
        if response_data.get('action') == 'use_tool':
            self._output(f"{Fore.YELLOW}提示: 模型输出了 JSON 指令但没有走 function calling，"
                         f"未执行。{Style.RESET_ALL}")
            self._record_only(processed_response)
            self._display_response(processed_response)
            return 'loop_break'
        if (response_data.get('continue') is True or
                response_data.get('need_continue') is True or
                response_data.get('think_more') is True):
            continue_message = response_data.get('message', '')
            if continue_message:
                self._record(continue_message, is_continue=True)
            return 'loop_break'
        message = response_data.get('message', '')
        if message:
            self._record(message)
            return 'loop_break'
        if text_content:
            self._record_only(text_content)
        self._display_response(text_content or processed_response)
        return 'break'

    def _dispatch_list(self, json_data, text_content, processed_response):
        """list 分派。纯 FC 模式下不再批量执行 use_tool 列表。"""
        tool_calls = [item for item in json_data if isinstance(item, dict) and item.get('action') == 'use_tool']
        if tool_calls:
            self._output(f"{Fore.YELLOW}提示: 模型输出了 {len(tool_calls)} 条 JSON 指令但没有走 "
                         f"function calling，未执行。{Style.RESET_ALL}")
            self._record_only(processed_response)
            self._display_response(processed_response)
            return 'break'
        continue_items = [item for item in json_data if isinstance(item, dict) and
                          (item.get('continue') is True or
                           item.get('need_continue') is True or
                           item.get('think_more') is True)]
        if continue_items:
            continue_message = continue_items[0].get('message', '')
            if continue_message:
                self._record(continue_message, is_continue=True)
            return 'loop'
        if text_content:
            self._record_only(text_content)
        self._display_response(text_content or processed_response)
        return 'break'


    def _extract_task_summary(self, user_input: str) -> str:
        """提取任务摘要用于通知显示"""
        # 取用户输入的前 80 字符作为摘要
        summary = user_input.strip().replace('\n', ' ')
        if len(summary) > 80:
            summary = summary[:77] + "..."
        return summary

    def _handle_fc_response(self, response: str, original_input: str) -> Optional[str]:
        """
        处理 Function Calling 响应
        如果响应是 FC 格式，执行工具并返回结果（供下一轮循环使用）
        如果不是 FC 响应，返回 None
        """
        if not response or '_fc' not in response:
            return None

        # ── v10.0.0 A1：并发执行器惰性构建 ────────────────────────────────
        if getattr(self, '_runner', None) is None:
            from .orchestration import ConcurrentToolRunner
            event_log = getattr(self, 'event_log', None)
            deadline_fn = getattr(self, '_budget_deadline_fn', None) or (lambda: float('inf'))
            self._runner = ConcurrentToolRunner(self, deadline_fn, event_log or __import__('lix_core.orchestration.event_log', fromlist=['EventLog']).EventLog())

        def _batch_cancel_token():
            from .orchestration import BatchCancelToken
            cancel_ev = getattr(self, '_tui_cancel', None)
            return BatchCancelToken(cancel_ev)

        try:
            data = self._loads_json(response)
            if not data.get("_fc"):
                return None

            tool_calls = data.get("tool_calls", [])
            if not tool_calls:
                return None
            # v10.0.0：记录本轮 FC 调用快照，供预算收尾列出未完成项
            self._last_fc_tool_calls = tool_calls

            # 记录 assistant 的 FC 消息到历史。
            # content 不能一律写 None：模型常常先讲一句「我先把目录改成 X」再发
            # tool_calls，丢掉这句它下一轮就忘了自己说过什么，容易自相矛盾或重复解释。
            raw_msg = data.get("raw_message") or {}
            preamble = raw_msg.get("content") or data.get("content") or ""
            fc_history_entry = {
                "role": "assistant",
                "content": preamble or None,
                "tool_calls": [{
                    "id": tc.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": tc.get("name", ""),
                        "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False)
                    }
                } for tc in tool_calls]
            }
            self.shared_conversation_history.append(fc_history_entry)

            # ── v10.0.0 A1：并发执行器（§5.3 三阶段）──────────────────────
            #   pre-flight 串行安全审查 → read 组并发 / write+exec 组串行 → 按下标回填
            from .multimodal import begin_tool_turn, take_pending_media, shrink_history_media
            from .safety import tier_of
            from .orchestration import ToolCallSpec
            resolved = self._resolve_media_caps()
            proto = resolved.protocol
            begin_tool_turn(resolved.caps, proto, resolved.sources)
            specs = []
            for idx, tc in enumerate(tool_calls):
                tool_name = tc.get("tool", tc.get("name", ""))
                arguments = tc.get("arguments")
                if not isinstance(arguments, dict):
                    # 少数模型把 arguments 塞成 JSON 字符串，这里解析一次
                    try:
                        arguments = json.loads(arguments) if isinstance(arguments, str) and arguments.strip() else {}
                    except (json.JSONDecodeError, TypeError):
                        arguments = {}
                specs.append(ToolCallSpec(
                    index=idx, call_id=tc.get("id", ""),
                    tool_name=tool_name, arguments=arguments,
                    tier=tier_of(tool_name, arguments)))

            results = []
            batch = self._runner.execute_batch(specs, cancel_token=_batch_cancel_token())
            for spec in specs:
                tc = tool_calls[spec.index]
                call_id = spec.call_id
                outcome = batch.outcomes[spec.index]

                preview = json.dumps(spec.arguments, ensure_ascii=False)
                # TUI 走 Rich 标记（[green]…[/]），CLI 直接 ANSI —— 非 TTY 下 colorama
                # 会自动剥掉 ANSI，管道/评测日志里不会残留 [green] 这种字面量
                if getattr(self, "tui_output_callback", None):
                    self._output(f"[green]  FC 调用: {spec.tool_name}({preview[:60]})[/]")
                else:
                    self._output(f"{Fore.GREEN}  FC 调用: {spec.tool_name}({preview[:60]}){Style.RESET_ALL}")

                # 通过插件管理器执行（结构化参数直通，不做字符串拼接）
                _emit_evt = getattr(self, "_emit_tool_event", None)
                if callable(_emit_evt):
                    _emit_evt(spec.tool_name, preview, "calling")
                if callable(_emit_evt):
                    _emit_evt(spec.tool_name, preview,
                              "error" if not outcome.ok else "success",
                              outcome.result_text)
                if not outcome.ok:
                    logger.warning(f"工具 {spec.tool_name} 返回错误: {str(outcome.result_text)[:300]}")

                text_result = outcome.result_text if outcome.result_text else "执行完成"
                # 勾选了对应能力时，read 的媒体内容以多模态 part 回传给模型；
                # 循环回显仍只带文本摘要，避免 base64 重复进入下一轮 user 输入。
                tool_content = ([{"type": "text", "text": text_result}] + outcome.media_parts
                                if outcome.media_parts else text_result)
                tool_result_msg = {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": tool_content
                }
                self.shared_conversation_history.append(tool_result_msg)

                results.append(f"[{spec.tool_name}]: {text_result}")

            # 旧媒体只保留最近 2 条，其余就地降为文本占位，避免每轮重发全历史时
            # 反复携带同一份 base64 撑爆上下文。
            shrink_history_media(self.shared_conversation_history, keep_recent=2)

            # 返回工具结果，供下一轮 AI 处理。
            # 前缀与 model_conn.TOOL_RESULT_PREFIX 共用同一份字面量：拼装端
            # 靠它识别「这条输入只是 tool 消息的回显」，不再重复投递成 user。
            from .model_conn import TOOL_RESULT_PREFIX
            return f"{TOOL_RESULT_PREFIX}:\n" + "\n".join(results)

        except (ValueError, KeyError, TypeError) as e:
            # 不再静默吞掉：模型吐出的 _fc JSON 坏了要留痕，否则整轮会被当成普通文本
            logger.warning(f"解析 FC 响应失败，按普通文本处理: {e}")
            return None

    def _resolve_media_caps(self):
        """v10.0.0 A3：统一走三段式协商（env 强制覆盖 > 模型声明 > 协议降级）。"""
        from .orchestration import resolve_media_caps
        engine = getattr(self, "current_engine", None)
        fields = (("image", "image_input"), ("audio", "audio_input"), ("video", "video_input"))
        try:
            from . import model_registry
            entry = dict(model_registry.get_model() or {})
        except Exception as e:
            logger.warning(f"读取模型多模态能力失败: {e}")
            entry = {}
        # 兼容直接挂在 engine 上的声明（9.x 自定义引擎），不覆盖注册表条目
        for _, field in fields:
            if field not in entry and hasattr(engine, field):
                entry[field] = bool(getattr(engine, field))
        return resolve_media_caps(entry, self._current_media_protocol())

    def _current_media_caps(self):
        """返回当前 image/audio/video 输入能力开关（A3 协商结果）。"""
        return self._resolve_media_caps().caps

    def _current_media_protocol(self) -> str:
        """读取当前模型的线缆协议，用于按模型格式构造多模态回传 part。"""
        from .protocols import normalize_protocol
        engine = getattr(self, "current_engine", None)
        proto = getattr(engine, "protocol", None)
        if not proto:
            try:
                from . import model_registry
                entry = model_registry.get_model()
                proto = (entry or {}).get("protocol")
            except Exception as e:
                logger.warning(f"读取模型协议失败: {e}")
        return normalize_protocol(proto)

    @staticmethod
    def _is_tool_error(text) -> bool:
        """工具回执是否是错误（用于事件推送与日志）。"""
        s = str(text or "").lstrip()
        if not s:
            return False
        for prefix in ("操作被拒绝", "未找到工具", "工具执行错误", "参数解析失败"):
            if s.startswith(prefix):
                return True
        if s.startswith("工具 ") and "需要结构化参数(dict)" in s[:200]:
            return True
        if s.startswith("[") and "]" in s:
            name = s[1:s.index("]")]
            if name in ("缺少参数", "参数无效", "不支持的操作", "未找到", "文件不存在",
                        "权限不足", "执行失败", "超时", "解码错误", "内部错误",
                        "未实现") or name.startswith("未知("):
                return True
        return False

    def _execute_tool_by_name(self, tool_name: str, arguments=None,
                              safety_prechecked: bool = False) -> str:
        """根据名称执行工具（FC 调用路径）

        参数是结构化 dict，原样透传给 Skill 的 execute(**kwargs)。
        不再有「dict → 字符串 → 解析」的环节。

        插件 handler 可能返回 ToolResult / dict / str，
        这里统一归一成 str，保证调用方能安全做切片与拼接。

        safety_prechecked（v10.0.0 编排层专用）：为 True 时跳过内部安全审查，
        调用方（ConcurrentToolRunner）已在 pre-flight 阶段串行做过审查。
        默认 False，行为与 9.x 完全一致，所有既有调用方零改动。
        """
        from .tool_result import normalize_tool_text

        # 持续模式控制工具（纯内部状态操作，不触碰文件/命令权限；极简模式叠加持续模式时也可用）
        if tool_name == 'goal':
            from .persistent_mode import build_goal_tool_result
            get_p = getattr(self, '_get_persistent', None)
            if not callable(get_p):
                return "当前环境不支持 goal 控制工具。"
            pstate = get_p()
            if not pstate.active:
                return "当前未开启持续模式（可用 /persistent 或 /goal 开启）。"
            if isinstance(arguments, str):
                raw = arguments.strip()
                if raw:
                    try:
                        arguments = json.loads(raw)
                    except json.JSONDecodeError:
                        return "goal 工具参数必须是 JSON 对象，例如 {\"action\": \"status\"}"
            return build_goal_tool_result(pstate, arguments if isinstance(arguments, dict) else {})

        try:
            from .minimal_tools import is_minimal_enabled, allowed_tool_names, minimal_tool_block_message
            if is_minimal_enabled() and tool_name not in allowed_tool_names():
                return minimal_tool_block_message(tool_name)
        except ImportError:
            pass

        # 防御：旧调用方可能仍传 JSON 字符串，解析成 dict；非 JSON 字符串直接拒绝
        if isinstance(arguments, str):
            raw = arguments.strip()
            if not raw:
                arguments = {}
            elif raw.startswith('{'):
                try:
                    arguments = json.loads(raw)
                except json.JSONDecodeError:
                    return (f"参数解析失败（不是合法 JSON）: {raw[:120]!r}\n"
                            f"{self._schema_hint(tool_name)}")
            else:
                return (f"工具 {tool_name} 需要结构化参数(dict)，收到字符串: {raw[:120]!r}\n"
                        f"{self._schema_hint(tool_name)}")

        args_dict = dict(arguments) if isinstance(arguments, dict) else {}

        # 1. 先查工具：工具不存在就没必要进安全审查
        tool = self.liugin_manager.get_tool_by_name(tool_name)
        if not tool and tool_name != 'memory':
            return f"未找到工具: {tool_name}"

        # 2. 参数预校验（必须早于安全审查）
        #    旧顺序是先 safety.check 再校验：缺 content 时安全层可能先拒，
        #    模型拿到的是"操作被拒绝"，把格式问题伪装成权限问题，
        #    schema 回执永远走不到，模型只能转去反问用户。
        mgr = getattr(self, 'liugin_manager', None)
        if tool and mgr is not None and hasattr(mgr, 'validate_args'):
            invalid = mgr.validate_args(tool_name, args_dict)
            if invalid:
                return invalid

        # 3. 安全审查（确定性规则，0 次模型请求；直接传 dict，不再拍平 JSON）
        #    编排层并发执行器已在 pre-flight 串行审查过（safety_prechecked=True），
        #    此处跳过以避免重复确认；默认路径照常审查，行为与 9.x 一致。
        if not safety_prechecked:
            safety = get_safety()
            allowed, msg = safety.check(tool_name, args_dict)
            if not allowed:
                return f"操作被拒绝: {msg}"

        # 4. 执行（插件与内置工具统一走 Skill handler）
        if tool and 'handler' in tool:
            # 走统一 execute：参数类错误会自动补上 schema，模型下一轮能自己改对
            return normalize_tool_text(self.liugin_manager.execute(tool_name, args_dict),
                                       default="执行完成")

        # memory 内置工具
        if tool_name == 'memory' and hasattr(self, 'memory_manager'):
            return normalize_tool_text(self.memory_manager.handle_tool(args_dict), default="执行完成")

        return f"未找到工具: {tool_name}"

    def _schema_hint(self, tool_name: str) -> str:
        """取工具入参 schema 的可读提示，附在参数类错误后面供模型自纠。"""
        mgr = getattr(self, 'liugin_manager', None)
        if mgr is not None and hasattr(mgr, 'schema_hint'):
            try:
                return mgr.schema_hint(tool_name)
            except Exception:
                return ""
        return ""

    def _build_fc_tools(self, current_input):
        """构建本轮下发给引擎的 FC 工具列表（全量，不裁剪），让引擎自行决定调不调。

        引擎不支持 FC（探测缓存未通过）时返回 None —— 引擎自动降级为纯 JSON 模式。
        仅对带 `_fc_supported()` 的引擎下发 tools（Manual 等不支持的引擎不传 tools，
        避免关键字参数错误）。
        """
        engine = self.current_engine
        if not engine or not hasattr(engine, '_fc_supported'):
            return None
        try:
            if not engine._fc_supported():
                return None
        except Exception:
            return None
        # 工具结果续轮也下发 FC 工具：让模型在续轮里继续用结构化 function calling
        # 调用工具，避免把工具调用写成散文 JSON（长文本后格式错乱会浪费 token）。
        # 仅对带 _fc_supported() 的引擎下发 tools（Manual 等不支持的引擎不传 tools）。
        # 全量下发，不做任何关键词裁剪。
        # 裁剪曾按用户输入命中关键词决定本轮发哪些工具，代价是：没命中词表的表述
        # （"帮我查查新闻"、"今天天气怎么样"）会把搜索/网络类工具全部裁掉，
        # 模型看不到工具就只能回文字或反问 —— 表现成"有时候调用工具不识别"。
        # harness 的职责是让模型随时有手可用，要不要调由模型自己判断。
        try:
            from .fc_tools import mcp_to_openai_tools
            all_tools = mcp_to_openai_tools(self.liugin_manager)
            p_act_fn = getattr(self, '_persistent_active', None)
            if callable(p_act_fn) and p_act_fn():
                from .persistent_mode import GOAL_TOOL_SCHEMA, GOAL_TOOL_NAME
                if not any((t.get("function") or {}).get("name") == GOAL_TOOL_NAME for t in all_tools):
                    all_tools = list(all_tools) + [GOAL_TOOL_SCHEMA]
            if not all_tools:
                return None
            return all_tools
        except Exception:
            return None

    def _call_engine_with_tools(self, current_input, system_prompt, fc_tools):
        """调用当前引擎；fc_tools 非空时下发 FC 工具定义（tool_choice=auto，模型自选）。"""
        if fc_tools:
            return self.current_engine.generate_response(
                current_input, system_prompt=system_prompt, tools=fc_tools)
        return self.current_engine.generate_response(
            current_input, system_prompt=system_prompt)

    def _generate_response_with_animation(self, current_input, liugin_prompts=None):
        """生成AI响应并显示等待动画 — 支持 ESC 跨平台取消"""
        # TUI 模式：等待指示由 TUI 的 #stage-line 负责（见 tui._tui_stage）。
        # 这里必须在「每次请求」前后通知，而不是只在用户回车时——FC 工具执行完会
        # 经 process_conversation 的 while 循环再发一次请求，全部都要有指示。
        if self.tui_output_callback:
            self._stream_echoed = False   # 新一轮：正文还没上屏
            system_prompt = self._build_system_prompt(liugin_prompts)
            if not self.current_engine:
                return "错误: 当前没有可用的模型，请用 /model add 添加模型（OpenAI 兼容格式）"
            # 混合模式：下发 FC 工具定义，tool_choice=auto —— 模型可自行选择
            # 用 FC 结构化调用，或回退到纯 JSON action（两种都会被正确处理）。
            fc_tools = self._build_fc_tools(current_input)
            stage = getattr(self, "tui_stage_callback", None)
            if stage:
                stage("等待模型响应")
            try:
                return self._call_engine_with_tools(current_input, system_prompt, fc_tools)
            finally:
                if stage:
                    stage(None)

        # CLI 模式：去掉流式显示与逐帧加载动画，改为「一次性等待 + 完整输出」。
        # 仍用线程跑生成以支持 ESC 取消，但不再喷任何中间动画/情话帧。
        esc_pressed = threading.Event()
        response_ready = threading.Event()
        response_result = [None]  # 用列表存储，方便线程内修改

        # 是否真实交互终端：非 TTY（管道 / 日志镜像 / 聊天前端捕获 stdout）时
        # 不打印任何等待提示，避免污染捕获流。
        is_tty = sys.stdout.isatty()
        if is_tty:
            # 仅一行静态提示，非动画
            print(f"{Fore.MAGENTA}💭 思考中… (按 ESC 取消){Style.RESET_ALL}", end="", flush=True)

        # ── 跨平台 ESC 检测 ──
        def check_for_esc():
            """跨平台 ESC 键检测"""
            import platform
            while not response_ready.is_set() and not esc_pressed.is_set():
                if platform.system() == 'Windows':
                    try:
                        import msvcrt
                        if msvcrt.kbhit():
                            key = msvcrt.getch()
                            if ord(key) == 27:  # ESC
                                esc_pressed.set()
                                break
                        time.sleep(0.05)
                    except ImportError:
                        break
                else:
                    # Linux / macOS — 用 select 做非阻塞读取
                    import select
                    try:
                        import sys as _sys
                        import tty, termios
                        fd = _sys.stdin.fileno()
                        old_settings = termios.tcgetattr(fd)
                        try:
                            tty.setcbreak(fd)  # cbreak 模式：无需回车即可读取
                            if select.select([_sys.stdin], [], [], 0.05)[0]:
                                ch = _sys.stdin.read(1)
                                if ord(ch) == 27:  # ESC
                                    esc_pressed.set()
                                    break
                        finally:
                            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
                    except Exception:
                        # 降级：无法检测 ESC，只能等 AI 完成
                        break

        # ── AI 响应线程 ──
        def generate_in_thread():
            try:
                system_prompt = self._build_system_prompt(liugin_prompts)
                if not self.current_engine:
                    response_result[0] = "错误: 当前没有可用的模型，请用 /model add 添加模型（OpenAI 兼容格式）"
                else:
                    # 混合模式：下发 FC 工具（tool_choice=auto），模型自选 FC 或纯 JSON
                    fc_tools = self._build_fc_tools(current_input)
                    response_result[0] = self._call_engine_with_tools(current_input, system_prompt, fc_tools)
            except Exception as e:
                logger.exception(f"AI 响应生成失败: {e}")
                response_result[0] = f"AI 响应生成失败: {e}"
            finally:
                response_ready.set()

        # 启动线程（生成 + ESC 检测）
        threads = []
        for target in (check_for_esc, generate_in_thread):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            threads.append(t)

        try:
            # 主线程等待：ESC 或 响应完成
            while not response_ready.is_set() and not esc_pressed.is_set():
                time.sleep(0.1)

            # ESC 被按下 → 取消
            if esc_pressed.is_set():
                if is_tty:
                    print("\r" + " " * 80 + "\r", end="", flush=True)
                print(f"\n{Fore.YELLOW}⚡ AI 请求已取消 (ESC){Style.RESET_ALL}")
                logger.warning("AI 请求已取消 (ESC)")
                return "[AI请求已取消]"

            # 响应正常返回：清除等待行，不做逐字流式打印。
            # 完整结果由 process_conversation 统一经 _display_response 透出（含展示层截断）。
            response = response_result[0]
            if is_tty:
                print("\r" + " " * 80 + "\r", end="", flush=True)

            # 注意：这里不再自行 append 到 shared_conversation_history。
            # 旧实现无条件把「原始响应」写进历史，而 FC 响应是
            # {"_fc": true, "tool_calls": [...], "raw_message": {...}} 这段 JSON，
            # 于是同一轮出现两条 assistant（一条原始 JSON + 一条 _handle_fc_response 里的
            # 规范化 tool_calls），历史翻倍、token 近翻倍，还让模型学会「输出 JSON 假装执行」。
            # 历史写入统一由 _record / _record_only / _handle_fc_response 负责，一轮一次。
            return response

        finally:
            for t in threads:
                t.join(timeout=1)

    # ── Plan 模式（只读规划 → 审批 → 执行）──

    def _sync_current_plan(self):
        """Plan 模式下，把对话历史中最后一条 assistant 内容记为当前计划。"""
        if not getattr(self, 'plan_mode', False):
            return
        for msg in reversed(self.shared_conversation_history):
            if isinstance(msg, dict) and msg.get("role") == "assistant" and msg.get("content"):
                self.current_plan = msg["content"]
                break

    def handle_plan_command(self, args):
        """处理 /plan 命令。进入 PLAN 模式（只读规划）。

        /plan            进入模式，等待描述任务
        /plan <任务>     进入模式并立即只读调研、生成实施计划
        /plan off|exit   退出模式（计划不执行）
        """
        args = (args or "").strip()
        if args in ('off', 'exit', '退出', 'cancel'):
            self.plan_mode = False
            emit(self, f"{Fore.YELLOW}已退出 PLAN 模式（计划未执行）{Style.RESET_ALL}")
            return

        self.plan_mode = True
        try:
            from .notify_sound import play
            play("notify")   # 待你确认/批准 → 气泡音
        except Exception:
            pass
        if args:
            emit(self, f"{Fore.CYAN}已进入 PLAN 模式，正在只读调研并生成实施计划...{Style.RESET_ALL}")
            self.process_conversation(args)
            self._autosave_session()
            self._sync_current_plan()
        else:
            emit(self, f"{Fore.CYAN}已进入 PLAN 模式。{Style.RESET_ALL}")
            emit(self, f"  描述你的任务，AI 将只做只读调研并给出实施计划；"
                  f"完成后用 {Fore.WHITE}/build{Style.RESET_ALL} 批准执行，或 "
                  f"{Fore.WHITE}/plan off{Style.RESET_ALL} 取消。{Style.RESET_ALL}")

    def handle_agent_command(self, arg: str):
        """@<agent名> <任务> 委派给指定 agent 独立执行。"""
        mgr = getattr(self, 'agent_manager', None)
        if mgr is None:
            emit(self, f"{Fore.RED}Agents 管理器未初始化{Style.RESET_ALL}")
            return
        if not arg:
            names = mgr.names()
            if names:
                emit(self, f"{Fore.CYAN}可用 Agents: {', '.join(names)}{Style.RESET_ALL}")
            else:
                emit(self, f"{Fore.YELLOW}暂无 agent 定义（在 agents/ 目录放置 *.md）{Style.RESET_ALL}")
            return
        parts = arg.split(maxsplit=1)
        name = parts[0]
        task = parts[1] if len(parts) > 1 else ""
        agent = mgr.get(name)
        if not agent:
            emit(self, f"{Fore.RED}未找到 agent: {name}{Style.RESET_ALL}")
            return
        emit(self, f"{Fore.CYAN}委派给 agent「{agent.name}」: {task}{Style.RESET_ALL}")
        try:
            result = mgr.dispatch(name, task, self._agent_runner)
        except Exception as e:
            emit(self, f"{Fore.RED}agent 执行失败: {e}{Style.RESET_ALL}")
            return
        emit(self, f"{Fore.GREEN}{result}{Style.RESET_ALL}")

    def _agent_runner(self, system_prompt, task, tools, model):
        """agent 执行器：用当前引擎跑一轮独立上下文（不污染主会话）。"""
        engine = getattr(self, 'current_engine', None) or getattr(self, 'engine', None)
        if engine is None:
            return "错误：当前无可用的 AI 引擎"
        prompt = task
        if system_prompt:
            prompt = f"{system_prompt}\n\n---\n用户任务：\n{task}"
        return engine.generate_response(prompt, system_prompt=system_prompt)

    def handle_build_command(self):
        """处理 /build 命令。从 PLAN 模式进入执行（用已批准计划驱动）。"""
        plan = getattr(self, 'current_plan', '') or ""
        if not getattr(self, 'plan_mode', False) and not plan.strip():
            emit(self, f"{Fore.YELLOW}当前不在 PLAN 模式，且无已生成的计划{Style.RESET_ALL}")
            return

        self.plan_mode = False
        if not plan.strip():
            emit(self, f"{Fore.YELLOW}尚未生成实施计划，先 /plan 描述任务让 AI 调研{Style.RESET_ALL}")
            return

        emit(self, f"{Fore.GREEN}已批准计划，开始执行...{Style.RESET_ALL}")
        try:
            from .notify_sound import play
            play("special")   # 特殊节点：开工
        except Exception:
            pass
        instruction = ("【已批准的实施计划，请现在严格按照以下步骤执行，利用可用工具完成每一步；"
                       "遇到与计划不符的情况先说明再继续】\n\n" + plan)
        self.process_conversation(instruction)
        self._autosave_session()

    # ── CLI 主循环 ──

    def run_tui(self):
        """运行 TUI 模式（默认入口，opencode 式；textual 不可用时回退 rich 面板）"""
        # 非交互静默初始化 diff 模式（TUI 启动不弹问题；用 /diff 可改）
        self._ask_diff_popup_mode(interactive=False)
        if TEXTUAL_AVAILABLE:
            from .tui import LixTUI
            app = LixTUI(self)
            app.run()
            return
        # 回退 rich 面板 TUI（textual 不可用时）
        try:
            from .rich_tui import RichTUI
            from lix_core.constants import VERSION as _V
            tui = RichTUI(self)
            tui.version = _V
            tui.set_status(
                engine=getattr(self.current_engine, 'name', '') if self.current_engine else '',
                model=getattr(self.current_engine, 'model', '') if self.current_engine else '',
                mode='TUI',
            )
            self.tui_output_callback = tui.push
            tui.run()
            self.tui_output_callback = None
        except ImportError:
            print(f"{Fore.RED}TUI 不可用: 请安装 textual (pip install textual){Style.RESET_ALL}")

    def run(self):
        """运行 CLI"""
        import uuid
        self.user_id = str(uuid.getnode())
        current_engine_name = getattr(self.current_engine, 'name', '未设置') if self.current_engine else '未设置'
        model_name = getattr(self.current_engine, 'model', '') if self.current_engine else ''
        engine_desc = f"{current_engine_name} ({model_name})" if model_name else current_engine_name

        print(f"{Fore.GREEN}Lix CLI v{VERSION} 已启动!{Style.RESET_ALL} "
              f"{Fore.WHITE}引擎: {engine_desc}{Style.RESET_ALL}")

        # 一行速览，完整命令清单收进 /help
        print(f"{Fore.CYAN}/help 全部命令 · /quit 退出 · /tui 图形界面 · "
              f"/model 换模型 · /resume 恢复会话 · /plan 规划模式 · @文件路径 读文件给 AI{Style.RESET_ALL}")

        # 历史会话提示（opencode 式 /resume）
        try:
            sessions = self.session_manager.list_sessions()
            if sessions:
                latest = sessions[0]
                print(f"{Fore.YELLOW}有 {len(sessions)} 个历史会话，/resume 可恢复"
                      f"（最近: {latest.id} · {latest.title}）{Style.RESET_ALL}")
        except Exception:
            pass

        extras = []
        loaded_engines = list(self.engines.keys())
        if len(loaded_engines) > 1:
            extras.append(f"可切换引擎: {', '.join(loaded_engines)}")
        # 进程保护：只在有未生效项时才提示，全绿就闭嘴
        if getattr(self, 'protection_results', None):
            r = self.protection_results
            failed = [n for k, n in (('single_instance', '单实例'), ('priority', '优先级'),
                                     ('ppl_protection', 'PPL保护'), ('watchdog', '看门狗'))
                      if not r.get(k)]
            if failed:
                extras.append(f"进程保护未生效: {', '.join(failed)}")
        if extras:
            print(f"{Fore.BLACK}{Style.BRIGHT}{' · '.join(extras)}{Style.RESET_ALL}")

        print(f"{Fore.BLACK}{Style.BRIGHT}用户ID: {self.user_id}{Style.RESET_ALL}")

        # 恢复 diff 显示模式（首次运行才询问）
        self._ask_diff_popup_mode()

        self._run_cli_loop()

    def _get_code_editor_plugin(self):
        """拿到 code_editor 插件实例（找不到返回 None）"""
        for tool in self.liugin_manager.tools:
            if tool.get('name') == 'code_editor':
                return getattr(tool.get('handler'), '__self__', None)
        return None

    def _ask_diff_popup_mode(self, interactive=True):
        """设置 diff 显示模式：已保存过就静默沿用；首次运行时 CLI 交互询问，
        TUI（interactive=False）静默用默认内联模式，不阻塞启动。"""
        plugin_instance = self._get_code_editor_plugin()
        if plugin_instance is None:
            return

        saved = get_system_config('diff_popup_mode', None)
        if saved is not None:
            plugin_instance.diff_popup_mode = bool(saved)
            return

        if not interactive:
            plugin_instance.diff_popup_mode = False
            return

        print(f"\n{Fore.CYAN}  Diff 显示模式（AI 修改文件后的对比方式）:{Style.RESET_ALL}")
        print(f"    {Fore.WHITE}1{Style.RESET_ALL} - 弹窗模式（新终端窗口显示）")
        print(f"    {Fore.WHITE}2{Style.RESET_ALL} - 主终端内显示（SSH 兼容，推荐）")

        try:
            choice = input(f"\n{Fore.WHITE}  请选择 [1/2]（默认 2，之后可用 /diff 改）: {Style.RESET_ALL}").strip()
        except (EOFError, KeyboardInterrupt):
            choice = '2'

        self._set_diff_popup_mode(choice == '1', plugin_instance)
        print()

    def _set_diff_popup_mode(self, popup, plugin_instance=None):
        """写入并持久化 diff 显示模式"""
        if plugin_instance is None:
            plugin_instance = self._get_code_editor_plugin()
        if plugin_instance is not None:
            plugin_instance.diff_popup_mode = bool(popup)
        set_system_config('diff_popup_mode', bool(popup))
        label = '弹窗模式' if popup else '主终端内显示'
        print(f"{Fore.GREEN}  ✓ Diff 显示模式: {label}{Style.RESET_ALL}")

    # ── Headless 一次性非交互入口（评测 / 容器 / CI）──

    @staticmethod
    def _headless_error_text(text: str) -> str:
        """判定一段模型返回是否属于调用失败（而非正常回答）。

        只看固定前缀 / 协议适配器的固定错误句式，不做模糊关键词匹配 ——
        正常回答里也可能出现「错误」二字。

        覆盖：
          · openai_chat 内联路径：错误: / API 认证失败 / API 端点不存在 /
            API 调用失败 / API 返回格式错误 / AI 响应生成失败 /
            无法连接到 API 服务 / AI 请求已取消
          · 协议适配器路径（protocols/*.describe_error）：
            "<proto>: 认证失败（401）" / "端点不存在（404）" /
            "模型或端点不存在（404）" / "限流或额度不足（429）" /
            "API key 无效（400）" / "权限不足或未开通（403）" / "<proto>: HTTP <code> — …"
          · ESC 取消：[AI请求已取消]
        """
        if not text:
            return ""
        head = text.lstrip()[:120]
        for prefix in ("错误:", "错误：", "API 认证失败", "API 端点不存在",
                       "API 调用失败", "API 返回格式错误", "AI 响应生成失败",
                       "无法连接到 API 服务", "AI 请求已取消", "[AI请求已取消]"):
            if head.startswith(prefix):
                return text
        # 协议适配器："{protocol}: 认证失败（401）…" 等
        proto, sep, rest = head.partition(": ")
        if sep and proto.strip() in ("openai_chat", "openai_responses", "anthropic", "google") and rest:
            for marker in ("认证失败（", "端点不存在（", "模型或端点不存在（",
                           "限流或额度不足（", "API key 无效（", "权限不足或未开通（",
                           "HTTP "):
                if rest.startswith(marker):
                    return text
        return ""

    def run_headless(self, prompt: str, safe_mode: str = "normal",
                     model: str | None = None, max_loops: int | None = None,
                     persistent: bool = False, goal: str | None = None,
                     persistent_budget=None, persistent_max_tokens: int | None = None) -> int:
        """一次性执行一条指令后退出，返回退出码（0=成功，1=失败）。

        与 run()/run_tui() 的区别：不读 stdin（无 input()）、不启动看门狗、
        不打印横幅与用户 ID，结果走 stdout，错误走 stderr。
        """
        import uuid
        from .config import apply_workdir
        apply_workdir()
        self.headless = True
        self.user_id = str(uuid.getnode())
        # 非交互环境不需要桌面通知（会在后台线程弹窗/调用 notify-send）
        try:
            get_notification_manager().set_enabled(False)
        except Exception:
            pass
        if max_loops is not None:
            try:
                self.max_loops = int(max_loops)
            except (TypeError, ValueError):
                self.max_loops = None

        # 安全模式：非交互环境必须显式指定 off 才放行写/执行类工具
        safety = get_safety()
        mode_map = {"off": MODE_UNRESTRICTED, "unrestricted": MODE_UNRESTRICTED,
                    "normal": MODE_NORMAL, "on": MODE_NORMAL, "manual": MODE_MANUAL}
        safety.set_mode(mode_map.get(str(safe_mode or "normal").lower(), MODE_NORMAL))

        # 指定模型：优先按注册表名，其次按 model 字段值匹配
        if model:
            engine = self.current_engine
            target = None
            if engine is not None and hasattr(engine, "set_registry_model"):
                try:
                    from lix_core import model_registry
                    models, _cur = model_registry.list_models()
                    for m in models:
                        if m.get("name") == model:
                            target = m.get("name")
                            break
                    if target is None:
                        for m in models:
                            if m.get("model") == model:
                                target = m.get("name")
                                break
                except Exception:
                    target = None
                if target and engine.set_registry_model(target):
                    self.current_model = target
                elif model in self.engines:
                    self.switch_engine(model)
                else:
                    print(f"未找到模型: {model}", file=sys.stderr)
                    return 1

        if self.current_engine is None:
            msg = "错误: 没有可用模型（请配置 LIX_* / OPENAI_* 环境变量或 config.json）"
            logger.error(msg)
            print(msg, file=sys.stderr)
            return 1

        logger.info(f"headless 开始: model={getattr(self.current_engine, 'model', '')!r} "
                    f"safe_mode={safe_mode!r} prompt_chars={len(prompt or '')}")
        try:
            from .persistent_mode import (
                DEFAULT_BUDGET_SECONDS, is_persistent_env_enabled, parse_budget_spec,
            )
            if persistent or goal or is_persistent_env_enabled():
                budget_s = None
                tok_from_spec = 0
                raw_b = persistent_budget if persistent_budget is not None else os.environ.get("LIX_PERSISTENT_BUDGET")
                if raw_b is not None and str(raw_b).strip() != "":
                    b_parsed, t_parsed, _ = parse_budget_spec(str(raw_b))
                    budget_s = b_parsed
                    tok_from_spec = t_parsed
                    if budget_s is None:
                        try:
                            val = float(raw_b)
                            # 纯数字：<= 72 视为小时（与 CLI --persistent-budget 语义一致），>72 视为秒
                            budget_s = val * 3600.0 if val <= 72 else val
                        except (TypeError, ValueError):
                            budget_s = None
                max_tok = persistent_max_tokens if persistent_max_tokens is not None else tok_from_spec
                if not max_tok:
                    try:
                        max_tok = int(os.environ.get("LIX_PERSISTENT_MAX_TOKENS", "0") or 0)
                    except ValueError:
                        max_tok = 0
                self.enable_persistent(
                    goal=(goal or prompt or ""),
                    budget_seconds=budget_s or DEFAULT_BUDGET_SECONDS,
                    max_tokens=max_tok or 0,
                )
        except Exception as exc:
            logger.warning(f"headless 持续模式初始化失败: {exc}")
        try:
            self.process_conversation(prompt)
            self._autosave_session()
            self._sync_current_plan()
        except KeyboardInterrupt:
            logger.warning("headless 被中断")
            print("已中断", file=sys.stderr)
            return 130
        except Exception as e:
            logger.exception(f"headless 执行失败: {e}")
            print(f"执行失败: {e}", file=sys.stderr)
            return 1

        # 取最后一条 assistant 文本判定成败
        last_text = ""
        for msg in reversed(self.shared_conversation_history):
            if isinstance(msg, dict) and msg.get("role") == "assistant" and msg.get("content"):
                last_text = str(msg.get("content"))
                break
        err = self._headless_error_text(last_text)
        if err:
            logger.error(f"headless 失败: {err[:500]}")
            print(err, file=sys.stderr)
            return 1
        logger.info("headless 完成: exit=0")
        return 0

    def _handle_cli_command(self, user_input) -> bool:
        """CLI 内置命令分发（自 _run_cli_loop 拆出，行为等价）。

        返回 True = 命令已处理（继续下一轮输入）；False = 非命令（落入对话）。
        """
        # @agent 委派（opencode 式 Agents 体系化）
        if user_input.startswith('@'):
            self.handle_agent_command(user_input[1:].strip())
            return True

        if user_input == '/help':
            self.show_help()
            return True

        if user_input.startswith('/help '):
            liugin_name = user_input[6:].strip()
            self.show_liugin_help(liugin_name)
            return True

        if user_input.startswith('/engine '):
            engine_command = user_input[8:].strip()
            parts = engine_command.split(' ', 1)
            cmd = parts[0]
            args = parts[1] if len(parts) > 1 else ''
            if cmd in self.engine_commands:
                self.engine_commands[cmd](args)
            else:
                available_commands = ', '.join(self.engine_commands.keys())
                print(f"{Fore.RED}未知的引擎命令.可用命令: {available_commands}{Style.RESET_ALL}")
            return True

        if user_input.startswith('/engine.'):
            engine_command = user_input[8:].strip()
            if not self.handle_engine_command(engine_command):
                print(f"{Fore.RED}当前引擎不支持该命令或命令执行失败{Style.RESET_ALL}")
            return True

        # /model 命令族 — OpenAI 引擎多模型在线增删切换
        if user_input == '/model' or user_input.startswith('/model '):
            self.handle_model_command(user_input[7:].strip())
            return True

        # /providers — opencode 式原生多 Provider 注册与状态一览
        if user_input == '/providers' or user_input.startswith('/providers '):
            self.handle_providers_command(user_input[11:].strip())
            return True

        # /gui 桌面 computer use 命令族（UIA / 像素 / 系统级，仅 Windows）
        if user_input == '/gui' or user_input.startswith('/gui '):
            self.handle_gui_command(user_input[5:].strip())
            return True

        # /plan 进入 PLAN 模式（只读规划 → 审批 → 执行）
        if user_input == '/plan' or user_input.startswith('/plan '):
            sub = user_input[6:].strip() if user_input.startswith('/plan ') else ''
            self.handle_plan_command(sub)
            return True
        if user_input == '/build':
            self.handle_build_command()
            return True

        # /persistent 持续模式开关（Codex Persistent 风格）
        if user_input == '/persistent' or user_input.startswith('/persistent '):
            self.handle_persistent_slash(user_input[len('/persistent'):].strip())
            return True
        # /goal 设定持续目标并立即推进
        if user_input == '/goal' or user_input.startswith('/goal '):
            self.handle_goal_slash(user_input[len('/goal'):].strip())
            return True

        # /resume 会话恢复（opencode 式自动持久化 + 一键恢复）
        if user_input in ('/resume', '/sessions') or \
           user_input.startswith('/resume ') or user_input.startswith('/sessions ') or \
           user_input.startswith('/session '):
            if user_input.startswith('/resume'):
                self.handle_resume_command(user_input[7:].strip())
            elif user_input.startswith('/sessions'):
                self.handle_resume_command(user_input[9:].strip())
            else:  # /session <子命令>
                sub = user_input[8:].strip()
                self.handle_resume_command(sub if sub != 'new' else 'new')
            return True

        # /manual 已随引擎架构删除（一切模型皆 OpenAI 格式），留提示桩引导
        if user_input == '/manual' or user_input.startswith('/manual '):
            emit(self, f"{Fore.YELLOW}/manual 已移除：引擎架构已删，一切模型皆 OpenAI 兼容格式。"
                       f"用 /model add 添加模型、/model 切换{Style.RESET_ALL}")
            return True

        if user_input.startswith('/file.read '):
            args = user_input[11:].strip()
            parts = args.split(' ', 2)
            if len(parts) < 1:
                print(f"{Fore.RED}请提供文件名.用法: /file.read <文件名> [行数]{Style.RESET_ALL}")
                return True
            filename = parts[0]
            max_lines = None
            if len(parts) >= 2:
                try:
                    max_lines = int(parts[1])
                    if max_lines <= 0:
                        print(f"{Fore.RED}行数必须是正整数{Style.RESET_ALL}")
                        return True
                except ValueError:
                    print(f"{Fore.RED}行数必须是正整数{Style.RESET_ALL}")
                    return True
            result = self._read_file_direct(filename, max_lines)
            print(f"{Fore.GREEN}{result}{Style.RESET_ALL}")
            return True

        if user_input == '/chat' or user_input.startswith('/chat '):
            # /chat 是工作区选择器（按工作目录隔离会话历史），旧的 save/list/open 已废弃
            self.handle_chat_command(user_input[5:].strip())
            return True

        if user_input.startswith('/plugin'):
            plugin_args = user_input[7:].strip()
            result = self.handle_plugin_command(plugin_args)
            if result:
                print(result)
            return True

        if user_input.startswith('/protect'):
            parts = user_input.split()
            if len(parts) > 1 and parts[1] == 'test':
                # 重新测试所有保护
                from .process_protection import enable_process_protection
                results = enable_process_protection()
                print(f"\n{Fore.CYAN}  进程保护测试结果:{Style.RESET_ALL}")
                for key, val in results.items():
                    icon = '' if val else ''
                    print(f"    {icon} {key}: {val}")
            else:
                status = get_protection_status()
                print(f"\n{Fore.CYAN}  进程保护状态:{Style.RESET_ALL}")
                print(f"    平台: {status.get('platform', '未知')}")
                icon = '' if status.get('is_protected') else ''
                print(f"    {icon} 保护已启用: {status.get('is_protected', False)}")
                icon = '' if status.get('single_instance_held') else ''
                print(f"    {icon} 单实例锁: {status.get('single_instance_held', False)}")
                icon = '' if status.get('watchdog_running') else ''
                print(f"    {icon} 看门狗: {status.get('watchdog_running', False)}")
                print(f"      关闭钩子: {status.get('shutdown_hooks_count', 0)} 个")
            return True

        if user_input.startswith('/remote'):
            remote_command = user_input[7:].strip()
            self._handle_remote_command(remote_command)
            return True

        if user_input == '/about':
            self._read_about_file()
            return True

        if user_input == '/tui':
            print(f"{Fore.CYAN}正在切换到 TUI 模式...{Style.RESET_ALL}")
            self.run_tui()
            print(f"{Fore.CYAN}已从 TUI 模式返回 CLI 模式{Style.RESET_ALL}")
            return True

        if user_input == '/compress':
            if hasattr(self, 'memory_manager') and self.memory_manager:
                engine = self.current_engine
                before = len(self.shared_conversation_history)
                self.shared_conversation_history = self.memory_manager.compress_context(
                    self.shared_conversation_history, engine=engine)
                self._set_shared_conversation_history()
                print(f"{Fore.CYAN}已手动压缩上下文: {before} → {len(self.shared_conversation_history)} 条{Style.RESET_ALL}")
            else:
                print(f"{Fore.YELLOW}记忆系统未加载，无法压缩{Style.RESET_ALL}")
            return True

        if user_input.startswith('/memory mode '):
            mode = user_input[len('/memory mode '):].strip().lower()
            if mode in ('companion', 'work'):
                try:
                    set_system_config('memory_mode', mode)
                except Exception:
                    pass
                print(f"{Fore.GREEN}记忆模式已设为: {mode}{Style.RESET_ALL}")
            else:
                print(f"{Fore.RED}用法: /memory mode <companion|work>{Style.RESET_ALL}")
            return True

        if user_input.startswith('/safe'):
            parts = user_input.split()
            safety = get_safety()
            if len(parts) > 1:
                mode_arg = parts[1].lower()
                if mode_arg in ('off', 'unrestricted', '无限制'):
                    safety.set_mode(MODE_UNRESTRICTED)
                elif mode_arg in ('on', 'normal', '普通', '规则', '规则确认'):
                    safety.set_mode(MODE_NORMAL)
                elif mode_arg in ('manual', '人工', 'all'):
                    safety.set_mode(MODE_MANUAL)
                else:
                    print(f"{Fore.RED}用法: /safe [off|on|manual]{Style.RESET_ALL}")
                    return True
            else:
                # 无参数：循环切换
                safety.cycle_mode()
            mode_name = safety.get_mode_name()
            icons = {"无限制": "", "规则确认": "", "人工确认": ""}
            icon = icons.get(mode_name, "")
            print(f"{icon} 安全模式: {mode_name}")
            return True

        if user_input.startswith('/diff'):
            parts = user_input.split()
            if self._get_code_editor_plugin() is None:
                print(f"{Fore.YELLOW}code_editor 插件未加载，无法设置 diff 模式{Style.RESET_ALL}")
                return True
            if len(parts) > 1:
                arg = parts[1].lower()
                if arg in ('popup', '弹窗', '1'):
                    self._set_diff_popup_mode(True)
                elif arg in ('inline', '内联', '主终端', '2'):
                    self._set_diff_popup_mode(False)
                else:
                    print(f"{Fore.RED}用法: /diff [popup|inline]{Style.RESET_ALL}")
            else:
                cur = bool(get_system_config('diff_popup_mode', False))
                self._set_diff_popup_mode(not cur)
            return True

        if user_input.startswith('/fc'):
            from .fc_tools import get_fc_cache, reset_fc_cache
            parts = user_input.split()
            if len(parts) > 1 and parts[1].lower() in ('reset', 'clear', '清除'):
                n = reset_fc_cache()
                print(f"{Fore.GREEN}已清除 {n} 条 FC 探测记录，下次请求会重新试探{Style.RESET_ALL}")
            else:
                cache = get_fc_cache()
                if not cache:
                    print(f"{Fore.GREEN}FC 探测缓存为空：所有模型都按支持 function calling 处理{Style.RESET_ALL}")
                else:
                    print(f"{Fore.CYAN}已探测到不支持 function calling 的模型:{Style.RESET_ALL}")
                    for key, ok in cache.items():
                        if ok is False:
                            print(f"  {Fore.YELLOW}✗{Style.RESET_ALL} {key}")
                    print(f"{Fore.WHITE}这些请求会自动跳过 tools 字段；/fc reset 可清除重测{Style.RESET_ALL}")
            return True

        if user_input.startswith('/notify'):
            parts = user_input.split()
            nm = get_notification_manager()
            if len(parts) > 1:
                arg = parts[1].lower()
                if arg in ('on', '开启', '启用'):
                    nm.set_enabled(True)
                    print(f"{Fore.GREEN}🔔 系统通知已开启{Style.RESET_ALL}")
                elif arg in ('off', '关闭', '禁用'):
                    nm.set_enabled(False)
                    print(f"{Fore.YELLOW}🔕 系统通知已关闭{Style.RESET_ALL}")
                else:
                    print(f"{Fore.RED}用法: /notify [on|off]{Style.RESET_ALL}")
            else:
                # 无参数：切换状态
                nm.set_enabled(not nm.enabled)
                if nm.enabled:
                    print(f"{Fore.GREEN}🔔 系统通知已开启{Style.RESET_ALL}")
                else:
                    print(f"{Fore.YELLOW}🔕 系统通知已关闭{Style.RESET_ALL}")
            return True

        if user_input.startswith('/'):
            command_parts = user_input[1:].split(' ', 1)
            command = command_parts[0]
            args = command_parts[1] if len(command_parts) > 1 else ""
            if command in self.liugin_commands:
                try:
                    result = self.liugin_commands[command](args)
                    if result:
                        result = self._limit_output_lines(result, max_lines=5)
                        print(f"{Fore.GREEN}{result}{Style.RESET_ALL}")
                except Exception as e:
                    print(f"{Fore.RED}插件命令执行失败: {e}{Style.RESET_ALL}")
                return True

        if user_input.startswith('/thinking '):
            thinking_input = user_input[10:].strip()
            processed_response = self.process_thinking_response(thinking_input)
            processed_response = self._process_code_blocks(processed_response)
            user_id_display = f"[用户ID: {self.user_id}]"
            response_lines = processed_response.split('\n')
            for i, line in enumerate(response_lines):
                if i == 0:
                    line = " " + line
                if i == len(response_lines) - 1:
                    print(f"{line} {user_id_display}")
                else:
                    print(f"{line}")
            return True

        return False

    def handle_gui_command(self, args: str):
        """/gui 桌面 computer use 命令族（UIA / 像素 / 系统级，仅 Windows）。"""
        try:
            from .gui_ctrl import desktop
        except Exception as e:
            print(f"{Fore.RED}桌面控制模块不可用: {e}{Style.RESET_ALL}")
            return

        args = (args or "").strip()
        if not args or args in ("help", "h", "?"):
            self._show_gui_help()
            return

        sub = args.split()[0].lower()
        rest = args[len(sub):].strip()

        if sub == "status":
            st = desktop.gui_status()
            print(f"{Fore.CYAN}桌面控制状态{Style.RESET_ALL}")
            print(f"  屏幕  : {st['screen'][0]} x {st['screen'][1]}")
            print(f"  显示器: {st['monitors']}")
            print(f"  UIA   : {'可用（元素树）' if st['uia_available'] else '不可用（降级窗口树）'}")

        elif sub == "windows":
            ws = desktop.windows_list()
            print(f"{Fore.CYAN}窗口列表（{len(ws)}）{Style.RESET_ALL}")
            for w in ws:
                print(f"  [{w['hwnd']}] {w['title'][:40]}  ({w['class']})")

        elif sub == "look":
            import os, time
            img = desktop.look()
            d = os.path.join(os.path.expanduser("~"), ".lix", "gui-shots")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, f"gui_look_{int(time.time())}.png")
            img.save(path)
            print(f"{Fore.GREEN}截图已保存: {path}{Style.RESET_ALL}")

        elif sub == "click":
            parts = rest.split()
            if len(parts) < 2:
                print(f"{Fore.RED}用法: /gui click <x> <y>{Style.RESET_ALL}")
                return
            try:
                x, y = int(parts[0]), int(parts[1])
            except ValueError:
                print(f"{Fore.RED}坐标需为整数{Style.RESET_ALL}")
                return
            pos = desktop.click_at(x, y)
            print(f"{Fore.GREEN}点击完成，光标位置: {pos}{Style.RESET_ALL}")

        elif sub == "type":
            if not rest:
                print(f"{Fore.RED}用法: /gui type <文本>{Style.RESET_ALL}")
                return
            n = desktop.type_text(rest)
            print(f"{Fore.GREEN}已输入 {n} 字{Style.RESET_ALL}")

        elif sub == "press":
            if not rest:
                print(f"{Fore.RED}用法: /gui press <键>{Style.RESET_ALL}")
                return
            desktop.press(rest)
            print(f"{Fore.GREEN}已按下: {rest}{Style.RESET_ALL}")

        elif sub == "hotkey":
            if not rest:
                print(f"{Fore.RED}用法: /gui hotkey <组合键>{Style.RESET_ALL}")
                return
            desktop.hotkey(rest)
            print(f"{Fore.GREEN}已发送组合键: {rest}{Style.RESET_ALL}")

        elif sub == "scroll":
            if not rest:
                print(f"{Fore.RED}用法: /gui scroll <格数>{Style.RESET_ALL}")
                return
            try:
                desktop.scroll(int(rest))
                print(f"{Fore.GREEN}已滚动 {rest} 格{Style.RESET_ALL}")
            except ValueError:
                print(f"{Fore.RED}格数需为整数{Style.RESET_ALL}")

        elif sub == "find":
            if not rest:
                print(f"{Fore.RED}用法: /gui find <文本>{Style.RESET_ALL}")
                return
            pt = desktop.click_text(rest)
            print(f"{Fore.GREEN}找到并点击: {pt}{Style.RESET_ALL}"
                  if pt else f"{Fore.YELLOW}未找到: {rest}{Style.RESET_ALL}")

        elif sub == "findimg":
            if not rest:
                print(f"{Fore.RED}用法: /gui findimg <模板路径>{Style.RESET_ALL}")
                return
            pt = desktop.click_image(rest)
            print(f"{Fore.GREEN}找到并点击: {pt}{Style.RESET_ALL}"
                  if pt else f"{Fore.YELLOW}未找到图片: {rest}{Style.RESET_ALL}")

        elif sub == "activate":
            if not rest:
                print(f"{Fore.RED}用法: /gui activate <窗口标题>{Style.RESET_ALL}")
                return
            r = desktop.activate(rest)
            print(f"{Fore.GREEN}已激活窗口: {r['hwnd']}{Style.RESET_ALL}"
                  if r else f"{Fore.YELLOW}未找到窗口: {rest}{Style.RESET_ALL}")

        else:
            print(f"{Fore.RED}未知子命令: {sub}{Style.RESET_ALL}")
            self._show_gui_help()

    def _show_gui_help(self):
        print(f"{Fore.CYAN}/gui 桌面 computer use 命令{Style.RESET_ALL}")
        print("  status            环境与能力状态")
        print("  windows           列出可见窗口")
        print("  look              截图并保存到 ~/.lix/gui-shots")
        print("  click <x> <y>     点击坐标")
        print("  type <文本>       输入文本")
        print("  press <键>        按下一个键")
        print("  hotkey <组合键>   组合键（如 ctrl+c）")
        print("  scroll <格数>     滚动滚轮")
        print("  find <文本>       找文本并点击")
        print("  findimg <模板>   找图并点击")
        print("  activate <标题>   激活窗口")

    def _run_cli_loop(self):
        """运行 CLI 主循环"""
        while True:
            try:
                user_input = input(f"\n{Fore.WHITE}> {Style.RESET_ALL}").strip()

                if user_input == '/quit':
                    print(f"{Fore.GREEN}再见!{Style.RESET_ALL}")
                    break

                # 内置命令分发（/help /engine /model /providers /plan /resume …）
                if self._handle_cli_command(user_input):
                    continue

                if '@' in user_input:
                    processed_input = self._process_file_paths(user_input)
                    if processed_input != user_input:
                        print(f"{Fore.CYAN}{'='*50}{Style.RESET_ALL}")
                        user_input = processed_input
                        print(f"{Fore.CYAN}{'='*50}{Style.RESET_ALL}")

                self.process_conversation(user_input)
                # 自动持久化当前会话（opencode 式 /resume 落盘）
                self._autosave_session()
                # Plan 模式下：把本轮最后一条 assistant 内容记为当前计划
                self._sync_current_plan()
            except KeyboardInterrupt:
                user_id_display = f"[用户ID: {self.user_id}]"
                print(f"\n{Fore.GREEN}再见! {user_id_display}{Style.RESET_ALL}")
                break
            except Exception as e:
                user_id_display = f"[用户ID: {self.user_id}]"
                print(f"{Fore.RED}发生错误: {e} {user_id_display}{Style.RESET_ALL}")


# ============================================================================
# Main Entry Point
# ============================================================================
def main():
    """主入口函数"""
    import time
    import sys
    from .config import apply_workdir
    apply_workdir()

    art_lines = [
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "███████████▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓██████████████████",
        "██████████                                                                          ▓████████████████",
        "██████████                                                                           ▒███████████████",
        "██████████                                                                            ░██████████████",
        "██████████                                                                             ░█████████████",
        "██████████                                                                               ████████████",
        "██████████                                                                                ███████████",
        "██████████                                      ▒████████████████████████████████████████████████████",
        "██████████                                    ░██████████████████████████████████████████████████████",
        "██████████                                   ████████████████████████████████████████████████████████",
        "██████████                                 ▓█████████████████████████████████████████████████████████",
        "██████████                               ▒███████████████████████████████████████████████████████████",
        "██████████                              ███████████▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▒▓██████████",
        "██████████                            ███████████▓▒▓▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒██████████",
        "██████████                          ▓██████████▓▒▒▓▒▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▒▓██████████",
        "██████████                        ░███████████▒▒▓▒▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▓▒▒▓▒▒▒██████████",
        "██████████                       ███████████▒▒▓▒▒▓▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▒▓▓▒██████████",
        "██████████                     ███████████▓▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▒▓▒▓▒▒▓▒▒▒▓▒▓▒▒▓▒▒▒▓▒▓▒▒▓▒▒▒▓▒▓▒▓██████████",
        "██████████                   ▓██████████▓▒▒▒▒▓▒▒▓▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▓██████████",
        "██████████                 ░██████████▓▒▒▓▒▓▒▒▓▒▒▒▒▓▒▒▓▒▓▒▓▒▒▒▓▒▒▓▒▓▒▒▒▓▒▒▓▒▓▒▒▒▓▒▒▓▒▓▒▒▒▓▓██████████",
        "██████████                ███████████▒▓▒▓▒▒▒▓▒▒▓▒▓▒▒▓▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▓▒▒▓▒▒▒▓▒▓▒▒▒▒▒▒▓▒▓▒▓██████████",
        "██████████              ███████████▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▓▒▓▒▓▒▒▒▒▓▒▒▒▓▒▒▒▒▒▓▒▒▓▒▒▒▒▒▓▒▓▒▓▒▒▒▓▓██████████",
        "██████████            ░██████████▒▓▒▓▒▓▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▓▒▒▓▒▓▒▒▓▒▒▓▒▓▒▓▒▒▒▒▓▒▓▒▓▒▒▓▒▒▒▓▒▒▒██████████",
        "██████████            █████████▓▒▒▒▓▒▒▓▒▒▒▓▒▒▓▒▓▒▒▓▒▒▓▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▓▒▒██████████",
        "██████████            █████████▒▒▓▒▒▓▒▒▓▒▓▒▒▓▒▒▒▓▒▒▓▒▒▓▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▒▓██████████",
        "██████████            ▓████████▒▓▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▒▒▓▒▒▓▒▒▓▒▓▒▒▒▓▒▒▓▒▒▓▓▒▒▒██████████",
        "██████████            █████████▒▒▒▒▓▒▒▒▓▒▓▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▓▒▒▓▒▒▒▒▒▓▒██████████",
        "██████████            █████████▒▓▒▓▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▓▒▓▒▒▒▓▒▓▒▒▓▒▒▒▒▒▓▒▒▒██████████",
        "██████████            ▓████████▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▓▒▓▒▒▒▒▒▒▒▓▒▒▓▒▒▓▒▓▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒██████████",
        "██████████            █████████▒▓▒▒▒▒▓▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▓▒▒▒▒▒▒▒██████████",
        "██████████            █████████▒▒▓▒▓▒▒▓▒▓▒▒▒▒▓▒▒▒▓▒▒▓▒▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▓▒▒▒▒▓▒▒▒▒▓▒▒▒▒▒▓▒██████████",
        "██████████            ▓████████▒▓▒▒▒▓▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▓▒▒▒▒▒▓██████████",
        "██████████            █████████▒▒▓▒▓▒▒▓▒▓▒▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            █████████▒▓▒▒▒▓▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            ▓████████▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▓▒▓▒▒▒▒▒▒▒▓▒▒▓▒▒▓▒▓▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▒██████████",
        "██████████            █████████▒▓▒▒▒▒▓▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            █████████▒▒▓▒▓▒▒▓▒▓▒▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            ▓████████▒▓▒▒▒▓▒▒▒▒▒▒▓▒▓▒▒▓▒▒▒▓▒▒▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            █████████▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▓▒▓▒▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            █████████▒▓▒▒▒▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "██████████            ▓████████▒▒▓▒▒▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▒▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "███████████           █████████▒▓▒▒▒▒▒▒▓▒▒▒▒▓▒▒▓▒▒▒▒▒▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "█████████████▓        █████████▒▒▓▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "█████████████████     ▓████████▒▓▒▒▒▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▒▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "███████████████████▒  █████████▒▒▓▒▒▒▓▒▒▓▒▒▒▒▓▒▒▒▓▒▒▒▒▒▒▒▒▓▒▒▓▒▒▒▓▒▒▒▓▒▒▒▓▒▒▓▒▒▒▒▒▓▒▒▒▒▒▒██████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
        "█████████████████████████████████████████████████████████████████████████████████████████████████████",
    ]

    if sys.platform == 'win32':
        import codecs
        sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')

    def _safe_print(line):
        try:
            print(line, flush=True)
        except UnicodeEncodeError:
            print(line.encode('gbk', errors='ignore').decode('gbk'), flush=True)

    # ── 参数解析（headless / 评测 / 容器用；交互式启动不受影响）──
    try:
        opts = _parse_cli_args(sys.argv[1:])
    except SystemExit:
        # --safe 传了非法值 / --max-loops 非数字：argparse 已经打过错误信息
        raise
    if getattr(opts, 'minimal', False) or str(getattr(opts, 'profile', '') or '').strip().lower() in ('minimal', 'sdk-minimal'):
        os.environ['LIX_MINIMAL'] = '1'
    if (getattr(opts, 'persistent', False) or getattr(opts, 'goal', None)
            or str(getattr(opts, 'profile', '') or '').strip().lower() == 'persistent'):
        os.environ['LIX_PERSISTENT'] = '1'
    if getattr(opts, 'goal', None):
        os.environ['LIX_GOAL'] = opts.goal
    if getattr(opts, 'persistent_budget', None):
        os.environ['LIX_PERSISTENT_BUDGET'] = str(opts.persistent_budget)
    if getattr(opts, 'persistent_max_tokens', None):
        os.environ['LIX_PERSISTENT_MAX_TOKENS'] = str(opts.persistent_max_tokens)
    # v10.0.0 §6.5：预算 CLI 参数转 env（resolve_budget 显式解析，优先级 CLI > config > env）
    for _lvl, _attr in (("SESSION", "budget_session"), ("TASK", "budget_task"),
                        ("TURN", "budget_turn"), ("TOOL", "budget_tool")):
        _v = getattr(opts, _attr, None)
        if _v is not None:
            os.environ['LIX_BUDGET_' + _lvl] = str(_v)
    prompt = opts.prompt
    if not prompt and opts.prompt_file:
        try:
            with open(opts.prompt_file, 'r', encoding='utf-8') as f:
                prompt = f.read()
        except OSError as e:
            print(f"无法读取 prompt 文件 {opts.prompt_file}: {e}", file=sys.stderr)
            sys.exit(2)
    if not prompt:
        # Harbor / 评测环境通过 INSTRUCTION_FILE 传任务文本
        instruction_file = os.environ.get("INSTRUCTION_FILE")
        if instruction_file:
            try:
                with open(instruction_file, 'r', encoding='utf-8') as f:
                    prompt = f.read()
            except OSError as e:
                print(f"无法读取 INSTRUCTION_FILE {instruction_file}: {e}", file=sys.stderr)
                sys.exit(2)

    headless = bool(prompt) or opts.headless or headless_requested()
    if headless and not (prompt or "").strip():
        print("错误: headless 模式需要指令文本（--prompt / --prompt-file / INSTRUCTION_FILE）",
              file=sys.stderr)
        sys.exit(2)

    # 完整开机动画（57 行 + 逐行 0.05s）默认不放，用 --logo 显式召唤；headless 不打印横幅
    if '--logo' in sys.argv or '--banner' in sys.argv:
        for line in art_lines:
            _safe_print(line)
            time.sleep(0.05)
    elif not (headless or opts.quiet):
        _safe_print(f"\n{Fore.CYAN}  ▄▀▄  Lix CLI v{VERSION}{Style.RESET_ALL}")
        _safe_print(f"{Fore.CYAN}  ▀▄▀  {Style.RESET_ALL}"
                    f"{Fore.WHITE}AI 智能编程助手{Style.RESET_ALL}"
                    f"  {Fore.BLACK}{Style.BRIGHT}(--logo 看完整开机动画){Style.RESET_ALL}")

    cli = AICLI()
    if headless:
        # 一次性跑完即退出：不读 stdin、不进 TUI/CLI 循环、不弹 diff 询问
        sys.exit(cli.run_headless(
            prompt or "",
            safe_mode=opts.safe or "normal",
            model=opts.model,
            max_loops=opts.max_loops,
            persistent=bool(getattr(opts, 'persistent', False) or getattr(opts, 'goal', None)),
            goal=getattr(opts, 'goal', None),
            persistent_budget=getattr(opts, 'persistent_budget', None),
            persistent_max_tokens=getattr(opts, 'persistent_max_tokens', None),
        ))

    # opencode 式默认 TUI；--cli / --no-tui 回退命令行模式
    if '--cli' in sys.argv or '--no-tui' in sys.argv:
        cli.run()
    else:
        cli.run_tui()
        # TUI 里 /cli 请求切换命令行时，接管进入 CLI 主循环
        if getattr(cli, '_switch_to_cli', False):
            cli.run()


def _parse_cli_args(argv):
    """解析 headless 相关参数；不认识的参数原样忽略（兼容 --verbose 等历史开关）。"""
    import argparse
    parser = argparse.ArgumentParser(prog="lix", add_help=False)
    parser.add_argument("-p", "--prompt", default=None, help="一次性执行的任务文本")
    parser.add_argument("--prompt-file", default=None, help="从文件读任务文本")
    parser.add_argument("--safe", "--permission-mode", dest="safe", default=None,
                        choices=("off", "unrestricted", "normal", "on", "manual"),
                        help="安全模式：off/normal/manual")
    parser.add_argument("--model", default=None, help="指定模型（注册表名称或 model 字段）")
    parser.add_argument("--max-loops", dest="max_loops", type=int, default=None,
                        help="单轮最大工具循环次数（默认不限；<=0 也表示不限）")
    parser.add_argument("--headless", action="store_true", help="强制 headless 模式")
    parser.add_argument("--minimal", action="store_true",
                        help="极简工具模式：只给模型 shell + str_replace_editor 两个工具与最小系统提示词（可用 LIX_MINIMAL=1）")
    parser.add_argument("--profile", default=None, help="运行配置档（minimal 等同 --minimal；persistent 等同 --persistent）")
    parser.add_argument("--persistent", action="store_true",
                        help="开启 Codex 风格持续模式：未验证完成自动续跑，达预算上限硬停（可用 LIX_PERSISTENT=1）")
    parser.add_argument("--goal", default=None, help="持续模式目标文本（隐含开启持续模式）")
    parser.add_argument("--persistent-budget", dest="persistent_budget", default=None,
                        help="持续模式时间预算，如 30m / 2h / 1.5h 或秒数（非交互默认 2h，可用 LIX_PERSISTENT_BUDGET）")
    parser.add_argument("--persistent-max-tokens", dest="persistent_max_tokens", type=int, default=None,
                        help="持续模式 token 预算硬顶（0/不传=不按 token 封顶，仍受时间预算约束）")
    parser.add_argument("-q", "--quiet", action="store_true", help="不打印启动横幅")
    # v10.0.0 §6.5：四级时间预算（秒；0=关闭该级）
    parser.add_argument("--budget-session", dest="budget_session", type=int, default=None,
                        help="会话总时长预算（秒），0=关闭")
    parser.add_argument("--budget-task", dest="budget_task", type=int, default=None,
                        help="单条任务预算（秒），0=关闭")
    parser.add_argument("--budget-turn", dest="budget_turn", type=int, default=None,
                        help="单轮预算（秒），0=关闭")
    parser.add_argument("--budget-tool", dest="budget_tool", type=int, default=None,
                        help="单工具调用预算（秒），0=关闭")
    opts, _unknown = parser.parse_known_args(argv)
    return opts
