"""Anthropic Messages API 适配器。

与 OpenAI 的三处结构性差异（这也是之前 provider_router 转换残缺的地方）：
  1. system 不在 messages 里，是顶层 `system` 字段
  2. 工具调用是 content block：assistant 侧 `tool_use`，user 侧 `tool_result`
     且 tool_result 必须放在紧随 tool_use 的 user 消息里，并行调用要合并成一条
  3. `max_tokens` 必填，缺了直接 400
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from .base import (Adapter, LLMResult, StreamEvent, ToolCall,
                   image_blocks, iter_sse, openai_tools, safe_json_obj, split_url, text_of)


class AnthropicAdapter(Adapter):
    protocol = "anthropic"
    default_base_url = "https://api.anthropic.com/v1"
    supports_tools = True

    API_VERSION = "2023-06-01"
    DEFAULT_MAX_TOKENS = 4096   # Anthropic 硬性必填，未配置时用这个兜底

    # ── 请求构造 ──

    def build_url(self, base_url: str, model: str = "", stream: bool = False) -> str:
        path, query = split_url((base_url or self.default_base_url).rstrip("/"))
        if path.endswith("/messages"):
            return path + query
        return path + "/messages" + query

    def build_headers(self, api_key: str,
                      extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "anthropic-version": self.API_VERSION,
        }
        if api_key:
            # 官方只认 x-api-key。需要 Bearer 的兼容网关由调用方通过 extra 传
            headers["x-api-key"] = api_key
        if extra:
            headers.update({k: v for k, v in extra.items() if v})
        return headers

    def build_body(self, model: str, messages: List[Dict[str, Any]],
                   tools: Optional[List[Dict[str, Any]]] = None,
                   max_tokens: Optional[int] = None,
                   stream: bool = False,
                   thinking: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        system_text, converted = self.convert_messages(messages)
        body: Dict[str, Any] = {
            "model": model,
            "messages": converted,
            "max_tokens": int(max_tokens) if max_tokens else self.DEFAULT_MAX_TOKENS,
            "stream": bool(stream),
        }
        if system_text:
            body["system"] = system_text
        conv_tools = self.convert_tools(tools)
        if conv_tools:
            body["tools"] = conv_tools
            body["tool_choice"] = {"type": "auto"}
        # 只认 Anthropic 原生形态，不把 OpenAI 的 reasoning_effort 硬塞进来
        if isinstance(thinking, dict) and thinking.get("type") == "enabled":
            body["thinking"] = thinking
        return body

    # ── 消息转换 ──

    def convert_messages(self, messages: List[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
        """返回 (system 文本, anthropic messages)。连续同角色会自动合并。"""
        system_parts: List[str] = []
        out: List[Dict[str, Any]] = []

        for m in (messages or []):
            if not isinstance(m, dict):
                continue
            role = m.get("role", "user")
            content = m.get("content")

            if role == "system":
                t = text_of(content)
                if t:
                    system_parts.append(t)
                continue

            if role == "tool":
                txt = text_of(content)
                blocks: List[Dict[str, Any]] = []
                if txt:
                    blocks.append({"type": "text", "text": txt})
                # read 多模态回传按 Anthropic 原生形态落在 tool_result.content 里，
                # 不能再像纯文本那样只取 text_of，否则图片会被静默丢掉。
                if isinstance(content, list):
                    for p in content:
                        if (isinstance(p, dict) and p.get("type") == "image"
                                and isinstance(p.get("source"), dict)):
                            blocks.append(p)
                block = {
                    "type": "tool_result",
                    "tool_use_id": m.get("tool_call_id") or m.get("id") or "",
                    "content": blocks if len(blocks) > 1 else (txt or []),
                }
                self._push(out, "user", [block])
                continue

            blocks: List[Dict[str, Any]] = []
            txt = text_of(content)
            if txt:
                blocks.append({"type": "text", "text": txt})
            for img in image_blocks(content):
                b = self._image_block(img)
                if b:
                    blocks.append(b)

            if role == "assistant":
                for i, tc in enumerate(m.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    name = fn.get("name") or tc.get("name") or ""
                    if not name:
                        continue
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id") or f"toolu_{i}",
                        "name": name,
                        "input": safe_json_obj(fn.get("arguments", tc.get("arguments"))),
                    })
                if blocks:
                    self._push(out, "assistant", blocks)
            else:
                if blocks:
                    self._push(out, "user", blocks)

        return "\n\n".join(system_parts), out

    @staticmethod
    def _push(out: List[Dict[str, Any]], role: str, blocks: List[Dict[str, Any]]) -> None:
        """连续同角色合并：并行 tool_result 必须落进同一条 user 消息。"""
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    @staticmethod
    def _image_block(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """OpenAI image_url → Anthropic image.source。data: URL 转 base64 source。"""
        if not isinstance(block, dict):
            return None
        if block.get("type") == "image" and isinstance(block.get("source"), dict):
            return block
        url = ""
        iu = block.get("image_url")
        if isinstance(iu, dict):
            url = iu.get("url", "") or ""
        elif isinstance(iu, str):
            url = iu
        if not url:
            return None
        if url.startswith("data:"):
            head, _, data = url.partition(",")
            media = head[5:].split(";")[0] or "image/png"
            return {"type": "image",
                    "source": {"type": "base64", "media_type": media, "data": data}}
        return {"type": "image", "source": {"type": "url", "url": url}}

    def convert_tools(self, tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for t in openai_tools(tools):
            fn = t.get("function") or {}
            name = fn.get("name") or ""
            if not name:
                continue
            out.append({
                "name": name,
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            })
        return out

    # ── 响应解析 ──

    def parse_response(self, data: Dict[str, Any]) -> LLMResult:
        blocks = data.get("content") or []
        texts: List[str] = []
        thinks: List[str] = []
        calls: List[ToolCall] = []
        for b in blocks:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text":
                texts.append(b.get("text") or "")
            elif bt == "tool_use":
                calls.append(ToolCall(
                    id=b.get("id") or f"call_{len(calls)}",
                    name=b.get("name") or "",
                    arguments=safe_json_obj(b.get("input")),
                ))
            elif bt == "thinking":
                thinks.append(b.get("thinking") or "")
        usage = data.get("usage") or {}
        return LLMResult(
            text="".join(texts),
            tool_calls=calls,
            reasoning="".join(thinks),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            finish_reason=data.get("stop_reason") or "",
            raw=data,
        )

    def iter_stream(self, lines: Iterable[Any]) -> Iterator[StreamEvent]:
        blocks: Dict[int, Dict[str, Any]] = {}
        finish_reason = ""
        for event, payload in iter_sse(lines):
            if not payload:
                continue
            try:
                obj = json.loads(payload)
            except (TypeError, ValueError):
                continue
            etype = obj.get("type") or event

            if etype == "content_block_start":
                idx = obj.get("index", 0)
                cb = obj.get("content_block") or {}
                blocks[idx] = {
                    "kind": cb.get("type"),
                    "id": cb.get("id", ""),
                    "name": cb.get("name", ""),
                    "json": json.dumps(cb["input"], ensure_ascii=False) if cb.get("input") else "",
                }
                if cb.get("text"):
                    yield StreamEvent("text", text=cb["text"])

            elif etype == "content_block_delta":
                idx = obj.get("index", 0)
                slot = blocks.setdefault(idx, {"kind": "text", "id": "", "name": "", "json": ""})
                d = obj.get("delta") or {}
                dt = d.get("type")
                if dt == "text_delta" and d.get("text"):
                    yield StreamEvent("text", text=d["text"])
                elif dt == "input_json_delta":
                    slot["json"] += d.get("partial_json") or ""
                elif dt == "thinking_delta" and d.get("thinking"):
                    yield StreamEvent("reasoning", text=d["thinking"])

            elif etype == "content_block_stop":
                idx = obj.get("index", 0)
                slot = blocks.get(idx)
                if slot and slot.get("kind") == "tool_use":
                    yield StreamEvent("tool_call", tool_call=ToolCall(
                        id=slot.get("id") or f"call_{idx}",
                        name=slot.get("name") or "",
                        arguments=safe_json_obj(slot.get("json")),
                    ))

            elif etype == "error":
                err = obj.get("error") or {}
                yield StreamEvent("error", error=str(err.get("message") or err))
                return

            elif etype == "message_delta":
                # 结束原因在 message_delta.delta.stop_reason（content_block 阶段没有）。
                # max_tokens 表示撞上限被截断 —— 不收的话上层无法区分正常结束与截断。
                sd = obj.get("delta") or {}
                sr = sd.get("stop_reason")
                if sr:
                    finish_reason = str(sr)

            elif etype == "message_stop":
                yield StreamEvent("done", finish_reason=finish_reason)
                return

        yield StreamEvent("done", finish_reason=finish_reason)

    def describe_error(self, status_code: int, text: str) -> str:
        msg = ""
        try:
            obj = json.loads(text)
            msg = (obj.get("error") or {}).get("message") or ""
        except (TypeError, ValueError):
            msg = (text or "")[:300]
        if status_code == 401:
            return "anthropic: 认证失败（401），检查 api_key（走 x-api-key 头）"
        if status_code == 404:
            return "anthropic: 端点不存在（404），base_url 应为 https://api.anthropic.com/v1"
        if status_code == 429:
            return "anthropic: 限流或额度不足（429）"
        return f"anthropic: HTTP {status_code} — {msg or (text or '')[:200]}"
