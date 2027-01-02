"""
文件管理器插件 - 文件系统操作
聚焦文件系统操作，代码编辑交给 code_editor
"""
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import List


# ── 跨平台路径归一化 ──────────────────────────────────────────────
# 模型常给出 Linux/Mac 风格绝对路径（如 /home/<user>/Desktop、
# /Users/<user>/Desktop、/root/Desktop）。在 Windows 下 os.path.abspath 会
# 错误地拼成 C:\home\user\Desktop。这里把这类路径映射到当前用户家目录
# 对应位置；Linux/Mac 下这些路径本身合法，原样保留。
_HOME_OR_USER_RE = re.compile(r'^/(?:home|Users)/[^/]+(/.*)?$')
_ROOT_RE = re.compile(r'^/root(/.*)?$')


def _resolve_cross_platform_path(path: str) -> str:
    """把模型给出的路径归一化到当前平台后再转绝对路径。

    结尾统一走 realpath：Windows 的 8.3 短名（ADMINI~1、PROGRA~1）会被展开成
    真实长名。回执里如果照抄短名，模型下一轮会拿短名当"正确路径"继续用，
    而短名在别的 shell / 别的进程里未必能解析（实测 8.3 短名在部分工具里
    直接失败），也没有可读性。
    """
    if os.name == 'nt' and path:
        p = path.replace('\\', '/')
        m = _HOME_OR_USER_RE.match(p)
        if m:
            rest = (m.group(1) or '').lstrip('/')
            path = os.path.join(os.path.expanduser('~'), rest)
        else:
            m = _ROOT_RE.match(p)
            if m:
                rest = (m.group(1) or '').lstrip('/')
                path = os.path.join(os.path.expanduser('~'), rest)
    return os.path.realpath(os.path.abspath(path))

