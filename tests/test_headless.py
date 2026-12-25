"""Headless 非交互入口回归测试。

覆盖：
1. 参数解析（--prompt/-p/--safe/--model/--max-loops/--prompt-file）
2. 环境变量注入模型（LIX_BASE_URL / LIX_API_KEY / LIX_MODEL + LIX_CONFIG_FILE）
3. 假 OpenAI 端点端到端：FC 工具调用 → 工具经安全层执行 → 收尾文本 → 退出码 0
4. 非 TTY 下 normal 模式拦写工具，off 模式放行
5. 模型调用失败（401/连接失败）→ 退出码 1

全程使用临时目录（LIX_DATA_DIR / LIX_CONFIG_FILE），不触碰真实 chat_history/ 与 config.json。
"""
import json
import os
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in os.environ.get("PYTHONPATH", ""):
    import sys
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)


# ── 假 OpenAI 端点 ──

class _FakeOpenAI:
    """按脚本依次返回响应的 /v1/chat/completions 假服务。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = {}
                with owner._lock:
                    owner.requests.append(body)
                    idx = len(owner.requests) - 1
                    spec = owner.responses[idx] if idx < len(owner.responses) else owner.responses[-1]
                status = spec.get("status", 200) if isinstance(spec, dict) else 200
                payload = spec.get("body", spec) if isinstance(spec, dict) else spec
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass


def _text_response(text):
    return {"choices": [{"message": {"role": "assistant", "content": text},
                         "finish_reason": "stop"}]}


def _fc_response(tool_calls):
    return {"choices": [{"message": {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
            for cid, name, args in tool_calls
        ],
    }, "finish_reason": "tool_calls"}]}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """隔离配置 / 数据目录 / FC 缓存，并强制 headless 语义。"""
    from lix_core import fc_tools, model_registry

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"api": {"engines": {}}, "system": {}, "plugins": {}}),
                   encoding="utf-8")
    monkeypatch.setenv("LIX_CONFIG_FILE", str(cfg))
    monkeypatch.setenv("LIX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LIX_HEADLESS", "1")

    old_file, old_mem = fc_tools._FC_CACHE_FILE, fc_tools._fc_cache
    fc_tools._FC_CACHE_FILE = str(tmp_path / ".fc_support.json")
    fc_tools._fc_cache = None
    old_cfg_path = model_registry._CONFIG_PATH
    model_registry._CONFIG_PATH = None
    try:
        yield tmp_path
    finally:
        fc_tools._FC_CACHE_FILE, fc_tools._fc_cache = old_file, old_mem
        model_registry._CONFIG_PATH = old_cfg_path


def _set_env_model(monkeypatch, base_url, model="fake-model", api_key="sk-test"):
    monkeypatch.setenv("LIX_BASE_URL", base_url)
    monkeypatch.setenv("LIX_MODEL", model)
    monkeypatch.setenv("LIX_API_KEY", api_key)


def _make_cli():
    from lix_core.cli_core import AICLI
    return AICLI()


# ── 1. 参数解析 ──

def test_parse_cli_args_headless():
    from lix_core.cli_core import _parse_cli_args

    o = _parse_cli_args(["-p", "修 bug", "--safe", "off", "--model", "gpt", "--max-loops", "7"])
    assert o.prompt == "修 bug"
    assert o.safe == "off"
    assert o.model == "gpt"
    assert o.max_loops == 7
    assert o.headless is False

    o2 = _parse_cli_args(["--prompt-file", "/tmp/x.txt", "--permission-mode", "manual", "-q"])
    assert o2.prompt_file == "/tmp/x.txt"
    assert o2.safe == "manual"
    assert o2.quiet is True

    # 历史开关（--cli / --logo / --verbose）不应让解析报错
    o3 = _parse_cli_args(["--cli", "--verbose", "--logo"])
    assert o3.prompt is None


# ── 2. 环境变量注入模型 ──

def test_env_model_entry_and_registry(sandbox, monkeypatch):
    from lix_core.config import env_model_entry
    from lix_core import model_registry

    monkeypatch.delenv("LIX_BASE_URL", raising=False)
    monkeypatch.delenv("LIX_MODEL", raising=False)
    monkeypatch.delenv("LIX_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert env_model_entry() is None

    _set_env_model(monkeypatch, "http://127.0.0.1:4011/v1", model="baseten-model")
    entry = env_model_entry()
    assert entry["base_url"] == "http://127.0.0.1:4011/v1"
    assert entry["model"] == "baseten-model"
    assert entry["api_key"] == "sk-test"
    assert entry["name"] == "baseten-model"

    models, current = model_registry.list_models()
    assert len(models) == 1 and current == "baseten-model"
    assert models[0]["max_input"] == 131072


def test_openai_env_fallback(sandbox, monkeypatch):
    """评测环境（Harbor）给的是 OPENAI_*，也要能拼出模型。"""
    for k in ("LIX_BASE_URL", "LIX_MODEL", "LIX_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:4011/v1")
    monkeypatch.setenv("OPENAI_MODEL", "openai-alias")
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    monkeypatch.setenv("LIX_THINKING_EFFORT", "max")
    from lix_core.config import env_model_entry
    e = env_model_entry()
    assert e["model"] == "openai-alias" and e["api_key"] == "stub-key"
    assert e["thinking"] is True and e["thinking_default"] == "max"
    assert e["thinking_map"] == {"max": "effort:max"}


# ── 3. 端到端：FC 工具调用 + 收尾文本 ──

def test_headless_end_to_end_fc_tool_call(sandbox, monkeypatch):
    target = sandbox / "hello.txt"
    srv = _FakeOpenAI([
        _fc_response([("call_1", "file_manager",
                       {"operation": "write", "path": str(target), "content": "hi from lix"})]),
        _text_response("已完成：hello.txt 已写入。"),
    ])
    try:
        _set_env_model(monkeypatch, srv.base_url)
        cli = _make_cli()
        assert cli.current_engine is not None, "env 模型应被装配"
        code = cli.run_headless("把 hi from lix 写进 hello.txt", safe_mode="off")
    finally:
        srv.close()

    assert code == 0
    assert target.read_text(encoding="utf-8") == "hi from lix"
    assert len(srv.requests) == 2
    # 首轮请求带 FC 工具定义，次轮带 tool 结果回传
    assert srv.requests[0].get("tools"), "应下发 function calling 工具"
    roles = [m.get("role") for m in srv.requests[1].get("messages", [])]
    assert "tool" in roles
    # 最后一轮是 assistant 文本
    assert cli.shared_conversation_history[-1]["role"] == "assistant"
    assert "已完成" in cli.shared_conversation_history[-1]["content"]


def test_headless_normal_mode_blocks_write_without_tty(sandbox, monkeypatch):
    """非 TTY + normal：写工具被安全层拒绝（文件不落盘），模型收尾文本仍正常返回。"""
    target = sandbox / "denied.txt"
    srv = _FakeOpenAI([
        _fc_response([("call_1", "file_manager",
                       {"operation": "write", "path": str(target), "content": "nope"})]),
        _text_response("写操作被安全策略拒绝。"),
    ])
    try:
        _set_env_model(monkeypatch, srv.base_url)
        cli = _make_cli()
        code = cli.run_headless("写文件", safe_mode="normal")
    finally:
        srv.close()

    assert code == 0
    assert not target.exists(), "normal 模式 + 非 TTY 不应放行写操作"
    # 工具回执里应带「无 TTY」提示（模型下一轮能看到）
    tool_msgs = [m for m in cli.shared_conversation_history if m.get("role") == "tool"]
    assert tool_msgs and "无 TTY" in tool_msgs[0]["content"]


# ── 4. 失败路径退出码 ──

def test_headless_api_failure_exit_code(sandbox, monkeypatch):
    srv = _FakeOpenAI([{"status": 401, "body": {"error": {"message": "bad key"}}}])
    try:
        _set_env_model(monkeypatch, srv.base_url)
        cli = _make_cli()
        code = cli.run_headless("你好", safe_mode="off")
    finally:
        srv.close()
    assert code == 1


def test_headless_unconfigured_model_exit_code(sandbox, monkeypatch):
    """空配置（无 env 模型、无 config 模型）→ 隐式模型缺 base_url → 退出码 1。"""
    for k in ("LIX_BASE_URL", "LIX_MODEL", "LIX_API_KEY",
              "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    cli = _make_cli()
    assert cli.run_headless("你好", safe_mode="off") == 1
    assert any("base_url 未配置" in str(m.get("content"))
               for m in cli.shared_conversation_history)


def test_headless_model_override(sandbox, monkeypatch):
    """--model 指定 model 字段值也能匹配到对应模型。"""
    from lix_core import model_registry

    srv = _FakeOpenAI([_text_response("ok")])
    try:
        cfg = json.loads((sandbox / "config.json").read_text(encoding="utf-8"))
        cfg["api"]["engines"]["openai"] = {
            "models": [
                {"name": "a", "base_url": srv.base_url, "api_key": "k1", "model": "model-a"},
                {"name": "b", "base_url": srv.base_url, "api_key": "k2", "model": "model-b"},
            ],
            "current": "a",
        }
        (sandbox / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        for k in ("LIX_BASE_URL", "LIX_MODEL", "LIX_API_KEY",
                  "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_KEY"):
            monkeypatch.delenv(k, raising=False)
        cli = _make_cli()
        assert cli.current_model == "a"
        code = cli.run_headless("hi", safe_mode="off", model="model-b")
    finally:
        srv.close()
    assert code == 0
    assert cli.current_model == "b"
    assert cli.current_engine.model == "model-b"
    assert srv.requests[0]["model"] == "model-b"


# ── 5. 错误文本判定 ──

def test_headless_error_text_detection():
    from lix_core.cli_core import AICLI

    fn = AICLI._headless_error_text
    assert fn("API 认证失败，请检查 api_key 是否正确") != ""
    assert fn("API 调用失败: 500 - boom") != ""
    assert fn("无法连接到 API 服务: http://x，请检查服务是否运行") != ""
    assert fn("错误: 模型的 base_url 未配置，请用 /model add 添加模型") != ""
    # 协议适配器 describe_error 的文案也要能判失败
    assert fn("anthropic: 认证失败（401），检查 api_key（走 x-api-key 头）") != ""
    assert fn("anthropic: 端点不存在（404），base_url 应为 https://api.anthropic.com/v1") != ""
    assert fn("anthropic: 限流或额度不足（429）") != ""
    assert fn("openai_responses: HTTP 500 — upstream boom") != ""
    assert fn("google: 模型或端点不存在（404），检查 base_url 与 model 名") != ""
    assert fn("google: API key 无效（400），检查 api_key") != ""
    # ESC 取消
    assert fn("[AI请求已取消]") != ""
    # 正常回答（即使含冒号）不能误判
    assert fn("已完成，文件已写入。") == ""
    assert fn("这里没有报错，一切正常。") == ""
    assert fn("结论: 代码风格良好，错误处理已覆盖。") == ""
    assert fn("") == ""


# ── 6. 工具循环：默认不限轮次，--max-loops 才封顶 ──

def test_default_max_loops_is_unlimited(sandbox, monkeypatch):
    cli = _make_cli()
    assert cli.max_loops is None


def test_tool_loop_not_capped_at_20(sandbox, monkeypatch):
    """连续 25 轮工具调用 + 收尾：旧版 20 轮上限会在第 21 轮掐断并写「已达到最大处理次数」。"""
    target = sandbox / "counter.txt"
    calls = [("c%d" % i, "file_manager",
              {"operation": "write", "path": str(target), "content": "step-%d" % i})
             for i in range(25)]
    srv = _FakeOpenAI([_fc_response([c]) for c in calls] + [_text_response("全部 25 步已完成。")])
    try:
        _set_env_model(monkeypatch, srv.base_url)
        cli = _make_cli()
        code = cli.run_headless("连续写 25 次", safe_mode="off")
    finally:
        srv.close()

    assert code == 0
    assert len(srv.requests) == 26, "应跑完 25 轮工具 + 1 轮收尾"
    assert target.read_text(encoding="utf-8") == "step-24"
    assert not any("已达到最大处理次数" in str(m.get("content"))
                   for m in cli.shared_conversation_history)


def test_explicit_max_loops_still_caps(sandbox, monkeypatch):
    """显式 --max-loops 3：第 3 轮后停，并写入停止说明。"""
    target = sandbox / "cap.txt"
    calls = [("c%d" % i, "file_manager",
              {"operation": "write", "path": str(target), "content": "s%d" % i})
             for i in range(10)]
    srv = _FakeOpenAI([_fc_response([c]) for c in calls])
    try:
        _set_env_model(monkeypatch, srv.base_url)
        cli = _make_cli()
        code = cli.run_headless("一直写", safe_mode="off", max_loops=3)
    finally:
        srv.close()

    assert len(srv.requests) == 3
    assert any("已达到最大处理次数 (3)" in str(m.get("content"))
               for m in cli.shared_conversation_history)
    assert code == 0


# ── 7. 协议适配器路径失败 → 退出码 1 ──

def test_headless_protocol_error_exit_code(sandbox, monkeypatch):
    """非 openai_chat 协议（anthropic）401：describe_error 文案也要判失败。"""
    srv = _FakeOpenAI([{"status": 401, "body": {"error": {"message": "bad key"}}}])
    try:
        _set_env_model(monkeypatch, srv.base_url)
        monkeypatch.setenv("LIX_PROTOCOL", "anthropic")
        cli = _make_cli()
        code = cli.run_headless("你好", safe_mode="off")
    finally:
        srv.close()
    assert code == 1
    last = [m for m in cli.shared_conversation_history if m.get("role") == "assistant"][-1]
    assert "认证失败（401）" in str(last.get("content"))


# ── 8. 工具错误判定 ──

def test_is_tool_error():
    from lix_core.cli_core import AICLI
    fn = AICLI._is_tool_error
    assert fn("操作被拒绝: 无 TTY") is True
    assert fn("未找到工具: foo") is True
    assert fn("参数解析失败（不是合法 JSON）: '{'") is True
    assert fn("[内部错误] boom") is True
    assert fn("[文件不存在] 文件不存在: /x") is True
    assert fn("已写入 10 字节") is False
    assert fn("执行完成") is False
    assert fn("") is False


# ── 9. 日志落点 ──

def test_log_file_path_follows_env_and_data_dir(sandbox, monkeypatch):
    from lix_core.config import log_file_path
    monkeypatch.delenv("LIX_LOG_FILE", raising=False)
    p = log_file_path()
    assert p.startswith(str(sandbox / "data"))
    assert p.endswith("lix_cli.log")

    monkeypatch.setenv("LIX_LOG_FILE", str(sandbox / "custom.log"))
    assert log_file_path() == str(sandbox / "custom.log")


def test_logger_writes_to_file(sandbox, monkeypatch):
    """root logger 上必须挂着文件 handler，logger.info 要能落盘（不依赖 basicConfig）。"""
    import logging
    from lix_core import config

    # 配置在 import 期已按当时的 env 建好；这里按 sandbox 的 LIX_DATA_DIR 重配一次
    monkeypatch.delenv("LIX_LOG_FILE", raising=False)
    try:
        config._setup_logging()
        assert config._file_handler is not None, "文件 handler 应已挂上"
        root = logging.getLogger()
        assert config._file_handler in root.handlers
        assert config._log_path.startswith(str(sandbox / "data"))

        config.logger.info("log-file-probe-%s" % sandbox.name)
        config._file_handler.flush()
        text = open(config._log_path, encoding="utf-8").read()
        assert "log-file-probe-" in text
    finally:
        # 恢复成默认数据目录，避免 handler 挂在会被清理的 tmp_path 上
        monkeypatch.delenv("LIX_DATA_DIR", raising=False)
        config._setup_logging()
