"""Lix Link SQLite 持久化（任务表、事件表、结果去重表、结果重投队列）。"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({"SUCCEEDED", "FAILED", "TIMEOUT", "CANCELLED", "REJECTED"})

_TASK_COLS = (
    "root_task_id", "parent_task_id", "origin_device", "source_device", "target_device",
    "hop_chain_json", "report_to_json", "direction", "status", "progress", "stage",
    "message", "prompt_summary", "result_json", "created_at", "updated_at", "finished_at",
    "idempotency_key",
)


def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["hop_chain"] = json.loads(d.get("hop_chain_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        d["hop_chain"] = []
    try:
        d["report_to"] = json.loads(d.get("report_to_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        d["report_to"] = []
    result_obj = None
    if d.get("result_json"):
        try:
            result_obj = json.loads(d["result_json"])
        except (json.JSONDecodeError, TypeError) as exc:
            logger.warning("任务 result_json 解析失败 task_id=%s: %s", d.get("task_id"), exc)
    d["result"] = result_obj
    return d


class Store:
    """线程安全的 SQLite 存储（WAL + RLock，允许跨线程读写）。"""

    def __init__(self, db_path: str):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._init_schema()
        self._jsonl_path = os.path.join(os.path.dirname(self.db_path), "events.jsonl")
        self._jsonl_lock = threading.Lock()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                root_task_id TEXT,
                parent_task_id TEXT,
                origin_device TEXT,
                source_device TEXT,
                target_device TEXT,
                hop_chain_json TEXT,
                report_to_json TEXT,
                direction TEXT,
                status TEXT,
                progress REAL DEFAULT 0,
                stage TEXT,
                message TEXT,
                prompt_summary TEXT,
                result_json TEXT,
                created_at REAL,
                updated_at REAL,
                finished_at REAL,
                idempotency_key TEXT UNIQUE
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_root ON tasks(root_task_id);
            CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
            CREATE TABLE IF NOT EXISTS events (
                task_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                status TEXT,
                progress REAL,
                stage TEXT,
                message TEXT,
                ts REAL,
                PRIMARY KEY (task_id, seq)
            );
            CREATE TABLE IF NOT EXISTS results (
                result_id TEXT PRIMARY KEY,
                task_id TEXT,
                ts REAL,
                payload_json TEXT
            );
            CREATE TABLE IF NOT EXISTS pending_results (
                delivery_id TEXT PRIMARY KEY,
                result_id TEXT,
                task_id TEXT,
                target_device TEXT,
                file_path TEXT,
                created_at REAL,
                next_attempt_at REAL,
                last_attempt_at REAL,
                attempts INTEGER DEFAULT 0,
                acked INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_pending_due ON pending_results(acked, next_attempt_at);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except sqlite3.Error as exc:
                logger.warning("关闭 SQLite 失败: %s", exc)

    def _ensure_open_locked(self) -> None:
        if self._closed or self._conn is None:
            self._conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._init_schema()
            self._closed = False

    def _execute(self, sql: str, params: tuple = ()):
        with self._lock:
            self._ensure_open_locked()
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _append_jsonl(self, record: Dict[str, Any]) -> None:
        try:
            with self._jsonl_lock:
                with open(self._jsonl_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning("写事件 JSONL 失败: %s", exc)

    def create_task(self, **fields: Any) -> bool:
        """插入新任务；若 task_id 或 idempotency_key 冲突返回 False（幂等）。"""
        now = time.time()
        fields.setdefault("created_at", now)
        fields.setdefault("updated_at", now)
        fields.setdefault("progress", 0.0)
        fields.setdefault("direction", "in")
        fields.setdefault("status", "CREATED")
        cols = [k for k in fields.keys() if k == "task_id" or k in _TASK_COLS]
        if "task_id" not in cols:
            raise ValueError("create_task 需要 task_id")
        placeholders = ", ".join("?" for _ in cols)
        sql = f"INSERT OR IGNORE INTO tasks ({', '.join(cols)}) VALUES ({placeholders})"
        values = tuple(fields[c] for c in cols)
        try:
            cur = self._execute(sql, values)
            return cur.rowcount > 0
        except sqlite3.Error as exc:
            logger.error("create_task 失败: %s", exc)
            raise

    def update_task(self, task_id: str, **fields: Any) -> None:
        clean = {k: v for k, v in fields.items() if k in _TASK_COLS}
        if not clean:
            return
        clean["updated_at"] = time.time()
        assignments = ", ".join(f"{k} = ?" for k in clean)
        values = list(clean.values()) + [task_id]
        try:
            self._execute(f"UPDATE tasks SET {assignments} WHERE task_id = ?", tuple(values))
        except sqlite3.Error as exc:
            logger.error("update_task 失败 task_id=%s: %s", task_id, exc)
            raise

    def get_task(self, task_id: str, with_events: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._ensure_open_locked()
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        d = _row_to_task(row)
        if with_events:
            d["events"] = self.list_events(task_id)
        return d

    def get_task_by_idempotency(self, key: str) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        with self._lock:
            self._ensure_open_locked()
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE idempotency_key = ? LIMIT 1", (key,)
            ).fetchone()
        return _row_to_task(row) if row is not None else None

    def list_tasks(self, limit: int = 200, direction: Optional[str] = None,
                   status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM tasks"
        clauses, params = [], []
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            self._ensure_open_locked()
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_task(r) for r in rows]

    def add_event(self, task_id: str, seq: int, status: str, progress: float = 0.0,
                  stage: str = "", message: str = "", ts: Optional[float] = None) -> bool:
        ts_val = float(time.time() if ts is None else ts)
        try:
            with self._lock:
                self._ensure_open_locked()
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO events (task_id, seq, status, progress, stage, message, ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (task_id, int(seq), str(status), float(progress or 0.0), stage or "", message or "", ts_val),
                )
                self._conn.commit()
                inserted = cur.rowcount > 0
            if inserted:
                self._append_jsonl({
                    "task_id": task_id, "seq": int(seq), "status": str(status),
                    "progress": float(progress or 0.0), "stage": stage or "",
                    "message": message or "", "ts": ts_val,
                })
            return inserted
        except sqlite3.Error as exc:
            logger.error("add_event 失败 task_id=%s seq=%s: %s", task_id, seq, exc)
            raise

    def next_event_seq(self, task_id: str) -> int:
        with self._lock:
            self._ensure_open_locked()
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS nxt FROM events WHERE task_id = ?", (task_id,)
            ).fetchone()
        return int(row["nxt"] if row else 1)

    def list_events(self, task_id: str, since_seq: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            self._ensure_open_locked()
            rows = self._conn.execute(
                "SELECT task_id, seq, status, progress, stage, message, ts FROM events "
                "WHERE task_id = ? AND seq > ? ORDER BY seq ASC",
                (task_id, int(since_seq)),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_result(self, result_id: str, task_id: str, payload: Dict[str, Any]) -> bool:
        try:
            with self._lock:
                self._ensure_open_locked()
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO results (result_id, task_id, ts, payload_json) VALUES (?, ?, ?, ?)",
                    (result_id, task_id, time.time(), json.dumps(payload, ensure_ascii=False)),
                )
                self._conn.commit()
                return cur.rowcount > 0
        except sqlite3.Error as exc:
            logger.error("add_result 失败 result_id=%s: %s", result_id, exc)
            raise

    def has_result(self, result_id: str) -> bool:
        with self._lock:
            self._ensure_open_locked()
            row = self._conn.execute("SELECT 1 FROM results WHERE result_id = ?", (result_id,)).fetchone()
        return row is not None

    def get_result_by_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._ensure_open_locked()
            row = self._conn.execute(
                "SELECT payload_json FROM results WHERE task_id = ? ORDER BY ts DESC LIMIT 1", (task_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["payload_json"])
        except json.JSONDecodeError as exc:
            logger.warning("解析结果去重表 payload 失败: %s", exc)
            return None

    # ── 结果持久重投队列（at-least-once）──

    def enqueue_pending_result(self, delivery_id: str, result_id: str, task_id: str,
                               target_device: str, file_path: str) -> None:
        now = time.time()
        try:
            self._execute(
                "INSERT OR IGNORE INTO pending_results "
                "(delivery_id, result_id, task_id, target_device, file_path, created_at, next_attempt_at, attempts, acked) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
                (delivery_id, result_id, task_id, target_device, file_path, now, now),
            )
        except sqlite3.Error as exc:
            logger.error("enqueue_pending_result 失败: %s", exc)
            raise

    def due_pending_results(self, now: Optional[float] = None, limit: int = 50) -> List[Dict[str, Any]]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._ensure_open_locked()
            rows = self._conn.execute(
                "SELECT * FROM pending_results WHERE acked = 0 AND next_attempt_at <= ? "
                "ORDER BY created_at ASC LIMIT ?",
                (ts, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_pending_results(self, include_acked: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM pending_results" + ("" if include_acked else " WHERE acked = 0")
        with self._lock:
            self._ensure_open_locked()
            rows = self._conn.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def note_pending_attempt(self, delivery_id: str, next_attempt_at: float) -> None:
        self._execute(
            "UPDATE pending_results SET last_attempt_at = ?, attempts = attempts + 1, next_attempt_at = ? "
            "WHERE delivery_id = ?",
            (time.time(), float(next_attempt_at), delivery_id),
        )

    def touch_all_pending_due(self) -> None:
        self._execute("UPDATE pending_results SET next_attempt_at = ? WHERE acked = 0", (time.time(),))

    def ack_pending_results(self, result_id: str, sender: Optional[str] = None) -> List[str]:
        """确认收到某 result_id 的 ACK（可按来源设备精确匹配），清理落盘副本，返回清理文件路径。"""
        with self._lock:
            self._ensure_open_locked()
            if sender:
                rows = self._conn.execute(
                    "SELECT delivery_id, file_path FROM pending_results WHERE result_id = ? AND target_device = ? AND acked = 0",
                    (result_id, sender),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT delivery_id, file_path FROM pending_results WHERE result_id = ? AND acked = 0",
                    (result_id,),
                ).fetchall()
            removed = []
            if rows:
                ids = [r["delivery_id"] for r in rows]
                self._conn.executemany(
                    "UPDATE pending_results SET acked = 1 WHERE delivery_id = ?",
                    [(i,) for i in ids],
                )
                self._conn.commit()
                for r in rows:
                    fp = r["file_path"]
                    if fp and os.path.isfile(fp):
                        try:
                            os.unlink(fp)
                            removed.append(fp)
                        except OSError as exc:
                            logger.warning("删除已确认重投文件失败 %s: %s", fp, exc)
            return removed

    def ack_pending_for_task(self, task_id: str, sender: Optional[str] = None) -> None:
        with self._lock:
            self._ensure_open_locked()
            if sender:
                self._conn.execute(
                    "UPDATE pending_results SET acked = 1 WHERE task_id = ? AND target_device = ?",
                    (task_id, sender),
                )
            else:
                self._conn.execute(
                    "UPDATE pending_results SET acked = 1 WHERE task_id = ?", (task_id,)
                )
            self._conn.commit()

    def recover_interrupted(self) -> List[str]:
        """节点启动时把上次进程退出遗留的非终态入站任务标记为 FAILED（可查询、不悬挂）。"""
        now = time.time()
        with self._lock:
            self._ensure_open_locked()
            rows = self._conn.execute(
                "SELECT task_id FROM tasks WHERE direction = 'in' AND status IN "
                "('CREATED', 'QUEUED', 'ACCEPTED', 'RUNNING', 'REPORTING')"
            ).fetchall()
            ids = [r["task_id"] for r in rows]
            if ids:
                self._conn.execute(
                    "UPDATE tasks SET status = 'FAILED', message = 'interrupted by node restart', "
                    "finished_at = ?, updated_at = ? WHERE direction = 'in' AND status IN "
                    "('CREATED', 'QUEUED', 'ACCEPTED', 'RUNNING', 'REPORTING')",
                    (now, now),
                )
                self._conn.commit()
        for tid in ids:
            self._append_jsonl({"task_id": tid, "status": "FAILED", "message": "interrupted by restart", "ts": now})
        return ids
