# -*- coding: utf-8 -*-
"""Shared pytest fixtures for Lix CLI tests.

Isolates TUI user preferences (`prefs_path`) and custom themes (`themes_dir`)
into per-test temporary directories so tests never touch real `~/.lix/` and
existing TUI tests are not interrupted by the first-run onboarding wizard.
"""
import json
import os

import pytest


@pytest.fixture(autouse=True)
def _isolate_tui_user_state(tmp_path_factory, monkeypatch):
    from lix_core import tui_controls

    root = tmp_path_factory.mktemp("lix_tui_state")
    prefs_file = root / "tui_prefs.json"
    themes_folder = root / "themes"
    themes_folder.mkdir(parents=True, exist_ok=True)
    prefs_file.write_text(
        json.dumps({"onboarded": True}, ensure_ascii=False),
        encoding="utf-8",
    )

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
    return root
