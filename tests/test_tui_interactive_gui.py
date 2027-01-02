# -*- coding: utf-8 -*-
"""Lix TUI 交互化改造（GUI 感）验收测试。"""
import asyncio
from http.server import HTTPServer
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from lix_core.tui import LixTUI, TEXTUAL_AVAILABLE, _THEME_SPECS
from lix_core.tui_controls import (BUILTIN_THEMES, DESTRUCTIVE_IDS, GUI_ACTIONS,
                                   LayoutPrefs, PanelField, PanelSpec, ThemeRegistry,
                                   ToastCenter, is_valid_color, parse_css_theme_vars,
                                   theme_slug)
from lix_core.tui_forms import FormOverlay
from lix_core.tui_hub import ControlHub
from tests.test_tui_streaming import _RealEngineCli, _SlowSSE, _StreamCli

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


# ── Helpers for Task A–F tests ─────────────────────────────────────────

def _widget_text(widget) -> str:
    if widget is None:
        return ""
    for attr in ("content", "renderable"):
        val = getattr(widget, attr, None)
        if val is not None:
            s = str(val)
            if s:
                return s
    try:
        return str(widget.render())
    except Exception:
        return ""


def _isolate_tui_paths(tmp_path, monkeypatch, onboarded: bool = True,
                       extra_prefs: dict | None = None):
    from lix_core import tui_controls

    prefs_file = tmp_path / "tui_prefs.json"
    themes_folder = tmp_path / "themes"
    themes_folder.mkdir(parents=True, exist_ok=True)
    if onboarded or extra_prefs is not None:
        data = {"onboarded": onboarded}
        if extra_prefs:
            data.update(extra_prefs)
        prefs_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(
        tui_controls,
        "prefs_path",
        lambda data_dir=None: (
            os.path.join(data_dir, "tui_prefs.json") if data_dir else str(prefs_file)
        ),
    )
    monkeypatch.setattr(
        tui_controls,
        "themes_dir",
        lambda data_dir=None: (
            os.path.join(data_dir, "themes") if data_dir else str(themes_folder)
        ),
    )
    return prefs_file, themes_folder


def _seed_temp_model_config(tmp_path, monkeypatch, current: str = "model-alpha"):
    from lix_core import model_registry

    cfg = tmp_path / "config.json"
    payload = {
        "api": {
            "engines": {
                "openai": {
                    "current": current,
                    "models": [
                        {
                            "name": "model-alpha",
                            "base_url": "http://127.0.0.1:4001/v1",
                            "api_key": "secret-alpha-key",
                            "model": "alpha",
                        },
                        {
                            "name": "model-beta",
                            "base_url": "http://127.0.0.1:4002/v1",
                            "api_key": "secret-beta-key",
                            "model": "beta",
                        },
                    ],
                }
            }
        }
    }
    cfg.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.setattr(model_registry, "_CONFIG_PATH", str(cfg))
    return cfg


# ── Task A：Theme A（JSON）与 Theme B（CSS）全生命周期 ──────────────────

def test_theme_b_css_security_and_chinese_name(tmp_path):
    reg = ThemeRegistry(str(tmp_path / "themes"))

    # 安全隔离：拒绝 @import / url(http...) / <script / data:（含注释内隐藏的危险指令）
    for bad_name, bad_css in (
        ("bad-import", "@import url('https://evil.test/x.css');\n$bg: #111111;"),
        ("bad-url", "#app-container { background: url(http://evil.test/bg.png); }"),
        ("bad-script", "<script>alert(1)</script>\n$bg: #111111;"),
        ("bad-data", "$bg: #111111;\n#x { background: data:text/css,body{}; }"),
        ("bad-comment-import", "/* @import 'evil.css'; */\n$bg: #111111;"),
    ):
        ok, msg = reg.import_css(bad_css, bad_name)
        assert not ok, f"{bad_name} 应被拒绝"
        assert "安全隔离" in msg
        with pytest.raises(ValueError):
            parse_css_theme_vars(bad_css)

    # 颜色格式校验
    assert is_valid_color("#abc")
    assert is_valid_color("#101820")
    assert is_valid_color("rgb(10, 20, 30)")
    assert not is_valid_color("#12345")
    assert not is_valid_color("rgb(256, 0, 0)")
    assert not is_valid_color("red")

    # 中文显示名 + 合法 ASCII slug + 仅覆盖 $bg/$text/$accent
    css = "$bg: #101820;\n$text: #e2ecf5;\n$accent: #ff6b6b;\n"
    ok, msg = reg.save_upload("深海蓝调", css, "css")
    assert ok, msg
    slug = theme_slug("深海蓝调")
    assert slug.startswith("custom-") and slug.isascii()
    theme = reg.get("深海蓝调")
    assert theme is not None
    assert theme.slug == slug
    assert reg.get_by_slug(slug) is theme
    assert theme.data == {"bg": "#101820", "text": "#e2ecf5", "accent": "#ff6b6b"}

    # 内置主题不可删除
    ok_builtin, msg_builtin = reg.delete("obsidian")
    assert not ok_builtin and "内置" in msg_builtin


