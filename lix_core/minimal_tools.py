"""Lix 极简模式（Minimal Mode，对齐 dsh Minimal / sdk-minimal 工具契约）。

模型只看到 2 个工具：
  1. 持久 Shell：Linux/macOS 名 ``bash``，Windows 名 ``pwsh``
     （优先 pwsh.exe，未安装则用 Windows PowerShell 5.1 powershell.exe）。
     会话内 cd / 环境变量保持，默认单命令超时 300s，超时杀进程树并在下次自动重启 shell。
  2. ``str_replace_editor``：``view / create / str_replace / insert / undo_edit``。
     纯 Python 读写实现：不弹 diff 弹窗、不跑 LSP/py_detect、不触发外部进程。

同时保证：
  - 系统提示词默认只有 ``You are a helpful software engineer assistant.``
    （可用 LIX_SYSTEM_PROMPT 覆盖）；不注入 AGENT_RULES / 工具地图 / 记忆 / LSP / Skills。
  - 除这 2 个工具外，FC、JSON 文本兜底、内置 memory/scheduler、外部 MCP 工具一律拒绝执行。
  - 不加载业务插件、Skills、MCP server、LSP server，启动零外部副作用。
"""
from __future__ import annotations

import os

import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple

from lix_core.tool_result import ToolResult, ErrorCode

SHELL_TOOL_NAME = "pwsh" if os.name == "nt" else "bash"
EDITOR_TOOL_NAME = "str_replace_editor"
DEFAULT_TIMEOUT = 300
MAX_OUTPUT_CHARS = 30000

TRUTHY = ("1", "true", "yes", "on")

_SYSTEM_PROMPT_DEFAULT = "You are a helpful software engineer assistant."
_lock_minimal = threading.Lock()
_state: Dict[str, Optional["_MinimalRuntime"]] = {"runtime": None}


def is_minimal_enabled() -> bool:
    """极简模式是否开启（环境变量 LIX_MINIMAL=1 / LIX_PROFILE=minimal / CLI 参数）。"""
    for key in ("LIX_MINIMAL",):
        if str(os.environ.get(key, "")).strip().lower() in TRUTHY:
            return True
    if str(os.environ.get("LIX_PROFILE", "")).strip().lower() in ("minimal", "sdk-minimal"):
        return True
    argv = sys.argv or []
    for i, a in enumerate(argv):
        if a == "--minimal":
            return True
        if a in ("--profile", "-p-profile") and i + 1 < len(argv):
            if str(argv[i + 1]).strip().lower() in ("minimal", "sdk-minimal"):
                return True
        if a.startswith("--profile="):
            if a.split("=", 1)[1].strip().lower() in ("minimal", "sdk-minimal"):
                return True
    return False


def allowed_tool_names() -> frozenset:
    return frozenset({SHELL_TOOL_NAME, EDITOR_TOOL_NAME})


def minimal_system_prompt() -> str:
    return os.environ.get("LIX_SYSTEM_PROMPT") or _SYSTEM_PROMPT_DEFAULT


def minimal_tool_block_message(tool_name: str) -> str:
    return (
        f"极简模式（minimal mode）下不可用工具 '{tool_name}'。"
        f"当前仅提供 {SHELL_TOOL_NAME}（Shell 命令执行）与 {EDITOR_TOOL_NAME}"
        "（文件查看/创建/字符串替换/插入/撤销）。请只用这两个工具完成任务。"
    )


# ══════════════════════════════════════════════════════════════════
#  持久 Shell
# ══════════════════════════════════════════════════════════════════

def _shell_launch_spec() -> Tuple[List[str], Optional[str], str]:
    """返回 (argv, exe_path_for_diag, kind)。kind: 'bash' | 'powershell'。"""
    if os.name != "nt":
        bash_path = shutil.which("bash") or "/bin/bash"
        return [bash_path, "--noprofile", "--norc"], bash_path, "bash"
    pwsh = shutil.which("pwsh")
    if pwsh:
        return [pwsh, "-NoLogo", "-NoProfile", "-Command", "-"], pwsh, "powershell"
    ps = shutil.which("powershell") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return [ps, "-NoLogo", "-NoProfile", "-Command", "-"], ps, "powershell"


