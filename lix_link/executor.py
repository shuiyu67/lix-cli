"""Lix Link 任务执行器（SubprocessExecutor 与 MockExecutor）。

MockExecutor 指令约定（不调用任何模型、零 token 消耗，便于测试 A→B→C→D 全链路）：

1. 模拟耗时 / 取消 / 超时：
   - prompt 含 ``sleep:2``、``sleep=2``、``mock_sleep=2`` 或 ``sleep(2)``（正则
     ``(?:mock_sleep|sleep)\\s*[:=(]\\s*(\\d+(?:\\.\\d+)?)``）→ 可取消睡眠对应秒数。
   - 也支持 ``metadata={"mock_sleep": 秒数}``。
2. 回传文件（写入 outbox 由节点编码回传）：
   - ``return_file:<文件名>:<内容>``（可多条；``outbox:<名>:<内容>`` 等价）→ outbox 只生成这些指定文件。
   - prompt 含 ``copy_inbox`` 或 ``echo_files`` → 把收到的 inbox 附件原样复制进 outbox 回传。
   - 以上文件指令都没有且不含 ``no_outbox`` → 默认写 ``outbox/mock_outbox.txt``（保证简单任务也有回传文件）。
3. 链式委派（子跳 parent_task_id=当前任务 task_id、root_task_id/origin_device 继承、
   hop_chain=当前 hop_chain + [本机名]、report_to=去重([本机名, origin_device])）：
   - ``chain:B->C->D`` 或 ``chain:A->B->C->D``：定位本机位置，把其后剩余链（如 ``chain:C->D``）发给下一跳；
     若本机不在链中则从头开始派发给链首。若本机已是链尾则不委派。
   - ``DELEGATE_TO:C:<子提示词>``、``DELEGATE:C|<子提示词>``、``delegate:C`` / ``delegate:C:<子提示词>``。
   - 也支持 ``metadata={"delegate_to": "C", "delegate_prompt": "..."}``。
   - 委派汇总输出含 ``MOCK_CHAIN_DONE`` 及 ``metrics["mock_chain"]``（含 child_task_id/child_status 等）。
4. 无委派且无特殊失败指令时返回 ``MOCK_DONE:<设备>:<摘要>``；若 prompt 含 ``mock_fail`` 则模拟 FAILED。

SubprocessExecutor 上下文约定：
- cwd = ``<data_dir>/tasks/<task_id>/work``，附件在 ``inbox/``，回传产物写 ``outbox/`` 或在 stdout
  输出 ``<lix_link_return>["path1"]</lix_link_return>``。
- env 注入全部 ``LIX_LINK_*``（其中 ``LIX_LINK_PARENT_TASK_ID`` = 当前包裹任务 task_id，即子任务下一跳的
  parent_task_id；``LIX_LINK_HOP_CHAIN`` = 当前 hop_chain + [本机名] 的 JSON，即子任务出站 hop_chain），
  并写 ``<task_dir>/link_context.json``（0600）与 ``LIX_LINK_CONTEXT_FILE``，以及守护进程本地 IPC 控制端点
  ``control_url``/``control_token``（子进程 lix_link 插件借此借力守护进程发下一跳，避免同名连中继冲突）。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from lix_link.files import FileError, sanitize_filename

logger = logging.getLogger(__name__)

SleepOrAsync = Callable[..., Any]


@dataclass
class TaskRunContext:
    task_id: str
    root_task_id: str
    parent_task_id: Optional[str]
    origin_device: str
    source_device: str
    target_device: str
    hop_chain: List[str]
    prompt: str
    metadata: Dict[str, Any]
    timeout_sec: float
    task_dir: str
    work_dir: str
    inbox_dir: str
    outbox_dir: str
    inbox_paths: List[str]
    reply_addr: str
    config: Any
    on_progress: Optional[SleepOrAsync] = None
    cancel_event: Optional[asyncio.Event] = None
    delegate: Optional[Callable[[str, str], Awaitable[Dict[str, Any]]]] = None
    control_url: str = ""
    control_token: str = ""

    @property
    def progress_interval_sec(self) -> float:
        return float(getattr(self.config, "progress_interval_sec", 20.0) or 20.0)


class Executor:
    """执行器基类。"""

    async def run(self, ctx: TaskRunContext) -> Dict[str, Any]:
        raise NotImplementedError

    def terminate(self, task_id: str) -> None:
        """外部主动终止指定任务（可重复调用，幂等）。"""
        return None


async def _emit_progress(cb: Optional[SleepOrAsync], progress: float, stage: str, message: str) -> None:
    if cb is None:
        return
    try:
        res = cb(progress, stage, message)
        if inspect.isawaitable(res):
            await res
    except Exception as exc:  # 进度回调异常不得打断任务本体（派发器兜住回调异常）
        logger.warning("on_progress 回调异常: %s", exc)


def kill_process_tree(proc: Optional[subprocess.Popen]) -> None:
    """杀死整个进程树（含孙进程），不杀本节点自身进程组。"""
    if proc is None:
        return
    pid = proc.pid
    if not pid:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False,
            )
        except Exception as exc:
            logger.warning("taskkill 失败 pid=%s: %s", pid, exc)
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError:
            pass
        return
    # POSIX：校验 pgid 不是本进程组，防止误杀守护进程
    try:
        pgid = os.getpgid(pid)
    except OSError:
        return
    if pgid == os.getpgrp():
        logger.error("拒绝 killpg 本节点进程组 pgid=%s", pgid)
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError as exc:
        logger.warning("killpg(%s) 失败: %s", pgid, exc)
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass


def _build_augmented_prompt(ctx: TaskRunContext) -> str:
    inbox_names = [os.path.basename(p) for p in ctx.inbox_paths]
    incoming_chain = list(ctx.hop_chain)
    full_chain = incoming_chain + [ctx.config.device_name]
    return (
        f"{ctx.prompt}\n\n"
        "─── [Lix Link 远程任务上下文] ───\n"
        f"本跳任务 ID: {ctx.task_id}\n"
        f"根任务 ID: {ctx.root_task_id}\n"
        f"最初来源设备 (origin): {ctx.origin_device}\n"
        f"上一跳来源设备 (source): {ctx.source_device}\n"
        f"已途经设备链: {' -> '.join(full_chain)}\n"
        f"收到的附件目录: {ctx.inbox_dir}（文件: {', '.join(inbox_names) if inbox_names else '无'}）\n"
        f"需要回传的产物请写入目录: {ctx.outbox_dir}\n"
        "或在最终回复末尾用 <lix_link_return>[\"绝对路径1\"]</lix_link_return> 指定回传文件。\n"
        "如需把子任务委派给其它在线节点，请调用 lix_link 工具的 send 操作（自动携带多跳链路与汇报关系）。\n"
        "─────────────────────────────────"
    )


def _ensure_config_file(config: Any, task_dir: str) -> str:
    """把“脱敏配置”写到任务目录 child_config.json（0600），供子进程插件读取。

    绝不直接返回/复制用户的原始 config_file（可能含网络密钥 key / device_keys）。
    """
    path = os.path.join(task_dir, "child_config.json")
    try:
        os.makedirs(task_dir, exist_ok=True)
    except OSError:
        pass
    public: Dict[str, Any] = {}
    if hasattr(config, "to_public_dict"):
        try:
            public = dict(config.to_public_dict())
        except Exception:
            public = {}
    if not public:
        try:
            public = dict(config.to_dict())
        except Exception:
            public = {}
        for secret_key in ("key", "device_keys", "config_file"):
            public.pop(secret_key, None)
    public.pop("key", None)
    public.pop("device_keys", None)
    try:
        tmp = path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(public, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("写子进程脱敏配置失败: %s", exc)
    return path


class SubprocessExecutor(Executor):
    """子进程运行 Lix CLI（ai_cli.py）执行器。"""

    def __init__(self, ai_cli_path: Optional[str] = None):
        default_ai = Path(__file__).resolve().parent.parent / "ai_cli.py"
        self.ai_cli_path = str(ai_cli_path or default_ai)
        self._procs: Dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()
        self._cancelled_ids: set = set()

    def terminate(self, task_id: str) -> None:
        with self._lock:
            self._cancelled_ids.add(task_id)
            proc = self._procs.get(task_id)
        kill_process_tree(proc)

    def _build_command(self, ctx: TaskRunContext, augmented_prompt: str, safe_mode: str) -> List[str]:
        custom = ctx.config.executor_command
        if custom:
            fmt = {
                "prompt": ctx.prompt,
                "augmented_prompt": augmented_prompt,
                "task_id": ctx.task_id,
                "task_dir": ctx.task_dir,
                "work_dir": ctx.work_dir,
                "inbox_dir": ctx.inbox_dir,
                "outbox_dir": ctx.outbox_dir,
                "safe_mode": safe_mode,
            }
            if isinstance(custom, str):
                return shlex.split(custom.format(**fmt), posix=(os.name != "nt"))
            if isinstance(custom, (list, tuple)):
                return [str(x).format(**fmt) for x in custom]
            raise ValueError(f"executor_command 类型不支持: {type(custom)}")
        return [sys.executable, self.ai_cli_path, "-p", augmented_prompt, "--safe", safe_mode]

    async def run(self, ctx: TaskRunContext) -> Dict[str, Any]:
        started_at = time.time()
        os.makedirs(ctx.work_dir, exist_ok=True)
        os.makedirs(ctx.inbox_dir, exist_ok=True)
        os.makedirs(ctx.outbox_dir, exist_ok=True)
        safe_mode = ctx.config.exec_safe_mode if ctx.config.exec_safe_mode in ("off", "normal") else "off"
        augmented = _build_augmented_prompt(ctx)
        # 防止 argv 单参数超长（Windows 32KB / Linux 128KB）：超长 prompt 写 _prompt.md 并传短引导语
        if len(augmented.encode("utf-8")) > 100_000:
            prompt_file = os.path.join(ctx.work_dir, "_prompt.md")
            try:
                with open(prompt_file, "w", encoding="utf-8", newline="") as pf:
                    pf.write(augmented)
                os.chmod(prompt_file, 0o600)
                augmented = "请读取并严格执行当前目录下 _prompt.md 中的完整任务指令（文件内含完整提示词与附件说明）。"
            except OSError as exc:
                logger.warning("写 _prompt.md 失败: %s", exc)
        cmd = self._build_command(ctx, augmented, safe_mode)

        outgoing_hop_chain = list(ctx.hop_chain) + [ctx.config.device_name]
        report_to = list(dict.fromkeys([ctx.config.device_name, ctx.origin_device]))
        cfg_file = _ensure_config_file(ctx.config, ctx.task_dir)
        ctx_file = os.path.join(ctx.task_dir, "link_context.json")
        context_data = {
            "version": "1.0.0",
            "device_name": ctx.config.device_name,
            "task_id": ctx.task_id,
            "current_task_id": ctx.task_id,
            "outgoing_parent_task_id": ctx.task_id,
            "inbound_parent_task_id": ctx.parent_task_id,
            "root_task_id": ctx.root_task_id,
            "origin_device": ctx.origin_device,
            "source_device": ctx.config.device_name,
            "hop_chain": outgoing_hop_chain,
            "inbound_hop_chain": list(ctx.hop_chain),
            "report_to": report_to,
            "reply_addr": ctx.reply_addr,
            "data_dir": ctx.config.data_dir,
            "config_file": cfg_file,
            "control_url": ctx.control_url or "",
            "control_token": ctx.control_token or "",
            "control_file": os.path.join(ctx.config.data_dir, "node_endpoint.json"),
            "node_endpoint_file": os.path.join(ctx.config.data_dir, "node_endpoint.json"),
        }
        try:
            with open(ctx_file, "w", encoding="utf-8") as f:
                json.dump(context_data, f, ensure_ascii=False, indent=2)
            try:
                os.chmod(ctx_file, 0o600)
            except OSError:
                pass
        except OSError as exc:
            logger.warning("写 link_context.json 失败: %s", exc)

        env = os.environ.copy()
        # 剥离互联密钥环境变量，防止子进程 env 输出泄露密钥；子进程经本地 IPC 让守护进程代发
        for secret_env in ("LIX_LINK_KEY", "LIX_LINK_DEVICE_KEYS_JSON", "LIX_LINK_KEY_FILE"):
            env.pop(secret_env, None)
        env.update({
            "LIX_LINK_TASK_ID": ctx.task_id,
            "LIX_LINK_ROOT_TASK_ID": ctx.root_task_id,
            "LIX_LINK_PARENT_TASK_ID": ctx.parent_task_id or "",
            "LIX_LINK_ORIGIN_DEVICE": ctx.origin_device,
            "LIX_LINK_SOURCE_DEVICE": ctx.config.device_name,
            "LIX_LINK_HOP_CHAIN": json.dumps(outgoing_hop_chain, ensure_ascii=False),
            "LIX_LINK_REPLY_ADDR": ctx.reply_addr or "",
            "LIX_LINK_CONFIG_FILE": cfg_file,
            "LIX_LINK_CONTEXT_FILE": ctx_file,
            "LIX_LINK_CONTROL_FILE": os.path.join(ctx.config.data_dir, "node_endpoint.json"),
            "LIX_LINK_DEVICE_NAME": ctx.config.device_name,
            "LIX_LINK_DATA_DIR": ctx.config.data_dir,
            "LIX_LINK_OUTBOX_DIR": ctx.outbox_dir,
            "LIX_LINK_INBOX_DIR": ctx.inbox_dir,
        })
        if ctx.config.server_url and "LIX_LINK_SERVER_URL" not in env:
            env["LIX_LINK_SERVER_URL"] = ctx.config.server_url

        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=ctx.work_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                start_new_session=(os.name != "nt"),
            )
        except Exception as exc:
            logger.error("启动执行子进程失败: %s", exc)
            return {
                "status": "FAILED",
                "output": "",
                "error": "EXEC_FAILED",
                "error_detail": f"启动子进程失败: {exc}",
                "started_at": started_at,
                "finished_at": time.time(),
                "metrics": {"timedOut": False, "timed_out": False, "exit_code": None},
            }

        with self._lock:
            self._procs[ctx.task_id] = proc

        q: "queue.Queue[str | None]" = queue.Queue()

        def _reader() -> None:
            try:
                stream = proc.stdout
                if stream is not None:
                    while True:
                        line = stream.readline()
                        if not line:
                            break
                        q.put(line.rstrip("\r\n"))
            except Exception as exc:
                logger.warning("读取子进程 stdout 异常: %s", exc)
            finally:
                q.put(None)

        reader_thread = threading.Thread(target=_reader, name=f"lix-link-reader-{ctx.task_id[:8]}", daemon=True)
        reader_thread.start()

        lines: deque = deque(maxlen=2000)
        chars = 0
        last_line = ""
        progress = 5.0
        stage = "running"
        timed_out = False
        cancelled = False
        eof = False
        last_progress_ts = started_at
        deadline = (started_at + float(ctx.timeout_sec)) if ctx.timeout_sec and ctx.timeout_sec > 0 else None
        interval = max(0.2, float(ctx.progress_interval_sec or 20.0))

        try:
            while True:
                now = time.time()
                try:
                    while True:
                        item = q.get_nowait()
                        if item is None:
                            eof = True
                            break
                        lines.append(item)
                        chars += len(item) + 1
                        last_line = item
                        progress = min(95.0, progress + 2.0)
                except queue.Empty:
                    pass

                is_cancel = (ctx.cancel_event is not None and ctx.cancel_event.is_set()) or (
                    ctx.task_id in self._cancelled_ids
                )
                if is_cancel and not cancelled:
                    cancelled = True
                    kill_process_tree(proc)
                if deadline is not None and now >= deadline and not timed_out and not cancelled:
                    timed_out = True
                    kill_process_tree(proc)

                if proc.poll() is not None:
                    # 子进程已退出，再等 reader 收尾
                    if eof or now - (proc.poll() and now) >= 0:
                        # 非阻塞多等一拍收尽管道残余
                        await asyncio.sleep(0.05)
                        try:
                            while True:
                                item = q.get_nowait()
                                if item is None:
                                    eof = True
                                    break
                                lines.append(item)
                                chars += len(item) + 1
                                last_line = item
                        except queue.Empty:
                            pass
                        break

                if (cancelled or timed_out) and proc.poll() is not None:
                    break
                if (cancelled or timed_out) and now - last_progress_ts > 5.0:
                    # 极端情况下 kill 后句柄仍卡住，兜底跳出
                    break

                if now - last_progress_ts >= interval:
                    msg = (last_line or "进程运行中（等待输出）")[:300]
                    await _emit_progress(ctx.on_progress, progress, stage, msg)
                    last_progress_ts = now
                await asyncio.sleep(0.05)
        finally:
            with self._lock:
                self._procs.pop(ctx.task_id, None)
                self._cancelled_ids.discard(ctx.task_id)
            if (timed_out or cancelled) and proc.poll() is None:
                kill_process_tree(proc)
            reader_thread.join(timeout=1.0)
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

        finished_at = time.time()
        rc = proc.poll()
        output = "\n".join(lines)
        metrics = {
            "timedOut": timed_out,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "exit_code": rc,
            "pid": proc.pid,
            "output_chars": chars,
            "executor": "subprocess",
        }
        if timed_out:
            status, err = "TIMEOUT", "TASK_TIMEOUT"
        elif cancelled:
            status, err = "CANCELLED", "TASK_CANCELLED"
        elif rc == 0:
            status, err = "SUCCEEDED", None
        else:
            status, err = "FAILED", "EXEC_FAILED"
        return {
            "status": status,
            "output": output,
            "error": err,
            "started_at": started_at,
            "finished_at": finished_at,
            "metrics": metrics,
        }


_SLEEP_RE = re.compile(r"(?:mock_sleep|sleep)\s*[:=(]\s*(\d+(?:\.\d+)?)\)?", re.I)
_CHAIN_TOKEN = r"[A-Za-z0-9][A-Za-z0-9_.-]*?(?=\s*->|\s*$|[^A-Za-z0-9_.-])"
_CHAIN_RE = re.compile(r"chain:(" + _CHAIN_TOKEN + r"(?:\s*->\s*" + _CHAIN_TOKEN + r")+)", re.I)
_DELEGATE_TO_RE = re.compile(r"DELEGATE_TO:([A-Za-z0-9_.-]+)(?::([^\r\n]*))?", re.I)
_DELEGATE_PIPE_RE = re.compile(r"\bDELEGATE:([A-Za-z0-9_.-]+)\|([^\r\n]*)", re.I)
_DELEGATE_PLAIN_RE = re.compile(r"\bdelegate:([A-Za-z0-9_.-]+)(?::([^\r\n]*))?", re.I)
_RETURN_FILE_RE = re.compile(
    r"(?:return_file|outbox):([^\s:]{1,120}):([\s\S]*?)(?=\n(?:return_file|outbox):|\Z)", re.I
)


class MockExecutor(Executor):
    """测试用可编程模拟执行器（不调用模型，支持 sleep / 回传文件 / 链式委派 / 取消 / 超时）。"""

    def __init__(self, device_name: str = ""):
        self.device_name = device_name
        self._cancelled_ids: set = set()
        self._lock = threading.Lock()

    def terminate(self, task_id: str) -> None:
        with self._lock:
            self._cancelled_ids.add(task_id)

    def _is_cancelled(self, ctx: TaskRunContext) -> bool:
        with self._lock:
            flagged = ctx.task_id in self._cancelled_ids
        return flagged or (ctx.cancel_event is not None and ctx.cancel_event.is_set())

    def _parse_delegation(self, ctx: TaskRunContext) -> Optional[tuple]:
        self_dev = ctx.config.device_name
        prompt = ctx.prompt or ""
        meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
        meta_target = meta.get("delegate_to") or meta.get("mock_next_target")
        if meta_target:
            target = str(meta_target).strip()
            sub = meta.get("delegate_prompt") if meta.get("delegate_prompt") is not None else meta.get("mock_next_prompt")
            if sub is None:
                sub = _CHAIN_RE.sub("", prompt)
                sub = _DELEGATE_TO_RE.sub("", sub)
                sub = _DELEGATE_PLAIN_RE.sub("", sub).strip() or f"MOCK_FROM:{self_dev}"
            return target, str(sub)

        m = _CHAIN_RE.search(prompt)
        if m:
            nodes = [x.strip() for x in m.group(1).split("->") if x.strip()]
            if nodes:
                idx = None
                for i, n in enumerate(nodes):
                    if n == self_dev:
                        idx = i
                        break
                if idx is not None:
                    rest = nodes[idx + 1:]
                else:
                    rest = nodes
                if rest:
                    target = rest[0]
                    sub = "chain:" + "->".join(rest)
                    return target, sub
                return None

        m = _DELEGATE_TO_RE.search(prompt)
        if m:
            target = m.group(1)
            sub = (m.group(2) or "").strip() or f"MOCK_FROM:{self_dev}"
            return target, sub
        m = _DELEGATE_PIPE_RE.search(prompt)
        if m:
            return m.group(1), (m.group(2) or "").strip() or f"MOCK_FROM:{self_dev}"
        m = _DELEGATE_PLAIN_RE.search(prompt)
        if m:
            return m.group(1), (m.group(2) or "").strip() or f"MOCK_FROM:{self_dev}"
        return None

    def _write_outbox(self, ctx: TaskRunContext, summary: str) -> List[str]:
        os.makedirs(ctx.outbox_dir, exist_ok=True)
        prompt = ctx.prompt or ""
        written: List[str] = []
        directives = list(_RETURN_FILE_RE.finditer(prompt))
        if directives:
            for m in directives:
                name = sanitize_filename(m.group(1))
                content = m.group(2)
                path = os.path.abspath(os.path.join(ctx.outbox_dir, name))
                if os.path.commonpath([os.path.abspath(ctx.outbox_dir), path]) != os.path.abspath(ctx.outbox_dir):
                    raise FileError("INVALID_FILENAME", f"非法 outbox 文件名: {name}")
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(content)
                written.append(path)
            return written

        low = prompt.lower()
        if "copy_inbox" in low or "echo_files" in low:
            for src in ctx.inbox_paths:
                if os.path.isfile(src) and not os.path.islink(src):
                    dst = os.path.join(ctx.outbox_dir, os.path.basename(src))
                    shutil.copyfile(src, dst)
                    written.append(os.path.abspath(dst))
            return written

        if "no_outbox" not in low:
            path = os.path.join(ctx.outbox_dir, "mock_outbox.txt")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(summary + "\n")
            written.append(os.path.abspath(path))
        return written

    async def run(self, ctx: TaskRunContext) -> Dict[str, Any]:
        started_at = time.time()
        self_dev = ctx.config.device_name
        prompt = ctx.prompt or ""
        meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}

        sleep_sec = 0.0
        meta_sleep = meta.get("mock_sleep", meta.get("mock_sleep_sec"))
        if meta_sleep is not None:
            try:
                sleep_sec = max(0.0, float(meta_sleep))
            except (TypeError, ValueError):
                pass
        if sleep_sec == 0.0:
            m = _SLEEP_RE.search(prompt)
            if m:
                try:
                    sleep_sec = max(0.0, float(m.group(1)))
                except ValueError:
                    pass

        await _emit_progress(ctx.on_progress, 10.0, "mock_start", f"{self_dev} mock started task {ctx.task_id}")

        if sleep_sec > 0:
            interval = max(0.1, float(ctx.progress_interval_sec or 20.0))
            last_prog = started_at
            step_sleep = min(0.05, max(0.01, sleep_sec))
            while True:
                if self._is_cancelled(ctx):
                    break
                elapsed = time.time() - started_at
                if elapsed >= sleep_sec:
                    break
                if deadline_exceeded(started_at, ctx.timeout_sec, elapsed):
                    return self._finish(
                        started_at, "TIMEOUT", "", "TASK_TIMEOUT",
                        {"mock_sleep": sleep_sec, "slept_sec": round(elapsed, 3), "timedOut": True, "timed_out": True},
                    )
                await asyncio.sleep(min(step_sleep, max(0.0, sleep_sec - elapsed)))
                now = time.time()
                if now - last_prog >= min(interval, 0.5):
                    ratio = min(1.0, (now - started_at) / max(0.001, sleep_sec))
                    await _emit_progress(
                        ctx.on_progress, min(90.0, 10.0 + ratio * 80.0), "mock_sleep",
                        f"{self_dev} mock sleeping {now - started_at:.2f}/{sleep_sec}s",
                    )
                    last_prog = now

        if self._is_cancelled(ctx):
            summary = f"MOCK_CANCELLED:{self_dev}:{ctx.task_id}"
            written = self._write_outbox(ctx, summary)
            return self._finish(
                started_at, "CANCELLED", summary, "TASK_CANCELLED",
                {"mock": True, "device": self_dev, "return_file_paths": written},
            )

        delegation = self._parse_delegation(ctx)
        child_res: Optional[Dict[str, Any]] = None
        child_target = None
        child_sub = None
        if delegation is not None:
            child_target, child_sub = delegation
            if ctx.delegate is None:
                child_res = {
                    "status": "FAILED", "task_id": None,
                    "summary": "no delegate callback configured", "error": "INTERNAL_ERROR",
                }
            else:
                await _emit_progress(ctx.on_progress, 40.0, "delegating", f"{self_dev} delegating to {child_target}")
                try:
                    child_res = await ctx.delegate(child_target, child_sub)
                except Exception as exc:
                    logger.exception("MockExecutor 委派异常")
                    child_res = {
                        "status": "FAILED", "task_id": None,
                        "summary": f"delegate exception: {exc}", "error": "INTERNAL_ERROR",
                    }
            if self._is_cancelled(ctx):
                return self._finish(
                    started_at, "CANCELLED", f"MOCK_CANCELLED:{self_dev}", "TASK_CANCELLED",
                    {"mock": True, "device": self_dev},
                )

        clean_prompt = _CHAIN_RE.sub("", prompt)
        clean_prompt = _DELEGATE_TO_RE.sub("", clean_prompt)
        clean_prompt = _DELEGATE_PLAIN_RE.sub("", clean_prompt).strip()
        echo = (clean_prompt or prompt)[:120]
        summary = f"MOCK_DONE:{self_dev}:{echo}"

        metrics: Dict[str, Any] = {
            "mock": True,
            "executor": "mock",
            "device": self_dev,
            "task_id": ctx.task_id,
            "root_task_id": ctx.root_task_id,
            "origin_device": ctx.origin_device,
            "source_device": self_dev,
            "inbound_hop_chain": list(ctx.hop_chain),
            "hop_chain": list(ctx.hop_chain),
            "outgoing_hop_chain": list(ctx.hop_chain) + [self_dev],
            "parent_task_id": ctx.parent_task_id,
            "slept_sec": round(time.time() - started_at, 3) if sleep_sec else 0.0,
            "timedOut": False,
            "timed_out": False,
        }

        status = "SUCCEEDED"
        error = None
        output = summary
        if child_res is not None:
            child_task_id = child_res.get("task_id")
            child_status = child_res.get("status")
            child_summary = str(child_res.get("summary") or child_res.get("output") or "")[:400]
            child_metrics = child_res.get("metrics") if isinstance(child_res.get("metrics"), dict) else {}
            child_chain_metrics = (child_metrics or {}).get("mock_chain") if isinstance(child_metrics, dict) else None
            child_inbound_chain = None
            if isinstance(child_chain_metrics, dict):
                child_inbound_chain = child_chain_metrics.get("inbound_hop_chain")
            elif isinstance(child_metrics, dict):
                child_inbound_chain = child_metrics.get("inbound_hop_chain")
            metrics["mock_chain"] = {
                "root_task_id": ctx.root_task_id,
                "origin_device": ctx.origin_device,
                "source_device": self_dev,
                "task_id": ctx.task_id,
                "inbound_hop_chain": list(ctx.hop_chain),
                "outgoing_hop_chain": list(ctx.hop_chain) + [self_dev],
                "target": child_target,
                "sub_prompt": child_sub,
                "child_task_id": child_task_id,
                "child_status": child_status,
                "child_summary": child_summary,
                "child_inbound_hop_chain": child_inbound_chain,
            }
            output = (
                f"{summary}\n"
                f"MOCK_CHAIN_DONE:{self_dev}->{child_target} "
                f"child_task_id={child_task_id} child_status={child_status} "
                f"root_task_id={ctx.root_task_id} origin_device={ctx.origin_device} "
                f"source_device={self_dev} hop_chain={json.dumps(list(ctx.hop_chain), ensure_ascii=False)}\n"
                f"child_output={child_summary}"
            )
            if child_status != "SUCCEEDED":
                status = "CANCELLED" if child_status == "CANCELLED" else "FAILED"
                error = child_res.get("error") or "EXEC_FAILED"

        if ("mock_fail" in prompt.lower() or meta.get("mock_fail")) and child_res is None:
            status = "FAILED"
            error = "EXEC_FAILED"
            summary = f"MOCK_FAIL:{self_dev}:{echo}"
            output = summary

        try:
            written = self._write_outbox(ctx, output)
            metrics["return_file_paths"] = written
        except FileError as exc:
            status = "FAILED"
            error = exc.code
            output = f"{output}\nFILE_ERROR:{exc.message}"

        return self._finish(started_at, status, output, error, metrics, summary=summary)

    @staticmethod
    def _finish(started_at: float, status: str, output: str, error: Optional[str],
                metrics: Dict[str, Any], summary: Optional[str] = None) -> Dict[str, Any]:
        return {
            "status": status,
            "output": output,
            "summary": summary if summary is not None else output[:300],
            "error": error,
            "started_at": started_at,
            "finished_at": time.time(),
            "metrics": metrics,
        }


def deadline_exceeded(started_at: float, timeout_sec: float, elapsed: float) -> bool:
    return bool(timeout_sec and timeout_sec > 0 and elapsed > timeout_sec)