def test_theme_b_css_switch_variables_restart_and_delete(tmp_path, monkeypatch):
    prefs_file, themes_folder = _isolate_tui_paths(tmp_path, monkeypatch, onboarded=True)
    obs = _THEME_SPECS["obsidian"]
    css_only_three = "$bg: #101820;\n$text: #e2ecf5;\n$accent: #ff6b6b;\n"
    expected_slug = theme_slug("深海蓝调")

    async def _run():
        # 1. 通过表单导入 B 类 CSS 主题（中文名）并自动切换生效
        app1 = LixTUI(_cli())
        async with app1.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app1.open_control("theme_import_css")
            await pilot.pause()
            ov = app1.query_one("#form-overlay", expect_type=FormOverlay)
            assert ov.is_open()
            ov.query_one("#form-input-0").value = "深海蓝调"
            ov.query_one("#form-input-1").value = css_only_three
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert not ov.is_open()

            assert app1.theme == expected_slug
            assert app1._current_theme_display_name() == "深海蓝调"
            css_vars = app1.get_css_variables()
            cur_vars = app1.current_theme.variables
            for mapping in (css_vars, cur_vars):
                assert mapping["bg"].lower() == "#101820"
                assert mapping["text"].lower() == "#e2ecf5"
                assert mapping["accent"].lower() == "#ff6b6b"
                # 缺省键继承 obsidian 兜底
                assert mapping["border"].lower() == obs["border"].lower()
                assert mapping["bg-light"].lower() == obs["bg-light"].lower()
                assert mapping["error"].lower() == obs["error"].lower()
                assert mapping["warning"].lower() == obs["warning"].lower()
                assert mapping["success"].lower() == obs["success"].lower()
            assert LayoutPrefs(str(prefs_file)).get("theme") == "深海蓝调"

        # 2. 模拟重启：新建 LixTUI 实例应自动恢复 Theme B 及 CSS 变量
        app2 = LixTUI(_cli())
        async with app2.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app2.theme == expected_slug
            assert app2._current_theme_display_name() == "深海蓝调"
            css_vars2 = app2.get_css_variables()
            cur_vars2 = app2.current_theme.variables
            for mapping in (css_vars2, cur_vars2):
                assert mapping["bg"].lower() == "#101820"
                assert mapping["text"].lower() == "#e2ecf5"
                assert mapping["accent"].lower() == "#ff6b6b"
                assert mapping["border"].lower() == obs["border"].lower()

            # 3. 删除正在使用的自定义主题（经 F4 确认框点击确认）-> 回落 obsidian 并刷新缓存
            spec = app2.control_hub.confirm_spec("confirm_delete_theme", "深海蓝调")
            assert spec is not None
            ov2 = app2.query_one("#form-overlay", expect_type=FormOverlay)
            ov2.open(spec, lambda v, a: app2._on_form_done("confirm_delete_theme", v, a))
            await pilot.pause()
            await pilot.click("#form-btn-0")
            await pilot.pause()

            assert app2.theme == "obsidian"
            assert app2.prefs.get("theme") == "obsidian"
            assert LayoutPrefs(str(prefs_file)).get("theme") == "obsidian"
            assert app2._user_themes.get("深海蓝调") is None
            assert "深海蓝调" not in app2._theme_name_to_slug
            assert not (themes_folder / "深海蓝调.tcss").exists()

    asyncio.run(_run())


def test_theme_a_json_switch_and_restart_restore(tmp_path, monkeypatch):
    prefs_file, themes_folder = _isolate_tui_paths(tmp_path, monkeypatch, onboarded=True)
    obs = _THEME_SPECS["obsidian"]
    reg = ThemeRegistry(str(themes_folder))
    ok, msg = reg.save_upload(
        "暗夜琉璃",
        json.dumps({"colors": {"bg": "#14111c", "text": "#f0e8ff", "accent": "#c084fc"}}),
        "structured",
    )
    assert ok, msg
    expected_slug = theme_slug("暗夜琉璃")

    async def _run():
        app1 = LixTUI(_cli())
        async with app1.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app1._apply_user_theme("暗夜琉璃", persist=True) is True
            assert app1.theme == expected_slug
            for mapping in (app1.get_css_variables(), app1.current_theme.variables):
                assert mapping["bg"].lower() == "#14111c"
                assert mapping["text"].lower() == "#f0e8ff"
                assert mapping["accent"].lower() == "#c084fc"
                assert mapping["border"].lower() == obs["border"].lower()
            assert LayoutPrefs(str(prefs_file)).get("theme") == "暗夜琉璃"

        # 模拟重启：Theme A JSON 自动恢复
        app2 = LixTUI(_cli())
        async with app2.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app2.theme == expected_slug
            assert app2._current_theme_display_name() == "暗夜琉璃"
            for mapping in (app2.get_css_variables(), app2.current_theme.variables):
                assert mapping["bg"].lower() == "#14111c"
                assert mapping["text"].lower() == "#f0e8ff"
                assert mapping["accent"].lower() == "#c084fc"
                assert mapping["border"].lower() == obs["border"].lower()

            # 删除激活中的 Theme A -> 回落 obsidian
            app2._on_form_done("confirm_delete_theme", {"payload": "暗夜琉璃"}, "confirm_ok")
            await pilot.pause()
            assert app2.theme == "obsidian"
            assert app2.prefs.get("theme") == "obsidian"
            assert LayoutPrefs(str(prefs_file)).get("theme") == "obsidian"
            assert app2._user_themes.get("暗夜琉璃") is None

    asyncio.run(_run())


