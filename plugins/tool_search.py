"""
工具搜索助手 - 支持按需发现工具

协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
"""

from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """工具搜索助手 - 允许 AI 按需搜索和发现可用工具"""

    def __init__(self):
        super().__init__()
        self.name = "tool_search"
        self.description = (
            "工具搜索助手，支持按需发现和搜索可用工具。"
            "当你不确定有哪些工具可用时，可以使用此工具搜索相关功能的工具。"
        )
        self.tags = ["搜索", "工具", "发现", "search", "tool", "find", "可用工具", "工具列表"]
        self.usage = """tool_search 用法：
{"query": "文件"}   - 搜索与文件相关的工具
{"query": "网络"}   - 搜索与网络相关的工具
{"query": "图片"}   - 搜索与图片相关的工具

返回匹配度最高的前 5 个工具及其参数说明。"""

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "搜索关键词或工具名"
                }
            },
            "required": ["query"]
        }

    def execute(self, **kwargs) -> SkillResult:
        query = (kwargs.get("query") or "").strip()

        if not query:
            return SkillResult(success=False, error="请提供搜索关键词")

        if not (self.cli and hasattr(self.cli, 'liugin_manager')):
            return SkillResult(success=False, error="无法访问工具管理器")

        try:
            matches = self.cli.liugin_manager.search_tools(query, limit=5)
        except Exception as e:
            return SkillResult(success=False, error=f"工具搜索失败: {e}")

        if not matches:
            return SkillResult(success=True, message=f"未找到与 '{query}' 相关的工具。")

        lines = [f"找到 {len(matches)} 个与 '{query}' 相关的工具:\n"]

        for i, match in enumerate(matches, 1):
            lines.append(f"{i}. {match['name']}")
            lines.append(f"   描述: {match['description']}")
            lines.append(f"   协议: {match.get('protocol', 'skill')}")

            keywords = match.get('keywords', [])
            if keywords:
                lines.append(f"   关键词: {', '.join(keywords)}")

            usage = match.get('usage', '')
            if usage:
                if len(usage) > 500:
                    usage = usage[:500] + "..."
                lines.append(f"   用法: {usage}")

            lines.append("")

        return SkillResult(success=True, message="\n".join(lines))
