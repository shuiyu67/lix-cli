"""角色 engine 池（D2/D4，SPEC §7.4）。

每角色独立 engine：按 (session_id, model_name) 缓存，凭据取自该模型注册表条目，
与 current_engine 无共享状态。/team off、会话结束、整体降级三条路径触发 dispose_all。
鉴权失败上抛 TEAM_ENGINE_AUTH_FAILED，不自动切到未授权模型。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Dict, Optional


class EngineAuthError(Exception):
    """角色 engine 鉴权失败，上抛给 Coordinator 走 fallback 链。"""
    def __init__(self, model_name: str, reason: str = "auth"):
        self.model_name = model_name
        self.reason = reason
        super().__init__(f"TEAM_ENGINE_AUTH_FAILED: {model_name} ({reason})")


@dataclass
class EngineProxy:
    """角色 engine 的代理：封装实际 engine 实例，便于 dispose 与状态查询。"""
    model_name: str
    engine: object
    created_at: float = field(default_factory=lambda: __import__("time").time())

    def current_model_name(self) -> str:
        try:
            return self.engine.current_model_name()
        except Exception:
            return self.model_name


class RoleEnginePool:
    def __init__(self, cli, max_models: int = 0):
        """max_models=0 表示无硬上限（DECISIONS #3），不淘汰。

        上限被显式设置时启用 LRU 淘汰，逐出前先 dispose。
        """
        self.cli = cli
        self.max_models = max_models
        self._session_id: str = ""
        self._engines: Dict[str, EngineProxy] = {}
        self._lock = threading.Lock()

    def set_session(self, session_id: str) -> None:
        self._session_id = session_id
        with self._lock:
            self._engines.clear()

    def _build_engine(self, model_name: str) -> EngineProxy:
        """从 model_registry 条目独立构造 engine，凭据只取该条目，禁止跨角色复制。

        引擎构造方式与主 CLI 一致：ModelConnection(name, entry) + cli 引用。
        """
        from .. import model_registry
        entry = model_registry.get_model(model_name)
        if entry is None:
            raise EngineAuthError(model_name, "no_registry_entry")
        from ..model_conn import ModelConnection
        conn = ModelConnection(entry.get("name", model_name), entry)
        conn.cli = self.cli
        conn.shared_conversation_history = []  # 角色历史独立，不共享主会话
        return EngineProxy(model_name=model_name, engine=conn)

    def acquire(self, model_name: str) -> EngineProxy:
        key = (self._session_id, model_name)
        with self._lock:
            if model_name in self._engines:
                return self._engines[model_name]
            proxy = self._build_engine(model_name)
            self._engines[model_name] = proxy
            if self.max_models > 0 and len(self._engines) > self.max_models:
                # LRU 淘汰：先 dispose 最旧
                oldest = next(iter(self._engines.values()))
                self._dispose_one(oldest)
                self._engines.pop(oldest.model_name, None)
            return proxy

    def _dispose_one(self, proxy: EngineProxy) -> None:
        try:
            fn = getattr(proxy.engine, "close", None) or getattr(proxy.engine, "dispose", None)
            if callable(fn):
                fn()
        except Exception:
            pass

    def dispose(self, model_name: str) -> None:
        with self._lock:
            proxy = self._engines.pop(model_name, None)
        if proxy:
            self._dispose_one(proxy)

    def dispose_all(self) -> None:
        """/team off / 会话结束 / 整体降级三路径：销毁全部角色 engine，之后不可复用。"""
        with self._lock:
            proxies = list(self._engines.values())
            self._engines.clear()
        for p in proxies:
            self._dispose_one(p)

    @property
    def active_models(self) -> list:
        with self._lock:
            return list(self._engines.keys())