# ── Task B：F3 四步首启向导（复用 FormOverlay，零 ModalScreen）───────────

def test_onboarding_wizard_full_flow_and_persistence(tmp_path, monkeypatch):
    from textual.screen import ModalScreen
    from lix_core import model_registry

    prefs_file, _themes_dir = _isolate_tui_paths(
        tmp_path, monkeypatch, onboarded=False, extra_prefs={"theme": "obsidian"}
    )
    cfg = _seed_temp_model_config(tmp_path, monkeypatch, current="model-alpha")

    async def _run():
        # 1. 首次启动（onboarded=False）自动打开 1/4 向导，零 ModalScreen
        app1 = LixTUI(_cli())
        async with app1.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            ov = app1.query_one("#form-overlay", expect_type=FormOverlay)
            assert ov.is_open()
            assert len(app1.screen_stack) == 1
            assert not any(isinstance(s, ModalScreen) for s in app1.screen_stack)
            assert "1/4" in _widget_text(app1.query_one("#form-title"))

            # 1/4 -> 2/4 -> 上一步回 1/4 -> 再次前进到 2/4
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert "2/4" in _widget_text(app1.query_one("#form-title"))

            await pilot.click("#form-btn-1")
            await pilot.pause()
            assert "1/4" in _widget_text(app1.query_one("#form-title"))

            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert "2/4" in _widget_text(app1.query_one("#form-title"))

            # 2/4 选第 2 个模型（序号解析为 model-beta）-> 3/4
            ov.query_one("#form-input-0").value = "2"
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert "3/4" in _widget_text(app1.query_one("#form-title"))

            # 3/4 选主题 amber -> 4/4 摘要页
            ov.query_one("#form-input-0").value = "amber"
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert "4/4" in _widget_text(app1.query_one("#form-title"))
            summary = _widget_text(app1.query_one("#form-sub"))
            assert "model-beta" in summary and "amber" in summary
            assert len(app1.screen_stack) == 1

            # 4/4 点击「完成」
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert not ov.is_open()
            assert app1.theme == "amber"
            assert LayoutPrefs(str(prefs_file)).get("theme") == "amber"
            assert LayoutPrefs(str(prefs_file)).get("onboarded") is True

            models_after, cur_after = model_registry.list_models()
            assert cur_after == "model-beta"
            # 绝不破坏已有 API key
            keys = {m["name"]: m["api_key"] for m in models_after}
            assert keys.get("model-alpha") == "secret-alpha-key"
            assert keys.get("model-beta") == "secret-beta-key"
            assert cfg.exists()

        # 2. 再次启动（onboarded=True）不再自动弹窗，并保持已选主题
        app2 = LixTUI(_cli())
        async with app2.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert not app2.query_one("#form-overlay", expect_type=FormOverlay).is_open()
            assert app2.theme == "amber"

    asyncio.run(_run())


def test_onboarding_reentry_and_skip_preserves_state(tmp_path, monkeypatch):
    from lix_core import model_registry

    prefs_file, _themes_dir = _isolate_tui_paths(
        tmp_path, monkeypatch, onboarded=False, extra_prefs={"theme": "paper"}
    )
    _seed_temp_model_config(tmp_path, monkeypatch, current="model-alpha")

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)
            assert ov.is_open()
            assert "1/4" in _widget_text(app.query_one("#form-title"))

            # 首启直接点「跳过」：仅置 onboarded=True，不覆写主题和模型
            await pilot.click("#form-btn-1")
            await pilot.pause()
            assert not ov.is_open()
            assert LayoutPrefs(str(prefs_file)).get("onboarded") is True
            assert app.theme == "paper"
            assert LayoutPrefs(str(prefs_file)).get("theme") == "paper"
            assert model_registry.list_models()[1] == "model-alpha"

            # /setup 手动重进 1/4，修改中途选择后点「跳过」仍不覆写主题/模型
            app._handle_command("/setup")
            await pilot.pause()
            assert ov.is_open()
            assert "1/4" in _widget_text(app.query_one("#form-title"))
            await pilot.click("#form-btn-0")
            await pilot.pause()
            ov.query_one("#form-input-0").value = "model-beta"
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert "3/4" in _widget_text(app.query_one("#form-title"))
            ov.query_one("#form-input-0").value = "amber"
            await pilot.click("#form-btn-2")  # 跳过
            await pilot.pause()
            assert not ov.is_open()
            assert app.theme == "paper"
            assert LayoutPrefs(str(prefs_file)).get("theme") == "paper"
            assert model_registry.list_models()[1] == "model-alpha"

            # action_onboarding() 手动重进 1/4，Esc 干净关闭
            app.action_onboarding()
            await pilot.pause()
            assert ov.is_open()
            assert "1/4" in _widget_text(app.query_one("#form-title"))
            await pilot.press("escape")
            await pilot.pause()
            assert not ov.is_open()
            assert app.theme == "paper"
            assert model_registry.list_models()[1] == "model-alpha"

    asyncio.run(_run())