_PS_DRIVER = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ProgressPreference = 'SilentlyContinue'
[Console]::Out.WriteLine('__LIX_READY__')
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $sp = $line.IndexOf(' ')
    if ($sp -lt 1) { continue }
    $tok = $line.Substring(0, $sp)
    $b64 = $line.Substring($sp + 1)
    try { $code = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64)) }
    catch { [Console]::Out.WriteLine('base64 decode error'); [Console]::Out.WriteLine('__LIX_DONE_' + $tok + '_1'); [Console]::Out.Flush(); continue }
    $rc = 0
    $global:LASTEXITCODE = 0
    try { Invoke-Expression $code | Out-Default } catch { [Console]::Out.WriteLine('[error] ' + $_.Exception.Message); $rc = 1 }
    if (-not $? -and $rc -eq 0) { $rc = 1 }
    if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) { $rc = $LASTEXITCODE }
    [Console]::Out.WriteLine("`n__LIX_DONE_" + $tok + "_" + $rc)
    [Console]::Out.Flush()
}
"""

_BASH_DRIVER = r"""
export PS1='' PS2=''
if locale -a 2>/dev/null | grep -qi '^C\.UTF-8$\|^C\.utf8$'; then
  export LC_ALL=C.UTF-8
else
  export LC_ALL=en_US.UTF-8
fi
printf '__LIX_READY__\n'
while IFS= read -r __line; do
  __tok="${__line%% *}"
  __b64="${__line#* }"
  __code="$(printf '%s' "$__b64" | base64 -d 2>/dev/null || printf '%s' "$__b64" | base64 -D 2>/dev/null)"
  eval "$__code" 2>&1
  __rc=$?
  printf '\n__LIX_DONE_%s_%d\n' "$__tok" "$__rc"
