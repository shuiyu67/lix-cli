"""Lix Link 节点守护进程入口（python -m lix_link.daemon）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from typing import Any, Dict, Optional

from lix_link.config import LixLinkConfig, parse_listen_arg
from lix_link.node import LinkNode

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m lix_link.daemon",
        description="Lix Link（多端互联）独立节点守护进程：局域网直连 + 中继自动重连、多跳委派与结果持久重投。",
    )
    p.add_argument("--name", default=None, help="本节点设备名（须匹配 ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$）")
    p.add_argument("--listen", default=None, help="监听地址 HOST:PORT（如 0.0.0.0:9295；传 none/off 关闭监听）")
    p.add_argument("--listen-host", default=None, help="监听绑定主机地址（默认 0.0.0.0）")
    p.add_argument("--listen-port", type=int, default=None, help="监听端口（默认 9295；0 表示随机空闲端口）")
    p.add_argument("--no-listen", action="store_true", help="纯出站模式：不开启局域网监听端口")
    p.add_argument("--server", default=None, help="中继服务器 WebSocket 地址（如 ws://host:9294/ws）")
    p.add_argument("--key", default=None, help="共享网络密钥（也可由 LIX_LINK_KEY 环境变量提供）")
    p.add_argument("--device-keys-json", default=None, help='每设备独立密钥 JSON，如 \'{"A":"secretA"}\'')
    p.add_argument("--data-dir", default=None, help="节点数据目录（默认 ~/.lix/lix_link/<device_name>）")
    p.add_argument("--executor-mode", choices=["subprocess", "mock"], default=None,
                   help="执行器模式：subprocess（默认跑 ai_cli.py）或 mock（测试不烧 token）")
    p.add_argument("--config", default=None, help="JSON 配置文件路径（优先级高于环境变量，低于命令行参数）")
    p.add_argument("--progress-interval", type=float, default=None, help="周期进度心跳间隔秒数（默认 20.0，0 关闭心跳）")
    p.add_argument("--mode", choices=["auto", "direct", "relay"], default=None,
                   help="路由模式：auto（默认直连优先回退中继）/ direct（仅直连）/ relay（仅中继）")
    p.add_argument("--exec-safe-mode", choices=["off", "normal"], default=None,
                   help="子进程 --safe 参数（只由本机配置决定，远端不可提权）")
    p.add_argument("--allowed-senders", default=None, help="允许派发任务的设备白名单（逗号分隔或 JSON 数组，默认 *）")
    p.add_argument("--max-hops", type=int, default=None, help="最大链路跳数预算（默认 8，硬上限 32）")
    p.add_argument("--allow-cycles", action="store_true", default=False, help="允许链路中出现环路（默认禁止）")
    p.add_argument("--task-timeout", type=int, default=None, help="默认单任务执行超时秒数（默认 1800）")
    p.add_argument("--verbose", action="store_true", help="输出 DEBUG 级运行日志到 stderr")
    return p


def config_from_args(args: argparse.Namespace) -> LixLinkConfig:
    # 1. 环境变量基础配置
    env_cfg = LixLinkConfig.from_env()
    merged: Dict[str, Any] = env_cfg.to_dict()
    loaded_path: Optional[str] = env_cfg.config_file

    # 2. 显式 --config JSON 文件覆盖环境默认
    if args.config:
        p = os.path.abspath(os.path.expanduser(args.config))
        with open(p, "r", encoding="utf-8") as f:
            file_data = json.load(f)
        if not isinstance(file_data, dict):
            raise ValueError("--config 文件内容必须是 JSON 对象")
        for k, v in file_data.items():
            merged[k] = v
        loaded_path = p

    # 3. 命令行显式参数覆盖一切
    if args.name is not None:
        merged["device_name"] = args.name
    if args.server is not None:
        merged["server_url"] = args.server
    if args.key is not None:
        merged["key"] = args.key
    if args.device_keys_json is not None:
        dk = json.loads(args.device_keys_json)
        if not isinstance(dk, dict):
            raise ValueError("--device-keys-json 必须是 JSON 对象")
        merged["device_keys"] = dk
    if args.data_dir is not None:
        merged["data_dir"] = args.data_dir
    if args.executor_mode is not None:
        merged["executor_mode"] = args.executor_mode
    if args.progress_interval is not None:
        merged["progress_interval_sec"] = float(args.progress_interval)
    if args.mode is not None:
        merged["mode"] = args.mode
    if args.exec_safe_mode is not None:
        merged["exec_safe_mode"] = args.exec_safe_mode
    if args.allowed_senders is not None:
        raw = args.allowed_senders.strip()
        merged["allowed_senders"] = json.loads(raw) if raw.startswith("[") else [s.strip() for s in raw.split(",") if s.strip()]
    if args.max_hops is not None:
        merged["max_hops"] = int(args.max_hops)
    if args.allow_cycles:
        merged["allow_cycles"] = True
    if args.task_timeout is not None:
        merged["task_timeout_sec"] = int(args.task_timeout)
    if args.no_listen:
        merged["listen_port"] = None
    elif args.listen is not None:
        lh, lp = parse_listen_arg(args.listen)
        merged["listen_host"] = lh
        merged["listen_port"] = lp
    if args.listen_host is not None:
        merged["listen_host"] = args.listen_host
    if args.listen_port is not None:
        merged["listen_port"] = args.listen_port

    cfg = LixLinkConfig.from_dict(merged)
    # 导出解析后的“脱敏”节点配置到 data_dir 根目录（0600），供子进程插件 LIX_LINK_CONFIG_FILE 读取。
    # 只含非敏感字段（device_name/server_url/peers/data_dir/mode/...），绝不含 key / device_keys。
    cfg.ensure_dirs()
    public_path = os.path.join(cfg.data_dir, "lix_link_config.public.json")
    tmp = public_path + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg.to_public_dict(), f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, public_path)
    # 清理旧版本可能落盘过的含密钥完整配置 lix_link_config.json（删除失败则覆写为脱敏版本）
    legacy = os.path.join(cfg.data_dir, "lix_link_config.json")
    if os.path.isfile(legacy):
        try:
            os.unlink(legacy)
        except OSError:
            try:
                with open(legacy, "w", encoding="utf-8") as f:
                    json.dump(cfg.to_public_dict(), f, ensure_ascii=False, indent=2)
            except OSError:
                pass
    cfg.config_file = public_path
    return cfg


async def run_node(cfg: LixLinkConfig) -> int:
    node = LinkNode(cfg)
    await node.start()

    loop = asyncio.get_running_loop()
    installed_signals = []
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, lambda: loop.call_soon_threadsafe(node.request_stop))
            installed_signals.append(sig)
        except (NotImplementedError, RuntimeError, ValueError):
            try:
                signal.signal(sig, lambda _s, _f: loop.call_soon_threadsafe(node.request_stop))
                installed_signals.append(sig)
            except Exception:
                pass

    listen_desc = f"{cfg.listen_host}:{node.listen_port}" if node.listen_port is not None else "off"
    # 只打印一行启动摘要，绝不打印 key / device_keys
    print(
        f"[lix-link] started device={cfg.device_name} listen={listen_desc} "
        f"server={cfg.server_url or '-'} mode={cfg.mode} executor={cfg.executor_mode} data_dir={cfg.data_dir}",
        flush=True,
    )
    try:
        await node._stop_event.wait()
    finally:
        for sig in installed_signals:
            try:
                loop.remove_signal_handler(sig)
            except Exception:
                pass
        await node.stop()
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = config_from_args(args)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"[lix-link] 配置错误: {exc}", file=sys.stderr)
        return 2
    if cfg.listen_port is None and not cfg.server_url:
        print("[lix-link] 参数错误: --server 与 --listen 至少给一个（或去掉 --no-listen）", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        return asyncio.run(run_node(cfg))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"[lix-link] 启动/运行失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
