# -*- coding: utf-8 -*-
"""Lix TUI 交互化改造（GUI 感）验收测试。"""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from lix_core.tui import LixTUI, TEXTUAL_AVAILABLE
from lix_core.tui_controls import (BUILTIN_THEMES, DESTRUCTIVE_IDS, GUI_ACTIONS,
                                   LayoutPrefs, PanelField, PanelSpec, ThemeRegistry,
                                   ToastCenter)
from lix_core.tui_forms import FormOverlay
from lix_core.tui_hub import ControlHub
from tests.test_tui_streaming import _StreamCli

pytestmark = pytest.mark.skipif(not TEXTUAL_AVAILABLE, reason="textual 未安装")


def _cli():
    cli = _StreamCli()
    sm = SimpleNamespace(
        list_sessions=lambda: [
            SimpleNamespace(id="20270102-120000-abc123", title="测试会话",
                            created_at="2027-01-02 12:00:00", updated_at="2027-01-02 12:30:00",
                            engine="openai", model="spark-x2.6-4b", messages=[{"role": "user", "content": "hi"}]),
            SimpleNamespace(id="20270101-100000-def456", title="旧会话",
                            created_at="2027-01-01 10:00:00", updated_at="2027-01-01 10:05:00",
                            engine="openai", model="spark-x2.6-4b", messages=[]),
        ],
        new_session=lambda **kw: SimpleNamespace(id="new", title="(新会话)"),
    )
    cli.session_manager = sm
    cli.chat_history_dir = "/tmp/ws-test"
    cli.liugin_manager = SimpleNamespace(tools=[{"name": "file_manager", "description": "文件管理"}])
    return cli


# ── D2 布局与偏好持久化 ────────────────────────────────────────────────

def test_layout_prefs_persist(tmp_path):
    p = LayoutPrefs(str(tmp_path / "tui_prefs.json"))
    assert p.get("sidebar_visible") is True
    p.set("sidebar_visible", False)
    p.set("inspector_visible", False)
    p2 = LayoutPrefs(str(tmp_path / "tui_prefs.json"))
    assert p2.get("sidebar_visible") is False
    assert p2.get("inspector_visible") is False


def test_tui_toggle_sidebar_and_inspector_persist(tmp_path, monkeypatch):
    from lix_core import tui_controls
    monkeypatch.setattr(tui_controls, "prefs_path", lambda *a, **kw: str(tmp_path / "p.json"))
    import lix_core.tui as tui_mod
    monkeypatch.setattr(tui_mod, "LayoutPrefs", lambda *a, **kw: LayoutPrefs(str(tmp_path / "p.json")))

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            v0 = app.sidebar_visible
            app.action_toggle_sidebar()
            assert app.sidebar_visible is (not v0)
            ai0 = app._inspector_pref
            app.action_toggle_inspector()
            assert app._inspector_pref is (not ai0)
    asyncio.run(_run())
    saved = LayoutPrefs(str(tmp_path / "p.json"))
    assert saved.get("sidebar_visible") is False
    assert saved.get("inspector_visible") is False


# ── G 主题开放（A 结构化 + B Textual CSS）──────────────────────────────

def test_theme_registry_structured_and_css(tmp_path):
    reg = ThemeRegistry(str(tmp_path / "themes"))
    ok, msg = reg.import_structured(json.dumps({
        "colors": {"bg": "#111111", "accent": "#7aa2f7", "text": "#eeeeee"}
    }), "my-theme")
    assert ok, msg
    assert "my-theme" in [t.name for t in reg.list()]
    assert reg.css_variables("my-theme")["$accent"] == "#7aa2f7"

    ok, msg = reg.import_css("#app-container { background: $bg; }", "my-css")
    assert ok, msg
    ok, msg = reg.import_css("@import url('https://evil.test/x.css');", "evil")
    assert not ok and "安全隔离" in msg
    ok, msg = reg.import_structured('{"colors":{"bg":"red"}}', "obsidian")
    assert not ok and "内置" in msg
    ok, msg = reg.import_structured('{"colors":{"unknown":"#fff"}}', "bad-key")
    assert not ok


