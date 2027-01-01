"""线缆协议格式层测试。

覆盖三件事：
  1. 格式翻译是否正确（消息 / 工具 / 图片 / URL / header）
  2. 响应与 SSE 解析是否归一（统一成 dict arguments）
  3. ModelConnection 真发 HTTP 走通四种格式（本地 mock server，不触外网）
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lix_core.protocols import (available, get_adapter, normalize_protocol)
from lix_core.protocols.base import safe_json_obj, split_url


# ══════════════════════ 注册表与别名 ══════════════════════

def test_all_four_formats_registered():
    assert set(available()) == {"openai_chat", "openai_responses", "anthropic", "google"}


@pytest.mark.parametrize("alias,expected", [
    ("", "openai_chat"),
    ("openai", "openai_chat"),
    ("azure", "openai_chat"),
    ("bedrock", "openai_chat"),
    ("oneapi", "openai_chat"),
    ("litellm", "openai_chat"),
    ("responses", "openai_responses"),
    ("claude", "anthropic"),
    ("gemini", "google"),
    ("vertex", "google"),
    ("完全没听过的东西", "openai_chat"),
])
def test_alias_normalization(alias, expected):
    assert normalize_protocol(alias) == expected


def test_unknown_protocol_falls_back():
    assert get_adapter("no-such-format").protocol == "openai_chat"


# ══════════════════════ 通用工具 ══════════════════════

def test_safe_json_obj():
    assert safe_json_obj('{"a": 1}') == {"a": 1}
    assert safe_json_obj({"a": 1}) == {"a": 1}
    assert safe_json_obj("") == {}
    assert safe_json_obj(None) == {}
    assert safe_json_obj("不是 json") == {}
    assert safe_json_obj("[1,2]") == {}      # 非 dict 一律给空


def test_split_url_keeps_query():
    assert split_url("https://x/v1?k=1") == ("https://x/v1", "?k=1")
    assert split_url("https://x/v1/") == ("https://x/v1", "")


# ══════════════════════ URL 拼接（含云托管带 query） ══════════════════════

def test_openai_chat_url_variants():
    a = get_adapter("openai_chat")
    assert a.build_url("https://api.openai.com/v1") == "https://api.openai.com/v1/chat/completions"
    assert (a.build_url("https://api.openai.com/v1/chat/completions")
            == "https://api.openai.com/v1/chat/completions")
    azure = ("https://demo.openai.azure.com/openai/deployments/gpt4o"
             "/chat/completions?api-version=2024-10-21")
    assert a.build_url(azure) == azure      # 带 query 不得重复拼路径


def test_anthropic_url_variants():
    a = get_adapter("anthropic")
    assert a.build_url("https://api.anthropic.com/v1") == "https://api.anthropic.com/v1/messages"
    assert (a.build_url("https://api.anthropic.com/v1/messages?beta=1")
            == "https://api.anthropic.com/v1/messages?beta=1")


def test_responses_url_variants():
    a = get_adapter("openai_responses")
    assert a.build_url("https://api.openai.com/v1") == "https://api.openai.com/v1/responses"
    assert a.build_url("https://api.openai.com/v1/chat/completions") == "https://api.openai.com/v1/responses"


def test_google_url_variants():
    a = get_adapter("google")
    assert (a.build_url("https://generativelanguage.googleapis.com/v1beta", "m1")
            == "https://generativelanguage.googleapis.com/v1beta/models/m1:generateContent")
    assert (a.build_url("https://generativelanguage.googleapis.com/v1beta", "m1", stream=True)
            == "https://generativelanguage.googleapis.com/v1beta/models/m1:streamGenerateContent?alt=sse")
    # 已带动作时替换，不重复拼
    assert (a.build_url("https://x/v1beta/models/m1:generateContent", "m1", stream=True)
            == "https://x/v1beta/models/m1:streamGenerateContent?alt=sse")
    # Vertex 全路径
    assert (a.build_url("https://us-central1-aiplatform.googleapis.com/v1/projects/p"
                        "/locations/l/publishers/google/models/m1")
            == "https://us-central1-aiplatform.googleapis.com/v1/projects/p"
               "/locations/l/publishers/google/models/m1:generateContent")


# ══════════════════════ header 差异 ══════════════════════

def test_headers_per_format():
    assert get_adapter("openai_chat").build_headers("k")["Authorization"] == "Bearer k"
    assert get_adapter("openai_responses").build_headers("k")["Authorization"] == "Bearer k"
    anth = get_adapter("anthropic").build_headers("k")
    assert anth["x-api-key"] == "k" and anth["anthropic-version"]
    assert "Authorization" not in anth
    assert get_adapter("google").build_headers("k")["x-goog-api-key"] == "k"


def test_api_key_header_overrides_bearer():
    h = get_adapter("openai_chat").build_headers("k", {"api-key": "az"})
    assert h["api-key"] == "az" and "Authorization" not in h


# ══════════════════════ 消息转换 ══════════════════════

HIST = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "问题"},
    {"role": "assistant", "content": "调用",
     "tool_calls": [
         {"id": "c1", "type": "function", "function": {"name": "f1", "arguments": '{"a":1}'}},
         {"id": "c2", "type": "function", "function": {"name": "f2", "arguments": "{}"}},
     ]},
    {"role": "tool", "tool_call_id": "c1", "content": "R1"},
    {"role": "tool", "tool_call_id": "c2", "content": "R2"},
]
TOOLS = [{"type": "function", "function": {
    "name": "f1", "description": "d", "parameters": {"type": "object", "properties": {}}}}]


def test_anthropic_messages_pairing():
    body = get_adapter("anthropic").build_body("m", HIST, tools=TOOLS, max_tokens=100)
    assert body["system"] == "sys"
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "user"], roles
    assistant = body["messages"][1]["content"]
    assert [b["type"] for b in assistant] == ["text", "tool_use", "tool_use"]
    assert assistant[1]["input"] == {"a": 1}
    # 两个并行 tool_result 必须并进同一条 user
    results = body["messages"][2]["content"]
    assert [b["tool_use_id"] for b in results] == ["c1", "c2"]
    assert body["tools"][0]["input_schema"] == {"type": "object", "properties": {}}
    assert body["max_tokens"] == 100


def test_anthropic_max_tokens_has_default():
    body = get_adapter("anthropic").build_body("m", [{"role": "user", "content": "x"}])
    assert body["max_tokens"] > 0      # Anthropic 必填，不能缺


def test_google_messages_pairing():
    body = get_adapter("google").build_body("m", HIST, tools=TOOLS, max_tokens=64)
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    model_parts = body["contents"][1]["parts"]
    assert model_parts[1]["functionCall"]["args"] == {"a": 1}
    # functionResponse 只认 name，必须从 id 反查
    resp = body["contents"][2]["parts"]
    assert [p["functionResponse"]["name"] for p in resp] == ["f1", "f2"]
    assert body["tools"][0]["functionDeclarations"][0]["name"] == "f1"
    assert body["generationConfig"]["maxOutputTokens"] == 64


def test_responses_input_items():
    body = get_adapter("openai_responses").build_body("m", HIST, tools=TOOLS, max_tokens=32)
    kinds = [x.get("type") or x.get("role") for x in body["input"]]
    assert kinds == ["system", "user", "assistant", "function_call", "function_call",
                     "function_call_output", "function_call_output"]
    assert body["input"][3]["call_id"] == "c1"
    assert json.loads(body["input"][3]["arguments"]) == {"a": 1}
    assert body["tools"][0]["type"] == "function" and "function" not in body["tools"][0]
    assert body["max_output_tokens"] == 32


@pytest.mark.parametrize("proto", ["anthropic", "google", "openai_responses"])
def test_image_block_conversion(proto):
    """多模态图片不能像旧实现那样被拍平成纯文本丢掉。"""
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "看图"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]}]
    body = get_adapter(proto).build_body("m", msgs)
    dumped = json.dumps(body, ensure_ascii=False)
    assert "QUJD" in dumped, f"{proto} 把图片丢了"
    assert "看图" in dumped


@pytest.mark.parametrize("proto,media_part", [
    ("openai_chat", {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}),
    ("anthropic", {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}),
    ("google", {"type": "inlineData", "inlineData": {"mimeType": "image/png", "data": "QUJD"}}),
    ("openai_responses", {"type": "input_image", "image_url": "data:image/png;base64,QUJD"}),
])
def test_tool_result_media_kept_in_request_body(proto, media_part):
    """read 回传的媒体放在 role=tool 消息里，发请求前不能被拍平成纯文本。"""
    msgs = [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "file_manager", "arguments": '{"operation":"read","path":"a.png"}'}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": [{"type": "text", "text": "[文件元信息]\n文件名: a.png"}, media_part]},
    ]
    body = get_adapter(proto).build_body("m", msgs)
    dumped = json.dumps(body, ensure_ascii=False)
    assert "QUJD" in dumped, f"{proto} 把工具结果里的图片丢了"
    assert "[文件元信息]" in dumped and "文件名: a.png" in dumped


# ══════════════════════ 响应解析 ══════════════════════

def test_parse_anthropic():
    r = get_adapter("anthropic").parse_response({
        "content": [{"type": "text", "text": "hi"},
                    {"type": "tool_use", "id": "t1", "name": "f", "input": {"x": 2}}],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 5, "output_tokens": 3},
    })
    assert r.text == "hi"
    assert r.tool_calls[0].arguments == {"x": 2}
    assert r.input_tokens == 5 and r.finish_reason == "tool_use"


def test_parse_google():
    r = get_adapter("google").parse_response({
        "candidates": [{"content": {"parts": [
            {"text": "hi"}, {"functionCall": {"name": "f", "args": {"x": 2}}}]},
            "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 3},
    })
    assert r.text == "hi"
    assert r.tool_calls[0].name == "f" and r.tool_calls[0].arguments == {"x": 2}


def test_parse_responses():
    r = get_adapter("openai_responses").parse_response({
        "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": "hi"}]},
                   {"type": "function_call", "call_id": "c1", "name": "f",
                    "arguments": '{"x": 2}'}],
        "usage": {"input_tokens": 5, "output_tokens": 3}, "status": "completed",
    })
    assert r.text == "hi"
    assert r.tool_calls[0].id == "c1" and r.tool_calls[0].arguments == {"x": 2}


def test_parse_tolerates_garbage():
    for proto in available():
        r = get_adapter(proto).parse_response({})
        assert r.text == "" and r.tool_calls == []


# ══════════════════════ 流式解析 ══════════════════════

def test_stream_openai_chat():
    frames = ['data: {"choices":[{"delta":{"content":"a"}}]}', "",
              'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1",'
              '"function":{"name":"f","arguments":"{\\"k\\""}}]}}]}', "",
              'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
              '"function":{"arguments":":1}"}}]}}]}', "",
              "data: [DONE]", ""]
    evs = list(get_adapter("openai_chat").iter_stream(frames))
    assert [e.type for e in evs] == ["text", "tool_call", "done"]
    assert evs[1].tool_call.arguments == {"k": 1}


def test_stream_anthropic():
    frames = ["event: content_block_start",
              'data: {"type":"content_block_start","index":0,'
              '"content_block":{"type":"tool_use","id":"t1","name":"f","input":{}}}', "",
              "event: content_block_delta",
              'data: {"type":"content_block_delta","index":0,'
              '"delta":{"type":"input_json_delta","partial_json":"{\\"k\\":1}"}}', "",
              "event: content_block_stop",
              'data: {"type":"content_block_stop","index":0}', "",
              "event: message_stop", 'data: {"type":"message_stop"}', ""]
    evs = list(get_adapter("anthropic").iter_stream(frames))
    assert [e.type for e in evs] == ["tool_call", "done"]
    assert evs[0].tool_call.arguments == {"k": 1}


def test_stream_google_dedupes_function_call():
    frame = ('data: {"candidates":[{"content":{"parts":'
             '[{"functionCall":{"name":"f","args":{"k":1}}}]}}]}')
    evs = list(get_adapter("google").iter_stream([frame, "", frame, ""]))
    assert sum(1 for e in evs if e.type == "tool_call") == 1


def test_stream_responses():
    frames = ["event: response.output_text.delta",
              'data: {"type":"response.output_text.delta","delta":"a"}', "",
              "event: response.output_item.done",
              'data: {"type":"response.output_item.done","output_index":1,'
              '"item":{"type":"function_call","call_id":"c1","name":"f","arguments":"{\\"k\\":1}"}}', "",
              "event: response.completed",
              'data: {"type":"response.completed","response":{"output":[]}}', ""]
    evs = list(get_adapter("openai_responses").iter_stream(frames))
    assert [e.type for e in evs] == ["text", "tool_call", "done"]
    assert evs[1].tool_call.arguments == {"k": 1}


# ══════════════════════ mock server 全链路 ══════════════════════

RECEIVED = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        RECEIVED.append({"path": self.path, "headers": dict(self.headers), "body": body})
        path = self.path
        # Gemini 的流式由 URL 动作决定，body 里没有 stream 字段
        stream = bool(body.get("stream")) or "streamGenerateContent" in path

        if path.endswith("/chat/completions"):
            chunk = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1",
                 "function": {"name": "calc", "arguments": '{"expr": "1+1"}'}}]}}]}
            final = {"choices": [{"message": {"content": "", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "calc", "arguments": '{"expr": "1+1"}'}}]},
                "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 9}}
            frames = [("", chunk)]
        elif path.endswith("/messages"):
            chunk = {"type": "content_block_start", "index": 0,
                     "content_block": {"type": "tool_use", "id": "t1", "name": "calc", "input": {}}}
            final = {"content": [{"type": "tool_use", "id": "t1", "name": "calc",
                                  "input": {"expr": "1+1"}}],
                     "stop_reason": "tool_use", "usage": {"input_tokens": 9}}
            frames = [("content_block_start", chunk),
                      ("content_block_delta",
                       {"type": "content_block_delta", "index": 0,
                        "delta": {"type": "input_json_delta", "partial_json": '{"expr": "1+1"}'}}),
                      ("content_block_stop", {"type": "content_block_stop", "index": 0})]
        elif ":generateContent" in path or ":streamGenerateContent" in path:
            chunk = {"candidates": [{"content": {"parts": [
                {"functionCall": {"name": "calc", "args": {"expr": "1+1"}}}]},
                "finishReason": "STOP"}]}
            final = chunk
            frames = [("", chunk)]
        elif path.endswith("/responses"):
            final = {"output": [{"type": "function_call", "call_id": "c1", "name": "calc",
                                 "arguments": '{"expr": "1+1"}'}],
                     "usage": {"input_tokens": 9}, "status": "completed"}
            frames = [("response.output_item.done",
                       {"type": "response.output_item.done", "output_index": 0,
                        "item": {"type": "function_call", "call_id": "c1",
                                 "name": "calc", "arguments": '{"expr": "1+1"}'}})]
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for ev, obj in frames:
                payload = (f"event: {ev}\n" if ev else "") + \
                          "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
                raw = payload.encode("utf-8")
                self.wfile.write(f"{len(raw):X}\r\n".encode() + raw + b"\r\n")
            if path.endswith("/chat/completions"):
                done = b"data: [DONE]\n\n"
                self.wfile.write(f"{len(done):X}\r\n".encode() + done + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return

        raw = json.dumps(final, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture(scope="module")
def mock_base():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


MOCK_TOOLS = [{"type": "function", "function": {
    "name": "calc", "description": "算", "parameters": {"type": "object", "properties": {}}}}]


@pytest.mark.parametrize("proto,prefix", [
    ("openai_chat", "/v1"),
    ("openai_responses", "/v1"),
    ("anthropic", "/v1"),
    ("google", "/v1beta"),
])
@pytest.mark.parametrize("streamed", [False, True])
def test_model_connection_end_to_end(proto, prefix, streamed, mock_base):
    """真发 HTTP：四种格式 × 流式/非流式，都必须拿到结构化工具调用。"""
    from lix_core.model_conn import ModelConnection

    RECEIVED.clear()
    conn = ModelConnection(entry={
        "name": f"e2e-{proto}-{streamed}", "base_url": mock_base + prefix,
        "api_key": "k-test", "model": "m", "protocol": proto, "max_output": 64,
    })
    if streamed:
        conn.stream_callback = lambda _t: None

    out = conn.generate_response("算 1+1", system_prompt="sys", tools=MOCK_TOOLS)
    payload = json.loads(out)
    assert payload["_fc"] is True
    assert payload["tool_calls"][0]["name"] == "calc"
    assert payload["tool_calls"][0]["arguments"] == {"expr": "1+1"}
    assert isinstance(payload["tool_calls"][0]["arguments"], dict)

    sent = RECEIVED[-1]
    if proto == "google":
        # Gemini 用 URL 上的动作区分流式，body 里没有 stream 字段
        assert ("streamGenerateContent" in sent["path"]) is streamed
    else:
        assert sent["body"]["stream"] is streamed
    if proto == "anthropic":
        assert sent["headers"].get("x-api-key") == "k-test"
        assert sent["body"]["system"] == "sys"
        assert sent["body"]["tools"][0]["input_schema"]
    elif proto == "google":
        assert sent["headers"].get("x-goog-api-key") == "k-test"
        assert "/models/m:" in sent["path"]
    elif proto == "openai_responses":
        assert "function" not in sent["body"]["tools"][0]
    else:
        assert sent["headers"].get("Authorization") == "Bearer k-test"


# ══════════════════════ 截断信号（finish_reason）统一 ══════════════════════
#
# 四种协议的「撞 max_tokens 上限」标记各不相同：
#   openai_chat      finish_reason=length
#   anthropic        stop_reason=max_tokens
#   google           finishReason=MAX_TOKENS
#   openai_responses status=incomplete + incomplete_details.reason=max_output_tokens
# 展示层只认归一后的 "length"。下面每条链路（非流式 / 流式）都要能走到它。

def test_normalize_finish_reason_maps_all_protocols():
    from lix_core.model_conn import _normalize_finish_reason

    for raw in ("length", "max_tokens", "max_output_tokens", "LENGTH", " max_tokens "):
        assert _normalize_finish_reason(raw) == "length", raw
    # 非截断原因原样保留，只做小写归一
    assert _normalize_finish_reason("stop") == "stop"
    assert _normalize_finish_reason("tool_calls") == "tool_calls"
    assert _normalize_finish_reason("end_turn") == "end_turn"
    # 空值不能变成 "length"
    assert _normalize_finish_reason("") == ""
    assert _normalize_finish_reason(None) == ""


def test_stream_openai_chat_reports_finish_reason():
    frames = ["data: " + json.dumps({"choices": [{"delta": {"content": "半句"}}]}), "",
              "data: " + json.dumps({"choices": [{"delta": {},
                                                  "finish_reason": "length"}]}), "",
              "data: [DONE]", ""]
    evs = list(get_adapter("openai_chat").iter_stream(frames))
    done = [e for e in evs if e.type == "done"]
    assert done and done[-1].finish_reason == "length"


def test_stream_anthropic_reports_stop_reason_from_message_delta():
    frames = ["event: content_block_delta",
              'data: {"type":"content_block_delta","index":0,'
              '"delta":{"type":"text_delta","text":"半句"}}', "",
              "event: message_delta",
              'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"}}', "",
              "event: message_stop", 'data: {"type":"message_stop"}', ""]
    evs = list(get_adapter("anthropic").iter_stream(frames))
    done = [e for e in evs if e.type == "done"]
    assert done and done[-1].finish_reason == "max_tokens"


def test_stream_google_reports_finish_reason():
    frame = ("data: " + json.dumps({"candidates": [{
        "content": {"parts": [{"text": "半句"}]}, "finishReason": "MAX_TOKENS"}]}))
    evs = list(get_adapter("google").iter_stream([frame, ""]))
    done = [e for e in evs if e.type == "done"]
    assert done and done[-1].finish_reason == "MAX_TOKENS"


def test_stream_responses_reports_incomplete_reason():
    frames = ["event: response.incomplete",
              'data: {"type":"response.incomplete","response":'
              '{"status":"incomplete","incomplete_details":{"reason":"max_output_tokens"},'
              '"output":[]}}', ""]
    evs = list(get_adapter("openai_responses").iter_stream(frames))
    done = [e for e in evs if e.type == "done"]
    assert done and done[-1].finish_reason == "max_output_tokens"


def test_parse_response_keeps_truncation_signal():
    a = get_adapter("anthropic").parse_response({"content": [], "stop_reason": "max_tokens"})
    assert a.finish_reason == "max_tokens"
    g = get_adapter("google").parse_response({"candidates": [{"finishReason": "MAX_TOKENS"}]})
    assert g.finish_reason == "MAX_TOKENS"
    r = get_adapter("openai_responses").parse_response({
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
        "output": []})
    assert r.finish_reason == "max_output_tokens"
    # 正常结束不能误判成截断
    r2 = get_adapter("openai_responses").parse_response({"status": "completed", "output": []})
    assert r2.finish_reason == "completed"


class _TruncHandler(BaseHTTPRequestHandler):
    """四种协议都返回「被 max_tokens 截断」的响应。"""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        path = self.path
        stream = bool(body.get("stream")) or "streamGenerateContent" in path

        if path.endswith("/chat/completions"):
            if stream:
                frames = [("", {"choices": [{"delta": {"content": "半句"}}]}),
                          ("", {"choices": [{"delta": {}, "finish_reason": "length"}]})]
            else:
                frames = []
            final = {"choices": [{"message": {"content": "半句"}, "finish_reason": "length"}]}
        elif path.endswith("/messages"):
            if stream:
                frames = [("content_block_delta",
                           {"type": "content_block_delta", "index": 0,
                            "delta": {"type": "text_delta", "text": "半句"}}),
                          ("message_delta",
                           {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}),
                          ("message_stop", {"type": "message_stop"})]
            else:
                frames = []
            final = {"content": [{"type": "text", "text": "半句"}], "stop_reason": "max_tokens"}
        elif ":generateContent" in path or ":streamGenerateContent" in path:
            obj = {"candidates": [{"content": {"parts": [{"text": "半句"}]},
                                   "finishReason": "MAX_TOKENS"}]}
            frames = [("", obj)] if stream else []
            final = obj
        elif path.endswith("/responses"):
            final = {"status": "incomplete",
                     "incomplete_details": {"reason": "max_output_tokens"},
                     "output": [{"type": "message", "content": [
                         {"type": "output_text", "text": "半句"}]}]}
            frames = [("response.incomplete",
                       {"type": "response.incomplete", "response": final})] if stream else []
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for ev, obj in frames:
                payload = (f"event: {ev}\n" if ev else "") + \
                          "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
                raw = payload.encode("utf-8")
                self.wfile.write(f"{len(raw):X}\r\n".encode() + raw + b"\r\n")
            if path.endswith("/chat/completions"):
                done = b"data: [DONE]\n\n"
                self.wfile.write(f"{len(done):X}\r\n".encode() + done + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return

        raw = json.dumps(final, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture(scope="module")
def trunc_base():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _TruncHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.mark.parametrize("proto,prefix", [
    ("openai_chat", "/v1"),
    ("openai_responses", "/v1"),
    ("anthropic", "/v1"),
    ("google", "/v1beta"),
])
@pytest.mark.parametrize("streamed", [False, True])
def test_truncation_reaches_last_finish_reason(proto, prefix, streamed, trunc_base):
    """四种协议 × 流式/非流式：截断信号都必须落到 last_finish_reason="length"。"""
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection(entry={
        "name": f"trunc-{proto}-{streamed}", "base_url": trunc_base + prefix,
        "api_key": "k-test", "model": "m", "protocol": proto, "max_output": 8,
    })
    if streamed:
        conn.stream_callback = lambda _t: None

    out = conn.generate_response("写长文", system_prompt="sys")

    # 正文里不能混进截断提示（会污染历史）
    assert "截断" not in out and "max_tokens" not in out
    # 但提示必须能被展示层取到，且带上了上限数值
    assert conn.last_finish_reason == "length", (proto, streamed, conn.last_finish_reason)
    notice = conn.truncation_notice()
    assert notice and "8" in notice
    # 取一次就清掉，下一轮不再重复提示
    assert conn.consume_truncation_notice() == notice
    assert conn.consume_truncation_notice() is None


def test_normal_round_clears_previous_truncation(trunc_base, mock_base):
    """上一轮被截断、这一轮正常结束 —— 不能把旧的 length 残留成误报。"""
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection(entry={
        "name": "reset-check", "base_url": trunc_base + "/v1",
        "api_key": "k-test", "model": "m", "protocol": "openai_chat", "max_output": 8,
    })
    conn.generate_response("写长文", system_prompt="sys")
    assert conn.last_finish_reason == "length"

    # 换到一个「正常结束」的端点，同一实例继续用
    conn.base_url = mock_base + "/v1"
    conn.generate_response("算 1+1", system_prompt="sys")
    assert conn.last_finish_reason != "length"
    assert conn.truncation_notice() is None


def test_no_finish_reason_is_not_truncation(trunc_base):
    """端点完全不发 finish_reason 时，不能凭空判成截断。"""
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection(entry={
        "name": "no-fr", "base_url": trunc_base + "/v1",
        "api_key": "k-test", "model": "m", "protocol": "openai_chat", "max_output": 8,
    })
    conn._speed_reset()
    assert conn.last_finish_reason == ""
    assert conn.truncation_notice() is None
