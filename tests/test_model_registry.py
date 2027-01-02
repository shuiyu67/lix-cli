"""模型注册表 + /model 命令的回归测试。

不污染真实 config.json：所有读写都指向临时文件。
"""
import os
import json
import tempfile

import pytest

from lix_core import model_registry as mr
import lix_core.model_conn as oe_mod


@pytest.fixture
def tmp_config():
    """准备临时 config.json，并把注册表与 openai 引擎的读取都重定向过去。"""
    d = tempfile.mkdtemp()
    path = os.path.join(d, "config.json")
    payload = {
        "api": {"engines": {
            "openai": {"api_key": "K0", "base_url": "https://old/v1", "model": "old-model"}
        }},
        "system": {},
        # 隔离内置的官方免费入口 Lix auto，只测注册表本身的行为
        "lix_auto": {"hidden": True},
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    saved_path = mr._CONFIG_PATH
    mr._set_config_path(path)
    try:
        yield path
    finally:
        mr._set_config_path(saved_path)


# ── 注册表单元 ──

def test_legacy_flat_config_is_single_implicit_model(tmp_config):
    models, current = mr.list_models()
    assert len(models) == 1
    assert models[0]["model"] == "old-model"
    assert current == "old-model"


def test_add_first_model_migrates_flat_and_keeps_current(tmp_config):
    mr.add_model({"name": "gpt4o", "base_url": "https://api.openai.com/v1",
                  "api_key": "sk", "model": "gpt-4o"})
    models, current = mr.list_models()
    names = [m["name"] for m in models]
    assert names == ["old-model", "gpt4o"]
    # current 不应跳变到新加的模型
    assert current == "old-model"


def test_add_duplicate_name_updates_in_place(tmp_config):
    mr.add_model({"name": "gpt4o", "base_url": "u1", "api_key": "k1", "model": "gpt-4o"})
    mr.add_model({"name": "gpt4o", "base_url": "u2", "api_key": "k2", "model": "gpt-4o-mini"})
    models, _ = mr.list_models()
    assert len(models) == 2  # 未重复追加
    assert models[1]["base_url"] == "u2"


def test_set_current_and_get_model(tmp_config):
    mr.add_model({"name": "gpt4o", "base_url": "https://api.openai.com/v1",
                  "api_key": "sk", "model": "gpt-4o"})
    assert mr.set_current("gpt4o") is True
    m = mr.get_model()
    assert m["model"] == "gpt-4o"
    assert mr.set_current("ghost") is False  # 越权返回 False


def test_remove_current_falls_back_to_first(tmp_config):
    mr.add_model({"name": "gpt4o", "base_url": "u", "api_key": "k", "model": "gpt-4o"})
    mr.set_current("gpt4o")
    assert mr.remove_model("gpt4o") is True
    _, current = mr.list_models()
    assert current == "old-model"


def test_remove_missing_returns_false(tmp_config):
    assert mr.remove_model("nope") is False


def test_persisted_to_disk(tmp_config):
    mr.add_model({"name": "gpt4o", "base_url": "u", "api_key": "k", "model": "gpt-4o"})
    mr.set_current("gpt4o")
    with open(tmp_config, "r", encoding="utf-8") as f:
        saved = json.load(f)
    block = saved["api"]["engines"]["openai"]
    assert block["current"] == "gpt4o"
    assert any(m["name"] == "gpt4o" for m in block["models"])


# ── 引擎接入 ──

def test_engine_init_applies_registry_current(tmp_config):
    mr.add_model({"name": "gpt4o", "base_url": "https://api.openai.com/v1",
                  "api_key": "sk", "model": "gpt-4o"})
    mr.set_current("gpt4o")
    eng = oe_mod.ModelConnection()
    assert eng.model == "gpt-4o"
    assert "api.openai.com" in eng.base_url
    assert eng.current_model_name() == "gpt4o"


def test_engine_set_registry_model(tmp_config):
    eng = oe_mod.ModelConnection()
    eng.add_model({"name": "gpt4o", "base_url": "https://api.openai.com/v1",
                   "api_key": "sk", "model": "gpt-4o"})
    assert eng.set_registry_model("gpt4o") is True
    assert eng.model == "gpt-4o"
    assert eng.set_registry_model("ghost") is False


def test_engine_does_not_clobber_existing_set_model(tmp_config):
    """原有轻量 set_model（只改 model 名）必须仍然可用，不被注册表方法覆盖。"""
    eng = oe_mod.ModelConnection()
    eng.set_model("gpt-4o-mini")  # 原有方法：只改 self.model
    assert eng.model == "gpt-4o-mini"
    # 注册表方法仍在
    assert hasattr(eng, "set_registry_model")
    assert hasattr(eng, "list_registry_models")


# ── CLI 命令路由 ──

def _make_fake_cli(eng):
    """复制 cli_base 的模型命令方法到轻量对象，避免实例化整个 CliBase。"""
    from lix_core import cli_base
    cls = type("FakeCli", (), {})
    cls.handle_model_command = cli_base.BaseAICLI.handle_model_command
    cls._model_list = cli_base.BaseAICLI._model_list
    cls._model_switch = cli_base.BaseAICLI._model_switch
    cls._model_add_interactive = cli_base.BaseAICLI._model_add_interactive
    cls._model_ask_params = cli_base.BaseAICLI._model_ask_params
    cls._format_test_result = cli_base.BaseAICLI._format_test_result
    cls._format_entry_summary = cli_base.BaseAICLI._format_entry_summary
    cls._model_test = cli_base.BaseAICLI._model_test
    return cls()


def test_cli_model_list_and_switch(tmp_config, monkeypatch):
    eng = oe_mod.ModelConnection()
    eng.add_model({"name": "gpt4o", "base_url": "u", "api_key": "k", "model": "gpt-4o"})

    cli = _make_fake_cli(eng)
    cli.current_engine = eng
    cli.current_model = None

    # 列出
    captured = {}
    monkeypatch.setattr("builtins.print", lambda *a, **k: captured.setdefault("out", []).append(a))
    cli.handle_model_command("list")
    assert any("gpt4o" in str(x) for x in captured["out"])

    # 切换
    cli.handle_model_command("gpt4o")
    assert cli.current_model == "gpt4o"
    assert eng.model == "gpt-4o"


def test_cli_model_switch_missing(tmp_config, monkeypatch):
    eng = oe_mod.ModelConnection()
    cli = _make_fake_cli(eng)
    cli.current_engine = eng
    cli.current_model = None
    captured = {}
    monkeypatch.setattr("builtins.print", lambda *a, **k: captured.setdefault("out", []).append(a))
    cli.handle_model_command("ghost")
    assert any("未找到" in str(x) for x in captured["out"])
    assert cli.current_model is None


def test_cli_model_add_interactive(tmp_config, monkeypatch):
    """四步流程：填参数 → 测连（此处 stub 成成功）→ 确认 y → 保存并切换"""
    eng = oe_mod.ModelConnection()
    cli = _make_fake_cli(eng)
    cli.current_engine = eng
    cli.current_model = None

    # 不真的联网：测连直接返回成功
    import lix_core.model_registry as mr
    monkeypatch.setattr(mr, "test_model_connection",
                        lambda entry, timeout=12: {"ok": True, "latency_ms": 5,
                                                   "models_ok": True, "chat_ok": True,
                                                   "model_count": 1, "model_found": True,
                                                   "error": "", "hint": ""})

    # name → 格式(1=OpenAI Chat) → base_url → api_key → model → 两个限额 → 能力 4 问 → 确认
    answers = iter(["mygpt", "1", "https://x/v1", "sk-1", "gpt-x", "32768", "4096",
                    "n", "n", "n", "n", "y"])
    monkeypatch.setattr("builtins.input", lambda *a, **k: next(answers))
    captured = {}
    monkeypatch.setattr("builtins.print", lambda *a, **k: captured.setdefault("out", []).append(a))
    cli.handle_model_command("add")
    models, current = eng.list_registry_models()
    assert any(m["name"] == "mygpt" for m in models)
    assert cli.current_model == "mygpt"
    # 必须先把连接测过再保存
    assert any("测试连接" in str(x) for x in captured["out"])
    assert any("连通" in str(x) for x in captured["out"])


def test_cli_model_add_aborts_when_test_fails(tmp_config, monkeypatch):
    """测连失败且用户选择放弃时，不应写入注册表"""
    eng = oe_mod.ModelConnection()
    cli = _make_fake_cli(eng)
    cli.current_engine = eng
    cli.current_model = None

    import lix_core.model_registry as mr
    monkeypatch.setattr(mr, "test_model_connection",
                        lambda entry, timeout=12: {"ok": False, "latency_ms": 3,
                                                   "models_ok": False, "chat_ok": False,
                                                   "model_count": 0, "model_found": None,
                                                   "error": "chat/completions HTTP 404",
                                                   "hint": "/models 不可达"})

    # name → 格式(1) → 8 个参数答案 + 能力 4 问 + 失败后选 n
    answers = iter(["bad", "1", "https://x/v1", "k", "nope", "1024", "256",
                    "n", "n", "n", "n", "n"])
    monkeypatch.setattr("builtins.input", lambda *a, **k: next(answers))
    captured = {}
    monkeypatch.setattr("builtins.print", lambda *a, **k: captured.setdefault("out", []).append(a))
    cli.handle_model_command("add")

    models, _ = eng.list_registry_models()
    assert not any(m["name"] == "bad" for m in models), "测连失败并放弃时不应保存"
    assert cli.current_model is None
    assert any("未连通" in str(x) for x in captured["out"])