# 添加项目根目录到 path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lix_core.tool_result import ToolResult, ErrorCode
from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """文件管理器 - 文件和目录的增删改查

    协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
    """

    _SUPPORTED = ("list", "read", "write", "append", "copy", "move",
                  "delete", "search", "info", "mkdir")

    def __init__(self):
        super().__init__()
        self.name = "file_manager"
        self.description = "文件管理器 - 文件和目录的创建、读写、复制、移动、删除、搜索"
        self.tags = ["文件", "目录", "管理", "file", "复制", "删除", "搜索", "mkdir",
                     "读取", "写入", "移动", "重命名", "grep", "find", "查找", "代码搜索", "搜代码"]
        self.usage = """文件管理器
参数:
  operation     list / read / write / append / copy / move / delete / search / grep / find / info / mkdir
  path          目标路径（search 默认当前目录，可传目录或单个文件）
  query         search 的内容关键词（推荐）或正则（配合 regex=true）
  pattern       find 时按文件名匹配（如 *.py）；search 时含 * ? 作文件名过滤，否则作内容关键词
  file_pattern  search 时可选文件名过滤（如 *.py），与 query 搭配缩小范围
  content       write/append 写入内容；search 时也可作内容关键词
  destination   copy / move 目标路径
  regex         search 是否正则匹配（默认 false）；ignore_case 默认 true；limit 默认 50

示例:
  按内容搜代码: {"operation": "search", "path": ".", "query": "def hello", "file_pattern": "*.py"}
  正则搜代码:   {"operation": "grep", "path": "src", "query": "class \\w+Error", "regex": true}
  按文件名找:   {"operation": "find", "path": ".", "pattern": "*.py"} 或 {"operation": "search", "pattern": "*.py"}
  读文件:       {"operation": "read", "path": "a.py"}
"""

    def _auto_lsp_check(self, filepath: str) -> str:
        """写/改文件后自动让已连接的语言服务器(pylsp 等)重新诊断该文件。

        诊断结果缓存进 LSP 管理器的 _workspace_diag，由 get_lsp_context()
        在下一轮静默注入模型上下文；仅在有问题时返回一行提示。
        无对应 server / 文件干净时静默跳过。
        """
        manager = None
        try:
            cli = self.cli
            utm = getattr(cli, 'liugin_manager', None)
            if utm is not None:
                manager = getattr(utm, '_lsp_manager', None)
        except Exception:
            manager = None
        if manager is None:
            return ""
        try:
            diag_text = manager.diagnostics(filepath, wait=1.5)
        except Exception:
            return ""
        if not diag_text or "没有为" in diag_text:
            return ""
        if "无诊断" in diag_text:
            return ""
        first = diag_text.splitlines()[0] if diag_text else ""
        return f"\n  LSP 诊断: {first}"

    def get_tool_info(self):
        return {
            "name": "file_manager",
            "description": "文件管理器 - 文件和目录的创建、读写、复制、移动、删除、搜索",
            "keywords": ["文件", "目录", "管理", "file", "复制", "删除", "搜索", "mkdir",
                         "读取", "写入", "移动", "重命名"],
            "usage": self.usage
        }

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["list", "read", "write", "append", "copy",
                             "move", "delete", "search", "grep", "find", "info", "mkdir"],
                    "description": (
                        "list=列出目录 / read=读取文件 / write=覆盖写入 / append=追加 / "
                        "copy=复制 / move=移动或重命名 / delete=删除 / "
                        "search=搜索（默认搜内容，也支持文件名） / grep=按内容搜代码 / find=按文件名搜文件 / "
                        "info=详情 / mkdir=创建目录"
                    )
                },
                "path": {"type": "string", "description": "搜索目录或单个文件路径（默认当前目录 .）"},
                "query": {"type": "string", "description": "search/grep 专用：文件内容关键词或正则（最推荐的传参方式）"},
                "pattern": {"type": "string", "description": "search 时：含 * ? 视为文件名过滤（如 *.py），否则视为内容关键词；find 时强制为文件名模式"},
                "file_pattern": {"type": "string", "description": "search 时可选：文件名过滤通配符（如 *.py），与 query 内容关键词搭配使用"},
                "content": {"type": "string", "description": "write/append 为写入内容；search 时也可作为内容关键词（同 query）"},
                "regex": {"type": "boolean", "description": "search/grep 时是否按正则表达式匹配内容，默认 false", "default": False},
                "ignore_case": {"type": "boolean", "description": "search/grep 时是否忽略大小写，默认 true", "default": True},
                "limit": {"type": "integer", "description": "search/grep 最大返回条数，默认 50，最大 200", "default": 50},
                "destination": {"type": "string", "description": "目标路径（copy、move 必填）"},
                "recursive": {"type": "boolean", "description": "list 时递归展开子目录；delete 时递归删除", "default": False}
            },
            "required": ["operation"]
        }

    # 模型偶尔会把 operation 写成同义变体，这里做别名归一到枚举值
    _OP_ALIASES = {
        "write_file": "write", "create": "write", "save": "write", "create_file": "write",
        "list_dir": "list", "ls": "list", "dir": "list",
        "read_file": "read", "cat": "read",
        "append_file": "append",
        "copy_file": "copy", "cp": "copy",
        "move_file": "move", "mv": "move", "rename": "move",
        "rm": "delete", "remove": "delete", "del": "delete",
        "find": "search", "grep": "search",
        "stat": "info", "details": "info",
        "mkdirs": "mkdir", "create_dir": "mkdir", "new_dir": "mkdir",
    }

    def execute(self, **kwargs) -> SkillResult:
        """结构化执行入口：dict 直接映射成 _op_xxx 期望的 parts 列表。

        parts 是列表而不是拼接字符串，content 里的换行、引号、空格都不会被破坏。
        """
        try:
            operation = str(kwargs.get("operation", "") or "").strip().lower()
            if not operation:
                return ToolResult.missing("操作类型 operation")

            raw_operation = operation
            operation = self._OP_ALIASES.get(operation, operation)

            path = kwargs.get("path", "") or ""
            content = kwargs.get("content")
            destination = kwargs.get("destination", "") or ""
            pattern = kwargs.get("pattern", "") or ""
            recursive = bool(kwargs.get("recursive", False))

            parts: List[str] = []

            if operation in ("list", "read", "write", "append", "delete", "info", "mkdir"):
                parts = [path] if path else []
                if operation == "write" or operation == "append":
                    if content is None:
                        return ToolResult.missing("内容 content")
                    parts += ["-c", str(content)]
                elif operation == "read":
                    max_lines = kwargs.get("max_lines")
                    if max_lines:
                        parts += ["-n", str(max_lines)]
                elif operation == "list":
                    if pattern:
                        parts += ["-p", pattern]
                    if recursive:
                        parts.append("-r")
                elif operation == "delete":
                    if recursive:
                        parts.append("-r")

            elif operation in ("copy", "move"):
                parts = [path, destination]

            elif operation == "search":
                return self._do_search(
                    path=path,
                    pattern=pattern,
                    query=kwargs.get("query") or "",
                    content=content or "",
                    file_pattern=kwargs.get("file_pattern") or "",
                    regex=bool(kwargs.get("regex", False)),
                    ignore_case=bool(kwargs.get("ignore_case", True)),
                    limit=kwargs.get("limit") or 50,
                    force_mode="content" if raw_operation == "grep" else ("name" if raw_operation == "find" else ""),
                )

            else:
                # 前缀已经会加「不支持的操作」，这里写清收到了什么、有哪些可选
                return ToolResult.fail(
                    f"未知操作 '{operation}'。支持: " + ", ".join(self._SUPPORTED),
                    ErrorCode.UNSUPPORTED_OP)

            handlers = {
                "list": self._op_list,
                "read": self._op_read,
                "write": self._op_write,
                "append": self._op_append,
                "copy": self._op_copy,
                "move": self._op_move,
                "delete": self._op_delete,
                "search": self._op_search,
                "info": self._op_info,
                "mkdir": self._op_mkdir,
            }

            result = handlers[operation](parts)
            return self._to_skill_result(result)

        except Exception as e:
            return SkillResult(success=False, error=f"文件操作错误: {e}")

    @staticmethod
    def _to_skill_result(result) -> SkillResult:
        if isinstance(result, ToolResult):
            if result.success:
                return SkillResult(success=True, message=str(result.data or ""))
            return SkillResult(success=False, error=result.error_message or str(result))
        return SkillResult(success=True, message=str(result or ""))

    def _parse_args(self, args: str) -> List[str]:
        parts, current, in_quotes, qc = [], "", False, None
        for ch in args:
            if ch in ('"', "'") and not in_quotes:
                in_quotes, qc = True, ch
            elif ch == qc and in_quotes:
                in_quotes, qc = False, None
            elif ch == ' ' and not in_quotes:
                if current:
                    parts.append(current)
                    current = ""
            else:
                current += ch
        if current:
            parts.append(current)
        return parts

    def _op_list(self, args: List[str]):
        path, pattern, recursive = ".", None, False
        i = 0
        while i < len(args):
            if args[i] == "-p" and i + 1 < len(args):
                pattern = args[i + 1]; i += 1
            elif args[i] == "-r":
                recursive = True
            elif not args[i].startswith("-"):
                path = args[i]
            i += 1

        path = _resolve_cross_platform_path(path)
        if not os.path.isdir(path):
            return ToolResult.missing_path("目录", path)

        try:
            if recursive:
                return self._list_recursive(path, pattern)

            items = []
            for item in os.listdir(path):
                full = os.path.join(path, item)
                if pattern and not Path(item).match(pattern):
                    continue
                if os.path.isdir(full):
                    items.append(('dir', item, ''))
                else:
                    size = os.path.getsize(full)
                    size_str = f"{size/1024:.1f}KB" if size > 1024 else f"{size}B"
                    items.append(('file', item, size_str))

            items.sort(key=lambda x: (0 if x[0] == 'dir' else 1, x[1].lower()))
            dirs = sum(1 for x in items if x[0] == 'dir')
            files = len(items) - dirs

            result = [f"{path}", "─" * 50]
            for t, name, size in items[:100]:
                result.append(f"  {name}{'/' if t == 'dir' else f'  ({size})'}")
            if len(items) > 100:
                result.append(f"  ... 还有 {len(items) - 100} 项")
            result.append("─" * 50)
            result.append(f"共 {dirs} 个文件夹, {files} 个文件")
            return ToolResult.ok('\n'.join(result), tool_name="file_manager")
        except Exception as e:
            return ToolResult.fail(str(e), ErrorCode.EXEC_FAILED, tool_name="file_manager")

    def _list_recursive(self, path: str, pattern=None):
        """递归列目录。

        之前 list 收到 recursive=true 也只是忽略它，子目录只显示成一行，
        模型要看 tests/ 里的文件就得换 cmd_executor 跑 dir /s /b，多花一轮。
        """
        rows: List[str] = []
        dirs = files = 0
        truncated = False
        for root, subdirs, filenames in os.walk(path):
            subdirs.sort()
            filenames.sort()
            rel = os.path.relpath(root, path)
            depth = 0 if rel == "." else len(rel.split(os.sep))
            if rel != ".":
                # 目录按 depth 缩进、文件按 depth+1 缩进：这样文件和它的父目录
                # 差一级，同级的文件与子目录对齐。旧版目录写成 depth-1，结果是
                # 「文件比父目录深两格」，看起来像挂错了层级。
                rows.append(f"{'  ' * depth}{os.path.basename(root)}/")
                dirs += 1
            for fn in filenames:
                if pattern and not Path(fn).match(pattern):
                    continue
                full = os.path.join(root, fn)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                size_str = f"{size/1024:.1f}KB" if size > 1024 else f"{size}B"
                rows.append(f"{'  ' * (depth + 1)}{fn}  ({size_str})")
                files += 1
                if len(rows) >= 300:
                    truncated = True
                    break
            if truncated:
                break

        out = [f"{path}  (递归)", "─" * 50]
        out.extend(rows)
        if truncated:
            out.append("  ... 条目超过 300，已截断")
        out.append("─" * 50)
        out.append(f"共 {dirs} 个文件夹, {files} 个文件")
        return ToolResult.ok('\n'.join(out), tool_name="file_manager")

    def _op_read(self, args: List[str]):
        if not args:
            return ToolResult.missing("文件路径")
        file_path = _resolve_cross_platform_path(args[0])
        max_lines = None
        i = 1
        while i < len(args):
            if args[i] == "-n" and i + 1 < len(args):
                try:
                    max_lines = int(args[i + 1])
                except ValueError:
                    return ToolResult.fail("行数必须是整数", ErrorCode.INVALID_ARGS)
                i += 1
            i += 1

        if os.path.isdir(file_path):
            return ToolResult.fail(
                f"是目录，不能当文件读。看目录内容请用 list: {file_path}",
                ErrorCode.INVALID_ARGS)
        if not os.path.isfile(file_path):
            return ToolResult.missing_path("文件", file_path)

        # 统一读取入口：图片/音频/视频按模型能力开关直传多模态，未勾选则回文本说明。
        # 非媒体文件返回 None，继续走原有按行文本读取逻辑。
        from lix_core.multimodal import read_media
        media_text = read_media(file_path)
        if media_text is not None:
            return ToolResult.ok(media_text, tool_name="file_manager")

        size = os.path.getsize(file_path)
        if size > 10 * 1024 * 1024:
            return ToolResult.fail(f"文件过大 ({size/1024/1024:.1f}MB)，请用 -n 限制行数", ErrorCode.INVALID_ARGS)

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                if max_lines:
                    lines = []
                    total = 0
                    for i, line in enumerate(f):
                        total = i + 1
                        if i < max_lines:
                            lines.append(f"{i+1:4d} | {line.rstrip()}")
                    content = '\n'.join(lines)
                    header = f" {file_path} ({size}B, 前 {min(max_lines, total)}/{total} 行)"
                else:
                    all_lines = f.readlines()
                    content = '\n'.join(f"{i+1:4d} | {l.rstrip()}" for i, l in enumerate(all_lines))
                    header = f" {file_path} ({size}B, {len(all_lines)} 行)"

            return ToolResult.ok(f"{header}\n{'─' * 50}\n{content}", tool_name="file_manager")
        except UnicodeDecodeError:
            return ToolResult.fail("无法解码（可能是二进制文件）", ErrorCode.DECODE_ERROR)

    def _op_write(self, args: List[str]):
        if len(args) < 2:
            return ToolResult.fail("格式: write <文件> -c <内容>", ErrorCode.MISSING_ARGS)
        fp = _resolve_cross_platform_path(args[0])
        content = None
        i = 1
        while i < len(args):
            if args[i] == "-c" and i + 1 < len(args):
                content = args[i + 1]; i += 1
            i += 1
        if content is None:
            return ToolResult.missing("内容 (-c 参数)")
        if os.path.isdir(fp):
            return ToolResult.fail(f"目标是目录，不能当文件写: {fp}", ErrorCode.INVALID_ARGS)
        os.makedirs(os.path.dirname(fp) or ".", exist_ok=True)
        with open(fp, 'w', encoding='utf-8') as f:
            f.write(content)
        msg = f"已写入: {fp} ({len(content)} 字符)"
        lsp_hint = self._auto_lsp_check(fp)
        if lsp_hint:
            msg += lsp_hint
        return ToolResult.ok(msg, tool_name="file_manager")

    def _op_append(self, args: List[str]):
        if len(args) < 2:
            return ToolResult.fail("格式: append <文件> -c <内容>", ErrorCode.MISSING_ARGS)
        fp = _resolve_cross_platform_path(args[0])
        content = None
        i = 1
        while i < len(args):
            if args[i] == "-c" and i + 1 < len(args):
                content = args[i + 1]; i += 1
            i += 1
        if content is None:
            return ToolResult.missing("内容 (-c 参数)")
        if not os.path.isfile(fp):
            return ToolResult.missing_path("文件", fp)
        with open(fp, 'a', encoding='utf-8') as f:
            f.write(content)
        msg = f"已追加: {fp}"
        lsp_hint = self._auto_lsp_check(fp)
        if lsp_hint:
            msg += lsp_hint
        return ToolResult.ok(msg, tool_name="file_manager")

    def _op_copy(self, args: List[str]):
        if len(args) < 2:
            return ToolResult.missing("源和目标路径")
        src, dst = _resolve_cross_platform_path(args[0]), _resolve_cross_platform_path(args[1])
        if not os.path.exists(src):
            return ToolResult.missing_path("源文件", src)
        # 目标是已存在的目录时，文件会落到 <目录>/<源文件名> 下。
        # 回执只写目录名，模型会以为产物叫 dst，下一轮去读 dst 就读到目录了。
        if os.path.isdir(dst):
            dst = os.path.join(dst, os.path.basename(src))
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if os.path.isfile(src):
            shutil.copy2(src, dst)
        else:
            shutil.copytree(src, dst, dirs_exist_ok=True)
        return ToolResult.ok(f"已复制:\n  {src}\n  → {dst}", tool_name="file_manager")

    def _op_move(self, args: List[str]):
        if len(args) < 2:
            return ToolResult.missing("源和目标路径")
        src, dst = _resolve_cross_platform_path(args[0]), _resolve_cross_platform_path(args[1])
        if not os.path.exists(src):
            return ToolResult.missing_path("源文件", src)
        if os.path.isdir(dst):
            dst = os.path.join(dst, os.path.basename(src))
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        shutil.move(src, dst)
        return ToolResult.ok(f"已移动:\n  {src}\n  → {dst}", tool_name="file_manager")

    def _op_delete(self, args: List[str]):
        if not args:
            return ToolResult.missing("路径")
        path = _resolve_cross_platform_path(args[0])
        recursive = "-r" in args
        if not os.path.exists(path):
            return ToolResult.missing_path("路径", path)
        if os.path.isfile(path):
            os.remove(path)
            return ToolResult.ok(f"已删除文件: {path}", tool_name="file_manager")
        elif os.path.isdir(path):
            if recursive:
                shutil.rmtree(path)
                return ToolResult.ok(f"已删除目录: {path}", tool_name="file_manager")
            elif not os.listdir(path):
                os.rmdir(path)
                return ToolResult.ok(f"已删除空目录: {path}", tool_name="file_manager")
            else:
                return ToolResult.fail("目录不为空，用 -r 递归删除", ErrorCode.INVALID_ARGS)

    _SEARCH_SKIP_DIRS = {
        '.git', '.hg', '.svn', 'node_modules', '__pycache__', '.venv', 'venv',
        'env', '.idea', '.vscode', '.pytest_cache', '.mypy_cache', '.ruff_cache',
        'dist', 'build', '.next', '.tox', '.cache',
    }

    def _do_search(self, path="", pattern="", query="", content="", file_pattern="",
                   regex=False, ignore_case=True, limit=50, force_mode="") -> SkillResult:
        import fnmatch

        try:
            limit = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limit = 50

        root = _resolve_cross_platform_path(path or ".")
        if not os.path.exists(root):
            return ToolResult.missing_path("路径", root).to_skill_result() if hasattr(ToolResult.missing_path("路径", root), "to_skill_result") else self._to_skill_result(ToolResult.missing_path("路径", root))

        is_single_file = os.path.isfile(root)
        base_dir = os.path.dirname(root) if is_single_file else root

        pattern = (pattern or "").strip()
        query = (query or "").strip()
        content = (content or "") if content is not None else ""
        file_pattern = (file_pattern or "").strip()

        def has_glob(s_):
            return any(ch in s_ for ch in ("*", "?", "["))

        mode = force_mode  # "name" / "content" / ""
        content_term = ""
        name_pat = ""

        if mode == "content":
            content_term = query or content or pattern
            name_pat = file_pattern
        elif mode == "name":
            name_pat = pattern or query or file_pattern
        else:
            if query:
                mode = "content"
                content_term = query
                name_pat = file_pattern or (pattern if has_glob(pattern) else "")
            elif content:
                mode = "content"
                content_term = str(content)
                name_pat = file_pattern or pattern
            elif pattern and has_glob(pattern):
                mode = "name"
                name_pat = pattern
            elif pattern:
                # 无通配符的 pattern：先按内容关键词搜，搜不到再兜底按文件名搜
                mode = "smart"
                content_term = pattern
            else:
                # 无关键词：列出文件
                mode = "name"
                name_pat = file_pattern or "*"

        def name_match(fp):
            if not name_pat:
                return True
            fn = os.path.basename(fp)
            rel = os.path.relpath(fp, base_dir).replace("\\", "/")
            if has_glob(name_pat):
                return fnmatch.fnmatch(fn, name_pat) or fnmatch.fnmatch(rel, name_pat)
            return name_pat.lower() in fn.lower() or name_pat.lower() in rel.lower()

        # 收集候选文件
        candidates = []
        if is_single_file:
            if name_match(root):
                candidates.append(root)
        else:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in self._SEARCH_SKIP_DIRS and not d.startswith('.'))
                for fn in sorted(filenames):
                    if fn.startswith('.'):
                        continue
                    fp = os.path.join(dirpath, fn)
                    if name_match(fp):
                        candidates.append(fp)
            candidates.sort()

        # 文件名模式或纯列举直接输出
        if mode == "name":
            items = [os.path.relpath(fp, base_dir).replace("\\", "/") for fp in candidates]
            total = len(items)
            shown = items[:limit]
            if not total:
                return SkillResult(success=True, message=f"未找到匹配文件名 '{name_pat}' 的文件（搜索范围: {root}）")
            head = f"文件名匹配结果 ({total} 个" + (f"，仅显示前 {len(shown)} 个" if total > limit else "") + "):\n"
            return SkillResult(success=True, message=head + "\n".join(shown))

        # 内容匹配（mode in content / smart）
        content_results = []
        content_total = 0
        compiled = None
        regex_note = ""
        if regex and content_term:
            import re as _re
            try:
                compiled = _re.compile(content_term, _re.I if ignore_case else 0)
            except _re.error as e:
                regex_note = f"（正则无效已回退普通文本匹配: {e}）"
                compiled = None

        scanned_files = 0
        for fp in candidates:
            try:
                if os.path.getsize(fp) > 8 * 1024 * 1024:
                    continue
                with open(fp, 'rb') as fb:
                    head_bytes = fb.read(8192)
                    if b'\x00' in head_bytes:
                        continue
                    raw = head_bytes + fb.read()
                text = None
                for enc in ('utf-8-sig', 'utf-8', 'gbk'):
                    try:
                        text = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                if text is None:
                    text = raw.decode('utf-8', errors='replace')
            except (OSError, IOError):
                continue
            scanned_files += 1
            rel = os.path.relpath(fp, base_dir).replace("\\", "/")
            for lineno, line in enumerate(text.splitlines(), 1):
                if compiled is not None:
                    hit = bool(compiled.search(line))
                elif ignore_case:
                    hit = content_term.lower() in line.lower()
                else:
                    hit = content_term in line
                if hit:
                    content_total += 1
                    if len(content_results) < limit:
                        content_results.append(f"{rel}:{lineno}: {line.strip()[:140]}")

        if content_total > 0:
            head = (f"内容搜索结果 ({content_total} 处命中，显示 {len(content_results)} 条{regex_note}，"
                    f"关键词: {content_term!r}，搜索文件 {scanned_files} 个):\n")
            return SkillResult(success=True, message=head + "\n".join(content_results))

        if mode == "smart":
            # 内容零命中时兜底搜文件名包含
            fn_items = [os.path.relpath(fp, base_dir).replace("\\", "/")
                        for fp in candidates if content_term.lower() in os.path.basename(fp).lower()]
            if fn_items:
                shown = fn_items[:limit]
                return SkillResult(
                    success=True,
                    message=(f"文件内容未搜到 '{content_term}'；但找到 {len(fn_items)} 个文件名包含该词的文件"
                             f"（若要搜文件名请用 operation=find）：\n" + "\n".join(shown))
                )
            return SkillResult(
                success=True,
                message=(f"未找到匹配 '{content_term}'（已同时搜索文件内容和文件名，扫描 {scanned_files} 个文件，范围: {root}）。"
                         f"提示：可用 file_pattern='*.py' 限定文件类型，或用 regex=true 正则匹配。")
            )

        return SkillResult(
            success=True,
            message=(f"未找到包含 {content_term!r} 的内容（扫描 {scanned_files} 个文件{regex_note}，范围: {root}）。"
                     f"提示：可用 file_pattern 限定文件类型，或放宽关键词。")
        )

    def _op_search(self, args: List[str]):
        """命令行/旧调用兼容入口：目录 [-p 文件名] [-c 内容词]"""
        if not args:
            return ToolResult.missing("搜索目录")
        directory = args[0]
        pattern, content_search = "", ""
        i = 1
        while i < len(args):
            if args[i] == "-p" and i + 1 < len(args):
                pattern = args[i + 1]; i += 1
            elif args[i] == "-c" and i + 1 < len(args):
                content_search = args[i + 1]; i += 1
            i += 1
        res = self._do_search(path=directory, pattern=pattern, content=content_search)
        return ToolResult.ok(res.message, tool_name="file_manager") if res.success else ToolResult.fail(res.error or "搜索失败")

    def _op_info(self, args: List[str]):
        if not args:
            return ToolResult.missing("路径")
        path = _resolve_cross_platform_path(args[0])
        if not os.path.exists(path):
            return ToolResult.missing_path("路径", path)

        stat = os.stat(path)
        result = [
            f"路径: {path}",
            f"类型: {'目录' if os.path.isdir(path) else '文件'}",
            f"大小: {stat.st_size:,} 字节 ({stat.st_size/1024:.1f} KB)",
            f"修改: {datetime.fromtimestamp(stat.st_mtime):%Y-%m-%d %H:%M:%S}",
            f"访问: {datetime.fromtimestamp(stat.st_atime):%Y-%m-%d %H:%M:%S}",
        ]
        if os.path.isfile(path):
            ext = os.path.splitext(path)[1]
            result.append(f"扩展名: {ext or '无'}")
        return ToolResult.ok('\n'.join(result), tool_name="file_manager")

    def _op_mkdir(self, args: List[str]):
        if not args:
            return ToolResult.missing("目录路径")
        path = _resolve_cross_platform_path(args[0])
        if os.path.exists(path):
            return ToolResult.fail(f"已存在: {path}", ErrorCode.INVALID_ARGS)
        os.makedirs(path, exist_ok=True)
        return ToolResult.ok(f"已创建: {path}", tool_name="file_manager")