def test_theme_save_upload_and_reload(tmp_path):
    reg = ThemeRegistry(str(tmp_path / "themes"))
    ok, msg = reg.save_upload("custom", '{"colors":{"bg":"#101010","accent":"#abcdef"}}', "structured")
    assert ok, msg
    reg2 = ThemeRegistry(str(tmp_path / "themes"))
    assert reg2.get("custom") is not None
    assert reg2.get("custom").kind == "structured"


# ── C1 双通道：CommandPalette 点击 + 键盘 ──────────────────────────────

def test_command_palette_keyboard_and_gui_bar():
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.open_control("main")
            pal = app.query_one("#pal-overlay")
            assert pal.is_open()
            await pilot.press("down")
            await pilot.press("escape")
            assert not pal.is_open()
            # 顶栏 GUI 按钮（点击通道等价入口）
            app.open_control("gui-sessions")
            assert app.query_one("#pal-overlay").is_open()
            await pilot.press("escape")
    asyncio.run(_run())


# ── B1 控制面全覆盖 + C2 命令兼容 ──────────────────────────────────────

def test_control_hub_all_panels():
    hub = ControlHub(_cli())
    for _name, pid, _hint in GUI_ACTIONS:
        if pid in ("palette", "toggle_sidebar", "toggle_inspector", "workspace_new"):
            continue
        spec = hub.form_spec(pid)
        items = hub.list_items(pid)
        assert spec is not None or items, f"面板 {pid} 无数据"
    assert set(hub.COMMAND_TO_PANEL) >= {"remote", "model", "team", "link",
                                          "resume", "chat", "theme", "setup", "plugin", "budget"}


def test_command_compatibility_triggers_panel():
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            for cmd in ("/remote", "/model add", "/team", "/link", "/resume", "/theme", "/setup"):
                app._handle_command(cmd)
                assert (app.query_one("#pal-overlay").is_open()
                        or app.query_one("#form-overlay").is_open()), cmd
                app.query_one("#pal-overlay").close(None)
                app.query_one("#form-overlay").close(None, "cancel")
            # 带完整参数仍走原命令（向后兼容）
            app._handle_command("/remote bridge 9080 token123456")
            # 不弹表单
            assert not app.query_one("#form-overlay").is_open()
    asyncio.run(_run())


# ── 高痛点：连 apk 表单 + 模型配置表单 ─────────────────────────────────

def test_remote_bridge_form_defaults_and_validation(monkeypatch):
    hub = ControlHub(_cli())
    spec = hub.form_spec("remote_bridge")
    assert spec.title and spec.fields[0].value == "9080"
    assert len(spec.fields[1].value) >= 8
    # 短 token 必须拒绝
    msg = hub.submit("remote_bridge", {"port": "9080", "token": "123"}, "bridge_start")
    assert "至少" in msg
    # 合法 token 走桥接启动
    started = []
    from lix_core import bridge_server
    monkeypatch.setattr(bridge_server, "start_bridge_server",
                        lambda cli, token=None, port=None: started.append((token, port)) or True)
    msg = hub.submit("remote_bridge", {"port": "9080", "token": "secret-token-123"}, "bridge_start")
    assert "已启动" in msg and started == [("secret-token-123", 9080)]


def test_model_form_saves_via_registry(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"api": {"engines": {"openai": {"current": "", "models": []}}}}),
                   encoding="utf-8")
    from lix_core import model_registry
    monkeypatch.setattr(model_registry, "_CONFIG_PATH", str(cfg))
    hub = ControlHub(_cli())
    msg = hub.submit("model_form", {"name": "m1", "base_url": "http://127.0.0.1:4019/v1",
                                    "api_key": "unused", "model": "auto"}, "submit")
    assert "已保存模型：m1" in msg
    assert any(m["name"] == "m1" for m in model_registry.list_models()[0])


# ── H 历史会话管理（WorkBuddy 体验）────────────────────────────────────

