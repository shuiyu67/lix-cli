"""工作区（按工作目录隔离会话历史）回归测试。

覆盖:
1. 路径编码 slug 稳定且唯一，不同目录不共库。
2. /chat 的解析：序号、目录名、绝对路径、slug。
3. 切换工作区的副作用：chdir、换库、清会话、清压缩摘要。
4. 旧版单库 chat_history/conversations.db 首次运行并入当前工作区。
"""
import os
import sqlite3
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from xcli_core.cli_history import HistoryMixin  # noqa: E402
from xcli_core.workspace import WorkspaceManager, encode_slug  # noqa: E402


class _FakeMemory:
    def __init__(self):
        self.chat_dir = ""
        self.compressed_blobs = []


class _StubCLI(HistoryMixin):
    """最小 CLI 桩：只装 HistoryMixin 需要的那几个属性。"""

    def __init__(self, root):
        self.project_root = root
        self.chat_root = os.path.join(root, "chat_history")
        os.makedirs(self.chat_root, exist_ok=True)
        self.workspace_manager = WorkspaceManager(os.path.join(self.chat_root, "projects"))
        self.chat_history_dir = self.chat_root
        self.shared_conversation_history = []
        self.current_engine = None
        self.memory_manager = _FakeMemory()
        self._bind_workspace(root, adopt_legacy=True)

    def _set_shared_conversation_history(self):
        pass


@pytest.fixture
def cli(tmp_path):
    cwd0 = os.getcwd()
    stub = _StubCLI(str(tmp_path))
    try:
        yield stub
    finally:
        os.chdir(cwd0)


def test_slug_stable_and_unique(tmp_path):
    a = str(tmp_path / "ProjA")
    b = str(tmp_path / "ProjB")
    assert encode_slug(a) == encode_slug(a)
    assert encode_slug(a) != encode_slug(b)
    # 非法字符被替换，路径不出现在目录名里
    assert "/" not in encode_slug(a) and "\\" not in encode_slug(a)
    assert ":" not in encode_slug(a)


def test_register_and_list(tmp_path):
    wm = WorkspaceManager(str(tmp_path / "projects"))
    a = tmp_path / "alpha"
    b = tmp_path / "beta"
    a.mkdir()
    b.mkdir()
    sa = wm.register(str(a))
    sb = wm.register(str(b))
    rows = wm.list_workspaces()
    assert {r["slug"] for r in rows} == {sa, sb}
    assert all(r["exists"] for r in rows)


def test_each_workspace_has_own_db(tmp_path):
    wm = WorkspaceManager(str(tmp_path / "projects"))
    a = tmp_path / "alpha"
    b = tmp_path / "beta"
    a.mkdir()
    b.mkdir()
    sa = wm.register(str(a))
    sb = wm.register(str(b))
    assert wm.db_path(sa) != wm.db_path(sb)
    assert os.path.isdir(os.path.dirname(wm.db_path(sa)))


def test_switch_changes_cwd_and_db(cli, tmp_path):
    target = tmp_path / "workdir"
    target.mkdir()
    old_db = cli.chat_history_dir
    path, err = cli.switch_workspace(str(target))
    assert err is None, err
    assert os.path.samefile(os.getcwd(), str(target))
    assert cli.chat_history_dir != old_db
    assert os.path.isdir(cli.chat_history_dir)


def test_switch_clears_history_and_summary(cli, tmp_path):
    cli.shared_conversation_history = [{"role": "user", "content": "旧会话"}]
    cli.memory_manager.compressed_blobs.append("[上下文压缩] 旧摘要")
    target = tmp_path / "another"
    target.mkdir()
    cli.switch_workspace(str(target))
    assert cli.shared_conversation_history == []
    assert cli.memory_manager.compressed_blobs == []


def test_switch_same_dir_is_noop(cli):
    before_db = cli.chat_history_dir
    cli.shared_conversation_history = [{"role": "user", "content": "保留"}]
    path, err = cli.switch_workspace(os.getcwd())
    assert err is None
    assert cli.chat_history_dir == before_db
    assert len(cli.shared_conversation_history) == 1


def test_switch_unknown_returns_error(cli):
    path, err = cli.switch_workspace("绝对不存在的目录zzz")
    assert path is None
    assert "未找到工作区" in err


def test_resolve_by_index_and_basename(cli, tmp_path):
    target = tmp_path / "by-name"
    target.mkdir()
    cli.switch_workspace(str(target))
    rows = cli.workspace_manager.list_workspaces()
    # 序号解析
    assert cli.workspace_manager.resolve("1")["path"] == rows[0]["path"]
    # 目录名解析
    assert cli.workspace_manager.resolve("by-name")["path"] == os.path.abspath(str(target))


def test_legacy_db_adopted(tmp_path):
    """旧版单一库应并入当前工作区，而不是被丢弃"""
    root = tmp_path / "proj"
    chat_root = root / "chat_history"
    chat_root.mkdir(parents=True)
    legacy = chat_root / "conversations.db"
    conn = sqlite3.connect(str(legacy))
    conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO sessions(id) VALUES('old-1')")
    conn.commit()
    conn.close()

    work = root / "workspace"
    work.mkdir()
    wm = WorkspaceManager(str(chat_root / "projects"))
    slug = wm.register(str(work))
    assert wm.adopt_legacy_db(str(legacy), slug) is True
    assert not legacy.exists()
    assert os.path.exists(wm.db_path(slug))
    # 不覆盖已存在的目标库
    assert wm.adopt_legacy_db(str(legacy), slug) is False


def test_format_workspace_list_marks_current(cli, tmp_path):
    target = tmp_path / "marked"
    target.mkdir()
    cli.switch_workspace(str(target))
    lines = "\n".join(cli.format_workspace_list())
    assert str(target) in lines
    assert "*" in lines
    assert "/chat" in lines