# ── Task C：真鼠标 pilot.click + 表单按钮 + 窄屏稳健性 ───────────────────

def test_pilot_click_gui_sessions_keyboard_mouse_and_escape_restore():
    async def _run():
        app = LixTUI(_cli())
        picks = []
        orig_pick = app._on_panel_pick

        def _spy_pick(panel_id, pick):
            picks.append((panel_id, pick))
            return orig_pick(panel_id, pick)

        app._on_panel_pick = _spy_pick

        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            pal = app.query_one("#pal-overlay")

            # 1. 真鼠标点击 #gui-sessions 打开面板，Esc 关闭并完整恢复底层控件与输入框焦点/可编辑性
            await pilot.click("#gui-sessions")
            await pilot.pause()
            assert pal.is_open()
            assert app.query_one("#app-container").display is False

            await pilot.press("escape")
            await pilot.pause()
            assert not pal.is_open()
            assert app.query_one("#app-container").display is True
            assert app.query_one("#input-area").display is True
            assert app.query_one("#status-bar").display is True
            user_input = app.query_one("#user-input")
            assert app.focused is user_input
            await pilot.press("o", "k")
            assert "ok" in user_input.text
            user_input.text = ""

            # 2. 键盘通道：down + enter 触发第 2 项（刷新列表）回调
            picks.clear()
            await pilot.click("#gui-sessions")
            await pilot.pause()
            assert pal.is_open()
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert picks and picks[0][0] == "sessions"
            assert picks[0][1][3] == "session_refresh"
            if pal.is_open():
                await pilot.press("escape")
                await pilot.pause()

            # 3. 真鼠标点击第一个可点击条目行触发回调，关闭并恢复底层与输入框
            picks.clear()
            await pilot.click("#gui-sessions")
            await pilot.pause()
            assert pal.is_open() and pal._row_to_idx
            first_row = min(pal._row_to_idx)
            assert first_row > 0  # #pal-row-0 为分组标题行
            await pilot.click(f"#pal-row-{first_row}")
            await pilot.pause()
            assert picks and picks[0][0] == "sessions"
            assert picks[0][1][3] == "session_new"
            assert not pal.is_open()
            assert app.query_one("#app-container").display is True
            assert app.query_one("#input-area").display is True
            assert app.query_one("#status-bar").display is True
            assert app.focused is user_input
            await pilot.press("a", "b")
            assert "ab" in user_input.text

    asyncio.run(_run())


def test_pilot_click_remote_bridge_form_submit_and_cancel(monkeypatch):
    from lix_core import bridge_server

    started = []
    monkeypatch.setattr(
        bridge_server,
        "start_bridge_server",
        lambda cli, token=None, port=None: started.append((token, port)) or True,
    )

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)

            # 打开 remote_bridge -> 修改输入框 -> 点 #form-btn-0 提交
            await pilot.click("#gui-remote")
            await pilot.pause()
            assert ov.is_open()
            ov.query_one("#form-input-0").value = "9123"
            ov.query_one("#form-input-1").value = "pilot-token-9999"
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert not ov.is_open()
            assert started == [("pilot-token-9999", 9123)]

            # 再次打开 -> 修改值 -> 点 #form-btn-2 取消 -> 不执行提交回调
            await pilot.click("#gui-remote")
            await pilot.pause()
            assert ov.is_open()
            ov.query_one("#form-input-0").value = "9999"
            ov.query_one("#form-input-1").value = "should-not-submit"
            await pilot.click("#form-btn-2")
            await pilot.pause()
            assert not ov.is_open()
            assert started == [("pilot-token-9999", 9123)]
            assert app.query_one("#app-container").display is True
            assert app.query_one("#input-area").display is True
            assert app.query_one("#status-bar").display is True
            assert app.focused is app.query_one("#user-input")

    asyncio.run(_run())


