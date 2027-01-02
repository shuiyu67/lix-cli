"""Lix Link 节点端（客户端）单元测试与跨节点集成测试。

覆盖：
- 单元：config 校验与脱敏、files 打包/落盘/路径穿越与符号链接拒绝、HMAC 签名串与 nonce 防重放、
  store 幂等与事件去重、MockExecutor 指令约定（含多行 return_file 与 chain 多跳解析）、
  子进程脱敏配置与权限。
- 集成（MockExecutor + 极简测试中继，不烧 token）：A→B 直连、经中继、A→B→C→D 多跳溯源、
  环路/跳数上限拒绝、ACL 拒绝、错误 key 握手、子进程密钥不泄露、插件与配置加载、`/link` 命令精炼输出。

注意：本环境无 pytest-asyncio，全部异步场景用同步 `def test_*` 内 `asyncio.run()` 驱动。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import websockets

ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = ROOT.parent / "lix-link-server"
for _p in (str(ROOT), str(SERVER_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from lix_link.config import LixLinkConfig, is_valid_device_name, parse_listen_arg
from lix_link import files as lf
from lix_link.store import Store
from lix_link.executor import MockExecutor, TaskRunContext, _ensure_config_file
from lix_link.protocol import (
    MAX_FRAME_BYTES,
    NonceCache,
    ProtocolError,
    build_auth_challenge,
    build_auth_hello,
    build_auth_proof,
    make_envelope,
    new_uuid,
    sign_message,
    validate_envelope,
    validate_hello,
    verify_proof,
)
from lix_link.node import LinkNode

KEY = "client-selftest-shared-key-0123456789abcdef"
WRONG_KEY = "client-selftest-wrong-key-9999999999abcdef"


# ──────────────────────────── 通用辅助 ────────────────────────────


async def _await_cond(pred, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if pred():
                return True
        except Exception:
            pass
        await asyncio.sleep(interval)
    try:
        return bool(pred())
    except Exception:
        return False


def _make_cfg(name: str, ddir: str, **kw) -> LixLinkConfig:
    base = dict(
        device_name=name,
        key=KEY,
        listen_host="127.0.0.1",
        listen_port=0,
        server_url=None,
        data_dir=ddir,
        executor_mode="mock",
        mode="direct",
        peers={},
        progress_interval_sec=0.2,
        max_hops=8,
    )
    base.update(kw)
    return LixLinkConfig(**base)


async def _make_node(name: str, root_dir: str, **kw) -> tuple[LinkNode, Path]:
    ddir = Path(root_dir) / f"node_{name}_{uuid.uuid4().hex[:6]}"
    ddir.mkdir(parents=True, exist_ok=True)
    node = LinkNode(_make_cfg(name, str(ddir), **kw))
    await node.start()
    return node, ddir


async def _stop_nodes(nodes) -> None:
    for n in nodes:
        try:
            await n.stop()
        except Exception:
            pass


async def _http_get(port: int, path: str = "/healthz") -> tuple[int, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        req = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode("ascii")
        writer.write(req)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=5)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
    head, _, body = raw.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].split(b" ")
    code = int(status_line[1]) if len(status_line) > 1 and status_line[1].isdigit() else 0
    if b"Transfer-Encoding: chunked" in head and body:
        out = b""
        rest = body
        while rest:
            line, _, rest = rest.partition(b"\r\n")
            try:
                n = int(line.split(b";")[0], 16)
            except ValueError:
                break
            if n == 0:
                break
            out += rest[:n]
            rest = rest[n + 2:]
        body = out
    return code, body


async def _raw_handshake(url: str, device: str, key: str = KEY, network: str = "default"):
    """按契约做客户端握手（用于向节点直连端口发原始帧/错 key 测试）。"""
    ws = await websockets.connect(url, proxy=None, max_size=MAX_FRAME_BYTES)
    hello = build_auth_hello(device, network)
    await ws.send(json.dumps(hello, ensure_ascii=False))
    raw = await asyncio.wait_for(ws.recv(), timeout=5)
    reply = json.loads(raw)
    if reply.get("type") != "auth.challenge":
        return ws, reply
    server_nonce = (reply.get("payload") or {}).get("server_nonce") or ""
    proof = build_auth_proof(device, network, hello["payload"], server_nonce, key)
    await ws.send(json.dumps(proof, ensure_ascii=False))
    raw2 = await asyncio.wait_for(ws.recv(), timeout=5)
    ok = json.loads(raw2)
    return ws, ok


async def _collect_frames_until(ws, predicate, timeout: float = 6.0) -> list:
    frames = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(0.05, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        except websockets.exceptions.ConnectionClosed:
            break
        frame = json.loads(raw) if isinstance(raw, str) else {}
        frames.append(frame)
        if predicate(frame):
            break
    return frames


def _make_task_payload(task_id: str, target: str, origin: str, source: str, **extra) -> dict:
    payload = {
        "task_id": task_id,
        "root_task_id": task_id,
        "parent_task_id": None,
        "target_device": target,
        "origin_device": origin,
        "source_device": source,
        "hop_chain": [origin],
        "prompt": "MOCK_OK no_outbox",
        "timeout_sec": 10,
        "files": [],
        "metadata": {},
    }
    payload["hop_chain"] = [source]
    payload.update(extra)
    return payload


def _find_task(node: LinkNode, *, direction: str | None = None, target: str | None = None,
               root_task_id: str | None = None) -> dict | None:
    for rec in node.list_tasks():
        if direction and rec.get("direction") != direction:
            continue
        if target and rec.get("target_device") != target:
            continue
        if root_task_id and rec.get("root_task_id") != root_task_id:
            continue
        full = node.get_task_status(rec["task_id"])
        if full:
            return full
    return None


class MiniRelay:
    """测试用极简中继：契约 HMAC 握手 + 按 `to` 转发 + `peer.list` 应答。"""

    def __init__(self, key: str = KEY, network: str = "default"):
        self.key = key
        self.network = network
        self._server = None
        self.port = 0
        self._clients: dict[str, object] = {}
        self._nonce_cache = NonceCache()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    async def start(self) -> "MiniRelay":
        self._server = await websockets.serve(
            self._on_conn, "127.0.0.1", 0, max_size=MAX_FRAME_BYTES,
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None

    async def _send(self, ws, obj: dict) -> None:
        try:
            await ws.send(json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    async def _on_conn(self, ws) -> None:
        device = None
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=15)
            hello = json.loads(raw)
            try:
                device, hello_payload = validate_hello(hello, self.network)
            except ProtocolError as exc:
                await self._send(ws, make_envelope("auth.error", "_relay_", "", {
                    "code": exc.code, "message": exc.message,
                }))
                await ws.close(code=4401, reason=exc.code[:100])
                return
            chal = build_auth_challenge()
            chal["from"] = "_relay_"
            chal["to"] = device
            server_nonce = chal["payload"]["server_nonce"]
            await self._send(ws, chal)
            raw_proof = await asyncio.wait_for(ws.recv(), timeout=15)
            proof = json.loads(raw_proof)
            try:
                verify_proof(
                    proof, device, self.network, hello_payload, server_nonce,
                    self.key, self._nonce_cache,
                )
            except ProtocolError as exc:
                await self._send(ws, make_envelope("auth.error", "_relay_", device, {
                    "code": exc.code, "message": exc.message,
                }))
                await ws.close(code=4401, reason=exc.code[:100])
                return
            ok = make_envelope("auth.ok", "_relay_", device, {
                "device": device, "server_version": "1.0.0", "ts": time.time(),
            })
            await self._send(ws, ok)
            self._clients[device] = ws

            async for raw_msg in ws:
                try:
                    msg = json.loads(raw_msg)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                sender = msg.get("from")
                if sender != device:
                    await self._send(ws, make_envelope("error", "_relay_", device, {
                        "code": "UNAUTHORIZED_SENDER", "message": "outer from mismatch",
                    }))
                    continue
                target = msg.get("to")
                if target == "_relay_":
                    if msg.get("type") == "peer.list":
                        devices = [{"device": d, "online": True} for d in self._clients]
                        await self._send(ws, make_envelope(
                            "peer.list.result", "_relay_", sender, {"devices": devices},
                        ))
                    continue
                tgt_ws = self._clients.get(target)
                if tgt_ws is None:
                    if msg.get("type") == "task.submit":
                        await self._send(ws, make_envelope("error", "_relay_", sender, {
                            "code": "TARGET_OFFLINE", "message": f"{target} offline",
                            "ref_id": msg.get("id"),
                        }))
                    continue
                await self._send(tgt_ws, msg)
        except Exception:
            pass
        finally:
            if device and self._clients.get(device) is ws:
                self._clients.pop(device, None)


# ──────────────────────────── 单元测试 ────────────────────────────


def test_config_defaults_env_and_validation():
    assert is_valid_device_name("A") and is_valid_device_name("node-1_x.y")
    for bad in ("", "-bad", "has space", "a/b", "..", "x" * 64, None, 123):
        assert not is_valid_device_name(bad), f"should reject device name {bad!r}"

    assert parse_listen_arg("127.0.0.1:9295") == ("127.0.0.1", 9295)
    assert parse_listen_arg("0.0.0.0:0") == ("0.0.0.0", 0)
    assert parse_listen_arg("off") == ("0.0.0.0", None)

    cfg = LixLinkConfig(device_name="probe", key="k" * 32, listen_port=9295)
    assert cfg.listen_port == 9295
    assert cfg.max_hops == 8 and cfg.allowed_senders == ["*"]
    assert cfg.key_for_device("other") == "k" * 32
    cfg2 = LixLinkConfig(device_name="probe", key="shared", device_keys={"probe": "self-key", "B": "b-key"})
    assert cfg2.self_key() == "self-key"
    assert cfg2.key_for_device("B") == "b-key"
    assert cfg2.key_for_device("Z") == "shared"

    env_cfg = LixLinkConfig.from_env({
        "LIX_LINK_DEVICE_NAME": "envbox",
        "LIX_LINK_KEY": "env-secret-key-xxxxxxxxxxxxxxxx",
        "LIX_LINK_LISTEN_PORT": "0",
        "LIX_LINK_SERVER_URL": "ws://127.0.0.1:9999/ws",
        "LIX_LINK_MODE": "relay",
        "LIX_LINK_ALLOWED_SENDERS": "A,B",
        "LIX_LINK_PEERS_JSON": json.dumps({"B": "ws://127.0.0.1:9295/lix-link"}),
        "LIX_LINK_PROGRESS_INTERVAL_SEC": "1.5",
    })
    assert env_cfg.device_name == "envbox"
    assert env_cfg.key == "env-secret-key-xxxxxxxxxxxxxxxx"
    assert env_cfg.listen_port == 0
    assert env_cfg.mode == "relay"
    assert env_cfg.allowed_senders == ["A", "B"]
    assert env_cfg.peers == {"B": "ws://127.0.0.1:9295/lix-link"}
    assert env_cfg.progress_interval_sec == 1.5

    tmp = tempfile.mkdtemp(prefix="lixcfg_")
    try:
        path = os.path.join(tmp, "c.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"device_name": "filebox", "key": "file-key-xxxxxxxxxxxxxxxxxxxx", "max_hops": 4}, f)
        loaded = LixLinkConfig.load(path)
        assert loaded.device_name == "filebox" and loaded.max_hops == 4
        assert loaded.config_file == os.path.abspath(path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_config_public_dict_strips_secrets():
    cfg = LixLinkConfig(
        device_name="A", key="super-secret-network-key-123456",
        device_keys={"A": "self-secret-key", "B": "b-secret-key"},
        server_url="ws://127.0.0.1:9999/ws",
    )
    public = cfg.to_public_dict()
    blob = json.dumps(public, ensure_ascii=False)
    for secret in ("super-secret-network-key-123456", "self-secret-key", "b-secret-key"):
        assert secret not in blob
    assert "key" not in public and "device_keys" not in public
    assert public["device_name"] == "A"
    assert public["server_url"] == "ws://127.0.0.1:9999/ws"
    # 反序列化能正常得到非敏感配置
    rebuilt = LixLinkConfig.from_dict(public)
    assert rebuilt.device_name == "A" and not rebuilt.key and not rebuilt.device_keys


def test_files_manifest_pack_and_write_roundtrip():
    tmp = tempfile.mkdtemp(prefix="lixfiles_")
    try:
        src = Path(tmp) / "附件_中文&[].txt"
        content = ("中文内容 特殊字符 !@#$%^&*()_+-=[]{}\\|,.<>?/~`\n" * 50).encode("utf-8")
        src.write_bytes(content)
        manifest = lf.build_file_manifest(str(src))
        assert manifest["name"] == src.name
        assert manifest["size"] == len(content)
        assert manifest["sha256"] == lf.sha256_bytes(content)
        assert __import__("base64").b64decode(manifest["content_b64"]) == content

        packed = lf.pack_files([str(src)])
        assert len(packed) == 1 and packed[0]["sha256"] == manifest["sha256"]
        raw = __import__("base64").b64decode(packed[0]["content_b64"])
        assert raw == content

        dest = Path(tmp) / "inbox"
        saved = lf.write_manifest_files(packed, str(dest), max_file_mb=1, max_total_files_mb=2)
        assert len(saved) == 1
        saved_path = Path(saved[0])
        assert saved_path.is_file() and saved_path.parent == dest
        assert saved_path.read_bytes() == content

        # 幂等重名：第二个同名文件不覆盖已有文件，自动加后缀
        saved2 = lf.write_manifest_files(packed, str(dest), max_file_mb=1, max_total_files_mb=2)
        assert len(saved2) == 1 and Path(saved2[0]).name != saved_path.name or saved2[0] == saved[0]
        # 篡改 sha256 必须拒绝
        bad = dict(packed[0])
        bad["sha256"] = "0" * 64
        try:
            lf.write_manifest_files([bad], str(Path(tmp) / "bad"), max_file_mb=1, max_total_files_mb=2)
            raise AssertionError("tampered sha256 should be rejected")
        except lf.FileError as exc:
            assert exc.code == "FILE_HASH_MISMATCH"
        assert not (Path(tmp) / "bad").exists() or not list((Path(tmp) / "bad").glob("*"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_files_rejects_traversal_symlink_and_oversize():
    tmp = tempfile.mkdtemp(prefix="lixsafe_")
    try:
        for bad in ("../evil.txt", "..\\evil.txt", "a/b.txt", "sub/../x", "..", ".part", "x.part", "con\x01trol", ""):
            try:
                lf.sanitize_filename(bad)
                raise AssertionError(f"bad filename accepted: {bad!r}")
            except lf.FileError as exc:
                assert exc.code in ("INVALID_FILENAME",)

        real = Path(tmp) / "real.txt"
        real.write_bytes(b"hello")
        link = Path(tmp) / "link.txt"
        created_link = False
        try:
            os.symlink(str(real), str(link))
            created_link = True
        except (OSError, NotImplementedError):
            created_link = False
        if created_link:
            try:
                lf.build_file_manifest(str(link))
                raise AssertionError("symlink should be rejected")
            except lf.FileError as exc:
                assert exc.code in ("INVALID_FILENAME", "INVALID_MESSAGE")
            packed_link = [{
                "file_id": "f1", "name": "link.txt", "size": 5,
                "sha256": lf.sha256_bytes(b"hello"), "mime": "text/plain",
                "content_b64": __import__("base64").b64encode(b"hello").decode("ascii"),
            }]
            dest = Path(tmp) / "dest_link"
            dest.mkdir()
            target = Path(tmp) / "escape_target.txt"
            if hasattr(os, "symlink"):
                try:
                    os.symlink(str(target), str(dest / "link.txt"))
                    saved = lf.write_manifest_files(packed_link, str(dest), 1, 2)
                    # 安全语义：解除符号链接并以常规文件原子替换，绝不穿过链接写到外部目标
                    assert not target.exists(), "must never write through symlink to outside target"
                    written_p = Path(saved[0])
                    assert written_p.is_file() and not written_p.is_symlink()
                    assert written_p.read_bytes() == b"hello"
                except (OSError, NotImplementedError):
                    pass

        # 目录拒绝
        try:
            lf.build_file_manifest(tmp)
            raise AssertionError("directory should be rejected")
        except lf.FileError:
            pass

        # 单文件超限
        big = Path(tmp) / "big.bin"
        big.write_bytes(b"x" * (1024 * 1024 + 10))
        try:
            lf.build_file_manifest(str(big), max_file_mb=1)
            raise AssertionError("oversize file should be rejected")
        except lf.FileError as exc:
            assert exc.code == "FILE_TOO_LARGE"

        # 清单路径穿越字段名拒绝
        evil = [{
            "file_id": "f2", "name": "../evil.txt", "size": 1,
            "sha256": lf.sha256_bytes(b"x"), "mime": "text/plain",
            "content_b64": __import__("base64").b64encode(b"x").decode("ascii"),
        }]
        try:
            lf.write_manifest_files(evil, str(Path(tmp) / "evil_dest"), 1, 2)
            raise AssertionError("traversal manifest should be rejected")
        except lf.FileError as exc:
            assert exc.code == "INVALID_FILENAME"
        assert not (Path(tmp) / "evil.txt").exists()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_files_return_collection_from_outbox_and_tag():
    tmp = tempfile.mkdtemp(prefix="lixret_")
    try:
        outbox = Path(tmp) / "outbox"
        outbox.mkdir()
        (outbox / "a.txt").write_bytes(b"outbox-content")
        (outbox / ".hidden").write_bytes(b"hidden")
        (outbox / "skip.part").write_bytes(b"part")
        extra = Path(tmp) / "reported.md"
        extra.write_bytes(b"# reported")
        output_text = f"完成。\n<lix_link_return>{json.dumps([str(extra), str(extra)])}</lix_link_return>"
        paths = lf.collect_return_file_paths(str(outbox), output_text, max_file_mb=1)
        names = sorted(Path(p).name for p in paths)
        assert names == ["a.txt", "reported.md"], names
        packed = lf.collect_return_files(str(outbox), output_text, return_max_file_mb=1, max_total_files_mb=2)
        by_name = {m["name"]: m for m in packed}
        assert lf.sha256_bytes(b"outbox-content") == by_name["a.txt"]["sha256"]
        assert lf.sha256_bytes(b"# reported") == by_name["reported.md"]["sha256"]
        # 非法 JSON 标签被忽略，不抛异常
        assert lf.extract_return_tag_paths("<lix_link_return>not json</lix_link_return>") == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_protocol_hmac_signature_and_nonce_replay():
    # 签名串格式必须与契约逐字一致：LIX-LINK/1.0|{network}|{device}|{ts_str}|{nonce}|{server_nonce}
    sig = sign_message("secret", "default", "A", "1700000000.123456", "n" * 32, "s" * 32)
    import hashlib
    import hmac
    expected = hmac.new(
        b"secret",
        b"LIX-LINK/1.0|default|A|1700000000.123456|" + b"n" * 32 + b"|" + b"s" * 32,
        hashlib.sha256,
    ).hexdigest()
    assert sig == expected

    hello = build_auth_hello("A", "default")
    assert hello["type"] == "auth.hello" and hello["from"] == "A"
    assert isinstance(hello["payload"]["ts"], float)
    assert hello["payload"]["ts_str"] == str(hello["payload"]["ts"])
    assert len(hello["payload"]["nonce"]) == 32

    device, hello_payload = validate_hello(hello, "default")
    assert device == "A"
    try:
        validate_hello(hello, "other-network")
        raise AssertionError("network mismatch should fail")
    except ProtocolError as exc:
        assert exc.code == "AUTH_FAILED"

    server_nonce = "s" * 32
    proof = build_auth_proof("A", "default", hello_payload, server_nonce, "secret")
    cache = NonceCache()
    verify_proof(proof, "A", "default", hello_payload, server_nonce, "secret", cache)
    # 同 nonce 重放必须 REPLAY_DETECTED
    try:
        verify_proof(proof, "A", "default", hello_payload, server_nonce, "secret", cache)
        raise AssertionError("replayed nonce should fail")
    except ProtocolError as exc:
        assert exc.code == "REPLAY_DETECTED"
    # 错误 key -> AUTH_FAILED
    hello2 = build_auth_hello("A", "default")
    _, hp2 = validate_hello(hello2, "default")
    proof_bad = build_auth_proof("A", "default", hp2, server_nonce, "wrong-secret")
    try:
        verify_proof(proof_bad, "A", "default", hp2, server_nonce, "secret", NonceCache())
        raise AssertionError("bad HMAC should fail")
    except ProtocolError as exc:
        assert exc.code == "AUTH_FAILED"
    # 时间戳偏差超过 120s
    old_ts = time.time() - 500
    from lix_link.protocol import new_nonce
    hello_old = make_envelope("auth.hello", "A", "_relay_", {
        "network": "default", "ts": old_ts, "ts_str": str(old_ts), "nonce": new_nonce(),
    })
    try:
        validate_hello(hello_old, "default")
        raise AssertionError("stale ts should fail")
    except ProtocolError as exc:
        assert exc.code == "AUTH_FAILED"


def test_protocol_envelope_validation():
    env = make_envelope("task.event", "B", "A", {"task_id": "t1", "status": "RUNNING"})
    out = validate_envelope(env)
    assert out["type"] == "task.event" and out["payload"]["task_id"] == "t1"
    for bad in (None, [], "x", {"protocol": "wrong", "type": "x"}, {"protocol": "lix-link/1.0"},
                {"protocol": "lix-link/1.0", "type": "x", "payload": []}):
        try:
            validate_envelope(bad)
            raise AssertionError(f"bad envelope accepted: {bad!r}")
        except ProtocolError as exc:
            assert exc.code == "INVALID_MESSAGE"


def test_store_idempotency_event_dedupe_and_pending_results():
    tmp = tempfile.mkdtemp(prefix="lixstore_")
    try:
        st = Store(os.path.join(tmp, "lix_link.db"))
        now = time.time()
        created = st.create_task(
            task_id="t1", root_task_id="t1", parent_task_id=None, origin_device="A",
            source_device="A", target_device="B", hop_chain_json='["A"]', report_to_json='["A"]',
            direction="in", status="ACCEPTED", progress=0.0, stage="accepted",
            message="accepted", prompt_summary="hi", created_at=now, updated_at=now,
            idempotency_key="idem-1",
        )
        assert created is True
        again = st.create_task(
            task_id="t1", root_task_id="t1", origin_device="A", source_device="A",
            target_device="B", direction="in", status="ACCEPTED", created_at=now, updated_at=now,
            idempotency_key="idem-1",
        )
        assert again is False
        assert st.get_task_by_idempotency("idem-1")["task_id"] == "t1"

        # 事件 (task_id, seq) 去重 + seq 单调
        assert st.add_event("t1", 1, "ACCEPTED", 0.0, "accepted", "a", now) is True
        assert st.add_event("t1", 1, "ACCEPTED", 0.0, "accepted", "dup", now) is False
        seq2 = st.next_event_seq("t1")
        assert seq2 == 2
        assert st.add_event("t1", seq2, "RUNNING", 10.0, "running", "r", now) is True
        assert st.next_event_seq("t1") == 3
        evs = st.list_events("t1")
        assert [e["seq"] for e in evs] == [1, 2]
        assert [e["status"] for e in evs] == ["ACCEPTED", "RUNNING"]

        # 结果去重
        assert st.add_result("r1", "t1", {"task_id": "t1", "status": "SUCCEEDED"}) is True
        assert st.add_result("r1", "t1", {"task_id": "t1", "status": "SUCCEEDED"}) is False
        assert st.has_result("r1") and st.get_result_by_task("t1")["status"] == "SUCCEEDED"

        # 待投递结果：入队、到期、ACK 清理
        spool = os.path.join(tmp, "spool.json")
        with open(spool, "w", encoding="utf-8") as f:
            json.dump({"type": "task.result"}, f)
        st.enqueue_pending_result("r1:A", "r1", "t1", "A", spool)
        rows = st.due_pending_results(now=time.time() + 1, limit=10)
        assert any(r["result_id"] == "r1" for r in rows)
        st.note_pending_attempt("r1:A", time.time() + 3)
        assert st.due_pending_results(now=time.time(), limit=10) == []
        st.touch_all_pending_due()
        assert st.due_pending_results(now=time.time() + 1, limit=10)
        cleaned = st.ack_pending_results("r1", sender="A")
        assert cleaned and not st.list_pending_results(include_acked=False)

        # 中断任务恢复：RUNNING 入站任务标记 FAILED 并返回
        st.create_task(
            task_id="t2", root_task_id="t2", parent_task_id=None, origin_device="A",
            source_device="A", target_device="B", hop_chain_json='["A"]', report_to_json='["A"]',
            direction="in", status="RUNNING", progress=40.0, stage="running",
            message="crashed", prompt_summary="hi", created_at=now, updated_at=now,
        )
        recovered = st.recover_interrupted()
        assert "t2" in recovered
        assert st.get_task("t2")["status"] == "FAILED"
        st.close()
        # close 后可自动重连读取（停机后查询不报错）
        assert st.get_task("t1")["task_id"] == "t1"
        st.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mock_executor_directives():
    tmp = tempfile.mkdtemp(prefix="lixmock_")
    try:
        cfg = LixLinkConfig(device_name="B", key=KEY, data_dir=tmp, progress_interval_sec=0.1)

        async def run_prompt(prompt: str, metadata: dict | None = None, timeout_sec: float = 5.0):
            tid = new_uuid()
            tdir = Path(tmp) / "tasks" / tid
            for sub in ("work", "inbox", "outbox"):
                (tdir / sub).mkdir(parents=True, exist_ok=True)
            ctx = TaskRunContext(
                task_id=tid, root_task_id=tid, parent_task_id=None, origin_device="A",
                source_device="A", target_device="B", hop_chain=["A"], prompt=prompt,
                metadata=metadata or {}, timeout_sec=timeout_sec, task_dir=str(tdir),
                work_dir=str(tdir / "work"), inbox_dir=str(tdir / "inbox"),
                outbox_dir=str(tdir / "outbox"), inbox_paths=[], reply_addr="",
                config=cfg, cancel_event=asyncio.Event(),
            )
            res = await MockExecutor().run(ctx)
            return res, tdir

        async def main():
            # 1) 多行 return_file 内容必须按原样写入（不能把 \n 转成 \r\n）
            content = "第一行-中文<>&|\\/\n第二行_" + uuid.uuid4().hex[:8]
            res, tdir = await run_prompt(f"return_file:回传.txt:{content}")
            assert res["status"] == "SUCCEEDED", res
            out_file = tdir / "outbox" / "回传.txt"
            assert out_file.is_file()
            assert out_file.read_bytes() == content.encode("utf-8")
            assert not (tdir / "outbox" / "mock_outbox.txt").exists()

            # 2) chain 解析：B 上 chain:B->C->D 委派给 C，子提示词 chain:C->D
            calls = []

            async def fake_delegate(target: str, sub_prompt: str):
                calls.append((target, sub_prompt))
                return {"task_id": "child-1", "status": "SUCCEEDED", "summary": "child ok",
                        "output": "child ok", "error": None,
                        "metrics": {"inbound_hop_chain": ["A", "B"]}}

            tid = new_uuid()
            tdir = Path(tmp) / "tasks" / tid
            for sub in ("work", "inbox", "outbox"):
                (tdir / sub).mkdir(parents=True, exist_ok=True)
            ctx = TaskRunContext(
                task_id=tid, root_task_id="root-1", parent_task_id=None, origin_device="A",
                source_device="A", target_device="B", hop_chain=["A"], prompt="chain:B->C->D",
                metadata={}, timeout_sec=5.0, task_dir=str(tdir), work_dir=str(tdir / "work"),
                inbox_dir=str(tdir / "inbox"), outbox_dir=str(tdir / "outbox"),
                inbox_paths=[], reply_addr="", config=cfg, cancel_event=asyncio.Event(),
                delegate=fake_delegate,
            )
            res2 = await MockExecutor().run(ctx)
            assert res2["status"] == "SUCCEEDED", res2
            assert calls == [("C", "chain:C->D")], calls
            assert "MOCK_CHAIN_DONE:B->C" in res2["output"]
            mc = res2["metrics"]["mock_chain"]
            assert mc["root_task_id"] == "root-1" and mc["origin_device"] == "A"
            assert mc["outgoing_hop_chain"] == ["A", "B"]

            # 3) sleep / 取消 / timeout 基本行为
            res_sleep, _ = await run_prompt("sleep:0.25 no_outbox")
            assert res_sleep["status"] == "SUCCEEDED" and res_sleep["metrics"]["slept_sec"] >= 0.2
            res_meta, _ = await run_prompt("nothing", metadata={"mock_sleep": 0.2})
            assert res_meta["status"] == "SUCCEEDED"
            res_timeout, _ = await run_prompt("sleep:3 no_outbox", timeout_sec=0.35)
            assert res_timeout["status"] == "TIMEOUT" and res_timeout["error"] == "TASK_TIMEOUT"
            res_fail, _ = await run_prompt("mock_fail no_outbox")
            assert res_fail["status"] == "FAILED" and res_fail["error"] == "EXEC_FAILED"

        asyncio.run(main())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ensure_config_file_public_and_chmod_600():
    tmp = tempfile.mkdtemp(prefix="lixchildcfg_")
    try:
        cfg = LixLinkConfig(
            device_name="B", key="ultra-secret-network-key-000111",
            device_keys={"B": "ultra-secret-self-key"}, server_url="ws://127.0.0.1:9/ws",
            data_dir=tmp,
        )
        # 即便原 config.config_file 指向含密钥的旧文件，也绝不复制它
        legacy = os.path.join(tmp, "lix_link_config.json")
        with open(legacy, "w", encoding="utf-8") as f:
            json.dump(cfg.to_dict(), f)
        cfg.config_file = legacy
        task_dir = os.path.join(tmp, "tasks", "t1")
        os.makedirs(task_dir, exist_ok=True)
        real_chmod = os.chmod
        calls = []

        def spy_chmod(path, mode, *a, **k):
            calls.append((str(path), mode))
            return real_chmod(path, mode, *a, **k)

        with mock.patch("os.chmod", side_effect=spy_chmod):
            path = _ensure_config_file(cfg, task_dir)
        assert os.path.basename(path) == "child_config.json"
        assert os.path.dirname(os.path.abspath(path)) == os.path.abspath(task_dir)
        raw = Path(path).read_text(encoding="utf-8")
        assert "ultra-secret-network-key-000111" not in raw
        assert "ultra-secret-self-key" not in raw
        data = json.loads(raw)
        assert "key" not in data and "device_keys" not in data
        assert data["device_name"] == "B"
        assert data["server_url"] == "ws://127.0.0.1:9/ws"
        assert any("child_config.json" in os.path.abspath(p) and mode == 0o600 for p, mode in calls), calls
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ──────────────────────────── 集成测试 ────────────────────────────


def test_healthz_and_direct_lan_roundtrip():
    """(a) A→B 局域网直连（无中继）：/healthz、执行、事件 seq、回传文件落盘、peers 列表。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixlan_")
        nodes = []
        try:
            b, ddir_b = await _make_node("B", tmp, executor_mode="mock")
            nodes.append(b)
            b_url = f"ws://127.0.0.1:{b.listen_port}/lix-link"

            code, body = await _http_get(b.listen_port, "/healthz")
            assert code == 200, body[:200]
            hz = json.loads(body.decode("utf-8"))
            assert hz["ok"] is True and hz["service"] == "lix-link-node"
            assert hz["device"] == "B" and hz["listen_port"] == b.listen_port

            a, _ = await _make_node("A", tmp, mode="direct", server_url=None, peers={"B": b_url})
            nodes.append(a)

            content = "回传字节-中文<>&|\\/\n第二行_" + uuid.uuid4().hex[:8]
            prompt = f"return_file:回传产物_lan.txt:{content}"
            res = await asyncio.wait_for(
                a.submit_task("B", prompt, wait=True, wait_timeout=15, timeout_sec=20), timeout=25,
            )
            assert res["status"] == "SUCCEEDED", res
            root = res["task_id"]
            assert res["root_task_id"] == root
            saved = res.get("saved_files") or []
            assert saved, res
            target = Path(saved[0])
            assert target.is_file()
            assert ddir_b != target.parent
            assert target.parent.name == "files" and "results" in target.parts
            assert target.read_bytes() == content.encode("utf-8")
            assert "MOCK_DONE:B" in (res.get("output") or "")

            # B 侧确实执行并成功
            b_rec = b.get_task_status(root)
            assert b_rec and b_rec["status"] == "SUCCEEDED"
            assert b_rec["direction"] == "in" and b_rec["source_device"] == "A"

            # A 侧事件：seq 严格递增，包含 ACCEPTED/RUNNING/SUCCEEDED（term）
            a_rec = a.get_task_status(root)
            assert a_rec and a_rec["status"] == "SUCCEEDED"
            evs = a_rec.get("events") or []
            seqs = [int(e["seq"]) for e in evs]
            assert len(evs) >= 2 and all(seqs[i] < seqs[i + 1] for i in range(len(seqs) - 1)), seqs
            statuses = [str(e.get("status")) for e in evs]
            assert "RUNNING" in statuses and "SUCCEEDED" in statuses, statuses
            assert [e["seq"] for e in a.get_events(root)] == seqs

            # peers: 只有 B，不含 _relay_ 与本机
            peers = await a.list_peers()
            names = [p.get("device") for p in peers]
            assert "B" in names and "A" not in names and "_relay_" not in names
            assert len(a.list_tasks()) >= 1

            # 发送附件：B inbox 落盘且 sha256 一致
            attach = Path(tmp) / "输入.txt"
            attach.write_bytes("附件内容-中文\nsecond".encode("utf-8"))
            res2 = await asyncio.wait_for(
                a.submit_task("B", "no_outbox 读取附件", files=[str(attach)],
                              wait=True, wait_timeout=15, timeout_sec=20), timeout=25,
            )
            assert res2["status"] == "SUCCEEDED", res2
            inbox_file = ddir_b / "tasks" / res2["task_id"] / "inbox" / attach.name
            assert inbox_file.is_file() and inbox_file.read_bytes() == attach.read_bytes()
        finally:
            await _stop_nodes(nodes)
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())


