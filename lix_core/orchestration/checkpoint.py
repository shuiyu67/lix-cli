"""会话检查点与回退（C3，SPEC §7.5 / PRD C3）。

- 仅「通过机械验证（verdict.status == pass）」的角色状态可记为 checkpoint
- 不自动用旧失败日志修订，回退只恢复到已验证快照，不执行任何重跑
- 默认仅存会话内存；可选落盘 ~/.lix/team/sessions/<session_id>.jsonl（0600），
  内容仅含模型名/角色/裁定/产物摘要等非敏感字段，凭据与对话原文一律不落盘
- 持久化读取带 version 字段，不符拒绝读取不猜（§12 边界）
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

CHECKPOINT_VERSION = "lix.team.checkpoint/1"
SESSION_DIR = os.path.expanduser("~/.lix/team/sessions")


@dataclass
class Checkpoint:
    version: str
    checkpoint_id: str
    session_id: str
    created_at: float
    plan_revision: int
    verified_roles: List[str] = field(default_factory=list)
    artifacts: Dict[str, str] = field(default_factory=dict)
    models: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "checkpoint_id": self.checkpoint_id,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "plan_revision": self.plan_revision,
            "verified_roles": list(self.verified_roles),
            "artifacts": dict(self.artifacts),
            "models": list(self.models),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Optional["Checkpoint"]:
        if not isinstance(data, dict) or data.get("version") != CHECKPOINT_VERSION:
            return None  # 版本不符拒绝读取，不猜
        try:
            return cls(
                version=CHECKPOINT_VERSION,
                checkpoint_id=str(data["checkpoint_id"]),
                session_id=str(data["session_id"]),
                created_at=float(data["created_at"]),
                plan_revision=int(data.get("plan_revision", 0)),
                verified_roles=list(data.get("verified_roles") or []),
                artifacts=dict(data.get("artifacts") or {}),
                models=list(data.get("models") or []),
            )
        except (KeyError, TypeError, ValueError):
            return None


class CheckpointStore:
    def __init__(self, persist: bool = False, base_dir: Optional[str] = None):
        self.persist = bool(persist)
        self.base_dir = base_dir or SESSION_DIR
        self._items: List[Checkpoint] = []

    def _path(self, session_id: str) -> str:
        safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
        return os.path.join(self.base_dir, f"{safe or 'session'}.jsonl")

    def save(self, session_id: str, plan_revision: int, outcomes: List[Any]) -> Optional[Checkpoint]:
        """仅把通过机械验证的角色记为检查点；无通过项不创建。"""
        verified = [o for o in outcomes
                    if getattr(o, "status", "") == "done"
                    and getattr(o, "verdict", None) is not None
                    and getattr(o.verdict, "status", "") == "pass"]
        if not verified:
            return None
        cp = Checkpoint(
            version=CHECKPOINT_VERSION,
            checkpoint_id=f"cp-{int(time.time() * 1000)}-{len(self._items) + 1}",
            session_id=session_id,
            created_at=time.time(),
            plan_revision=plan_revision,
            verified_roles=[o.role_id for o in verified],
            artifacts={o.role_id: str(o.output)[:300] for o in verified},
            models=sorted({o.model for o in verified}),
        )
        self._items.append(cp)
        if self.persist:
            self._append_file(cp)
        return cp

    def _append_file(self, cp: Checkpoint) -> None:
        try:
            os.makedirs(self.base_dir, exist_ok=True)
            path = self._path(cp.session_id)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(cp.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass  # Windows 上权限位语义不同，尽力而为
        except OSError:
            # 落盘失败不影响内存检查点
            pass

    def list(self, session_id: str) -> List[Checkpoint]:
        items = [c for c in self._items if c.session_id == session_id]
        if self.persist:
            for c in self._load_file(session_id):
                if all(x.checkpoint_id != c.checkpoint_id for x in items):
                    items.append(c)
        return items

    def _load_file(self, session_id: str) -> List[Checkpoint]:
        path = self._path(session_id)
        if not os.path.isfile(path):
            return []
        out: List[Checkpoint] = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        cp = Checkpoint.from_dict(json.loads(line))
                    except ValueError:
                        continue  # 损坏行拒绝读取，不猜
                    if cp is not None and cp.session_id == session_id:
                        out.append(cp)
        except OSError:
            return []
        return out

    def latest(self, session_id: str) -> Optional[Checkpoint]:
        items = self.list(session_id)
        return items[-1] if items else None

    def rollback(self, checkpoint_id: str, session_id: Optional[str] = None) -> Optional[Checkpoint]:
        """回退到指定已验证快照；不自动重跑或拿旧失败日志修订。"""
        for cp in reversed(self._items):
            if cp.checkpoint_id == checkpoint_id and (session_id is None or cp.session_id == session_id):
                return cp
        for cp in reversed(self._load_file(session_id or "")):
            if cp.checkpoint_id == checkpoint_id:
                return cp
        return None