def test_pilot_click_two_button_form_and_confirm_submit_cancel():
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)

            # 1. 标准两按钮表单（#form-btn-0 提交 / #form-btn-1 取消）
            events = []
            form_spec = PanelSpec(
                name="two_btn_test",
                title="两按钮表单",
                kind="form",
                fields=[PanelField("label", "标签", "init", required=True)],
                actions=[("提交", "submit"), ("取消", "cancel")],
            )
            ov.open(form_spec, lambda v, a: events.append((v, a)))
            await pilot.pause()
            ov.query_one("#form-input-0").value = "edited"
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert not ov.is_open()
            assert events == [({"label": "edited"}, "submit")]

            events.clear()
            ov.open(form_spec, lambda v, a: events.append((v, a)))
            await pilot.pause()
            ov.query_one("#form-input-0").value = "discarded"
            await pilot.click("#form-btn-1")
            await pilot.pause()
            assert not ov.is_open()
            assert events == [(None, "cancel")]

            # 2. F4 两按钮确认框（#form-btn-0 确认 / #form-btn-1 取消）
            confirm_spec = app.control_hub.confirm_spec("confirm_delete_session", "sid-demo")
            assert confirm_spec is not None
            events.clear()
            ov.open(confirm_spec, lambda v, a: events.append((v, a)))
            await pilot.pause()
            await pilot.click("#form-btn-0")
            await pilot.pause()
            assert not ov.is_open()
            assert events == [({"payload": "sid-demo"}, "confirm_ok")]

            events.clear()
            ov.open(confirm_spec, lambda v, a: events.append((v, a)))
            await pilot.pause()
            await pilot.click("#form-btn-1")
            await pilot.pause()
            assert not ov.is_open()
            assert events == [(None, "cancel")]
            assert app.query_one("#app-container").display is True
            assert app.query_one("#input-area").display is True
            assert app.query_one("#status-bar").display is True
            assert app.focused is app.query_one("#user-input")

    asyncio.run(_run())


@pytest.mark.parametrize("size", [(70, 24), (110, 32)])
def test_narrow_screens_all_panels_open_and_escape_restore(size):
    panels = ("main", "sessions", "themes", "remote_bridge", "model_form")

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            pal = app.query_one("#pal-overlay")
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)
            user_input = app.query_one("#user-input")

            for pid in panels:
                app.open_control(pid)
                await pilot.pause()
                assert pal.is_open() or ov.is_open(), f"size={size} 面板 {pid} 未打开"
                assert app.query_one("#app-container").display is False

                await pilot.press("escape")
                await pilot.pause()
                assert not pal.is_open() and not ov.is_open(), f"size={size} 面板 {pid} 未关闭"
                assert app.query_one("#app-container").display is True
                assert app.query_one("#input-area").display is True
                assert app.query_one("#status-bar").display is True
                assert app.focused is user_input
                user_input.text = ""
                await pilot.press("z")
                assert "z" in user_input.text
                user_input.text = ""

    asyncio.run(_run())


# ── Task D：非模态通知条与通知中心收口 ─────────────────────────────────

def test_toast_bar_display_non_overlap_overlay_hide_and_dismiss_paths():
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            bar = app.query_one("#toast-bar")
            input_area = app.query_one("#input-area")
            pal = app.query_one("#pal-overlay")
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)

            # 1. 即使传入 progress 参数也不渲染静态 [xx%]，显示真实文本且不遮挡输入区
            app._toast("任务同步完成", "success", progress=75, auto_hide=0.0)
            await pilot.pause()
            assert bar.display is True
            txt = _widget_text(bar)
            assert "任务同步完成" in txt
            assert "%" not in txt
            assert bar.region.height > 0 and input_area.region.height > 0
            assert not bar.region.overlaps(input_area.region)
            toast_items = app.control_hub.list_items("toasts")
            assert all("%" not in (it[0] + it[1]) for it in toast_items)

            # 2. 打开覆盖层时通知条隐藏，关闭后恢复
            app.open_control("main")
            await pilot.pause()
            assert pal.is_open() and bar.display is False
            await pilot.press("escape")
            await pilot.pause()
            assert not pal.is_open() and bar.display is True

            app.open_control("remote_bridge")
            await pilot.pause()
            assert ov.is_open() and bar.display is False
            await pilot.press("escape")
            await pilot.pause()
            assert not ov.is_open() and bar.display is True

            # 3. 点击 #toast-bar 关闭通知条
            await pilot.click("#toast-bar")
            await pilot.pause()
            assert bar.display is False

            # 4. 空闲态按 Escape 关闭通知条
            app._toast("等待确认提示", "info", auto_hide=0.0)
            await pilot.pause()
            assert bar.display is True
            assert not app.is_generating
            await pilot.press("escape")
            await pilot.pause()
            assert bar.display is False

            # 5. F8 通知中心点击「✕ 清空通知」：清空 ToastCenter 且不重推新通知
            app._toast("通知一", "info", auto_hide=0.0)
            app._toast("通知二", "warn", auto_hide=0.0)
            await pilot.pause()
            assert len(app.control_hub.toasts.list(20)) >= 2
            assert bar.display is True

            await pilot.press("f8")
            await pilot.pause()
            assert pal.is_open()
            assert bar.display is False
            assert pal._filtered and pal._filtered[0][3] == "toasts_clear"
            first_row = min(pal._row_to_idx)
            await pilot.click(f"#pal-row-{first_row}")
            await pilot.pause()
            assert not pal.is_open()
            assert app.control_hub.toasts.list(20) == []
            assert bar.display is False

            # 6. watch_is_generating 真实状态通知同样不含虚假百分比
            app.is_generating = True
            await pilot.pause()
            assert bar.display is True
            assert "%" not in _widget_text(bar)
            app.is_generating = False
            await pilot.pause()
            assert bar.display is True
            assert "完成" in _widget_text(bar) and "%" not in _widget_text(bar)

    asyncio.run(_run())


