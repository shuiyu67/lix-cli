import html as _html
import re
from urllib.parse import quote, urlparse

import requests

from skills.base import LiuginSkill, SkillResult

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _decode_html(resp) -> str:
    raw = resp.content
    m = re.search(br'<meta[^>]+charset=["\']?([a-zA-Z0-9_-]+)', raw[:4096], re.I)
    candidates = []
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    if resp.apparent_encoding:
        candidates.append(resp.apparent_encoding)
    candidates.extend(["utf-8", "gbk"])
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _clean_text(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s)
    s = _html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


class Liugin(LiuginSkill):
    """AI搜索插件 - Bing 网页搜索（多节点自动切换）+ 直连网页正文提取

    协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
    """

    def __init__(self):
        super().__init__()
        self.name = "ai_search"
        self.description = (
            "网络搜索与网页读取工具（Bing 搜索 + 网页正文提取）。"
            "当用户询问天气、新闻、汇率、股票、航班、实时信息、网络内容搜索或需要读取网页内容时使用。"
        )
        self.tags = ["搜索", "search", "网址", "url", "web", "AI搜索", "网络搜索",
                     "内容提取", "天气", "新闻", "实时信息"]
        self.usage = """ai_search 用法：
{"operation": "search", "query": "Python教程"}          - 网络搜索
{"operation": "url", "query": "https://example.com"}    - 提取网页正文（也可传 url 参数）
{"operation": "web", "query": "什么是人工智能"}          - 网络搜索（同 search）
可选 max_chars：限制返回正文最大字符数（默认 6000）。"""
        # (connect, read) 超时分离，避免单值 timeout 叠加卡 40 秒以上
        self.timeout = (5, 15)

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["search", "url", "web"],
                    "description": "search=关键词网络搜索 / url=提取指定网址正文 / web=同 search"
                },
                "query": {
                    "type": "string",
                    "description": "搜索关键词，或 operation=url 时的完整网址（http/https）"
                },
                "url": {
                    "type": "string",
                    "description": "可选：网址别名参数，传了它等价于 query"
                },
                "max_chars": {
                    "type": "integer",
                    "description": "可选：返回内容最大字符数，默认 6000（搜索建议 6000~12000）"
                }
            },
            "required": []
        }

    def set_cli(self, cli):
        super().set_cli(cli)
        if cli is None:
            return
        try:
            cli.register_liugin_command('ai_search', self.command_handler)
            cli.register_liugin_command('search', self.search_command_handler)
            cli.register_liugin_command('web', self.web_command_handler)
        except Exception:
            pass

    def command_handler(self, args):
        parts = args.strip().split(maxsplit=1)
        if not parts:
            return "请提供操作类型: url, search, web"
        operation = parts[0].lower()
        query = parts[1] if len(parts) > 1 else ""
        if operation not in ("url", "search", "web"):
            operation, query = "search", args
        return self._dispatch(operation, query)

    def search_command_handler(self, args):
        return self._dispatch("search", args)

    def web_command_handler(self, args):
        return self._dispatch("search", args)

    def execute(self, **kwargs) -> SkillResult:
        operation = (kwargs.get("operation") or "search").strip().lower()
        query = (kwargs.get("query") or kwargs.get("url") or "").strip()
        max_chars = kwargs.get("max_chars")
        try:
            max_chars = max(1000, min(20000, int(max_chars))) if max_chars else 6000
        except (TypeError, ValueError):
            max_chars = 6000

        if not query:
            return SkillResult(success=False, error="缺少参数: query（搜索关键词或完整网址）")
        if operation in ("search", "web") and query.lower().startswith(("http://", "https://")) and operation == "url":
            operation = "url"

        if operation == "url":
            return self._search_url(query, max_chars)
        if operation in ("search", "web"):
            return self._search_web(query, max_chars)
        return SkillResult(success=False, error=f"不支持的操作 '{operation}'。支持: search, url, web")

    def _dispatch(self, operation: str, query: str) -> str:
        result = self.execute(operation=operation, query=query)
        return result.message if result.success else str(result.error)

    # ── 网页正文提取 ──

    def _search_url(self, url: str, max_chars: int) -> SkillResult:
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        errors = []
        try:
            resp = requests.get(url, timeout=self.timeout, headers={"User-Agent": _UA})
            if resp.status_code == 200:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "<html" in resp.text[:2000].lower() or not ctype:
                    text = self._html_to_text(_decode_html(resp))
                    if len(text) < 30:
                        errors.append("直连页面正文过少（可能需要 JS 渲染）")
                    else:
                        out = text[:max_chars]
                        if len(text) > max_chars:
                            out += f"\n\n...(已截断，完整提取正文共 {len(text)} 字符，可调大 max_chars)"
                        return SkillResult(success=True, message=f"网址内容 (来自 {url}):\n\n{out}")
                elif "json" in ctype or ctype.startswith("text/"):
                    text = _decode_html(resp)
                    return SkillResult(success=True, message=f"内容 (来自 {url}):\n\n{text[:max_chars]}")
                else:
                    errors.append(f"非文本网页 Content-Type={ctype}")
            else:
                errors.append(f"直连 HTTP {resp.status_code}")
        except Exception as e:
            errors.append(f"直连失败: {type(e).__name__}")

        # 备用：jina reader（短超时，失败不长时间阻塞）
        try:
            resp = requests.get(f"https://r.jina.ai/{url}", timeout=(4, 8), headers={"User-Agent": _UA})
            if resp.status_code == 200 and resp.text.strip():
                content = resp.text.strip()
                return SkillResult(success=True, message=f"网址内容 (来自 {url}):\n\n{content[:max_chars]}")
            errors.append(f"备用读取 HTTP {resp.status_code}")
        except Exception as e:
            errors.append(f"备用读取失败: {type(e).__name__}")

        return SkillResult(success=False, error=f"无法读取网页 {url}（{'；'.join(errors)}）")

    @staticmethod
    def _html_to_text(doc: str) -> str:
        doc = re.sub(r"(?is)<(script|style|noscript|svg|iframe|template)[^>]*>.*?</\1>", "\n", doc)
        doc = re.sub(r"(?is)<!--.*?-->", "", doc)
        title_m = re.search(r"(?is)<title[^>]*>(.*?)</title>", doc)
        title = _clean_text(title_m.group(1)) if title_m else ""
        # 块级标签换成换行，保留段落结构
        doc = re.sub(r"(?i)</?(p|div|br|li|tr|h[1-6]|section|article|pre|blockquote|ul|ol|table|header|footer)[^>]*>", "\n", doc)
        lines = []
        for raw in doc.splitlines():
            line = _clean_text(raw)
            if line:
                lines.append(line)
        body = "\n".join(lines)
        # 压缩连续空行并去掉纯导航短行重复噪音
        body = re.sub(r"\n{3,}", "\n\n", body)
        return (f"标题: {title}\n\n" if title else "") + body

    # ── 网络搜索 ──

    def _search_web(self, query: str, max_chars: int) -> SkillResult:
        errors = []
        for host in ("https://cn.bing.com/search", "https://www.bing.com/search"):
            url = f"{host}?q={quote(query)}&count=10&setlang=zh-hans&mkt=zh-CN"
            try:
                resp = requests.get(
                    url,
                    timeout=self.timeout,
                    headers={"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                )
                if resp.status_code != 200:
                    errors.append(f"{urlparse(host).netloc} HTTP {resp.status_code}")
                    continue
                items = self._parse_bing(_decode_html(resp), limit=8)
                if items:
                    lines = [f"搜索结果 (搜索词: {query}):"]
                    for i, it in enumerate(items, 1):
                        lines.append(f"{i}. {it['title']}\n   链接: {it['url']}")
                        if it["snippet"]:
                            lines.append(f"   摘要: {it['snippet']}")
                    out = "\n\n".join(lines)
                    return SkillResult(success=True, message=out[:max_chars])
                errors.append(f"{urlparse(host).netloc} 未解析到结果（可能触发验证页）")
            except Exception as e:
                errors.append(f"{urlparse(host).netloc} {type(e).__name__}: {e}")

        return SkillResult(success=False, error=f"网络搜索失败（{'；'.join(errors)}）。可换更短关键词重试。")

    @staticmethod
    def _parse_bing(doc: str, limit: int = 8):
        blocks = re.findall(r'<li class="b_algo".*?</li>', doc, re.S)
        items = []
        seen = set()
        for b in blocks:
            m = re.search(r'<h2[^>]*>.*?<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
            if not m:
                continue
            href = _html.unescape(m.group(1)).strip()
            title = _clean_text(m.group(2))
            if not title or href in seen or not href.startswith("http"):
                continue
            p = re.search(r'<p[^>]*>(.*?)</p>', b, re.S)
            snippet = _clean_text(p.group(1)) if p else ""
            seen.add(href)
            items.append({"title": title, "url": href, "snippet": snippet[:300]})
            if len(items) >= limit:
                break
        return items