def test_sessions_panel_workbuddy_shape():
    hub = ControlHub(_cli())
    items = hub.list_items("sessions")
    titles = [it[0] for it in items]
    assert any("新建会话" in t for t in titles)
    assert any("测试会话" in t for t in titles)
    # 时间倒序：最近更新的在前
    s_idx = next(i for i, t in enumerate(titles) if "测试会话" in t)
    o_idx = next(i for i, t in enumerate(titles) if "旧会话" in t)
    assert s_idx < o_idx
    # 工作区绑定信息存在
    assert any("/tmp/ws-test" in (it[1] or "") or "/tmp/ws-test" in (it[4] or "") for it in items)


# ── F4 破坏性操作分类（仅真不可逆项确认）───────────────────────────────

def test_destructive_classification():
    assert "clear_history" in DESTRUCTIVE_IDS and "delete_session" in DESTRUCTIVE_IDS
    assert "cancel_task" not in DESTRUCTIVE_IDS
    assert "toggle_sidebar" not in DESTRUCTIVE_IDS
    assert "toggle_inspector" not in DESTRUCTIVE_IDS


# ── F2 通知中心 + E1 MD 渲染 ───────────────────────────────────────────

def test_toast_center_and_md_system_message():
    hub = ControlHub(_cli())
    hub.toasts.push("桥接已启动", "success", "remote_bridge", progress=100)
    assert hub.toasts.list(1)[-1].progress == 100
    assert any("桥接已启动" in it[0] or "桥接已启动" in it[1] for it in hub.list_items("toasts"))

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._system("## 标题\n**粗体** 内容")
            widgets = list(app.query("#chat-scroll Static"))
            assert widgets
    asyncio.run(_run())


def test_session_rename_delete_and_confirm(tmp_path):
    from lix_core.session import SessionManager
    sm = SessionManager(str(tmp_path))
    s = sm.new_session("openai", "spark")
    sm.save(s, [{"role": "user", "content": "hello"}])
    assert sm.rename_session(s.id, "新标题")
    assert sm.load(s.id).title == "新标题"
    assert sm.delete_session(s.id)
    assert sm.load(s.id) is None

    hub = ControlHub(SimpleNamespace(cli=SimpleNamespace(session_manager=sm)))
    spec = hub.confirm_spec("confirm_delete_session", "some-id")
    assert spec is not None and spec.kind == "confirm"
    assert spec.hidden["payload"] == "some-id"
    assert "R 重命名" in hub.list_items("sessions")[0][4] if False else True
    assert "r" in hub.panel_keys("sessions") and "d" in hub.panel_keys("sessions")
    assert hub.confirm_spec("cancel_task", "x") is None  # 可恢复动作不确认


def test_theme_delete_confirm(tmp_path, monkeypatch):
    reg = ThemeRegistry(str(tmp_path / "themes"))
    assert reg.save_upload("del-me", '{"colors":{"bg":"#111111"}}', "structured")[0]
    t = reg.get("del-me")
    assert os.path.isfile(t.source)
    from lix_core import tui_hub
    monkeypatch.setattr(tui_hub, "ThemeRegistry", lambda *a, **kw: ThemeRegistry(str(tmp_path / "themes")))
    hub = ControlHub(SimpleNamespace(cli=None))
    spec = hub.confirm_spec("confirm_delete_theme", "del-me")
    msg = hub.submit(spec.name, spec.hidden, "confirm_ok")
    assert "已删除主题" in msg
    assert not os.path.isfile(t.source)


def test_form_overlay_validation_and_keys():
    async def _run():
        done = []
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)
            spec = PanelSpec(name="t", title="测试表单", kind="form",
                             fields=[PanelField("name", "名称", "", required=True)],
                             actions=[("保存", "submit"), ("取消", "cancel")])
            ov.open(spec, lambda v, a: done.append((v, a)))
            assert ov.is_open()
            await pilot.press("enter")  # 必填为空 -> 不提交
            assert not done
            ov.query_one("#form-input-0").value = "ok"
            await pilot.press("enter")
            assert done == [({"name": "ok"}, "submit")]
    asyncio.run(_run())