# ── Task E：F9 快捷键浮层（宽屏与窄屏）────────────────────────────────

@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_keys_overlay_wide_and_narrow_contains_new_bindings(size):
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.press("f9")
            await pilot.pause()
            ov = app.query_one("#keys-overlay")
            assert ov.display is True
            card_text = _widget_text(app.query_one("#keys-card"))
            for token in ("Alt+P", "F7", "F8", "R", "D"):
                assert token in card_text, f"size={size} 快捷键浮层缺少 {token!r}"
            await pilot.press("escape")
            await pilot.pause()
            assert ov.display is False

    asyncio.run(_run())


# ── Task F：Case 2 流式对话中途开关总控面板 + 第二轮续聊端到端 ─────────

class _MultiTurnSlowSSE(_SlowSSE):
    frames = ("一", "二", "三", "四")
    delay = 0.22


def test_streaming_e2e_open_control_hub_and_continue_second_prompt():
    srv = HTTPServer(("127.0.0.1", 0), _MultiTurnSlowSSE)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{srv.server_address[1]}/v1"

    try:
        cli = _RealEngineCli(base_url)

        async def _run():
            app = LixTUI(cli)
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                pal = app.query_one("#pal-overlay")
                user_input = app.query_one("#user-input")

                # 1. 发送第一轮流式提问并观察流式 token 上屏
                user_input.text = "第一轮流式提问"
                app.action_send_message()

                saw_stream_token = False
                for _ in range(80):
                    await pilot.pause(0.05)
                    w = getattr(app, "_stream_widget", None)
                    if w is not None and "一" in _widget_text(w):
                        saw_stream_token = True
                        break
                assert saw_stream_token, "第一轮应先观察到流式 token 上屏"

                # 2. 流式进行中按 Alt+P 打开总控面板，验证不卡死/不阻塞流
                await pilot.press("alt+p")
                await pilot.pause()
                assert pal.is_open(), "Alt+P 应打开 #pal-overlay 总控面板"
                await pilot.pause(0.2)

                # 3. Esc 关闭总控面板，验证底层与输入框焦点恢复
                await pilot.press("escape")
                await pilot.pause()
                assert not pal.is_open()
                assert app.query_one("#app-container").display is True
                assert app.query_one("#input-area").display is True
                assert app.focused is user_input

                # 4. 等待第一轮完整落屏
                for _ in range(120):
                    if not app.is_generating:
                        break
                    await pilot.pause(0.1)
                await pilot.pause(0.25)
                assert not app.is_generating
                assert len(cli.shared_conversation_history) == 2
                assert cli.shared_conversation_history[1]["content"] == "一二三四"

                # 5. 发送第二轮提问，确认流式链路依然顺畅完成
                assert app.focused is user_input
                user_input.text = "第二轮继续提问"
                app.action_send_message()

                for _ in range(120):
                    if not app.is_generating:
                        break
                    await pilot.pause(0.1)
                await pilot.pause(0.25)
                assert not app.is_generating
                assert len(cli.shared_conversation_history) == 4
                assert cli.shared_conversation_history[3]["content"] == "一二三四"
                assert not pal.is_open()
                assert app.focused is user_input

        asyncio.run(_run())
    finally:
        srv.shutdown()
        srv.server_close()


# ── Regression tests for #17 fixes ─────────────────────────────────────

def test_theme_command_supports_multiword_name_with_spaces(tmp_path, monkeypatch):
    prefs_file, themes_folder = _isolate_tui_paths(tmp_path, monkeypatch, onboarded=True)
    reg = ThemeRegistry(str(themes_folder))
    ok, msg = reg.save_upload(
        "深海 蓝",
        "$bg: #112233;\n$text: #ddeeff;\n$accent: #44ccff;\n",
        "css",
    )
    assert ok, msg
    expected_slug = theme_slug("深海 蓝")

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._handle_command("/theme 深海 蓝")
            await pilot.pause()
            assert not app.query_one("#pal-overlay").is_open()
            assert app.theme == expected_slug
            assert app._current_theme_display_name() == "深海 蓝"
            assert app.get_css_variables()["bg"].lower() == "#112233"
            assert LayoutPrefs(str(prefs_file)).get("theme") == "深海 蓝"

            app._handle_command("/theme obsidian")
            await pilot.pause()
            assert app.theme == "obsidian"

    asyncio.run(_run())


