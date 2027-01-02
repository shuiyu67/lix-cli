"""C2 预算与并发进度面板测试（三主题 + 极简白名单）。"""
import asyncio
from types import SimpleNamespace

import pytest

from lix_core.tui import LixTUI, TEXTUAL_AVAILABLE
from tests.test_tui_streaming import _StreamCli

pytestmark = pytest.mark.skipif(not TEXTUAL_AVAILABLE, reason="textual 未安装")


def _stub_cli():
    snap = SimpleNamespace(session_remaining=1500.0, task_remaining=820.0,
                           turn_remaining=90.0, finalizing=False)
    bg = SimpleNamespace(snapshot=lambda: snap)
    ev = SimpleNamespace(by_kind=lambda kind: [
        {"ts": 1, "kind": "batch_summary",
         "payload": {"concurrency_used": 3, "count": 4, "batch_wall_ms": 120}}])
    ta = SimpleNamespace(
        state=SimpleNamespace(state="ACTIVE"),
        pool=SimpleNamespace(active_models=["m-a", "m-b"]),
        coordinator=SimpleNamespace(last_summary=SimpleNamespace(degraded_level="")),
    )
    cli = _StreamCli()
    cli.budget_guard = bg
    cli.event_log = ev
    cli.team_agent = ta
    return cli


def test_team_panel_shows_budget_concurrency_roles():
    async def _run():
        app = LixTUI(_stub_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            txt, visible = app._team_panel_text(27)
            assert visible is True
            plain = str(txt)
            assert "预算" in plain and "会话1500s" in plain
            assert "并发" in plain and "3 路" in plain
            assert "协作" in plain and "ACTIVE" in plain and "m-a,m-b" in plain
    asyncio.run(_run())


def test_team_panel_hidden_in_minimal_mode(monkeypatch):
    monkeypatch.setattr("lix_core.minimal_tools.is_minimal_enabled", lambda: True)

    async def _run():
        app = LixTUI(_stub_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            txt, visible = app._team_panel_text(27)
            assert visible is False
            assert str(txt) == ""
    asyncio.run(_run())


def test_team_panel_hidden_when_no_activity():
    async def _run():
        app = LixTUI(_StreamCli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            _, visible = app._team_panel_text(27)
            assert visible is False
    asyncio.run(_run())


def test_team_panel_theme_tokens_work_for_all_three_themes():
    async def _run():
        app = LixTUI(_stub_cli())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            for theme in ("obsidian", "amber", "paper"):
                try:
                    app.theme = theme
                except Exception:
                    pytest.skip("主题名与当前构建不匹配")
                await pilot.pause()
                txt, visible = app._team_panel_text(27)
                assert visible is True and "预算" in str(txt)
    asyncio.run(_run())
