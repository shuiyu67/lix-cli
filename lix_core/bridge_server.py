"""Lix Bridge —— 给 Operit2 手机端插件用的 WebSocket 通道。

与旧的 Clawli 通道（clawli_server.py / websocket_server.py）并存、互不干扰：
旧通道按「整段回复」返回，且协议是给旧安卓客户端写的；本通道面向 Operit2
的 ToolPkg API 2.0.1，支持流式增量、工具调用事件、文件上传与取消。

协议（所有帧都是 UTF-8 JSON）：

  连接  ws://<pc-ip>:<port>/

  1) 客户端 → {"type":"auth","token":"<token>"}
     服务端 → {"type":"auth_ok","version":"9.4.1","busy":false}
     或     → {"type":"auth_failed","message":"..."} 然后关闭连接

  2) 客户端 → {"id":"r1","type":"message","content":"...","files":[{"filename":"a.txt","data":"<base64>","text":"说明"}]}
     服务端事件（均带同一个 id）：
       {"type":"ack","id":"r1"}
       {"type":"delta","id":"r1","delta":"..."}              # 正文增量（流式）
       {"type":"thinking","id":"r1","delta":"..."}           # 思考增量（可选）
       {"type":"tool","id":"r1","tool":"...","args":"...","status":"calling|success|error","result":"..."}
       {"type":"notice","id":"r1","level":"warn","message":"..."}
       {"type":"done","id":"r1","content":"完整回答"}
       {"type":"error","id":"r1","message":"..."}

  3) {"type":"cancel","id":"r1"}   → 取消本连接指定的消息（兼容省略 id）
     服务端 → {"type":"done","id":"r1","cancelled":true,"content":""}
  4) {"type":"status"}             → {"type":"status_result","busy":...,"clients":...,"version":"..."}
  5) {"type":"ping"}               → {"type":"pong"}

设计要点：
- 鉴权用 token（不是明文密码），token 由 /remote bridge 命令设置，至少 8 个字符；
- 同一时刻只处理一条消息（PC 端只有一个对话历史），忙时直接回 error 不排队；
- 生成在独立线程跑，事件用 run_coroutine_threadsafe 发回事件循环，不阻塞收帧。
"""

import asyncio
import base64
import json
import os
import threading
import time
import uuid

from .constants import VERSION

try:
    from websockets.asyncio.server import serve as _ws_serve
except ImportError:  # 旧版 websockets（<13）
    from websockets.server import serve as _ws_serve

DEFAULT_PORT = 9080
MIN_TOKEN_LEN = 8
MAX_FRAME_BYTES = 64 * 1024 * 1024  # 单帧上限（文件上传 base64 后体积会膨胀）
MAX_INLINE_FILE_BYTES = 64 * 1024   # 文本文件内联进 prompt 的上限
FILES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "clawli_files")


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _save_upload(filename: str, data_b64: str) -> dict:
    """把手机上传的 base64 文件落盘到 clawli_files/，返回 {path, filename, size, category}。

    文件名做消毒并加时间戳前缀，避免路径穿越与重名覆盖。
    """
    raw = base64.b64decode(data_b64 or "")
    base = os.path.basename(filename or "file")
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in base) or "file"
    if safe.startswith("."):
        safe = "file_" + safe
    unique = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}_{safe}"
    os.makedirs(FILES_DIR, exist_ok=True)
    path = os.path.join(FILES_DIR, unique)
    with open(path, "wb") as f:
        f.write(raw)
    ext = safe.lower().rsplit(".", 1)[-1] if "." in safe else ""
    image_ext = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "svg"}
    category = "image" if ext in image_ext else "file"
    return {"path": path, "filename": unique, "original_name": base,
            "size": len(raw), "category": category}


