"""Gemini generateContent 格式适配器。

结构差异：
  1. 没有 system 角色，顶层 `systemInstruction.parts`
  2. role 只有 user / model，且必须严格交替
  3. 工具调用是 parts 里的 `functionCall`，结果回传是 `functionResponse`
     —— 用函数名定位而不是 id，所以要从历史里反查 id→name
  4. `max_tokens` 叫 `generationConfig.maxOutputTokens`

任何上游只要说这个格式（官方 Gemini、Vertex AI、兼容网关），改 base_url 即可。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from .base import (Adapter, LLMResult, StreamEvent, ToolCall,
                   image_blocks, iter_sse, openai_tools, safe_json_obj, split_url, text_of)


class GoogleAdapter(Adapter):
    protocol = "google"
    default_base_url = "https://generativelanguage.googleapis.com/v1beta"
    supports_tools = True

    # ── 请求构造 ──

    def build_url(self, base_url: str, model: str = "", stream: bool = False) -> str:
        path, _query = split_url((base_url or self.default_base_url).rstrip("/"))
        # 填了 .../v1beta/openai（OpenAI 兼容口）时回退到原生口
        if path.endswith("/openai"):
            path = path[: -len("/openai")]
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        # 已经带了动作（:generateContent）就替换动作，不能重复拼
        if path.endswith(":generateContent") or path.endswith(":streamGenerateContent"):
            return f"{path.rsplit(':', 1)[0]}:{action}"
        # Vertex AI 形态的 base_url 已含完整 /models/<name>，只补动作
        if "/models/" in path:
            return f"{path}:{action}"
        return f"{path}/models/{model}:{action}"

    def build_headers(self, api_key: str,
                      extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            # 官方 Gemini 用 x-goog-api-key；Vertex 走 OAuth 时应由 extra 传 Authorization
            headers["x-goog-api-key"] = api_key
        if extra:
            headers.update({k: v for k, v in extra.items() if v})
        return headers

    def build_body(self, model: str, messages: List[Dict[str, Any]],
                   tools: Optional[List[Dict[str, Any]]] = None,
                   max_tokens: Optional[int] = None,
                   stream: bool = False,
                   thinking: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        system_text, contents = self.convert_messages(messages)
        body: Dict[str, Any] = {"contents": contents}
        if system_text:
            body["systemInstruction"] = {"parts": [{"text": system_text}]}
        conv_tools = self.convert_tools(tools)
        if conv_tools:
            body["tools"] = conv_tools
            body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}

        gen: Dict[str, Any] = {}
        if max_tokens:
            gen["maxOutputTokens"] = int(max_tokens)
        if isinstance(thinking, dict) and thinking.get("thinkingBudget") is not None:
            gen["thinkingConfig"] = {"thinkingBudget": int(thinking["thinkingBudget"])}
        if gen:
            body["generationConfig"] = gen
        return body

    # ── 消息转换 ──

    def convert_messages(self, messages: List[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
        id_to_name = self._id_name_map(messages)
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
                call_id = m.get("tool_call_id") or m.get("id") or ""
                name = m.get("name") or id_to_name.get(call_id) or "tool"
                parts = [{"functionResponse": {
                    "name": name,
                    "response": {"result": text_of(content)},
                }}]
                # Gemini 的 functionResponse 只能带 JSON；媒体按 inlineData 紧跟在
                # 同一条 user 消息的 parts 里，避免被拍平成文本丢掉。
                if isinstance(content, list):
                    for p in content:
                        if (isinstance(p, dict) and p.get("type") == "inlineData"
                                and isinstance(p.get("inlineData"), dict)):
                            parts.append({"inlineData": p["inlineData"]})
                self._push(out, "user", parts)
                continue

            parts: List[Dict[str, Any]] = []
            txt = text_of(content)
            if txt:
                parts.append({"text": txt})
            for img in image_blocks(content):
                p = self._image_part(img)
                if p:
                    parts.append(p)

            if role == "assistant":
                for tc in (m.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    name = fn.get("name") or tc.get("name") or ""
                    if not name:
                        continue
                    parts.append({"functionCall": {
                        "name": name,
                        "args": safe_json_obj(fn.get("arguments", tc.get("arguments"))),
                    }})
                if parts:
                    self._push(out, "model", parts)
            else:
                if parts:
                    self._push(out, "user", parts)

        return "\n\n".join(system_parts), out

    @staticmethod
    def _id_name_map(messages: List[Dict[str, Any]]) -> Dict[str, str]:
        """tool_call_id → function name。Gemini 回传结果只认 name。"""
        mapping: Dict[str, str] = {}
        for m in (messages or []):
            if not isinstance(m, dict):
                continue
            for tc in (m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                name = fn.get("name") or tc.get("name") or ""
                cid = tc.get("id") or ""
                if cid and name:
                    mapping[cid] = name
        return mapping

    @staticmethod
    def _push(out: List[Dict[str, Any]], role: str, parts: List[Dict[str, Any]]) -> None:
        """user/model 严格交替：连续同角色合并进同一条。"""
        if out and out[-1]["role"] == role:
            out[-1]["parts"].extend(parts)
        else:
            out.append({"role": role, "parts": list(parts)})

    @staticmethod
    def _image_part(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(block, dict):
            return None
        if block.get("type") == "image" and isinstance(block.get("inlineData"), dict):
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
            mime = head[5:].split(";")[0] or "image/png"
            return {"inlineData": {"mimeType": mime, "data": data}}
        # 原生格式不吃 http 图片 URL；明确传 fileData 让上游报错，而不是静默丢图
        return {"fileData": {"mimeType": "image/*", "fileUri": url}}

    def convert_tools(self, tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        decls: List[Dict[str, Any]] = []
        for t in openai_tools(tools):
            fn = t.get("function") or {}
            name = fn.get("name") or ""
            if not name:
                continue
            decls.append({
                "name": name,
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
            })
        return [{"functionDeclarations": decls}] if decls else []

    # ── 响应解析 ──

    def parse_response(self, data: Dict[str, Any]) -> LLMResult:
        cands = data.get("candidates") or []
        usage = data.get("usageMetadata") or {}
        if not cands:
            fb = (data.get("promptFeedback") or {}).get("blockReason")
            return LLMResult(finish_reason=str(fb or ""), raw=data)

        cand = cands[0]
        parts = (cand.get("content") or {}).get("parts") or []
        texts: List[str] = []
        thinks: List[str] = []
        calls: List[ToolCall] = []
        for p in parts:
            if not isinstance(p, dict):
                continue
            if p.get("thought") and p.get("text"):
                thinks.append(p["text"])
                continue
            if p.get("text"):
                texts.append(p["text"])
            fc = p.get("functionCall")
            if isinstance(fc, dict):
                calls.append(ToolCall(
                    id=f"call_{len(calls)}",
                    name=fc.get("name") or "",
                    arguments=safe_json_obj(fc.get("args")),
                ))

        return LLMResult(
            text="".join(texts),
            tool_calls=calls,
            reasoning="".join(thinks),
            input_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            finish_reason=cand.get("finishReason") or "",
            raw=data,
        )

    def iter_stream(self, lines: Iterable[Any]) -> Iterator[StreamEvent]:
        seen_calls = set()
        finish_reason = ""
        for _event, payload in iter_sse(lines):
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except (TypeError, ValueError):
                continue
            cands = obj.get("candidates") or []
            if not cands:
                continue
            # 截断信号：finishReason=MAX_TOKENS 表示撞到 max_tokens 上限。
            # 收不到的话上层无法区分「正常说完」和「说到一半被砍」。
            fr = cands[0].get("finishReason")
            if fr:
                finish_reason = str(fr)
            parts = (cands[0].get("content") or {}).get("parts") or []
            for p in parts:
                if not isinstance(p, dict):
                    continue
                if p.get("thought") and p.get("text"):
                    yield StreamEvent("reasoning", text=p["text"])
                    continue
                if p.get("text"):
                    yield StreamEvent("text", text=p["text"])
                fc = p.get("functionCall")
                if isinstance(fc, dict):
                    args = safe_json_obj(fc.get("args"))
                    key = (fc.get("name") or "", json.dumps(args, sort_keys=True, ensure_ascii=False))
                    if key in seen_calls:      # 流式里 functionCall 可能重复下发
                        continue
                    seen_calls.add(key)
                    yield StreamEvent("tool_call", tool_call=ToolCall(
                        id=f"call_{len(seen_calls) - 1}",
                        name=fc.get("name") or "",
                        arguments=args,
                    ))
        yield StreamEvent("done", finish_reason=finish_reason)

    def describe_error(self, status_code: int, text: str) -> str:
        msg = ""
        try:
            obj = json.loads(text)
            msg = ((obj.get("error") or {}).get("message")) or ""
        except (TypeError, ValueError):
            msg = (text or "")[:300]
        if status_code == 400 and "API key not valid" in msg:
            return "google: API key 无效（400），检查 api_key"
        if status_code == 403:
            return f"google: 权限不足或未开通（403）— {msg[:160]}"
        if status_code == 404:
            return "google: 模型或端点不存在（404），检查 base_url 与 model 名"
        return f"google: HTTP {status_code} — {msg or (text or '')[:200]}"