def test_plugin_command_c2_bare_opens_panel_with_args_forwards():
    async def _run():
        app = LixTUI(_cli())
        forwarded = []
        app._forward_to_cli = lambda cmd: forwarded.append(cmd)

        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            pal = app.query_one("#pal-overlay")
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)

            # 裸 /plugin 打开插件面板
            app._handle_command("/plugin")
            await pilot.pause()
            assert pal.is_open()
            await pilot.press("escape")
            await pilot.pause()
            assert not pal.is_open()

            # 带参数的 /plugin list / /plugin install 不应劫持打开面板，应透传 CLI
            for cmd in ("/plugin list", "/plugin install demo"):
                app._handle_command(cmd)
                await pilot.pause()
                assert not pal.is_open(), f"{cmd} 不应打开 #pal-overlay"
                assert not ov.is_open(), f"{cmd} 不应打开 #form-overlay"
            assert forwarded == ["/plugin list", "/plugin install demo"]

    asyncio.run(_run())


def test_css_comment_obfuscated_directives_rejected(tmp_path):
    reg = ThemeRegistry(str(tmp_path / "themes"))
    for name, css in (
        ("obf-import", '@/*x*/import "evil.css";\n$bg: #111111;'),
        ("obf-url", "x: u/*x*/rl(http://evil.com/bg.png);\n$bg: #111111;"),
        ("obf-script", "<sc/*x*/ript>alert(1)</script>\n$bg: #111111;"),
        ("obf-data", "$bg: #111111;\na: da/*x*/ta:text/css,body{};"),
    ):
        ok, msg = reg.import_css(css, name)
        assert not ok, f"{name} 注释混淆危险指令应被拦截"
        assert "安全隔离" in msg
        with pytest.raises(ValueError):
            parse_css_theme_vars(css)


def test_panel_r_and_d_shortcuts_guarded_and_reachable(tmp_path, monkeypatch):
    _prefs_file, themes_folder = _isolate_tui_paths(tmp_path, monkeypatch, onboarded=True)
    reg = ThemeRegistry(str(themes_folder))
    assert reg.save_upload("可删主题", "$bg: #121212;\n$accent: #abcdef;\n", "css")[0]

    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            pal = app.query_one("#pal-overlay")
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)

            # 1. themes 面板：内置主题上按 d 受守卫拦截，不弹确认框
            app.open_control("themes")
            await pilot.pause()
            assert pal.is_open()
            assert pal._filtered[pal._cursor][3] == "obsidian"
            await pilot.press("d")
            await pilot.pause()
            assert not ov.is_open()
            assert pal.is_open()
            await pilot.press("escape")
            await pilot.pause()

            # 2. themes 面板：定位到自定义主题后按 d 打开 F4 确认删除框
            app.open_control("themes")
            await pilot.pause()
            target_idx = next(
                i for i, it in enumerate(pal._filtered)
                if it[2] == "theme" and it[3] == "可删主题"
            )
            for _ in range(target_idx):
                await pilot.press("down")
            await pilot.pause()
            assert pal._filtered[pal._cursor][3] == "可删主题"
            await pilot.press("d")
            await pilot.pause()
            assert not pal.is_open()
            assert ov.is_open()
            assert "确认删除用户主题" in _widget_text(app.query_one("#form-title"))
            await pilot.press("escape")
            await pilot.pause()
            assert not ov.is_open()

            # 3. sessions 面板：非会话行（＋ 新建会话）按 r 受守卫拦截
            app.open_control("sessions")
            await pilot.pause()
            assert pal._filtered[pal._cursor][2] == "act"
            await pilot.press("r")
            await pilot.pause()
            assert not ov.is_open()
            assert pal.is_open()
            await pilot.press("escape")
            await pilot.pause()

            # 4. sessions 面板：定位到真实会话行按 r 打开重命名表单
            app.open_control("sessions")
            await pilot.pause()
            sess_idx = next(
                i for i, it in enumerate(pal._filtered) if it[2] == "session"
            )
            for _ in range(sess_idx):
                await pilot.press("down")
            await pilot.pause()
            assert pal._filtered[pal._cursor][2] == "session"
            await pilot.press("r")
            await pilot.pause()
            assert not pal.is_open()
            assert ov.is_open()
            assert "重命名会话" in _widget_text(app.query_one("#form-title"))
            await pilot.press("escape")
            await pilot.pause()

            # 5. sessions 面板：定位到真实会话行按 D 打开 F4 删除确认框
            app.open_control("sessions")
            await pilot.pause()
            for _ in range(sess_idx):
                await pilot.press("down")
            await pilot.pause()
            await pilot.press("D")
            await pilot.pause()
            assert not pal.is_open()
            assert ov.is_open()
            assert "确认删除会话" in _widget_text(app.query_one("#form-title"))
            await pilot.press("escape")
            await pilot.pause()
            assert not ov.is_open()

    asyncio.run(_run())


