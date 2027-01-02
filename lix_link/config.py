"""Lix Link 节点配置（契约第 6、8 节）。"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

DEVICE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


def is_valid_device_name(name: Any) -> bool:
    return isinstance(name, str) and bool(DEVICE_NAME_RE.match(name))


def _parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


@dataclass
class LixLinkConfig:
    device_name: str = ""
    key: Optional[str] = None
    device_keys: Dict[str, str] = field(default_factory=dict)
    listen_host: str = "0.0.0.0"
    listen_port: Optional[int] = 9295
    server_url: Optional[str] = None
    peers: Dict[str, str] = field(default_factory=dict)
    mode: str = "auto"
    data_dir: Optional[str] = None
    max_concurrent: int = 2
    task_timeout_sec: int = 1800
    progress_interval_sec: float = 20.0
    exec_safe_mode: str = "off"
    allowed_senders: Optional[List[str]] = None
    max_hops: int = 8
    allow_cycles: bool = False
    return_max_file_mb: float = 16
    max_file_mb: float = 16
    max_total_files_mb: float = 48
    executor_mode: str = "subprocess"
    executor_command: Any = None
    network: str = "default"
    # 扩展可选字段（不改变契约字段默认值）
    allow_loopback: bool = False
    enable_control: bool = True
    config_file: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.device_name:
            self.device_name = os.environ.get("LIX_LINK_DEVICE_NAME") or (
                "node-" + re.sub(r"[^A-Za-z0-9_.-]", "-", os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "local")[:40]
            )
            if not is_valid_device_name(self.device_name):
                self.device_name = "node-local"
        if not is_valid_device_name(self.device_name):
            raise ValueError(f"非法设备名: {self.device_name!r}（需匹配 ^[A-Za-z0-9][A-Za-z0-9_.-]{{0,62}}$）")
        if self.mode not in ("auto", "direct", "relay"):
            raise ValueError(f"非法 mode: {self.mode!r}（可选 auto/direct/relay）")
        if self.executor_mode not in ("subprocess", "mock"):
            raise ValueError(f"非法 executor_mode: {self.executor_mode!r}（可选 subprocess/mock）")
        if self.exec_safe_mode not in ("off", "normal"):
            self.exec_safe_mode = "off"
        if self.allowed_senders is None:
            self.allowed_senders = ["*"]
        elif isinstance(self.allowed_senders, str):
            self.allowed_senders = [s.strip() for s in self.allowed_senders.split(",") if s.strip()] or ["*"]
        else:
            self.allowed_senders = [str(s) for s in self.allowed_senders]
        if self.device_keys is None:
            self.device_keys = {}
        if self.peers is None:
            self.peers = {}
        self.device_keys = dict(self.device_keys)
        self.peers = dict(self.peers)
        self.max_concurrent = max(1, int(self.max_concurrent))
        self.max_hops = max(1, int(self.max_hops))
        self.listen_port = None if self.listen_port is None else int(self.listen_port)
        self.progress_interval_sec = float(self.progress_interval_sec)
        self.task_timeout_sec = int(self.task_timeout_sec)
        if self.data_dir is None or str(self.data_dir).strip() == "":
            self.data_dir = str(Path.home() / ".lix" / "lix_link" / self.device_name)
        self.data_dir = os.path.abspath(os.path.expanduser(str(self.data_dir)))
        if self.config_file:
            self.config_file = os.path.abspath(os.path.expanduser(str(self.config_file)))

    def key_for_device(self, device: str) -> Optional[str]:
        """验证对端 device 使用的密钥：device_keys 优先，回退共享 key。"""
        if device in self.device_keys and self.device_keys[device]:
            return self.device_keys[device]
        return self.key

    def self_key(self) -> Optional[str]:
        """本机签名密钥：本机在 device_keys 中的独立密钥优先。"""
        return self.key_for_device(self.device_name)

    def ensure_dirs(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass

    def redacted_dict(self) -> Dict[str, Any]:
        d = self.to_dict()
        if d.get("key"):
            d["key"] = "***"
        if d.get("device_keys"):
            d["device_keys"] = {k: "***" for k in d["device_keys"]}
        return d

    def to_public_dict(self) -> Dict[str, Any]:
        """脱敏配置：删除网络密钥（key / device_keys），供子进程与可读配置文件使用。"""
        d = self.to_dict()
        d.pop("key", None)
        d.pop("device_keys", None)
        d.pop("config_file", None)
        return d

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LixLinkConfig":
        if not isinstance(data, dict):
            raise ValueError("配置必须是 JSON 对象 dict")
        known = {f.name for f in dataclasses.fields(cls)}
        kwargs: Dict[str, Any] = {}
        for k, v in data.items():
            if k in known:
                kwargs[k] = v
        # 兼容 listen: "host:port"
        if isinstance(data.get("listen"), str) and data["listen"].strip():
            host, port = parse_listen_arg(data["listen"])
            if port is not None:
                kwargs["listen_host"] = host
                kwargs["listen_port"] = port
        # 环境变量兜底 key / device_keys / server_url（仅当显式值缺失时）
        if not kwargs.get("key") and os.environ.get("LIX_LINK_KEY"):
            kwargs["key"] = os.environ["LIX_LINK_KEY"]
        if not kwargs.get("device_keys") and os.environ.get("LIX_LINK_DEVICE_KEYS_JSON"):
            try:
                dk = json.loads(os.environ["LIX_LINK_DEVICE_KEYS_JSON"])
                if isinstance(dk, dict):
                    kwargs["device_keys"] = dk
            except json.JSONDecodeError:
                pass
        return cls(**kwargs)

    @classmethod
    def load(cls, path: str) -> "LixLinkConfig":
        p = os.path.abspath(os.path.expanduser(str(path)))
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        cfg = cls.from_dict(data)
        cfg.config_file = p
        return cfg

    @classmethod
    def from_env(cls, environ: Optional[Dict[str, str]] = None) -> "LixLinkConfig":
        env = dict(os.environ if environ is None else environ)
        data: Dict[str, Any] = {}
        cfg_path = env.get("LIX_LINK_CONFIG") or env.get("LIX_LINK_CONFIG_FILE")
        loaded_file = None
        if cfg_path and os.path.isfile(os.path.expanduser(cfg_path)):
            loaded_file = os.path.abspath(os.path.expanduser(cfg_path))
            with open(loaded_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data.update(raw)
        if env.get("LIX_LINK_KEY_FILE") and not data.get("device_keys"):
            with open(env["LIX_LINK_KEY_FILE"], "r", encoding="utf-8") as f:
                dk = json.load(f)
            if isinstance(dk, dict):
                data["device_keys"] = dk
        mapping = {
            "device_name": ("LIX_LINK_DEVICE_NAME", "LIX_LINK_NAME"),
            "key": ("LIX_LINK_KEY",),
            "listen_host": ("LIX_LINK_LISTEN_HOST",),
            "listen_port": ("LIX_LINK_LISTEN_PORT",),
            "server_url": ("LIX_LINK_SERVER_URL", "LIX_LINK_SERVER"),
            "mode": ("LIX_LINK_MODE",),
            "data_dir": ("LIX_LINK_DATA_DIR",),
            "max_concurrent": ("LIX_LINK_MAX_CONCURRENT",),
            "task_timeout_sec": ("LIX_LINK_TASK_TIMEOUT_SEC",),
            "progress_interval_sec": ("LIX_LINK_PROGRESS_INTERVAL_SEC",),
            "exec_safe_mode": ("LIX_LINK_EXEC_SAFE_MODE",),
            "max_hops": ("LIX_LINK_MAX_HOPS",),
            "executor_mode": ("LIX_LINK_EXECUTOR_MODE",),
            "network": ("LIX_LINK_NETWORK",),
            "return_max_file_mb": ("LIX_LINK_RETURN_MAX_FILE_MB",),
            "max_file_mb": ("LIX_LINK_MAX_FILE_MB",),
            "max_total_files_mb": ("LIX_LINK_MAX_TOTAL_FILES_MB",),
        }
        for field_name, names in mapping.items():
            for n in names:
                if env.get(n) is not None and str(env.get(n)) != "":
                    data[field_name] = env[n]
                    break
        if "listen_port" in data:
            lp = str(data["listen_port"]).strip().lower()
            data["listen_port"] = None if lp in ("none", "off", "-1", "null") else int(data["listen_port"])
        if env.get("LIX_LINK_DEVICE_KEYS_JSON"):
            data["device_keys"] = json.loads(env["LIX_LINK_DEVICE_KEYS_JSON"])
        if env.get("LIX_LINK_PEERS_JSON"):
            data["peers"] = json.loads(env["LIX_LINK_PEERS_JSON"])
        if env.get("LIX_LINK_ALLOWED_SENDERS") is not None:
            raw = env["LIX_LINK_ALLOWED_SENDERS"].strip()
            if raw.startswith("["):
                data["allowed_senders"] = json.loads(raw)
            else:
                data["allowed_senders"] = [s.strip() for s in raw.split(",") if s.strip()]
        if "LIX_LINK_ALLOW_CYCLES" in env:
            data["allow_cycles"] = _parse_bool(env["LIX_LINK_ALLOW_CYCLES"])
        if "LIX_LINK_ALLOW_LOOPBACK" in env:
            data["allow_loopback"] = _parse_bool(env["LIX_LINK_ALLOW_LOOPBACK"])
        cfg = cls.from_dict(data)
        if loaded_file:
            cfg.config_file = loaded_file
        return cfg


def parse_listen_arg(value: str):
    """解析 HOST:PORT，返回 (host, port|None)。"""
    text = str(value or "").strip()
    if text.lower() in ("none", "off", "no", "false"):
        return ("0.0.0.0", None)
    if text.startswith("["):  # [::1]:9295
        host_part, _, port_part = text[1:].partition("]")
        port_part = port_part.lstrip(":")
        return (host_part, int(port_part) if port_part else 9295)
    if ":" in text:
        h, p = text.rsplit(":", 1)
        return (h or "0.0.0.0", int(p) if p else 9295)
    return (text or "0.0.0.0", 9295)
