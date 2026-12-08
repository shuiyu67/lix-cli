from urllib.parse import quote
import requests

from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """AI搜索插件 - 使用 jina.ai 进行智能搜索

    协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
    """

    def __init__(self):
        super().__init__()
        self.name = "ai_search"
        self.description = (
            "AI搜索工具，使用 jina.ai 服务进行智能搜索，支持网址内容提取和实时网络搜索。"
            "当用户询问天气、新闻、汇率、股票、航班、实时信息、网络内容搜索等问题时，"
            "应该直接使用此工具。"
        )
        self.tags = ["搜索", "search", "网址", "url", "web", "AI搜索", "网络搜索",
                     "内容提取", "天气", "新闻", "实时信息"]
        self.usage = """ai_search 用法：
{"operation": "search", "query": "Python教程"}      - 网络搜索
{"operation": "url", "query": "https://example.com"} - 提取网址内容
{"operation": "web", "query": "什么是人工智能"}      - 网络搜索（同 search）"""
        self.timeout = 30

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["search", "url", "web"],
                    "description": "操作类型: search(搜索), url(提取网址内容), web(网络搜索)"
                },
                "query": {
                    "type": "string",
                    "description": "搜索词或网址"
                }
            },
            "required": ["operation", "query"]
        }

    def set_cli(self, cli):
        """设置 CLI 实例引用，并注册 /ai_search /search /web 命令"""
        super().set_cli(cli)
        if cli is None:
            return
        try:
            cli.register_liugin_command('ai_search', self.command_handler)
            cli.register_liugin_command('search', self.search_command_handler)
            cli.register_liugin_command('web', self.web_command_handler)
        except Exception:
            pass

    # ── 斜杠命令入口（命令行直接调用，与 FC 路径无关）──

    def command_handler(self, args):
        parts = args.strip().split(maxsplit=1)
        if not parts:
            return "请提供操作类型: url, search, web"
        operation = parts[0].lower()
        query = parts[1] if len(parts) > 1 else ""
        return self._dispatch(operation, query)

    def search_command_handler(self, args):
        return self._dispatch("search", args)

    def web_command_handler(self, args):
        return self._dispatch("search", args)

    # ── Skill 执行入口 ──

    def execute(self, **kwargs) -> SkillResult:
        operation = (kwargs.get("operation") or "").strip().lower()
        query = (kwargs.get("query") or "").strip()

        if not operation:
            return SkillResult(success=False, error="缺少参数: operation（可选 search / url / web）")
        if not query:
            return SkillResult(success=False, error="缺少参数: query")

        if operation == "url":
            return self._search_url(query)
        if operation in ("search", "web"):
            return self._search_web(query)

        return SkillResult(
            success=False,
            error=f"不支持的操作 '{operation}'。支持: search, url, web"
        )

    def _dispatch(self, operation: str, query: str) -> str:
        """斜杠命令用的字符串返回版本。"""
        result = self.execute(operation=operation, query=query)
        return result.message if result.success else str(result.error)

    def _search_url(self, url: str) -> SkillResult:
        try:
            jina_url = f"https://r.jina.ai/{url}"
            content, err = self._fetch(jina_url)
            if err:
                return SkillResult(success=False, error=err)
            return SkillResult(success=True, message=f"网址内容 (来自 {url}):\n\n{content}")
        except Exception as e:
            return SkillResult(success=False, error=f"网址搜索错误: {e}")

    def _search_web(self, query: str) -> SkillResult:
        try:
            encoded_query = quote(query, safe='')
            jina_url = f"https://s.jina.ai/{encoded_query}"
            content, err = self._fetch(jina_url)
            if err:
                return SkillResult(success=False, error=err)
            return SkillResult(success=True, message=f"搜索结果 (搜索词: {query}):\n\n{content}")
        except Exception as e:
            return SkillResult(success=False, error=f"网络搜索错误: {e}")

    def _fetch(self, url: str):
        """抓取内容，返回 (content, error)。"""
        try:
            response = requests.get(
                url,
                timeout=self.timeout,
                headers={'User-Agent': 'Mozilla/5.0 (compatible; AI-Search-Bot)'}
            )
            if response.status_code != 200:
                return None, f"HTTP请求失败，状态码: {response.status_code}"

            content = response.text.strip()
            if not content:
                return None, "未获取到任何内容"

            if len(content) > 5000:
                content = content[:5000] + f"\n\n... (内容已截断，完整内容共{len(content)}字符)"
            return content, None

        except requests.Timeout:
            return None, f"请求超时 (>{self.timeout}秒)"
        except requests.ConnectionError:
            return None, "网络连接失败，请检查网络"
        except Exception as e:
            return None, f"请求时发生错误: {e}"
