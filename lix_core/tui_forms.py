# -*- coding: utf-8 -*-
"""Lix TUI 表单 / 向导 / 确认框覆盖层（同屏显示，不用 ModalScreen）。

固定控件池（8 字段槽 + 4 按钮槽），只 update/show/hide，不做动态 mount/unmount，
规避本机 ModalScreen/AwaitRemove 剪枝死锁与挂载竞态。点击 + 键盘双通道等价。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from rich.text import Text
from textual.containers import Container, Horizontal, Vertical
from textual.widgets import Button, Input, Static

from .tui_controls import PanelField, PanelSpec

MAX_FIELDS = 8
MAX_BUTTONS = 4


class FormOverlay(Vertical):
    """统一表单 / 向导 / 确认覆盖层。"""

    DEFAULT_CSS = """
    FormOverlay {
        display: none;
        dock: top;
        layer: 5;
        width: 100%;
        height: 100%;
        align: center middle;
        background: $bg;
    }
    #form-box {
        width: 82;
        max-width: 94%;
        height: auto;
        max-height: 90%;
        background: $bg-light;
        border: solid $border-strong;
        padding: 1 2;
    }
    #form-title { height: 2; color: $accent; text-style: bold; }
    #form-sub { height: 2; color: $text-muted; }
    .form-field-label { height: 1; color: $label; }
    .form-input { height: 1; border: none; background: $bg; padding: 0 1; margin: 0 0 1 0; }
    .form-input:focus { border: none; }
    #form-buttons { height: 3; align: left middle; }
    #form-buttons Button { min-width: 14; margin-right: 1; }
    #form-msg { height: 2; color: $warning; }
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._spec: Optional[PanelSpec] = None
        self._on_done: Optional[Callable[[Optional[Dict[str, str]], Optional[str]], None]] = None
        self._open = False
        self._focus_idx = 0
        self._btn_idx = 0
        self._fields: List[Any] = []
        self._labels: List[Any] = []
        self._buttons: List[Any] = []
        self._slot_fields: List[PanelField] = []
        self._slot_buttons: List[Any] = []
        self._base_ids = ("#tui-header", "#gui-bar", "#app-container", "#input-area", "#status-bar")

    def compose(self):
        with Container(id="form-box"):
            yield Static("", id="form-title", markup=False)
            yield Static("", id="form-sub", markup=False)
            with Vertical(id="form-field-slots"):
                for i in range(MAX_FIELDS):
                    yield Static("", classes="form-field-label", markup=False, id=f"form-label-{i}")
                    yield Input(placeholder="", classes="form-input", id=f"form-input-{i}")
            with Horizontal(id="form-buttons"):
                for i in range(MAX_BUTTONS):
                    yield Button("", variant="primary", id=f"form-btn-{i}")
            yield Static("", id="form-msg", markup=False)

    def on_mount(self):
        self._fields = [self.query_one(f"#form-input-{i}", expect_type=Input)
                        for i in range(MAX_FIELDS)]
        self._labels = [self.query_one(f"#form-label-{i}", expect_type=Static)
                        for i in range(MAX_FIELDS)]
        self._buttons = [self.query_one(f"#form-btn-{i}", expect_type=Button)
                         for i in range(MAX_BUTTONS)]
        for w in list(self._fields) + list(self._labels) + list(self._buttons):
            w.display = False
        self._hide_base(False)

    def _hide_base(self, hide: bool):
        for wid in self._base_ids:
            try:
                self.app.query_one(wid).display = not hide
            except Exception:
                pass

    def is_open(self) -> bool:
        return self._open

    def open(self, spec: PanelSpec,
             on_done: Callable[[Optional[Dict[str, str]], Optional[str]], None]):
        self._spec = spec
        self._on_done = on_done
        self._open = True
        self.display = True
        self._hide_base(True)
        self._focus_idx = 0
        self._btn_idx = 0
        self._slot_fields = list(spec.fields)[:MAX_FIELDS]
        self._slot_buttons = list(spec.actions)[:MAX_BUTTONS]
        if spec.kind == "confirm":
            self._slot_buttons = [("确认", "confirm_ok"), ("取消", "cancel")]
        elif not self._slot_buttons:
            self._slot_buttons = [("确定", "submit"), ("取消", "cancel")]

        try:
            self.query_one("#form-title", expect_type=Static).update(spec.title)
            self.query_one("#form-sub", expect_type=Static).update(
                spec.subtitle or spec.confirm_text or "Enter 提交 · Tab 切换 · Esc 关闭 · 可点击按钮")
            self.query_one("#form-msg", expect_type=Static).update("")
        except Exception:
            pass

        for i in range(MAX_FIELDS):
            lbl, inp = self._labels[i], self._fields[i]
            if i < len(self._slot_fields):
                f = self._slot_fields[i]
                lbl.update(("*" if f.required else " ") + " " + f.label)
                lbl.display = True
                inp.value = f.value or ""
                inp.placeholder = f.placeholder or ""
                inp.password = bool(f.secret)
                inp.display = True
            else:
                lbl.display = False
                inp.display = False

        for i in range(MAX_BUTTONS):
            btn = self._buttons[i]
            if i < len(self._slot_buttons):
                text, _aid = self._slot_buttons[i]
                btn.label = text
                btn.display = True
            else:
                btn.display = False

        if self._slot_fields:
            try:
                self._fields[0].focus()
            except Exception:
                pass
        else:
            try:
                self._buttons[0].focus()
            except Exception:
                pass

    def close(self, values: Optional[Dict[str, str]] = None,
              action: Optional[str] = None):
        if not self._open:
            return
        self._open = False
        self.display = False
        self._hide_base(False)
        cb = self._on_done
        self._on_done = None
        self._spec = None
        try:
            self.app.query_one("#user-input").focus()
        except Exception:
            pass
        if cb is not None:
            try:
                cb(values, action)
            except Exception:
                pass

    def _values(self) -> Dict[str, str]:
        vals = {f.name: (self._fields[i].value or "").strip()
                for i, f in enumerate(self._slot_fields)}
        if self._spec and getattr(self._spec, "hidden", None):
            vals.update(self._spec.hidden)
        return vals

    def _submit(self):
        vals = self._values()
        for f in self._slot_fields:
            if f.required and not vals.get(f.name):
                try:
                    self.query_one("#form-msg", expect_type=Static).update(
                        f"请填写必填项：{f.label}")
                except Exception:
                    pass
                try:
                    self._fields[self._slot_fields.index(f)].focus()
                except Exception:
                    pass
                return
        self.close(vals, "submit")

    def on_button_pressed(self, event: Button.Pressed):
        if not self._open:
            return
        event.prevent_default()
        event.stop()
        try:
            idx = int(event.button.id.rsplit("-", 1)[1])
        except Exception:
            return
        if idx >= len(self._slot_buttons):
            return
        _label, aid = self._slot_buttons[idx]
        if aid in ("submit", "confirm_ok", "ok", "apply", "save"):
            self._submit()
        else:
            self.close(None, aid)

    def on_input_changed(self, event: Input.Changed):
        if not self._open:
            return
        try:
            self.query_one("#form-msg", expect_type=Static).update("")
        except Exception:
            pass

    def on_key(self, event):
        if not self._open:
            return
        if event.key == "escape":
            event.prevent_default(); event.stop()
            self.close(None, "cancel")
        elif event.key == "tab":
            event.prevent_default(); event.stop()
            n = len(self._slot_fields)
            if n > 0:
                self._focus_idx = (self._focus_idx + 1) % n
                try:
                    self._fields[self._focus_idx].focus()
                except Exception:
                    pass
            else:
                self._btn_idx = (self._btn_idx + 1) % max(1, len(self._slot_buttons))
                try:
                    self._buttons[self._btn_idx].focus()
                except Exception:
                    pass
        elif event.key == "enter":
            # 输入框内 Enter 提交；按钮聚焦时由 Button 自身处理
            focused = getattr(self.app, "focused", None)
            if isinstance(focused, Input):
                event.prevent_default(); event.stop()
                self._submit()
