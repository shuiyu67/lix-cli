"""read 工具的多模态回传通道（纯标准库）。

设计要点：
  - 按文件魔数优先、扩展名兜底识别 image / audio / video；
  - 按当前模型的线缆协议（openai_chat / anthropic / google / openai_responses）
    直接构造该协议原生的 content part，交给 cli_core 注入 role=tool 消息；
  - 协议不支持某媒体类型、未勾选对应能力或文件超限时，不静默失败，
    返回明确文本说明与文件元信息；
  - 通过 ContextVar 传递 part，插件 execute 仍只返回 str，不破坏现有工具链。
"""

import base64
import mimetypes
import os
import struct
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

# 单文件体积保护（字节）：超限不读二进制，避免请求体撑爆上下文/网关
MAX_BYTES = {
    "image": 8 * 1024 * 1024,
    "audio": 20 * 1024 * 1024,
    "video": 32 * 1024 * 1024,
}

EXT_MAP = {
    "image": {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    },
    "audio": {
        ".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
        ".flac": "audio/flac", ".m4a": "audio/mp4", ".aac": "audio/aac",
    },
    "video": {
        ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
        ".avi": "video/x-msvideo", ".mkv": "video/x-matroska",
    },
}

CAP_FIELD = {"image": "image_input", "audio": "audio_input", "video": "video_input"}
CAP_LABEL = {"image": "图片", "audio": "音频", "video": "视频"}

# 各协议原生支持的媒体类型（与 protocols/*.py 线缆格式一一对应）
PROTOCOL_MEDIA: Dict[str, Dict[str, str]] = {
    "openai_chat": {"image": "image_url", "audio": "input_audio", "video": "video_url"},
    "anthropic": {"image": "anthropic_image"},
    "google": {"image": "google_inline", "audio": "google_inline", "video": "google_inline"},
    "openai_responses": {"image": "input_image"},
}
PROTOCOL_PART_LABEL = {
    "image_url": "image_url (base64 data URL)",
    "input_audio": "input_audio (base64)",
    "audio_url": "audio_url (base64 data URL)",
    "video_url": "video_url (base64 data URL)",
    "anthropic_image": "image.source.base64 (Anthropic Messages)",
    "google_inline": "inlineData (Gemini generateContent)",
    "input_image": "input_image (OpenAI Responses)",
}

_pending_media: ContextVar[Optional[List[Dict[str, Any]]]] = ContextVar(
    "lix_pending_media", default=None)
_current_caps: ContextVar[Dict[str, bool]] = ContextVar(
    "lix_media_caps", default={"image": False, "audio": False, "video": False})
_current_protocol: ContextVar[str] = ContextVar("lix_media_protocol", default="openai_chat")
_current_cap_sources: ContextVar[Dict[str, str]] = ContextVar("lix_media_cap_sources", default={})

# v10.0.0 §5.4：调用级媒体隔离。ThreadPoolExecutor 不复制主线程 context，
# worker 复用会残留 ContextVar 值，因此用 ToolInvocationContext 在 worker 线程内绑定。
_active_invocation: ContextVar[Any] = ContextVar("lix_active_invocation", default=None)


def begin_tool_turn(caps: Dict[str, bool], protocol: str = "openai_chat",
                    sources: Optional[Dict[str, str]] = None) -> None:
    """开始一次工具调用前设置模型能力与线缆协议，并清空上一轮待回传媒体。"""
    _current_caps.set({k: bool(caps.get(k, False)) for k in CAP_FIELD})
    _current_protocol.set(protocol or "openai_chat")
    _current_cap_sources.set(dict(sources or {}))
    _pending_media.set([])


def take_pending_media() -> List[Dict[str, Any]]:
    """取走本次工具调用期间产生的多模态 part。"""
    parts = _pending_media.get() or []
    _pending_media.set([])
    return parts


# ── v10.0.0 §5.4 调用级媒体隔离 ──────────────────────────────────────────

