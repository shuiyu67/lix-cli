"""read 统一多模态回传单元测试（纯本地，无网络、无第三方依赖）。"""
import base64
import struct
import zlib

import pytest

from lix_core import multimodal as mm
from plugins.file_manager import Liugin


def _png_bytes():
    raw = b"\x00" + bytes([220, 40, 40] * 4)
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.fixture()
def plugin():
    return Liugin()


def test_text_read_unchanged(tmp_path, plugin):
    p = tmp_path / "hello.txt"
    p.write_text("alpha\nbeta\n", encoding="utf-8")
    mm.begin_tool_turn({"image": True, "audio": True, "video": True})
    r = plugin.execute(operation="read", path=str(p))
    assert r.success is True
    assert "alpha" in str(r) and "beta" in str(r)
    assert mm.take_pending_media() == []


def test_image_disabled_returns_text_notice_with_metadata(tmp_path, plugin):
    p = tmp_path / "board.png"
    p.write_bytes(_png_bytes())
    mm.begin_tool_turn({"image": False, "audio": False, "video": False})
    r = plugin.execute(operation="read", path=str(p))
    text = str(r)
    assert r.success is True
    assert "不支持图片输入" in text
    assert "image_input" in text
    assert "[文件元信息]" in text and "文件名: board.png" in text
    assert "尺寸: 4x1 像素" in text
    assert "传输方式:" not in text
    assert mm.take_pending_media() == []


def test_image_enabled_returns_image_url_part_with_metadata(tmp_path, plugin):
    p = tmp_path / "board.png"
    p.write_bytes(_png_bytes())
    mm.begin_tool_turn({"image": True, "audio": False, "video": False})
    r = plugin.execute(operation="read", path=str(p))
    text = str(r)
    assert r.success is True
    assert "模型直接查看图片" in text
    # 与媒体 part 同发的 text 部分必须包含完整文件元信息
    for field in ("[文件元信息]", "文件名: board.png", f"路径: {p}",
                  "类型: 图片 (image/png)", "大小:", "修改时间:",
                  "尺寸: 4x1 像素", "传输方式: image_url",
                  "紧随其后的多模态 part 为本文件原样内容"):
        assert field in text, field
    parts = mm.take_pending_media()
    assert len(parts) == 1
    assert parts[0]["type"] == "image_url"
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert base64.b64decode(parts[0]["image_url"]["url"].split(",", 1)[1]) == _png_bytes()


def test_audio_and_video_parts(tmp_path, plugin):
    wav = tmp_path / "clip.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 4 + b"WAVEfmt " + b"\x00" * 24)
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 24)
    mm.begin_tool_turn({"image": False, "audio": True, "video": True})
    r1 = plugin.execute(operation="read", path=str(wav))
    r2 = plugin.execute(operation="read", path=str(mp4))
    assert r1.success is True and r2.success is True
    parts = mm.take_pending_media()
    assert [p["type"] for p in parts] == ["input_audio", "video_url"]
    assert parts[0]["input_audio"]["format"] == "wav"
    assert parts[1]["video_url"]["url"].startswith("data:video/mp4;base64,")
    assert "文件名: clip.wav" in str(r1) and "传输方式: input_audio" in str(r1)
    assert "文件名: clip.mp4" in str(r2) and "传输方式: video_url" in str(r2)


def test_wav_metadata_has_sample_rate(tmp_path):
    wav = tmp_path / "tone.wav"
    # 44 字节标准头：PCM 16bit / 16000Hz / 1 声道
    wav.write_bytes(b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt "
                    + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
                    + b"data" + struct.pack("<I", 0))
    text = mm.file_metadata_text(str(wav), "audio", "audio/wav",
                                 {"type": "input_audio", "input_audio": {"data": "", "format": "wav"}})
    assert "音频参数: 16000 Hz, 1 声道" in text


def test_oversize_media_refused(tmp_path, plugin, monkeypatch):
    p = tmp_path / "big.png"
    p.write_bytes(_png_bytes())
    monkeypatch.setitem(mm.MAX_BYTES, "image", 8)
    mm.begin_tool_turn({"image": True})
    r = plugin.execute(operation="read", path=str(p))
    assert "文件过大" in str(r)
    assert mm.take_pending_media() == []


