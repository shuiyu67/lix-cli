"""Lix Link（多端互联）Lix CLI 插件与 `/link` 斜杠命令。

- 工具名 ``lix_link``，类名 ``Liugin``（继承 ``LiuginSkill``），通过 ``plugins_config.py``
  的 ``ENABLE_LIX_LINK = True`` 由 ``unified_tool_manager`` 自动加载。
- 支持操作：``send / status / result / events / peers / list_tasks / cancel / start_node / stop_node``。
- 多跳委派：在节点守护进程拉起的子进程内调用时（存在 ``LIX_LINK_TASK_ID`` / ``LIX_LINK_CONTEXT_FILE``），
  自动从上下文与 env 恢复 ``parent_task_id = LIX_LINK_TASK_ID``、``root_task_id``、``origin_device``、
  ``hop_chain = LIX_LINK_HOP_CHAIN``（已含本机名）、``report_to = 去重([本机名, origin_device])``，
  并优先通过守护进程写入的本地回环 IPC（``control_url`` + ``control_token``）让已认证的守护进程代发，
  避免子进程冒用同名设备重连中继造成 4409 冲突或端口占用。前台普通会话若无守护进程则使用内存内独立 LinkNode。
"""

from __future__ import annotations

import asyncio
import glob
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from skills.base import LiuginSkill, SkillResult  # noqa: E402

from lix_link.config import LixLinkConfig, is_valid_device_name  # noqa: E402
from lix_link.store import Store  # noqa: E402

# urllib 显式禁用系统代理，防止本机代理劫持 127.0.0.1 控制端点
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_OPERATIONS = [
    "send", "status", "result", "events", "peers", "list_tasks",
    "cancel", "start_node", "stop_node",
]
_READ_OPS = {"status", "result", "events", "peers", "list_tasks"}


