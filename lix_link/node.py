"""Lix Link 节点核心 LinkNode（局域网直连 + 中继路由、HMAC 认证、多跳、持久重投、IPC 代理）。

错误与拒绝约定：业务拒绝/离线/超时一律返回 dict（不抛业务异常），其中：
- 拒绝：``status="REJECTED"``，``code`` 与 ``error`` 均为契约错误码字符串。
- 目标不可达：``status="FAILED"``，``code=error="TARGET_OFFLINE"``。
- 本地等待超时：``status="TIMEOUT_WAITING_ACK"``，``code=error="TIMEOUT_WAITING_ACK"``（保留 task_id 可查）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import secrets
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import websockets
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response

from lix_link.config import LixLinkConfig, is_valid_device_name
from lix_link.executor import MockExecutor, SubprocessExecutor, TaskRunContext
from lix_link.files import (
    FileError,
    collect_return_files,
    pack_files,
    write_manifest_files,
)
from lix_link.protocol import (
    AUTH_TIMEOUT_SEC,
    BUSINESS_TYPES,
    MAX_FRAME_BYTES,
    NONCE_TTL_SEC,
    PROTOCOL_VERSION,
    RELAY_PEER,
    SERVER_VERSION,
    NonceCache,
    ProtocolError,
    build_auth_challenge,
    build_auth_hello,
    build_auth_proof,
    make_envelope,
    new_uuid,
    validate_envelope,
    validate_hello,
    verify_proof,
)
from lix_link.store import TERMINAL_STATUSES, Store

logger = logging.getLogger(__name__)

TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
VALID_RESULT_STATUSES = frozenset({"SUCCEEDED", "FAILED", "TIMEOUT", "CANCELLED"})
ERROR_CODE_SET = {
    "AUTH_FAILED", "AUTH_TIMEOUT", "REPLAY_DETECTED", "DEVICE_CONFLICT",
    "UNAUTHORIZED_SENDER", "INVALID_MESSAGE", "TARGET_OFFLINE", "TIMEOUT_WAITING_ACK",
    "HOP_LIMIT_EXCEEDED", "CYCLE_DETECTED", "FILE_TOO_LARGE", "FILE_HASH_MISMATCH",
    "INVALID_FILENAME", "RATE_LIMITED", "INTERNAL_ERROR", "EXEC_FAILED", "TASK_TIMEOUT",
    "TASK_CANCELLED",
}


def _safe_path_component(value: Any) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or "unknown"))
    if s in ("", ".", ".."):
        return "task"
    return s[:128]


def _dedupe_list(items: List[str]) -> List[str]:
    out: List[str] = []
    for it in items or []:
        if isinstance(it, str) and it and it not in out:
            out.append(it)
    return out


def _err_result(task_id: str, root_task_id: Optional[str], status: str, code: str,
                message: str = "") -> Dict[str, Any]:
    msg = message or code
    return {
        "task_id": task_id,
        "root_task_id": root_task_id or task_id,
        "status": status,
        "code": code,
        "error": code,
        "error_code": code,
        "message": f"{code}: {msg}" if code not in msg else msg,
        "summary": f"{code}: {msg}" if code not in msg else msg,
        "output": "",
        "saved_files": [],
        "result": None,
    }


def _is_conn_open(conn: Optional["_Conn"]) -> bool:
    if conn is None or conn.closed:
        return False
    try:
        return not bool(getattr(conn.ws, "closed", False))
    except Exception:
        return False


class _Conn:
    """封装一条已认证 WS 连接及其写锁。"""

    def __init__(self, ws: Any, peer_name: str, kind: str, is_relay: bool = False, url: str = ""):
        self.ws = ws
        self.peer_name = peer_name or RELAY_PEER
        self.kind = kind
        self.is_relay = is_relay
        self.url = url
        self.write_lock = asyncio.Lock()
        self.closed = False
        self.connected_at = time.time()
        self.last_seen = time.time()
        self.reader_task: Optional[asyncio.Task] = None

    async def send(self, obj: Dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("connection already closed")
        text = json.dumps(obj, ensure_ascii=False)
        async with self.write_lock:
            if self.closed:
                raise ConnectionError("connection closed")
            await self.ws.send(text)
            self.last_seen = time.time()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = True
        try:
            await asyncio.wait_for(self.ws.close(code=code, reason=reason), timeout=3)
        except Exception:
            pass


class LinkNode:
    def __init__(self, config: LixLinkConfig):
        self.config = config
        self.data_dir = os.path.abspath(config.data_dir)
        config.data_dir = self.data_dir
        os.makedirs(self.data_dir, exist_ok=True)
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass

        self.store = Store(os.path.join(self.data_dir, "lix_link.db"))
        self.nonce_cache = NonceCache(NONCE_TTL_SEC)
        self.listen_port: Optional[int] = config.listen_port
        self.reply_addr_override: Optional[str] = None

        self._server: Any = None
        self._started = False
        self._stopping = False
        self._stop_event = asyncio.Event()
        self._sem: Optional[asyncio.Semaphore] = None

        self._all_conns: set[_Conn] = set()
        self._direct_out: Dict[str, _Conn] = {}
        self._direct_in: Dict[str, _Conn] = {}
        self._relay_conn: Optional[_Conn] = None
        self._relay_online = False
        self._connect_locks: Dict[str, asyncio.Lock] = {}
        self._circuit_open_until: Dict[str, float] = {}

        self._background_tasks: set[asyncio.Task] = set()
        self._task_jobs: Dict[str, asyncio.Task] = {}
        self._task_cancel: Dict[str, asyncio.Event] = {}

        if config.executor_mode == "mock":
            self.executor = MockExecutor(config.device_name)
        else:
            self.executor = SubprocessExecutor()

        self._pending_results: Dict[str, asyncio.Future] = {}
        self._pending_acks: Dict[str, asyncio.Future] = {}
        self._peer_list_futures: List[asyncio.Future] = []
        self._last_relay_peers: List[dict] = []
        self._last_relay_peers_ts: float = 0.0
        self._resend_wakeup = asyncio.Event()

        # 本地回环 IPC 控制端点（供子进程插件借力守护进程发下一跳，避免同名重连中继 4409）
        self.control_token = secrets.token_hex(24)
        self.control_url = ""
        self._control_server: Optional[asyncio.AbstractServer] = None
        self.endpoint_file = os.path.join(self.data_dir, "node_endpoint.json")

    # ────────────────────────── 生命周期 ──────────────────────────

    async def start(self) -> "LinkNode":
        if self._started:
            return self
        self._stopping = False
        self._stop_event.clear()
        self._resend_wakeup.clear()
        self._sem = asyncio.Semaphore(self.config.max_concurrent)
        self.config.ensure_dirs()
        for sub in ("tasks", "results", "outbox_spool"):
            os.makedirs(os.path.join(self.data_dir, sub), exist_ok=True)

        # 启动恢复：上次进程退出遗留的入站非终态任务标 FAILED 并补发终态结果（不重跑副作用任务）
        interrupted = self.store.recover_interrupted()
        for tid in interrupted:
            self._queue_interrupted_failure(tid)

        if self.config.listen_port is not None:
            self._server = await websockets.serve(
                self._on_conn,
                self.config.listen_host,
                int(self.config.listen_port),
                max_size=MAX_FRAME_BYTES,
                ping_interval=20,
                ping_timeout=20,
                process_request=self._process_request,
            )
            socks = list(self._server.sockets or [])
            if socks:
                self.listen_port = int(socks[0].getsockname()[1])
                self.config.listen_port = self.listen_port

        if self.config.server_url:
            self._spawn_bg(self._relay_loop(), "relay_loop")
        self._spawn_bg(self._result_resend_loop(), "result_resender")

        if self.config.enable_control:
            try:
                await self._start_control_server()
            except Exception as exc:
                logger.warning("启动本地控制 IPC 失败: %s", exc)

        self._started = True
        logger.info(
            "lix_link node started: device=%s listen_port=%s server=%s mode=%s executor=%s",
            self.config.device_name, self.listen_port, self.config.server_url,
            self.config.mode, self.config.executor_mode,
        )
        return self

    def request_stop(self) -> None:
        """同步触发停机（供信号处理与 IPC shutdown 调用）。"""
        self._stopping = True
        self._stop_event.set()
        self._resend_wakeup.set()

    async def stop(self) -> None:
        if not self._started and self._stopping and self._server is None and self._control_server is None:
            self.store.close()
            return
        self.request_stop()
        self._stopping = True

        # 1. 停后台循环（先摘循环任务，防止停机期继续派发）
        for t in list(self._background_tasks):
            t.cancel()
        if self._background_tasks:
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)
        self._background_tasks.clear()

        # 2. 取消并 await 所有运行中的入站执行直到子进程退出静止
        for tid, ev in list(self._task_cancel.items()):
            ev.set()
            try:
                self.executor.terminate(tid)
            except Exception as exc:
                logger.warning("terminate 任务失败 %s: %s", tid, exc)
        jobs = [t for t in self._task_jobs.values() if not t.done()]
        if jobs:
            done, pending = await asyncio.wait(jobs, timeout=5.0)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        # 3. 关闭监听与控制端点
        if self._control_server is not None:
            self._control_server.close()
            try:
                await asyncio.wait_for(self._control_server.wait_closed(), timeout=3)
            except Exception:
                pass
            self._control_server = None
        self._remove_endpoint_files()

        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=5)
            except Exception:
                pass
            self._server = None

        # 4. 关闭所有 WS 连接
        conns = list(self._all_conns)
        self._all_conns.clear()
        self._direct_out.clear()
        self._direct_in.clear()
        self._relay_conn = None
        self._relay_online = False
        await asyncio.gather(*(c.close(1001, "node shutdown") for c in conns), return_exceptions=True)

        for fut in list(self._pending_results.values()) + list(self._pending_acks.values()):
            if not fut.done():
                fut.cancel()
        self._pending_results.clear()
        self._pending_acks.clear()

        self.store.close()
        self._started = False
        logger.info("lix_link node stopped: device=%s", self.config.device_name)

    def _spawn_bg(self, coro: Any, name: str = "") -> asyncio.Task:
        t = asyncio.create_task(coro, name=f"lix_link-{name}" if name else None)
        self._background_tasks.add(t)

        def _done(task: asyncio.Task) -> None:
            self._background_tasks.discard(task)
            if task.cancelled():
                return
            exc = task.exception()
            if exc is not None:
                logger.error("后台任务异常结束 (%s): %s", name, exc)

        t.add_done_callback(_done)
        return t

    def _queue_interrupted_failure(self, task_id: str) -> None:
        try:
            rec = self.store.get_task(task_id)
            if not rec:
                return
            now = time.time()
            result_id = new_uuid()
            targets = rec.get("report_to") or [rec.get("source_device"), rec.get("origin_device")]
            targets = [t for t in _dedupe_list([x for x in targets if isinstance(x, str)])]
            payload_base = {
                "task_id": task_id,
                "root_task_id": rec.get("root_task_id") or task_id,
                "parent_task_id": rec.get("parent_task_id"),
                "origin_device": rec.get("origin_device"),
                "source_device": self.config.device_name,
                "result_id": result_id,
                "status": "FAILED",
                "summary": "FAILED: EXEC_FAILED executor interrupted by daemon restart",
                "output": "",
                "error": "EXEC_FAILED",
                "files": [],
                "started_at": rec.get("created_at"),
                "finished_at": now,
                "duration_sec": 0.0,
                "metrics": {"recovered_interrupted": True, "timed_out": False},
            }
            self.store.update_task(
                task_id, result_json=json.dumps(payload_base, ensure_ascii=False), finished_at=now,
            )
            for target in targets:
                p = dict(payload_base)
                p["target_device"] = target
                env = make_envelope("task.result", self.config.device_name, target, p)
                self._spool_result_delivery(env, target)
        except Exception as exc:
            logger.error("补写重启中断结果失败 task_id=%s: %s", task_id, exc)

    # ────────────────────────── 健康检查 ──────────────────────────

    def _process_request(self, *args: Any) -> Any:
        request = args[-1] if args else None
        path = str(getattr(request, "path", "") or "")
        if not path and args:
            path = str(getattr(getattr(args[0], "request", None), "path", "") or "")
        if path.split("?", 1)[0] == "/healthz":
            active = sum(1 for t in self._task_jobs.values() if not t.done())
            body = json.dumps({
                "ok": True,
                "service": "lix-link-node",
                "device": self.config.device_name,
                "device_name": self.config.device_name,
                "version": SERVER_VERSION,
                "listen_port": self.listen_port,
                "server_url": self.config.server_url,
                "relay_connected": self._relay_online,
                "mode": self.config.mode,
                "executor_mode": self.config.executor_mode,
                "active_tasks": active,
                "ts": time.time(),
            }, ensure_ascii=False).encode("utf-8")
            return Response(200, "OK", Headers({
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            }), body)
        return None

    def _reply_addr(self) -> Optional[str]:
        if self.reply_addr_override:
            return self.reply_addr_override
        if not self.listen_port:
            return None
        host = self.config.listen_host or "127.0.0.1"
        if host in ("0.0.0.0", "::", ""):
            host = self._local_lan_ip()
        return f"ws://{host}:{self.listen_port}/lix-link"

    @staticmethod
    def _local_lan_ip() -> str:
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.3)
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        return "127.0.0.1"

    # ────────────────────────── WS 认证与连接管理 ──────────────────────────

    async def _on_conn(self, ws: Any) -> None:
        path = str(getattr(getattr(ws, "request", None), "path", "") or "")
        if path and path.split("?", 1)[0] not in ("/lix-link", "/", "/ws"):
            try:
                await ws.close(code=4404, reason="unknown path")
            except Exception:
                pass
            return

        device: Optional[str] = None
        try:
            device = await asyncio.wait_for(self._server_handshake(ws), timeout=AUTH_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            await self._send_auth_error(ws, "AUTH_TIMEOUT", "authentication timed out")
            return
        except ProtocolError as exc:
            logger.info("direct auth rejected device=%s code=%s", device, exc.code)
            await self._send_auth_error(ws, exc.code, exc.message)
            return
        except ConnectionClosed:
            return
        except Exception as exc:
            logger.warning("direct handshake error: %s", type(exc).__name__)
            await self._send_auth_error(ws, "AUTH_FAILED", "handshake failed")
            return

        if device is None:
            return
        conn = _Conn(ws, peer_name=device, kind="inbound", is_relay=False)
        self._all_conns.add(conn)
        old = self._direct_in.get(device)
        self._direct_in[device] = conn
        if old is not None and old is not conn and _is_conn_open(old):
            self._spawn_bg(old.close(1000, "replaced by new direct connection"), "replace_old_conn")

        try:
            async for raw in ws:
                await self._process_raw_frame(raw, conn, peer_name=device, enforce_from=True)
        except ConnectionClosed:
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("direct inbound loop error from %s: %s", device, type(exc).__name__)
        finally:
            conn.closed = True
            self._all_conns.discard(conn)
            if self._direct_in.get(device) is conn:
                self._direct_in.pop(device, None)
            try:
                await ws.close()
            except Exception:
                pass

    async def _send_auth_error(self, ws: Any, code: str, message: str) -> None:
        try:
            err = make_envelope("auth.error", self.config.device_name, "", {
                "code": code, "message": message,
            })
            await asyncio.wait_for(ws.send(json.dumps(err, ensure_ascii=False)), timeout=3)
        except Exception:
            pass
        try:
            await asyncio.wait_for(ws.close(code=4401, reason=code), timeout=3)
        except Exception:
            pass

    async def _server_handshake(self, ws: Any) -> str:
        raw = await ws.recv()
        try:
            hello = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ProtocolError("AUTH_FAILED", "invalid json hello") from exc
        device, hello_payload = validate_hello(hello, self.config.network)
        key = self.config.key_for_device(device)
        if not key:
            raise ProtocolError("AUTH_FAILED", "no key configured for device")

        chal = build_auth_challenge()
        chal["from"] = self.config.device_name
        chal["to"] = device
        server_nonce = chal["payload"]["server_nonce"]
        await ws.send(json.dumps(chal, ensure_ascii=False))

        raw_proof = await ws.recv()
        try:
            proof = json.loads(raw_proof)
        except (ValueError, TypeError) as exc:
            raise ProtocolError("AUTH_FAILED", "invalid json proof") from exc
        verify_proof(
            proof, device, self.config.network, hello_payload, server_nonce,
            key, self.nonce_cache, allowed_devices=None,
        )
        ok = make_envelope("auth.ok", self.config.device_name, device, {
            "device": device, "server_version": SERVER_VERSION, "ts": time.time(),
        })
        await ws.send(json.dumps(ok, ensure_ascii=False))
        return device

    async def _client_handshake(self, ws: Any) -> str:
        key = self.config.self_key()
        if not key:
            raise ProtocolError("AUTH_FAILED", "local node has no key configured")
        hello = build_auth_hello(self.config.device_name, self.config.network)
        await ws.send(json.dumps(hello, ensure_ascii=False))

        raw_chal = await asyncio.wait_for(ws.recv(), timeout=AUTH_TIMEOUT_SEC)
        chal = json.loads(raw_chal)
        if chal.get("type") == "auth.error":
            p = chal.get("payload") or {}
            raise ProtocolError(str(p.get("code") or "AUTH_FAILED"), "peer rejected authentication")
        if chal.get("type") != "auth.challenge":
            raise ProtocolError("AUTH_FAILED", f"unexpected auth frame {chal.get('type')}")
        server_nonce = (chal.get("payload") or {}).get("server_nonce")
        if not isinstance(server_nonce, str) or not server_nonce:
            raise ProtocolError("AUTH_FAILED", "missing server_nonce")

        proof = build_auth_proof(
            self.config.device_name, self.config.network, hello["payload"], server_nonce, key,
        )
        await ws.send(json.dumps(proof, ensure_ascii=False))

        raw_ok = await asyncio.wait_for(ws.recv(), timeout=AUTH_TIMEOUT_SEC)
        ok = json.loads(raw_ok)
        if ok.get("type") == "auth.error":
            p = ok.get("payload") or {}
            raise ProtocolError(str(p.get("code") or "AUTH_FAILED"), "peer rejected proof")
        if ok.get("type") != "auth.ok":
            raise ProtocolError("AUTH_FAILED", f"expected auth.ok got {ok.get('type')}")
        return str(ok.get("from") or RELAY_PEER)

    async def _process_raw_frame(self, raw: Any, conn: Optional[_Conn], peer_name: str,
                                enforce_from: bool, is_relay: bool = False) -> None:
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                return
        if not isinstance(raw, str):
            return
        try:
            msg = json.loads(raw)
            msg = validate_envelope(msg)
        except (ValueError, ProtocolError) as exc:
            code = getattr(exc, "code", "INVALID_MESSAGE")
            if conn is not None and msg_target_ok(peer_name):
                await self._send_to_device(
                    peer_name, make_envelope("error", self.config.device_name, peer_name, {
                        "code": code, "message": "invalid frame",
                    }), prefer_conn=conn,
                )
            return

        if conn is not None:
            conn.last_seen = time.time()
        msg_from = msg.get("from") or ""
        if enforce_from and not is_relay and msg_from != peer_name:
            logger.warning("spoofed from rejected on direct conn: claimed_len=%d peer=%s", len(msg_from), peer_name)
            if conn is not None:
                try:
                    err_env = make_envelope("error", self.config.device_name, peer_name, {
                        "code": "UNAUTHORIZED_SENDER", "message": "outer from must match authenticated device",
                        "ref_id": msg.get("id"),
                    })
                    await conn.send(err_env)
                    ack_env = make_envelope("task.ack", self.config.device_name, peer_name, {
                        "task_id": (msg.get("payload") or {}).get("task_id") or "",
                        "root_task_id": (msg.get("payload") or {}).get("task_id") or "",
                        "status": "REJECTED", "code": "UNAUTHORIZED_SENDER",
                        "message": "UNAUTHORIZED_SENDER: forged from",
                    })
                    await conn.send(ack_env)
                except Exception as exc:
                    logger.debug("send spoof reject error failed: %s", exc)
            return

        if msg["type"] not in BUSINESS_TYPES:
            if msg["type"].startswith("auth."):
                return
            return

        await self._handle_business_safely(msg, conn, peer_name)

    async def _handle_business_safely(self, msg: Dict[str, Any], conn: Optional[_Conn],
                                     peer_name: str) -> None:
        try:
            mtype = msg.get("type")
            if mtype == "task.submit":
                await self._on_task_submit(msg, conn, peer_name)
            elif mtype == "task.ack":
                await self._on_task_ack(msg, conn)
            elif mtype == "task.event":
                await self._on_task_event(msg, conn)
            elif mtype == "task.result":
                await self._on_task_result(msg, conn)
            elif mtype == "task.cancel":
                await self._on_task_cancel(msg, conn, peer_name)
            elif mtype == "peer.list":
                devices = self._local_peer_entries()
                reply = make_envelope("peer.list.result", self.config.device_name, msg.get("from") or peer_name, {
                    "devices": devices,
                })
                await self._send_to_device(msg.get("from") or peer_name, reply, prefer_conn=conn)
            elif mtype == "peer.list.result":
                self._handle_peer_list_result(msg)
            elif mtype == "ping":
                target = msg.get("from") or peer_name
                pong = make_envelope("pong", self.config.device_name, target, {
                    "ts": time.time(), "echo_ts": (msg.get("payload") or {}).get("ts"),
                })
                await self._send_to_device(target, pong, prefer_conn=conn)
            elif mtype == "pong":
                pass
            elif mtype == "notice":
                p = msg.get("payload") or {}
                if p.get("code") == "QUEUED_OFFLINE" and p.get("for"):
                    logger.info("relay queued offline message for target=%s", p.get("for"))
            elif mtype == "error":
                p = msg.get("payload") or {}
                logger.warning("received error frame code=%s ref_id=%s", p.get("code"), p.get("ref_id"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("handle business frame %s failed: %s", msg.get("type"), type(exc).__name__)

    # ────────────────────────── 出站连接与中继 ──────────────────────────

    async def _open_direct(self, url: str, expected_peer: Optional[str] = None) -> _Conn:
        ws = await websockets.connect(
            url, proxy=None, max_size=MAX_FRAME_BYTES,
            ping_interval=20, ping_timeout=20, open_timeout=5,
        )
        try:
            peer_name = await asyncio.wait_for(self._client_handshake(ws), timeout=AUTH_TIMEOUT_SEC)
        except Exception:
            try:
                await ws.close()
            except Exception:
                pass
            raise
        if expected_peer and peer_name and peer_name != expected_peer and peer_name != RELAY_PEER:
            try:
                await ws.close(code=4400, reason="peer identity mismatch")
            except Exception:
                pass
            raise ProtocolError("AUTH_FAILED", f"direct peer identity {peer_name} != expected {expected_peer}")
        conn = _Conn(ws, peer_name=peer_name or expected_peer or "", kind="outbound", is_relay=False, url=url)
        self._all_conns.add(conn)
        conn.reader_task = self._spawn_bg(self._direct_outbound_reader(conn), f"direct_reader_{url}")
        return conn

    async def _direct_outbound_reader(self, conn: _Conn) -> None:
        peer = conn.peer_name
        try:
            async for raw in conn.ws:
                await self._process_raw_frame(raw, conn, peer_name=peer, enforce_from=True)
        except ConnectionClosed:
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("direct outbound reader exit: %s", type(exc).__name__)
        finally:
            conn.closed = True
            self._all_conns.discard(conn)
            for k, v in list(self._direct_out.items()):
                if v is conn:
                    self._direct_out.pop(k, None)

    async def _get_or_connect_direct(self, target: str) -> _Conn:
        cached = self._direct_out.get(target)
        if _is_conn_open(cached):
            return cached
        lock = self._connect_locks.get(target)
        if lock is None:
            lock = asyncio.Lock()
            self._connect_locks[target] = lock
        async with lock:
            cached = self._direct_out.get(target)
            if _is_conn_open(cached):
                return cached
            url = self.config.peers.get(target)
            if not url:
                raise ConnectionError(f"no peer direct url for {target}")
            conn = await self._open_direct(url, expected_peer=target)
            self._direct_out[target] = conn
            return conn

    async def _relay_loop(self) -> None:
        backoff_steps = [1.0, 2.0, 5.0, 15.0]
        step_idx = 0
        url = self.config.server_url
        if not url:
            return
        while not self._stopping:
            conn: Optional[_Conn] = None
            try:
                ws = await websockets.connect(
                    url, proxy=None, max_size=MAX_FRAME_BYTES,
                    ping_interval=20, ping_timeout=20, open_timeout=10,
                )
                try:
                    peer_name = await asyncio.wait_for(self._client_handshake(ws), timeout=AUTH_TIMEOUT_SEC)
                except Exception:
                    try:
                        await ws.close()
                    except Exception:
                        pass
                    raise
                conn = _Conn(ws, peer_name=peer_name or RELAY_PEER, kind="relay", is_relay=True, url=url)
                self._relay_conn = conn
                self._relay_online = True
                self._all_conns.add(conn)
                step_idx = 0
                logger.info("connected to relay for node %s", self.config.device_name)
                self.store.touch_all_pending_due()
                self._resend_wakeup.set()
                # 主动查询一次中继在线设备缓存
                try:
                    pl = make_envelope("peer.list", self.config.device_name, RELAY_PEER, {})
                    await conn.send(pl)
                except Exception:
                    pass

                async for raw in ws:
                    await self._process_raw_frame(raw, conn, peer_name=peer_name, enforce_from=False, is_relay=True)
            except asyncio.CancelledError:
                raise
            except ConnectionClosed:
                pass
            except Exception as exc:
                logger.info("relay connection unavailable (%s), will retry", type(exc).__name__)
            finally:
                if conn is not None:
                    conn.closed = True
                    self._all_conns.discard(conn)
                    if self._relay_conn is conn:
                        self._relay_conn = None
                self._relay_online = False
                if conn is not None:
                    try:
                        await conn.close(1000, "relay loop reconnect")
                    except Exception:
                        pass

            if self._stopping:
                break
            delay = backoff_steps[min(step_idx, len(backoff_steps) - 1)] + random.uniform(0.0, 0.3)
            step_idx = min(step_idx + 1, len(backoff_steps) - 1)
            await self._sleep_or_stop(delay)

    async def _sleep_or_stop(self, seconds: float) -> None:
        if self._stopping:
            return
        waiter = asyncio.create_task(self._stop_event.wait())
        try:
            await asyncio.wait({waiter}, timeout=max(0.05, seconds))
        finally:
            waiter.cancel()
            try:
                await waiter
            except asyncio.CancelledError:
                pass

    async def _send_to_device(self, target: str, envelope: Dict[str, Any],
                              prefer_conn: Optional[_Conn] = None,
                              reply_addr: Optional[str] = None) -> bool:
        if not isinstance(target, str) or not target:
            return False
        envelope = dict(envelope)
        envelope["from"] = self.config.device_name
        envelope["to"] = target

        if target == self.config.device_name and target != RELAY_PEER:
            # 本机投递直接走内部分发，无需经网络绕一圈
            async def _local_dispatch():
                await self._handle_business_safely(envelope, None, self.config.device_name)
            self._spawn_bg(_local_dispatch(), "self_delivery")
            return True

        if _is_conn_open(prefer_conn) and (
            prefer_conn.is_relay or prefer_conn.peer_name == target or prefer_conn.kind == "inbound"
        ):
            try:
                await prefer_conn.send(envelope)
                return True
            except Exception as exc:
                logger.debug("prefer_conn send failed: %s", type(exc).__name__)

        mode = self.config.mode
        # 1. 直连路径
        if mode in ("auto", "direct"):
            out_c = self._direct_out.get(target)
            if _is_conn_open(out_c):
                try:
                    await out_c.send(envelope)
                    return True
                except Exception:
                    pass
            in_c = self._direct_in.get(target)
            if _is_conn_open(in_c):
                try:
                    await in_c.send(envelope)
                    return True
                except Exception:
                    pass

            if target in self.config.peers:
                circuit_open = mode == "auto" and self._circuit_open_until.get(target, 0.0) > time.time()
                if not circuit_open:
                    try:
                        c = await self._get_or_connect_direct(target)
                        await c.send(envelope)
                        return True
                    except ProtocolError as exc:
                        # 认证/业务层拒绝不在 auto 模式盲目回退（除网络关闭外）
                        logger.info("direct connect rejected for %s: %s", target, exc.code)
                        if mode == "direct":
                            return False
                    except (OSError, asyncio.TimeoutError, ConnectionClosed) as exc:
                        logger.debug("direct connect network failure for %s: %s", target, type(exc).__name__)
                        if mode == "direct":
                            return False
                    except Exception as exc:
                        logger.debug("direct connect failure for %s: %s", target, type(exc).__name__)
                        if mode == "direct":
                            return False
                    if mode == "auto":
                        self._circuit_open_until[target] = time.time() + 30.0
            elif reply_addr and mode == "direct":
                # 显式直连模式下的 reply_addr 回退
                parsed = urlparse(str(reply_addr))
                if parsed.scheme in ("ws", "wss"):
                    try:
                        c = await self._open_direct(str(reply_addr), expected_peer=target)
                        self._direct_out[target] = c
                        await c.send(envelope)
                        return True
                    except Exception:
                        return False

        # 2. 中继路径
        if mode in ("auto", "relay") and self.config.server_url:
            rconn = self._relay_conn
            if not _is_conn_open(rconn) and mode == "relay":
                rconn = await self._wait_for_relay(timeout=5.0)
            if _is_conn_open(rconn):
                try:
                    await rconn.send(envelope)
                    return True
                except Exception as exc:
                    logger.debug("relay send failed: %s", type(exc).__name__)
        return False

    async def _wait_for_relay(self, timeout: float = 5.0) -> Optional[_Conn]:
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stopping:
            if _is_conn_open(self._relay_conn):
                return self._relay_conn
            await asyncio.sleep(0.1)
        return self._relay_conn if _is_conn_open(self._relay_conn) else None

    # ────────────────────────── 业务处理：发送任务 ──────────────────────────

    async def submit_task(
        self,
        target: str,
        prompt: str,
        files: list[str] | None = None,
        wait: bool = True,
        wait_timeout: float = 60,
        timeout_sec: int = 300,
        parent_task_id: str | None = None,
        metadata: dict | None = None,
        *,
        root_task_id: str | None = None,
        origin_device: str | None = None,
        hop_chain: list[str] | None = None,
        report_to: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        me = self.config.device_name
        meta = dict(metadata) if isinstance(metadata, dict) else {}

        if not is_valid_device_name(target):
            return _err_result("", root_task_id or "", "REJECTED", "INVALID_MESSAGE", "非法 target 设备名")
        if not isinstance(prompt, str) or not prompt.strip():
            return _err_result("", root_task_id or "", "REJECTED", "INVALID_MESSAGE", "prompt 必须为非空字符串")
        if len(prompt.encode("utf-8")) > 256 * 1024:
            return _err_result("", root_task_id or "", "REJECTED", "INVALID_MESSAGE", "prompt 超过 256KB")

        task_id = new_uuid()
        if hop_chain is not None:
            chain = list(hop_chain)
        elif parent_task_id:
            prec = self.store.get_task(parent_task_id)
            prev_hops = prec.get("hop_chain") if prec else []
            chain = list(prev_hops or [origin_device or me]) + [me]
        else:
            chain = [me]
        root_id = root_task_id or (task_id if parent_task_id is None else task_id)
        if parent_task_id and not root_task_id:
            prec = self.store.get_task(parent_task_id)
            root_id = (prec.get("root_task_id") if prec else None) or root_id
        origin = origin_device or (chain[0] if chain else me)

        allow_loopback = bool(self.config.allow_loopback or meta.get("allow_loopback"))
        if target == me and not allow_loopback:
            res = _err_result(task_id, root_id, "REJECTED", "CYCLE_DETECTED", "self tasking not allowed")
            self._persist_local_rejected_out(res, target, prompt, chain, root_id, origin)
            return res
        if not self.config.allow_cycles and target in chain and target != me:
            # 目标已在上游链中（如 B 想把任务再派给已在链里的 A，由接收端二次兜底）
            # 注意 target == me 的首跳自调上面已处理；若显式 allow_loopback 测试自环则不拦
            res = _err_result(task_id, root_id, "REJECTED", "CYCLE_DETECTED",
                              f"target {target} already in hop_chain {chain}")
            self._persist_local_rejected_out(res, target, prompt, chain, root_id, origin)
            return res
        if len(chain) > 32:
            res = _err_result(task_id, root_id, "REJECTED", "HOP_LIMIT_EXCEEDED", "hop_chain > 32")
            self._persist_local_rejected_out(res, target, prompt, chain, root_id, origin)
            return res

        if report_to is not None:
            rlist = _dedupe_list(list(report_to))
        elif parent_task_id is not None or origin != me or hop_chain is not None:
            rlist = _dedupe_list([me, origin])
        else:
            rlist = [me]

        try:
            file_manifests = await asyncio.to_thread(
                pack_files, files, float(self.config.max_file_mb), float(self.config.max_total_files_mb),
            )
        except FileError as exc:
            res = _err_result(task_id, root_id, "REJECTED", exc.code, exc.message)
            self._persist_local_rejected_out(res, target, prompt, chain, root_id, origin)
            return res
        b64_total = sum(len(m.get("content_b64", "")) for m in file_manifests)
        if b64_total > MAX_FRAME_BYTES - 256 * 1024:
            res = _err_result(task_id, root_id, "REJECTED", "FILE_TOO_LARGE", "encoded files exceed frame limit")
            self._persist_local_rejected_out(res, target, prompt, chain, root_id, origin)
            return res

        idem = idempotency_key or new_uuid()
        timeout_i = int(timeout_sec or self.config.task_timeout_sec or 300)
        payload = {
            "task_id": task_id,
            "root_task_id": root_id,
            "parent_task_id": parent_task_id,
            "origin_device": origin,
            "source_device": me,
            "target_device": target,
            "report_to": rlist,
            "reply_addr": self._reply_addr(),
            "hop_chain": chain,
            "max_hops": int(self.config.max_hops),
            "prompt": prompt,
            "files": file_manifests,
            "timeout_sec": timeout_i,
            "max_loops": meta.get("max_loops") if isinstance(meta.get("max_loops"), int) else None,
            "metadata": meta,
            "idempotency_key": idem,
        }
        now = time.time()
        self.store.create_task(
            task_id=task_id, root_task_id=root_id, parent_task_id=parent_task_id,
            origin_device=origin, source_device=me, target_device=target,
            hop_chain_json=json.dumps(chain, ensure_ascii=False),
            report_to_json=json.dumps(rlist, ensure_ascii=False),
            direction="out", status="CREATED", progress=0.0, stage="created",
            prompt_summary=prompt[:200], created_at=now, updated_at=now,
            idempotency_key=idem,
        )

        loop = asyncio.get_running_loop()
        result_fut: asyncio.Future = loop.create_future()
        ack_fut: asyncio.Future = loop.create_future()
        self._pending_results[task_id] = result_fut
        self._pending_acks[task_id] = ack_fut

        envelope = make_envelope("task.submit", me, target, payload)
        sent = False
        try:
            sent = await self._send_to_device(target, envelope, reply_addr=payload.get("reply_addr"))
        except Exception as exc:
            logger.warning("send task.submit exception: %s", type(exc).__name__)
            sent = False

        if not sent:
            self._pending_results.pop(task_id, None)
            self._pending_acks.pop(task_id, None)
            for f in (result_fut, ack_fut):
                if not f.done():
                    f.cancel()
            self.store.update_task(
                task_id, status="FAILED", message="TARGET_OFFLINE: target unreachable",
                finished_at=time.time(),
            )
            return _err_result(task_id, root_id, "FAILED", "TARGET_OFFLINE", "target offline or unreachable")

        try:
            wait_timeout_f = float(wait_timeout if wait_timeout is not None else 60.0)
        except (TypeError, ValueError):
            wait_timeout_f = 60.0

        if not wait:
            # 短暂等待 task.ack 以准确返回 ACCEPTED/QUEUED/REJECTED
            ack_timeout = min(10.0, max(1.0, wait_timeout_f if wait_timeout_f else 10.0))
            try:
                ack_val = await asyncio.wait_for(asyncio.shield(ack_fut), timeout=ack_timeout)
                if ack_val.get("status") == "REJECTED":
                    code = str(ack_val.get("code") or "REJECTED")
                    if result_fut.done():
                        return result_fut.result()
                    res = _err_result(task_id, root_id, "REJECTED", code, str(ack_val.get("message") or code))
                    self.store.update_task(
                        task_id, status="REJECTED", result_json=json.dumps(res, ensure_ascii=False),
                        finished_at=time.time(),
                    )
                    return res
                status_a = str(ack_val.get("status") or "ACCEPTED")
                return {
                    "task_id": task_id, "root_task_id": root_id, "status": status_a,
                    "message": ack_val.get("message") or status_a, "ack_received": True,
                    "saved_files": [],
                }
            except asyncio.TimeoutError:
                if result_fut.done():
                    return result_fut.result()
                rec = self.store.get_task(task_id)
                if rec and rec.get("result"):
                    return dict(rec["result"], saved_files=rec["result"].get("saved_files", []))
                # 保持 result future 在注册表，迟到结果照样落盘与回传文件；注册兜底清理防泄漏
                self._schedule_future_cleanup(task_id, max(wait_timeout_f, timeout_i, 300) + 60)
                return {
                    "task_id": task_id, "root_task_id": root_id, "status": "ACCEPTED",
                    "ack_received": False, "message": "task.submit sent; awaiting async result",
                    "saved_files": [],
                }

        # wait=True：等待 task.result / task.ack(REJECTED) / task.event(REJECTED) 任一唤醒
        try:
            res = await asyncio.wait_for(asyncio.shield(result_fut), timeout=max(0.05, wait_timeout_f))
            if isinstance(res, dict):
                res.setdefault("task_id", task_id)
                res.setdefault("root_task_id", root_id)
                res.setdefault("saved_files", [])
                res.setdefault("summary", str(res.get("output") or "")[:300])
                res.setdefault("output", "")
                if "result" not in res:
                    res["result"] = res.get("output") or ""
            return res
        except asyncio.TimeoutError:
            if result_fut.done():
                try:
                    return result_fut.result()
                except Exception:
                    pass
            # 尽力向目标发送取消请求（远端可能仍在跑，结果仍允许迟到落库）
            try:
                cancel_payload = {"task_id": task_id, "reason": "local wait_timeout expired"}
                cancel_env = make_envelope("task.cancel", me, target, cancel_payload)
                await asyncio.wait_for(self._send_to_device(target, cancel_env), timeout=3.0)
            except Exception as exc:
                logger.debug("best-effort cancel on wait timeout failed: %s", exc)
            self.store.update_task(task_id, message="local wait timeout (TIMEOUT_WAITING_ACK)")
            self._schedule_future_cleanup(task_id, max(timeout_i, 600) + 60)
            return _err_result(task_id, root_id, "TIMEOUT_WAITING_ACK", "TIMEOUT_WAITING_ACK",
                               "等待超时，远端任务可能仍在运行，可用 status/result 查询，避免盲目重发") | {
                "wait_timeout_expired": True,
            }
        finally:
            # 若 future 已完成则清理；未完成的在 timeout 分支由定时器清理
            if result_fut.done() and self._pending_results.get(task_id) is result_fut:
                self._pending_results.pop(task_id, None)
            if ack_fut.done() and self._pending_acks.get(task_id) is ack_fut:
                self._pending_acks.pop(task_id, None)

    def _schedule_future_cleanup(self, task_id: str, delay: float) -> None:
        loop = asyncio.get_running_loop()

        def _cleanup():
            fut = self._pending_results.get(task_id)
            if fut is not None and fut.done():
                self._pending_results.pop(task_id, None)
            else:
                # 已完成或未完成的超期条目都解除注册，避免长期泄漏
                self._pending_results.pop(task_id, None)
            afut = self._pending_acks.get(task_id)
            if afut is not None and afut.done():
                self._pending_acks.pop(task_id, None)

        loop.call_later(max(10.0, float(delay)), _cleanup)

    def _persist_local_rejected_out(self, res: Dict[str, Any], target: str, prompt: str,
                                   chain: list, root_id: str, origin: str) -> None:
        tid = res["task_id"]
        now = time.time()
        try:
            self.store.create_task(
                task_id=tid, root_task_id=root_id, parent_task_id=None,
                origin_device=origin, source_device=self.config.device_name, target_device=target,
                hop_chain_json=json.dumps(chain, ensure_ascii=False),
                report_to_json=json.dumps([self.config.device_name], ensure_ascii=False),
                direction="out", status="REJECTED", progress=0.0, stage="rejected",
                message=res["message"], prompt_summary=prompt[:200],
                result_json=json.dumps(res, ensure_ascii=False),
                created_at=now, updated_at=now, finished_at=now,
            )
        except Exception as exc:
            logger.warning("persist local rejected task failed: %s", exc)

    # ────────────────────────── 业务处理：入站任务 ──────────────────────────

    async def _on_task_submit(self, msg: Dict[str, Any], conn: Optional[_Conn], peer_name: str) -> None:
        p = msg.get("payload") or {}
        msg_from = msg.get("from") or peer_name
        task_id = p.get("task_id")
        root_task_id = p.get("root_task_id") or task_id
        if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            return

        async def reject(code: str, message: str) -> None:
            await self._reject_inbound(task_id, root_task_id, code, message, msg_from, p, conn)

        target_device = p.get("target_device")
        if target_device not in (self.config.device_name, "*"):
            await reject("INVALID_MESSAGE", "payload.target_device mismatch with this node")
            return

        allowed = self.config.allowed_senders or ["*"]
        source_device = p.get("source_device")
        if "*" not in allowed:
            if msg_from not in allowed or (isinstance(source_device, str) and source_device not in allowed):
                await reject("UNAUTHORIZED_SENDER", "sender not in allowed_senders")
                return

        if source_device is None:
            source_device = msg_from
        if source_device != msg_from:
            await reject("UNAUTHORIZED_SENDER", "payload.source_device must equal authenticated sender")
            return

        origin_device = p.get("origin_device") or source_device
        prompt = p.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > 256 * 1024:
            await reject("INVALID_MESSAGE", "invalid prompt")
            return

        hop_chain = p.get("hop_chain")
        if not isinstance(hop_chain, list) or not hop_chain or not all(is_valid_device_name(x) for x in hop_chain):
            await reject("INVALID_MESSAGE", "hop_chain must be a non-empty list of device names")
            return
        if len(hop_chain) > 32:
            await reject("HOP_LIMIT_EXCEEDED", "hop_chain length exceeds hard cap 32")
            return
        try:
            req_max_hops = int(p.get("max_hops") or self.config.max_hops)
        except (TypeError, ValueError):
            await reject("INVALID_MESSAGE", "invalid max_hops")
            return
        eff_max_hops = min(req_max_hops, int(self.config.max_hops))

        # 自调回环（本机来源又发给本机）
        if source_device == self.config.device_name and not self.config.allow_loopback:
            await reject("CYCLE_DETECTED", "self_tasking not allowed (source_device equals local node)")
            return
        # 环路：本机已出现在到达本机前的路径中
        if self.config.device_name in hop_chain and not self.config.allow_cycles:
            await reject("CYCLE_DETECTED", "device already present in hop_chain")
            return
        if len(hop_chain) >= eff_max_hops:
            await reject("HOP_LIMIT_EXCEEDED", f"hop_chain len {len(hop_chain)} >= max_hops {eff_max_hops}")
            return
        # 拓扑不变量：首 origin、尾 source
        if hop_chain[0] != origin_device or hop_chain[-1] != source_device:
            await reject("INVALID_MESSAGE", "hop_chain head must equal origin_device and tail must equal source_device")
            return

        # 幂等 / 重复投递检测（在写 inbox 与执行前）
        idem = p.get("idempotency_key")
        idem_key = idem if isinstance(idem, str) and idem else None
        existing = self.store.get_task(task_id)
        if existing is None and idem_key:
            by_idem = self.store.get_task_by_idempotency(idem_key)
            if by_idem and by_idem.get("direction") == "in":
                existing = by_idem
        if existing is not None:
            cur_status = str(existing.get("status") or "ACCEPTED")
            ack_status = "REJECTED" if cur_status == "REJECTED" else (
                "QUEUED" if cur_status == "QUEUED" else "ACCEPTED"
            )
            code = None
            if cur_status == "REJECTED" and existing.get("result"):
                code = existing["result"].get("code")
            ack_p = {
                "task_id": existing["task_id"], "root_task_id": existing.get("root_task_id") or root_task_id,
                "status": ack_status, "message": "duplicate submit ignored", "code": code,
            }
            await self._send_to_device(msg_from, make_envelope("task.ack", self.config.device_name, msg_from, ack_p), prefer_conn=conn)
            cached_res = existing.get("result")
            if cur_status in TERMINAL_STATUSES and isinstance(cached_res, dict) and cached_res.get("status") in VALID_RESULT_STATUSES:
                r_payload = dict(cached_res)
                r_payload["target_device"] = msg_from
                for k in ("code", "error_code", "result"):
                    r_payload.pop(k, None)
                await self._send_to_device(
                    msg_from, make_envelope("task.result", self.config.device_name, msg_from, r_payload),
                    prefer_conn=conn,
                )
            return

        # 文件落盘校验（先验后写 .part 再 rename，跑在线程里防阻塞事件循环）
        task_dir = os.path.join(self.data_dir, "tasks", _safe_path_component(task_id))
        inbox_dir = os.path.join(task_dir, "inbox")
        manifests = p.get("files") or []
        if not isinstance(manifests, list):
            await reject("INVALID_MESSAGE", "files must be a list")
            return
        inbox_paths: List[str] = []
        if manifests:
            try:
                inbox_paths = await asyncio.to_thread(
                    write_manifest_files, manifests, inbox_dir,
                    float(self.config.max_file_mb), float(self.config.max_total_files_mb),
                )
            except FileError as exc:
                await reject(exc.code, exc.message)
                return
            except Exception as exc:
                logger.error("inbox write failed task_id=%s: %s", task_id, type(exc).__name__)
                await reject("INTERNAL_ERROR", "failed to store attachments")
                return

        report_list = p.get("report_to")
        if isinstance(report_list, list) and report_list:
            report_targets = _dedupe_list([x for x in report_list if is_valid_device_name(x)])
        else:
            report_targets = _dedupe_list([msg_from, origin_device if is_valid_device_name(origin_device) else msg_from])

        try:
            timeout_sec = int(p.get("timeout_sec") or self.config.task_timeout_sec or 1800)
        except (TypeError, ValueError):
            timeout_sec = int(self.config.task_timeout_sec)
        timeout_sec = max(1, timeout_sec)

        queued_now = self._sem.locked() if self._sem is not None else False
        init_status = "QUEUED" if queued_now else "ACCEPTED"
        now = time.time()
        self.store.create_task(
            task_id=task_id, root_task_id=root_task_id, parent_task_id=p.get("parent_task_id"),
            origin_device=origin_device, source_device=source_device, target_device=self.config.device_name,
            hop_chain_json=json.dumps(hop_chain, ensure_ascii=False),
            report_to_json=json.dumps(report_targets, ensure_ascii=False),
            direction="in", status=init_status, progress=0.0, stage="queued" if queued_now else "accepted",
            message="queued for execution slot" if queued_now else "task accepted",
            prompt_summary=prompt[:200], created_at=now, updated_at=now,
            idempotency_key=idem_key,
        )
        os.makedirs(os.path.join(task_dir, "work"), exist_ok=True)
        os.makedirs(os.path.join(task_dir, "outbox"), exist_ok=True)

        ack_payload = {
            "task_id": task_id, "root_task_id": root_task_id, "status": init_status,
            "message": "task queued" if queued_now else "task accepted", "code": None,
        }
        await self._send_to_device(
            msg_from, make_envelope("task.ack", self.config.device_name, msg_from, ack_payload),
            prefer_conn=conn,
        )

        rec_info = {
            "task_id": task_id, "root_task_id": root_task_id, "parent_task_id": p.get("parent_task_id"),
            "origin_device": origin_device, "source_device": source_device,
            "target_device": self.config.device_name, "report_to": report_targets,
            "hop_chain": list(hop_chain), "prompt": prompt, "timeout_sec": timeout_sec,
            "metadata": p.get("metadata") if isinstance(p.get("metadata"), dict) else {},
            "task_dir": task_dir, "inbox_dir": inbox_dir, "inbox_paths": inbox_paths,
        }
        job = asyncio.create_task(self._run_inbound_job(rec_info, msg_from, conn), name=f"lix_link-job-{task_id[:8]}")
        self._task_jobs[task_id] = job

        def _job_done(t: asyncio.Task) -> None:
            if self._task_jobs.get(task_id) is t:
                self._task_jobs.pop(task_id, None)
            if not t.cancelled() and t.exception() is not None:
                logger.error("inbound job crashed task_id=%s: %s", task_id, type(t.exception()).__name__)

        job.add_done_callback(_job_done)

    async def _reject_inbound(self, task_id: str, root_task_id: str, code: str, message: str,
                              msg_from: str, submit_p: Dict[str, Any], conn: Optional[_Conn]) -> None:
        msg = f"{code}: {message}"
        logger.info("reject inbound task task_id=%s code=%s", task_id, code)
        now = time.time()
        try:
            r_summary = _err_result(task_id, root_task_id, "REJECTED", code, message)
            self.store.create_task(
                task_id=task_id, root_task_id=root_task_id, parent_task_id=submit_p.get("parent_task_id"),
                origin_device=submit_p.get("origin_device") or msg_from,
                source_device=submit_p.get("source_device") or msg_from,
                target_device=self.config.device_name,
                hop_chain_json=json.dumps(submit_p.get("hop_chain") or [], ensure_ascii=False),
                report_to_json=json.dumps(submit_p.get("report_to") or [msg_from], ensure_ascii=False),
                direction="in", status="REJECTED", progress=0.0, stage="rejected",
                message=msg, prompt_summary=str(submit_p.get("prompt") or "")[:200],
                result_json=json.dumps(r_summary, ensure_ascii=False),
                created_at=now, updated_at=now, finished_at=now,
            )
        except Exception as exc:
            logger.warning("persist rejected task failed: %s", exc)

        ack_p = {
            "task_id": task_id, "root_task_id": root_task_id, "status": "REJECTED",
            "message": msg, "code": code,
        }
        await self._send_to_device(
            msg_from, make_envelope("task.ack", self.config.device_name, msg_from, ack_p),
            prefer_conn=conn,
        )
        seq = self.store.next_event_seq(task_id)
        ev_p = {
            "task_id": task_id, "root_task_id": root_task_id, "parent_task_id": submit_p.get("parent_task_id"),
            "origin_device": submit_p.get("origin_device") or msg_from,
            "source_device": self.config.device_name, "target_device": msg_from,
            "hop_chain": submit_p.get("hop_chain") if isinstance(submit_p.get("hop_chain"), list) else [],
            "seq": seq, "status": "REJECTED", "progress": 0, "stage": "rejected",
            "message": msg, "code": code, "ts": time.time(),
        }
        self.store.add_event(task_id, seq, "REJECTED", 0.0, "rejected", msg, ev_p["ts"])
        await self._send_to_device(
            msg_from, make_envelope("task.event", self.config.device_name, msg_from, ev_p),
            prefer_conn=conn,
        )

    async def _run_inbound_job(self, info: Dict[str, Any], msg_from: str, conn: Optional[_Conn]) -> None:
        task_id = info["task_id"]
        me = self.config.device_name
        cancel_ev = asyncio.Event()
        self._task_cancel[task_id] = cancel_ev
        report_targets = _dedupe_list(info.get("report_to") or [msg_from])
        task_dir = info["task_dir"]
        outbox_dir = os.path.join(task_dir, "outbox")
        work_dir = os.path.join(task_dir, "work")
        inbox_dir = info["inbox_dir"]
        inbox_paths = info.get("inbox_paths") or []

        progress_state = {"progress": 5.0, "stage": "running", "message": "running"}

        async def emit_event(status: str, progress: float, stage: str, message: str,
                            update_task_status: bool = True) -> None:
            seq = self.store.next_event_seq(task_id)
            ts = time.time()
            self.store.add_event(task_id, seq, status, progress, stage, message, ts)
            rec_now = self.store.get_task(task_id)
            cur_status = rec_now.get("status") if rec_now else None
            can_update = True
            if cur_status in TERMINAL_STATUSES and status not in TERMINAL_STATUSES and update_task_status:
                can_update = False
            if update_task_status and can_update:
                fields: Dict[str, Any] = {
                    "progress": progress, "stage": stage, "message": message[:500],
                }
                if status in TERMINAL_STATUSES or status in ("ACCEPTED", "QUEUED", "RUNNING"):
                    fields["status"] = status
                if status in TERMINAL_STATUSES:
                    fields["finished_at"] = ts
                self.store.update_task(task_id, **fields)

            base_p = {
                "task_id": task_id, "root_task_id": info["root_task_id"],
                "parent_task_id": info.get("parent_task_id"), "origin_device": info["origin_device"],
                "source_device": me, "hop_chain": info["hop_chain"],
                "seq": seq, "status": status, "progress": progress, "stage": stage,
                "message": message, "ts": ts,
            }
            for recipient in report_targets:
                p = dict(base_p)
                p["target_device"] = recipient
                env = make_envelope("task.event", me, recipient, p)
                pref = conn if (recipient == msg_from and conn is not None and not conn.is_relay) else None
                try:
                    await self._send_to_device(recipient, env, prefer_conn=pref)
                except Exception as exc:
                    logger.debug("send event to %s failed: %s", recipient, type(exc).__name__)

        acquired_sem = False
        ticker_task: Optional[asyncio.Task] = None
        exec_task: Optional[asyncio.Task] = None
        cancel_wait_task: Optional[asyncio.Task] = None
        try:
            await emit_event("ACCEPTED", 0.0, "queued" if self._sem.locked() else "accepted",
                             "waiting for execution slot" if self._sem.locked() else "task accepted")

            # 获取并发执行槽位（可被取消打断）
            while not cancel_ev.is_set():
                try:
                    await asyncio.wait_for(self._sem.acquire(), timeout=0.2)
                    acquired_sem = True
                    break
                except asyncio.TimeoutError:
                    continue

            if cancel_ev.is_set() or self._stopping and cancel_ev.is_set():
                outcome = {
                    "status": "CANCELLED", "output": "", "error": "TASK_CANCELLED",
                    "started_at": time.time(), "finished_at": time.time(), "metrics": {},
                }
            else:
                if self.store.get_task(task_id).get("status") == "QUEUED":
                    # 之前 QUEUED 的现在拿到槽位，补一条状态迁移（ACK ACCEPTED）
                    ack_p = {"task_id": task_id, "root_task_id": info["root_task_id"],
                             "status": "ACCEPTED", "message": "dequeued, starting execution", "code": None}
                    await self._send_to_device(
                        msg_from, make_envelope("task.ack", me, msg_from, ack_p),
                        prefer_conn=conn if conn is not None and not conn.is_relay else None,
                    )
                self.store.update_task(task_id, status="RUNNING", progress=5.0, stage="running")
                await emit_event("RUNNING", 5.0, "running", "task started")
                if self._sem.locked() and progress_state["progress"] < 10.0:
                    progress_state["progress"] = 10.0

                async def on_progress(p_val: float, stage: str, message: str) -> None:
                    progress_state["progress"] = min(95.0, max(5.0, float(p_val)))
                    progress_state["stage"] = str(stage or "running")[:60]
                    progress_state["message"] = str(message or "")[:300]

                timeout_sec = float(info["timeout_sec"])
                reply_addr = self._reply_addr() or ""
                ctx = TaskRunContext(
                    task_id=task_id, root_task_id=info["root_task_id"],
                    parent_task_id=info.get("parent_task_id"), origin_device=info["origin_device"],
                    source_device=info["source_device"], target_device=me,
                    hop_chain=list(info["hop_chain"]), prompt=info["prompt"],
                    metadata=info.get("metadata") or {}, timeout_sec=timeout_sec,
                    task_dir=task_dir, work_dir=work_dir, inbox_dir=inbox_dir, outbox_dir=outbox_dir,
                    inbox_paths=list(inbox_paths), reply_addr=reply_addr, config=self.config,
                    on_progress=on_progress, cancel_event=cancel_ev,
                    delegate=None, control_url=self.control_url, control_token=self.control_token,
                )

                async def _delegate(child_target: str, child_prompt: str) -> Dict[str, Any]:
                    outgoing_hops = list(info["hop_chain"]) + [me]
                    child_timeout = max(60, timeout_sec)
                    return await self.submit_task(
                        child_target, child_prompt, files=None, wait=True,
                        wait_timeout=max(90.0, child_timeout + 30.0), timeout_sec=child_timeout,
                        parent_task_id=task_id, metadata={},
                        root_task_id=info["root_task_id"], origin_device=info["origin_device"],
                        hop_chain=outgoing_hops,
                        report_to=list(dict.fromkeys([me, info["origin_device"]])),
                    )

                ctx.delegate = _delegate

                # 周期心跳任务：向 report_to 证明节点仍在干活
                interval = float(self.config.progress_interval_sec)
                if interval and interval > 0:
                    async def _ticker():
                        try:
                            while True:
                                await asyncio.sleep(interval)
                                await emit_event(
                                    "RUNNING", min(95.0, progress_state["progress"]),
                                    progress_state["stage"], progress_state["message"],
                                )
                        except asyncio.CancelledError:
                            pass
                    ticker_task = asyncio.create_task(_ticker(), name=f"lix_link-hb-{task_id[:8]}")

                exec_task = asyncio.create_task(self.executor.run(ctx), name=f"lix_link-exec-{task_id[:8]}")
                cancel_wait_task = asyncio.create_task(cancel_ev.wait())
                done, _pending = await asyncio.wait(
                    {exec_task, cancel_wait_task}, timeout=timeout_sec,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if exec_task in done:
                    try:
                        outcome = exec_task.result()
                    except Exception as exc:
                        logger.exception("executor raised for task %s", task_id)
                        outcome = {
                            "status": "FAILED", "output": "", "error": "INTERNAL_ERROR",
                            "summary": f"executor exception: {type(exc).__name__}",
                            "started_at": time.time(), "finished_at": time.time(), "metrics": {},
                        }
                elif cancel_wait_task in done and cancel_wait_task.result():
                    cancel_ev.set()
                    self.executor.terminate(task_id)
                    try:
                        outcome = await asyncio.wait_for(exec_task, timeout=5.0)
                    except Exception:
                        outcome = {}
                    outcome["status"] = "CANCELLED"
                    outcome["error"] = "TASK_CANCELLED"
                    outcome.setdefault("output", "")
                    outcome.setdefault("started_at", time.time())
                    outcome["finished_at"] = time.time()
                    # 级联取消本任务派生的出站子任务
                    await self._cascade_cancel_children(task_id)
                else:
                    # 执行超时：杀进程树并标记 TIMEOUT / TASK_TIMEOUT（给用户取消同刻发生时优先取消）
                    self.executor.terminate(task_id)
                    prev_outcome: Dict[str, Any] = {}
                    try:
                        prev_outcome = await asyncio.wait_for(asyncio.shield(exec_task), timeout=4.0)
                    except asyncio.TimeoutError:
                        exec_task.cancel()
                    except Exception:
                        pass
                    # 超时定时器先到期即判超时；显式用户取消由上方 cancel_wait_task 分支优先捕获
                    is_user_cancel = False
                    outcome = {
                        "status": "TIMEOUT",
                        "error": "TASK_TIMEOUT",
                        "output": str(prev_outcome.get("output") or ""),
                        "summary": f"TASK_TIMEOUT: task exceeded {timeout_sec}s budget",
                        "started_at": float(prev_outcome.get("started_at") or (time.time() - timeout_sec)),
                        "finished_at": time.time(),
                        "metrics": dict(prev_outcome.get("metrics") or {}),
                    }
                    outcome["metrics"]["timed_out"] = not is_user_cancel
                    outcome["metrics"]["timedOut"] = not is_user_cancel
                    await self._cascade_cancel_children(task_id)
                # 若 exec_task 仍在后台退出中，确保它不会变孤儿任务
                if exec_task and not exec_task.done():
                    exec_task.cancel()
                    try:
                        await exec_task
                    except (asyncio.CancelledError, Exception):
                        pass

            # 汇总输出与回传文件
            output = str(outcome.get("output") or "")
            status = str(outcome.get("status") or "FAILED").upper()
            if status not in VALID_RESULT_STATUSES:
                status = "FAILED"
            error = outcome.get("error")
            if error is not None and str(error) not in ERROR_CODE_SET:
                error = str(error)[:64] if str(error) in ERROR_CODE_SET else (
                    str(error) if str(error) in ERROR_CODE_SET else ("EXEC_FAILED" if status == "FAILED" else None)
                )
            summary = str(outcome.get("summary") or output[:300] or status)[:500]
            if status == "TIMEOUT":
                summary = f"TASK_TIMEOUT: task exceeded {int(info['timeout_sec'])}s and process group terminated"
            elif status == "CANCELLED":
                summary = summary or "TASK_CANCELLED: task cancelled"
            elif status == "FAILED" and not summary:
                summary = "EXEC_FAILED: task failed"

            try:
                ret_manifests = await asyncio.to_thread(
                    collect_return_files, outbox_dir, output,
                    float(self.config.return_max_file_mb), float(self.config.max_total_files_mb),
                )
            except FileError as exc:
                logger.warning("collect return files failed task_id=%s: %s", task_id, exc.code)
                ret_manifests = []
            # base64 后帧大小保护（留安全边际给 prompt/output 等字段）
            while sum(len(m.get("content_b64", "")) for m in ret_manifests) > MAX_FRAME_BYTES - 2 * 1024 * 1024 and ret_manifests:
                dropped = ret_manifests.pop()
                logger.warning("drop oversized return file to fit frame: %s", dropped.get("name"))

            started_at = float(outcome.get("started_at") or time.time())
            finished_at = float(outcome.get("finished_at") or time.time())
            metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), dict) else {}
            result_id = new_uuid()

            # 先更新本地状态与终态事件，再发送持久 task.result
            self.store.update_task(
                task_id, stage=status.lower(),
            )
            await emit_event(
                status, 100.0 if status == "SUCCEEDED" else float(progress_state["progress"]),
                status.lower(), summary, update_task_status=True,
            )

            base_result = {
                "task_id": task_id, "root_task_id": info["root_task_id"],
                "parent_task_id": info.get("parent_task_id"), "origin_device": info["origin_device"],
                "source_device": me, "hop_chain": info["hop_chain"],
                "result_id": result_id, "status": status, "summary": summary, "output": output,
                "error": error, "files": ret_manifests,
                "started_at": started_at, "finished_at": finished_at,
                "duration_sec": max(0.0, finished_at - started_at), "metrics": metrics,
            }
            self.store.add_result(result_id, task_id, dict(base_result, target_device=me))
            # result_json 保留完整 files manifest（含 content_b64），供幂等重复提交直接重投原结果
            local_stored_res = dict(base_result, target_device=self.config.device_name)
            self.store.update_task(
                task_id, status=status, progress=100.0 if status == "SUCCEEDED" else float(progress_state["progress"]),
                finished_at=finished_at, result_json=json.dumps(local_stored_res, ensure_ascii=False),
                message=summary,
            )

            # 持久 outbox 入队 + 首次投递（每个 report_to 目标各一份）
            for recipient in report_targets:
                if not recipient or recipient == me:
                    continue
                p = dict(base_result)
                p["target_device"] = recipient
                env = make_envelope("task.result", me, recipient, p)
                delivery_id = self._spool_result_delivery(env, recipient)
                pref = conn if (recipient == msg_from and conn is not None and not conn.is_relay) else None
                try:
                    ok = await self._send_to_device(recipient, env, prefer_conn=pref)
                except Exception as exc:
                    logger.debug("first result send failed to %s: %s", recipient, exc)
                    ok = False
                backoff_next = 2.0 if ok else 1.0
                self.store.note_pending_attempt(delivery_id, time.time() + backoff_next)
            self._resend_wakeup.set()
        except asyncio.CancelledError:
            # 节点停机取消 job 时不向外部发假结果（任务已由停机清理或恢复逻辑处理）
            raise
        except Exception as exc:
            logger.exception("inbound job unexpected failure task_id=%s: %s", task_id, type(exc).__name__)
            try:
                await self._send_failure_fallback(info, msg_from, report_targets)
            except Exception:
                pass
        finally:
            if ticker_task is not None:
                ticker_task.cancel()
                try:
                    await ticker_task
                except asyncio.CancelledError:
                    pass
            for t in (cancel_wait_task,):
                if t is not None and not t.done():
                    t.cancel()
            if acquired_sem and self._sem is not None:
                self._sem.release()
            self._task_cancel.pop(task_id, None)
            self._task_jobs.pop(task_id, None)

    async def _cascade_cancel_children(self, parent_task_id: str) -> None:
        try:
            children = self.store.list_tasks(limit=500)
            for ch in children:
                if ch.get("parent_task_id") == parent_task_id and ch.get("status") not in TERMINAL_STATUSES:
                    ct = ch.get("target_device")
                    ctid = ch.get("task_id")
                    if ctid in self._task_cancel:
                        self._task_cancel[ctid].set()
                    if ct and ct != self.config.device_name:
                        env = make_envelope("task.cancel", self.config.device_name, ct, {
                            "task_id": ctid, "reason": "parent task cancelled",
                        })
                        await self._send_to_device(ct, env)
        except Exception as exc:
            logger.debug("cascade cancel error: %s", exc)

    async def _send_failure_fallback(self, info: Dict[str, Any], msg_from: str, report_targets: List[str]) -> None:
        task_id = info["task_id"]
        result_id = new_uuid()
        now = time.time()
        targets = report_targets or [msg_from]
        for r in targets:
            p = {
                "task_id": task_id, "root_task_id": info["root_task_id"],
                "parent_task_id": info.get("parent_task_id"), "origin_device": info["origin_device"],
                "source_device": self.config.device_name, "target_device": r,
                "hop_chain": info["hop_chain"], "result_id": result_id, "status": "FAILED",
                "summary": "INTERNAL_ERROR: internal task scheduler failure", "output": "",
                "error": "INTERNAL_ERROR", "files": [], "started_at": now, "finished_at": now,
                "duration_sec": 0.0, "metrics": {},
            }
            env = make_envelope("task.result", self.config.device_name, r, p)
            delivery_id = self._spool_result_delivery(env, r)
            await self._send_to_device(r, env)
            self.store.note_pending_attempt(delivery_id, time.time() + 3.0)

    def _spool_result_delivery(self, envelope: Dict[str, Any], target: str) -> str:
        payload = envelope.get("payload") or {}
        result_id = str(payload.get("result_id") or envelope.get("id"))
        delivery_id = f"{result_id}:{target}"
        spool_dir = os.path.join(self.data_dir, "outbox_spool")
        os.makedirs(spool_dir, exist_ok=True)
        fp = os.path.join(spool_dir, f"{_safe_path_component(result_id)}__{_safe_path_component(target)}.json")
        try:
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(envelope, f, ensure_ascii=False)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, fp)
        except OSError as exc:
            logger.error("写 outbox spool 失败: %s", exc)
        self.store.enqueue_pending_result(delivery_id, result_id, payload.get("task_id", ""), target, fp)
        return delivery_id

    async def _result_resend_loop(self) -> None:
        while not self._stopping:
            self._resend_wakeup.clear()
            try:
                rows = self.store.due_pending_results(time.time(), limit=30)
                for row in rows:
                    if self._stopping:
                        break
                    # 至少重试 10 分钟，窗口放宽到 24h（契约要求持久 at-least-once）
                    if time.time() - float(row.get("created_at") or time.time()) > 86400:
                        continue
                    fp = row.get("file_path") or ""
                    if not os.path.isfile(fp):
                        self.store.ack_pending_results(row["result_id"], sender=row["target_device"])
                        continue
                    try:
                        with open(fp, "r", encoding="utf-8") as f:
                            env = json.load(f)
                    except (OSError, ValueError) as exc:
                        logger.warning("读 spool 文件失败 %s: %s", fp, exc)
                        continue
                    target = row["target_device"]
                    try:
                        ok = await self._send_to_device(target, env)
                    except Exception as exc:
                        logger.debug("resend result exception: %s", exc)
                        ok = False
                    attempts = int(row.get("attempts") or 0)
                    if ok:
                        interval = min(60.0, 3.0 * (2 ** min(attempts, 5)))
                    else:
                        interval = min(30.0, 3.0 + attempts * 1.5)
                    self.store.note_pending_attempt(row["delivery_id"], time.time() + interval)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("result resend loop error: %s", exc)

            # 有活跃连接时缩短唤醒间隔到 ~3s，同时响应中继重连事件立即唤醒
            try:
                await asyncio.wait_for(self._resend_wakeup.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                pass

    # ────────────────────────── 业务处理：回执/事件/结果/取消 ──────────────────────────

    def _verify_outbound_sender(self, tid: str, msg_from: str) -> tuple[bool, Optional[Dict[str, Any]]]:
        """严格按传输层已认证来源（信封 from）校验 ack/event/result 的发送方。

        返回 (sender_ok, task_rec)：
        - 本地无记录（后代任务直报 origin 的旁路记录）：允许落盘展示（sender_ok=True, rec=None），
          但调用方不得据此 resolve 任何根任务 future。
        - 本地出站任务（direction="out"）：msg_from 必须等于任务记录的 target_device；
          绝不采信 payload 里可被伪造的 source_device 字段。
        - 本地入站任务（direction="in"）：外部帧不得覆盖其状态/事件/结果（sender_ok=False）。
        """
        rec = self.store.get_task(tid)
        if rec is None:
            return True, None
        if rec.get("direction") == "out":
            expected_target = rec.get("target_device")
            if expected_target and msg_from != expected_target:
                return False, rec
            return True, rec
        return False, rec

    async def _on_task_ack(self, msg: Dict[str, Any], conn: Optional[_Conn]) -> None:
        p = msg.get("payload") or {}
        tid = p.get("task_id")
        status = str(p.get("status") or "").upper()
        if not isinstance(tid, str):
            return
        msg_from = str(msg.get("from") or "")
        if status == "ACKED":
            result_id = p.get("result_id")
            sender = msg.get("from")
            # 仅确认发给该发送方(target_device) 的待投递结果；SQL 按 target_device 绑定来源，第三方无法伪造确认
            if isinstance(result_id, str) and result_id:
                self.store.ack_pending_results(result_id, sender=sender)
            return

        if status not in ("ACCEPTED", "QUEUED", "REJECTED"):
            return
        sender_ok, rec = self._verify_outbound_sender(tid, msg_from)
        if not sender_ok:
            logger.warning("ignore spoofed task.ack(%s) task_id=%s from=%s", status, tid[:16], msg_from)
            return
        msg_text = str(p.get("message") or "")[:500]
        if rec and str(rec.get("status")) not in TERMINAL_STATUSES:
            self.store.update_task(tid, status=status, message=msg_text)
        ack_fut = self._pending_acks.get(tid)
        if ack_fut is not None and not ack_fut.done():
            ack_fut.set_result(dict(p))

        if status == "REJECTED":
            code = str(p.get("code") or "REJECTED")
            root_id = p.get("root_task_id") or (rec.get("root_task_id") if rec else tid)
            res = _err_result(tid, root_id, "REJECTED", code, msg_text or code)
            self.store.update_task(
                tid, status="REJECTED", message=res["message"], finished_at=time.time(),
                result_json=json.dumps(res, ensure_ascii=False),
            )
            rfut = self._pending_results.get(tid)
            if rfut is not None and not rfut.done():
                rfut.set_result(res)

    async def _on_task_event(self, msg: Dict[str, Any], conn: Optional[_Conn]) -> None:
        p = msg.get("payload") or {}
        tid = p.get("task_id")
        seq = p.get("seq")
        if not isinstance(tid, str) or not isinstance(seq, int) or isinstance(seq, bool):
            return
        status = str(p.get("status") or "RUNNING")
        progress = float(p.get("progress") or 0.0)
        stage = str(p.get("stage") or "")[:80]
        message = str(p.get("message") or "")[:1000]
        ts = float(p.get("ts") or time.time())
        msg_from = str(msg.get("from") or "")
        sender_ok, rec = self._verify_outbound_sender(tid, msg_from)
        if not sender_ok:
            logger.warning("ignore spoofed task.event task_id=%s from=%s", tid[:16], msg_from)
            return
        inserted = self.store.add_event(tid, seq, status, progress, stage, message, ts)
        if not inserted:
            return  # 重复事件静默去重

        if rec is not None:
            cur_status = str(rec.get("status") or "")
            # 终态不可逆（除迟到的真实终态结果在 _on_task_result 里更新外）
            if cur_status in TERMINAL_STATUSES:
                return
            # 乱序旧事件只记审计，不回改进度状态：比较已存储最大 seq
            events = self.store.list_events(tid)
            max_seq = max((int(e["seq"]) for e in events), default=seq)
            if seq < max_seq and status not in TERMINAL_STATUSES:
                return
            fields: Dict[str, Any] = {"progress": progress, "stage": stage, "message": message[:500]}
            if status in ("ACCEPTED", "QUEUED", "RUNNING", "REPORTING") or status in TERMINAL_STATUSES:
                fields["status"] = status
            if status in TERMINAL_STATUSES:
                fields["finished_at"] = ts
            self.store.update_task(tid, **fields)

        if status == "REJECTED":
            code = str(p.get("code") or "")
            if not code:
                for c in ERROR_CODE_SET:
                    if c in message:
                        code = c
                        break
            code = code or "REJECTED"
            root_id = p.get("root_task_id") or tid
            res = _err_result(tid, root_id, "REJECTED", code, message or code)
            self.store.update_task(
                tid, status="REJECTED", finished_at=ts, result_json=json.dumps(res, ensure_ascii=False),
            )
            afut = self._pending_acks.get(tid)
            if afut is not None and not afut.done():
                afut.set_result({"task_id": tid, "root_task_id": root_id, "status": "REJECTED",
                                 "code": code, "message": message})
            rfut = self._pending_results.get(tid)
            if rfut is not None and not rfut.done():
                rfut.set_result(res)

    async def _on_task_result(self, msg: Dict[str, Any], conn: Optional[_Conn]) -> None:
        p = msg.get("payload") or {}
        tid = p.get("task_id")
        from_dev = msg.get("from") or ""
        if not isinstance(tid, str) or not TASK_ID_RE.match(tid):
            return
        result_id = str(p.get("result_id") or new_uuid())
        me = self.config.device_name

        # 无论是否重复，都立即回 ACKED 让对端停止重投（在 outbox 投递路径上）
        ack_env = make_envelope("task.ack", me, from_dev, {
            "task_id": tid, "root_task_id": p.get("root_task_id") or tid,
            "status": "ACKED", "result_id": result_id, "code": None,
        })
        pref = conn if conn is not None else None
        try:
            await self._send_to_device(from_dev, ack_env, prefer_conn=pref)
        except Exception as exc:
            logger.debug("send result ACK failed: %s", exc)

        # 来源绑定（P0 安全）：只信传输层已认证的 msg.from 与出站任务记录的 target_device 比对，
        # 绝不采信 payload.source_device（攻击者可伪造）。不匹配的帧不改状态/不落盘/不唤醒 future。
        sender_ok, rec_pre = self._verify_outbound_sender(tid, from_dev)
        if not sender_ok:
            logger.warning("ignore spoofed task.result task_id=%s from=%s", tid[:16], from_dev)
            return

        # 去重：result_id 已见或该任务已有终态结果则不再重复落盘/唤醒
        if self.store.has_result(result_id):
            rfut0 = self._pending_results.get(tid)
            rec0 = self.store.get_task(tid)
            if rfut0 is not None and not rfut0.done() and rec0 and rec0.get("result"):
                rfut0.set_result(rec0["result"])
            return
        existing_res = self.store.get_result_by_task(tid)
        if existing_res is not None:
            return

        rec = rec_pre
        expected_sender_ok = True

        # 保存回传文件到 results/<task_id>/files/ 并返回绝对路径
        saved_files: List[str] = []
        files_error: Optional[str] = None
        manifests = p.get("files") or []
        if isinstance(manifests, list) and manifests:
            dest = os.path.join(self.data_dir, "results", _safe_path_component(tid), "files")
            try:
                saved_files = await asyncio.to_thread(
                    write_manifest_files, manifests, dest,
                    float(self.config.return_max_file_mb), float(self.config.max_total_files_mb),
                )
            except FileError as exc:
                files_error = exc.code
                logger.warning("result file verification failed task_id=%s: %s", tid, exc.code)

        status = str(p.get("status") or "SUCCEEDED").upper()
        if status not in VALID_RESULT_STATUSES:
            status = "SUCCEEDED" if status == "ACKED" else "FAILED"
        output = str(p.get("output") or "")
        summary = str(p.get("summary") or output[:300] or status)[:600]
        error = p.get("error") if isinstance(p.get("error"), str) and p.get("error") in ERROR_CODE_SET else (
            None if status == "SUCCEEDED" else (p.get("error") if isinstance(p.get("error"), str) and len(p["error"]) < 40 else "EXEC_FAILED")
        )

        res_dict: Dict[str, Any] = {
            k: v for k, v in p.items() if k != "files"
        }
        res_dict.update({
            "task_id": tid,
            "root_task_id": p.get("root_task_id") or (rec.get("root_task_id") if rec else tid),
            "status": status,
            "summary": summary,
            "output": output,
            "result": output,
            "error": error,
            "saved_files": saved_files,
            "files": [{k: v for k, v in m.items() if k != "content_b64"} for m in manifests if isinstance(m, dict)],
        })
        if files_error:
            res_dict["files_error"] = files_error
        if not expected_sender_ok:
            res_dict["unsolicited"] = True

        self.store.add_result(result_id, tid, res_dict)

        if expected_sender_ok:
            if rec is None:
                now = time.time()
                self.store.create_task(
                    task_id=tid, root_task_id=res_dict["root_task_id"],
                    parent_task_id=p.get("parent_task_id"),
                    origin_device=p.get("origin_device") or from_dev,
                    source_device=p.get("source_device") or from_dev,
                    target_device=p.get("target_device") or me,
                    hop_chain_json=json.dumps(p.get("hop_chain") or [], ensure_ascii=False),
                    report_to_json=json.dumps([me], ensure_ascii=False),
                    direction="in", status=status,
                    progress=100.0 if status == "SUCCEEDED" else float(p.get("progress") or 100),
                    stage=status.lower(), message=summary, result_json=json.dumps(res_dict, ensure_ascii=False),
                    created_at=now, updated_at=now, finished_at=float(p.get("finished_at") or now),
                )
            else:
                self.store.update_task(
                    tid, status=status,
                    progress=100.0 if status == "SUCCEEDED" else float(rec.get("progress") or 0.0),
                    stage=status.lower(), message=summary, finished_at=float(p.get("finished_at") or time.time()),
                    result_json=json.dumps(res_dict, ensure_ascii=False),
                )
            rfut = self._pending_results.get(tid)
            if rfut is not None and not rfut.done():
                rfut.set_result(res_dict)

    async def _on_task_cancel(self, msg: Dict[str, Any], conn: Optional[_Conn], peer_name: str) -> None:
        p = msg.get("payload") or {}
        tid = p.get("task_id")
        if not isinstance(tid, str):
            return
        rec = self.store.get_task(tid)
        msg_from = msg.get("from") or peer_name
        if rec is not None and rec.get("direction") == "in":
            allowed_cancellers = {rec.get("source_device"), rec.get("origin_device")}
            if msg_from not in allowed_cancellers and peer_name not in allowed_cancellers:
                err_env = make_envelope("error", self.config.device_name, msg_from, {
                    "code": "UNAUTHORIZED_SENDER", "message": "not authorized to cancel this task",
                })
                await self._send_to_device(msg_from, err_env, prefer_conn=conn)
                return
            ev = self._task_cancel.get(tid)
            if ev is not None:
                ev.set()
            try:
                self.executor.terminate(tid)
            except Exception as exc:
                logger.warning("terminate on cancel failed: %s", exc)
            if rec.get("status") in TERMINAL_STATUSES:
                return
            # 若任务在排队或执行中，job 会发送 CANCELLED 终态事件与结果；若无活跃 job 兜底补发
            if tid not in self._task_jobs:
                await self._emit_standalone_cancelled(rec, msg_from, conn)
        else:
            # 本地非本节点执行任务：尽力转发取消
            target = (rec.get("target_device") if rec else None) or msg.get("to")
            if target and target != self.config.device_name:
                env = make_envelope("task.cancel", self.config.device_name, target, {
                    "task_id": tid, "reason": p.get("reason") or "cancel forwarded",
                })
                await self._send_to_device(target, env)

    async def _emit_standalone_cancelled(self, rec: Dict[str, Any], msg_from: str, conn: Optional[_Conn]) -> None:
        tid = rec["task_id"]
        now = time.time()
        self.store.update_task(tid, status="CANCELLED", finished_at=now, message="CANCELLED by request")
        seq = self.store.next_event_seq(tid)
        ev_p = {
            "task_id": tid, "root_task_id": rec.get("root_task_id") or tid,
            "parent_task_id": rec.get("parent_task_id"), "origin_device": rec.get("origin_device"),
            "source_device": self.config.device_name, "target_device": msg_from,
            "hop_chain": rec.get("hop_chain") or [], "seq": seq, "status": "CANCELLED",
            "progress": rec.get("progress") or 0, "stage": "cancelled",
            "message": "TASK_CANCELLED", "ts": now,
        }
        self.store.add_event(tid, seq, "CANCELLED", float(ev_p["progress"]), "cancelled", "TASK_CANCELLED", now)
        await self._send_to_device(msg_from, make_envelope("task.event", self.config.device_name, msg_from, ev_p), prefer_conn=conn)
        res_p = {
            "task_id": tid, "root_task_id": rec.get("root_task_id") or tid,
            "parent_task_id": rec.get("parent_task_id"), "origin_device": rec.get("origin_device"),
            "source_device": self.config.device_name, "target_device": msg_from,
            "hop_chain": rec.get("hop_chain") or [], "result_id": new_uuid(), "status": "CANCELLED",
            "summary": "TASK_CANCELLED: cancelled before execution", "output": "", "error": "TASK_CANCELLED",
            "files": [], "started_at": rec.get("created_at"), "finished_at": now, "duration_sec": 0.0, "metrics": {},
        }
        env = make_envelope("task.result", self.config.device_name, msg_from, res_p)
        delivery_id = self._spool_result_delivery(env, msg_from)
        await self._send_to_device(msg_from, env, prefer_conn=conn)
        self.store.note_pending_attempt(delivery_id, now + 3.0)

    # ────────────────────────── 查询与控制 API（契约 §8） ──────────────────────────

    def get_task_status(self, task_id: str) -> dict | None:
        rec = self.store.get_task(task_id, with_events=True)
        if rec is None:
            return None
        result_obj = rec.get("result")
        if isinstance(result_obj, dict):
            rec.setdefault("summary", result_obj.get("summary"))
            rec.setdefault("output", result_obj.get("output"))
            rec.setdefault("error", result_obj.get("error"))
            rec["saved_files"] = result_obj.get("saved_files", [])
            rec["code"] = result_obj.get("code")
        rec["state"] = rec.get("status")
        # 附带同 root 的后代结果摘要（多跳旁路直报观测）
        root_id = rec.get("root_task_id")
        if root_id:
            try:
                descendants = []
                for other in self.store.list_tasks(limit=300):
                    ot = other.get("task_id")
                    if other.get("root_task_id") == root_id and ot != task_id and isinstance(other.get("result"), dict):
                        descendants.append({
                            "task_id": ot, "status": other.get("status"),
                            "summary": other["result"].get("summary"),
                            "source_device": other.get("source_device"),
                            "saved_files": other["result"].get("saved_files", []),
                        })
                rec["descendant_results"] = descendants
            except Exception:
                pass
        return rec

    def get_events(self, task_id: str, since_seq: int = 0) -> list[dict]:
        return self.store.list_events(task_id, since_seq=since_seq)

    def list_tasks(self, limit: int = 500) -> list[dict]:
        return self.store.list_tasks(limit=limit)

    async def list_peers(self) -> list[dict]:
        merged: Dict[str, Dict[str, Any]] = {}
        for name, url in (self.config.peers or {}).items():
            merged[name] = {
                "device": name, "device_name": name, "url": url,
                "online": _is_conn_open(self._direct_out.get(name)) or _is_conn_open(self._direct_in.get(name)),
                "via": "direct",
            }
        for name, c in list(self._direct_out.items()):
            if _is_conn_open(c):
                e = merged.setdefault(name, {"device": name, "device_name": name})
                e["online"] = True
                e["via"] = "direct"
                e["connected_at"] = c.connected_at
        for name, c in list(self._direct_in.items()):
            if _is_conn_open(c):
                e = merged.setdefault(name, {"device": name, "device_name": name})
                e["online"] = True
                e["via"] = "direct"
                e["connected_at"] = c.connected_at

        # 中继在线设备：缓存 2s，主动发 peer.list 到 "_relay_" 查询
        if _is_conn_open(self._relay_conn) and time.time() - self._last_relay_peers_ts > 2.0:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self._peer_list_futures.append(fut)
            try:
                pl = make_envelope("peer.list", self.config.device_name, RELAY_PEER, {})
                await self._relay_conn.send(pl)
                res = await asyncio.wait_for(asyncio.shield(fut), timeout=1.5)
                devices = res.get("devices") if isinstance(res, dict) else None
                if isinstance(devices, list):
                    self._last_relay_peers = [d for d in devices if isinstance(d, dict)]
                    self._last_relay_peers_ts = time.time()
            except asyncio.TimeoutError:
                pass
            except Exception as exc:
                logger.debug("peer.list query failed: %s", exc)
            finally:
                if fut in self._peer_list_futures:
                    self._peer_list_futures.remove(fut)
                if not fut.done():
                    fut.cancel()

        for d in list(self._last_relay_peers):
            name = d.get("device") or d.get("name") or d.get("device_name")
            if not isinstance(name, str) or not name:
                continue
            e = merged.setdefault(name, {"device": name, "device_name": name})
            e["online"] = bool(d.get("online", True))
            e["via"] = e.get("via") or "relay"
            if d.get("connected_at") is not None:
                e["connected_at"] = d.get("connected_at")
            if d.get("last_seen") is not None:
                e["last_seen"] = d.get("last_seen")
        merged.pop(RELAY_PEER, None)
        merged.pop(self.config.device_name, None)
        return sorted(merged.values(), key=lambda x: str(x.get("device") or ""))

    def _local_peer_entries(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for name, c in list(self._direct_in.items()):
            if _is_conn_open(c):
                out.append({"device": name, "online": True, "connected_at": c.connected_at, "last_seen": c.last_seen})
        for name, c in list(self._direct_out.items()):
            if _is_conn_open(c) and not any(x["device"] == name for x in out):
                out.append({"device": name, "online": True, "connected_at": c.connected_at, "last_seen": c.last_seen})
        for name in self.config.peers or {}:
            if not any(x["device"] == name for x in out):
                out.append({"device": name, "online": False})
        return out

    def _handle_peer_list_result(self, msg: Dict[str, Any]) -> None:
        p = msg.get("payload") or {}
        devices = p.get("devices")
        if isinstance(devices, list):
            self._last_relay_peers = [d for d in devices if isinstance(d, dict)]
            self._last_relay_peers_ts = time.time()
        for fut in list(self._peer_list_futures):
            if not fut.done():
                fut.set_result(p)

    async def cancel_task(self, task_id: str) -> dict:
        if not isinstance(task_id, str) or not task_id:
            return {"ok": False, "task_id": str(task_id or ""), "code": "INVALID_MESSAGE", "message": "task_id required"}
        rec = self.store.get_task(task_id)
        local_running = task_id in self._task_cancel or task_id in self._task_jobs
        if local_running:
            ev = self._task_cancel.get(task_id)
            if ev is not None:
                ev.set()
            try:
                self.executor.terminate(task_id)
            except Exception as exc:
                logger.warning("executor.terminate failed in cancel_task: %s", exc)
            await self._cascade_cancel_children(task_id)
            return {"ok": True, "task_id": task_id, "status": "CANCELLING", "message": "cancel signal sent to running task"}

        target = rec.get("target_device") if rec else None
        sent = False
        if target and target != self.config.device_name:
            env = make_envelope("task.cancel", self.config.device_name, target, {
                "task_id": task_id, "reason": "cancelled via cancel_task()",
            })
            try:
                sent = await self._send_to_device(target, env)
            except Exception:
                sent = False
        if rec and rec.get("status") not in TERMINAL_STATUSES:
            self.store.update_task(task_id, status="CANCELLED", finished_at=time.time(),
                                   message="cancelled locally")
        return {
            "ok": True, "task_id": task_id, "status": "CANCELLED" if rec else "CANCEL_SENT",
            "remote_cancel_sent": sent, "message": "cancel processed",
        }

    # ────────────────────────── 本地回环 IPC 控制服务 ──────────────────────────

    async def _start_control_server(self) -> None:
        self._control_server = await asyncio.start_server(self._handle_control_client, "127.0.0.1", 0)
        socks = list(self._control_server.sockets or [])
        if not socks:
            return
        port = int(socks[0].getsockname()[1])
        self.control_url = f"http://127.0.0.1:{port}/rpc"
        data = {
            "url": self.control_url,
            "control_url": self.control_url,
            "token": self.control_token,
            "control_token": self.control_token,
            "device_name": self.config.device_name,
            "pid": os.getpid(),
            "data_dir": self.data_dir,
            "listen_port": self.listen_port,
            "server_url": self.config.server_url,
            "ts": time.time(),
        }
        self._write_endpoint_file(self.endpoint_file, data)
        self._write_endpoint_file(os.path.join(self.data_dir, "control.json"), data)
        logger.info("local control IPC ready for %s on 127.0.0.1:%s", self.config.device_name, port)

    @staticmethod
    def _write_endpoint_file(path: str, data: Dict[str, Any]) -> None:
        tmp = path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def _remove_endpoint_files(self) -> None:
        for name in ("node_endpoint.json", "control.json"):
            fp = os.path.join(self.data_dir, name)
            try:
                if os.path.isfile(fp):
                    with open(fp, "r", encoding="utf-8") as f:
                        cur = json.load(f)
                    if cur.get("token") == self.control_token:
                        os.unlink(fp)
            except Exception:
                pass

    async def _handle_control_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status_code = 200
        status_text = "OK"
        try:
            try:
                raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                return
            if len(raw_head) > 65536:
                return
            header_lines = raw_head.decode("latin-1", errors="replace").split("\r\n")
            headers: Dict[str, str] = {}
            for line in header_lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            try:
                clen = int(headers.get("content-length", "0"))
            except ValueError:
                clen = 0
            if clen < 0 or clen > 32 * 1024 * 1024:
                status_code, status_text = 413, "Payload Too Large"
                body_bytes = json.dumps({"ok": False, "error": "payload too large"}).encode("utf-8")
                writer.write(self._http_response_bytes(status_code, status_text, body_bytes))
                await writer.drain()
                return
            raw_body = await asyncio.wait_for(reader.readexactly(clen), timeout=30) if clen else b"{}"
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                body = {}
            if not isinstance(body, dict) or body.get("token") != self.control_token:
                status_code, status_text = 403, "Forbidden"
                body_bytes = json.dumps({"ok": False, "error": "forbidden"}).encode("utf-8")
                writer.write(self._http_response_bytes(status_code, status_text, body_bytes))
                await writer.drain()
                return

            method = str(body.get("method") or "")
            params = body.get("params") if isinstance(body.get("params"), dict) else {}
            try:
                result = await self._handle_rpc_method(method, params)
                resp_obj = {"ok": True, "result": result}
            except Exception as exc:
                logger.warning("control RPC method %s failed: %s", method, type(exc).__name__)
                resp_obj = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            body_bytes = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
            writer.write(self._http_response_bytes(200, "OK", body_bytes))
            await writer.drain()
        except Exception as exc:
            logger.debug("control client handler ended: %s", type(exc).__name__)
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _http_response_bytes(code: int, text: str, body: bytes) -> bytes:
        head = (
            f"HTTP/1.1 {code} {text}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("latin-1")
        return head + body

    async def _handle_rpc_method(self, method: str, params: Dict[str, Any]) -> Any:
        if method in ("ping", "node_info"):
            tasks = self.list_tasks(limit=500)
            counts: Dict[str, int] = {}
            for t in tasks:
                s = str(t.get("status") or "")
                counts[s] = counts.get(s, 0) + 1
            return {
                "device_name": self.config.device_name,
                "device": self.config.device_name,
                "listen_host": self.config.listen_host,
                "listen_port": self.listen_port,
                "server_url": self.config.server_url,
                "relay_connected": self._relay_online,
                "mode": self.config.mode,
                "executor_mode": self.config.executor_mode,
                "progress_interval_sec": self.config.progress_interval_sec,
                "exec_safe_mode": self.config.exec_safe_mode,
                "allowed_senders": list(self.config.allowed_senders or []),
                "max_hops": self.config.max_hops,
                "data_dir": self.data_dir,
                "active_tasks": sum(1 for t in self._task_jobs.values() if not t.done()),
                "task_status_counts": counts,
                "total_tasks": len(tasks),
            }
        if method == "submit_task":
            target = params.get("target")
            prompt = params.get("prompt")
            files = params.get("files")
            context_task_id = params.get("context_task_id")
            parent_task_id = params.get("parent_task_id")
            root_task_id = params.get("root_task_id")
            origin_device = params.get("origin_device")
            hop_chain = params.get("hop_chain")
            report_to = params.get("report_to")

            # 若指定了正在本节点执行的上下文任务且未显式给 hop_chain，从守护进程权威记录推导链路
            if context_task_id:
                crec = self.store.get_task(str(context_task_id))
                if crec is not None:
                    if parent_task_id is None:
                        parent_task_id = crec["task_id"]
                    if root_task_id is None:
                        root_task_id = crec.get("root_task_id") or crec["task_id"]
                    if origin_device is None:
                        origin_device = crec.get("origin_device")
                    if hop_chain is None:
                        hop_chain = list(crec.get("hop_chain") or []) + [self.config.device_name]
                    if report_to is None:
                        report_to = list(dict.fromkeys([self.config.device_name, crec.get("origin_device") or self.config.device_name]))

            return await self.submit_task(
                target=target, prompt=prompt, files=files,
                wait=bool(params.get("wait", True)),
                wait_timeout=float(params.get("wait_timeout", 60)),
                timeout_sec=int(params.get("timeout_sec", 300)),
                parent_task_id=parent_task_id, metadata=params.get("metadata"),
                root_task_id=root_task_id, origin_device=origin_device,
                hop_chain=hop_chain, report_to=report_to,
                idempotency_key=params.get("idempotency_key"),
            )
        if method == "get_task_status":
            return self.get_task_status(str(params.get("task_id") or ""))
        if method == "result":
            tid = str(params.get("task_id") or "")
            rec = self.get_task_status(tid)
            if rec is None:
                return None
            r = rec.get("result")
            if isinstance(r, dict):
                return r
            return {"task_id": tid, "root_task_id": rec.get("root_task_id"), "status": rec.get("status"),
                    "summary": rec.get("message"), "output": "", "saved_files": [], "error": None}
        if method == "events":
            return self.get_events(str(params.get("task_id") or ""), int(params.get("since_seq") or 0))
        if method == "list_tasks":
            return self.list_tasks(limit=int(params.get("limit") or 200))
        if method == "list_peers":
            return await self.list_peers()
        if method == "cancel_task":
            return await self.cancel_task(str(params.get("task_id") or ""))
        if method == "shutdown":
            loop = asyncio.get_running_loop()
            loop.call_later(0.3, self.request_stop)
            return {"stopping": True, "device_name": self.config.device_name}
        raise ValueError(f"unsupported rpc method {method}")


def msg_target_ok(peer_name: Any) -> bool:
    return isinstance(peer_name, str) and bool(peer_name)
