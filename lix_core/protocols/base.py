"""线缆协议适配层 —— 统一中间表示与 Adapter 抽象。

内部统一表示（全系统既有格式，不新造）：
  messages: [{"role": "system"|"user"|"assistant"|"tool",
              "content": str | list, "tool_calls"?, "tool_call_id"?, "name"?}]
      · assistant 的工具调用落在 tool_calls[].function.arguments = JSON 字符串
  tools:    [{"type": "function", "function": {"name", "description", "parameters"}}]

Adapter 只负责格式翻译：URL / header / body 构造、响应解析、流式帧解析。
不发请求、不重试、不碰历史、不读配置。
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple


# ───────────────────────── 统一中间表示 ─────────────────────────

@dataclass
class ToolCall:
    """一次工具调用。arguments 一律是 dict（传输层的字符串在这里被消化掉）。"""
    id: str = ""
    name: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)

    def arguments_json(self) -> str:
        try:
            return json.dumps(self.arguments, ensure_ascii=False)
        except (TypeError, ValueError):
            return "{}"

    def to_openai(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments_json()},
        }


@dataclass
class LLMResult:
    """一次响应归一后的结果。四种协议都产出这个。"""
    text: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    reasoning: str = ""
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    finish_reason: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

    def to_openai_message(self) -> Dict[str, Any]:
        msg: Dict[str, Any] = {"role": "assistant", "content": self.text or ""}
        if self.tool_calls:
            msg["tool_calls"] = [tc.to_openai() for tc in self.tool_calls]
        return msg

    def to_openai_response(self) -> Dict[str, Any]:
        """伪装成 OpenAI Chat 响应，供 parse_fc_response 等既有消费方零改动复用。"""
        return {
            "choices": [{
                "message": self.to_openai_message(),
                "finish_reason": self.finish_reason or "stop",
            }],
            "usage": {
                "prompt_tokens": self.input_tokens or 0,
                "completion_tokens": self.output_tokens or 0,
            },
        }


@dataclass
class StreamEvent:
    """流式事件。type ∈ {text, reasoning, tool_call, done, error, usage}"""
    type: str
    text: str = ""
    tool_call: Optional[ToolCall] = None
    finish_reason: str = ""
    error: str = ""
    usage: Optional[int] = None   # 服务端给的 completion_tokens（有则优先于估算）


# ───────────────────────── 通用工具 ─────────────────────────

def safe_json_obj(raw: Any) -> Dict[str, Any]:
    """arguments 统一成 dict。

    字符串走 JSON 解析；dict 直接返回；None/空 → {}；解析失败或非 dict → {}。
    失败时不抛异常：执行层拿到空参数会走 schema 校验回执，比崩掉好。
    """
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            obj = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return obj if isinstance(obj, dict) else {}
    return {}


def iter_sse(lines: Iterable[Any]) -> Iterator[Tuple[str, str]]:
    """解析 SSE 行流，产出 (event_name, data)。

    同时兼容两种上游：
      OpenAI  —— 只有 `data: {...}`，空行分隔
      Anthropic —— `event: content_block_delta` + `data: {...}` 交替
    """
    event = ""
    for raw in lines:
        if isinstance(raw, bytes):
            line = raw.decode("utf-8", "replace")
        else:
            line = str(raw or "")
        line = line.rstrip("\r\n")
        if not line:
            event = ""
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
            continue
        if line.startswith("data:"):
            yield event, line[5:].strip()


def openai_tools(tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """规整成 OpenAI Chat 的 tools 结构，丢弃非法项。"""
    out: List[Dict[str, Any]] = []
    for t in (tools or []):
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function" and isinstance(t.get("function"), dict):
            out.append(t)
        elif isinstance(t.get("function"), dict):
            out.append({"type": "function", "function": t["function"]})
    return out


def split_url(url: str) -> Tuple[str, str]:
    """拆成 (纯路径, "?query")。

    云托管 URL 常带 query（Azure 的 api-version、Google 的 alt=sse），
    用 endswith 判断路径会被 query 干扰，必须先把 query 摘出来。
    """
    path, sep, query = (url or "").partition("?")
    return path.rstrip("/"), (sep + query) if sep else ""


def text_of(content: Any) -> str:
    """content 取纯文本。字符串原样；blocks 列表只拼 type=text。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(str(p.get("text", "")))
            elif isinstance(p, str):
                parts.append(p)
        return "".join(parts)
    return str(content)


def image_blocks(content: Any) -> List[Dict[str, Any]]:
    """取出 content 里的图像 block（OpenAI 形态：{"type":"image_url","image_url":{"url":...}}）"""
    out: List[Dict[str, Any]] = []
    if isinstance(content, list):
        for p in content:
            if isinstance(p, dict) and p.get("type") in ("image_url", "image"):
                out.append(p)
    return out


# ───────────────────────── Adapter 抽象 ─────────────────────────

class Adapter(ABC):
    """一种线缆协议的翻译器。无状态，参数全部走方法入参，便于单测。"""

    protocol: str = ""
    default_base_url: str = ""
    supports_tools: bool = True

    # ── 请求构造 ──

    def build_url(self, base_url: str, model: str = "", stream: bool = False) -> str:
        raise NotImplementedError

    def build_headers(self, api_key: str,
                      extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if extra:
            headers.update({k: v for k, v in extra.items() if v})
        return headers

    def build_body(self,
                   model: str,
                   messages: List[Dict[str, Any]],
                   tools: Optional[List[Dict[str, Any]]] = None,
                   max_tokens: Optional[int] = None,
                   stream: bool = False,
                   thinking: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raise NotImplementedError

    # ── 响应解析 ──

    @abstractmethod
    def parse_response(self, data: Dict[str, Any]) -> LLMResult:
        """把上游 JSON 归一成 LLMResult。必须容忍字段缺失，不抛异常。"""

    def iter_stream(self, lines: Iterable[Any]) -> Iterator[StreamEvent]:
        """把 SSE 行流归一成 StreamEvent 序列。默认不支持 → 空流。"""
        return iter(())

    # ── 错误信息 ──

    def describe_error(self, status_code: int, text: str) -> str:
        """把 HTTP 错误转成一句可读中文。子类可覆盖。"""
        snippet = (text or "").strip()[:300]
        if status_code == 401:
            return f"{self.protocol}: 认证失败（401），检查 api_key"
        if status_code == 404:
            return f"{self.protocol}: 端点不存在（404），检查 base_url"
        if status_code == 429:
            return f"{self.protocol}: 限流或额度不足（429）"
        return f"{self.protocol}: HTTP {status_code} — {snippet}"
