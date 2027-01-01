"""OpenAI Responses API 格式适配器（/v1/responses）。

与 Chat Completions 的差异（都是结构性的，不是改名）：
  1. 消息体叫 `input`，不是 `messages`
  2. 历史里的工具调用是独立 item：`{"type":"function_call","call_id","name","arguments"}`
     工具结果是 `{"type":"function_call_output","call_id","output"}`
  3. `tools` 是扁平的（没有 `function` 包装），参数字段直接是 `parameters`
  4. `max_tokens` 叫 `max_output_tokens`
  5. 响应是 `output` 数组，文本在 `type=message` 的 `output_text` 里
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, Iterator, List, Optional

from .base import (Adapter, LLMResult, StreamEvent, ToolCall,
                   image_blocks, iter_sse, openai_tools, safe_json_obj, split_url, text_of)


class OpenAIResponsesAdapter(Adapter):
    protocol = "openai_responses"
    default_base_url = "https://api.openai.com/v1"
    supports_tools = True

    # ── 请求构造 ──

    def build_url(self, base_url: str, model: str = "", stream: bool = False) -> str:
        path, query = split_url((base_url or self.default_base_url).rstrip("/"))
        if path.endswith("/responses"):
            return path + query
        if path.endswith("/chat/completions"):
            path = path[: -len("/chat/completions")]
        return path + "/responses" + query

    def build_body(self, model: str, messages: List[Dict[str, Any]],
                   tools: Optional[List[Dict[str, Any]]] = None,
                   max_tokens: Optional[int] = None,
                   stream: bool = False,
                   thinking: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": model,
            "input": self.convert_messages(messages),
            "stream": bool(stream),
        }
        if max_tokens:
            body["max_output_tokens"] = int(max_tokens)
        conv_tools = self.convert_tools(tools)
        if conv_tools:
            body["tools"] = conv_tools
            body["tool_choice"] = "auto"
        if isinstance(thinking, dict) and thinking.get("effort"):
            body["reasoning"] = {"effort": thinking["effort"]}
        return body

    # ── 消息转换 ──

    def convert_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for m in (messages or []):
            if not isinstance(m, dict):
                continue
            role = m.get("role", "user")
            content = m.get("content")

            if role == "tool":
                out.append({
                    "type": "function_call_output",
                    "call_id": m.get("tool_call_id") or m.get("id") or "",
                    "output": text_of(content),
                })
                # function_call_output.output 只收字符串；媒体以 input_image 紧跟
                # 一条 user item 送出，元信息文本仍留在 output 里。
                if isinstance(content, list):
                    for p in content:
                        if isinstance(p, dict) and p.get("type") == "input_image":
                            out.append({"role": "user", "content": [p]})
                continue

            if role == "assistant":
                txt = text_of(content)
                if txt:
                    out.append({"role": "assistant",
                                "content": [{"type": "output_text", "text": txt}]})
                for i, tc in enumerate(m.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    name = fn.get("name") or tc.get("name") or ""
                    if not name:
                        continue
                    out.append({
                        "type": "function_call",
                        "call_id": tc.get("id") or f"call_{i}",
                        "name": name,
                        "arguments": self._args_json(fn.get("arguments", tc.get("arguments"))),
                    })
                continue

            if role == "system":
                txt = text_of(content)
                if txt:
                    out.append({"role": "system", "content": txt})
                continue

            # user（及未识别角色）
            imgs = image_blocks(content)
            if imgs:
                parts: List[Dict[str, Any]] = []
                txt = text_of(content)
                if txt:
                    parts.append({"type": "input_text", "text": txt})
                for img in imgs:
                    p = self._image_part(img)
                    if p:
                        parts.append(p)
                out.append({"role": "user", "content": parts})
            else:
                txt = text_of(content)
                if txt:
                    out.append({"role": "user", "content": txt})
        return out

    @staticmethod
    def _args_json(raw: Any) -> str:
        if isinstance(raw, str):
            return raw or "{}"
        if isinstance(raw, dict):
            try:
                return json.dumps(raw, ensure_ascii=False)
            except (TypeError, ValueError):
                return "{}"
        return "{}"

    @staticmethod
    def _image_part(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(block, dict):
            return None
        if block.get("type") == "input_image" and block.get("image_url"):
            return block
        url = ""
        iu = block.get("image_url")
        if isinstance(iu, dict):
            url = iu.get("url", "") or ""
        elif isinstance(iu, str):
            url = iu
        if not url:
            return None
        return {"type": "input_image", "image_url": url}

    def convert_tools(self, tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for t in openai_tools(tools):
            fn = t.get("function") or {}
            name = fn.get("name") or ""
            if not name:
                continue
            out.append({
                "type": "function",
                "name": name,
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
            })
        return out

    # ── 响应解析 ──

    def parse_response(self, data: Dict[str, Any]) -> LLMResult:
        output = data.get("output") or []
        texts: List[str] = []
        thinks: List[str] = []
        calls: List[ToolCall] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            it = item.get("type")
            if it == "message":
                for c in (item.get("content") or []):
                    if isinstance(c, dict) and c.get("type") in ("output_text", "text"):
                        texts.append(c.get("text") or "")
            elif it == "function_call":
                calls.append(ToolCall(
                    id=item.get("call_id") or item.get("id") or f"call_{len(calls)}",
                    name=item.get("name") or "",
                    arguments=safe_json_obj(item.get("arguments")),
                ))
            elif it == "reasoning":
                for s in (item.get("summary") or []):
                    if isinstance(s, dict) and s.get("text"):
                        thinks.append(s["text"])
                for c in (item.get("content") or []):
                    if isinstance(c, dict) and c.get("text"):
                        thinks.append(c["text"])

        usage = data.get("usage") or {}
        # Responses 协议被截断时 status=incomplete，
        # 真正原因在 incomplete_details.reason（如 max_output_tokens）。
        # 只读 status 会拿到 "incomplete"，上层归一不到 "length"。
        finish = data.get("status") or ""
        if str(finish).lower() == "incomplete":
            detail = (data.get("incomplete_details") or {}).get("reason")
            if detail:
                finish = str(detail)
        return LLMResult(
            text="".join(texts),
            tool_calls=calls,
            reasoning="".join(thinks),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            finish_reason=finish,
            raw=data,
        )

    def iter_stream(self, lines: Iterable[Any]) -> Iterator[StreamEvent]:
        """兼容两代事件名：output_text.delta（现行）与 text.delta（早期预览）。"""
        buffers: Dict[int, Dict[str, Any]] = {}
        emitted: Dict[int, ToolCall] = {}
        finish_reason = ""

        for event, payload in iter_sse(lines):
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except (TypeError, ValueError):
                continue
            etype = obj.get("type") or event

            if etype in ("response.output_text.delta", "response.text.delta",
                         "response.refusal.delta"):
                d = obj.get("delta") or ""
                if d:
                    yield StreamEvent("text", text=d)

            elif etype in ("response.reasoning_summary_text.delta",
                           "response.reasoning_text.delta"):
                d = obj.get("delta") or ""
                if d:
                    yield StreamEvent("reasoning", text=d)

            elif etype == "response.output_item.added":
                idx = obj.get("output_index", 0)
                item = obj.get("item") or {}
                if item.get("type") == "function_call":
                    buffers[idx] = {"call_id": item.get("call_id") or item.get("id") or "",
                                    "name": item.get("name") or "",
                                    "args": item.get("arguments") or ""}

            elif etype == "response.function_call_arguments.delta":
                idx = obj.get("output_index", 0)
                slot = buffers.setdefault(idx, {"call_id": "", "name": "", "args": ""})
                slot["args"] += obj.get("delta") or ""

            elif etype == "response.function_call_arguments.done":
                idx = obj.get("output_index", 0)
                slot = buffers.setdefault(idx, {"call_id": "", "name": "", "args": ""})
                if obj.get("arguments"):
                    slot["args"] = obj["arguments"]
                if obj.get("name"):
                    slot["name"] = obj["name"]
                if obj.get("call_id"):
                    slot["call_id"] = obj["call_id"]

            elif etype == "response.output_item.done":
                idx = obj.get("output_index", 0)
                item = obj.get("item") or {}
                if item.get("type") == "function_call":
                    call = ToolCall(
                        id=item.get("call_id") or item.get("id") or f"call_{idx}",
                        name=item.get("name") or "",
                        arguments=safe_json_obj(item.get("arguments")),
                    )
                    emitted[idx] = call
                    yield StreamEvent("tool_call", tool_call=call)

            elif etype in ("response.completed", "response.incomplete"):
                resp = obj.get("response") or {}
                # 兜底：流里漏了 output_item.done 时，从最终响应补齐工具调用
                for i, call in enumerate(self.parse_response(resp).tool_calls):
                    if i not in emitted:
                        yield StreamEvent("tool_call", tool_call=call)
                # 截断信号：incomplete 时真正原因在 incomplete_details.reason
                finish_reason = resp.get("status") or ""
                if str(finish_reason).lower() == "incomplete":
                    detail = (resp.get("incomplete_details") or {}).get("reason")
                    if detail:
                        finish_reason = str(detail)
                yield StreamEvent("done", finish_reason=finish_reason)
                return

            elif etype in ("error", "response.failed"):
                err = obj.get("error") or (obj.get("response") or {}).get("error") or {}
                yield StreamEvent("error", error=str(err.get("message") or err or "unknown"))
                return

        # 事件流没给 completed 时，用已累积的 buffer 收尾
        for idx in sorted(buffers):
            if idx in emitted:
                continue
            slot = buffers[idx]
            if slot.get("name"):
                yield StreamEvent("tool_call", tool_call=ToolCall(
                    id=slot.get("call_id") or f"call_{idx}",
                    name=slot["name"],
                    arguments=safe_json_obj(slot.get("args")),
                ))
        yield StreamEvent("done", finish_reason=finish_reason)

    def describe_error(self, status_code: int, text: str) -> str:
        msg = ""
        try:
            obj = json.loads(text)
            msg = ((obj.get("error") or {}).get("message")) or ""
        except (TypeError, ValueError):
            msg = (text or "")[:300]
        if status_code == 401:
            return "openai_responses: 认证失败（401），检查 api_key"
        if status_code == 404:
            return ("openai_responses: 端点不存在（404）。该格式需要 /v1/responses，"
                    "很多兼容网关没有实现，可改用 openai_chat")
        return f"openai_responses: HTTP {status_code} — {msg or (text or '')[:200]}"
