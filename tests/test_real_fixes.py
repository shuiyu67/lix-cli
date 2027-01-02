# -*- coding: utf-8 -*-
"""真机实测暴露的问题回归：FC 轮 content=null、LIX_CWD 工作目录。"""
import os

from lix_core.cli_core import AICLI
from lix_core.cli_display import DisplayMixin
from lix_core.config import apply_workdir


def test_process_thinking_response_none_is_empty_string():
    cli = AICLI.__new__(AICLI)
    assert cli.process_thinking_response(None) == ""


def test_process_code_blocks_none_is_empty_string():
    d = DisplayMixin()
    assert d._process_code_blocks(None) == ""


def test_apply_workdir_switches_and_ignores_missing(monkeypatch, tmp_path):
    old = os.getcwd()
    try:
        monkeypatch.setenv("LIX_CWD", str(tmp_path))
        assert apply_workdir() == os.path.realpath(str(tmp_path))
        assert os.path.realpath(os.getcwd()) == os.path.realpath(str(tmp_path))
        monkeypatch.setenv("LIX_CWD", str(tmp_path / "does-not-exist"))
        assert apply_workdir() is None
        assert os.path.realpath(os.getcwd()) == os.path.realpath(str(tmp_path))
    finally:
        os.chdir(old)
