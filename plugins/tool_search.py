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
        import json
        query = (kwargs.get("query") or kwargs.get("name") or "").strip()

        if not query:
            return SkillResult(success=False, error="请提供搜索关键词或工具名（如 '文件搜索'、'file_manager'）")

        if not (self.cli and hasattr(self.cli, 'liugin_manager')):
            return SkillResult(success=False, error="无法访问工具管理器")

        try:
            mgr = self.cli.liugin_manager
            # 精确工具名查询：直接返回该工具的完整参数 schema 与用法，方便模型照抄调用
            exact = None
            if hasattr(mgr, 'get_tool_by_name'):
                try:
                    exact = mgr.get_tool_by_name(query)
                except Exception:
                    exact = None
            if exact and exact.get('name', '').lower() == query.lower():
                matches = [self._wrap_exact(exact)]
            else:
                matches = mgr.search_tools(query, limit=5)
        except Exception as e:
            return SkillResult(success=False, error=f"工具搜索失败: {e}")

        if not matches:
            return SkillResult(
                success=True,
                message=f"未找到与 '{query}' 相关的工具。可尝试更短的关键词（如 '文件'、'网页'、'excel'）。"
            )

        lines = [f"找到 {len(matches)} 个与 '{query}' 相关的工具（参数请严格照 schema 的 properties 字段名传 dict）:"]
        for i, match in enumerate(matches, 1):
            lines.append(f"\n{i}. {match['name']}（协议: {match.get('protocol', 'skill')}）")
            lines.append(f"   描述: {match['description']}")
            schema = match.get('input_schema') or {}
            if not schema and match.get('instance') is not None:
                try:
                    schema = match['instance'].input_schema or {}
                except Exception:
                    schema = {}
            if schema:
                schema_str = json.dumps(schema, ensure_ascii=False)
                lines.append(f"   input_schema: {schema_str}")
            keywords = match.get('keywords') or []
            if keywords:
                lines.append(f"   关键词: {', '.join(str(k) for k in keywords[:12])}")
            usage = (match.get('usage') or '').strip()
            if usage:
                if len(usage) > 1200:
                    cut = usage[:1200]
                    last_brace = cut.rfind('}')
                    if last_brace > 200:
                        cut = cut[:last_brace + 1]
                    usage = cut + "\n...(用法说明过长已省略后半部分，参数以 input_schema 为准)"
                lines.append(f"   用法示例:\n{usage}")

        return SkillResult(success=True, message="\n".join(lines))

    @staticmethod
    def _wrap_exact(tool: dict) -> dict:
        schema = {}
        inst = tool.get('instance')
        if inst is not None:
            try:
                schema = inst.input_schema or {}
            except Exception:
                schema = {}
        if not schema:
            schema = (tool.get('tool_definition') or {}).get('function', {}).get('parameters') or {}
        return {
            'name': tool.get('name', ''),
            'description': tool.get('description', ''),
            'usage': tool.get('usage', ''),
            'keywords': tool.get('keywords', []),
            'protocol': tool.get('protocol', 'skill'),
            'input_schema': schema,
        }