done
"""


class _ShellSession:
    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self.cond = threading.Condition()
        self.lines: List[str] = []
        self.eof = False


class PersistentShell:
    """跨命令保持 cwd / 环境变量的持久 shell。

    二进制管道写入（规避 Windows text=True 自动把 \\n 转 \\r\\n 导致 bash 命令尾部带 \\r），
    命令统一 base64 编码成单行交给常驻驱动循环 eval/Invoke-Expression，多行/heredoc 均安全；
    每条命令带独立 token 标记，读线程按行解码到独立 session，超时杀进程树后下次自动重启。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sess: Optional[_ShellSession] = None
        self.exe_path, self.kind = self._resolve_exe()

    @staticmethod
    def _resolve_exe() -> Tuple[str, str]:
        if os.name != "nt":
            b = shutil.which("bash") or "/bin/bash"
            return b, "bash"
        pwsh = shutil.which("pwsh")
        if pwsh:
            return pwsh, "powershell"
        ps = shutil.which("powershell") or os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        return ps, "powershell"

    def _spawn(self) -> None:
        import base64
        env = os.environ.copy()
        if os.name != "nt":
            env.setdefault("LANG", "C.UTF-8")
        if self.kind == "bash":
            argv = [self.exe_path, "--noprofile", "--norc", "-c", _BASH_DRIVER]
        else:
            enc = base64.b64encode(_PS_DRIVER.encode("utf-16-le")).decode("ascii")
            argv = [self.exe_path, "-NoLogo", "-NoProfile", "-OutputFormat", "Text",
                    "-EncodedCommand", enc]
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=os.getcwd(),
            env=env,
            bufsize=0,
            # POSIX 下必须独立 session/进程组，否则超时 killpg 会连同 Lix 主进程一起杀掉
            start_new_session=(os.name != "nt"),
        )
        sess = _ShellSession(proc)
        self._sess = sess
        threading.Thread(target=self._read_loop, args=(sess,), daemon=True).start()
        deadline = time.monotonic() + 20.0
        with sess.cond:
            while time.monotonic() < deadline:
                if any("__LIX_READY__" in ln for ln in sess.lines):
                    sess.lines = []
                    return
                if sess.eof:
                    raise RuntimeError(f"持久 shell 启动失败 ({self.exe_path})")
                sess.cond.wait(timeout=0.1)
        self._kill_tree()
        raise RuntimeError(f"持久 shell 启动超时 ({self.exe_path})")

    @staticmethod
    def _read_loop(sess: _ShellSession) -> None:
        buf = b""
        try:
            while True:
                chunk = sess.proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    text = raw.decode("utf-8", "replace").rstrip("\r")
                    with sess.cond:
                        sess.lines.append(text + "\n")
                        sess.cond.notify_all()
            if buf:
                with sess.cond:
                    sess.lines.append(buf.decode("utf-8", "replace"))
                    sess.cond.notify_all()
        except Exception:
            pass
        finally:
            with sess.cond:
                sess.eof = True
                sess.cond.notify_all()

    def _kill_tree(self) -> None:
        sess = self._sess
        self._sess = None
        proc = sess.proc if sess else None
        if proc is None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True, timeout=10,
                )
            else:
                try:
                    pgid = os.getpgid(proc.pid)
                    if pgid != os.getpgrp():
                        os.killpg(pgid, signal.SIGKILL)
                    else:
                        proc.kill()
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            self._kill_tree()

    def run(self, command: str, timeout: float = DEFAULT_TIMEOUT) -> Tuple[str, int]:
        """执行命令，返回 (合并输出, exit_code)。超时抛 TimeoutError（携带部分输出）。"""
        import base64
        with self._lock:
            if self._sess is None or self._sess.proc.poll() is not None:
                self._kill_tree()
                self._spawn()
            sess = self._sess
            proc = sess.proc
            token = uuid.uuid4().hex[:12]
            marker = f"__LIX_DONE_{token}_"
            b64_cmd = base64.b64encode(command.encode("utf-8")).decode("ascii")
            with sess.cond:
                sess.lines = []
            try:
                proc.stdin.write((token + " " + b64_cmd + "\n").encode("ascii"))
                proc.stdin.flush()
            except Exception as e:
                self._kill_tree()
                raise RuntimeError(f"Shell 管道断开: {e}") from e

            deadline = time.monotonic() + max(1.0, float(timeout))
            timed_out = False
            broken = False
            matched: Optional[str] = None
            collected: List[str] = []
            with sess.cond:
                while True:
                    found_idx = None
                    for i, ln in enumerate(sess.lines):
                        if marker in ln:
                            found_idx = i
                            matched = ln.strip()
                            break
                    if found_idx is not None:
                        collected = sess.lines[:found_idx]
                        break
                    now = time.monotonic()
                    if now >= deadline:
                        partial = "".join(sess.lines)
                        timed_out = True
                        break
                    if sess.eof:
                        collected = list(sess.lines)
                        broken = True
                        break
                    sess.cond.wait(timeout=min(0.2, max(0.01, deadline - now)))

            if timed_out:
                self._kill_tree()  # 在 sess.cond 外杀进程，避免读线程收尾抢锁
                raise TimeoutError(partial)
            broken_rc = 1
            if broken:
                # 命令含 exit 等终止了当前 shell：无结束标记，取进程真实退出码并清掉旧会话
                try:
                    rc_proc = proc.wait(timeout=5)
                    if rc_proc is not None and rc_proc != 0:
                        broken_rc = rc_proc if rc_proc > 0 else (128 + abs(rc_proc))
                except Exception:
                    pass
                self._kill_tree()

            out = "".join(collected).replace("\r\n", "\n").replace("\r", "\n")
            rc = 0
            if matched:
                m = re.search(re.escape(marker) + r"(\d+)", matched)
                if m:
                    rc = int(m.group(1))
            elif broken:
                rc = broken_rc
            else:
                rc = 1
            out = out.strip("\n")
            if broken:
                note = (f"[持久 shell 会话已退出 (exit code={rc})，已自动重置；"
                        f"之前的目录与环境变量已失效，下条命令将开启新会话]")
                out = (out + "\n" + note) if out else note
            if len(out) > MAX_OUTPUT_CHARS:
                head = MAX_OUTPUT_CHARS // 2
                tail_keep = MAX_OUTPUT_CHARS - head
                out = (out[:head] + f"\n\n... [输出过长已截断，共 {len(out)} 字符] ...\n\n"
                       + out[-tail_keep:])
            return out, rc


# ══════════════════════════════════════════════════════════════════
#  str_replace_editor（纯 Python，无弹窗 / LSP / 外部检查进程）
# ══════════════════════════════════════════════════════════════════

