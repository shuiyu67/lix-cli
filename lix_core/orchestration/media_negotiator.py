"""通用多模态能力协商（A3，SPEC §10）。

三段式优先级（统一收敛，评测与用户同一路径）：
1. 用户强制覆盖：LIX_IMAGE_INPUT / LIX_AUDIO_INPUT / LIX_VIDEO_INPUT
   = 1|true|yes|on -> 强制 True；= 0|false|no|off -> 强制 False；未设置进入第 2 段。
2. 模型配置声明（逐模型开关，默认 image=True、audio/video=False，旧配置不动）：
   显式声明 -> declared；image 缺省 -> declared_default(True)；
   audio/video 缺省 -> undeclared(False)。
3. 协议自动降级：PROTOCOL_MEDIA[protocol] 不支持的类型恒为 False，
   来源标 protocol_unsupported；上游不收媒体时退回文本元信息，不报错。

返回值带每类型来源标注，D1 探测的 capabilities.*_input 直接读这里，
不自造能力值、不按模型名推断。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional

CAP_FIELDS = ("image", "audio", "video")
_DEFAULT_ENABLED = {"image": True, "audio": False, "video": False}


@dataclass
class ResolvedMediaCaps:
    caps: Dict[str, bool] = field(default_factory=dict)
    sources: Dict[str, str] = field(default_factory=dict)
    protocol: str = "openai_chat"

    def as_dict(self) -> Dict[str, bool]:
        return dict(self.caps)


def _tri_state(value, default: bool) -> Optional[bool]:
    """解析声明/覆盖值。None -> 未设置；真值串 -> True；假值串 -> False；未知串 -> default。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def resolve_media_caps(entry: Optional[Dict[str, object]], protocol: str = "openai_chat",
                       env: Optional[Dict[str, str]] = None) -> ResolvedMediaCaps:
    """三段式解析媒体能力并附来源标注。

    entry: 模型注册表条目（dict）；protocol: normalize_protocol 后的线缆协议；
    env: 环境变量字典（默认读 os.environ）。
    """
    import os
    env = env if env is not None else os.environ
    entry = entry or {}
    proto = protocol or "openai_chat"
    try:
        from ..multimodal import PROTOCOL_MEDIA
        supported = PROTOCOL_MEDIA.get(proto, {})
    except Exception:
        supported = {}

    caps: Dict[str, bool] = {}
    sources: Dict[str, str] = {}
    for field_name in CAP_FIELDS:
        cap_key = field_name + "_input"
        env_key = "LIX_" + field_name.upper() + "_INPUT"
        default = _DEFAULT_ENABLED[field_name]

        # 第 1 段：用户强制覆盖（含强制关）
        env_val = _tri_state(env.get(env_key), default)
        if env_val is not None:
            value, source = env_val, "user_override"
        elif cap_key in entry and entry[cap_key] is not None:
            # 第 2 段：模型显式声明（旧配置原样保留，显式 False 不会被默认值覆盖）
            value = bool(_tri_state(entry[cap_key], default))
            source = "declared"
        elif field_name == "image":
            value, source = default, "declared_default"
        else:
            value, source = False, "undeclared"

        # 第 3 段：协议硬闸门（不收时恒 False，明确标注来源）
        if field_name not in supported:
            value, source = False, "protocol_unsupported"

        caps[field_name] = value
        sources[field_name] = source
    return ResolvedMediaCaps(caps=caps, sources=sources, protocol=proto)


class MediaNegotiator:
    """封装一轮工具调用的媒体协商：解析本轮 caps 并绑定协议与来源。"""

    def __init__(self, entry: Optional[Dict[str, object]] = None,
                 protocol: str = "openai_chat"):
        self.entry = entry or {}
        self.protocol = protocol or "openai_chat"

    def resolve(self, env: Optional[Dict[str, str]] = None) -> ResolvedMediaCaps:
        return resolve_media_caps(self.entry, self.protocol, env)

    def negotiate(self, peer_caps: Optional[Dict[str, bool]] = None,
                  env: Optional[Dict[str, str]] = None) -> ResolvedMediaCaps:
        """与对端（Team 角色 / Link 节点）协商：对端声明并入模型声明后再过三段闸门。"""
        merged = dict(self.entry)
        if peer_caps:
            for field_name in CAP_FIELDS:
                if field_name in peer_caps and (field_name + "_input") not in merged:
                    merged[field_name + "_input"] = bool(peer_caps[field_name])
        return resolve_media_caps(merged, self.protocol, env)