def test_relay_roundtrip_and_peer_listing():
    """(b) A→B 经极简测试中继：在线列表、跨中继执行与回传、list_peers 过滤 _relay_。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixrelay_")
        relay = MiniRelay()
        await relay.start()
        nodes = []
        try:
            b, _ = await _make_node("B", tmp, mode="relay", server_url=relay.url)
            a, _ = await _make_node("A", tmp, mode="relay", server_url=relay.url)
            nodes = [a, b]
            ok = await _await_cond(lambda: {"A", "B"} <= set(relay._clients), timeout=8)
            assert ok, f"nodes did not register on relay: {list(relay._clients)}"

            res = await asyncio.wait_for(
                a.submit_task("B", "sleep:0.25 return_file:relay_out.txt:from-relay",
                              wait=True, wait_timeout=15, timeout_sec=20), timeout=25,
            )
            assert res["status"] == "SUCCEEDED", res
            assert res.get("saved_files"), res
            saved = Path(res["saved_files"][0])
            assert saved.is_file() and saved.read_bytes() == b"from-relay"

            peers = await a.list_peers()
            names = [p.get("device") for p in peers]
            assert "B" in names and "_relay_" not in names and "A" not in names, peers
            b_peer = next(p for p in peers if p.get("device") == "B")
            assert b_peer.get("online") is True

            # 通过中继 peer.list 能刷新缓存在线列表
            a._last_relay_peers_ts = 0.0
            await a.list_peers()
            assert any((d.get("device") or d.get("name")) == "B" for d in a._last_relay_peers)
        finally:
            await _stop_nodes(nodes)
            await relay.stop()
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())


def test_multihop_chain_a_b_c_d():
    """(c1) A→B→C→D 多跳：origin/source/hop_chain/parent/root 全链路溯源。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixchain_")
        relay = MiniRelay()
        await relay.start()
        nodes = []
        try:
            for name in ("A", "B", "C", "D"):
                n, _ = await _make_node(name, tmp, mode="relay", server_url=relay.url, max_hops=8)
                nodes.append(n)
            a, b, c, d = nodes
            ok = await _await_cond(lambda: {"A", "B", "C", "D"} <= set(relay._clients), timeout=8)
            assert ok, list(relay._clients)

            res = await asyncio.wait_for(
                a.submit_task("B", "chain:B->C->D", wait=True, wait_timeout=30, timeout_sec=40), timeout=45,
            )
            assert res["status"] == "SUCCEEDED", res
            root = res["task_id"]
            assert res["root_task_id"] == root
            blob = json.dumps(res, ensure_ascii=False, default=str)
            assert "MOCK_CHAIN_DONE" in blob or "mock_chain" in blob
            assert "MOCK_CHAIN_DONE:B->C" in (res.get("output") or "")

            b_in = _find_task(b, direction="in", target="B", root_task_id=root)
            c_in = _find_task(c, direction="in", target="C", root_task_id=root)
            d_in = _find_task(d, direction="in", target="D", root_task_id=root)
            assert b_in and c_in and d_in, (b_in, c_in, d_in)

            assert b_in["task_id"] == root
            assert b_in["origin_device"] == "A" and b_in["source_device"] == "A"
            assert b_in["hop_chain"] == ["A"]

            assert c_in["origin_device"] == "A"
            assert c_in["source_device"] == "B"
            assert c_in["hop_chain"] == ["A", "B"]
            assert c_in["parent_task_id"] == b_in["task_id"]
            assert c_in["root_task_id"] == root
            assert c_in["task_id"] != root

            assert d_in["origin_device"] == "A"
            assert d_in["source_device"] == "C"
            assert d_in["hop_chain"] == ["A", "B", "C"]
            assert d_in["parent_task_id"] == c_in["task_id"]
            assert d_in["root_task_id"] == root
            assert d_in["task_id"] != root and d_in["task_id"] != c_in["task_id"]

            # 各跳均终态成功
            for rec in (b_in, c_in, d_in):
                assert rec["status"] == "SUCCEEDED", rec

            # A 的根任务终态成功且保留祖先结果
            a_rec = a.get_task_status(root)
            assert a_rec and a_rec["status"] == "SUCCEEDED"
            # 链式 5 节点：A→B→C→D→E
            e, _ = await _make_node("E", tmp, mode="relay", server_url=relay.url, max_hops=8)
            nodes.append(e)
            assert await _await_cond(lambda: "E" in relay._clients, timeout=8)
            res_e = await asyncio.wait_for(
                a.submit_task("B", "chain:B->C->D->E", wait=True, wait_timeout=40, timeout_sec=50), timeout=55,
            )
            assert res_e["status"] == "SUCCEEDED", res_e
            root_e = res_e["task_id"]
            e_in = _find_task(e, direction="in", target="E", root_task_id=root_e)
            assert e_in, e.list_tasks()
            assert e_in["hop_chain"] == ["A", "B", "C", "D"]
            assert e_in["origin_device"] == "A" and e_in["source_device"] == "D"
            assert e_in["root_task_id"] == root_e
        finally:
            await _stop_nodes(nodes)
            await relay.stop()
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())


