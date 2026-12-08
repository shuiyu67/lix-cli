import os
import time

from colorama import Fore, Style
from .session import SessionManager
from .cli_display import emit


class HistoryMixin:
    """聊天记录管理相关方法（含 opencode 式会话持久化 /resume）"""

    # 旧 /chat save|list|open（SQLite 快照）已移除：
    # 会话历史改为按工作目录隔离（见 workspace.py），/chat 现在是工作区选择器。

    # ── opencode 式会话（自动持久化 + /resume） ──

    def init_session_manager(self):
        """初始化会话管理器与当前会话状态。在 chat_history_dir 就绪后调用。"""
        self.session_manager = SessionManager(self.chat_history_dir)
        self.current_session = None  # 首轮对话时惰性创建

    # ── 工作区（按工作目录隔离会话历史） ──

    def _bind_workspace(self, path, adopt_legacy=False):
        """把会话库绑定到某个工作目录，返回 slug。不做 chdir。"""
        abs_path = os.path.abspath(path)
        wm = self.workspace_manager
        slug = wm.register(abs_path)
        if adopt_legacy:
            # 旧版单一库 chat_history/conversations.db 首次运行时并入当前工作区
            wm.adopt_legacy_db(os.path.join(self.chat_root, "conversations.db"), slug)
        entry = dict(wm.get(slug) or {})
        entry["slug"] = slug
        self.active_workspace = entry
        self.chat_history_dir = wm.db_dir(slug)
        self.init_session_manager()
        mm = getattr(self, "memory_manager", None)
        if mm is not None:
            mm.chat_dir = self.chat_history_dir
        return slug

    def switch_workspace(self, token):
        """切换工作目录 + 会话库。返回 (path, error)。"""
        wm = getattr(self, "workspace_manager", None)
        if wm is None:
            return None, "工作区管理器未初始化"
        entry = wm.resolve(token)
        if not entry:
            return None, f"未找到工作区: {token}（用 /chat 查看列表）"
        path = entry.get("path") or ""
        if not os.path.isdir(path):
            return None, f"目录不存在: {path}"
        if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.getcwd()):
            return path, None  # 已在目标目录，避免无谓清空上下文
        try:
            os.chdir(path)
        except OSError as e:
            return None, f"切换目录失败: {e}"
        os.environ["PWD"] = path

        self._bind_workspace(path, adopt_legacy=False)
        # 换工作区等于换项目：旧会话与压缩摘要不能带过来
        self.current_session = None
        self.shared_conversation_history = []
        self._set_shared_conversation_history()
        mm = getattr(self, "memory_manager", None)
        if mm is not None:
            try:
                mm.compressed_blobs.clear()
            except AttributeError:
                pass
        engine = getattr(self, "current_engine", None)
        if engine is not None:
            try:
                engine.last_prompt_tokens = None
            except AttributeError:
                pass
        return path, None

    def format_workspace_list(self):
        """渲染工作区列表文本（CLI 与 TUI 共用）。"""
        wm = getattr(self, "workspace_manager", None)
        if wm is None:
            return ["工作区管理器未初始化"]
        rows = wm.list_workspaces()
        if not rows:
            return ["还没有任何工作区记录，用 /chat new <目录路径> 建一个"]
        cur = os.path.normcase(os.getcwd())
        lines = [f"当前目录: {os.getcwd()}"]
        lines.append(f"可用工作区 ({len(rows)} 个，按最近使用排序):")
        for i, r in enumerate(rows, 1):
            mark = "*" if os.path.normcase(r["path"]) == cur else " "
            flag = "" if r["exists"] else "  [目录已不存在]"
            lines.append(
                f"  {i}.{mark} {r['path']}    {r['sessions']} 会话    "
                f"{r.get('last_active', '')[-8:]}{flag}"
            )
        lines.append("用法: /chat <序号|路径|目录名> 切换 · /chat new <路径> 新建")
        return lines

    def handle_chat_command(self, args):
        """/chat 命令：列出、切换、新建工作区。"""
        raw = (args or "").strip()
        if not raw:
            for line in self.format_workspace_list():
                emit(self, line)
            return
        if raw.startswith("new "):
            target = raw[4:].strip().strip('"').strip("'")
            if not target:
                emit(self, f"{Fore.RED}用法: /chat new <目录路径>{Style.RESET_ALL}")
                return
            path = os.path.abspath(os.path.expanduser(target))
            try:
                os.makedirs(path, exist_ok=True)
            except OSError as e:
                emit(self, f"{Fore.RED}创建目录失败: {e}{Style.RESET_ALL}")
                return
            self.switch_workspace(path)
            emit(self, f"{Fore.GREEN}已切到新工作区: {path}{Style.RESET_ALL}")
            emit(self, f"{Fore.CYAN}会话库: {self.chat_history_dir}{Style.RESET_ALL}")
            return
        path, err = self.switch_workspace(raw)
        if err:
            emit(self, f"{Fore.RED}{err}{Style.RESET_ALL}")
            return
        emit(self, f"{Fore.GREEN}已切换工作区: {path}{Style.RESET_ALL}")
        emit(self, f"{Fore.CYAN}会话库: {self.chat_history_dir}{Style.RESET_ALL}")
        count = 0
        try:
            count = len(self.session_manager.list_sessions())
        except Exception:
            pass
        emit(self, f"{Fore.CYAN}该工作区有 {count} 个历史会话，用 /resume 恢复{Style.RESET_ALL}")

    def _autosave_session(self):
        """每轮对话后调用：把当前会话落盘（首轮自动建会话）。"""
        if not getattr(self, 'shared_conversation_history', None):
            return
        if not hasattr(self, 'session_manager'):
            return
        engine = getattr(self.current_engine, 'name', None) if self.current_engine else None
        model = getattr(self, 'current_model', None)
        try:
            if self.current_session is None:
                self.current_session = self.session_manager.new_session(engine=engine, model=model)
            self.session_manager.save(
                self.current_session, self.shared_conversation_history,
                engine=engine, model=model,
            )
        except Exception:
            pass  # 自动保存失败不应中断对话

    def handle_resume_command(self, args):
        """/resume 命令：列出或恢复历史会话。"""
        args = (args or "").strip()
        if not hasattr(self, 'session_manager'):
            self.init_session_manager()
        if args == 'new':
            self.current_session = None
            emit(self, f"{Fore.GREEN}已开始新会话（下一轮对话自动创建）{Style.RESET_ALL}")
            return
        sessions = self.session_manager.list_sessions()
        if not sessions:
            emit(self, f"{Fore.YELLOW}没有可恢复的会话{Style.RESET_ALL}")
            return
        if not args:
            emit(self, f"{Fore.GREEN}已保存的会话 (按时间倒序):{Style.RESET_ALL}")
            for i, s in enumerate(sessions, 1):
                line = f"{Fore.GREEN}{i}. {s.id}{Style.RESET_ALL}  {s.title}"
                meta = f"   {s.updated_at}  {s.engine or '-'}/{s.model or '-'}  {s.msg_count} 条"
                emit(self, line + f"{Fore.CYAN}{meta}{Style.RESET_ALL}")
            emit(self, f"{Fore.CYAN}用法: /resume <序号或ID> 恢复 · /resume new 开新会话{Style.RESET_ALL}")
            return
        s = self.session_manager.load(args)
        if s is None:
            emit(self, f"{Fore.RED}未找到会话: {args}{Style.RESET_ALL}")
            return
        self.shared_conversation_history = list(s.messages)
        self.current_session = s
        self._set_shared_conversation_history()
        emit(self, f"{Fore.GREEN}已恢复会话: {s.id}{Style.RESET_ALL}")
        emit(self, f"{Fore.CYAN}标题: {s.title} · {s.msg_count} 条记录 · 引擎 {s.engine or '-'}/{s.model or '-'}{Style.RESET_ALL}")
        cur = getattr(self.current_engine, 'name', None) if self.current_engine else None
        if s.engine and cur and cur != s.engine:
            emit(self, f"{Fore.YELLOW}提示: 当前引擎为 {cur}，可用 /engine switch {s.engine} 切回该会话的引擎{Style.RESET_ALL}")