class _LoopRunner:
    """插件进程级共享 asyncio 后台循环（支持跨多次 execute 保持长连接与内存内节点）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            ready = threading.Event()
            holder: Dict[str, Any] = {}

            def _run() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                holder["loop"] = loop
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    pending = asyncio.all_tasks(loop)
                    for t in pending:
                        t.cancel()
                    try:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    except Exception:
                        pass
                    loop.close()

            t = threading.Thread(target=_run, name="lix-link-plugin-loop", daemon=True)
            t.start()
            ready.wait(timeout=5.0)
            self._loop = holder["loop"]
            self._thread = t
            return self._loop

    def run(self, coro: Any, timeout: Optional[float] = None) -> Any:
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        return fut.result(timeout=timeout)


_RUNNER = _LoopRunner()
_STANDALONE_LOCK = threading.Lock()
_STANDALONE_NODE: Dict[str, Any] = {"node": None}
_ENDPOINT_CACHE: Dict[str, Any] = {"url": None, "token": None, "ts": 0.0}


def _read_json_file(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _load_context_file() -> Dict[str, Any]:
    ctx_path = os.environ.get("LIX_LINK_CONTEXT_FILE")
    if ctx_path and os.path.isfile(ctx_path):
        return _read_json_file(ctx_path) or {}
    return {}


def _is_child_process() -> bool:
    """是否运行在 Lix Link 任务子进程（受远端 prompt 驱动）中。"""
    if os.environ.get("LIX_LINK_TASK_ID") or os.environ.get("LIX_LINK_CONTEXT_FILE"):
        return True
    try:
        ctx = _load_context_file()
        return bool(isinstance(ctx, dict) and ctx.get("task_id"))
    except Exception:
        return False


def _ipc_unavailable_result() -> "SkillResult":
    return SkillResult(
        success=False,
        error="NODE_IPC_UNAVAILABLE: 守护进程本地控制端点不可达",
        error_code=300,
        data={"ok": False, "code": "NODE_IPC_UNAVAILABLE",
              "message": "守护进程本地控制端点不可达（子进程禁止自建节点连接）"},
    )


def _extract_endpoint(data: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    if not isinstance(data, dict):
        return None
    url = data.get("control_url") or data.get("url")
    token = data.get("control_token") or data.get("token")
    if isinstance(url, str) and url and isinstance(token, str) and token:
        return url, token
    return None


def _endpoint_candidates() -> List[Tuple[str, str]]:
    candidates: List[Tuple[str, str]] = []
    ctx = _load_context_file()
    ep = _extract_endpoint(ctx)
    if ep:
        candidates.append(ep)
    for key in ("control_file", "node_endpoint_file"):
        p = ctx.get(key) if isinstance(ctx.get(key), str) else None
        if p:
            ep2 = _extract_endpoint(_read_json_file(p))
            if ep2:
                candidates.append(ep2)

    ctrl_file = os.environ.get("LIX_LINK_CONTROL_FILE")
    if ctrl_file:
        ep3 = _extract_endpoint(_read_json_file(ctrl_file))
        if ep3:
            candidates.append(ep3)

    env_url = os.environ.get("LIX_LINK_CONTROL_URL")
    env_tok = os.environ.get("LIX_LINK_CONTROL_TOKEN")
    if env_url and env_tok:
        candidates.append((env_url, env_tok))

    now = time.time()
    if _ENDPOINT_CACHE["url"] and _ENDPOINT_CACHE["token"] and now - float(_ENDPOINT_CACHE["ts"] or 0) < 15:
        candidates.insert(0, (str(_ENDPOINT_CACHE["url"]), str(_ENDPOINT_CACHE["token"])))

    data_dir_env = os.environ.get("LIX_LINK_DATA_DIR") or (ctx.get("data_dir") if isinstance(ctx.get("data_dir"), str) else None)
    if data_dir_env:
        for name in ("node_endpoint.json", "control.json"):
            e = _extract_endpoint(_read_json_file(os.path.join(data_dir_env, name)))
            if e:
                candidates.append(e)

    base_dir = Path.home() / ".lix" / "lix_link"
    dev_name = os.environ.get("LIX_LINK_DEVICE_NAME") or ctx.get("device_name")
    if dev_name:
        for name in ("node_endpoint.json", "control.json"):
            e = _extract_endpoint(_read_json_file(str(base_dir / str(dev_name) / name)))
            if e:
                candidates.append(e)
    if base_dir.is_dir():
        eps = sorted(base_dir.glob("*/node_endpoint.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        for p in eps[:8]:
            e = _extract_endpoint(_read_json_file(str(p)))
            if e:
                candidates.append(e)

    out: List[Tuple[str, str]] = []
    seen: set = set()
    for u, t in candidates:
        if (u, t) not in seen:
            seen.add((u, t))
            out.append((u, t))
    return out


def _post_rpc(url: str, token: str, method: str, params: Optional[Dict[str, Any]] = None,
              timeout: float = 10.0) -> Dict[str, Any]:
    payload = {"method": method, "params": params or {}, "token": token}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read()
    data = json.loads(raw.decode("utf-8"))
    return data if isinstance(data, dict) else {"ok": False, "error": "invalid rpc response"}


def _rpc_call(method: str, params: Optional[Dict[str, Any]] = None,
              timeout: float = 10.0) -> Tuple[bool, Any]:
    """尝试守护进程 IPC；返回 (reached, result_or_error)。缓存可用端点。"""
    candidates = _endpoint_candidates()
    last_err: Any = None
    for url, token in candidates[:8]:
        try:
            resp = _post_rpc(url, token, method, params, timeout=timeout)
            if resp.get("ok"):
                _ENDPOINT_CACHE.update({"url": url, "token": token, "ts": time.time()})
                return True, resp.get("result")
            last_err = resp.get("error") or "rpc failed"
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            last_err = type(exc).__name__
            continue
    return False, last_err


def _load_base_config() -> LixLinkConfig:
    if os.environ.get("LIX_LINK_CONFIG"):
        return LixLinkConfig.from_env()
    default_cfg = Path.home() / ".lix" / "lix_link" / "config.json"
    if default_cfg.is_file():
        data = _read_json_file(str(default_cfg)) or {}
        try:
            cfg = LixLinkConfig.from_dict(data)
            # 环境变量里显式设置的 key/server 覆盖文件值
            env_cfg = LixLinkConfig.from_env()
            if os.environ.get("LIX_LINK_KEY"):
                cfg.key = env_cfg.key
            if os.environ.get("LIX_LINK_SERVER_URL") or os.environ.get("LIX_LINK_SERVER"):
                cfg.server_url = env_cfg.server_url
            if os.environ.get("LIX_LINK_DEVICE_NAME"):
                cfg.device_name = env_cfg.device_name
            if os.environ.get("LIX_LINK_PEERS_JSON"):
                cfg.peers = env_cfg.peers
            return cfg
        except Exception:
            pass
    return LixLinkConfig.from_env()


async def _ensure_standalone_node(config_overrides: Optional[Dict[str, Any]] = None) -> Any:
    from lix_link.node import LinkNode

    with _STANDALONE_LOCK:
        node = _STANDALONE_NODE.get("node")
        if node is not None and getattr(node, "_started", False):
            return node

    cfg = _load_base_config()
    if isinstance(config_overrides, dict):
        for k in ("device_name", "key", "server_url", "mode", "network"):
            if config_overrides.get(k) is not None:
                setattr(cfg, k, config_overrides[k])
        if isinstance(config_overrides.get("peers"), dict) and config_overrides["peers"]:
            cfg.peers = config_overrides["peers"]
    # 内嵌独立节点仅作收发：监听随机空闲端口避免多会话冲突，不写控制端点文件
    cfg.listen_port = 0
    cfg.enable_control = False
    node = LinkNode(cfg)
    await node.start()
    with _STANDALONE_LOCK:
        _STANDALONE_NODE["node"] = node
    return node


def _candidate_data_dirs() -> List[str]:
    dirs: List[str] = []
    ctx = _load_context_file()
    for val in (
        os.environ.get("LIX_LINK_DATA_DIR"),
        ctx.get("data_dir") if isinstance(ctx.get("data_dir"), str) else None,
    ):
        if val:
            dirs.append(os.path.abspath(val))
    node = _STANDALONE_NODE.get("node")
    if node is not None:
        dirs.append(str(node.data_dir))
    dev_name = os.environ.get("LIX_LINK_DEVICE_NAME") or ctx.get("device_name")
    base = Path.home() / ".lix" / "lix_link"
    if dev_name:
        dirs.append(str(base / str(dev_name)))
    if base.is_dir():
        for sub in sorted(base.iterdir()):
            if sub.is_dir() and (sub / "lix_link.db").is_file():
                dirs.append(str(sub))
    out: List[str] = []
    seen: set = set()
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _local_query_task(task_id: str) -> Optional[Dict[str, Any]]:
    for d in _candidate_data_dirs():
        db = os.path.join(d, "lix_link.db")
        if not os.path.isfile(db):
            continue
        st = Store(db)
        try:
            rec = st.get_task(task_id, with_events=True)
            if rec is not None:
                r = rec.get("result")
                if isinstance(r, dict):
                    rec["saved_files"] = r.get("saved_files", [])
                    rec["summary"] = r.get("summary")
                    rec["output"] = r.get("output")
                    rec["error"] = r.get("error")
                return rec
        finally:
            st.close()
    return None


def _local_query_tasks(limit: int = 50) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for d in _candidate_data_dirs():
        db = os.path.join(d, "lix_link.db")
        if not os.path.isfile(db):
            continue
        st = Store(db)
        try:
            for rec in st.list_tasks(limit=limit):
                tid = rec.get("task_id")
                if tid not in seen:
                    seen.add(tid)
                    out.append(rec)
        finally:
            st.close()
    out.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
    return out[:limit]


def _format_send_result(res: Dict[str, Any], wait: bool) -> SkillResult:
    res = res if isinstance(res, dict) else {"status": "UNKNOWN", "summary": str(res)}
    status = str(res.get("status") or "UNKNOWN").upper()
    tid = str(res.get("task_id") or "")
    code = res.get("code") or res.get("error")
    saved_files = res.get("saved_files") if isinstance(res.get("saved_files"), list) else []
    summary = str(res.get("summary") or res.get("message") or "")
    output = str(res.get("output") or "")

    lines = [f"任务状态: {status}  task_id: {tid}"]
    if res.get("root_task_id"):
        lines.append(f"root_task_id: {res['root_task_id']}")
    if summary:
        lines.append(f"摘要: {summary[:1200]}")
    if output and output[:1200] not in summary:
        lines.append(f"输出:\n{output[:5000]}")
    if saved_files:
        lines.append("回传文件（已保存到本机）:")
        for p in saved_files[:10]:
            lines.append(f"  - {p}")
    elif res.get("files"):
        names = [m.get("name") for m in res["files"] if isinstance(m, dict)]
        if names:
            lines.append(f"回传文件名（未落盘路径）: {names}")

    data = dict(res)
    data.setdefault("ok", status == "SUCCEEDED" if wait else status in ("ACCEPTED", "QUEUED"))
    message = "\n".join(lines)

    if wait:
        ok = status == "SUCCEEDED"
    else:
        ok = status in ("ACCEPTED", "QUEUED", "CREATED", "SUBMITTED")

    if ok:
        return SkillResult(success=True, message=message, data=data, metadata={"task_id": tid, "status": status})

    code_str = str(code) if code else status
    if code_str == "TIMEOUT_WAITING_ACK":
        message = "\n".join(lines) + "\n提示：本地等待超时但远端任务可能仍在运行，请用 operation=status/result 查询该 task_id，不要盲目重发。"
    err_code = 300
    if code_str in ("INVALID_MESSAGE", "INVALID_FILENAME", "INVALID_PARAMS"):
        err_code = 100
    elif code_str in ("TARGET_OFFLINE", "FILE_TOO_LARGE", "FILE_HASH_MISMATCH"):
        err_code = 200
    err_text = f"{code_str}: {summary or message[:300]} (task_id={tid})"
    return SkillResult(success=False, message=message, error=err_text, error_code=err_code, data=data,
                       metadata={"task_id": tid, "status": status})


def _concise_lines(lines: List[str], max_lines: int = 5, max_chars: int = 470) -> str:
    """把 `/link` 返回值压到 TUI `[:500]` 与经典 CLI 5 行截断内安全可读。"""
    clean: List[str] = []
    for ln in lines[:max_lines]:
        s = " ".join(str(ln or "").split()) if "\n" not in str(ln) else " ".join(str(ln).split())
        clean.append(s[:170])
    out: List[str] = []
    used = 0
    for s in clean:
        add = len(s) + (1 if out else 0)
        if used + add > max_chars:
            break
        out.append(s)
        used += add
    if not out:
        out = ["Lix Link 已执行"]
    return "\n".join(out)[:max_chars]


class Liugin(LiuginSkill):
    """多端互联（Lix Link）插件。"""

    def __init__(self):
        super().__init__()
        self.name = "lix_link"
        self.description = (
            "多端互联（Lix Link）：向其它已授权电脑/设备节点派发任务、附件并获取执行结果与回传文件，"
            "或查询任务状态/进度事件/在线节点、取消任务、启停本地节点守护进程。"
        )
        self.tags = ["link", "lix-link", "remote", "multi-device", "delegation"]
        self.usage = (
            "lix_link operation=send target=<设备名> prompt=<任务> [files=[路径...]] [wait=true]\n"
            "/link send <目标设备> <提示词> [--file 路径]\n"
            "/link status|peers|tasks|result <task_id>|cancel <task_id>|config|start|stop"
        )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": _OPERATIONS,
                    "description": "操作类型：send 派发任务；status 查任务状态；result 查结果；events 查进度事件；peers 查在线/已知设备；list_tasks 列任务；cancel 取消；start_node 启动本地守护进程；stop_node 停止本地守护进程。",
                },
                "target": {
                    "type": "string",
                    "description": "目标设备名（send 时必填，如 B、pc-shanghai-01）",
                },
                "prompt": {
                    "type": "string",
                    "description": "任务提示词（send 时必填）",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "随任务发送的本地文件绝对路径列表（可选）",
                },
                "return_files": {
                    "type": "string",
                    "description": "可选说明：希望远端回传的产物文件或目录位置（会提示给执行端参考）",
                },
                "wait": {
                    "type": "boolean",
                    "default": True,
                    "description": "send 是否同步等待最终结果（默认 true）；false 立即返回 task_id",
                },
                "wait_timeout": {
                    "type": "number",
                    "default": 300,
                    "description": "本地等待结果超时秒数（默认 300）",
                },
                "timeout_sec": {
                    "type": "integer",
                    "default": 1800,
                    "description": "远端任务执行超时秒数（默认 1800）",
                },
                "task_id": {
                    "type": "string",
                    "description": "任务 ID（status/result/events/cancel 操作必填）",
                },
            },
            "required": ["operation"],
        }

    def set_cli(self, cli):
        self.cli = cli
        if cli is not None and hasattr(cli, "register_liugin_command"):
            cli.register_liugin_command("link", self.command_handler)

    def cleanup(self) -> None:
        """供 unified_tool_manager.shutdown 调用：关闭本进程内嵌的独立节点。"""
        node = _STANDALONE_NODE.get("node")
        if node is not None:
            try:
                _RUNNER.run(node.stop(), timeout=8)
            except Exception:
                pass
            with _STANDALONE_LOCK:
                if _STANDALONE_NODE.get("node") is node:
                    _STANDALONE_NODE["node"] = None

    # ────────────────────────── 参数与上下文辅助 ──────────────────────────

    def _chain_context_kwargs(self, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        """子进程内执行时从 env/context 恢复多跳链字段。"""
        ctx = _load_context_file()
        task_env = os.environ.get("LIX_LINK_TASK_ID") or ctx.get("task_id")
        if not task_env:
            return {}
        origin = os.environ.get("LIX_LINK_ORIGIN_DEVICE") or ctx.get("origin_device")
        root_id = os.environ.get("LIX_LINK_ROOT_TASK_ID") or ctx.get("root_task_id")
        hop_raw = os.environ.get("LIX_LINK_HOP_CHAIN")
        hop_chain: Optional[List[str]] = None
        if hop_raw:
            try:
                parsed = json.loads(hop_raw)
                if isinstance(parsed, list):
                    hop_chain = [str(x) for x in parsed]
            except ValueError:
                hop_chain = None
        if hop_chain is None and isinstance(ctx.get("hop_chain"), list):
            hop_chain = [str(x) for x in ctx["hop_chain"]]
        device_name = os.environ.get("LIX_LINK_DEVICE_NAME") or ctx.get("device_name")
        out: Dict[str, Any] = {
            "context_task_id": str(task_env),
            "parent_task_id": str(task_env),
        }
        if root_id:
            out["root_task_id"] = str(root_id)
        if origin:
            out["origin_device"] = str(origin)
        if hop_chain:
            out["hop_chain"] = hop_chain
        if device_name and origin:
            out["report_to"] = list(dict.fromkeys([str(device_name), str(origin)]))
        return out

    # ────────────────────────── 工具入口 ──────────────────────────

    def execute(self, **kwargs) -> SkillResult:
        try:
            return self._execute_inner(**kwargs)
        except Exception as exc:
            # 绝不把未捕获异常栈直接抛给模型（异常归一化为结构化错误）
            return SkillResult(
                success=False,
                error=f"INTERNAL_ERROR: {type(exc).__name__}: {str(exc)[:200]}",
                error_code=300,
                data={"ok": False, "code": "INTERNAL_ERROR", "message": str(exc)[:300], "retryable": False},
            )

    def _execute_inner(self, **kwargs) -> SkillResult:
        op = str(kwargs.get("operation") or "").strip().lower()
        op = {"tasks": "list_tasks", "peer": "peers", "start": "start_node", "stop": "stop_node"}.get(op, op)
        if not op:
            return SkillResult(success=False, error="缺少参数: operation", error_code=100,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "缺少 operation"})
        if op not in _OPERATIONS:
            return SkillResult(
                success=False, error=f"未知操作 '{op}'。支持: {', '.join(_OPERATIONS)}", error_code=100,
                data={"ok": False, "code": "INVALID_MESSAGE", "message": f"unsupported operation {op}"},
            )

        if op == "send":
            return self._op_send(kwargs)
        if op in ("status", "result", "events"):
            return self._op_query(op, kwargs)
        if op == "list_tasks":
            return self._op_list_tasks(kwargs)
        if op == "peers":
            return self._op_peers(kwargs)
        if op == "cancel":
            return self._op_cancel(kwargs)
        if op == "start_node":
            return self._op_start_node(kwargs)
        if op == "stop_node":
            return self._op_stop_node(kwargs)
        return SkillResult(success=False, error=f"不支持的操作 {op}", error_code=100)

    def _op_send(self, kwargs: Dict[str, Any]) -> SkillResult:
        target = str(kwargs.get("target") or "").strip()
        prompt = kwargs.get("prompt")
        if not target or not is_valid_device_name(target):
            return SkillResult(success=False, error="INVALID_MESSAGE: send 需要合法 target 设备名", error_code=100,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "invalid or missing target"})
        if not isinstance(prompt, str) or not prompt.strip():
            return SkillResult(success=False, error="INVALID_MESSAGE: send 需要非空 prompt", error_code=100,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "missing prompt"})
        files = kwargs.get("files")
        if files is not None and not (isinstance(files, (list, tuple)) and all(isinstance(x, str) for x in files)):
            return SkillResult(success=False, error="INVALID_MESSAGE: files 必须是本地路径字符串数组", error_code=100,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "files must be array of strings"})
        files_list = list(files) if files else None
        wait = kwargs.get("wait", True)
        if isinstance(wait, str):
            wait = wait.strip().lower() not in ("0", "false", "no", "off")
        wait = bool(wait)
        try:
            timeout_sec = int(kwargs.get("timeout_sec") or 1800)
        except (TypeError, ValueError):
            timeout_sec = 1800
        try:
            wait_timeout = float(kwargs.get("wait_timeout") or 300)
        except (TypeError, ValueError):
            wait_timeout = 300.0

        # 如果用户填了 return_files 说明且 prompt 未包含，追加为执行提示（不改变链路字段）
        rf_hint = kwargs.get("return_files")
        eff_prompt = prompt
        if isinstance(rf_hint, str) and rf_hint.strip():
            eff_prompt = f"{prompt}\n\n[期望回传产物说明] {rf_hint.strip()}"
        elif isinstance(rf_hint, list) and rf_hint:
            eff_prompt = f"{prompt}\n\n[期望回传产物] {', '.join(str(x) for x in rf_hint)}"

        ctx_fields = self._chain_context_kwargs(kwargs)
        rpc_params: Dict[str, Any] = {
            "target": target, "prompt": eff_prompt, "files": files_list,
            "wait": wait, "wait_timeout": wait_timeout, "timeout_sec": timeout_sec,
        }
        rpc_params.update(ctx_fields)
        # 避免给 RPC 传 None 键导致守护进程误判显式传参：剔除 None 值
        rpc_params = {k: v for k, v in rpc_params.items() if v is not None}

        reached, result = _rpc_call("submit_task", rpc_params, timeout=wait_timeout + 30.0)
        if reached:
            if isinstance(result, dict):
                return _format_send_result(result, wait)
            return SkillResult(success=False, error=f"INTERNAL_ERROR: 守护进程返回异常结果 {str(result)[:200]}",
                               error_code=300, data={"ok": False, "code": "INTERNAL_ERROR"})

        # 守护进程未在跑：子进程场景（受远端 prompt 驱动）禁止自建节点（防同名 4409 / 密钥滥用），
        # 只有用户前台会话/CLI 才允许内存内 LinkNode 兜底。
        if _is_child_process():
            return _ipc_unavailable_result()

        async def _standalone_send():
            node = await _ensure_standalone_node()
            return await node.submit_task(
                target=target, prompt=eff_prompt, files=files_list, wait=wait,
                wait_timeout=wait_timeout, timeout_sec=timeout_sec,
            )

        try:
            res = _RUNNER.run(_standalone_send(), timeout=wait_timeout + 45.0)
            return _format_send_result(res, wait)
        except TimeoutError:
            res = {"status": "TIMEOUT_WAITING_ACK", "code": "TIMEOUT_WAITING_ACK", "error": "TIMEOUT_WAITING_ACK",
                   "task_id": "", "summary": "插件等待超时"}
            return _format_send_result(res, wait)
        except Exception as exc:
            return SkillResult(success=False, error=f"TARGET_OFFLINE: 无法发送任务到 {target} ({type(exc).__name__}: {exc})",
                               error_code=200,
                               data={"ok": False, "code": "TARGET_OFFLINE", "message": str(exc)[:300], "retryable": True})

    def _op_query(self, op: str, kwargs: Dict[str, Any]) -> SkillResult:
        tid = str(kwargs.get("task_id") or "").strip()
        if not tid:
            return SkillResult(success=False, error="缺少参数: task_id", error_code=100,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "task_id required"})
        method = {"status": "get_task_status", "result": "result", "events": "events"}[op]
        reached, result = _rpc_call(method, {"task_id": tid}, timeout=8.0)
        if not reached:
            rec = _local_query_task(tid)
            if op == "events":
                result = rec.get("events", []) if rec else []
            elif op == "result":
                result = (rec.get("result") if rec else None) or (
                    {"task_id": tid, "status": rec.get("status"), "summary": rec.get("message"), "output": ""} if rec else None
                )
            else:
                result = rec

        if op == "events":
            evs = result if isinstance(result, list) else []
            lines = [f"task_id={tid} 共 {len(evs)} 条事件（seq 升序）"]
            for e in evs[-15:]:
                if isinstance(e, dict):
                    lines.append(f"seq={e.get('seq')} {e.get('status')} progress={e.get('progress')} {str(e.get('message') or '')[:120]}")
            return SkillResult(success=True, message="\n".join(lines), data={"task_id": tid, "events": evs})

        if result is None:
            return SkillResult(success=False, error=f"未找到任务 {tid}（本机库与守护进程均无记录）", error_code=200,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "task not found", "task_id": tid})
        if isinstance(result, dict):
            st = result.get("status")
            summary = result.get("summary") or result.get("message") or ""
            msg = f"task_id={tid} status={st} progress={result.get('progress', '-')}"
            if summary:
                msg += f"\n摘要: {str(summary)[:800]}"
            sf = result.get("saved_files")
            if isinstance(sf, list) and sf:
                msg += "\n回传文件:\n" + "\n".join(f"  - {p}" for p in sf[:8])
            out_text = result.get("output")
            if out_text and op == "result":
                msg += f"\n输出:\n{str(out_text)[:4000]}"
            return SkillResult(success=True, message=msg, data=result)
        return SkillResult(success=True, message=str(result)[:2000], data=result)

    def _op_list_tasks(self, kwargs: Dict[str, Any]) -> SkillResult:
        limit = int(kwargs.get("limit") or 30)
        reached, result = _rpc_call("list_tasks", {"limit": limit}, timeout=8.0)
        tasks = result if reached and isinstance(result, list) else _local_query_tasks(limit)
        lines = [f"本地/守护进程记录任务共 {len(tasks)} 条（最近在前）"]
        for t in tasks[:12]:
            if isinstance(t, dict):
                lines.append(
                    f"- {str(t.get('task_id'))[:12]} dir={t.get('direction')} status={t.get('status')} "
                    f"src={t.get('source_device')} -> dst={t.get('target_device')} prog={t.get('progress')}"
                )
        return SkillResult(success=True, message="\n".join(lines), data={"tasks": tasks, "count": len(tasks)})

    def _op_peers(self, kwargs: Dict[str, Any]) -> SkillResult:
        reached, result = _rpc_call("list_peers", {}, timeout=8.0)
        if reached and isinstance(result, list):
            peers = result
            meta: Dict[str, Any] = {}
            ok_info, info = _rpc_call("node_info", {}, timeout=3.0)
            if ok_info and isinstance(info, dict):
                meta = info
        else:
            node = _STANDALONE_NODE.get("node")
            if node is not None and getattr(node, "_started", False):
                peers = _RUNNER.run(node.list_peers(), timeout=5.0)
                meta = {"relay_connected": getattr(node, "_relay_online", False), "server_url": node.config.server_url}
            else:
                cfg = _load_base_config()
                peers = [
                    {"device": name, "device_name": name, "url": url, "online": None, "via": "configured"}
                    for name, url in (cfg.peers or {}).items()
                ]
                meta = {"relay_connected": None, "server_url": cfg.server_url, "device_name": cfg.device_name}

        lines = [f"已知/在线设备数: {len(peers)}  中继连接: {meta.get('relay_connected')}"]
        for p in peers[:15]:
            if isinstance(p, dict):
                lines.append(f"- {p.get('device') or p.get('device_name')}: online={p.get('online')} via={p.get('via')}")
        return SkillResult(success=True, message="\n".join(lines),
                           data={"peers": peers, "devices": peers, "node": meta})

    def _op_cancel(self, kwargs: Dict[str, Any]) -> SkillResult:
        tid = str(kwargs.get("task_id") or "").strip()
        if not tid:
            return SkillResult(success=False, error="缺少参数: task_id", error_code=100,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "task_id required"})
        reached, result = _rpc_call("cancel_task", {"task_id": tid}, timeout=10.0)
        if reached and isinstance(result, dict):
            return SkillResult(success=bool(result.get("ok", True)),
                               message=f"取消请求已处理: task_id={tid} status={result.get('status')} {result.get('message', '')}",
                               data=result)
        node = _STANDALONE_NODE.get("node")
        if node is not None and getattr(node, "_started", False):
            res = _RUNNER.run(node.cancel_task(tid), timeout=10.0)
            return SkillResult(success=bool(res.get("ok")), message=str(res.get("message") or res), data=res)
        if _is_child_process():
            return _ipc_unavailable_result()
        rec = _local_query_task(tid)
        if rec is None:
            return SkillResult(success=False, error=f"未找到任务 {tid}", error_code=200,
                               data={"ok": False, "code": "INVALID_MESSAGE", "message": "task not found"})
        # 守护进程未运行但本地库有记录：通过临时独立节点发送 task.cancel
        async def _send_cancel():
            from lix_link.node import LinkNode
            cfg = _load_base_config()
            cfg.listen_port = None
            cfg.enable_control = False
            n = LinkNode(cfg)
            await n.start()
            try:
                target = rec.get("target_device") if rec.get("direction") == "out" else rec.get("source_device")
                if target:
                    n.store.update_task(tid, status="CANCELLED", finished_at=time.time(), message="cancel requested")
                    return await n.cancel_task(tid)
                return {"ok": False, "message": "no target known"}
            finally:
                await n.stop()
        try:
            res = _RUNNER.run(_send_cancel(), timeout=10.0)
            return SkillResult(success=True, message=f"已尝试发送取消: task_id={tid} -> {res}", data=res if isinstance(res, dict) else {"result": res})
        except Exception as exc:
            return SkillResult(success=False, error=f"取消发送失败: {exc}", data={"ok": False, "message": str(exc)})

    def _op_start_node(self, kwargs: Dict[str, Any]) -> SkillResult:
        # 已有存活守护进程则直接返回信息
        ok, info = _rpc_call("node_info", {}, timeout=3.0)
        if ok and isinstance(info, dict):
            return SkillResult(
                success=True,
                message=f"节点守护进程已在运行: device={info.get('device_name')} listen={info.get('listen_host')}:{info.get('listen_port')} 中继={info.get('server_url')}",
                data=info,
            )
        if _is_child_process():
            return _ipc_unavailable_result()

        cfg = _load_base_config()
        dev_override = kwargs.get("device_name") or kwargs.get("name")
        if dev_override:
            cfg.device_name = str(dev_override)
        if kwargs.get("server_url"):
            cfg.server_url = str(kwargs["server_url"])
        if kwargs.get("key"):
            cfg.key = str(kwargs["key"])
        if kwargs.get("executor_mode") in ("mock", "subprocess"):
            cfg.executor_mode = str(kwargs["executor_mode"])
        if kwargs.get("listen_port") is not None:
            cfg.listen_port = int(kwargs["listen_port"])

        cfg.ensure_dirs()
        cfg_path = os.path.join(cfg.data_dir, "daemon_config.json")
        tmp_cfg = cfg_path + ".tmp"
        with open(tmp_cfg, "w", encoding="utf-8") as f:
            json.dump(cfg.to_dict(), f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp_cfg, 0o600)
        except OSError:
            pass
        os.replace(tmp_cfg, cfg_path)

        log_path = os.path.join(cfg.data_dir, "daemon.log")
        log_f = open(log_path, "a", encoding="utf-8")
        cmd = [sys.executable, "-m", "lix_link.daemon", "--config", cfg_path]
        popen_kwargs: Dict[str, Any] = {
            "cwd": REPO_ROOT, "stdin": subprocess.DEVNULL, "stdout": log_f, "stderr": log_f,
            "env": dict(os.environ),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as exc:
            log_f.close()
            return SkillResult(success=False, error=f"启动守护进程失败: {exc}", error_code=300,
                               data={"ok": False, "code": "INTERNAL_ERROR", "message": str(exc)})
        finally:
            try:
                log_f.close()
            except Exception:
                pass

        deadline = time.time() + 12.0
        last_info: Any = None
        while time.time() < deadline:
            ok, info = _rpc_call("node_info", {}, timeout=2.0)
            if ok and isinstance(info, dict) and info.get("device_name") == cfg.device_name:
                return SkillResult(
                    success=True,
                    message=(
                        f"节点守护进程启动成功: device={info.get('device_name')} 监听={info.get('listen_host')}:{info.get('listen_port')} "
                        f"中继={info.get('server_url') or '-'} 模式={info.get('mode')} 数据目录={cfg.data_dir}"
                    ),
                    data=info,
                )
            last_info = info
            if proc.poll() is not None:
                break
            time.sleep(0.4)

        tail = ""
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                tail = f.read()[-600:]
        except OSError:
            pass
        if cfg.key:
            tail = tail.replace(cfg.key, "***")
        return SkillResult(
            success=False, error=f"守护进程启动超时或未就绪 (rc={proc.poll()}): {tail[:200]}", error_code=300,
            data={"ok": False, "code": "TARGET_OFFLINE", "message": tail, "pid": proc.pid, "rpc_error": str(last_info)},
        )

    def _op_stop_node(self, kwargs: Dict[str, Any]) -> SkillResult:
        reached, result = _rpc_call("shutdown", {}, timeout=5.0)
        if not reached:
            return SkillResult(success=True, message="未检测到正在运行的本地 Lix Link 守护进程（可能已停止）。",
                               data={"ok": True, "was_running": False})
        # 最多等 4s 看 IPC 是否关闭
        deadline = time.time() + 4.0
        while time.time() < deadline:
            still, _ = _rpc_call("node_info", {}, timeout=1.0)
            if not still:
                break
            time.sleep(0.25)
        return SkillResult(success=True, message="已向本地 Lix Link 守护进程发送优雅停机指令。",
                           data={"ok": True, "shutdown": result})

    # ────────────────────────── `/link` 斜杠命令 ──────────────────────────

    def command_handler(self, args: str) -> str:
        try:
            return self._command_handler_inner(args)
        except Exception as exc:
            return _concise_lines([f"Lix Link 命令出错: {type(exc).__name__}: {str(exc)[:120]}",
                                   "用法: /link status|send|peers|tasks|result|cancel|config|start|stop"])

    def _command_handler_inner(self, args: str) -> str:
        raw = (args or "").strip()
        try:
            tokens = shlex.split(raw, posix=(os.name != "nt"))
        except ValueError:
            tokens = raw.split()
        if not tokens:
            tokens = ["status"]
        sub = tokens[0].lower()
        rest = tokens[1:]

        if sub in ("status", "info"):
            reached, info = _rpc_call("node_info", {}, timeout=3.0)
            if reached and isinstance(info, dict):
                counts = info.get("task_status_counts") or {}
                top_counts = " ".join(f"{k}:{v}" for k, v in list(counts.items())[:4])
                return _concise_lines([
                    f"Lix Link 运行中: {info.get('device_name')} 监听 {info.get('listen_host')}:{info.get('listen_port')} 模式 {info.get('mode')}",
                    f"中继 {info.get('server_url') or '-'} ({'已连接' if info.get('relay_connected') else '未连接/未配置'}) 执行器 {info.get('executor_mode')}",
                    f"任务总数 {info.get('total_tasks', 0)} ({top_counts}) 活跃 {info.get('active_tasks', 0)}",
                    f"数据目录: {info.get('data_dir')}",
                ])
            cfg = _load_base_config()
            return _concise_lines([
                "Lix Link 守护进程未运行（或本机直连插件内嵌节点）。",
                f"本机配置: device={cfg.device_name} listen={cfg.listen_host}:{cfg.listen_port} mode={cfg.mode}",
                f"中继: {cfg.server_url or '-'}  密钥: {'已配置' if (cfg.key or cfg.device_keys) else '未配置'}",
                "启动守护进程: /link start；配置: /link config",
            ])

        if sub == "config":
            cfg = _load_base_config()
            key_desc = "已配置(已隐藏)" if (cfg.key or cfg.device_keys) else "未配置"
            return _concise_lines([
                f"device_name={cfg.device_name}  network={cfg.network}  mode={cfg.mode}",
                f"listen={cfg.listen_host}:{cfg.listen_port}  server={cfg.server_url or '-'}  key={key_desc}",
                f"executor={cfg.executor_mode} safe={cfg.exec_safe_mode} max_hops={cfg.max_hops} acl={cfg.allowed_senders}",
                f"peers={list((cfg.peers or {}).keys())}  data_dir={cfg.data_dir}",
            ])

        if sub == "start":
            res = self._op_start_node({})
            return _concise_lines(str(res.message or res.error).split("\n")[:4])

        if sub == "stop":
            res = self._op_stop_node({})
            return _concise_lines(str(res.message or res.error).split("\n")[:3])

        if sub == "peers":
            res = self._op_peers({})
            d = res.data if isinstance(res.data, dict) else {}
            peers = d.get("peers") or []
            node_info = d.get("node") or {}
            lines = [f"节点 peers: 共 {len(peers)} 个  中继在线状态: {node_info.get('relay_connected')}"]
            names = []
            for p in peers[:12]:
                if isinstance(p, dict):
                    names.append(f"{p.get('device') or p.get('device_name')}({'在线' if p.get('online') else '离线/未知'})")
            if names:
                for i in range(0, min(len(names), 9), 3):
                    lines.append("  " + ", ".join(names[i:i + 3]))
            return _concise_lines(lines)

        if sub in ("tasks", "list_tasks"):
            res = self._op_list_tasks({"limit": 8})
            tasks = (res.data or {}).get("tasks") or [] if isinstance(res.data, dict) else []
            lines = [f"最近任务（共 {len(tasks)} 条，前 4 条）:"]
            for t in tasks[:4]:
                tid = str(t.get("task_id") or "")[:8]
                lines.append(f"{tid} {t.get('status')} {t.get('source_device')}->{t.get('target_device')} prog={t.get('progress')}")
            return _concise_lines(lines)

        if sub == "result":
            if not rest or not rest[0].strip():
                return _concise_lines(["用法: /link result <task_id>"])
            tid = rest[0].strip()
            res = self._op_query("result", {"task_id": tid})
            d = res.data if isinstance(res.data, dict) else {}
            sf = d.get("saved_files") if isinstance(d.get("saved_files"), list) else []
            lines = [
                f"任务 {tid[:12]}... status={d.get('status', 'NOT_FOUND')}" + (f" error={d.get('error') or d.get('code')}" if (d.get("error") or d.get("code")) else ""),
                f"摘要: {str(d.get('summary') or d.get('message') or res.error or '')[:140]}",
            ]
            if sf:
                lines.append(f"回传文件({len(sf)}): {sf[0]}")
            # 完整输出写文件并给路径
            out_text = str(d.get("output") or "")
            if out_text:
                out_dir = os.path.join(_candidate_data_dirs()[0] if _candidate_data_dirs() else os.path.join(Path.home(), ".lix", "lix_link"),
                                       "results", tid.replace("/", "_"), "files")
                try:
                    os.makedirs(out_dir, exist_ok=True)
                    out_file = os.path.join(out_dir, "output.txt")
                    with open(out_file, "w", encoding="utf-8") as f:
                        f.write(out_text)
                    lines.append(f"完整输出: {out_file}")
                except OSError:
                    lines.append(f"输出片段: {out_text[:120]}")
            return _concise_lines(lines)

        if sub == "cancel":
            if not rest or not rest[0].strip():
                return _concise_lines(["用法: /link cancel <task_id>"])
            res = self._op_cancel({"task_id": rest[0].strip()})
            return _concise_lines(str(res.message if res.success else res.error).split("\n")[:3])

        if sub == "send":
            target: Optional[str] = None
            prompt_parts: List[str] = []
            files: List[str] = []
            wait = True
            timeout_sec = 1800
            wait_timeout: Optional[float] = None
            i = 0
            only_prompt = False
            while i < len(rest):
                tok = rest[i]
                if only_prompt:
                    prompt_parts.append(tok)
                elif tok == "--":
                    only_prompt = True
                elif tok in ("--file", "-f") and i + 1 < len(rest):
                    files.append(rest[i + 1])
                    i += 1
                elif tok == "--timeout" and i + 1 < len(rest):
                    try:
                        timeout_sec = int(rest[i + 1])
                    except ValueError:
                        pass
                    i += 1
                elif tok == "--wait-timeout" and i + 1 < len(rest):
                    try:
                        wait_timeout = float(rest[i + 1])
                    except ValueError:
                        pass
                    i += 1
                elif tok in ("--no-wait", "--async"):
                    wait = False
                elif target is None:
                    target = tok
                else:
                    prompt_parts.append(tok)
                i += 1
            prompt = " ".join(prompt_parts).strip()
            if not target or not prompt:
                return _concise_lines([
                    "用法: /link send <目标设备> <提示词> [--file 路径] [--timeout 秒]",
                    "示例: /link send B 分析这份日志 --file C:/logs/a.txt",
                ])
            kwargs: Dict[str, Any] = {
                "operation": "send", "target": target, "prompt": prompt, "files": files or None,
                "wait": wait, "timeout_sec": timeout_sec,
            }
            if wait_timeout is not None:
                kwargs["wait_timeout"] = wait_timeout
            res = self.execute(**kwargs)
            d = res.data if isinstance(res.data, dict) else {}
            st = d.get("status") or ("SUCCEEDED" if res.success else "FAILED")
            tid = d.get("task_id") or ""
            lines = [
                f"Lix Link 派发结果: target={target} status={st}",
                f"task_id: {tid}" + (f"  code={d.get('code') or d.get('error')}" if (d.get("code") or d.get("error")) and st != "SUCCEEDED" else ""),
                f"摘要: {str(d.get('summary') or res.error or '')[:110]}",
            ]
            sf = d.get("saved_files") if isinstance(d.get("saved_files"), list) else []
            if sf:
                lines.append(f"回传({len(sf)}): {sf[0]}" + (f" 等{len(sf)}个" if len(sf) > 1 else ""))
            out_text = str(d.get("output") or "")
            out_dir = os.path.join(_candidate_data_dirs()[0] if _candidate_data_dirs() else os.path.join(Path.home(), ".lix", "lix_link"),
                                   "results", tid or "last", "files")
            try:
                os.makedirs(out_dir, exist_ok=True)
                full_file = os.path.join(out_dir, "link_send_output.txt")
                with open(full_file, "w", encoding="utf-8") as f:
                    f.write(f"task_id={tid}\nstatus={st}\n\n{out_text}\n\nsaved_files={json.dumps(sf, ensure_ascii=False)}\n")
                if len(lines) < 4:
                    lines.append(f"完整输出: {full_file}")
                else:
                    lines[3] = f"{lines[3][:80]} | 全文: {full_file}"
            except OSError:
                pass
            return _concise_lines(lines, max_lines=4, max_chars=478)

        return _concise_lines([
            "Lix Link 用法: /link status | start | stop | peers | tasks | config",
            "发送: /link send <设备> <提示词> [--file 路径]",
            "查询/取消: /link result <task_id>  或  /link cancel <task_id>",
        ])