def bind_invocation(ctx) -> tuple:
    """worker 线程内调用：在本线程 context 上绑定调用级媒体上下文，返回重置 token。

    ctx: ToolInvocationContext（orchestration/contracts.py）。
    """
    tok_inv = _active_invocation.set(ctx)
    tok_caps = _current_caps.set(dict(ctx.caps))
    tok_proto = _current_protocol.set(ctx.protocol or "openai_chat")
    tok_media = _pending_media.set(ctx.pending_media)
    tok_sources = _current_cap_sources.set(dict(getattr(ctx, "cap_sources", None) or {}))
    return (tok_inv, tok_caps, tok_proto, tok_media, tok_sources)


def end_invocation(tokens: tuple) -> None:
    """逐个 .reset(token)，保证线程复用无残留（§5.4）。"""
    for tok in tokens:
        try:
            if tok is not None and getattr(tok, "var", None) is not None:
                tok.var.reset(tok)
        except ValueError:
            # token 已不在当前 context：worker 复用时旧值已被覆盖，忽略（reset 目标已失效）
            pass


def current_invocation():
    return _active_invocation.get()


def current_caps() -> Dict[str, bool]:
    return dict(_current_caps.get())


def current_protocol() -> str:
    return _current_protocol.get() or "openai_chat"


def current_cap_sources() -> Dict[str, str]:
    """返回本轮媒体能力的来源标注（user_override/declared/declared_default/undeclared/protocol_unsupported）。"""
    return dict(_current_cap_sources.get())


def detect_media(path: str) -> Optional[Tuple[str, str]]:
    """按魔数优先、扩展名兜底判断 (kind, mime)；非媒体返回 None。"""
    ext = os.path.splitext(path)[1].lower()
    try:
        with open(path, "rb") as f:
            head = f.read(32)
    except OSError:
        return None

    magic = [
        (b"\x89PNG\r\n\x1a\n", "image", "image/png"),
        (b"\xff\xd8\xff", "image", "image/jpeg"),
        (b"GIF87a", "image", "image/gif"),
        (b"GIF89a", "image", "image/gif"),
        (b"RIFF", None, None),  # WEBP / WAV 需二次判断
        (b"OggS", "audio", "audio/ogg"),
        (b"fLaC", "audio", "audio/flac"),
        (b"ID3", "audio", "audio/mpeg"),
        (b"\x1a\x45\xdf\xa3", "video", "video/x-matroska"),
        (b"\x00\x00\x00", None, None),  # MP4 / MOV 需二次判断
    ]
    for sig, kind, mime in magic:
        if not head.startswith(sig):
            continue
        if sig == b"RIFF" and len(head) >= 12:
            if head[8:12] == b"WEBP":
                return "image", "image/webp"
            if head[8:12] == b"WAVE":
                return "audio", "audio/wav"
        if sig == b"\x00\x00\x00" and len(head) >= 12 and head[4:8] == b"ftyp":
            brand = head[8:12]
            return ("audio", "audio/mp4") if brand == b"M4A " else ("video", "video/mp4")
        if kind:
            return kind, mime

    for kind, mapping in EXT_MAP.items():
        if ext in mapping:
            return kind, mapping[ext]
    guessed, _ = mimetypes.guess_type(path)
    if guessed and guessed.startswith(("image/", "audio/", "video/")):
        kind = guessed.split("/", 1)[0]
        if kind in CAP_FIELD:
            return kind, guessed
    return None


