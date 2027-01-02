"""通用多模态协商（A3，SPEC §10）。

resolve_media_caps：模型能力三态（model 能力 → 协商结果 → LIX_*_INPUT 强制覆盖），
D1 探测的 capabilities.*_input 直接读这里，探测不自造能力值。
"""
from __future__ import annotations

from typing import Dict

CAP_FIELDS = ("image", "audio", "video")


def _tri_state(value, default: bool) -> bool:
    """0/false/no/off → 关；1/true/yes/on → 开；None → default。"""
    if value is None:
        return default
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def resolve_media_caps(model_caps: Dict[str, bool] | None,
                       negotiated: Dict[str, bool] | None,
                       env: Dict[str, str] | None = None) -> Dict[str, bool]:
    """解析模型实际可回传的媒体能力。

    优先级：LIX_*_INPUT 强制覆盖 > 协商结果 > 模型声明能力（v10 起 image 默认开）。
    env 键：LIX_IMAGE_INPUT / LIX_AUDIO_INPUT / LIX_VIDEO_INPUT。
    """
    env = env if env is not None else {}
    result = {}
    for field in CAP_FIELDS:
        env_key = "LIX_" + field.upper() + "_INPUT"
        env_val = env.get(env_key)
        if env_val is not None and env_val.strip() != "":
            result[field] = _tri_state(env_val, False)
            continue
        negotiated_val = (negotiated or {}).get(field)
        if negotiated_val is not None:
            result[field] = _tri_state(negotiated_val, False)
            continue
        # 模型声明能力；image 默认开（v10.0.0 起，消除评测/用户双默认）
        model_val = (model_caps or {}).get(field)
        default = True if field == "image" else False
        result[field] = _tri_state(model_val, default)
    return result


class MediaNegotiator:
    """封装一轮工具调用的媒体协商：解析本轮 caps 并绑定协议。"""

    def __init__(self, model_caps: Dict[str, bool] | None,
                 protocol: str = "openai_chat"):
        self.model_caps = model_caps or {}
        self.protocol = protocol or "openai_chat"

    def resolve(self, env: Dict[str, str] | None = None) -> Dict[str, bool]:
        return resolve_media_caps(self.model_caps, None, env)

    def negotiate(self, peer_caps: Dict[str, bool] | None,
                  env: Dict[str, str] | None = None) -> Dict[str, bool]:
        """与对端（Team 角色 / Link 节点）协商后的最终 caps。"""
        return resolve_media_caps(self.model_caps, peer_caps, env)
