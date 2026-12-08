"""
记忆系统插件 — 包装 xcli_core/memory.py 中的 MemoryManager
使 AI 可以通过工具接口读写日记、搜索记忆、管理聊天记录

协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
"""
import os
import sys

# 添加项目根目录到 path
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(current_dir)
sys.path.insert(0, project_root)

from xcli_core.memory import MemoryManager
from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """持久化记忆系统 — AI 可写日记、搜索记忆、管理聊天记录"""

    def __init__(self):
        super().__init__()
        self.name = "memory"
        self.description = (
            "持久化记忆系统 — AI 可写日记、记录长期记忆、搜索历史对话和日记。支持自动压缩上下文。"
        )
        self.tags = ["记忆", "memory", "日记", "diary", "搜索", "search", "历史", "history",
                     "remember", "聊天记录", "chat", "上下文", "context", "压缩", "compress"]
        self.usage = """memory 用法：
{"action": "diary", "content": "今天完成了API对接"}   - 写当日日记
{"action": "diary_ai", "content": "观察到用户偏好深色主题"} - AI 观察日记
{"action": "remember", "content": "用户偏好深色主题"}  - 记到长期记忆
{"action": "search", "content": "定时任务"}            - 全局搜索
{"action": "context"}                                  - 查看记忆上下文
{"action": "diary_list"}                               - 列出日记
{"action": "diary_read", "date": "2026-04-27"}         - 读取日记
{"action": "chat_list"}                                - 列出聊天记录
{"action": "chat_search", "content": "关键词"}         - 搜索聊天记录
{"action": "memory_read"}                              - 读取 MEMORY.md"""
        self.memory = None

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["diary", "diary_ai", "remember", "search", "context",
                             "diary_list", "diary_read", "chat_list", "chat_search",
                             "memory_read", "memory_write"],
                    "description": (
                        "操作类型: diary(写日记) / diary_ai(AI观察日记) / remember(长期记忆) / "
                        "search(全局搜索) / context(记忆上下文) / diary_list(列日记) / "
                        "diary_read(读日记) / chat_list(列聊天) / chat_search(搜聊天) / "
                        "memory_read(读MEMORY.md) / memory_write(写MEMORY.md)"
                    )
                },
                "content": {
                    "type": "string",
                    "description": "内容或关键词（diary/diary_ai/remember/search/chat_search/memory_write 需要）"
                },
                "date": {
                    "type": "string",
                    "description": "日期，格式 YYYY-MM-DD（diary_read 需要）"
                }
            },
            "required": ["action"]
        }

    def set_cli(self, cli):
        super().set_cli(cli)
        if cli is None:
            return
        project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.memory = MemoryManager(project_dir)
        # 聊天记录目录跟随当前工作区（会话历史按工作目录隔离）
        chat_dir = getattr(cli, "chat_history_dir", None)
        if chat_dir:
            self.memory.chat_dir = chat_dir
            os.makedirs(chat_dir, exist_ok=True)
        cli.memory_manager = self.memory

    def execute(self, **kwargs) -> SkillResult:
        if not self.memory:
            return SkillResult(success=False, error="记忆系统未初始化")

        action = (kwargs.get("action") or "").strip().lower()
        content = (kwargs.get("content") or "").strip()
        date_str = (kwargs.get("date") or "").strip()

        if not action:
            return SkillResult(success=False, error="缺少参数: action")

        handlers = {
            "diary": lambda: self._diary(content),
            "diary_ai": lambda: self._diary_ai(content),
            "remember": lambda: self._remember(content),
            "search": lambda: self._search(content),
            "context": self._context,
            "diary_list": self._diary_list,
            "diary_read": lambda: self._diary_read(date_str or content),
            "chat_list": self._chat_list,
            "chat_search": lambda: self._chat_search(content),
            "memory_read": self._memory_read,
            "memory_write": lambda: self._memory_write(content),
        }

        handler = handlers.get(action)
        if not handler:
            return SkillResult(
                success=False,
                error=f"未知操作: {action}。可用: {', '.join(handlers.keys())}"
            )

        try:
            message = handler()
            return SkillResult(success=True, message=message)
        except Exception as e:
            return SkillResult(success=False, error=f"记忆操作失败: {e}")

    # ── 各操作实现（返回字符串）──

    def _diary(self, content: str) -> str:
        if not content:
            return "请提供日记内容"
        self.memory.write_diary(content)
        return f"日记已写入 {self.memory._today_file()}"

    def _diary_ai(self, content: str) -> str:
        if not content:
            return "请提供 AI 观察内容"
        self.memory.write_ai_diary(content)
        return "AI 观察日记已写入"

    def _remember(self, content: str) -> str:
        if not content:
            return "请提供要记住的内容"
        self.memory.append_memory("备忘", f"- {content}")
        return "已记录到 MEMORY.md 长期记忆"

    def _search(self, keyword: str) -> str:
        if not keyword:
            return "请提供搜索关键词"
        results = self.memory.search_memory(keyword)
        if not results:
            return f"未找到与 '{keyword}' 相关的记忆"
        lines = [f"搜索 '{keyword}' 的结果 ({len(results)} 条):"]
        for r in results:
            source = r.get("source", "")
            snippet = r.get("snippet", "")
            role = r.get("role", "")
            line_num = r.get("line", "")
            prefix = f"[{role}] " if role else ""
            line_info = f" (L{line_num})" if line_num else ""
            lines.append(f"   {source}{line_info}: {prefix}{snippet}")
        return "\n".join(lines)

    def _context(self) -> str:
        ctx = self.memory.build_memory_context()
        return ctx if ctx else "当前没有记忆上下文"

    def _diary_list(self) -> str:
        files = self.memory.list_diary_files()
        if not files:
            return "还没有日记文件"
        return "日记文件:\n" + "\n".join(f"   {f}" for f in files[:20])

    def _diary_read(self, date_str: str) -> str:
        if not date_str:
            return "请提供日期，格式 YYYY-MM-DD"
        content = self.memory.load_diary(date_str)
        return content if content else f"没有找到 {date_str} 的日记"

    def _chat_list(self) -> str:
        chats = self.memory.list_chats()
        if not chats:
            return "没有保存的聊天记录"
        lines = ["最近的聊天记录:"]
        for c in chats:
            lines.append(f"   {c['name']} ({c['time']}, {c['size_kb']}KB)")
        return "\n".join(lines)

    def _chat_search(self, keyword: str) -> str:
        if not keyword:
            return "请提供关键词"
        results = self.memory.search_chats(keyword)
        if not results:
            return f"未在聊天记录中找到 '{keyword}'"
        lines = [f"聊天记录搜索 '{keyword}':"]
        for r in results:
            lines.append(f"   {r['file']} [{r['role']}]: {r['snippet']}")
        return "\n".join(lines)

    def _memory_read(self) -> str:
        content = self.memory.load_memory()
        return content if content else "MEMORY.md 为空"

    def _memory_write(self, content: str) -> str:
        if not content:
            return "请提供内容"
        self.memory.append_memory("备忘", f"- {content}")
        return "已写入 MEMORY.md"
