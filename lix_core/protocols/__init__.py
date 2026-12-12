"""协议格式适配器注册表。

这里注册的是**线缆格式**，不是厂商。任何端点（官方 API、Azure、Bedrock 网关、
OneAPI / LiteLLM / vLLM / Ollama 中转、自建反代）只要请求体与响应体符合下列
某一种格式，配上对应的 base_url 与自定义 header 即可接入，无需为新厂商加代码。

protocol 取值（落盘在模型的 entry["protocol"]）：
  openai_chat      —— OpenAI Chat Completions（含 Azure、讯飞、DeepSeek、Ollama、vLLM、各类中转）
  openai_responses —— OpenAI Responses API
  anthropic        —— Anthropic Messages（含 Claude 兼容网关）
  google           —— Gemini generateContent（含 Vertex 兼容网关）
"""
from __future__ import annotations

import importlib
from typing import Dict, List, Optional

from .base import Adapter, LLMResult, StreamEvent, ToolCall, safe_json_obj

_REGISTRY: Dict[str, Adapter] = {}
_LOADED = False

# 别名 → 规范 protocol。用户手输 / 旧配置 / 各厂商习惯叫法都要能认。
ALIASES: Dict[str, str] = {
    "": "openai_chat",
    "openai": "openai_chat",
    "chat": "openai_chat",
    "chat_completions": "openai_chat",
    "openai-chat": "openai_chat",
    "oai": "openai_chat",
    "compatible": "openai_chat",
    "openai_compatible": "openai_chat",
    # 云托管的线缆格式就是 openai_chat，差异全在 URL 与 header，不需要独立适配器
    "azure": "openai_chat",
    "azure_openai": "openai_chat",
    "azure-openai": "openai_chat",
    "bedrock": "openai_chat",
    "qianfan": "openai_chat",
    "dashscope": "openai_chat",
    "ollama": "openai_chat",
    "vllm": "openai_chat",
    "oneapi": "openai_chat",
    "litellm": "openai_chat",
    # 另外两种格式
    "responses": "openai_responses",
    "openai-responses": "openai_responses",
    "openai_responses": "openai_responses",
    "claude": "anthropic",
    "anthropic_messages": "anthropic",
    "messages": "anthropic",
    "gemini": "google",
    "googleai": "google",
    "google_ai": "google",
    "vertex": "google",
    "vertexai": "google",
}


def normalize_protocol(name: Optional[str]) -> str:
    """把用户输入/旧配置的协议名归一成规范值。认不出的一律回落 openai_chat。"""
    if not name:
        return "openai_chat"
    key = str(name).strip().lower().replace(" ", "_")
    key = ALIASES.get(key, key)
    _load()
    return key if key in _REGISTRY else "openai_chat"


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    # 逐个导入：某个适配器文件缺失不应拖垮其他协议
    loaders = (
        ("openai_chat", ".openai_chat", "OpenAIChatAdapter"),
        ("openai_responses", ".openai_responses", "OpenAIResponsesAdapter"),
        ("anthropic", ".anthropic", "AnthropicAdapter"),
        ("google", ".google", "GoogleAdapter"),
    )
    for proto, module, cls_name in loaders:
        try:
            mod = importlib.import_module(module, __package__)
            _REGISTRY[proto] = getattr(mod, cls_name)()
        except Exception:
            continue


def get_adapter(protocol: Optional[str] = None) -> Adapter:
    """取适配器。认不出的协议回落 openai_chat（保证永远有东西可用）。"""
    proto = normalize_protocol(protocol)
    _load()
    return _REGISTRY.get(proto) or _REGISTRY["openai_chat"]


def available() -> List[str]:
    _load()
    return sorted(_REGISTRY.keys())


def is_supported(protocol: Optional[str]) -> bool:
    proto = normalize_protocol(protocol)
    _load()
    return proto in _REGISTRY


__all__ = [
    "Adapter", "LLMResult", "StreamEvent", "ToolCall", "safe_json_obj",
    "get_adapter", "normalize_protocol", "available", "is_supported", "ALIASES",
]
