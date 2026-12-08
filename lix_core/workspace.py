"""工作区（Workspace）—— 按真实目录隔离会话历史。

会话模型对齐 Claude Code：目录是主，历史是附庸。
切换工作目录 = 换一整套会话历史，历史库按工作目录编码成独立子目录：

    <project_root>/chat_history/projects/<slug>/conversations.db

slug 由工作目录绝对路径编码而来（非字母数字 → '-'），末尾追加路径哈希的
前 8 位保证唯一。原始路径与元信息记录在 projects/index.json，因此不依赖
从 slug 反解路径（Windows 上盘符与大小写会让反解不可靠）。

设计取舍：
  - index.json 是唯一事实来源，目录存在与否不影响列表展示（可标 missing）。
  - 不做任何递归删除；删除工作区仅从索引摘除，磁盘文件由用户自行处理。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from typing import Dict, List, Optional

SLUG_BODY_MAX = 96
INDEX_NAME = "index.json"


def _abs(path: str) -> str:
    return os.path.abspath(path)


def _key(path: str) -> str:
    """路径归一化用于比较（Windows 下大小写不敏感）。"""
    return os.path.normcase(_abs(path))


def encode_slug(path: str) -> str:
    """把工作目录绝对路径编码成安全的目录名。

    ``C:\\Users\\me\\proj`` → ``c-users-me-proj-1a2b3c4d``
    """
    raw = _abs(path)
    body = re.sub(r"[^0-9A-Za-z]+", "-", raw).strip("-").lower()
    if not body:
        body = "root"
    body = body[:SLUG_BODY_MAX]
    digest = hashlib.sha1(_key(raw).encode("utf-8")).hexdigest()[:8]
    return f"{body}-{digest}"


class WorkspaceManager:
    """工作区索引与历史库目录管理。"""

    def __init__(self, projects_root: str):
        self.projects_root = _abs(projects_root)
        os.makedirs(self.projects_root, exist_ok=True)
        self._index_path = os.path.join(self.projects_root, INDEX_NAME)
        self._index: Dict[str, dict] = self._load_index()

    # ── 索引读写 ──

    def _load_index(self) -> Dict[str, dict]:
        try:
            with open(self._index_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("workspaces")
            if isinstance(items, dict):
                return items
        except (OSError, ValueError):
            pass
        return {}

    def _save_index(self) -> None:
        payload = {"version": 1, "workspaces": self._index}
        tmp = self._index_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._index_path)
        except OSError:
            pass

    # ── 目录 ──

    def db_dir(self, slug: str) -> str:
        """返回某工作区的历史库目录，确保存在。"""
        path = os.path.join(self.projects_root, slug)
        os.makedirs(path, exist_ok=True)
        return path

    def db_path(self, slug: str) -> str:
        return os.path.join(self.db_dir(slug), "conversations.db")

    # ── 登记与查询 ──

    def register(self, path: str, title: str = "") -> str:
        """登记（或刷新）一个工作区，返回 slug。不切换当前目录。"""
        abs_path = _abs(path)
        slug = encode_slug(abs_path)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        entry = self._index.get(slug)
        if entry is None:
            entry = {
                "path": abs_path,
                "title": title or os.path.basename(abs_path.rstrip("\\/")) or abs_path,
                "created_at": now,
                "last_active": now,
            }
            self._index[slug] = entry
        else:
            entry["path"] = abs_path
            entry["last_active"] = now
            if title:
                entry["title"] = title
        self.db_dir(slug)  # 确保历史库目录存在
        self._save_index()
        return slug

    def find_by_path(self, path: str) -> Optional[str]:
        target = _key(path)
        for slug, entry in self._index.items():
            if _key(entry.get("path", "")) == target:
                return slug
        return None

    def get(self, slug: str) -> Optional[dict]:
        return self._index.get(slug)

    def current_slug(self, touch: bool = True) -> str:
        """当前进程 cwd 对应的工作区 slug（不存在则登记）。"""
        return self.register(os.getcwd()) if touch else (self.find_by_path(os.getcwd()) or "")

    def _session_count(self, slug: str) -> int:
        """会话数，口径与 SessionManager.list_sessions 一致。

        list_sessions 返回 sessions ∪ snapshots ∪ 遗留 JSON，这里必须跟着算，
        否则列表显示 0 会话、切进去却有历史，自相矛盾。
        """
        directory = os.path.join(self.projects_root, slug)
        total = 0
        db = os.path.join(directory, "conversations.db")
        if os.path.exists(db):
            try:
                conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.3)
                try:
                    for table in ("sessions", "snapshots"):
                        try:
                            row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                            total += int(row[0]) if row else 0
                        except sqlite3.Error:
                            pass
                finally:
                    conn.close()
            except sqlite3.Error:
                pass
        try:
            total += sum(1 for f in os.listdir(directory) if f.endswith(".json"))
        except OSError:
            pass
        return total

    def list_workspaces(self, with_count: bool = True) -> List[dict]:
        """按最后活跃时间倒序返回所有工作区。"""
        rows = []
        for slug, entry in self._index.items():
            path = entry.get("path", "")
            rows.append({
                "slug": slug,
                "path": path,
                "title": entry.get("title") or path,
                "created_at": entry.get("created_at", ""),
                "last_active": entry.get("last_active", ""),
                "exists": os.path.isdir(path) if path else False,
                "sessions": self._session_count(slug) if with_count else -1,
            })
        rows.sort(key=lambda r: r.get("last_active", ""), reverse=True)
        return rows

    def resolve(self, token: str) -> Optional[dict]:
        """把用户输入解析成工作区条目。

        支持：列表序号（1 起）、绝对/相对路径、slug（含唯一前缀）。
        返回 None 表示无法确定。
        """
        raw = (token or "").strip().strip('"').strip("'")
        if not raw:
            return None

        # 1) 序号
        if raw.isdigit():
            rows = self.list_workspaces(with_count=False)
            idx = int(raw) - 1
            if 0 <= idx < len(rows):
                return rows[idx]
            return None

        # 2) 已存在的目录（绝对路径 / 相对 cwd / ~ 展开）
        expanded = os.path.expanduser(raw)
        candidates = [expanded, os.path.join(os.getcwd(), expanded)]
        for cand in candidates:
            if os.path.isdir(cand):
                abs_cand = _abs(cand)
                slug = self.find_by_path(abs_cand) or self.register(abs_cand)
                entry = dict(self._index[slug])
                entry["slug"] = slug
                return entry

        # 3) slug 精确 / 唯一前缀
        if raw in self._index:
            entry = dict(self._index[raw])
            entry["slug"] = raw
            return entry
        prefix_hits = [s for s in self._index if s.startswith(raw.lower())]
        if len(prefix_hits) == 1:
            entry = dict(self._index[prefix_hits[0]])
            entry["slug"] = prefix_hits[0]
            return entry

        # 4) 路径末段（目录名）唯一匹配
        base_hits = [s for s, e in self._index.items()
                     if os.path.basename(e.get("path", "").rstrip("\\/")).lower() == raw.lower()]
        if len(base_hits) == 1:
            entry = dict(self._index[base_hits[0]])
            entry["slug"] = base_hits[0]
            return entry

        return None

    def forget(self, slug: str) -> bool:
        """仅从索引摘除，不删磁盘文件。"""
        if slug in self._index:
            self._index.pop(slug)
            self._save_index()
            return True
        return False

    # ── 旧库迁移 ──

    def adopt_legacy_db(self, legacy_db: str, slug: str) -> bool:
        """把旧版 chat_history/conversations.db 挪进当前工作区目录。

        仅在目标库不存在且旧库存在时执行，避免覆盖。
        """
        if not os.path.exists(legacy_db):
            return False
        target = os.path.join(self.db_dir(slug), "conversations.db")
        if os.path.exists(target):
            return False
        try:
            os.replace(legacy_db, target)
            for suffix in ("-wal", "-shm"):
                side = legacy_db + suffix
                if os.path.exists(side):
                    os.replace(side, target + suffix)
            return True
        except OSError:
            return False