def _norm_path(p: str) -> str:
    return os.path.abspath(os.path.expanduser(str(p or "").strip()))


def _read_text(fp: str) -> Tuple[str, bool]:
    """返回 (内容统一 LF, 原文件是否 CRLF)。优先 UTF-8，失败退回 GBK/系统编码。"""
    with open(fp, "rb") as f:
        raw = f.read()
    crlf = b"\r\n" in raw
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = raw.decode(enc)
            if enc == "utf-8-sig":
                pass
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        text = raw.decode("utf-8", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, crlf


def _write_text(fp: str, text: str, crlf: bool = False) -> None:
    parent = os.path.dirname(fp)
    if parent:
        os.makedirs(parent, exist_ok=True)
    data = text.replace("\r\n", "\n").replace("\r", "\n")
    if crlf:
        data = data.replace("\n", "\r\n")
    with open(fp, "wb") as f:
        f.write(data.encode("utf-8"))


class StringReplaceEditor:
    def __init__(self) -> None:
        # path -> list of previous contents (None 表示该文件原本不存在)
        self._undo: Dict[str, List[Optional[str]]] = {}
        self._lock = threading.Lock()

    def handle(self, args: dict) -> ToolResult:
        cmd = str(args.get("command") or "").strip().lower()
        path_raw = args.get("path")
        if not cmd:
            return ToolResult.fail("缺少参数: command（view/create/str_replace/insert/undo_edit）",
                                   ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        if not path_raw or not str(path_raw).strip():
            return ToolResult.fail("缺少参数: path", ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        fp = _norm_path(path_raw)
        with self._lock:
            try:
                if cmd == "view":
                    return self._view(fp, args.get("view_range"))
                if cmd == "create":
                    return self._create(fp, args.get("file_text"))
                if cmd == "str_replace":
                    return self._str_replace(fp, args.get("old_str"), args.get("new_str"))
                if cmd == "insert":
                    return self._insert(fp, args.get("insert_line"), args.get("new_str"))
                if cmd == "undo_edit":
                    return self._undo_edit(fp)
                return ToolResult.fail(
                    f"未知 command: '{cmd}'。支持: view, create, str_replace, insert, undo_edit",
                    ErrorCode.UNSUPPORTED_OP, tool_name=EDITOR_TOOL_NAME)
            except Exception as e:
                return ToolResult.fail(f"编辑器异常: {e}", ErrorCode.EXEC_FAILED,
                                       tool_name=EDITOR_TOOL_NAME)

    def _push_undo(self, fp: str) -> None:
        prev = None
        if os.path.isfile(fp):
            prev, _ = _read_text(fp)
        self._undo.setdefault(fp, []).append(prev)

    def _view(self, fp: str, view_range) -> ToolResult:
        if not os.path.exists(fp):
            return ToolResult.fail(f"Error: The path {fp} does not exist. Please provide a valid path.",
                                   ErrorCode.NOT_FOUND, tool_name=EDITOR_TOOL_NAME)
        if os.path.isdir(fp):
            entries: List[str] = []
            base_depth = fp.rstrip(os.sep).count(os.sep)
            try:
                for root, dirs, files in os.walk(fp):
                    depth = root.rstrip(os.sep).count(os.sep) - base_depth
                    dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
                    if depth >= 2:
                        dirs[:] = []
                    for d in dirs:
                        entries.append(os.path.join(root, d) + "/")
                    if depth < 2:
                        for fn in sorted(files):
                            if not fn.startswith("."):
                                entries.append(os.path.join(root, fn))
            except Exception as e:
                return ToolResult.fail(f"Error listing directory {fp}: {e}",
                                       ErrorCode.EXEC_FAILED, tool_name=EDITOR_TOOL_NAME)
            body = "\n".join([f"{fp}/"] + sorted(entries))
            return ToolResult.ok(f"Here's the files and directories up to 2 levels deep in {fp}, "
                                 f"excluding hidden items:\n{body}", tool_name=EDITOR_TOOL_NAME)

        text, _ = _read_text(fp)
        lines = text.split("\n")
        # split('\n') 在末尾换行时多出一个空元素，展示时对齐真实行数
        if lines and lines[-1] == "" and text.endswith("\n"):
            lines = lines[:-1]
        start, end = 1, len(lines)
        if view_range is not None:
            if (not isinstance(view_range, (list, tuple))) or len(view_range) != 2:
                return ToolResult.fail("Error: view_range must be a list of two integers [start, end] (-1 for end of file).",
                                       ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
            try:
                s, e = int(view_range[0]), int(view_range[1])
            except (TypeError, ValueError):
                return ToolResult.fail("Error: view_range values must be integers.",
                                       ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
            if s < 1 or e == 0 or e < -1 or (e != -1 and e < s) or (e != -1 and e > len(lines)) or s > max(1, len(lines)):
                return ToolResult.fail(
                    f"Error: Invalid `view_range` parameter: {view_range}. "
                    f"It should be [start_line, end_line] with 1 <= start_line <= end_line <= {len(lines)} (or -1).",
                    ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
            start = s
            end = len(lines) if e == -1 else e
        numbered = [f"{i + 1:6d}\t{lines[i]}" for i in range(start - 1, min(end, len(lines)))]
        body = "\n".join(numbered)
        return ToolResult.ok(f"Here's the result of running `cat -n` on {fp}:\n{body}\n",
                             tool_name=EDITOR_TOOL_NAME)

    def _create(self, fp: str, file_text) -> ToolResult:
        if file_text is None:
            return ToolResult.fail("Error: Parameter `file_text` is required for `create`.",
                                   ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        if os.path.exists(fp):
            return ToolResult.fail(f"Error: File already exists at: {fp}. Cannot overwrite files using command `create`.",
                                   ErrorCode.EXEC_FAILED, tool_name=EDITOR_TOOL_NAME)
        self._push_undo(fp)
        _write_text(fp, str(file_text))
        return ToolResult.ok(f"File created successfully at: {fp}", tool_name=EDITOR_TOOL_NAME)

    def _str_replace(self, fp: str, old_str, new_str) -> ToolResult:
        if old_str is None or str(old_str) == "":
            return ToolResult.fail("Error: Parameter `old_str` is required for `str_replace` and must be non-empty.",
                                   ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        if not os.path.isfile(fp):
            return ToolResult.fail(f"Error: No such file: {fp}", ErrorCode.NOT_FOUND,
                                   tool_name=EDITOR_TOOL_NAME)
        new_str = "" if new_str is None else str(new_str)
        old_str = str(old_str).replace("\r\n", "\n")
        new_str = new_str.replace("\r\n", "\n")
        text, crlf = _read_text(fp)
        count = text.count(old_str)
        if count == 0:
            return ToolResult.fail(
                f"Error: No replacement was performed, old_str `{old_str[:120]}` did not appear verbatim in {fp}.",
                ErrorCode.EXEC_FAILED, tool_name=EDITOR_TOOL_NAME)
        if count > 1:
            occurrences = []
            pos = 0
            while True:
                idx = text.find(old_str, pos)
                if idx < 0:
                    break
                occurrences.append(text[:idx].count("\n") + 1)
                pos = idx + 1
            return ToolResult.fail(
                f"Error: No replacement was performed. Multiple occurrences of old_str `{old_str[:120]}` "
                f"in lines {occurrences}. Please ensure it is unique.",
                ErrorCode.EXEC_FAILED, tool_name=EDITOR_TOOL_NAME)
        self._push_undo(fp)
        _write_text(fp, text.replace(old_str, new_str, 1), crlf=crlf)
        return ToolResult.ok(f"The file {fp} has been edited successfully.", tool_name=EDITOR_TOOL_NAME)

    def _insert(self, fp: str, insert_line, new_str) -> ToolResult:
        if not os.path.isfile(fp):
            return ToolResult.fail(f"Error: No such file: {fp}", ErrorCode.NOT_FOUND,
                                   tool_name=EDITOR_TOOL_NAME)
        try:
            line_no = int(insert_line)
        except (TypeError, ValueError):
            return ToolResult.fail("Error: Parameter `insert_line` must be an integer (0 means insert at the beginning).",
                                   ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        if new_str is None:
            return ToolResult.fail("Error: Parameter `new_str` is required for `insert`.",
                                   ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        text, crlf = _read_text(fp)
        lines = text.split("\n")
        if lines and lines[-1] == "" and text.endswith("\n"):
            lines = lines[:-1]
        if line_no < 0 or line_no > len(lines):
            return ToolResult.fail(
                f"Error: Invalid `insert_line` parameter: {line_no}. It should be within 0 and {len(lines)}.",
                ErrorCode.INVALID_ARGS, tool_name=EDITOR_TOOL_NAME)
        self._push_undo(fp)
        ins = str(new_str).replace("\r\n", "\n").split("\n")
        # 末行插入时保持文件末尾换行习惯
        new_lines = lines[:line_no] + ins + lines[line_no:]
        out_text = "\n".join(new_lines)
        if text.endswith("\n"):
            out_text += "\n"
        _write_text(fp, out_text, crlf=crlf)
        return ToolResult.ok(f"The file {fp} has been edited successfully.", tool_name=EDITOR_TOOL_NAME)

    def _undo_edit(self, fp: str) -> ToolResult:
        stack = self._undo.get(fp)
        if not stack:
            return ToolResult.fail(f"Error: No edit history found for {fp} to undo.",
                                   ErrorCode.EXEC_FAILED, tool_name=EDITOR_TOOL_NAME)
        prev = stack.pop()
        if prev is None:
            if os.path.isfile(fp):
                os.remove(fp)
            return ToolResult.ok(f"Undid creation of file: {fp}", tool_name=EDITOR_TOOL_NAME)
        _, crlf = _read_text(fp) if os.path.isfile(fp) else ("", False)
        _write_text(fp, prev, crlf=crlf)
        return ToolResult.ok(f"Last edit to {fp} undone successfully.", tool_name=EDITOR_TOOL_NAME)


# ══════════════════════════════════════════════════════════════════
#  工具定义与挂载
# ══════════════════════════════════════════════════════════════════

def shell_mcp_definition() -> Dict:
    shell_label = "PowerShell" if SHELL_TOOL_NAME == "pwsh" else "Bash"
    return {
        "name": SHELL_TOOL_NAME,
        "description": (
            f"执行 {shell_label} 命令。会话持久（cd 与环境变量跨命令保留），"
            "stdout/stderr 合并返回。非交互执行，不要启动等待用户输入的程序。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "要执行的完整 shell 命令（支持多行、管道、重定向）",
                },
                "timeout": {
                    "type": "integer",
                    "description": f"超时秒数，默认 {DEFAULT_TIMEOUT} 秒",
                    "default": DEFAULT_TIMEOUT,
                },
            },
            "required": ["command"],
        },
    }


def editor_mcp_definition() -> Dict:
    return {
        "name": EDITOR_TOOL_NAME,
        "description": (
            "字符串替换编辑器。支持 view（查看文件 cat -n 行号或目录树/指定行范围）、"
            "create（新建文件）、str_replace（唯一精确替换）、insert（按行插入）、undo_edit（撤销上次编辑）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "enum": ["view", "create", "str_replace", "insert", "undo_edit"],
                    "description": "操作命令",
                },
                "path": {
                    "type": "string",
                    "description": "绝对或相对文件/目录路径",
                },
                "file_text": {
                    "type": "string",
                    "description": "create 时必填：新文件内容（可为空字符串）",
                },
                "old_str": {
                    "type": "string",
                    "description": "str_replace 时必填：要被替换的唯一原文（含缩进）",
                },
                "new_str": {
                    "type": "string",
                    "description": "str_replace 时为替换后的文本（空串表示删除）；insert 时为插入文本",
                },
                "insert_line": {
                    "type": "integer",
                    "description": "insert 时必填：在该行号之后插入（0 表示插到文件开头）",
                },
                "view_range": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "view 可选：[起始行, 结束行]，起始从 1 开始，结束 -1 表示到文件末尾",
                },
            },
            "required": ["command", "path"],
        },
    }


class MinimalRuntime:
    """极简模式共享运行时（每个 UnifiedToolManager 实例挂一套，shell 会话随管理器关闭清理）。"""

    def __init__(self) -> None:
        self.shell = PersistentShell()
        self.editor = StringReplaceEditor()

    def exec_shell(self, args: dict) -> ToolResult:
        command = str(args.get("command") or "").strip()
        if not command:
            return ToolResult.fail("缺少参数: command（不能为空）",
                                   ErrorCode.INVALID_ARGS, tool_name=SHELL_TOOL_NAME)
        raw_timeout = args.get("timeout", DEFAULT_TIMEOUT)
        try:
            timeout = float(raw_timeout) if raw_timeout not in (None, "") else DEFAULT_TIMEOUT
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        timeout = max(1.0, min(timeout, 3600.0))
        try:
            out, rc = self.shell.run(command, timeout=timeout)
        except TimeoutError as e:
            partial = str(e).strip("\n")
            msg = (f"命令超时（{int(timeout)}s）已终止，持久 shell 会话已重启"
                   "（注意：工作目录已重置为初始目录，需要时请重新 cd）。")
            if partial:
                msg += f"\n超时前部分输出:\n{partial}"
            return ToolResult.fail(msg, ErrorCode.TIMEOUT, tool_name=SHELL_TOOL_NAME)
        except Exception as e:
            return ToolResult.fail(f"Shell 执行异常: {e}", ErrorCode.EXEC_FAILED,
                                   tool_name=SHELL_TOOL_NAME)
        body = out if out else "命令执行完成（无输出）"
        if rc != 0:
            body += f"\n[exit code: {rc}]"
            return ToolResult.fail(body, ErrorCode.EXEC_FAILED, tool_name=SHELL_TOOL_NAME)
        return ToolResult.ok(body, tool_name=SHELL_TOOL_NAME)


def get_runtime(mgr=None) -> MinimalRuntime:
    """挂在 UnifiedToolManager 实例上的运行时，避免跨实例串 shell cwd。"""
    if mgr is not None:
        rt = getattr(mgr, "_minimal_runtime", None)
        if rt is None:
            rt = MinimalRuntime()
            mgr._minimal_runtime = rt
        return rt
    global _runtime_singleton
    with _lock_minimal:
        rt = _state.get("runtime")
        if rt is None:
            rt = MinimalRuntime()
            _state["runtime"] = rt
        return rt


def register_minimal_tools(mgr) -> None:
    """把 2 个极简工具注册进 UnifiedToolManager，跳过其余一切加载。"""
    rt = get_runtime(mgr)
    shell_def = shell_mcp_definition()
    editor_def = editor_mcp_definition()

    def _shell_handler(call_kwargs=None, **kw):
        args = dict(call_kwargs or {}) if isinstance(call_kwargs, dict) else {}
        args.update(kw)
        return rt.exec_shell(args)

    def _editor_handler(call_kwargs=None, **kw):
        args = dict(call_kwargs or {}) if isinstance(call_kwargs, dict) else {}
        args.update(kw)
        return rt.editor.handle(args)

    mgr._tools.clear()
    mgr._protocol_map.clear()
    mgr._tools[SHELL_TOOL_NAME] = {
        "name": SHELL_TOOL_NAME,
        "description": shell_def["description"],
        "keywords": ["shell", "bash", "命令"],
        "usage": "",
        "handler": _shell_handler,
        "protocol": "minimal",
        "format": "python",
        "instance": None,
        "mcp_definition": shell_def,
        "tool_definition": {"type": "function", "function": {
            "name": SHELL_TOOL_NAME, "description": shell_def["description"],
            "parameters": shell_def["inputSchema"]}},
        "anthropic_definition": None,
    }
    mgr._tools[EDITOR_TOOL_NAME] = {
        "name": EDITOR_TOOL_NAME,
        "description": editor_def["description"],
        "keywords": ["edit", "file", "editor"],
        "usage": "",
        "handler": _editor_handler,
        "protocol": "minimal",
        "format": "python",
        "instance": None,
        "mcp_definition": editor_def,
        "tool_definition": {"type": "function", "function": {
            "name": EDITOR_TOOL_NAME, "description": editor_def["description"],
            "parameters": editor_def["inputSchema"]}},
        "anthropic_definition": None,
    }
    mgr._protocol_map[SHELL_TOOL_NAME] = "minimal"
    mgr._protocol_map[EDITOR_TOOL_NAME] = "minimal"
    mgr._mcp_tools_cache = None

    orig_shutdown = mgr.shutdown

    def _minimal_shutdown():
        rt.shell.close()
        orig_shutdown()

    mgr.shutdown = _minimal_shutdown
