"""Lix Link 信封、HMAC challenge-response、nonce 防重放。"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

from lix_link.config import DEVICE_NAME_RE, is_valid_device_name  # noqa: F401

PROTOCOL_VERSION = "lix-link/1.0"
SERVER_VERSION = "1.0.0"
SIG_DOMAIN = "LIX-LINK/1.0"
MAX_FRAME_BYTES = 64 * 1024 * 1024
TIMESTAMP_SKEW_SEC = 120.0
NONCE_TTL_SEC = 300.0
AUTH_TIMEOUT_SEC = 15.0
RELAY_PEER = "_relay_"

BUSINESS_TYPES = frozenset({
    "task.submit", "task.ack", "task.event", "task.result", "task.cancel",
    "peer.list", "peer.list.result", "ping", "pong", "error", "notice",
})


class ProtocolError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message or code
        super().__init__(f"{self.code}: {self.message}")


def new_uuid() -> str:
    return str(uuid.uuid4())


def now_ts() -> float:
    return time.time()


def new_nonce() -> str:
    return secrets.token_hex(16)


def make_envelope(msg_type: str, sender: str, receiver: str, payload: Optional[Dict[str, Any]] = None,
                  msg_id: Optional[str] = None, ts: Optional[float] = None) -> Dict[str, Any]:
    return {
        "protocol": PROTOCOL_VERSION,
        "type": msg_type,
        "id": msg_id or new_uuid(),
        "ts": float(now_ts() if ts is None else ts),
        "from": sender,
        "to": receiver,
        "payload": payload if isinstance(payload, dict) else {},
    }


def validate_envelope(obj: Any) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        raise ProtocolError("INVALID_MESSAGE", "信封必须是 JSON 对象")
    if obj.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError("INVALID_MESSAGE", f"协议版本不符: {obj.get('protocol')!r}")
    mtype = obj.get("type")
    if not isinstance(mtype, str) or not mtype:
        raise ProtocolError("INVALID_MESSAGE", "缺少 type")
    mid = obj.get("id")
    if mid is not None and not isinstance(mid, str):
        raise ProtocolError("INVALID_MESSAGE", "id 必须为字符串")
    sender = obj.get("from")
    receiver = obj.get("to")
    if sender is not None and not isinstance(sender, str):
        raise ProtocolError("INVALID_MESSAGE", "from 必须为字符串")
    if receiver is not None and not isinstance(receiver, str):
        raise ProtocolError("INVALID_MESSAGE", "to 必须为字符串")
    if not isinstance(obj.get("payload", {}), dict):
        raise ProtocolError("INVALID_MESSAGE", "payload 必须为对象")
    if "payload" not in obj:
        obj = dict(obj)
        obj["payload"] = {}
    return obj


def sign_message(key: str, network: str, device: str, ts_str: str, nonce: str, server_nonce: str) -> str:
    msg = f"{SIG_DOMAIN}|{network}|{device}|{ts_str}|{nonce}|{server_nonce}".encode("utf-8")
    return hmac.new(key.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class NonceCache:
    """带锁 TTL nonce 防重放缓存（默认 5 分钟）。"""

    def __init__(self, ttl: float = NONCE_TTL_SEC):
        self.ttl = float(ttl)
        self._lock = threading.Lock()
        self._seen: Dict[str, float] = {}

    def _purge_locked(self, now: float) -> None:
        expired = [n for n, exp in self._seen.items() if exp <= now]
        for n in expired:
            self._seen.pop(n, None)

    def check_and_add(self, nonce: str, ttl: Optional[float] = None) -> bool:
        if not isinstance(nonce, str) or len(nonce) < 16 or len(nonce) > 128:
            return False
        now = time.time()
        window = self.ttl if ttl is None else float(ttl)
        with self._lock:
            self._purge_locked(now)
            if nonce in self._seen:
                return False
            self._seen[nonce] = now + window
            return True

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


def build_auth_hello(device: str, network: str = "default") -> Dict[str, Any]:
    ts = time.time()
    return make_envelope(
        "auth.hello",
        device,
        RELAY_PEER,
        {
            "network": network,
            "ts": ts,
            "ts_str": str(ts),
            "nonce": new_nonce(),
        },
    )


def build_auth_challenge() -> Dict[str, Any]:
    return make_envelope(
        "auth.challenge",
        RELAY_PEER,
        "",
        {"server_nonce": new_nonce(), "ts": time.time()},
    )


def build_auth_proof(device: str, network: str, hello_payload: Dict[str, Any],
                     server_nonce: str, key: str) -> Dict[str, Any]:
    ts_val = hello_payload["ts"]
    ts_str = hello_payload.get("ts_str")
    if not isinstance(ts_str, str) or not ts_str:
        ts_str = str(ts_val)
    nonce = hello_payload["nonce"]
    sig = sign_message(key, network, device, ts_str, nonce, server_nonce)
    return make_envelope(
        "auth.proof",
        device,
        "",
        {
            "network": network,
            "ts": ts_val,
            "ts_str": ts_str,
            "nonce": nonce,
            "server_nonce": server_nonce,
            "sig": sig,
        },
    )


def validate_hello(hello: Dict[str, Any], network: str) -> Tuple[str, Dict[str, Any]]:
    if not isinstance(hello, dict) or hello.get("type") != "auth.hello":
        raise ProtocolError("AUTH_FAILED", "期望 auth.hello")
    if hello.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError("AUTH_FAILED", "协议版本不符")
    device = hello.get("from") or (hello.get("payload") or {}).get("device")
    if not is_valid_device_name(device):
        raise ProtocolError("AUTH_FAILED", f"非法设备名: {device!r}")
    payload = hello.get("payload")
    if not isinstance(payload, dict):
        raise ProtocolError("AUTH_FAILED", "hello payload 非法")
    if payload.get("network", network) != network:
        raise ProtocolError("AUTH_FAILED", f"network 不匹配: {payload.get('network')!r}")
    ts = payload.get("ts")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        raise ProtocolError("AUTH_FAILED", "hello ts 非法")
    ts_str = payload.get("ts_str")
    if ts_str is None:
        ts_str = str(ts)
        payload = dict(payload)
        payload["ts_str"] = ts_str
    if not isinstance(ts_str, str) or abs(time.time() - float(ts_str)) > TIMESTAMP_SKEW_SEC:
        raise ProtocolError("AUTH_FAILED", "时间戳偏差超过 120s")
    nonce = payload.get("nonce")
    if not isinstance(nonce, str) or len(nonce) < 16:
        raise ProtocolError("AUTH_FAILED", "nonce 非法")
    return device, payload


def verify_proof(proof: Dict[str, Any], device: str, network: str, hello_payload: Dict[str, Any],
                 server_nonce: str, key: Optional[str], nonce_cache: NonceCache,
                 allowed_devices: Optional[list] = None) -> None:
    """验证客户端 proof，失败抛 ProtocolError（code 为契约错误码）。"""
    if not isinstance(proof, dict) or proof.get("type") != "auth.proof":
        raise ProtocolError("AUTH_FAILED", "期望 auth.proof")
    if proof.get("from") != device:
        raise ProtocolError("AUTH_FAILED", "proof from 与 hello 不一致")
    if not key:
        raise ProtocolError("AUTH_FAILED", "服务端未配置可用密钥")
    if allowed_devices and device not in allowed_devices:
        raise ProtocolError("AUTH_FAILED", f"设备 {device} 不在白名单")
    p = proof.get("payload")
    if not isinstance(p, dict):
        raise ProtocolError("AUTH_FAILED", "proof payload 非法")
    if p.get("network", network) != network:
        raise ProtocolError("AUTH_FAILED", "proof network 不匹配")
    nonce = p.get("nonce")
    ts_str = p.get("ts_str")
    if not isinstance(ts_str, str) or ts_str != hello_payload.get("ts_str", str(hello_payload.get("ts"))):
        raise ProtocolError("AUTH_FAILED", "proof ts_str 与 hello 不一致")
    if nonce != hello_payload.get("nonce"):
        raise ProtocolError("AUTH_FAILED", "proof nonce 与 hello 不一致")
    if p.get("server_nonce") != server_nonce:
        raise ProtocolError("AUTH_FAILED", "server_nonce 不匹配")
    if abs(time.time() - float(ts_str)) > TIMESTAMP_SKEW_SEC:
        raise ProtocolError("AUTH_FAILED", "时间戳过期")
    # nonce 一次性消费（防重放）：先消费再校验签名，杜绝并发重放窗口
    if not nonce_cache.check_and_add(nonce):
        raise ProtocolError("REPLAY_DETECTED", "nonce 重复（重放攻击）")
    expected = sign_message(key, network, device, ts_str, nonce, server_nonce)
    sig = p.get("sig")
    if not isinstance(sig, str) or not hmac.compare_digest(expected, sig):
        raise ProtocolError("AUTH_FAILED", "HMAC 签名校验失败")