def test_cycle_and_hop_limit_rejections():
    """(c2) 防环（原始帧 + 链式 A→B→A）与 hop 上限（len>=max_hops、硬上限 32、len 32 放行）。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixcycle_")
        relay = MiniRelay()
        await relay.start()
        nodes = []
        try:
            b, ddir_b = await _make_node("B", tmp, mode="direct", server_url=None, max_hops=8,
                                         allow_cycles=False)
            nodes.append(b)
            b_uri = f"ws://127.0.0.1:{b.listen_port}/lix-link"

            # 1) 原始帧：hop_chain 已含目标 B → CYCLE_DETECTED（ack 或 event 带 code）
            ws, ok = await _raw_handshake(b_uri, "C", KEY)
            try:
                assert ok.get("type") == "auth.ok", ok
                tid = new_uuid()
                payload = _make_task_payload(tid, "B", origin="A", source="C", hop_chain=["A", "B", "C"])
                env = make_envelope("task.submit", "C", "B", payload)
                await ws.send(json.dumps(env, ensure_ascii=False))
                frames = await _collect_frames_until(
                    ws,
                    lambda f: f.get("type") == "task.ack" and (f.get("payload") or {}).get("task_id") == tid,
                    timeout=6,
                )
                acks = [f for f in frames if f.get("type") == "task.ack"
                        and (f.get("payload") or {}).get("task_id") == tid]
                assert acks, frames
                ap = acks[0]["payload"]
                assert ap.get("status") == "REJECTED" and ap.get("code") == "CYCLE_DETECTED", ap
            finally:
                await ws.close()

            b_rec = b.get_task_status(tid)
            assert b_rec is None or b_rec["status"] == "REJECTED", b_rec
            assert not (ddir_b / "tasks" / tid / "work").exists()

            # 2) 端到端 A→B→A 环路：不得挂死、必须落 CYCLE_DETECTED 证据
            a, ddir_a = await _make_node("A", tmp, mode="direct", server_url=None,
                                         peers={"B": b_uri}, allow_cycles=False)
            nodes.append(a)
            res = await asyncio.wait_for(
                a.submit_task("B", "chain:B->A", wait=True, wait_timeout=12, timeout_sec=15), timeout=20,
            )
            assert res["status"] != "TIMEOUT_WAITING_ACK", res
            assert "CYCLE_DETECTED" in json.dumps(res, ensure_ascii=False, default=str), res
            # 任务数有界（不递归爆炸）
            assert len(a.list_tasks()) <= 8 and len(b.list_tasks()) <= 8

            # 3) max_hops=3：len(hop_chain)==3 必须 HOP_LIMIT_EXCEEDED
            b3, _ = await _make_node("Bmax", tmp, mode="direct", server_url=None, max_hops=3)
            nodes.append(b3)
            ws3, ok3 = await _raw_handshake(f"ws://127.0.0.1:{b3.listen_port}/lix-link", "S1", KEY)
            try:
                assert ok3.get("type") == "auth.ok", ok3
                tid3 = new_uuid()
                p3 = _make_task_payload(tid3, "Bmax", origin="O1", source="S1",
                                        hop_chain=["O1", "N1", "S1"], max_hops=3)
                await ws3.send(json.dumps(make_envelope("task.submit", "S1", "Bmax", p3), ensure_ascii=False))
                frames3 = await _collect_frames_until(
                    ws3,
                    lambda f: f.get("type") == "task.ack" and (f.get("payload") or {}).get("task_id") == tid3,
                    timeout=6,
                )
                acks3 = [f for f in frames3 if f.get("type") == "task.ack"
                         and (f.get("payload") or {}).get("task_id") == tid3]
                assert acks3 and acks3[0]["payload"].get("status") == "REJECTED"
                assert acks3[0]["payload"].get("code") == "HOP_LIMIT_EXCEEDED", acks3
            finally:
                await ws3.close()

            # 4) max_hops=64：len 33 硬上限拒绝 HOP_LIMIT_EXCEEDED；len 32 放行（不拒绝）
            bw, _ = await _make_node("Bwide", tmp, mode="direct", server_url=None, max_hops=64)
            nodes.append(bw)
            ws4, ok4 = await _raw_handshake(f"ws://127.0.0.1:{bw.listen_port}/lix-link", "S1", KEY)
            try:
                assert ok4.get("type") == "auth.ok", ok4
                tid33 = new_uuid()
                hops33 = ["O1"] + [f"N{i}" for i in range(31)] + ["S1"]
                p33 = _make_task_payload(tid33, "Bwide", origin="O1", source="S1",
                                         hop_chain=hops33, max_hops=64, prompt="no_outbox")
                await ws4.send(json.dumps(make_envelope("task.submit", "S1", "Bwide", p33), ensure_ascii=False))
                frames33 = await _collect_frames_until(
                    ws4,
                    lambda f: f.get("type") == "task.ack" and (f.get("payload") or {}).get("task_id") == tid33,
                    timeout=6,
                )
                acks33 = [f for f in frames33 if f.get("type") == "task.ack"
                          and (f.get("payload") or {}).get("task_id") == tid33]
                assert acks33 and acks33[0]["payload"].get("status") == "REJECTED"
                assert acks33[0]["payload"].get("code") == "HOP_LIMIT_EXCEEDED", acks33

                tid32 = new_uuid()
                hops32 = ["O1"] + [f"N{i}" for i in range(30)] + ["S1"]
                p32 = _make_task_payload(tid32, "Bwide", origin="O1", source="S1",
                                         hop_chain=hops32, max_hops=64, prompt="no_outbox")
                await ws4.send(json.dumps(make_envelope("task.submit", "S1", "Bwide", p32), ensure_ascii=False))
                frames32 = await _collect_frames_until(
                    ws4,
                    lambda f: f.get("type") == "task.ack" and (f.get("payload") or {}).get("task_id") == tid32,
                    timeout=6,
                )
                acks32 = [f for f in frames32 if f.get("type") == "task.ack"
                          and (f.get("payload") or {}).get("task_id") == tid32]
                assert acks32 and acks32[0]["payload"].get("status") in ("ACCEPTED", "QUEUED"), acks32
            finally:
                await ws4.close()
        finally:
            await _stop_nodes(nodes)
            await relay.stop()
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())


def test_acl_rejection_and_wrong_key():
    """(d) allowed_senders 白名单拒绝 UNAUTHORIZED_SENDER（不落 inbox/work）+ 错误 key → auth.error + close 4401。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixacl_")
        nodes = []
        try:
            c, ddir_c = await _make_node("C", tmp, mode="direct", server_url=None, allowed_senders=["A"])
            nodes.append(c)
            uri = f"ws://127.0.0.1:{c.listen_port}/lix-link"

            # 1) 发送方 B 不在 allowed_senders=["A"] → REJECTED UNAUTHORIZED_SENDER
            ws, ok = await _raw_handshake(uri, "B", KEY)
            try:
                assert ok.get("type") == "auth.ok", ok
                tid = new_uuid()
                p = _make_task_payload(tid, "C", origin="B", source="B", hop_chain=["B"])
                await ws.send(json.dumps(make_envelope("task.submit", "B", "C", p), ensure_ascii=False))
                frames = await _collect_frames_until(
                    ws,
                    lambda f: f.get("type") == "task.ack" and (f.get("payload") or {}).get("task_id") == tid,
                    timeout=6,
                )
                acks = [f for f in frames if f.get("type") == "task.ack"
                        and (f.get("payload") or {}).get("task_id") == tid]
                assert acks, frames
                ap = acks[0]["payload"]
                assert ap.get("status") == "REJECTED" and ap.get("code") == "UNAUTHORIZED_SENDER", ap
                # REJECTED 不发 task.result
                assert not any(f.get("type") == "task.result"
                               and (f.get("payload") or {}).get("task_id") == tid for f in frames)
            finally:
                await ws.close()
            await asyncio.sleep(0.2)
            rec = c.get_task_status(tid)
            assert rec and rec["status"] == "REJECTED", rec
            assert not (ddir_c / "tasks" / tid / "work").exists()
            assert not (ddir_c / "tasks" / tid / "inbox").exists()

            # 2) allowed_senders=["A"] 时 A 发送应被接受
            a_ws, ok_a = await _raw_handshake(uri, "A", KEY)
            try:
                assert ok_a.get("type") == "auth.ok", ok_a
            finally:
                await a_ws.close()

            # 3) 错误 key：auth.error(AUTH_FAILED) 后 close 4401
            ws_bad = await websockets.connect(uri, proxy=None, max_size=MAX_FRAME_BYTES)
            try:
                hello = build_auth_hello("B", "default")
                await ws_bad.send(json.dumps(hello, ensure_ascii=False))
                chal = json.loads(await asyncio.wait_for(ws_bad.recv(), timeout=5))
                assert chal.get("type") == "auth.challenge", chal
                server_nonce = chal["payload"]["server_nonce"]
                proof = build_auth_proof("B", "default", hello["payload"], server_nonce, WRONG_KEY)
                await ws_bad.send(json.dumps(proof, ensure_ascii=False))
                err = json.loads(await asyncio.wait_for(ws_bad.recv(), timeout=5))
                assert err.get("type") == "auth.error", err
                assert (err.get("payload") or {}).get("code") == "AUTH_FAILED", err
                close_code = None
                try:
                    await asyncio.wait_for(ws_bad.recv(), timeout=5)
                except websockets.exceptions.ConnectionClosed as exc:
                    close_code = exc.rcvd.code if exc.rcvd is not None else getattr(ws_bad, "close_code", None)
                assert close_code == 4401, f"expected close 4401, got {close_code}"
            finally:
                try:
                    await ws_bad.close()
                except Exception:
                    pass

            # 4) 未认证直连发业务帧：不得执行/接受（连接不进入业务循环）
            ws_unauth = await websockets.connect(uri, proxy=None, max_size=MAX_FRAME_BYTES)
            try:
                tid_u = new_uuid()
                p_u = _make_task_payload(tid_u, "A", origin="A", source="A", hop_chain=["A"])
                await ws_unauth.send(json.dumps(make_envelope("task.submit", "A", "C", p_u), ensure_ascii=False))
                await asyncio.sleep(0.5)
                assert c.get_task_status(tid_u) is None or c.get_task_status(tid_u)["status"] != "RUNNING"
            finally:
                await ws_unauth.close()
        finally:
            await _stop_nodes(nodes)
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())