def build_media_part(path: str, kind: str, mime: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """按当前模型的线缆协议把媒体文件编码为原生 content part。返回 (part, 备注)。"""
    caps = current_caps()
    if not caps.get(kind, False):
        return None, (f"该模型不支持{CAP_LABEL[kind]}输入（需在模型配置中勾选"
                      f"{CAP_FIELD[kind]}），仅返回文件元信息。")

    protocol = current_protocol()
    fmt_key = PROTOCOL_MEDIA.get(protocol, PROTOCOL_MEDIA["openai_chat"]).get(kind)
    if not fmt_key:
        return None, (f"当前协议 {protocol} 不支持以{CAP_LABEL[kind]}格式回传，"
                      f"仅返回文件元信息。")

    size = os.path.getsize(path)
    limit = MAX_BYTES[kind]
    if size > limit:
        return None, (f"{CAP_LABEL[kind]}文件过大（{size/1024/1024:.1f}MB > "
                      f"{limit/1024/1024:.0f}MB），未回传给模型。")

    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    data_url = f"data:{mime};base64,{b64}"

    if fmt_key == "anthropic_image":
        return {"type": "image",
                "source": {"type": "base64", "media_type": mime, "data": b64}}, ""
    if fmt_key == "google_inline":
        return {"type": "inlineData", "inlineData": {"mimeType": mime, "data": b64}}, ""
    if fmt_key == "input_image":
        return {"type": "input_image", "image_url": data_url}, ""
    if fmt_key == "image_url":
        return {"type": "image_url", "image_url": {"url": data_url}}, ""
    if fmt_key == "input_audio":
        fmt = os.path.splitext(path)[1].lower().lstrip(".")
        if fmt in ("wav", "mp3"):
            return {"type": "input_audio", "input_audio": {"data": b64, "format": fmt}}, ""
        return {"type": "audio_url", "audio_url": {"url": data_url}}, ""
    return {"type": "video_url", "video_url": {"url": data_url}}, ""


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size} B ({size / 1024:.1f} KB)"
    return f"{size} B ({size / 1024 / 1024:.2f} MB)"