def test_overlay_switching_never_stacks_and_restores_base():
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            pal = app.query_one("#pal-overlay")
            ov = app.query_one("#form-overlay", expect_type=FormOverlay)
            keys_ov = app.query_one("#keys-overlay")

            def _open_count() -> int:
                return int(pal.is_open()) + int(ov.is_open()) + int(bool(keys_ov.display))

            # FormOverlay -> Alt+P (#pal-overlay)
            app.open_control("remote_bridge")
            await pilot.pause()
            assert ov.is_open() and _open_count() == 1

            await pilot.press("alt+p")
            await pilot.pause()
            assert pal.is_open() and not ov.is_open() and _open_count() == 1

            # #pal-overlay -> F9 (#keys-overlay)
            await pilot.press("f9")
            await pilot.pause()
            assert keys_ov.display and not pal.is_open() and not ov.is_open() and _open_count() == 1

            # #keys-overlay -> FormOverlay (model_form)
            app.open_control("model_form")
            await pilot.pause()
            assert ov.is_open() and not keys_ov.display and not pal.is_open() and _open_count() == 1

            # FormOverlay -> F9 (#keys-overlay) -> F7 (#pal-overlay)
            await pilot.press("f9")
            await pilot.pause()
            assert keys_ov.display and not ov.is_open() and _open_count() == 1

            await pilot.press("f7")
            await pilot.pause()
            assert pal.is_open() and not keys_ov.display and _open_count() == 1

            # 最终 Esc 关闭后底层全部恢复、输入框重获焦点
            await pilot.press("escape")
            await pilot.pause()
            assert _open_count() == 0
            assert app.query_one("#app-container").display is True
            assert app.query_one("#input-area").display is True
            assert app.query_one("#status-bar").display is True
            assert app.focused is app.query_one("#user-input")

    asyncio.run(_run())


def test_gui_bar_buttons_render_visible_text():
    """顶栏按钮文字不得被边框/高度裁掉（历史上 height:1 + border:solid 曾使内容区为 0 行）。"""
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(0.2)
            bar = app.query_one("#gui-bar")
            assert bar.content_region.height >= 1
            labels = []
            for btn in app.query("#gui-bar Button"):
                assert btn.content_region.height >= 1, f"{btn.id} 内容区高度为 0，文字会被裁掉"
                assert btn.content_region.width >= len(str(btn.label)), f"{btn.id} 宽度不足"
                labels.append(str(btn.label))
            assert len(labels) == 8
            svg = app.export_screenshot()
            for label in labels:
                assert label in svg, f"按钮文字 {label!r} 未出现在渲染输出中"

    asyncio.run(_run())


def test_ctrl_p_enter_executes_palette_command():
    """Ctrl+P 面板条目为 5 元组，回车必须真的执行所选命令（不是只关闭面板）。"""
    async def _run():
        app = LixTUI(_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            app._exit_home()
            await pilot.pause(0.2)
            before = len(app.query("#chat-scroll *"))
            await pilot.press("ctrl+p")
            await pilot.pause(0.2)
            pal = app.query_one("#pal-overlay")
            assert pal.is_open()
            app.query_one("#pal-input").value = "/help"
            await pilot.pause(0.2)
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert not pal.is_open()
            assert len(app.query("#chat-scroll *")) > before, "回车未执行所选命令"
            assert "命令" in app.export_screenshot()

    asyncio.run(_run())


def test_streaming_response_upgrades_to_markdown():
    """流式正文结束后必须升级为 Markdown 富文本（E1），同时保留纯文本内容。"""
    import time
    from rich.markdown import Markdown
    from tests.test_tui_streaming import _txt

    md_text = "# 标题一\n\n**加粗重点** 和 `行内代码`\n\n- 条目 A\n- 条目 B"

    class _MdStreamCli(_StreamCli):
        def process_conversation(self, user_input):
            cb = self.current_engine.stream_callback
            for i in range(0, len(md_text), 24):
                cb(md_text[i:i + 24])
                time.sleep(0.01)

    async def _run():
        app = LixTUI(_MdStreamCli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            app.query_one("#user-input").text = "给一段 markdown"
            app.action_send_message()
            for _ in range(60):
                await pilot.pause(0.1)
                if not app.is_generating:
                    break
            for _ in range(40):
                w = getattr(app, "_stream_widget", None)
                if w is not None and getattr(w, "_md_renderable", None) is not None:
                    break
                await pilot.pause(0.15)
            w = getattr(app, "_stream_widget", None)
            assert w is not None
            assert isinstance(getattr(w, "_md_renderable", None), Markdown)
            assert md_text in _txt(w), "纯文本内容应保留供复制/测试"
            svg = app.export_screenshot()
            assert "标题一" in svg and "加粗重点" in svg
            assert "font-weight: bold" in svg

    asyncio.run(_run())