def test_subprocess_env_and_files_never_leak_key():
    """P1 安全：子进程 env / link_context.json / child_config.json / node_endpoint.json 均不得含网络密钥。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixsub_")
        nodes = []
        try:
            secret = "TOP-SECRET-NETWORK-KEY-" + uuid.uuid4().hex
            script = Path(tmp) / "probe_env.py"
            script.write_text(
                "import json, os, sys\n"
                "outbox = sys.argv[1]\n"
                "def _read(p):\n"
                "    try:\n"
                "        return open(p, 'r', encoding='utf-8').read() if p and os.path.isfile(p) else None\n"
                "    except Exception as e:\n"
                "        return f'ERR:{e}'\n"
                "env = {k: v for k, v in os.environ.items() if 'LIX_LINK' in k.upper()}\n"
                "report = {\n"
                "    'env_keys': sorted(env.keys()),\n"
                "    'env_values': env,\n"
                "    'context_file': os.environ.get('LIX_LINK_CONTEXT_FILE'),\n"
                "    'context_raw': _read(os.environ.get('LIX_LINK_CONTEXT_FILE')),\n"
                "    'config_file': os.environ.get('LIX_LINK_CONFIG_FILE'),\n"
                "    'config_raw': _read(os.environ.get('LIX_LINK_CONFIG_FILE')),\n"
                "    'endpoint_file': os.environ.get('LIX_LINK_CONTROL_FILE'),\n"
                "    'endpoint_raw': _read(os.environ.get('LIX_LINK_CONTROL_FILE')),\n"
                "    'cwd': os.getcwd(),\n"
                "}\n"
                "open(os.path.join(outbox, 'leak_report.json'), 'w', encoding='utf-8').write(\n"
                "    json.dumps(report, ensure_ascii=False))\n"
                "print('PROBE_OK')\n",
                encoding="utf-8",
            )
            b, ddir_b = await _make_node(
                "B", tmp, mode="direct", server_url=None, key=secret, executor_mode="subprocess",
                executor_command=[sys.executable, str(script), "{outbox_dir}"],
            )
            nodes.append(b)
            a, _ = await _make_node(
                "A", tmp, mode="direct", server_url=None, key=secret,
                peers={"B": f"ws://127.0.0.1:{b.listen_port}/lix-link"},
            )
            nodes.append(a)

            res = await asyncio.wait_for(
                a.submit_task("B", "hello probe", wait=True, wait_timeout=30, timeout_sec=40), timeout=45,
            )
            assert res["status"] == "SUCCEEDED", res
            tid = res["task_id"]

            report_path = ddir_b / "tasks" / tid / "outbox" / "leak_report.json"
            assert report_path.is_file(), list((ddir_b / "tasks" / tid).rglob("*"))
            report = json.loads(report_path.read_text(encoding="utf-8"))

            # 1) env 中无密钥变量，且任何 LIX_LINK_* 值不含密钥
            assert "LIX_LINK_KEY" not in report["env_keys"], report["env_keys"]
            assert "LIX_LINK_DEVICE_KEYS_JSON" not in report["env_keys"]
            assert "LIX_LINK_KEY_FILE" not in report["env_keys"]
            assert "LIX_LINK_TASK_ID" in report["env_keys"]
            assert "LIX_LINK_CONTROL_FILE" in report["env_keys"]
            assert secret not in json.dumps(report["env_values"], ensure_ascii=False)

            # 2) context / config / endpoint 文件内容均不含密钥
            assert report["context_raw"], "context file must be readable by child"
            assert report["config_raw"], "public child config must be readable by child"
            assert report["endpoint_raw"], "endpoint file must exist"
            for label in ("context_raw", "config_raw", "endpoint_raw"):
                assert secret not in report[label], f"secret leaked in {label}"
            ctx_obj = json.loads(report["context_raw"])
            cfg_obj = json.loads(report["config_raw"])
            ep_obj = json.loads(report["endpoint_raw"])
            assert "key" not in cfg_obj and "device_keys" not in cfg_obj
            assert os.path.basename(report["config_file"]) == "child_config.json"
            assert os.path.dirname(os.path.abspath(report["config_file"])) == os.path.abspath(str(ddir_b / "tasks" / tid))
            assert "control_url" in ctx_obj and ctx_obj.get("control_token")
            assert "control_url" in ep_obj and ep_obj.get("control_token")
            assert secret not in json.dumps(ctx_obj) and secret not in json.dumps(ep_obj)

            # 3) 整个 data_dir 下（除 SQLite 中节点自身配置路径/内存外）不应有包含密钥的明文配置文件
            hits = []
            for p in Path(tmp).rglob("*"):
                if p.is_file() and p.suffix.lower() in (".json", ".log", ".txt", ".md"):
                    try:
                        if secret in p.read_text(encoding="utf-8", errors="ignore"):
                            hits.append(str(p))
                    except OSError:
                        pass
            assert not hits, f"network key leaked into plaintext files: {hits}"
        finally:
            await _stop_nodes(nodes)
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())


# ──────────────────────────── 插件 / 配置 / 命令测试 ────────────────────────────


def _load_plugin_module():
    plugin_path = ROOT / "plugins" / "lix_link.py"
    spec = importlib.util.spec_from_file_location("lix_link_plugin_under_test", str(plugin_path))
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _FakeRpcServer:
    """本地假 IPC 控制端点（HTTP POST /rpc），用于插件走 RPC 分支的测试。"""

    def __init__(self, token: str, responses: dict):
        self.token = token
        self.responses = responses
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    body = {}
                outer.requests.append(body)
                if body.get("token") != outer.token:
                    resp = {"ok": False, "error": "unauthorized"}
                else:
                    m = body.get("method")
                    if m in outer.responses:
                        resp = {"ok": True, "result": outer.responses[m]}
                    else:
                        resp = {"ok": False, "error": f"unknown method {m}"}
                data = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/rpc"

    def close(self):
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass


def test_plugin_schema_config_loading_and_local_queries():
    """(e) 插件加载、ENABLE_LIX_LINK、input_schema、安全分级、本地 SQLite 查询兜底与子进程禁用自建节点。"""
    from lix_core import safety

    # plugins_config.py 开关与 _get_enabled_plugins 识别
    cfg_src = (ROOT / "plugins_config.py").read_text(encoding="utf-8")
    assert "ENABLE_LIX_LINK = True" in cfg_src
    import unified_tool_manager as utm
    dummy = object.__new__(utm.UnifiedToolManager)
    enabled = utm.UnifiedToolManager._get_enabled_plugins(dummy, str(ROOT / "plugins"))
    assert enabled and "lix_link" in enabled

    # safety 分级
    assert safety.tier_of("lix_link", {"operation": "status"}) == safety.TIER_READ
    assert safety.tier_of("lix_link", {"operation": "send"}) == safety.TIER_EXEC
    assert safety.plan_is_write_operation("lix_link", {"operation": "send"}) is True
    assert safety.plan_is_write_operation("lix_link", {"operation": "cancel"}) is True
    assert safety.plan_is_write_operation("lix_link", {"operation": "status"}) is False

    mod = _load_plugin_module()
    plugin = mod.Liugin()
    assert plugin.name == "lix_link"
    schema = plugin.input_schema
    ops = schema["properties"]["operation"]["enum"]
    for op in ("send", "status", "result", "events", "peers", "list_tasks", "cancel", "start_node", "stop_node"):
        assert op in ops, ops
    assert "operation" in schema.get("required", [])
    for prop in ("target", "prompt", "files", "wait", "wait_timeout", "timeout_sec", "task_id"):
        assert prop in schema["properties"], prop
    assert schema["properties"]["wait"]["default"] is True
    assert schema["properties"]["wait_timeout"]["default"] == 300
    assert schema["properties"]["timeout_sec"]["default"] == 1800

    # set_cli 注册 /link 命令
    class _FakeCli:
        def __init__(self):
            self.liugin_commands = {}

        def register_liugin_command(self, command, handler):
            self.liugin_commands[command] = handler

    cli = _FakeCli()
    plugin.set_cli(cli)
    assert "link" in cli.liugin_commands and callable(cli.liugin_commands["link"])

    # 隔离环境：不触碰真实 ~/.lix 端点缓存与 HOME
    tmp = tempfile.mkdtemp(prefix="lixplug_")
    old_env = dict(os.environ)
    try:
        for k in list(os.environ):
            if k.startswith("LIX_LINK_"):
                os.environ.pop(k, None)
        os.environ["HOME"] = tmp
        os.environ["USERPROFILE"] = tmp
        os.environ["LIX_LINK_DATA_DIR"] = tmp
        mod._ENDPOINT_CACHE.update({"url": None, "token": None, "ts": 0.0})

        # 写一份本地 SQLite 任务记录，验证查询类操作在无守护进程时走 SQLite 兜底
        db_dir = Path(tmp) / "box_local"
        db_dir.mkdir(parents=True, exist_ok=True)
        st = Store(str(db_dir / "lix_link.db"))
        now = time.time()
        st.create_task(
            task_id="11111111-1111-4111-8111-111111111111",
            root_task_id="11111111-1111-4111-8111-111111111111", parent_task_id=None,
            origin_device="A", source_device="A", target_device="B",
            hop_chain_json='["A"]', report_to_json='["A"]', direction="out",
            status="SUCCEEDED", progress=100.0, stage="done", message="MOCK_DONE:B:hi",
            prompt_summary="hi", result_json=json.dumps({
                "task_id": "11111111-1111-4111-8111-111111111111", "status": "SUCCEEDED",
                "summary": "MOCK_DONE:B:hi", "output": "MOCK_DONE:B:hi", "saved_files": [],
            }), created_at=now, updated_at=now, finished_at=now,
        )
        st.add_event("11111111-1111-4111-8111-111111111111", 1, "ACCEPTED", 0.0, "accepted", "ok", now)
        st.close()
        os.environ["LIX_LINK_DATA_DIR"] = str(db_dir)

        res_status = plugin.execute(operation="status", task_id="11111111-1111-4111-8111-111111111111")
        assert res_status.success is True, res_status
        assert "SUCCEEDED" in (res_status.message or "")
        res_list = plugin.execute(operation="list_tasks", limit=5)
        assert res_list.success is True and "11111111" in (res_list.message or "")
        res_events = plugin.execute(operation="events", task_id="11111111-1111-4111-8111-111111111111")
        assert res_events.success is True and "ACCEPTED" in (res_events.message or "")
        res_peers = plugin.execute(operation="peers")
        assert res_peers.success is True

        # 子进程场景：RPC 不可达时禁止自建 LinkNode，必须返回 NODE_IPC_UNAVAILABLE
        ctx_file = os.path.join(tmp, "link_context.json")
        with open(ctx_file, "w", encoding="utf-8") as f:
            json.dump({
                "task_id": "22222222-2222-4222-8222-222222222222",
                "device_name": "B",
                "control_url": "http://127.0.0.1:1/rpc",
                "control_token": "deadbeef",
                "hop_chain": ["A", "B"],
            }, f)
        os.environ["LIX_LINK_TASK_ID"] = "22222222-2222-4222-8222-222222222222"
        os.environ["LIX_LINK_CONTEXT_FILE"] = ctx_file
        mod._ENDPOINT_CACHE.update({"url": None, "token": None, "ts": 0.0})
        res_child = plugin.execute(operation="send", target="C", prompt="hi", wait=False)
        assert res_child.success is False, res_child
        assert "NODE_IPC_UNAVAILABLE" in (res_child.error or ""), res_child.error
        assert (res_child.data or {}).get("code") == "NODE_IPC_UNAVAILABLE"
        assert res_child.error_code == 300
        assert mod._STANDALONE_NODE.get("node") is None

        res_child_start = plugin.execute(operation="start_node")
        assert res_child_start.success is False and "NODE_IPC_UNAVAILABLE" in (res_child_start.error or "")
    finally:
        for k in list(os.environ):
            if k.startswith("LIX_LINK_"):
                os.environ.pop(k, None)
        os.environ.clear()
        os.environ.update(old_env)
        mod._ENDPOINT_CACHE.update({"url": None, "token": None, "ts": 0.0})
        shutil.rmtree(tmp, ignore_errors=True)


def test_plugin_command_handler_concise_output():
    """`/link` command_handler：RPC 优先、输出 ≤5 行且 ≤480 字符、无守护进程 status/config 正常。"""
    mod = _load_plugin_module()
    plugin = mod.Liugin()
    tmp = tempfile.mkdtemp(prefix="lixcmd_")
    old_env = dict(os.environ)
    fake_rpc = None
    try:
        for k in list(os.environ):
            if k.startswith("LIX_LINK_"):
                os.environ.pop(k, None)
        os.environ["HOME"] = tmp
        os.environ["USERPROFILE"] = tmp
        os.environ["LIX_LINK_DATA_DIR"] = tmp
        mod._ENDPOINT_CACHE.update({"url": None, "token": None, "ts": 0.0})

        def _check(text: str, label: str):
            assert isinstance(text, str) and text.strip(), label
            lines = text.split("\n")
            assert len(lines) <= 5, f"{label}: {len(lines)} lines: {lines}"
            assert len(text) <= 480, f"{label}: len={len(text)} > 480\n{text}"
            return lines

        # 无守护进程：status / config / 缺参 send / 未知子命令
        out_status = plugin.command_handler("status")
        lines = _check(out_status, "status(no daemon)")
        assert "Lix Link" in lines[0]
        out_config = plugin.command_handler("config")
        _check(out_config, "config")
        assert "device_name=" in out_config and "key=" in out_config
        assert "secret" not in out_config.lower()
        out_bad = plugin.command_handler("bogus")
        _check(out_bad, "bogus")
        out_send_usage = plugin.command_handler("send")
        _check(out_send_usage, "send usage")
        assert "用法" in out_send_usage

        # 假 RPC 端点：/link status 与 /link send 走 RPC 且保持 4 行 / ≤478 字符
        token = "cmd-token-" + uuid.uuid4().hex[:10]
        saved_path = str(Path(tmp) / "results" / "33333333" / "files" / "out.txt")
        fake_rpc = _FakeRpcServer(token, {
            "node_info": {
                "device_name": "A", "listen_host": "127.0.0.1", "listen_port": 9295,
                "mode": "auto", "server_url": "ws://127.0.0.1:9999/ws", "relay_connected": True,
                "executor_mode": "mock", "total_tasks": 3,
                "task_status_counts": {"SUCCEEDED": 2, "RUNNING": 1}, "active_tasks": 1,
                "data_dir": tmp,
            },
            "submit_task": {
                "task_id": "33333333-3333-4333-8333-333333333333",
                "root_task_id": "33333333-3333-4333-8333-333333333333",
                "status": "SUCCEEDED",
                "summary": "MOCK_DONE:B:hello 这是很长的摘要" + ("很" * 200),
                "output": "MOCK_DONE:B:hello 输出内容" + ("详" * 1000),
                "saved_files": [saved_path],
            },
        })
        ep_file = os.path.join(tmp, "node_endpoint.json")
        with open(ep_file, "w", encoding="utf-8") as f:
            json.dump({
                "url": fake_rpc.url, "control_url": fake_rpc.url,
                "token": token, "control_token": token,
                "device_name": "A", "data_dir": tmp,
            }, f)
        os.environ["LIX_LINK_CONTROL_FILE"] = ep_file
        mod._ENDPOINT_CACHE.update({"url": None, "token": None, "ts": 0.0})

        out_rpc_status = plugin.command_handler("status")
        lines = _check(out_rpc_status, "status(rpc)")
        assert "A" in lines[0] and "9295" in lines[0]

        out_send = plugin.command_handler("send B 分析日志 --no-wait")
        lines = _check(out_send, "send(rpc)")
        assert len(lines) <= 4
        assert "33333333-3333-4333-8333-333333333333" in out_send
        assert "SUCCEEDED" in out_send
        assert "saved_files" not in out_send  # 不放原始 JSON
        # 确认真的走了 RPC，并带上了 target/prompt
        methods = [r.get("method") for r in fake_rpc.requests]
        assert "submit_task" in methods, methods
        sub_req = next(r for r in fake_rpc.requests if r.get("method") == "submit_task")
        params = sub_req.get("params") or {}
        assert params.get("target") == "B" and "分析日志" in params.get("prompt", "")
        assert params.get("wait") is False
        # 完整输出落盘到文件
        out_dir = Path(tmp) / "results" / "33333333-3333-4333-8333-333333333333" / "files"
        assert (out_dir / "link_send_output.txt").is_file()

        # 满载输出（超长摘要 + 超长回传路径）也必须 ≤480 字符 ≤5 行
        long_path = "C:/" + "very_long_directory_name/" * 20 + "out.txt"
        fake_rpc.responses["submit_task"].update({
            "summary": "长" * 900, "saved_files": [long_path, long_path + "2"],
        })
        out_long = plugin.command_handler("send B " + ("长" * 300) + " --no-wait")
        _check(out_long, "send(long)")
    finally:
        if fake_rpc is not None:
            fake_rpc.close()
        for k in list(os.environ):
            if k.startswith("LIX_LINK_"):
                os.environ.pop(k, None)
        os.environ.clear()
        os.environ.update(old_env)
        mod._ENDPOINT_CACHE.update({"url": None, "token": None, "ts": 0.0})
        shutil.rmtree(tmp, ignore_errors=True)


def test_plugin_child_process_send_via_daemon_ipc():
    """(a) 真子进程内加载插件，经 node_endpoint.json 的 control_url+token 走守护进程 IPC 委派下一跳。"""

    async def main():
        tmp = tempfile.mkdtemp(prefix="lixipc_")
        relay = MiniRelay()
        await relay.start()
        nodes = []
        try:
            child_script = Path(tmp) / "child_send.py"
            child_src = "\n".join([
                "import importlib.util, json, os, sys",
                "from pathlib import Path",
                "repo = Path(" + repr(str(ROOT)) + ")",
                "spec = importlib.util.spec_from_file_location('lix_link_plugin_child', str(repo / 'plugins' / 'lix_link.py'))",
                "mod = importlib.util.module_from_spec(spec)",
                "spec.loader.exec_module(mod)",
                "plugin = mod.Liugin()",
                "res = plugin.execute(operation='send', target='C',",
                "    prompt='return_file:from_child.txt:hello-from-B-child', wait=True, wait_timeout=15, timeout_sec=20)",
                "outbox = os.environ.get('LIX_LINK_OUTBOX_DIR') or '.'",
                "with open(os.path.join(outbox, 'child_rpc_result.json'), 'w', encoding='utf-8') as f:",
                "    json.dump({'success': res.success, 'error': res.error, 'message': res.message,",
                "               'data': res.data if isinstance(res.data, dict) else {}}, f, ensure_ascii=False, default=str)",
                "print('CHILD_RPC_DONE', res.success)",
                "",
            ])
            child_script.write_text(child_src, encoding="utf-8")

            b, ddir_b = await _make_node(
                "B", tmp, mode="relay", server_url=relay.url, executor_mode="subprocess",
                executor_command=[sys.executable, str(child_script)],
            )
            c, _ = await _make_node("C", tmp, mode="relay", server_url=relay.url)
            a, _ = await _make_node("A", tmp, mode="relay", server_url=relay.url)
            nodes = [a, b, c]
            ok = await _await_cond(lambda: {"A", "B", "C"} <= set(relay._clients), timeout=8)
            assert ok, list(relay._clients)

            res = await asyncio.wait_for(
                a.submit_task("B", "delegate via child plugin IPC", wait=True, wait_timeout=30, timeout_sec=40),
                timeout=45,
            )
            assert res["status"] == "SUCCEEDED", res
            root = res["task_id"]

            report_path = ddir_b / "tasks" / root / "outbox" / "child_rpc_result.json"
            assert report_path.is_file(), [str(p) for p in (ddir_b / "tasks" / root).rglob("*")]
            report = json.loads(report_path.read_text(encoding="utf-8"))
            assert report["success"] is True, report
            child_data = report["data"] or {}
            assert child_data.get("status") == "SUCCEEDED", child_data
            assert child_data.get("saved_files"), child_data

            b_rec = b.get_task_status(root)
            assert b_rec and b_rec["direction"] == "in" and b_rec["status"] == "SUCCEEDED"
            # B -> C 出站任务字段继承自 B 入站上下文
            c_in = _find_task(c, direction="in", target="C", root_task_id=root)
            assert c_in, c.list_tasks()
            assert c_in["parent_task_id"] == root
            assert c_in["origin_device"] == "A" and c_in["source_device"] == "B"
            assert c_in["hop_chain"] == ["A", "B"]
            assert c_in["root_task_id"] == root
            b_out = _find_task(b, direction="out", target="C")
            assert b_out and b_out["task_id"] == c_in["task_id"]
        finally:
            await _stop_nodes(nodes)
            await relay.stop()
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(main())