def test_shrink_history_media_keeps_recent(monkeypatch):
    hist = []
    for i in range(4):
        mm.begin_tool_turn({"image": True})
        hist.append({"role": "tool", "tool_call_id": str(i),
                     "content": [{"type": "text", "text": f"[文件元信息]\n文件名: img{i}.png"},
                                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]})
    mm.shrink_history_media(hist, keep_recent=2)
    for i in (0, 1):
        assert isinstance(hist[i]["content"], str)
        assert "媒体内容已从此条历史移除" in hist[i]["content"]
        assert f"文件名: img{i}.png" in hist[i]["content"]
    for i in (2, 3):
        assert isinstance(hist[i]["content"], list)
        assert hist[i]["content"][1]["type"] == "image_url"


def test_build_messages_keeps_multimodal_tool_content():
    from lix_core.model_conn import ModelConnection
    conn = ModelConnection.__new__(ModelConnection)
    conn.shared_conversation_history = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "tool_call_id": "c1",
         "content": [{"type": "text", "text": "seen"},
                     {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
    ]
    conn.max_history = 0
    msgs = conn._build_messages_with_history("sys", "")
    tool_msg = next(m for m in msgs if m.get("role") == "tool")
    assert isinstance(tool_msg["content"], list)
    assert tool_msg["content"][1]["type"] == "image_url"


@pytest.mark.parametrize("proto,expected_type,expected_transport", [
    ("anthropic", "image", "image.source.base64 (Anthropic Messages)"),
    ("google", "inlineData", "inlineData (Gemini generateContent)"),
    ("openai_responses", "input_image", "input_image (OpenAI Responses)"),
])
def test_media_part_follows_model_protocol(tmp_path, plugin, proto, expected_type, expected_transport):
    """按当前模型协议产出原生 part，元信息文本同时写明协议与传输方式。"""
    p = tmp_path / "board.png"
    p.write_bytes(_png_bytes())
    mm.begin_tool_turn({"image": True, "audio": True, "video": True}, protocol=proto)
    r = plugin.execute(operation="read", path=str(p))
    text = str(r)
    assert "[文件元信息]" in text and "尺寸: 4x1 像素" in text
    assert f"模型协议: {proto}" in text and expected_transport in text
    parts = mm.take_pending_media()
    assert len(parts) == 1 and parts[0]["type"] == expected_type
    if proto == "anthropic":
        assert parts[0]["source"]["media_type"] == "image/png"
        assert base64.b64decode(parts[0]["source"]["data"]) == _png_bytes()
    elif proto == "google":
        assert parts[0]["inlineData"]["mimeType"] == "image/png"
        assert base64.b64decode(parts[0]["inlineData"]["data"]) == _png_bytes()
    else:
        assert parts[0]["image_url"].startswith("data:image/png;base64,")


def test_unsupported_media_for_protocol_falls_back_to_metadata(tmp_path, plugin):
    """勾选了能力但当前协议不支持该媒体类型时，明确降级为文本，不发非法 part。"""
    wav = tmp_path / "clip.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 4 + b"WAVEfmt " + b"\x00" * 24)
    for proto in ("anthropic", "openai_responses"):
        mm.begin_tool_turn({"audio": True}, protocol=proto)
        r = plugin.execute(operation="read", path=str(wav))
        assert "不支持以音频格式回传" in str(r)
        assert f"模型协议: {proto}" in str(r)
        assert "文件名: clip.wav" in str(r)
        assert mm.take_pending_media() == []


def test_env_model_entry_media_flags(monkeypatch):
    from lix_core import config
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:4011/v1")
    monkeypatch.setenv("LIX_MODEL", "x")
    monkeypatch.setenv("LIX_IMAGE_INPUT", "1")
    monkeypatch.setenv("LIX_VIDEO_INPUT", "true")
    monkeypatch.delenv("LIX_AUDIO_INPUT", raising=False)
    e = config.env_model_entry()
    assert e["image_input"] is True
    assert e["video_input"] is True
    assert not e.get("audio_input", False)
