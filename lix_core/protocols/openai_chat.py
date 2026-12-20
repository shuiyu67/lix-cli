"""OpenAI Chat Completions 适配器 —— 现有行为的等价封装。

这个适配器的唯一职责是把 model_conn.py 里现存的内联逻辑抽成可比对的形式，
语义必须与改造前逐键一致，不得引入任何"改进"。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, Iterator, List, Optional

from .base import (Adapter, LLMResult, StreamEvent, ToolCall,
                   iter_sse, openai_tools, safe_json_obj, split_url)


class OpenAIChatAdapter(Adapter):
    protocol = "openai_chat"
    default_base_url = "https://api.openai.com/v1"
    supports_tools = True

    def build_url(self, base_url: str, model: str = "", stream: bool = False) -> str:
        url = (base_url or self.default_base_url).rstrip("/")
        path, query = split_url(url)
        if path.endswith("/chat/completions"):
            return path + query          # Azure 一类带 api-version 的地址原样保留
        return path + "/chat/completions" + query

    def build_headers(self, api_key: str,
                      extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        # Azure 一类的云托管靠 extra 传 api-key，此时不该再带 Authorization
        headers = super().build_headers(api_key, extra)
        if extra and any(k.lower() == "api-key" for k in extra):
            headers.pop("Authorization", None)
        return headers

    def build_body(self, model: str, messages: List[Dict[str, Any]],
                   tools: Optional[List[Dict[str, Any]]] = None,
                   max_tokens: Optional[int] = None,
                   stream: bool = False,
                   thinking: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": bool(stream),
        }
        if max_tokens:
            body["max_tokens"] = int(max_tokens)
        pure = openai_tools(tools)
        if pure:
            body["tools"] = pure
            body["tool_choice"] = "auto"
        if thinking:
            body.update(thinking)
        return body

    def parse_response(self, data: Dict[str, Any]) -> LLMResult:
        choices = data.get("choices") or []
        if not choices:
            return LLMResult(raw=data)
        msg = choices[0].get("message") or {}
        usage = data.get("usage") or {}
        calls: List[ToolCall] = []
        for tc in (msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            calls.append(ToolCall(
                id=tc.get("id") or f"call_{len(calls)}",
                name=fn.get("name", ""),
                arguments=safe_json_obj(fn.get("arguments")),
            ))
        return LLMResult(
            text=msg.get("content") or "",
            tool_calls=calls,
            reasoning=str(msg.get("reasoning_content") or msg.get("reasoning") or ""),
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            finish_reason=choices[0].get("finish_reason") or "",
            raw=data,
        )

    def iter_stream(self, lines: Iterable[Any]) -> Iterator[StreamEvent]:
        acc: Dict[int, Dict[str, str]] = {}
        finish_reason = ""
        for _event, payload in iter_sse(lines):
            if payload == "":
                continue
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except (TypeError, ValueError):
                continue
            # 有些端点（DeepSeek 等）在结尾 chunk 带 usage，
            # 这时哪怕没有 choices 也要先读它，用于校准字符→token 的估算比率。
            u = obj.get("usage")
            if isinstance(u, dict) and u.get("completion_tokens"):
                try:
                    yield StreamEvent("usage", usage=int(u["completion_tokens"]))
                except (TypeError, ValueError):
                    pass
            choices = obj.get("choices") or []
            if not choices:
                continue
            # 截断信号：finish_reason=length 表示撞到 max_tokens 上限。
            # 不收的话上层无法区分「正常说完」和「说到一半被砍」。
            fr = choices[0].get("finish_reason")
            if fr:
                finish_reason = str(fr)
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                yield StreamEvent("text", text=piece)
            rsn = delta.get("reasoning_content") or delta.get("reasoning")
            if rsn:
                yield StreamEvent("reasoning", text=str(rsn))
            for tc in (delta.get("tool_calls") or []):
                idx = tc.get("index", 0)
                slot = acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]

        for i in sorted(acc):
            slot = acc[i]
            yield StreamEvent("tool_call", tool_call=ToolCall(
                id=slot["id"] or f"call_{i}",
                name=slot["name"],
                arguments=safe_json_obj(slot["arguments"]),
            ))
        yield StreamEvent("done", finish_reason=finish_reason)