class BridgeServer:
    """Lix Bridge WebSocket 服务端（线程 + 独立事件循环）。"""

    def __init__(self, cli_instance=None, port=None):
        self.cli = cli_instance
        self.port = int(port or DEFAULT_PORT)
        self.token = ""
        self.running = False
        self.clients = set()
        self.loop = None
        self.thread = None
        self._stop_future = None
        self._ready = threading.Event()
        self._run_lock = threading.Lock()

    # ── 生命周期 ──

    def set_cli(self, cli_instance):
        self.cli = cli_instance

    def start(self, token: str = None, port: int = None) -> bool:
        if token is not None:
            self.token = str(token)
        if port is not None:
            self.port = int(port)
        if not self.token or len(self.token) < MIN_TOKEN_LEN:
            print(f"错误: bridge token 至少 {MIN_TOKEN_LEN} 个字符")
            return False
        if self.running:
            print("Lix Bridge 已在运行")
            return True

        self.running = True
        self._ready.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        # 等事件循环就绪（最多 2 秒），保证返回后端口已在监听
        self._ready.wait(timeout=2.0)
        return self.running

    def _run(self):
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)

        async def _main():
            async with _ws_serve(
                self._handler, "0.0.0.0", self.port,
                ping_interval=30, ping_timeout=15,
                max_size=MAX_FRAME_BYTES,
            ):
                self._stop_future = loop.create_future()
                self._ready.set()
                try:
                    await self._stop_future
                except asyncio.CancelledError:
                    pass

        try:
            loop.run_until_complete(_main())
        except Exception as e:
            print(f"[Lix Bridge] 服务异常: {e}")
            self.running = False
        finally:
            self._ready.set()
            try:
                loop.close()
            except Exception:
                pass

    def stop(self):
        if not self.running:
            return
        self.running = False
        loop, fut = self.loop, self._stop_future
        if loop is not None and fut is not None and not loop.is_closed():
            def _stop():
                if not fut.done():
                    fut.set_result(None)
            try:
                loop.call_soon_threadsafe(_stop)
            except Exception:
                pass
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None

    def get_status(self) -> dict:
        return {
            "running": self.running,
            "mode": "bridge",
            "port": self.port,
            "clients": len(self.clients),
            "busy": self._run_lock.locked(),
        }

    # ── 发送 ──

    async def _send(self, ws, obj):
        try:
            await ws.send(_json(obj))
        except Exception:
            pass

    def _emit_from_worker(self, ws, loop, obj):
        """cli 线程调用：把事件调度回事件循环发送，不等结果。"""
        try:
            fut = asyncio.run_coroutine_threadsafe(self._send(ws, obj), loop)
            # 不阻塞 cli 线程；异常吞掉（客户端断开时正常现象）
            fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        except Exception:
            pass

    # ── 连接处理 ──

    async def _handler(self, websocket):
        try:
            raw = await asyncio.wait_for(websocket.recv(), timeout=10)
            data = json.loads(raw)
        except Exception:
            return
        if (not isinstance(data, dict) or data.get("type") != "auth"
                or str(data.get("token", "")) != self.token):
            await self._send(websocket, {"type": "auth_failed", "message": "token 错误"})
            try:
                await websocket.close()
            except Exception:
                pass
            return

        await self._send(websocket, {
            "type": "auth_ok", "version": VERSION,
            "busy": self._run_lock.locked(),
        })
        self.clients.add(websocket)
        # 每条连接只持有自己最后一次被接受的请求。忙拒绝不能覆盖它。
        current_id = cancel = None
        try:
            async for raw in websocket:
                try:
                    msg = json.loads(raw)
                except Exception:
                    await self._send(websocket, {"type": "error", "message": "JSON 格式错误"})
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type", "")
                if mtype == "ping":
                    await self._send(websocket, {"type": "pong"})
                elif mtype == "status":
                    await self._send(websocket, {
                        "type": "status_result",
                        "busy": self._run_lock.locked(),
                        "clients": len(self.clients),
                        "version": VERSION,
                    })
                elif mtype == "cancel":
                    if cancel is not None and ("id" not in msg or str(msg["id"]) == current_id):
                        cancel.set()
                elif mtype == "message":
                    req_id = str(msg.get("id") or uuid.uuid4().hex)
                    if not self._run_lock.acquire(blocking=False):
                        await self._send(websocket, {
                            "type": "error", "id": req_id,
                            "message": "PC 端正在处理上一条消息，请等它完成或先取消",
                        })
                        continue
                    # 先登记再调度，确保连续收到的 message、cancel 按收帧顺序处理。
                    current_id, cancel = req_id, threading.Event()
                    asyncio.create_task(self._handle_message(websocket, msg, req_id, cancel))
        except Exception:
            pass
        finally:
            self.clients.discard(websocket)

    async def _handle_message(self, websocket, data, req_id, cancel):
        loop = asyncio.get_running_loop()
        terminal = None
        try:
            await self._send(websocket, {"type": "ack", "id": req_id})

            def emit(evt: dict):
                if cancel.is_set():
                    return
                payload = dict(evt)
                payload["id"] = req_id
                self._emit_from_worker(websocket, loop, payload)

            # _run_turn 只返回终止帧（done / error），由这里在释放忙锁之后再发，
            # 避免客户端收到 done 立刻发下一条却遇到「正在处理上一条消息」
            terminal = await loop.run_in_executor(None, self._run_turn, data, emit, cancel)
            if cancel.is_set():
                # 取消时 CLI 可能没有写入新的 assistant，不能把上一轮内容当作回答。
                terminal = {"type": "done", "cancelled": True, "content": ""}
        finally:
            self._run_lock.release()
        if isinstance(terminal, dict):
            payload = dict(terminal)
            payload["id"] = req_id
            await self._send(websocket, payload)

    # ── 一轮对话（worker 线程） ──

    def _run_turn(self, data, emit, cancel):
        """返回终止帧（done / error）。取消时由调用方统一构造 done。"""
        cli = self.cli
        if cli is None:
            return {"type": "error", "message": "PC 端 Lix CLI 未初始化"}
        engine = getattr(cli, "current_engine", None)
        if engine is None:
            return {"type": "error", "message": "PC 端没有可用模型，请先在 Lix CLI 里 /model add"}

        content = str(data.get("content") or "").strip()
        files = data.get("files") or []
        saved = []
        for item in files:
            if cancel.is_set():
                return
            if not isinstance(item, dict):
                continue
            try:
                saved.append(_save_upload(item.get("filename", "file"),
                                          item.get("data", "")))
            except Exception as e:
                emit({"type": "notice", "level": "warn",
                      "message": f"文件 {item.get('filename', '?')} 保存失败: {e}"})

        text = self._compose_input(content, saved)
        if cancel.is_set():
            return
        if not text:
            return {"type": "error", "message": "消息内容为空"}

        prev_delta = getattr(engine, "stream_callback", None)
        prev_think = getattr(engine, "thinking_delta_callback", None)
        prev_tool = getattr(cli, "tool_event_callback", None)
        prev_cancel = getattr(cli, "_tui_cancel", None)
        cli._tui_cancel = cancel

        def on_delta(chunk):
            if chunk is None:
                return
            emit({"type": "delta", "delta": str(chunk)})

        def on_think(chunk):
            if chunk:
                emit({"type": "thinking", "delta": str(chunk)})

        def on_tool(evt):
            emit({"type": "tool",
                  "tool": evt.get("tool", ""),
                  "args": evt.get("args", ""),
                  "status": evt.get("status", ""),
                  "result": evt.get("result", "")})

        engine.stream_callback = on_delta
        engine.thinking_delta_callback = on_think
        cli.tool_event_callback = on_tool
        try:
            cli.process_conversation(text)
            try:
                notice = engine.consume_truncation_notice()
            except Exception:
                notice = None
            if cancel.is_set():
                return
            if notice:
                emit({"type": "notice", "level": "warn", "message": notice})
            return {"type": "done", "content": self._last_assistant_text(cli)}
        except Exception as e:
            return {"type": "error", "message": f"处理消息时出错: {e}"}
        finally:
            engine.stream_callback = prev_delta
            engine.thinking_delta_callback = prev_think
            cli.tool_event_callback = prev_tool
            cli._tui_cancel = prev_cancel

    # ── 辅助 ──

    @staticmethod
    def _compose_input(content: str, saved: list) -> str:
        parts = []
        if content:
            parts.append(content)
        for s in saved:
            path = s["path"]
            if s["category"] == "image":
                parts.append(f"[图片已保存到 PC: {path}]")
                continue
            if s["size"] <= MAX_INLINE_FILE_BYTES:
                try:
                    with open(path, "rb") as f:
                        raw = f.read()
                    if b"\x00" not in raw:
                        body = raw.decode("utf-8")
                        parts.append(f"[文件 {s['original_name']} 已保存到 PC: {path}]\n"
                                     f"```\n{body}\n```")
                        continue
                except (UnicodeDecodeError, OSError):
                    pass
            parts.append(f"[文件 {s['original_name']} 已保存到 PC: {path}，"
                         f"{s['size']} 字节，二进制未内联]")
        if not parts:
            return ""
        parts.append("[此消息由 Operit2 手机端通过 Lix Bridge 发送]")
        return "\n\n".join(parts)

    @staticmethod
    def _last_assistant_text(cli) -> str:
        hist = getattr(cli, "shared_conversation_history", None) or []
        for msg in reversed(hist):
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                content = msg.get("content")
                if content:
                    return str(content)
        return ""


# ── 全局接口（与 websocket_server 的 start_local_server/stop_all/get_status 对称） ──

_bridge_server = None


def start_bridge_server(cli_instance, token: str = None, port: int = None) -> bool:
    global _bridge_server
    if _bridge_server is None:
        _bridge_server = BridgeServer(cli_instance, port)
    else:
        _bridge_server.set_cli(cli_instance)
    return _bridge_server.start(token, port)


def stop_bridge_server():
    global _bridge_server
    if _bridge_server is not None:
        _bridge_server.stop()


def get_bridge_status() -> dict:
    if _bridge_server is None:
        return {"running": False}
    return _bridge_server.get_status()


def get_bridge_server():
    return _bridge_server