def _image_dimensions(path: str, mime: str) -> Optional[str]:
    """纯标准库读取常见图片宽高；读不出来就返回 None，不猜测。"""
    try:
        with open(path, "rb") as f:
            data = f.read(131072)
    except OSError:
        return None
    try:
        if mime == "image/png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return f"{w}x{h}"
        if mime == "image/gif" and len(data) >= 10:
            w, h = struct.unpack("<HH", data[6:10])
            return f"{w}x{h}"
        if mime == "image/bmp" and len(data) >= 26:
            w, h = struct.unpack("<ii", data[18:26])
            return f"{abs(w)}x{abs(h)}"
        if mime == "image/jpeg":
            pos = 2
            while pos + 9 < len(data):
                if data[pos] != 0xFF:
                    pos += 1
                    continue
                marker = data[pos + 1]
                if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                    pos += 2
                    continue
                seg_len = struct.unpack(">H", data[pos + 2:pos + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[pos + 5:pos + 9])
                    return f"{w}x{h}"
                pos += 2 + seg_len
        if mime == "image/webp" and len(data) >= 30:
            chunk = data[12:16]
            if chunk == b"VP8X":
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
                return f"{w}x{h}"
            if chunk == b"VP8 ":
                w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
                h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
                return f"{w}x{h}"
            if chunk == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                w = (bits & 0x3FFF) + 1
                h = ((bits >> 14) & 0x3FFF) + 1
                return f"{w}x{h}"
    except (struct.error, IndexError, ValueError):
        return None
    return None


def _audio_info(path: str, mime: str) -> Optional[str]:
    """纯标准库读取 WAV 采样率/声道；其他格式只记录扩展名，不编造时长。"""
    if mime != "audio/wav":
        return None
    try:
        with open(path, "rb") as f:
            data = f.read(4096)
        if len(data) < 24 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            return None
        pos = 12
        while pos + 8 <= len(data):
            cid = data[pos:pos + 4]
            csize = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            body = data[pos + 8:pos + 8 + csize]
            if cid == b"fmt " and len(body) >= 16:
                channels = struct.unpack("<H", body[2:4])[0]
                rate = struct.unpack("<I", body[4:8])[0]
                return f"{rate} Hz, {channels} 声道"
            pos += 8 + csize + (csize & 1)
    except (struct.error, IndexError, ValueError, OSError):
        return None
    return None


def _part_transport(part: Dict[str, Any], protocol: str = "openai_chat") -> str:
    kind = part.get("type")
    if kind == "image" and isinstance(part.get("source"), dict):
        label = PROTOCOL_PART_LABEL["anthropic_image"]
        return f"{label}, media_type={part['source'].get('media_type', '')}"
    if kind == "inlineData":
        label = PROTOCOL_PART_LABEL["google_inline"]
        return f"{label}, mimeType={part.get('inlineData', {}).get('mimeType', '')}"
    if kind == "input_image":
        return PROTOCOL_PART_LABEL["input_image"]
    if kind == "image_url":
        return f"{PROTOCOL_PART_LABEL['image_url']}: {part.get('image_url', {}).get('url', '').split(';', 1)[0]}"
    if kind == "input_audio":
        return f"{PROTOCOL_PART_LABEL['input_audio']}, format={part.get('input_audio', {}).get('format', '')}"
    if kind == "audio_url":
        return f"{PROTOCOL_PART_LABEL['audio_url']}: {part.get('audio_url', {}).get('url', '').split(';', 1)[0]}"
    if kind == "video_url":
        return f"{PROTOCOL_PART_LABEL['video_url']}: {part.get('video_url', {}).get('url', '').split(';', 1)[0]}"
    return str(kind)


def file_metadata_text(path: str, kind: str, mime: str,
                       part: Optional[Dict[str, Any]] = None,
                       protocol: Optional[str] = None) -> str:
    """生成以文本格式随文件一起发给模型的元信息块。

    多模态 part 只携带二进制内容，模型看不到文件名、路径、大小、尺寸等；
    这块文本作为同一条 tool 消息的 text part 与媒体 part 成对呈现。
    """
    stat = os.stat(path)
    proto = protocol or current_protocol()
    lines = [
        "[文件元信息]",
        f"文件名: {os.path.basename(path)}",
        f"路径: {path}",
        f"类型: {CAP_LABEL[kind]} ({mime})",
        f"大小: {_human_size(stat.st_size)}",
        f"修改时间: {datetime.fromtimestamp(stat.st_mtime):%Y-%m-%d %H:%M:%S}",
    ]
    if kind == "image":
        dim = _image_dimensions(path, mime)
        if dim:
            lines.append(f"尺寸: {dim} 像素")
    elif kind == "audio":
        info = _audio_info(path, mime)
        if info:
            lines.append(f"音频参数: {info}")
    source = current_cap_sources().get(kind)
    if source:
        lines.append(f"能力来源: {source}")
    if part is not None:
        lines.append(f"模型协议: {proto}")
        lines.append(f"传输方式: {_part_transport(part, proto)}")
    else:
        lines.append(f"模型协议: {proto}（未回传媒体内容）")
    return "\n".join(lines)


def read_media(path: str) -> Optional[str]:
    """供 file_manager._op_read 调用：媒体返回文本元信息并登记待回传 part，
    非媒体返回 None（由调用方继续按文本读取）。
    """
    found = detect_media(path)
    if not found:
        return None
    kind, mime = found
    part, note = build_media_part(path, kind, mime)
    meta = file_metadata_text(path, kind, mime, part)
    if part is not None:
        pending = _pending_media.get()
        if pending is not None:
            pending.append(part)
        return (f"[模型直接查看{CAP_LABEL[kind]}]\n{meta}\n"
                f"说明: 紧随其后的多模态 part 为本文件原样内容。")
    return f"[不支持{CAP_LABEL[kind]}] {note}\n{meta}"


def shrink_history_media(history: list, keep_recent: int = 2) -> None:
    """把旧的多模态 tool 消息就地替换为占位文本，避免每轮重发全的历史里
    反复携带同一份 base64。只保留最近 keep_recent 条含媒体的 tool 消息。
    """
    media_indices = [
        i for i, m in enumerate(history)
        if isinstance(m, dict) and m.get("role") == "tool"
        and isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("type") != "text" for p in m["content"])
    ]
    for i in media_indices[:-keep_recent] if keep_recent > 0 else media_indices:
        msg = history[i]
        text = "\n".join(str(p.get("text", "")) for p in msg["content"]
                         if isinstance(p, dict) and p.get("type") == "text")
        msg["content"] = (text + "\n[媒体内容已从此条历史移除以控制上下文体积]").strip()
