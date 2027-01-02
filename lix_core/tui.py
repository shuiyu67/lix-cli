"""TUI 界面模块 - Textual TUI 实现（opencode 高仿版）

布局对齐 opencode：
  ┌──────────────────────────────────────────────────────┐
  │ ◆ Lix CLI   <workspace>          <model> [PLAN] │ 顶栏
  ├────────────┬─────────────────────────────────────────┤
  │ SESSIONS   │  ❯ user                                 │
  │  ▸ s1      │    问题…                                 │
  │    s2      │  ● Lix                                  │
  │ FILES      │    回答…                                 │
  │  · src    │  ◈ code_editor edit foo.py          ✓  │
  │            ├─────────────────────────────────────────┤
  │            │ ┃ 输入消息…                    NORMAL   │ composer
  │            │   -- INSERT -- │ Esc 切模式 │ …          │ 模式提示
  ├────────────┴─────────────────────────────────────────┤
  │ 就绪 │ openai │ 12条对话 │ ▓▓▓░░ 1.2k/8k             │ 状态栏
  └──────────────────────────────────────────────────────┘

消息流用 role 标记（❯/●/◈）而非气泡框，代码块保留 Syntax 高亮；
Vim 模态编辑逻辑全部在 vim_keys.py（纯函数可单测），本文件只做按键映射。
"""

import os
import sys
import unicodedata

from .constants import TEXTUAL_AVAILABLE, VERSION
from .tui_controls import (BUILTIN_THEMES, DESTRUCTIVE_IDS, GUI_ACTIONS,
                           LayoutPrefs, PanelSpec, ThemeRegistry)
from .tui_forms import FormOverlay
from .tui_hub import ControlHub

# ── Win32 控制台模式位 ──
# ENABLE_WRAP_AT_EOL_OUTPUT：光标写到行尾后自动换行。底行写满时 conhost 会
# 硬件上滚整屏，表现为"底行内容一多就整屏跳一下 + 留重影"。
# 清掉这一位后，超出右边界的字符直接丢弃，不再触发上滚。
_WIN_ENABLE_WRAP_AT_EOL_OUTPUT = 0x0002
_WIN_ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004


def _compute_anti_wrap_console_mode(current_mode: int) -> int:
    """算出去掉行尾自动换行、但保留 VT 序列处理的控制台模式。"""
    return ((int(current_mode) | _WIN_ENABLE_VIRTUAL_TERMINAL_PROCESSING)
            & ~_WIN_ENABLE_WRAP_AT_EOL_OUTPUT)


if TEXTUAL_AVAILABLE:
    import re
    import time
    import asyncio
    from textual.app import App, ComposeResult
    from textual.theme import Theme
    from textual.containers import Horizontal, Vertical, VerticalScroll, Container
    from typing import Any, Callable, Dict, List, Optional, Tuple
    from textual.widgets import Static, TextArea, Input, Rule, Button
    from textual.widget import Widget
    from textual.screen import ModalScreen
    from textual.reactive import var
    from textual.binding import Binding
    from textual import on
    from .vim_keys import VimInputState
    from .model_registry import parse_context_k, format_context_k
    import os
    from rich.syntax import Syntax
    from rich.panel import Panel
    from rich.box import ROUNDED

    # ── 三套主题（obsidian / amber / paper）──
    # 色值逐项取自 .design/DESIGN.md §1.1（28 个语义名 + $faint / $border-strong）。
    # $faint 仅作装饰色（│ ─ ░ ○），禁止用于任何文字；paper 的
    # SUCCESS/WARNING 采用无障碍修正值 #166534 / #854d0e。
    THEME_ORDER = ["obsidian", "amber", "paper"]

    _THEME_SPECS = {
        "obsidian": {
            "bg": "#06080b", "bg-light": "#0a0e14", "bg-input": "#0a0e14",
            "border": "#18202c", "border-focus": "#5eead4",
            "text": "#c7d5e6", "text-dim": "#98a8bc", "text-muted": "#6a7c93",
            "accent": "#5eead4", "accent2": "#38bdf8",
            "success": "#4ade80", "warning": "#fbbf24", "error": "#f87171",
            "user": "#38bdf8", "ai": "#c7d5e6",
            "tool": "#6a7c93", "tool-err": "#f87171",
            "code-bg": "#0a0e14", "glow": "#5eead4",
            "thinking": "#a78bfa", "welcome-accent": "#5eead4", "black": "#06080b",
            "logo-grad": ("#5eead4", "#38bdf8", "#a78bfa", "#c7d5e6"),
            "cmd": "#a78bfa", "link": "#38bdf8", "status": "#5eead4",
            "label": "#98a8bc", "icon": "#6a7c93",
            "faint": "#3d4c5e", "border-strong": "#232f40",
        },
        "amber": {
            "bg": "#0b0906", "bg-light": "#120f09", "bg-input": "#120f09",
            "border": "#2a2216", "border-focus": "#ffb000",
            "text": "#f0d9a8", "text-dim": "#c6b288", "text-muted": "#9b8a68",
            "accent": "#ffb000", "accent2": "#ff8c42",
            "success": "#a3d977", "warning": "#ffc857", "error": "#e05c4b",
            "user": "#ff8c42", "ai": "#f0d9a8",
            "tool": "#9b8a68", "tool-err": "#e05c4b",
            "code-bg": "#120f09", "glow": "#ffb000",
            "thinking": "#d9a5ff", "welcome-accent": "#ffb000", "black": "#0b0906",
            "logo-grad": ("#ffb000", "#ff8c42", "#d9a5ff", "#f0d9a8"),
            "cmd": "#d9a5ff", "link": "#ff8c42", "status": "#ffb000",
            "label": "#c6b288", "icon": "#9b8a68",
            "faint": "#5a4c36", "border-strong": "#3b3020",
        },
        "paper": {
            "bg": "#f2efe7", "bg-light": "#faf8f2", "bg-input": "#faf8f2",
            "border": "#dbd4c5", "border-focus": "#0f766e",
            "text": "#2b2a26", "text-dim": "#4d4a40", "text-muted": "#6f6959",
            "accent": "#0f766e", "accent2": "#0369a1",
            "success": "#166534", "warning": "#854d0e", "error": "#b91c1c",
            "user": "#0369a1", "ai": "#2b2a26",
            "tool": "#6f6959", "tool-err": "#b91c1c",
            "code-bg": "#faf8f2", "glow": "#0f766e",
            "thinking": "#6d28d9", "welcome-accent": "#0f766e", "black": "#f2efe7",
            "logo-grad": ("#0f766e", "#0369a1", "#6d28d9", "#2b2a26"),
            "cmd": "#6d28d9", "link": "#0369a1", "status": "#0f766e",
            "label": "#4d4a40", "icon": "#6f6959",
            "faint": "#9c9382", "border-strong": "#c3baa7",
        },
    }

    # 语义名（Rich 样式自用）→ CSS 变量名
    _VAR_MAP = {
        "BG": "bg", "BG_LIGHT": "bg-light", "BG_INPUT": "bg-input",
        "BORDER": "border", "BORDER_FOCUS": "border-focus",
        "TEXT": "text", "TEXT_DIM": "text-dim", "TEXT_MUTED": "text-muted",
        "ACCENT": "accent", "ACCENT2": "accent2",
        "SUCCESS": "success", "WARNING": "warning", "ERROR": "error",
        "USER": "user", "AI": "ai", "TOOL": "tool", "TOOL_ERR": "tool-err",
        "CODE_BG": "code-bg", "GLOW": "glow", "THINKING": "thinking",
        "WELCOME_ACCENT": "welcome-accent", "BLACK": "black",
        "LOGO_GRAD": "logo-grad", "CMD": "cmd", "LINK": "link",
        "STATUS": "status", "LABEL": "label", "ICON": "icon",
        "FAINT": "faint", "BORDER_STRONG": "border-strong",
    }

    class _Theme:
        """语义名兼容命名空间（默认 obsidian；不再作为 CSS 硬编码来源）。"""
        pass

    for _name, _value in _THEME_SPECS["obsidian"].items():
        setattr(_Theme, _name.upper(), _value)


    _TUI_CSS = """
    Screen {
        background: $bg;
        overflow: hidden;
        scrollbar-size-vertical: 0;
        transition: background 150ms in_out_cubic;
    }

    #app-container {
        height: 1fr;
        width: 100%;
    }

    /* ── 三栏格网：27 / 1fr / 29，列分隔 1 格 │ ── */
    #sidebar {
        width: 27;
        min-width: 27;
        height: 1fr;
        background: $bg-light;
        border-right: solid $border;
        padding: 0 1;
        display: block;
        transition: width 150ms in_out_cubic, opacity 150ms in_out_cubic;
        overflow: hidden;
    }

    #sidebar.visible {
        display: block;
    }

    #sidebar.hidden {
        display: none;
        width: 0;
        min-width: 0;
        border: none;
        overflow: hidden;
    }

    /* W < 80：f1 呼出浮层抽屉，不挤压中栏 */
    #sidebar.drawer {
        display: block;
        width: 26;
        min-width: 26;
        max-width: 100%;
        dock: left;
        layer: 1;
        height: 1fr;
        border-right: solid $border;
        border-left: none;
        padding: 0 1;
    }

    #inspector {
        width: 29;
        min-width: 29;
        height: 1fr;
        background: $bg-light;
        border-left: solid $border;
        padding: 0 1;
        display: block;
        overflow: hidden;
    }

    .insp-group {
        height: auto;
        color: $text;
        padding: 0 0 1 0;
    }

    #sidebar-tabs {
        height: 1;
        width: 100%;
        dock: top;
        background: $bg;
        padding: 0;
    }
    .sidebar-tab {
        display: block;
        height: 1;
        padding: 0 1;
        color: $text-dim;
    }
    .sidebar-tab:hover {
        color: $text-muted;
    }
    .sidebar-tab-active {
        color: $accent;
        border-bottom: solid $accent;
    }

    #sidebar-content {
        height: 1fr;
        padding: 0;
    }
    .panel-section {
        padding: 0 0 1 0;
        border-bottom: solid $border;
    }
    .panel-section.hidden {
        display: none;
    }
    .panel-title {
        color: $text-dim;
        padding: 0 0 1 0;
    }

    .engine-item {
        padding: 0 1;
        color: $text-muted;
    }
    .engine-item-active {
        padding: 0 1;
        color: $success;
    }
    .tool-item {
        padding: 0 0 0 1;
        color: $text-muted;
    }
    .file-tree-item {
        padding: 0 0 0 1;
        color: $text-muted;
    }
    .file-tree-dir {
        color: $accent;
    }
    .session-item {
        padding: 0 0 0 1;
        color: $text-muted;
    }
    .session-item-active {
        color: $success;
    }
    .plan-badge {
        color: $warning;
    }

    /* ── 命令面板（同屏覆盖层）── */
    #pal-overlay {
        display: none;
        dock: top;
        layer: 1;
        width: 100%;
        height: 100%;
        align: center middle;
        background: $bg;
    }
    #pal-box {
        width: 76;
        max-width: 96%;
        height: auto;
        max-height: 90%;
        background: $bg-light;
        border: solid $border-strong;
        padding: 0 1 1 1;
        margin: 1 2;
    }
    #pal-title {
        color: $text;
        padding: 0 0 0 1;
    }
    #pal-hint {
        color: $text-dim;
        height: 1;
        padding: 0 0 0 1;
    }
    /* ── 快捷键速查浮层（同屏常驻 show/hide，不走 ModalScreen 剪枝）── */
    #keys-overlay {
        display: none;
        dock: top;
        layer: 3;
        width: 100%;
        height: 100%;
        align: center middle;
        background: $bg;
    }
    #keys-card {
        width: 98;
        max-width: 96%;
        height: auto;
        max-height: 92%;
        background: $bg-light;
        border: solid $border-strong;
        padding: 1 2;
        margin: 1 2;
    }
    /* F6 在 W<104 时以右侧浮层抽屉打开右栏，不挤压中栏 */
    #inspector.drawer {
        display: block;
        dock: right;
        layer: 2;
        width: 29;
        min-width: 29;
        background: $bg-light;
        border-left: solid $border-strong;
    }
    /* Input 自带 border，会与 #pal-box 的 tall 边框叠成双层乱码框。
       这里显式去掉 Input 的边框，只保留底色 —— 外层 #pal-box 已经提供了边框。
       height:1 让输入框只占一行，去掉 Textual 默认的 3 行留白。 */
    #pal-input {
        background: $bg;
        border: none;
        height: 1;
        padding: 0 1;
        margin: 0 0 1 0;
    }
    #pal-input:focus {
        border: none;
    }
    #pal-list {
        height: auto;
        max-height: 14;
        scrollbar-color: $text-muted;
        scrollbar-color-hover: $border;
        scrollbar-size-vertical: 1;
    }
    /* 详情行：height 1 + 上 padding 1 会把内容挤出可视区（实测整行不显示），
       改成 height 2，padding 只留左边距 */
    #pal-detail {
        height: 2;
        padding: 0 1 0 1;
        color: $text-dim;
        background: $bg-light;
    }
    .pal-item {
        padding: 0 1;
        color: $text;
    }
    .pal-sel {
        background: $bg-light;
        color: $accent;
    }
    .pal-dim {
        color: $text-dim;
    }
    /* 分组标题：比条目更暗，让层级一眼可辨 */
    .pal-group {
        color: $text-muted;
        text-style: none;
        padding: 1 1 0 1;
    }

    /* ── 中间消息流（W=120 时正文 62 格：64 − 左右各 1 格内边距）── */
    #main {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
    }

    #chat-scroll {
        height: 1fr;
        background: $bg;
        scrollbar-color: $border;
        scrollbar-color-hover: $text-muted;
        padding: 0;
    }

    /* 等待指示条：固定在消息流与输入框之间，不随消息滚动、不参与 mount 竞态。
       AI 处理期间一直刷新 spinner + 累计秒数，避免用户误判卡死。 */
    #stage-line {
        height: 1;
        padding: 0 1;
        color: $thinking;
        text-style: italic;
        display: none;
    }

    #stage-line.active {
        display: block;
    }

    /* opencode 式 role 标记消息行 */
    .msg-user {
        color: $user;
        padding: 1 0 0 1;
    }

    .msg-ai {
        color: $ai;
        padding: 0 1;
    }

    .msg-system {
        color: $accent;
        padding: 0 1;
    }

    .msg-tool-ok {
        color: $tool;
        padding: 0 1;
    }

    .msg-tool-err {
        color: $tool-err;
        padding: 0 1;
    }

    .msg-thinking {
        color: $thinking;
        text-style: italic;
        padding: 0 1;
    }

    .msg-error {
        color: $error;
        padding: 0 1;
    }

    .msg-dim {
        color: $text-dim;
        padding: 0 1;
    }

    .msg-warn {
        color: $warning;
        padding: 0 1;
    }

    .msg-welcome {
        color: $welcome-accent;
        padding: 0 1;
    }

    .msg-welcome-line {
        color: $welcome-accent;
        padding: 0 1;
        opacity: 0;
        transition: opacity 150ms in_out_cubic;
    }

    .msg-welcome-line.visible {
        opacity: 1;
    }

    .msg-system-line {
        color: $accent;
        padding: 0 1;
        opacity: 0;
        transition: opacity 150ms in_out_cubic;
    }

    .msg-system-line.visible {
        opacity: 1;
    }

    .thinking-indicator {
        color: $thinking;
        text-style: italic;
        padding: 0 1;
    }

    .code-block {
        background: $code-bg;
        border: wide $border;
        padding: 0 1;
        margin: 0 2 0 2;
    }

    /* ── 底部 composer：1 行 ─ 规则 + 1 行 U+276F 输入 + 2 行状态 ── */
    #input-area {
        height: 2;
        width: 100%;
        padding: 0;
        background: $bg;
    }

    #input-rule-top {
        height: 1;
        width: 100%;
        margin: 0;          /* Textual Rule 默认 margin: 1 0，必须清零才贴着输入行 */
        color: $border;
        background: $bg;
    }

    #input-rule-bottom {
        display: none;
    }

    #input-line {
        height: 1;
        min-height: 1;
        width: 100%;
        padding: 0 0 0 1;
        background: $bg;
    }

    #input-prompt {
        color: $accent;
        width: 2;
        height: 1;
        background: $bg;
    }

    #user-input {
        height: auto;
        min-height: 1;
        max-height: 10;
        background: $bg;
        color: $text;
        padding: 0;
        border: none;
        width: 1fr;
    }

    #user-input:focus {
        background: $bg;
    }

    #user-input .text-area--cursor {
        color: $accent;
    }

    /* 占位符用 $text-muted（≥4.5:1），绝不用装饰色 $faint */
    #user-input .text-area--placeholder {
        color: $text-muted;
        text-style: none;
    }

    #user-input .text-area--cursor-block,
    #user-input .text-area--cursor {
        background: $text-muted;
    }

    #user-input .text-area--cursor-line {
        background: $bg-light 50%;
    }

    #user-input .text-area--selection {
        background: $glow 40%;
    }

    /* ── Home hero（整块由 Python 按实测尺寸排版，这里只给底色）── */
    #home-hero {
        height: auto;
        width: 100%;
        padding: 0;
        background: $bg;
    }

    /* 提示并入状态栏 L2 右侧，输入行下方不占位 */
    #input-hint {
        height: 0;
        display: none;
    }

    /* ── 斜杠命令 / @文件 内联菜单 ──
       dock: top 让菜单贴在输入框正上方（原来是普通流式容器，
       会被聊天区挤到屏幕底部，还压住状态栏）。
       背景用 mantle（比面板更深一档），边框用 blue，
       与首页信息卡（无边框、灰边）区分开：这是「浮层」，不是「卡片」。 */
    #slash-menu {
        height: 0;
        width: 100%;
        padding: 0;
        display: none;
        dock: top;
        background: $code-bg;
        border: none;
    }

    #slash-menu.visible {
        display: block;
    }

    /* ── 状态栏（iflow 实测：两行，无内边距，紧贴分隔线）── */
    #status-bar {
        height: 2;
        width: 100%;
        background: $bg;
        color: $text;
        padding: 0;
    }

    #status-line-1 {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: $bg;
    }

    #status-line-2 {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: $bg;
    }

    /* ── 顶栏：1 行内容 + 1 行 ─ 规则 ── */
    #tui-header {
        height: 2;
        width: 100%;
        display: block;
        background: $bg;
        color: $text-dim;
        padding: 0 1;
        border-bottom: solid $border;
    }

    /* ── GUI 按钮条：点击直达控制面，与键盘/命令等价 ── */
    #gui-bar {
        height: 1;
        width: 100%;
        background: $bg;
        padding: 0 1;
    }
    #gui-bar Button {
        height: 1;
        min-width: 10;
        margin: 0 1 0 0;
        border: none;
        background: $bg-light;
        color: $text;
        padding: 0 1;
    }
    #gui-bar Button:focus {
        border: none;
        background: $accent;
        color: $bg;
    }
    #toast-bar {
        height: 1;
        width: 100%;
        background: $bg;
        color: $warning;
        padding: 0 1;
        display: none;
    }

    /* Home 态内容留在 #app-container 内，不额外占位 */
    #home-filler {
        display: none;
    }

    .logo-line {
        color: $text-muted;
        text-align: center;
        padding: 0;
    }
    .logo-line-b {
        color: $text;
        text-align: center;
        padding: 0;
    }
    .home-tag {
        color: $text-dim;
        text-align: center;
        padding: 1 0 2 0;
    }
    .hint-line {
        color: $text-dim;
        text-align: right;
        padding: 1 2 0 0;
    }
    .hint-key {
        color: $text;
    }
    .tip-line {
        color: $text-dim;
        text-align: center;
        padding: 2 0 0 0;
    }
    .tip-dot {
        color: $accent2;
    }

    /* ── 消息行（iflow 扁平风：无底色块，只用 > / ● 前缀区分角色）── */
    .msg-user-box {
        color: $text;
        background: $bg;
        padding: 1 0 0 1;
        margin: 0;
    }
    .msg-user-meta {
        color: $text-dim;
        padding: 0 0 1 3;
    }
    .md-body {
        color: $text;
        background: $bg;
        padding: 0 1 0 1;
        margin: 0;
    }
    .tool-row {
        color: $tool;
        padding: 0 0 0 3;
    }
    .tool-detail {
        color: $text-dim;
        padding: 0 0 0 5;
    }

    /* ── 精简欢迎 ── */
    .welcome-compact {
        color: $welcome-accent;
        padding: 1 2;
        border-bottom: solid $border;
    }
    """

    class _TUIBridge:
        """桥接 TUI ↔ AICLI"""
        def __init__(self, cli):
            self.cli = cli

        def engines(self) -> list:
            return list(self.cli.engines.keys())

        def current_engine(self) -> str:
            return self.cli.get_current_engine_name()

        def tools(self) -> list:
            return self.cli.liugin_manager.tools

        def history(self) -> list:
            return self.cli.shared_conversation_history

        def switch_engine(self, name: str) -> bool:
            if name in self.cli.engines:
                self.cli.switch_engine(name)
                return True
            return False

        def sessions(self) -> list:
            mgr = getattr(self.cli, 'session_manager', None)
            if mgr and hasattr(mgr, 'list_sessions'):
                try:
                    return mgr.list_sessions()
                except Exception:
                    return []
            return []

        def plan_mode(self) -> bool:
            return bool(getattr(self.cli, 'plan_mode', False))

        def current_plan(self) -> str:
            return getattr(self.cli, 'current_plan', '') or ""

        def cwd(self) -> str:
            return os.getcwd()


    # ═══════════════════════════════════════════════════
    #  动画辅助组件
    # ═══════════════════════════════════════════════════

    class ThinkingSpinner(Static):
        """动态思考指示器 - 旋转 + 脉冲"""
        FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        DOTS_FRAMES = ["   ", ".  ", ".. ", "..."]

        def __init__(self, **kwargs):
            super().__init__("", **kwargs)
            self._frame = 0
            self._dot_frame = 0
            self._running = False

        def on_mount(self):
            self._running = True
            # 注意：方法名不能用 _animate——Textual Widget.__init__ 里有同名
            # 实例属性（BoundAnimator），会把类方法盖掉导致定时器注册到 None。
            self.set_interval(0.08, self._spin_tick)

        def _spin_tick(self):
            if not self._running:
                return
            spinner = self.FRAMES[self._frame % len(self.FRAMES)]
            dots = self.DOTS_FRAMES[self._dot_frame % len(self.DOTS_FRAMES)]
            self.update(f"  {spinner} 思考中{dots}")
            self._frame += 1
            if self._frame % 3 == 0:
                self._dot_frame += 1

        def stop(self):
            self._running = False


    class AnimatedWelcome(Static):
        """逐行动画显示的欢迎组件"""
        def __init__(self, lines, **kwargs):
            super().__init__("", **kwargs)
            self._lines = lines
            self._current = 0

        def on_mount(self):
            self.set_interval(0.12, self._show_next_line)

        def _show_next_line(self):
            if self._current < len(self._lines):
                current_text = self.renderable
                new_line = self._lines[self._current]
                if self._current == 0:
                    self.update(new_line)
                else:
                    self.update(str(current_text) + "\n" + new_line)
                self._current += 1


    class MessageBubble(Static):
        """带入场动画的消息行"""
        def __init__(self, text, **kwargs):
            super().__init__(text, **kwargs)
            self.styles.opacity = 0

        def on_mount(self):
            # textual >= 8: Widget.opacity 是只读属性，直接 animate 会抛。
            # 动画也不用（在途动画会让 _wait_for_screen 判定泵未就绪）——直接到位。
            self.styles.opacity = 1.0


    class TypewriterBubble(Static):
        """打字机气泡：收到多少就存多少，显示多快自己说了算。

        之前正文流式是 `w.update(整个缓冲区)`，每次重画全部已收内容。
        Textual 会把密集 update 合并成一帧渲染，于是视觉上是「整块突然出现」。

        这里维护两个游标：
            _recv  已从引擎收到的字符数
            _shown 已显示到屏幕的字符数
        定时器按速率推进 _shown，把 [_shown, _recv) 之间的字符显示出来。

        速率自适应有两条：
        1) 跟随模型流速：记录每次 feed 的到达间隔，估出模型吐字速率，
           显示速度贴着它走——模型快就显示快，模型慢就慢慢出，
           既有打字动画感，又不会「模型早已说完，屏幕还在补字」。
        2) 落后兜底：显示落后太多时提速，避免长回答永远追不上。
        """

        TICK = 0.045             # 每帧间隔（秒）
        MIN_CHARS_PER_TICK = 2   # 每帧最少显示字符数
        MAX_CHARS_PER_TICK = 80  # 每帧最多显示字符数
        DEFAULT_CPS = 120.0      # 估不出模型流速时的默认显示速度（字符/秒）
        FINISH_FRACTION = 0.15   # 收尾时每帧吃掉剩余量的比例（≈7 帧打完）
        CATCHUP_THRESHOLD = 300  # 落后超过这个字符数就开始提速
        RATE_WINDOW = 6          # 用最近 N 次 feed 间隔估算模型流速
        # ── 长文降帧：文本越长，Static.update 全量重排越贵（O(全文)），
        #    固定 22fps 会在长回答尾段拖死 UI。超过阈值后限制渲染频率，
        #    跳过的帧里照常攒字（_chars_per_tick 按真实 dt 补偿），观感不变。
        LONG_TEXT = 4000         # 超过这个字符数进入降帧模式
        TICK_LONG = 0.11         # 降帧后的最小渲染间隔（≈9fps）

        def __init__(self, **kwargs):
            super().__init__("", markup=False, **kwargs)
            self._recv = 0
            self._shown = 0
            self._text = ""
            self._timer = None
            self._done_cb = None
            self._feed_times = []   # 最近几次 feed 的到达时刻
            self._feed_chars = []   # 对应的增量字符数
            self._finished = False   # 流是否已结束（结束后才允许停表）
            self._last_tick_at = 0.0  # 上一帧时刻（降帧 dt 补偿用）
            self._last_render = 0.0   # 上一次真正重排的时刻（长文降帧用）
            self._md_renderable = None  # 流式收尾后升级为 Markdown 富文本渲染

        def promote_markdown(self, renderable):
            """流式打字完成后切换为 Markdown 富文本渲染；content 仍保留纯文本供复制/测试。"""
            self._md_renderable = renderable
            self.add_class("md-body")
            self.refresh()

        def render(self):
            if self._md_renderable is not None:
                return self._md_renderable
            return super().render()

        # ── 对外接口 ──

        def feed(self, text: str, arrived_at: float = None):
            """喂入新到的文本。

            arrived_at: 该片在**引擎线程**里的到达时刻（time.monotonic）。
            必须从引擎线程取，不能在这里取——本方法在 UI 线程执行，
            同一轮里多片会被批处理成同一时刻，速率就估不出来了。
            """
            if not text:
                return
            # 防御：finish 之后若还有新内容（多轮共用气泡的情况），重新开表
            if self._finished:
                self._finished = False
            self._text += text
            self._recv = len(self._text)
            self._record_arrival(len(text), arrived_at)
            self._ensure_timer()

        def finish(self, callback=None):
            """流结束：进入快速收尾模式，把剩余内容打完。

            不是一次性全补（那样又变回「整块蹦出来」），
            而是每帧吃掉剩余量的一个比例——7 帧左右打完，约 0.3 秒，
            观感上像「写完了最后几个字」，而不是「啪一下全出来」。
            """
            self._finished = True
            self._done_cb = callback
            self._ensure_timer()

        def _finish_step(self) -> int:
            """收尾阶段这一帧显示多少字符：剩余量的固定比例。"""
            remaining = self._recv - self._shown
            if remaining <= 0:
                return 0
            # 至少 1 字；剩余越多每帧吃得越多（保证帧数恒定，约 7 帧收完）
            step = max(1, int(remaining * self.FINISH_FRACTION))
            return min(remaining, step)

        def stop(self):
            """停表（卸载前调用）"""
            if self._timer is not None:
                try:
                    self._timer.stop()
                except Exception:
                    pass
                self._timer = None

        # ── 内部 ──

        def _record_arrival(self, nchars: int, arrived_at=None):
            """记录一次到达，估算模型吐字速率（字符/秒）"""
            import time as _time
            now = arrived_at if arrived_at is not None else _time.monotonic()
            self._feed_times.append(now)
            self._feed_chars.append(nchars)
            if len(self._feed_times) > self.RATE_WINDOW:
                self._feed_times.pop(0)
                self._feed_chars.pop(0)

        def _model_cps(self) -> float:
            """估算模型流速（字符/秒）。样本不足时返回 0。

            关键：UI 线程忙的时候，引擎连发的几片会在同一瞬间批量到达
            （时间戳完全相同）。用「首尾 span」算总速率会被这种批量整片带偏，
            所以主用**有实际时间间隔的相邻对**：同一时刻到达的不计入。
            若所有样本都挤在同一刻（UI 线程长时间繁忙），退化为「首尾总速率」。
            """
            n = len(self._feed_times)
            if n < 2:
                return 0.0
            chars = 0
            span = 0.0
            for i in range(1, n):
                dt = self._feed_times[i] - self._feed_times[i - 1]
                if dt <= 0.001:
                    # 同一时刻批量到达：这段没有时间跨度，不参与速率计算
                    continue
                chars += self._feed_chars[i]
                span += dt
            if span > 0.001 and chars > 0:
                return chars / span
            # 全部同刻到达：退化为首尾总速率（至少有一个真实跨度）
            total_span = self._feed_times[-1] - self._feed_times[0]
            total_chars = sum(self._feed_chars)
            if total_span > 0.001 and total_chars > 0:
                return total_chars / total_span
            return 0.0

        def on_mount(self):
            self.styles.opacity = 1.0
            self._ensure_timer()

        def _ensure_timer(self):
            """确保定时器在跑。

            气泡是动态 mount 的：feed() 可能早于 on_mount 触发，
            此时 set_interval 会抛异常（widget 还没进消息泵）。
            所以失败时不能就此放弃——挂到 refresh 之后再试一次。
            """
            if self._timer is not None:
                return
            try:
                self._timer = self.set_interval(self.TICK, self._tick)
            except Exception:
                self._timer = None
                # widget 还没挂好：等下一轮 refresh 再试
                try:
                    self.call_after_refresh(self._ensure_timer)
                except Exception:
                    pass

        def _chars_per_tick(self, dt=None) -> int:
            """算这一帧该显示多少字符。

            dt: 距上一帧的真实间隔（秒）。降帧跳过的帧会累计进 dt，
            每帧字符数按 dt 补偿，保证长文降帧后总显示速度不掉。
            基准是模型自己的吐字速度（换算到每帧），
            再叠加「落后兜底」加速：落后越多越快，但有上限。

            模型流速估不出来时（UI 线程闲、几片一次性到达），
            用 DEFAULT_CPS 这个温和的默认值——
            不能瞬间全显示，那样就退回「整块蹦出来」的老观感了。
            """
            frame = dt if (dt and dt > 0) else self.TICK
            # ① 跟随模型流速：模型每帧吐多少就显示多少
            cps = self._model_cps()
            if cps <= 0:
                cps = self.DEFAULT_CPS
            per_tick = cps * frame

            # ② 落后兜底：落后越多越快，避免长回答永远追不上
            lag = self._recv - self._shown
            if lag > self.CATCHUP_THRESHOLD:
                factor = lag / float(max(1, self.CATCHUP_THRESHOLD))
                per_tick *= max(1.0, factor)

            per_tick = max(self.MIN_CHARS_PER_TICK, per_tick)
            # 降帧时每帧上限也要按帧长放大，否则总速率被卡死
            cap = int(self.MAX_CHARS_PER_TICK * max(1.0, frame / self.TICK))
            return int(min(cap, per_tick))

        def _tick(self):
            import time as _time
            if self._shown >= self._recv:
                # 显示已追平收到的内容。
                # 注意：这时不能停表——流还没结束，只是暂时没新内容，
                # 停表会让后续 feed 的文字永远显示不出来。
                # 只有显式 finish() 过才真正收工。
                if self._finished:
                    if self._done_cb is not None:
                        cb, self._done_cb = self._done_cb, None
                        try:
                            cb()
                        except Exception:
                            pass
                    self.stop()
                return
            now = _time.monotonic()
            dt = now - self._last_tick_at if self._last_tick_at else self.TICK
            self._last_tick_at = now
            # 长文降帧：未到最小渲染间隔就跳过本帧（字照攒，dt 会补偿）
            if len(self._text) > self.LONG_TEXT:
                min_dt = self.TICK_LONG if not self._finished else 0.0
                if now - self._last_render < min_dt:
                    return
            self._last_render = now
            if self._finished:
                # 收尾模式：按剩余量的比例吃，快速打完但不是瞬间全出
                n = self._finish_step()
            else:
                n = self._chars_per_tick(min(dt, 0.5))
            self._shown = min(self._recv, self._shown + n)
            self._render_shown()

        def _render_shown(self):
            try:
                self.update(self._text[:self._shown])
            except Exception:
                pass


    class TypingIndicator(Static):
        """打字指示器 - 模拟 AI 正在打字"""
        FRAMES = ["●○○", "○●○", "○○●", "○●○"]

        def __init__(self, **kwargs):
            super().__init__("", **kwargs)
            self._frame = 0
            self._running = False

        def on_mount(self):
            self._running = True
            self.set_interval(0.3, self._tick)

        def _tick(self):
            if not self._running:
                return
            dots = self.FRAMES[self._frame % len(self.FRAMES)]
            self.update(f"  {dots} AI 正在输入")
            self._frame += 1

        def stop(self):
            self._running = False


    class ThinkingBlock(Static):
        """思考块：流式追加 + 可折叠（默认收起，避免长思考刷屏）。

        收起态（默认）：单行 `┆ 思考 1.2k 字 ▸ 最近一句…`。
            字数随分片实时增长，本身就是「它在流」的证据，同时只占一行。
        展开态：标题 + 全文，展开期间照常逐片追加。
        单击切换展开/收起。
        """

        TAIL_CHARS = 32      # 收起态保留的末尾字符数
        MAX_LINES = 300      # 展开态渲染上限，超出则首尾保留、中间省略

        def __init__(self, **kwargs):
            kwargs.setdefault("classes", "msg-thinking")
            kwargs.setdefault("markup", False)
            super().__init__("", **kwargs)
            self._buf = ""
            self._open = False
            self._last_paint = 0.0   # 上次重画时刻（重画节流用）

        # ── 流式追加 ──
        def append(self, chunk):
            # 节流：流式分片可能每秒几十片，收起态虽只画一行，
            # 但每次 update 仍是一次刷新周期。100ms 内的重画直接跳过，
            # 最后一片由 flush_paint / 下一次 append 兜底补画。
            import time as _time
            self._buf += str(chunk)
            now = _time.monotonic()
            if now - self._last_paint < 0.1:
                return
            self.flush_paint()

        def flush_paint(self):
            """立即重画（流收尾/展开收起时调用，保证最终状态正确）"""
            import time as _time
            self._last_paint = _time.monotonic()
            self._repaint()

        @property
        def char_count(self):
            return len(self._buf)

        @property
        def is_open(self):
            return self._open

        @staticmethod
        def _fmt_count(n):
            return ("%d 字" % n) if n < 1000 else ("%.1fk 字" % (n / 1000.0))

        def _repaint(self):
            body = self._buf
            head = "  ┆ 思考 %s %s" % (self._fmt_count(len(body)),
                                      "▾" if self._open else "▸")
            if not self._open:
                # 只取末尾一小段：思考上万字时也不会退化成 O(n) 的整段处理
                tail = " ".join(body[-400:].split())[-self.TAIL_CHARS:]
                self.update((head + "  " + tail).rstrip() if tail else head + "  …")
                return

            lines = body.splitlines() or [body]
            if len(lines) > self.MAX_LINES:
                dropped = len(lines) - self.MAX_LINES
                lines = (lines[:1]
                         + ["…（中间省略 %d 行）" % dropped]
                         + lines[-(self.MAX_LINES - 3):])
            self.update(head + "\n" + "\n".join(
                ("  ┆ " + ln) if ln.strip() else "" for ln in lines))

        # ── 折叠/展开 ──
        def toggle(self):
            self._open = not self._open
            self.flush_paint()

        def on_click(self):
            self.toggle()


    # ═══════════════════════════════════════════════════
    #  命令面板（opencode command_list 式：ctrl+p 模糊搜命令/工具/引擎/会话）
    # ═══════════════════════════════════════════════════

    def _is_wide(ch: str) -> bool:
        """东亚宽字符判定（用于 Home hero 的逐列对齐）"""
        o = ord(ch) if ch else 0
        return (0x1100 <= o <= 0x115F or 0x2E80 <= o <= 0xA4CF
                or 0xAC00 <= o <= 0xD7A3 or 0xF900 <= o <= 0xFAFF
                or 0xFE30 <= o <= 0xFE6F or 0xFF00 <= o <= 0xFF60
                or 0xFFE0 <= o <= 0xFFE6)

    def _w(s: str) -> int:
        """字符串显示宽度（CJK 记 2 列）"""
        return sum(2 if _is_wide(c) else 1 for c in s)

    def _is_interactive_trigger(name: str, args: str) -> bool:
        """判断斜杠命令是否应弹出交互面板（带完整参数时仍走原命令，保证兼容）。"""
        a = (args or "").strip()
        if name in ("setup", "budget", "toasts"):
            return True
        if not a:
            return True
        low = a.lower()
        if name == "remote":
            return low == "bridge" or (low.startswith("bridge ") and len(low.split()) < 3)
        if name == "model":
            return low in ("add", "list") or low.startswith("add ") and len(low.split()) < 4
        if name in ("team", "link", "resume", "chat"):
            return False
        if name == "theme":
            return low in ("import", "list", "gui")
        return False

    def _clip_to_width(s: str, width: int) -> str:
        """按显示宽度截断字符串（CJK 记 2 列），不切半个宽字符。"""
        if width <= 0:
            return ""
        out, acc = "", 0
        for ch in s:
            cw = 2 if _is_wide(ch) else 1
            if acc + cw > width:
                break
            out += ch
            acc += cw
        return out

    class _StdoutBridge:
        """把 print() 出来的内容按行转进 TUI。

        CLI 侧的命令处理（/providers /chat /agent …）大量直接用 print，
        在 TUI 里 stdout 归 Textual 管，这些内容原本会被吞掉。
        """

        def __init__(self, sink):
            self._sink = sink
            self._buf = ""

        def write(self, s):
            try:
                self._buf += str(s)
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    if line.strip():
                        self._sink(line)
            except Exception:
                pass
            return len(s or "")

        def flush(self):
            try:
                if self._buf.strip():
                    self._sink(self._buf)
                self._buf = ""
            except Exception:
                pass

    def _clip(s: str, width: int) -> str:
        """按显示宽度截断（超长补 …）"""
        if _w(s) <= width:
            return s
        out, acc = "", 0
        for ch in s:
            cw = 2 if _is_wide(ch) else 1
            if acc + cw > width - 1:
                break
            out += ch
            acc += cw
        return out + "…"

    def _pad_to(s: str, width: int) -> str:
        """按**显示宽度**右侧补空格（CJK 占 2 列）。

        str.format 的 :<18 按字符数补空格，对中文无效——
        一个中文就算 1 个字符，实际占 2 列，会把整行撑破。
        """
        s = _clip(s, width)
        return s + " " * max(0, width - _w(s))

    def _fuzzy_score(query: str, text: str) -> int:
        """模糊匹配打分：>0 = 命中。支持空格分隔多词（每词均需命中，分数累加）。"""
        if not query or not query.strip():
            return 1
        t = text.lower()
        total = 0
        for q in query.lower().split():
            if t.startswith(q):
                total += 1000 - len(t)
            else:
                idx = t.find(q)
                if idx >= 0:
                    total += 500 - idx - len(t) // 10
                else:
                    ti = 0
                    for ch in q:
                        ti = t.find(ch, ti)
                        if ti < 0:
                            return 0
                        ti += 1
                    total += 100 - len(t) // 10
        return total

    class _PalInput(Input):
        """命令面板搜索框：在 Input 吃掉按键前，按守卫条件转发面板快捷键（如 R/D、Ctrl+T/X）。"""

        async def _on_key(self, event):
            try:
                pal = self.app.query_one("#pal-overlay", expect_type=CommandPalette)
            except Exception:
                pal = None
            if pal is not None and pal.is_open():
                key = event.key
                if len(key) > 1 and key in pal._keys:
                    if pal._try_panel_key(key):
                        event.prevent_default()
                        event.stop()
                        return
                elif len(key) == 1:
                    low = key.lower()
                    if low in pal._keys and (key.isupper() or not self.value):
                        if pal._try_panel_key(low):
                            event.prevent_default()
                            event.stop()
                            return
            await super()._on_key(event)

    class CommandPalette(Vertical):
        """全功能模糊命令面板（opencode ctrl+p）——同屏覆盖层实现。

        不用 ModalScreen：screen dismiss 的 AwaitRemove 剪枝在本机会把消息泵永久堵死
        （实测 push→dismiss 后全 UI 假死）。改为常驻覆盖层 show/hide，零剪枝零竞态。
        行渲染用固定控件池 + update()。"""
        POOL_SIZE = 20

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._items = []
            self._filtered = []
            self._cursor = 0
            self._offset = 0          # 可视窗口起点（>20 条时跟随光标）
            self._open = False
            self._on_pick = None
            self._pool = []
            self._keys = {}
            self._key_guards = {}
            self._row_to_idx: Dict[int, int] = {}
            self._toast_was_visible = False

        def compose(self) -> ComposeResult:
            with Container(id="pal-box"):
                yield Static("命令面板", id="pal-title")
                yield Static("", id="pal-hint", markup=False)
                yield _PalInput(placeholder="搜索命令 / 工具 / 引擎 / 会话…", id="pal-input")
                with VerticalScroll(id="pal-list"):
                    for i in range(self.POOL_SIZE):
                        yield Static("", classes="pal-item", markup=False, id=f"pal-row-{i}")
                yield Static("", id="pal-detail", markup=False)

        def on_mount(self):
            self._pool = [self.query_one(f"#pal-row-{i}") for i in range(self.POOL_SIZE)]
            self._render_list()

        def _detail_of(self, item):
            """条目第 5 位是可选的详情文本（模型面板用它显示高亮项的规格）"""
            return item[4] if len(item) > 4 else ""

        def _paint_detail(self):
            """底部详情行：优先显示「用法」，没有用法就显示完整说明。"""
            text = ""
            if self._filtered and 0 <= self._cursor < len(self._filtered):
                item = self._filtered[self._cursor]
                text = self._detail_of(item) or ""
                if not text:
                    # 没有专门的用法行时，退回显示这条的完整说明
                    text = item[1] if len(item) > 1 else ""
            try:
                self.query_one("#pal-detail", expect_type=Static).update(text)
            except Exception:
                pass

        # ── 开关 ──

        def _set_base_visible(self, visible: bool):
            """面板是全遮不透明浮层——打开时连底层 UI 一起隐藏，关闭还原。

            根因（实测）：compositor 组合时按所有可见 widget 的 x 边缘切条带，
            wide 字符（CJK）若骑在切点上会被切成空白。底层 sidebar-content 右缘
            x=29 正好切在标题"命令面板"的"令"(28-30)中间 → 显示成"命  面板"。
            隐藏底层 = 消除全部多余切点，浮层自身边缘（22/24/96/98）不与 CJK 相交。"""
            for wid in ("#tui-header", "#gui-bar", "#app-container", "#input-area", "#status-bar"):
                try:
                    self.app.query_one(wid).display = visible
                except Exception:
                    pass
            try:
                bar = self.app.query_one("#toast-bar")
                if not visible:
                    self._toast_was_visible = bool(bar.display)
                    bar.display = False
                else:
                    if self._toast_was_visible and bool(getattr(bar, "content", "") or getattr(bar, "renderable", "")):
                        bar.display = True
                    self._toast_was_visible = False
            except Exception:
                pass

        def open(self, items, on_pick, title=None, placeholder=None, select=None,
                 keys=None, hint=None, key_guards=None):
            close_others = getattr(self.app, "_close_other_overlays", None)
            if callable(close_others):
                try:
                    close_others(keep="pal")
                except Exception:
                    pass
            self._items = items
            self._filtered = list(items)
            self._cursor = 0
            self._offset = 0
            self._on_pick = on_pick
            self._keys = dict(keys or {})
            self._key_guards = dict(key_guards or {})
            self._open = True
            self.display = True
            self._set_base_visible(False)
            # 打开时把光标预置到指定项（模型面板用它定位当前模型）
            if isinstance(select, int) and 0 <= select < len(self._filtered):
                self._cursor = select
                self._offset = max(0, min(select, max(0, len(self._filtered) - self.POOL_SIZE)))
            self._paint_title(title, hint)
            self._render_list()
            try:
                inp = self.query_one("#pal-input")
                inp.value = ""
                inp.placeholder = placeholder or "搜索命令 / 工具 / 引擎 / 会话…"
                inp.focus()
            except Exception:
                pass

        # 各面板的操作指引（统一格式，调用方只传标题，指引自动生成）
        _PAL_HINTS = {
            "palette": "↑↓ 选择   Enter 执行   Esc 关闭   模糊匹配命令 / 工具 / 引擎 / 会话",
        }

        def _paint_title(self, title=None, hint=None):
            """标题栏：标题 + 右侧操作指引，两行。

            之前所有调用方都把「标题 │ 操作说明」拼在一行里，
            措辞各不相同（"回车切换"/"回车执行"/"回车保存"…），
            看着很乱。这里统一：标题一行，操作指引单独一行。
            """
            t = title or "命令面板"
            # 兼容旧调用方：标题里带 "│" 的，把后半段当操作指引拆出来
            if "│" in t:
                head, _, tail = t.partition("│")
                t = head.strip()
                if hint is None and tail.strip():
                    hint = tail.strip()
            if hint is None:
                hint = self._PAL_HINTS.get("palette")
            try:
                self.query_one("#pal-title", expect_type=Static).update(t)
            except Exception:
                pass
            try:
                h = self.query_one("#pal-hint", expect_type=Static)
                h.update(hint or "")
            except Exception:
                pass


        def close(self, pick=None, silent: bool = False):
            if not self._open:
                return
            self._open = False
            self._keys = {}
            self._key_guards = {}
            self.display = False
            self._set_base_visible(True)
            cb = None if silent else self._on_pick
            self._on_pick = None
            if not silent:
                try:
                    self.app.query_one("#user-input").focus()
                except Exception:
                    pass
            if cb is not None:
                try:
                    cb(pick)
                except Exception:
                    pass

        def is_open(self):
            return self._open

        def _try_panel_key(self, key: str) -> bool:
            if not self._open:
                return False
            actual_key = key if key in self._keys else key.lower()
            if actual_key not in self._keys:
                return False
            cur = self._filtered[self._cursor] if self._filtered else None
            guard = self._key_guards.get(actual_key)
            if guard is not None:
                try:
                    if not guard(cur):
                        return False
                except Exception:
                    return False
            fn = self._keys[actual_key]
            self.close(None)
            try:
                fn(cur)
            except Exception:
                pass
            return True

        # ── 点击通道（与 ↑↓ + Enter 等价，C1 双通道）──

        def on_click(self, event):
            if not self._open:
                return
            wid = (getattr(event, "control_id", None)
                   or getattr(getattr(event, "control", None), "id", None)
                   or getattr(getattr(event, "widget", None), "id", None))
            if not wid or not str(wid).startswith("pal-row-"):
                return
            try:
                row = int(str(wid).rsplit("-", 1)[1])
            except ValueError:
                return
            if row not in self._row_to_idx:
                return
            event.prevent_default()
            event.stop()
            self._cursor = self._row_to_idx[row]
            self._render_list()
            self._select()

        # ── 按键（同屏层自己接：↑↓ 选择 / 回车执行 / Esc 关闭）──

        def on_key(self, event):
            if not self._open:
                return
            if self._try_panel_key(event.key):
                event.prevent_default(); event.stop()
                return
            if event.key == "up":
                event.prevent_default(); event.stop()
                self._move(-1)
            elif event.key == "down":
                event.prevent_default(); event.stop()
                self._move(1)
            elif event.key == "enter":
                event.prevent_default(); event.stop()
                self._select()
            elif event.key == "escape":
                event.prevent_default(); event.stop()
                self.close(None)

        def _move(self, delta):
            if self._filtered:
                self._cursor = (self._cursor + delta) % len(self._filtered)
                self._render_list()

        def _select(self):
            if not self._filtered:
                self.close(None)
                return
            self.close(self._filtered[min(self._cursor, len(self._filtered) - 1)])

        def _render_list(self):
            """窗口化渲染：offset 跟随光标，行只 update 不重建（无挂载竞态）

            列表按类别分组（命令 / 工具 / 引擎 / 会话），组间插一条标题行，
            让人一眼看出当前这一堆是什么。
            """
            items = self._filtered
            if not items:
                self._pool[0].update("  (无匹配)")
                self._pool[0].add_class("pal-dim")
                self._pool[0].remove_class("pal-sel")
                self._pool[0].display = True
                for w in self._pool[1:]:
                    w.display = False
                self._paint_detail()
                return

            # 窗口跟随光标
            if self._cursor < self._offset:
                self._offset = self._cursor
            if self._cursor >= self._offset + self.POOL_SIZE:
                self._offset = self._cursor - self.POOL_SIZE + 1
            self._offset = max(0, min(self._offset, max(0, len(items) - self.POOL_SIZE)))

            # 先把窗口里的条目摊平成「行」：分组标题行 + 条目行
            # （标题行不占条目槽位，条目本身也不会因为插标题而丢）
            window = items[self._offset:self._offset + self.POOL_SIZE]
            lines = []      # (类型, 文本, 条目索引或 None)

            def _group_of(kind):
                """kind → (分组名, 组标识)。

                组标识用于判断「是否同一组」——必须与分组名一致，
                否则 model 与 model_add 会各自分组、标题插在中间。
                """
                table = {
                    "cmd": ("命令", "cmd"),
                    "tool": ("工具", "tool"),
                    "engine": ("引擎", "engine"),
                    "session": ("会话", "session"),
                    "model": ("模型", "model"),
                    "model_add": ("模型", "model"),
                    "rm": ("删除模型", "rm"),
                    "vim": ("Vim 键位", "vim"),
                    "sound": ("提示音", "sound"),
                    "mode": ("运行模式", "mode"),
                    "think": ("思考挡位", "think"),
                    "diff": ("Diff 显示", "diff"),
                }
                return table.get(kind, ("其它", kind))

            for j, it in enumerate(window):
                kind = it[2]
                gname, gid = _group_of(kind)
                prev_gid = _group_of(window[j - 1][2])[1] if j > 0 else None
                if gid != prev_gid:
                    lines.append(("group", f"  ── {gname} ──", None))
                lines.append(("item", it, self._offset + j))

            self._row_to_idx = {i: idx for i, (ltype, _p, idx)
                                in enumerate(lines) if ltype == "item"}

            for i, w in enumerate(self._pool):
                if i < len(lines):
                    ltype, payload, idx = lines[i]
                    if ltype == "group":
                        w.update(payload)
                        w.add_class("pal-group")
                        w.remove_class("pal-sel")
                        w.display = True
                        continue
                    label, desc, kind = payload[:3]
                    mark = {"cmd": "›", "tool": "◈", "engine": "◈",
                            "session": "≡"}.get(kind, "·")
                    w.update(f"    {mark} {_pad_to(label, 18)} {_clip(desc, 40)}")
                    w.display = True
                    w.remove_class("pal-group")
                    if idx == self._cursor:
                        w.add_class("pal-sel")
                        w.remove_class("pal-dim")
                    else:
                        w.remove_class("pal-sel")
                else:
                    w.display = False

            # 视图跟随光标滚动（行号可能因分组标题而与条目号错开，按行号找）
            try:
                for i, (ltype, _payload, idx) in enumerate(lines):
                    if idx == self._cursor and i < len(self._pool):
                        self._pool[i].scroll_visible(animate=False)
                        break
            except Exception:
                pass
            self._paint_detail()

        @on(Input.Changed, "#pal-input")
        def _on_filter(self, event):
            if not self._open:
                return
            q = event.value.strip()
            scored = []
            for item in self._items:
                s = _fuzzy_score(q, item[0] + " " + item[1])
                if s > 0:
                    scored.append((s, item))
            scored.sort(key=lambda x: -x[0])
            self._filtered = [it for _, it in scored]
            self._cursor = 0
            self._offset = 0
            self._render_list()

        @on(Input.Submitted, "#pal-input")
        def _on_submit(self, event):
            if self._open:
                self._select()

    # ═══════════════════════════════════════════════════
    #  斜杠命令 / @文件 下拉菜单（iflow prompt 同款内联菜单）
    # ═══════════════════════════════════════════════════

    class SlashMenu(Widget):
        """输入框上方的候选菜单（自绘 render，避免 Static 内部 Content 转换）。

        布局：浮在输入框正上方（dock: top），圆角边框 + 深底色，
        自绘每行「名称 + 说明」，选中行整行高亮。
        底部一行操作提示（↑↓ 选择 / Tab 补全 / Enter 执行 / Esc 关闭）。
        """

        NAME_COL = 22          # 名称列宽（够放下最长的命令名 + 缩进）
        MAX_ROWS = 10          # 一次最多显示的条目数

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._items = []
            self._cursor = 0
            self._offset = 0
            self._open = False
            self._kind = "slash"
            self._query = ""

        def render(self):
            from rich.text import Text
            if not self._open or not self._items:
                return Text("")
            return self._build()

        # ── 开关 ──

        def is_open(self) -> bool:
            return self._open

        def kind(self) -> str:
            return self._kind

        def open(self, items, kind="slash", query=""):
            self._items = list(items)
            self._cursor = 0
            self._offset = 0
            self._open = True
            self._kind = kind
            self._query = query
            self._resize()
            self.add_class("visible")
            self.refresh()

        def close(self):
            if not self._open:
                return
            self._open = False
            self._items = []
            self.styles.height = 0
            self.remove_class("visible")
            self.refresh(layout=True)

        # ── 选择 ──

        def move(self, delta: int):
            if not self._items:
                return
            self._cursor = (self._cursor + delta) % len(self._items)
            self.refresh()

        def current(self):
            if not self._items:
                return None
            return self._items[self._cursor]

        # ── 渲染 ──

        def _visible_rows(self) -> int:
            """可视条目数：按终端高度算，至少 3 条，最多 MAX_ROWS。"""
            try:
                h = self.app.size.height
            except Exception:
                h = 45
            # 菜单自身占：2（上下边框）+ 1（提示行），其余给条目
            return max(3, min(self.MAX_ROWS, h - 26))

        def _resize(self):
            rows = self._visible_rows()
            # 高度 = 条目数 + 上下边框 + 底部提示行
            self.styles.height = min(rows, len(self._items)) + 3

        def _build(self):
            from rich.text import Text
            rows = self._visible_rows()
            # 让光标始终留在可视窗口内
            if self._cursor < self._offset:
                self._offset = self._cursor
            elif self._cursor >= self._offset + rows:
                self._offset = self._cursor - rows + 1
            self._offset = max(0, min(self._offset, max(0, len(self._items) - 1)))

            try:
                width = max(40, self.app.size.width - 2)
            except Exception:
                width = 98
            inner = max(20, width - 2)          # 减去左右边框
            # 说明列起点：命令名最长也就 12 列，留 14 足够；
            # 剩下的全给说明——详细说明比命令名更占地方。
            desc_col = min(14, max(10, inner // 3))
            desc_avail = max(10, inner - desc_col - 3)

            t = Text()
            # ── 顶边框 ──
            t.append("╭" + "─" * inner + "╮\n", style=self.app._c("BORDER_FOCUS"))

            for i in range(rows):
                idx = self._offset + i
                if idx >= len(self._items):
                    break
                name, desc = self._items[idx]
                sel = (idx == self._cursor)
                # 选中行整行用亮色，非选中行用暗色；边框统一走 BORDER_FOCUS
                edge = self.app._c("BORDER_FOCUS")
                name_style = self.app._c("TEXT") if sel else self.app._c("TEXT")
                desc_style = self.app._c("TEXT") if sel else self.app._c("TEXT_DIM")
                gap_style = self.app._c("ACCENT") if sel else self.app._c("TEXT_MUTED")
                arrow = "›" if sel else " "

                # 布局：箭头(1) + 空格(1) + 名称(desc_col) + 空格(1) + 说明(剩余)
                desc_text = _clip(desc, max(8, inner - desc_col - 4))
                used = 1 + 1 + desc_col + 1 + _w(desc_text)
                pad = max(0, inner - used)

                t.append("│", style=edge)
                t.append(arrow, style=gap_style)
                t.append(" ", style=gap_style)
                t.append(_pad_to(name, desc_col), style=name_style)
                t.append(" ", style=gap_style)
                t.append(desc_text, style=desc_style)
                t.append(" " * pad, style=gap_style)
                t.append("│\n", style=edge)

            # ── 底边框 ──
            t.append("╰" + "─" * inner + "╯\n", style=self.app._c("BORDER_FOCUS"))

            # ── 底部操作提示（替代原先的 ▼ / (i/N) 两行）──
            total = len(self._items) or 1
            cur = min(self._cursor + 1, total)
            more = self._offset + rows < len(self._items)
            if self._kind == "at":
                hint = "↑↓ 选择   Tab / Enter 插入路径   Esc 关闭"
            else:
                hint = "↑↓ 选择   Tab 补全   Enter 执行   Esc 关闭"
            if more:
                hint += f"        还有 {total - self._offset - rows} 条"
            t.append(" " + hint, style=self.app._c("TEXT_MUTED"))
            t.append(f"   {cur}/{total}\n", style=self.app._c("TEXT_MUTED"))
            return t


    # ═══════════════════════════════════════════════════
    #  自定义 TextArea：回车发送，Shift+回车换行
    # ═══════════════════════════════════════════════════

    class SendTextArea(TextArea):
        """回车发送消息，Shift+回车换行的输入框"""
        async def _on_key(self, event):
            # ── 内联菜单优先吃键（iflow：↑↓ 选择 / 回车确认 / Esc 关闭）──
            try:
                if self.app._slash_menu_handle_key(event):
                    return
            except Exception:
                pass

            # 模式环（iflow：shift+tab / alt+m）——TextArea 会吞 Tab，必须在这里拦
            if event.key in ("shift+tab", "backtab", "alt+m"):
                event.prevent_default()
                event.stop()
                try:
                    self.app.action_cycle_mode()
                except Exception:
                    pass
                return

            # Ctrl+T 切思考挡位
            if event.key == "ctrl+t":
                event.prevent_default()
                event.stop()
                try:
                    self.app.action_cycle_thinking()
                except Exception:
                    pass
                return

            if event.key in ("enter", "\r", "\n"):
                # prevent_default 阻止父类 TextArea._on_key 执行
                event.prevent_default()
                try:
                    self.app.action_send_message()
                except Exception:
                    pass
                return
            # 斜杠命令补全（opencode prompt.autocomplete.complete = tab）
            if event.key == "tab" and self.text.strip().startswith("/") and "\n" not in self.text:
                event.prevent_default()
                try:
                    self.app.action_complete_slash()
                except Exception:
                    pass
                return
            # 空输入上/下 = 历史翻找（opencode history_previous/next）
            if event.key in ("up", "down") and not self.text.strip():
                event.prevent_default()
                try:
                    self.app.action_history_step(event.key == "up")
                except Exception:
                    pass
                return
            # 其他键正常处理


    # ═══════════════════════════════════════════════════
    #  Vim 风格模态输入框（NORMAL / INSERT）
    # ═══════════════════════════════════════════════════

    class VimSendTextArea(SendTextArea):
        """
        带 Vim 模态编辑的输入框。

        模式：
          INSERT  —— 默认，正常打字；Esc 进入 NORMAL
          NORMAL  —— h/j/k/l 移动，i/a/o 进入插入，dd 删行，x 删字，
                    w/b 跳词，0/$ 行首行尾，gg/G 文首文尾，u 撤销 …

        坐标：VimInputState 用字符偏移 offset，这里负责与 TextArea 的
        (row, col) 光标互相转换。所有 vim 逻辑都在 vim_keys.py（纯函数，
        可单测）；本类只做「按键映射 + 把结果写回 TextArea」。
        """
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.vim_enabled = True
            self.vim = VimInputState(mode="INSERT")

        # ── offset <-> (row, col) ──
        def _cur_off(self) -> int:
            r, c = self.cursor_location
            text = self.text
            lines = text.split("\n")
            return sum(len(l) + 1 for l in lines[:r]) + c

        def _set_off(self, off: int):
            text = self.text
            off = max(0, min(off, len(text)))
            r = text.count("\n", 0, off)
            line_start = text.rfind("\n", 0, off)
            c = off - (line_start + 1)
            self.cursor_location = (r, c)

        # ── key 名字 -> vim token ──
        @staticmethod
        def _vim_token(key: str):
            m = {
                "escape": "escape", "h": "h", "l": "l", "j": "j", "k": "k",
                "w": "w", "b": "b", "e": "e", "0": "0", "$": "$", "^": "^",
                "g": "g", "G": "G", "d": "d", "x": "x", "u": "u",
                "i": "i", "a": "a", "o": "o", "O": "O", "I": "I", "A": "A",
                "left": "left", "right": "right", "up": "up", "down": "down",
                "shift+i": "I", "shift+a": "A", "shift+o": "O",
                "shift+g": "G", "shift+6": "^", "shift+4": "$",
            }
            return m.get(key)

        def _notify_mode(self):
            app = self.app
            if hasattr(app, "_update_vim_mode_display"):
                try:
                    app._update_vim_mode_display()
                except Exception:
                    pass

        def _apply(self, res):
            try:
                if res.text != self.text:
                    self.text = res.text
                self._set_off(res.offset)
                self.vim.mode = res.mode
                self.vim.pending = res.pending
                if res.action == "undo":
                    try:
                        self.undo()
                    except Exception:
                        pass
                self._notify_mode()
            except Exception:
                # 任何意外都不应让输入框崩；退回默认行为
                pass

        async def _on_key(self, event):
            # 斜杠/@ 菜单优先（必须在 vim 逻辑之前：Esc 会被 vim 模式先吃掉）
            try:
                if self.app._slash_menu_handle_key(event):
                    return
            except Exception:
                pass
            # ctrl+x chord 等待态：下一键直接执行 chord（输入框聚焦路径）
            if getattr(self.app, "_leader_pending", False):
                event.prevent_default()
                event.stop()
                try:
                    self.app._leader_execute(event.key)
                except Exception:
                    pass
                return
            # ctrl+x = leader 前缀（必须截获：TextArea 默认把 ctrl+x 当剪切吞掉）
            if event.key == "ctrl+x":
                event.prevent_default()
                event.stop()
                try:
                    self.app.action_leader()
                except Exception:
                    pass
                return
            # ctrl+d/u = 半页滚动（TextArea 同样会吞，强制截获；所有模式生效）
            if event.key in ("ctrl+d", "ctrl+u"):
                event.prevent_default()
                event.stop()
                try:
                    if event.key == "ctrl+d":
                        self.app.action_chat_half_down()
                    else:
                        self.app.action_chat_half_up()
                except Exception:
                    pass
                return
            # 回车：INSERT（或 vim 关闭）发送；NORMAL 下移一行
            if event.key in ("enter", "\r", "\n"):
                if self.vim_enabled and self.vim.mode == "NORMAL":
                    event.prevent_default()
                    res = self.vim.feed(self.text, self._cur_off(), "j")
                    self._apply(res)
                else:
                    event.prevent_default()
                    try:
                        self.app.action_send_message()
                    except Exception:
                        pass
                return

            # shift+enter：INSERT/非 vim 只插一个换行（吞掉 App 级 newline 绑定防双换行）；
            # vim NORMAL 模式继续往下当 'o'（下方换行开新行）
            if event.key == "shift+enter" and not (self.vim_enabled and self.vim.mode == "NORMAL"):
                event.prevent_default()
                event.stop()
                try:
                    self.insert("\n")
                except Exception:
                    pass
                return

            if not self.vim_enabled:
                if event.key == "escape":
                    try:
                        self.app.action_cancel()
                    except Exception:
                        pass
                return  # 退化为普通 TextArea

            if self.vim.mode == "INSERT":
                if event.key == "escape":
                    event.prevent_default()
                    res = self.vim.feed(self.text, self._cur_off(), "escape")
                    self._apply(res)
                # 其余键交给 TextArea 默认处理（打字）
                return

            # ── NORMAL 模式 ──
            if event.key == "shift+enter":
                token = "o"
            else:
                token = self._vim_token(event.key)
            if token is None:
                # ctrl+/shift+ 组合键放回去，让 App 级绑定处理（聚焦切换等）
                if event.key.startswith("ctrl+") or event.key.startswith("shift+"):
                    return
                # 普通单键未映射：吞掉，避免 TextArea 在 NORMAL 下误编辑
                event.prevent_default()
                return
            event.prevent_default()
            res = self.vim.feed(self.text, self._cur_off(), token)
            self._apply(res)

    # ═══════════════════════════════════════════════════
    #  TUI 主应用
    # ═══════════════════════════════════════════════════

    class LixTUI(App):
        """Lix TUI（opencode 高仿版）：左 session 侧栏 + role 标记消息流 + 底部 composer"""
        CSS = _TUI_CSS
        TITLE = " Lix CLI"
        SUB_TITLE = "智能编程助手"

        BINDINGS = [
            Binding("ctrl+c", "quit", "退出", show=True),
            Binding("ctrl+l", "clear", "清屏", show=True),
            Binding("ctrl+n", "new_chat", "新对话", show=True),
            Binding("ctrl+enter", "send_message", "发送", show=False),
            Binding("shift+enter", "newline", "换行", show=False),
            Binding("f1", "toggle_sidebar", "侧栏", show=True),
            Binding("ctrl+p", "command_palette", "面板", show=True),
            Binding("ctrl+o", "toggle_plan", "PLAN", show=True),
            # iflow 同款模式环：智能 → YOLO → 计划
            Binding("shift+tab", "cycle_mode", "模式", show=True),
            Binding("backtab", "cycle_mode", "模式", show=False),
            Binding("alt+m", "cycle_mode", "模式", show=True),
            # 思考：有挡位换挡，无挡位开关，未勾选则忽略
            Binding("ctrl+t", "cycle_thinking", "思考", show=False),
            Binding("f2", "cycle_model", "换模型", show=True),
            Binding("f3", "history_search", "历史", show=True),
            Binding("f4", "toggle_tool_fold", "折叠", show=True),
            Binding("1", "tab_engine", "引擎", show=False),
            Binding("2", "tab_files", "文件", show=False),
            Binding("3", "tab_sessions", "会话", show=False),
            Binding("4", "tab_status", "状态", show=False),
            Binding("escape", "cancel", "取消", show=False),
            # ── Vim 风格导航（输入框未聚焦时生效）──
            Binding("j", "chat_down", "↓聊天", show=False),
            Binding("k", "chat_up", "↑聊天", show=False),
            Binding("i", "focus_insert", "插入", show=False),
            Binding("ctrl+f", "chat_page_down", "翻页↓", show=True),
            Binding("ctrl+b", "chat_page_up", "翻页↑", show=True),
            Binding("ctrl+d", "chat_half_down", "半页↓", show=True),
            Binding("ctrl+u", "chat_half_up", "半页↑", show=True),
            Binding("ctrl+space", "toggle_focus", "聚焦切换", show=True),
            Binding("ctrl+x", "leader", "前缀", show=True),
            # 主题热切换：t 仅输入框不聚焦时生效；alt+t / f5 用 priority 保证输入框内不被吞
            Binding("t", "cycle_theme", "主题", show=False),
            Binding("f5", "cycle_theme", "主题", show=False, priority=True),
            Binding("alt+t", "cycle_theme", "换主题", show=False, priority=True),
            # 右栏开关与快捷键教程浮层：priority=True 防止 TextArea 吞掉 F9/Ctrl+G
            Binding("f6", "toggle_inspector", "右栏", show=False, priority=True),
            Binding("f7", "theme_panel", "主题", show=False, priority=True),
            Binding("f8", "toasts", "通知", show=False, priority=True),
            Binding("alt+p", "control_hub", "全部功能", show=False, priority=True),
            Binding("f9", "show_keys", "快捷键", show=False, priority=True),
            Binding("ctrl+g", "show_keys", "快捷键", show=False, priority=True),
            Binding("?", "show_keys", "快捷键", show=False),
        ]

        sidebar_visible = var(True)
        is_generating = var(False)
        plan_mode = var(False)
        _sidebar_tab: str = "sessions"  # opencode 默认显示会话列表

        def __init__(self, cli):
            super().__init__()
            for name in THEME_ORDER:
                spec = _THEME_SPECS[name]
                self.register_theme(Theme(
                    name=name,
                    primary=spec["accent"],
                    background=spec["bg"],
                    foreground=spec["text"],
                    dark=(name != "paper"),
                    variables={k: v for k, v in spec.items() if k != "logo-grad"},
                ))
            self.theme = "obsidian"
            self._active = dict(self.get_css_variables())
            self.cli = cli
            # 交互化基础设施：布局偏好 + 控制面中枢
            self.prefs = LayoutPrefs()
            self.control_hub = ControlHub(self)
            self._theme_name_to_slug: Dict[str, str] = {}
            self._theme_slug_to_name: Dict[str, str] = {}
            self._toast_timer = None
            self._onboarding_state: Optional[Dict[str, str]] = None
            self._was_generating = False
            self._cancelled_turn = False
            self._user_themes = ThemeRegistry()
            self._apply_user_theme_registration()
            self.bridge = _TUIBridge(cli)
            self._thinking_widget = None
            self._typing_widget = None
            self._think_widget = None   # 可折叠思考块（流式追加，每轮重建）
            self._stream_widget = None  # 正文流式气泡
            self._stream_buf = ""
            # 等待指示条状态：引用计数必须留，FC 工具执行会再入下一轮请求
            self._stage_widget = None
            self._stage_depth = 0
            self._stage_text = "思考中"
            self._stage_t0 = 0.0
            self._stage_frame = 0
            self._input_history = []   # 历史输入（f3/上翻）
            self._hist_idx = None
            self._tool_folded = True   # 工具调用折叠开关（f4）
            self._cancel_event = None  # Esc 取消事件（轮间生效）
            self._leader_pending = False   # ctrl+x 前缀 chord 等待态
            self._footer_left = "就绪"
            self._inspector_pref = True    # 右栏用户开关（F6）
            self._inspector_drawer = False # W<104 时 F6 呼出的右侧浮层抽屉
            self._tps_hist = []            # 真实 0.5s 采样的瞬时 tok/s 序列（画右栏折线图，跨生成结束保留）
            self._tps_turn_active = False  # 新一轮生成开始时清空上一轮曲线
            self._insp_tick = 0
            self._home_active = True
            self._saved_win_console_mode = None   # 防卷屏改过的控制台模式，退出时要还原
            self._win_decawm_set = False          # 是否已下发 ?7l（与上面各自独立还原）

        def compose(self) -> ComposeResult:
            # ── 顶栏：1 行内容 + 1 行 ─ 规则 ──
            yield Static("", id="tui-header")
            # ── GUI 按钮条：点击直达各控制面，与键盘/命令入口等价 ──
            with Horizontal(id="gui-bar"):
                yield Button("左栏", id="gui-sidebar", variant="default")
                yield Button("右栏", id="gui-inspector", variant="default")
                yield Button("功能", id="gui-hub", variant="primary")
                yield Button("会话", id="gui-sessions", variant="default")
                yield Button("手机", id="gui-remote", variant="default")
                yield Button("模型", id="gui-model", variant="default")
                yield Button("主题", id="gui-theme", variant="default")
                yield Button("通知", id="gui-toasts", variant="default")
            with Horizontal(id="app-container"):
                # ── 左栏：会话 / 工作区 / Agent 树 ──
                with Vertical(id="sidebar", classes="visible"):
                    with VerticalScroll(id="sidebar-content"):
                        yield Vertical(id="panel-sessions", classes="panel-section")
                        yield Vertical(id="panel-files", classes="panel-section")
                        yield Vertical(id="panel-engine", classes="panel-section")
                # ── 中栏：Home hero / 消息流 ──
                with Vertical(id="main"):
                    yield Static("", id="home-hero", markup=False)
                    yield VerticalScroll(id="chat-scroll")
                    yield Static("", id="stage-line", markup=False)
                    yield Static("", id="home-filler")
                # ── 右栏：上下文 / 吞吐 / 计划 / 本轮（全部真实数据源）──
                with Vertical(id="inspector"):
                    yield Static("", id="insp-context", classes="insp-group", markup=False)
                    yield Static("", id="insp-throughput", classes="insp-group", markup=False)
                    yield Static("", id="insp-plan", classes="insp-group", markup=False)
                    yield Static("", id="insp-round", classes="insp-group", markup=False)
                    yield Static("", id="insp-team", classes="insp-group", markup=False)
                    yield Static("", id="insp-keys", classes="insp-group", markup=False)
            # ── 输入行上规则 + U+276F 输入（横跨全宽）──
            with Vertical(id="input-area"):
                yield Rule(id="input-rule-top")
                with Horizontal(id="input-line"):
                    yield Static("❯ ", id="input-prompt", markup=False)
                    yield VimSendTextArea(
                        placeholder="输入消息或@文件路径",
                        id="user-input",
                        soft_wrap=True,
                        tab_behavior="indent",
                    )
                yield Rule(id="input-rule-bottom")
                yield Static("", id="input-hint")
                yield SlashMenu(id="slash-menu")
            # ── 状态栏 L1 + L2（横跨全宽）──
            with Vertical(id="status-bar"):
                yield Static("", id="status-line-1")
                yield Static("", id="status-line-2")
            # 命令面板：同屏覆盖层（display=False 常驻，零剪枝开关）
            yield CommandPalette(id="pal-overlay")
            # 统一表单/向导/确认覆盖层（固定控件池，点击+键盘双通道）
            yield FormOverlay(id="form-overlay")
            # 非模态通知与进度条
            yield Static("", id="toast-bar", markup=False)
            # 快捷键速查浮层：同样走同屏覆盖层，避免 ModalScreen dismiss 剪枝死锁
            with Vertical(id="keys-overlay"):
                yield Static("", id="keys-card", markup=False)

        # ── 当前主题取色 / 主题热切换 ──

        def _c(self, key: str):
            """从当前主题 CSS 变量读取色值；LOGO_GRAD 返回四档色元组。"""
            var = _VAR_MAP.get(key, key.lower())
            if key == "LOGO_GRAD":
                return _THEME_SPECS.get(getattr(self, "theme", "obsidian"),
                                        _THEME_SPECS["obsidian"])["logo-grad"]
            active = getattr(self, "_active", None) or {}
            return active.get(var) or _THEME_SPECS["obsidian"].get(var, "")

        def _code_theme(self) -> str:
            """深色主题用 monokai，浅色主题用 friendly（Pygments 内置）。"""
            try:
                cur = self.current_theme
                if cur is not None and not getattr(cur, "dark", True):
                    return "friendly"
            except Exception:
                pass
            return "friendly" if getattr(self, "theme", "obsidian") == "paper" else "monokai"

        def watch_theme(self, theme):
            """原地重绘 CSS + 富文本色值，不重建 DOM，对话滚动位置不丢。"""
            self._active = dict(self.get_css_variables())
            try:
                self.refresh_css(animate=False)
            except Exception:
                pass
            self._refresh_theme_views()

        def watch_is_generating(self, generating: bool):
            """把真实生成/命令运行状态接入通知中心（不输出虚假静态百分比）。"""
            if not getattr(self, "is_mounted", False):
                return
            if generating:
                self._was_generating = True
                self._cancelled_turn = False
                self._toast("任务处理中…", "info", auto_hide=0.0)
            elif getattr(self, "_was_generating", False):
                self._was_generating = False
                if getattr(self, "_cancelled_turn", False):
                    self._cancelled_turn = False
                else:
                    self._toast("处理已完成", "success", auto_hide=4.0)

        def _refresh_theme_views(self):
            if not hasattr(self, "bridge") or not getattr(self, "is_mounted", False):
                return
            self._apply_responsive()
            self._update_header()
            self._update_footer()
            self._update_sidebar()
            self._update_inspector()
            if getattr(self, "_home_active", False):
                self._render_home()
            self._refresh_code_themes()

        def _refresh_code_themes(self):
            """主题切换后刷新已渲染代码块 / Markdown 的 code_theme。"""
            code_theme = self._code_theme()
            border = self._c("BORDER")
            try:
                from rich.markdown import Markdown
                from rich.panel import Panel
                from rich.syntax import Syntax
                for widget in self.query("#chat-scroll Static"):
                    if widget is getattr(self, "_stream_widget", None):
                        continue
                    r = getattr(widget, "content", None) or getattr(widget, "renderable", None)
                    if isinstance(r, Markdown):
                        widget.update(Markdown(str(getattr(r, "markup", "")),
                                               code_theme=code_theme, hyperlinks=False))
                    elif isinstance(r, Panel) and isinstance(r.renderable, Syntax):
                        s = r.renderable
                        widget.update(Panel(
                            Syntax(s.code, s.lexer.name or "text", theme=code_theme,
                                   line_numbers=True, word_wrap=True),
                            title=r.title, border_style=border,
                            box=ROUNDED, padding=(0, 1)))
            except Exception:
                pass

        def action_cycle_theme(self):
            """t / f5 / alt+t：内置三主题 + 用户导入主题循环切换（G2）。"""
            reg = getattr(self, "_user_themes", None)
            user_names = [t.name for t in reg.list()] if reg else []
            order = list(THEME_ORDER) + user_names
            cur_disp = self._current_theme_display_name()
            if cur_disp in order:
                i = order.index(cur_disp)
            else:
                i = 0
            nxt = order[(i + 1) % len(order)]
            self._apply_user_theme(nxt, persist=True)
            self._toast(f"主题已切换：{nxt}", "info", "themes")

        def _set_display(self, selector: str, visible: bool):
            try:
                self.query_one(selector).display = visible
            except Exception:
                pass

        def _apply_responsive(self, width=None, height=None):
            """Textual 7.4 CSS 不支持 @media，按窗口尺寸渐进降级（绝不拒绝小窗口）。

            注意：on_resize 触发瞬间 self.size 可能还是旧值，必须支持传入目标尺寸，
            且在 refresh 后再次以新 self.size 校准，否则启动 80 列隐藏的右栏会永久消失。
            """
            try:
                w = int(width) if width else self.size.width
                h = int(height) if height else self.size.height
            except Exception:
                return
            if w <= 0 or h <= 0:
                return
            tiny = (h < 16 or w < 40)
            l2 = not (tiny or h < 24)
            # 覆盖层打开期间，resize 延迟回调不得把底层 UI 显示回来
            try:
                overlay_open = bool(self._is_any_overlay_open())
            except Exception:
                overlay_open = False
            base_visible = not tiny and not overlay_open
            self._set_display("#tui-header", base_visible)
            self._set_display("#gui-bar", base_visible)
            self._set_display("#app-container", base_visible)
            self._set_display("#input-rule-top", base_visible)
            self._set_display("#status-line-2", l2)
            dockable = (w >= 104) and not tiny
            if tiny:
                ins_vis = False
            elif dockable:
                ins_vis = bool(getattr(self, "_inspector_pref", True))
            else:
                ins_vis = bool(getattr(self, "_inspector_drawer", False))
            try:
                insp = self.query_one("#inspector")
                if ins_vis and not dockable:
                    insp.add_class("drawer")
                else:
                    insp.remove_class("drawer")
                insp.display = ins_vis
                insp.styles.display = "block" if ins_vis else "none"
            except Exception:
                self._set_display("#inspector", ins_vis)
            try:
                self.query_one("#status-bar").styles.height = 1 if not l2 else 2
                self.query_one("#input-area").styles.height = 1 if tiny else 2
            except Exception:
                pass
            single = w < 80
            was_single = getattr(self, "_was_single", False)
            if single and not was_single:
                self.sidebar_visible = False   # 单栏态默认收起，f1 呼出抽屉
            elif not single and was_single:
                self.sidebar_visible = True
            self._was_single = single
            try:
                sb = self.query_one("#sidebar")
                if tiny:
                    sb.styles.display = "none"
                    sb.remove_class("drawer")
                elif w < 80:
                    if self.sidebar_visible:
                        sb.add_class("drawer")
                        sb.remove_class("hidden")
                    else:
                        sb.remove_class("drawer")
                        sb.add_class("hidden")
                else:
                    sb.remove_class("drawer")
                    if self.sidebar_visible:
                        sb.remove_class("hidden")
                        sb.add_class("visible")
                    else:
                        sb.remove_class("visible")
                        sb.add_class("hidden")
            except Exception:
                pass

        def _disable_win_eol_wrap(self):
            """关掉 Windows 控制台的行尾自动换行，根治底行溢出导致的整屏上滚。

            只在真实 Windows 控制台里动手：无 TTY、非 win32、Headless 驱动一律跳过。
            设置 LIX_NO_ANTI_WRAP=1 可整体禁用本机制（万一某终端上出现截断，用它自救）。
            """
            if sys.platform != "win32":
                return
            if (os.environ.get("LIX_NO_ANTI_WRAP") or "").strip() in ("1", "true", "yes"):
                return
            driver = getattr(self, "_driver", None)
            if driver is not None and "Headless" in type(driver).__name__:
                return
            out = getattr(sys, "__stdout__", None)
            try:
                if out is None or not out.isatty():
                    return
                import ctypes
                import msvcrt
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p,
                                                    ctypes.POINTER(ctypes.c_uint32)]
                kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                h_out = msvcrt.get_osfhandle(out.fileno())
                mode = ctypes.c_uint32(0)
                if kernel32.GetConsoleMode(ctypes.c_void_p(h_out), ctypes.byref(mode)):
                    self._saved_win_console_mode = int(mode.value)
                    kernel32.SetConsoleMode(ctypes.c_void_p(h_out),
                                            ctypes.c_uint32(
                                                _compute_anti_wrap_console_mode(mode.value)))
                # 再补一刀 DECAWM：现代终端认这个序列，关掉后连 VT 层也不自动换行
                if driver is not None and hasattr(driver, "write"):
                    driver.write("\x1b[?7l")
                    if hasattr(driver, "flush"):
                        driver.flush()
                    # 单独记一笔：GetConsoleMode 可能失败，但序列已经下发了，
                    # 退出时必须补一个 ?7h，否则终端留在不换行状态
                    self._win_decawm_set = True
            except Exception:
                pass

        def _restore_win_eol_wrap(self):
            """退出时把控制台模式与 DECAWM 还原，别把用户的终端搞成不换行。

            DECAWM 与 Win32 模式位是两条独立路径：前者只要下发过就必须收尾，
            不能因为 GetConsoleMode 失败就跳过。
            """
            saved = getattr(self, "_saved_win_console_mode", None)
            decawm = getattr(self, "_win_decawm_set", False)
            self._saved_win_console_mode = None
            self._win_decawm_set = False
            if sys.platform != "win32":
                return
            if saved is None and not decawm:
                return
            try:
                driver = getattr(self, "_driver", None)
                if (decawm and driver is not None
                        and "Headless" not in type(driver).__name__
                        and hasattr(driver, "write")):
                    try:
                        driver.write("\x1b[?7h")
                        if hasattr(driver, "flush"):
                            driver.flush()
                    except Exception:
                        pass
                if saved is not None:
                    out = getattr(sys, "__stdout__", None)
                    if out is not None and out.isatty():
                        import ctypes
                        import msvcrt
                        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                        h_out = msvcrt.get_osfhandle(out.fileno())
                        kernel32.SetConsoleMode(ctypes.c_void_p(h_out), ctypes.c_uint32(saved))
            except Exception:
                pass

        def on_unmount(self):
            self._restore_win_eol_wrap()

        def on_mount(self):
            self._disable_win_eol_wrap()
            # 持久输出桥：cli 任意线程的输出统一进 TUI（替代 stdout，防花屏）
            self.cli.tui_output_callback = self._tui_push
            # 等待阶段桥：cli 每轮请求、每次工具执行前后调它（见 _tui_stage）
            self.cli.tui_stage_callback = self._tui_stage
            # 流式分片缓冲：引擎线程只入队，本定时器 66ms 统一 flush（防 UI 消息洪泛）
            import threading as _threading
            self._stream_pending = []
            self._stream_pending_lock = _threading.Lock()
            self._think_pending = []
            self._think_pending_lock = _threading.Lock()
            self.set_interval(0.066, self._stream_flush)
            self.set_interval(0.1, self._tick_stage)
            self.set_interval(0.5, self._tick_inspector)
            self._init_vim_mode()
            # 恢复布局偏好（D2：重启不丢）
            self._inspector_pref = bool(self.prefs.get("inspector_visible", True))
            self._inspector_drawer = bool(self.prefs.get("inspector_drawer", False))
            self.sidebar_visible = bool(self.prefs.get("sidebar_visible", True))
            saved_theme = str(self.prefs.get("theme", "obsidian") or "obsidian")
            if saved_theme != "obsidian":
                self._apply_user_theme(saved_theme, persist=False)
            # 面板固定单件（此后只 update() 刷新，杜绝 remove_children/mount 竞态堵泵）
            for pid in ("panel-sessions", "panel-files", "panel-engine"):
                try:
                    self.query_one(f"#{pid}").mount(Static("", markup=False))
                except Exception:
                    pass
            self._apply_responsive()
            self._enter_home()
            self._update_header()
            self._update_footer()
            self._update_inspector()
            self.query_one("#user-input").focus()
            self.call_after_refresh(self._apply_responsive)
            # F3：仅首次启动自动弹出多步骤向导，完成后/跳过置 onboarded=True，日常不打扰
            if not bool(self.prefs.get("onboarded", False)):
                self.call_after_refresh(self.action_onboarding)
            else:
                # 首次运行：让用户花 3 秒定下 Diff 显示方式（与首启向导互斥防叠层）
                self.call_after_refresh(self._maybe_diff_setup)

        def _init_vim_mode(self):
            try:
                ta = self.query_one("#user-input")
            except Exception:
                return
            cfg = getattr(self.cli, "config", None)
            # 默认关：vim 模态编辑对非 vim 用户是个陷阱——误按 Esc 进
            # NORMAL 后，字母被当 vim 指令吞掉（x 还会删字），表现为
            # 「打字输不进去」。需要的用户用 /vim 开，或配置文件
            # 写 vim_mode: true。
            enabled = False
            if isinstance(cfg, dict) and "vim_mode" in cfg:
                enabled = bool(cfg["vim_mode"])
            ta.vim_enabled = enabled
            self._update_vim_mode_display()

        # ── 欢迎界面 ──

        # ── Home 屏（opencode 式：黑底像素 logo + 键帽提示 + 橙 Tip）──

        # 自有字标：ANSI Shadow 体 LIX（6 行 × 21 列）。
        # 只借用 iflow 的"块状字标 + 单色"语言，字本身是本项目的名字。
        # LIX 字标：6 行 × 20 显示列，比原始 Unicode 方块堆更精细、间距更紧。
        # 笔画统一 2 列宽；X 用逐行平移的连通斜线（不是离散方块），
        # 保证交叉处不断裂；字母之间留 1 空列，避免 L/I 的横画连成一片。
        _LOGO_LINES = [
            "██     ██████ ██   █",
            "██       ██    ██  █",
            "██       ██     ████",
            "██       ██      ███",
            "██       ██    ██  █",
            "██████ ██████ ██   █",
        ]

        @classmethod
        def _logo_rows(cls):
            return list(cls._LOGO_LINES)

        def _logo_grad(self, index: int, total: int) -> str:
            """按当前主题的 LOGO_GRAD 四档文字色阶逐行取色（非渐变文字）。

            用整数分档避免出现相邻两行同色断层，主题切换后自动跟随。
            """
            grad = self._c("LOGO_GRAD")
            if total <= 1:
                return grad[0]
            # 把行数均分到色阶上：第 i 行 → floor(i * len(grad) / total)
            i = (index * len(grad)) // total
            if i >= len(grad):
                i = len(grad) - 1
            return grad[i]


        # iflow 第三个提示行是轮转的（实测到 3 种文案），保持同样机制
        _HOME_TIPS = [
            "使用 ! 直接执行 shell 命令",
            "使用 /tools 查看可用工具",
            "使用 @ 引用文件内容",
            "使用 /help 查看全部命令",
        ]

        @staticmethod
        def _fill(container, renderable):
            """把内容塞进容器的唯一定件：有则 update，无则 mount。
            永不 remove_children —— 未等待的移除会把消息泵堵死（按钮按一次就废的根因）。"""
            try:
                kids = list(container.children)
            except Exception:
                kids = []
            if kids:
                try:
                    kids[0].update(renderable)
                    return
                except Exception:
                    pass
            try:
                w = Static(renderable if not isinstance(renderable, str) else renderable,
                           markup=False)
                container.mount(w)
            except Exception:
                pass

        def _enter_home(self):
            """Home 屏：在中间栏内绘制字标与信息卡；三栏常显不隐藏侧栏。"""
            self._home_active = True
            try:
                self.query_one("#chat-scroll").display = False
            except Exception:
                pass
            try:
                self.query_one("#home-hero").display = True
                self.query_one("#main").remove_class("chat-mode")
            except Exception:
                pass
            self._render_home()
            self._update_sidebar()
            self._update_footer()

        # ── Home hero 手工排版（精确到列，复刻 iflow Ink 输出）──

        _HOME_BOX_ROWS = 7          # 信息框内部行数（实测 R12-R18）

        # 信息卡内各行的最长显示宽度（内容改动时同步更新）
        _CARD_MIN_WIDTH = 54

        def _main_width(self) -> int:
            """中栏可用显示宽度（三栏 27/1fr/29 → W−56，左右各 1 内边距）"""
            w = getattr(self.size, "width", 120) or 120
            if w >= 104:
                return max(20, w - 58)
            if w >= 80:
                return max(20, w - 29)
            return max(20, w - 2)

        def _box_width(self) -> int:
            """信息卡宽度按中栏可用宽度收敛，居中不越栏。"""
            w = self._main_width()
            if w < 58:
                return max(30, w - 2)
            return max(self._CARD_MIN_WIDTH, min(72, int(w * 0.78)))

        def _render_home(self):
            """重建 Home hero（居中 logo + 分组信息卡 + 目录提示 + 问候）"""
            try:
                hero = self.query_one("#home-hero", expect_type=Static)
            except Exception:
                return
            from rich.text import Text

            W = self._box_width()
            inner = W - 2
            term_w = max(28, self._main_width())
            # 高度不足或窄栏时精简文案，避免卡片被裁
            narrow = term_w < 58 or (getattr(self.size, "height", 34) or 34) < 24
            if (getattr(self.size, "height", 34) or 34) < 24:
                t = Text()
                t.append(" ◆ Lix CLI ", style=self._c("WELCOME_ACCENT"))
                t.append(f" v{VERSION}  │  /help 查看命令\n", style=self._c("TEXT_DIM"))
                t.append(" 输入消息或@文件路径，开始对话", style=self._c("TEXT_MUTED"))
                hero.update(t)
                return

            def cjk_ljust(s: str, width: int) -> str:
                """按显示宽度左对齐（中文占 2 列）"""
                cur = 0
                for ch in s:
                    cur += 2 if _is_wide(ch) else 1
                if cur > width:
                    out, acc = "", 0
                    for ch in s:
                        cw = 2 if _is_wide(ch) else 1
                        if acc + cw > width:
                            break
                        out += ch
                        acc += cw
                    return out + " " * max(0, width - acc)
                return s + " " * (width - cur)

            t = Text()

            # ── 居中 logo（行级渐变着色）──
            # 以信息卡为视觉轴居中：卡片相对终端居中，logo 相对卡片居中
            card_pad = max(0, (term_w - W) // 2)
            logo_rows = self._logo_rows()
            logo_w = max((_w(r) for r in logo_rows), default=0)
            logo_pad = card_pad + max(0, (W - logo_w) // 2)
            t.append("\n")
            for i, line in enumerate(logo_rows):
                t.append(" " * logo_pad)
                t.append(line, style=self._logo_grad(i, len(logo_rows)))
                t.append("\n")
            t.append("\n")

            # ── 信息卡：圆角框 + 分组标签 + 图标 ──
            def card_top():
                t.append(" " * card_pad)
                t.append("╭" + "─" * inner + "╮\n", style=self._c("BORDER"))

            def card_bottom():
                t.append(" " * card_pad)
                t.append("╰" + "─" * inner + "╯\n", style=self._c("BORDER"))

            card_top()

            def box_line(segments, raw_len):
                """输出一条 │ .... │ ，segments=[(text, style)]，raw_len=已用显示列

                超出卡片内宽时截断，保证边框永远闭合（内容改动不会撑破布局）。
                """
                t.append(" " * card_pad)
                t.append("│", style=self._c("BORDER"))
                used = 0
                for seg_text, seg_style in segments:
                    sw = _w(seg_text)
                    if used + sw > inner:
                        # 只塞进还放得下的部分
                        room = inner - used
                        if room > 0:
                            t.append(_clip_to_width(seg_text, room), style=seg_style)
                        break
                    t.append(seg_text, style=seg_style)
                    used += sw
                t.append(" " * max(0, inner - used), style=self._c("BORDER"))
                t.append("│\n", style=self._c("BORDER"))

            # 卡片内留白
            box_line([], 0)

            # 分组 1：版本
            g1 = [("  * ", self._c("ICON")), ("Lix CLI", self._c("TEXT")),
                  ("  v", self._c("TEXT_DIM")), (VERSION, self._c("STATUS"))]
            box_line(g1, sum(_w(s) for s, _ in g1))

            box_line([], 0)

            # 分组 2：帮助 / 快捷键（命令用紫、快捷键用青，与正文区分）
            # 窄终端降级：省掉说明文字，只留命令与快捷键
            if narrow:
                g2 = [("  * ", self._c("ICON")), ("F9", self._c("CMD")),
                      ("  快捷键速查", self._c("TEXT_DIM")),
                      ("  Alt+T 换主题", self._c("STATUS"))]
            else:
                g2 = [("  * ", self._c("ICON")), ("F9 / Ctrl+G", self._c("CMD")),
                      ("  快捷键速查", self._c("TEXT")),
                      ("  Alt+T 换主题  Ctrl+P 命令面板", self._c("TEXT_DIM"))]
            box_line(g2, sum(_w(s) for s, _ in g2))

            box_line([], 0)

            # 分组 3：社区（窄终端省掉路径前缀）
            if narrow:
                g3 = [("  > ", self._c("ICON")), ("gitee.com/shuiyu1123", self._c("LINK"))]
            else:
                g3 = [("  > ", self._c("ICON")), ("开发者社区", self._c("TEXT")),
                      ("  gitee.com/shuiyu1123/lix-cli", self._c("LINK"))]
            box_line(g3, sum(_w(s) for s, _ in g3))

            box_line([], 0)

            # 分组 4：轮转提示
            g4 = [("  - ", self._c("ICON")), (self._home_tip(), self._c("TEXT_DIM"))]
            box_line(g4, sum(_w(s) for s, _ in g4))

            # 卡片底部留白
            box_line([], 0)

            # 底边框
            card_bottom()

            # 卡片后留白
            t.append("\n\n")

            # R23 黄色目录提示（iflow 整行 #f9e2af）
            try:
                cwd = self.bridge.cwd() or "~"
            except Exception:
                cwd = "~"
            # 长路径只留末两级，避免整行被挤爆（iflow 在根目录时显示 ~）
            try:
                import os as _os
                home = _os.path.expanduser("~")
                if home and cwd.replace("/", "\\").lower().startswith(home.replace("/", "\\").lower()):
                    cwd = "~" + cwd[len(home):]
            except Exception:
                pass
            if _w(cwd) > 40:
                parts = str(cwd).replace("\\", "/").split("/")
                cwd = "…/" + "/".join(parts[-2:])
            warn = " * 您正在 {} 中运行 Lix CLI。建议在特定的项目里运行。".format(cwd)
            t.append(cjk_ljust(warn, max(10, self.size.width - 1)) + "\n", style=self._c("WARNING"))

            t.append("\n\n")

            # ── 问候语：与 logo / 信息卡同一视觉轴（卡片左缘 + 2 列内缩）──
            greet = "Hi～今天想做点什么？"
            greet_pad = card_pad + 2
            t.append(" " * greet_pad)
            t.append(greet, style=self._c("WELCOME_ACCENT"))
            t.append("\n")

            # 末尾不再补换行：分隔线由 composer 的 Rule 接在 R28
            hero.update(t)


        def _home_tip(self) -> str:
            """iflow 第三行提示会轮转（实测三种文案），这里同样轮转。

            刚改完配置时用一次性覆盖文案，保证首页立刻看到结果。"""
            override = getattr(self, "_home_tip_override", None)
            if override:
                self._home_tip_override = None
                return override
            tips = self._HOME_TIPS
            return tips[getattr(self, "_home_tip_idx", 0) % len(tips)]

        def _cycle_home_tip(self):
            if not getattr(self, "_home_active", False):
                return
            self._home_tip_idx = getattr(self, "_home_tip_idx", 0) + 1
            try:
                self._render_home()
            except Exception:
                pass

        def _refresh_home_box(self):
            self._render_home()

        def _center_composer(self):
            """iflow 布局下输入区不居中（左贴边、跟随内容顶对齐），保留空实现兼容调用点。"""
            try:
                self.query_one("#input-line").styles.margin = (0, 0, 0, 0)
            except Exception:
                pass

        def on_resize(self, event):
            esz = getattr(event, "size", None)
            ew, eh = (getattr(esz, "width", 0), getattr(esz, "height", 0)) if esz else (0, 0)
            self._apply_responsive(ew or None, eh or None)
            self.call_after_refresh(self._refresh_on_resize)

        def _refresh_on_resize(self):
            self._apply_responsive()   # 以刷新后的 self.size 再校准一次（防首帧 80 列缓存）
            if getattr(self, "_home_active", False):
                self._render_home()
            self._update_header()
            self._update_footer()
            self._update_sidebar()
            self._update_inspector()

        def _exit_home(self):
            """首条消息后切入会话屏（保持 iflow 单列布局：输入区沉底）"""
            if not getattr(self, "_home_active", False):
                return
            self._home_active = False
            try:
                self.query_one("#main").add_class("chat-mode")
            except Exception:
                pass
            self.query_one("#home-hero").display = False
            self.query_one("#chat-scroll").display = True
            self._update_sidebar()

        def _update_composer_status(self):
            """兼容旧调用：iflow 无盒内状态行，统一走底部状态栏"""
            self._update_footer()

        def _render_welcome_animated(self):
            """逐行动画显示欢迎界面"""
            scroll = self.query_one("#chat-scroll")

            welcome_lines = [
                "",
                "  ╔══════════════════════════════════════════════╗",
                "  ║                                              ║",
                "  ║    Lix CLI v9.4.1                        ║",
                "  ║    智能编程助手 · opencode 风格               ║",
                "  ║                                              ║",
                "  ╚══════════════════════════════════════════════╝",
                "",
                "   代码编辑 · 代码搜索 · Git 集成 · 多引擎",
                "   输入 /help 查看命令 | /model 切换引擎",
                f"   当前引擎: {self.bridge.current_engine()} | 工具: {len(self.bridge.tools())} 个",
                "   支持多行输入 — Shift+回车换行",
                "",
            ]

            for i, line in enumerate(welcome_lines):
                if "╔" in line or "║" in line or "╚" in line:
                    cls = "msg-welcome-line"
                elif line.strip().startswith("Lix"):
                    cls = "msg-welcome-line"
                elif line.strip().startswith("智能"):
                    cls = "msg-welcome-line"
                elif "代码编辑" in line or "输入 /help" in line or "当前引擎" in line:
                    cls = "msg-system-line"
                elif "多行输入" in line:
                    cls = "msg-system-line"
                else:
                    cls = "msg-dim"

                widget = Static(line, classes=cls)
                scroll.mount(widget)
                delay = max(0.01, i * 0.1)
                self.set_timer(delay, lambda w=widget: w.add_class("visible"))

            self.set_timer(max(0.01, len(welcome_lines) * 0.1 + 0.1),
                          lambda: scroll.scroll_end(animate=True, duration=0.3))

        def _render_welcome(self):
            """静态欢迎界面（用于清屏后快速恢复）"""
            scroll = self.query_one("#chat-scroll")
            lines = [
                ("", "msg-dim"),
                ("  ◆ Lix CLI v9.4.1", "msg-welcome"),
                ("", "msg-dim"),
                ("   代码编辑 · 代码搜索 · Git 集成 · 多引擎", "msg-system"),
                ("   输入 /help 查看命令 | /model 切换引擎", "msg-system"),
                (f"   当前引擎: {self.bridge.current_engine()} | 工具: {len(self.bridge.tools())} 个", "msg-system"),
                ("   支持多行输入 — Shift+回车换行", "msg-system"),
                ("", "msg-dim"),
            ]
            for text, cls in lines:
                scroll.mount(Static(text, classes=cls))

        # ── 侧栏更新（左栏三组：会话 / 工作区 / Agent 树）──

        SIDE_W = 24      # 27 − 1 边框 − 左右各 1 内边距
        INSP_W = 26      # 29 − 1 边框 − 左右各 1 内边距

        @staticmethod
        def _section_title(title: str, count: str, width: int) -> str:
            right = (f" {count}") if count else ""
            return title + " " * max(1, width - _w(title) - _w(right)) + right

        def _layout_limits(self):
            h = getattr(self.size, "height", 34) or 34
            return (4, 6, 3) if h < 24 else (8, 18, 5)

        def _update_sidebar(self):
            """按真实数据源刷新左栏三组，绝不编造 agent 计数或假状态。"""
            self._update_session_list()
            self._update_file_tree()
            from rich.text import Text

            t = Text()
            engines = self.bridge.engines()
            current = self.bridge.current_engine()
            t.append(self._section_title("Agent 树", str(len(engines)), self.SIDE_W) + "\n",
                     style=self._c("LABEL"))
            for name in engines:
                active = (name == current)
                t.append("● " if active else "○ ",
                         style=self._c("ACCENT") if active else self._c("FAINT"))
                t.append(_pad_to(name, 13),
                         style=self._c("TEXT") if active else self._c("TEXT_MUTED"))
                t.append("运行中" if active else "空闲",
                         style=self._c("SUCCESS") if active else self._c("TEXT_MUTED"))
                t.append("\n")
            # 仅当真实存在 agent_manager 且有子代理定义时追加 ↳ 行
            mgr = getattr(self.cli, "agent_manager", None)
            if mgr is not None:
                try:
                    subagents = [getattr(a, "name", "") for a in mgr.list()]
                except Exception:
                    subagents = []
                for name in subagents[:6]:
                    if name:
                        t.append(f"↳ {_clip(name, self.SIDE_W - 2)}\n",
                                 style=self._c("TEXT_MUTED"))
            # 工具子节仅在 body ≥24 行时附在 Agent 树下方
            if (getattr(self.size, "height", 34) or 34) - 6 >= 24:
                t.append("工具\n", style=self._c("LABEL"))
                for tool in self.bridge.tools()[:12]:
                    t.append(f"· {_clip(tool.get('name', '?'), self.SIDE_W - 2)}\n",
                             style=self._c("TEXT_MUTED"))
            self._fill(self.query_one("#panel-engine"), t)
            self._sync_tab_highlight()

        # ── 文件树 ──

        @staticmethod
        def _build_file_tree(root, max_depth=2, max_items=40):
            """生成 (name, is_dir) 列表，用于侧栏文件树展示。"""
            items = []
            try:
                entries = sorted(os.listdir(root))
            except OSError:
                return items
            dirs = [e for e in entries if os.path.isdir(os.path.join(root, e))]
            files = [e for e in entries if os.path.isfile(os.path.join(root, e))]
            skip = {'.git', '__pycache__', '.tui_snapshots', '.pytest_cache',
                    'node_modules', '.workbuddy', 'chat_history', 'memory',
                    '.idea', '.vscode', '.venv', 'venv'}
            shown = 0
            for name in dirs + files:
                if name in skip or name.startswith('.'):
                    continue
                if shown >= max_items:
                    items.append(("…", False))
                    break
                is_dir = os.path.isdir(os.path.join(root, name))
                items.append((name, is_dir))
                shown += 1
            return items

        def _update_file_tree(self):
            from rich.text import Text
            _, file_max, _ = self._layout_limits()
            items = self._build_file_tree(self.bridge.cwd())
            t = Text()
            t.append(self._section_title("工作区", str(len(items)), self.SIDE_W) + "\n",
                     style=self._c("LABEL"))
            root = self.bridge.cwd()
            t.append("· " + _clip(os.path.basename(root) or root, self.SIDE_W - 2) + "\n",
                     style=self._c("ACCENT2"))
            for name, is_dir in items[:file_max]:
                label = "· " + name + ("/" if is_dir else "")
                t.append(_clip(label, self.SIDE_W) + "\n", style=self._c("TEXT_MUTED"))
            if len(items) > file_max:
                t.append("  …\n", style=self._c("TEXT_MUTED"))
            self._fill(self.query_one("#panel-files"), t)

        # ── 会话列表 ──

        @staticmethod
        def _format_rel_time(ts: str) -> str:
            if not ts:
                return ""
            try:
                from datetime import datetime
                dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
                diff = (datetime.now() - dt).total_seconds()
                if diff < 60:
                    return "刚刚"
                if diff < 3600:
                    return f"{int(diff // 60)}分钟前"
                if diff < 86400:
                    return f"{int(diff // 3600)}小时前"
                return f"{int(diff // 86400)}天前"
            except Exception:
                return ""

        def _update_session_list(self):
            from rich.text import Text
            sess_max, _, _ = self._layout_limits()
            all_sessions = self.bridge.sessions()
            t = Text()
            t.append(self._section_title("会话", str(len(all_sessions)), self.SIDE_W) + "\n",
                     style=self._c("LABEL"))
            sessions = all_sessions[:sess_max]
            if not sessions:
                t.append("  (无历史会话)", style=self._c("TEXT_MUTED"))
                self._fill(self.query_one("#panel-sessions"), t)
                return
            cur_id = getattr(getattr(self.cli, "current_session", None), "id", None)
            for idx, s in enumerate(sessions):
                sid = getattr(s, "id", None)
                active = ((cur_id is not None and sid == cur_id)
                          or (cur_id is None and idx == 0 and bool(self.bridge.history())))
                rel = self._format_rel_time(getattr(s, "updated_at", "")) or ""
                title = str(getattr(s, "title", None) or sid or "")
                avail = max(4, self.SIDE_W - 3 - _w(rel) - 1)
                t.append("● " if active else "○ ",
                         style=self._c("ACCENT") if active else self._c("FAINT"))
                t.append(_pad_to(title, avail),
                         style=self._c("TEXT") if active else self._c("TEXT_MUTED"))
                if rel:
                    t.append(" " + rel, style=self._c("TEXT_MUTED"))
                t.append("\n")
            self._fill(self.query_one("#panel-sessions"), t)

        # ── 右栏四组（上下文 / 吞吐 / 计划 / 本轮）──
        # 严禁编造假数字：无真实采样器时吞吐固定「— / 暂无采样」；
        # 计划只认 bridge.current_plan()；本轮只列可取得的 5 项。

        @staticmethod
        def _parse_plan(plan: str):
            """解析真实计划文本为 (字形, 文案, 语义色名)；状态不明统一 ·。"""
            rows = []
            for raw in str(plan).splitlines():
                s = raw.strip()
                if not s:
                    continue
                m = re.match(r"^[-*]\s+\[([ xX])\]\s+(.+)$", s)
                if m:
                    done = m.group(1).lower() == "x"
                    rows.append(("✓" if done else "○", m.group(2),
                                 "SUCCESS" if done else "TEXT_MUTED"))
                    continue
                m = re.match(r"^[>→]\s+(.+)$", s)
                if m:
                    rows.append(("▸", m.group(1), "WARNING"))
                    continue
                s = re.sub(r"^(?:\d+[.)]|[-*•])\s*", "", s)
                if s:
                    rows.append(("·", s, "TEXT_MUTED"))
            return rows

        def _tick_inspector(self):
            """0.5s 定时器：刷新右栏真实数据，并在生成中采集真实瞬时 tok/s 序列画折线图。"""
            try:
                if not self.is_mounted:
                    return
                eng = getattr(self.cli, "current_engine", None)
                snap = eng.speed_snapshot() if (eng is not None and hasattr(eng, "speed_snapshot")) else None
                if self.is_generating and snap:
                    if not self._tps_turn_active:
                        self._tps_hist = []
                        self._tps_turn_active = True
                    val = float(snap.get("tps_now") or 0.0)
                    if val > 0:
                        self._tps_hist.append(val)
                        self._tps_hist = self._tps_hist[-160:]
                else:
                    self._tps_turn_active = False
                # 仅在右栏可见时刷新，减少不可见时无意义重排
                if self.query_one("#inspector").display:
                    self._update_inspector()
            except Exception:
                pass

        @staticmethod
        def _nice_top(hi):
            """把 Y 轴上限取整到好看的刻度，从 0 起算不虚报曲线高度。"""
            import math
            if hi <= 10:
                return 10.0
            exp = 10 ** math.floor(math.log10(hi))
            for m in (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
                if m * exp >= hi:
                    return float(m * exp)
            return float(10 * exp)

        @staticmethod
        def _fmt_axis(v):
            v = int(round(v))
            if v >= 10000:
                return f"{v / 1000:.1f}k"
            return str(v)

        def _line_chart_rows(self, vals, width, rows):
            """纯制表符实线折线图（只用边中点接口字符 ─ │ ╭ ╮ ╰ ╯，跨格零缝隙不断线）。
            不用 Braille 盲文点（字体里每个点自带间距，看起来像散点）。
            最新采样锚定右边缘，向左按时间展开；Y 轴从 0 起算不虚报高度。
            返回 list[(axis_prefix, body_str)]，长度恰好为 rows。
            """
            width = max(12, int(width))
            rows = max(2, int(rows))
            top_val = self._nice_top(max(vals) if vals else 100.0)
            lw = max(4, len(self._fmt_axis(top_val)) + 1)
            pw = max(6, width - lw)
            out_rows = []

            if vals:
                n = len(vals)
                top_f = max(1.0, float(top_val))
                if n == 1:
                    xs = [float(pw - 1)]
                else:
                    # 采样间隔固定（最多 3 列/点，整体窗口约 24 个采样），右侧最新
                    dx = min(3.0, (pw - 1) / max(1, n - 1)) if n < 6 else (pw - 1) / 24.0
                    dx = max(1.0, dx)
                    xs = [(pw - 1) - (n - 1 - i) * dx for i in range(n)]

                def y_of(v):
                    ratio = min(1.0, max(0.0, float(v) / top_f))
                    return (1.0 - ratio) * (rows - 1)

                r_list = []
                for x in range(pw):
                    if x <= xs[0]:
                        yv = y_of(vals[0])
                    elif x >= xs[-1]:
                        yv = y_of(vals[-1])
                    else:
                        yv = y_of(vals[-1])
                        for i in range(n - 1):
                            if xs[i] <= x <= xs[i + 1]:
                                span = xs[i + 1] - xs[i]
                                t = (x - xs[i]) / span if span > 1e-6 else 0.0
                                yv = y_of(vals[i]) + (y_of(vals[i + 1]) - y_of(vals[i])) * t
                                break
                    r_list.append(max(0, min(rows - 1, int(round(yv)))))

                # 每个格子只记录边中点方向的连接臂：E=0, S=90, W=180, N=270
                arms = [[set() for _ in range(pw)] for _ in range(rows)]
                for x in range(pw):
                    ya = r_list[x - 1] if x > 0 else r_list[0]
                    yb = r_list[x]
                    lo, hi = min(ya, yb), max(ya, yb)
                    for y in range(lo, hi + 1):
                        cell_arms = arms[y][x]
                        if y == ya:
                            cell_arms.add(180)
                        if y == yb:
                            cell_arms.add(0)
                        if y > lo:
                            cell_arms.add(270)
                        if y < hi:
                            cell_arms.add(90)

                char_map = {
                    (0,): "╶", (90,): "╷", (180,): "╴", (270,): "╵",
                    (0, 90): "╭", (90, 180): "╮", (180, 270): "╯", (0, 270): "╰",
                    (0, 180): "─", (90, 270): "│",
                }
                for y in range(rows):
                    body = "".join(char_map.get(tuple(sorted(arms[y][x])), " ") for x in range(pw))
                    if y == 0:
                        pre = f"{self._fmt_axis(top_val):>{lw - 1}}┤"
                    elif y == rows - 1:
                        pre = f"{'0':>{lw - 1}}└"
                    else:
                        pre = " " * (lw - 1) + "│"
                    out_rows.append((pre, body))
            else:
                for y in range(rows):
                    if y == 0:
                        pre = f"{self._fmt_axis(top_val):>{lw - 1}}┤"
                    elif y == rows - 1:
                        pre = f"{'0':>{lw - 1}}└"
                    else:
                        pre = " " * (lw - 1) + "│"
                    out_rows.append((pre, " " * pw))
            return out_rows

        def _line_chart_text(self, vals, width, rows, hint):
            from rich.text import Text
            t = Text()
            lines = self._line_chart_rows(vals, width, rows)
            for idx, (pre, body) in enumerate(lines):
                t.append(pre, style=self._c("TEXT_MUTED"))
                if not vals and idx == (rows - 1) // 2:
                    pad_left = max(0, (width - len(pre) - _w(hint)) // 2)
                    t.append(" " * pad_left + _clip(hint, width - len(pre)), style=self._c("TEXT_MUTED"))
                else:
                    t.append(body, style=self._c("ACCENT") if vals else self._c("FAINT"))
                t.append("\n")
            return t

        def _team_panel_text(self, W: int):
            """C2 预算与并发进度面板（剩余预算/并发工具数/角色状态）。

            极简模式不混入 Team/Link 面板，沿用 minimal_tools 白名单纪律；
            样式全部走 _c() 主题色，自动适配 obsidian/amber/paper 三主题。
            """
            from rich.text import Text
            from .minimal_tools import is_minimal_enabled
            empty = Text()
            if is_minimal_enabled():
                return empty, False
            cli = getattr(self, "cli", None)
            lines = []
            bg = getattr(cli, "budget_guard", None)
            snap = bg.snapshot() if bg is not None and hasattr(bg, "snapshot") else None
            if snap is not None:
                def _fmt(x):
                    return "∞" if x == float("inf") else f"{max(0.0, x):.0f}s"
                tail = " · 收尾中" if getattr(snap, "finalizing", False) else ""
                lines.append(("预算", f"会话{_fmt(snap.session_remaining)} · 任务{_fmt(snap.task_remaining)}{tail}"))
            ev = getattr(cli, "event_log", None)
            batches = ev.by_kind("batch_summary") if ev is not None and hasattr(ev, "by_kind") else []
            if batches:
                last = batches[-1].get("payload") or {}
                lines.append(("并发", f"最近 {last.get('concurrency_used', 0)} 路 · {last.get('count', 0)} 调用"))
            ta = getattr(cli, "team_agent", None)
            if ta is not None and getattr(ta, "state", None) is not None:
                st = ta.state.state
                roles = ",".join(getattr(ta.pool, "active_models", []) or []) or "无"
                s = getattr(getattr(ta, "coordinator", None), "last_summary", None)
                deg = f" · 降级={s.degraded_level}" if s is not None and s.degraded_level else ""
                lines.append(("协作", f"{st} · 活跃={roles}{deg}"))
            if not lines:
                return empty, False
            t = Text()
            for i, (label, body) in enumerate(lines):
                if i:
                    t.append("\n")
                t.append(f"{label}  ", style=self._c("LABEL"))
                t.append(_clip(body, max(0, W - 6)), style=self._c("TEXT_MUTED"))
            return t, True

        def _update_inspector(self):
            from rich.text import Text
            W = self.INSP_W
            try:
                h = self.size.height or 34
            except Exception:
                h = 34
            plan_cap = 2 if h >= 38 else (1 if h >= 32 else 0)
            chart_rows = 6 if h >= 38 else (4 if h >= 33 else (3 if h >= 27 else 2))

            # 1) 上下文（3 行）：已用百分比 + 进度条 + used / limit
            e = getattr(self.cli, 'current_engine', None)
            used = getattr(e, 'last_prompt_tokens', None) if e else None
            win = None
            if e and hasattr(e, 'context_window'):
                try:
                    win = e.context_window()
                except Exception:
                    win = None
            t = Text()
            if isinstance(used, (int, float)) and isinstance(win, (int, float)) and win > 0:
                ratio = min(1.0, max(0.0, used / win))
                filled = int(round(ratio * W))
                t.append("上下文", style=self._c("LABEL"))
                t.append(f"{ratio*100:.1f}% 已用\n", style=self._c("ACCENT"))
                t.append("█" * filled, style=self._c("ACCENT"))
                t.append("░" * (W - filled) + "\n", style=self._c("FAINT"))
                t.append(f"{int(used):,} / {int(win):,}", style=self._c("TEXT_MUTED"))
            elif isinstance(used, (int, float)):
                t.append("上下文\n", style=self._c("LABEL"))
                t.append(f"{int(used):,} tokens\n上限未知", style=self._c("TEXT_MUTED"))
            else:
                t.append("上下文\n", style=self._c("LABEL"))
                t.append(self._context_left_text().strip() + "\n尚未调用模型", style=self._c("TEXT_MUTED"))
            self._safe_fill_insp("#insp-context", t)

            # 2) 吞吐：真实 speed_snapshot() + Braille 多行折线图（0.5s 采样 tps_now）
            t = Text()
            t.append("吞吐", style=self._c("LABEL"))
            snap = None
            try:
                snap = e.speed_snapshot() if (e is not None and hasattr(e, "speed_snapshot")) else None
            except Exception:
                snap = None
            hist = list(getattr(self, "_tps_hist", None) or [])
            mark = ""
            if hist and snap and snap.get("tps_avg"):
                mark = "" if snap.get("exact") else "≈"
                rate = (f"{mark}{snap['tps_now']:.0f} 实时" if (snap.get("generating") and snap.get("tps_now"))
                        else f"{mark}{snap['tps_avg']:.0f} tok/s")
                t.append(f"  {rate}\n", style=self._c("SUCCESS"))
            else:
                t.append("\n", style=self._c("TEXT_MUTED"))
            t.append_text(self._line_chart_text(hist, W, chart_rows, "发送消息后绘制"))
            if hist and snap and snap.get("tps_avg"):
                line3 = f"{mark}{snap.get('tokens', 0):,} tok · {snap['elapsed']:.1f}s"
                if snap.get("ttft") is not None and _w(line3) + _w(f" · 首字{snap['ttft']:.2f}s") <= W:
                    line3 += f" · 首字{snap['ttft']:.2f}s"
                t.append(_clip(line3, W), style=self._c("TEXT_MUTED"))
            else:
                t.append(_clip("暂无采样 · 0.5s 实时测速", W), style=self._c("TEXT_MUTED"))
            self._safe_fill_insp("#insp-throughput", t)

            # 3) 计划：唯一来源 bridge.current_plan()
            plan = self.bridge.current_plan() or ""
            rows = self._parse_plan(plan)
            t = Text()
            if not rows:
                t.append("计划  ", style=self._c("LABEL"))
                t.append(_clip("暂无计划" if self.bridge.plan_mode() else "未开启 · Ctrl+O", W - 7),
                         style=self._c("TEXT_MUTED"))
            elif plan_cap == 0:
                mark, text, style_name = rows[0]
                t.append("计划 ", style=self._c("LABEL"))
                t.append(_clip(f"{mark} {text}", W - 6), style=self._c(style_name))
            else:
                t.append("计划\n", style=self._c("LABEL"))
                for mark, text, style_name in rows[:plan_cap]:
                    t.append(f"{mark} {_clip(text, W - 2)}\n", style=self._c(style_name))
            self._safe_fill_insp("#insp-plan", t)

            # 4) 本轮（2 行）：模型 + 状态/消息/工具
            eobj = getattr(self.cli, 'current_engine', None)
            try:
                model = (eobj.current_model_name() if eobj else '') or ''
            except Exception:
                model = ''
            status = ((self._stage_text or "生成中") if self.is_generating else "就绪")
            t = Text()
            t.append("本轮  ", style=self._c("LABEL"))
            t.append(_clip(model or "—", W - 7) + "\n", style=self._c("TEXT"))
            meta = f"{status} · 消息{len(self.bridge.history())} · 工具{len(self.bridge.tools())}"
            t.append(_clip(meta, W), style=self._c("TEXT_MUTED"))
            self._safe_fill_insp("#insp-round", t)

            # 4b) C2 预算与并发进度面板（极简模式隐藏）
            team_text, team_visible = self._team_panel_text(W)
            self._set_display("#insp-team", team_visible)
            if team_visible:
                self._safe_fill_insp("#insp-team", team_text)

            # 5) 常显快捷键速查（底部关键卡，绝不裁掉）
            t = Text()
            t.append("快捷键速查", style=self._c("LABEL"))
            t.append("  F9 详情\n", style=self._c("ACCENT2"))
            quick = [
                ("Alt+T", "换主题"),
                ("Ctrl+P", "命令面板"),
                ("F2", "换模型"),
                ("Shift+Tab", "换模式"),
                ("Ctrl+T", "思考挡位"),
                ("F6", "开关右栏"),
                ("F7", "主题/样式"),
                ("F8", "通知中心"),
                ("Alt+P", "全部功能"),
                ("Esc", "取消/关闭"),
            ]
            if h < 28:
                quick = [("Alt+T", "换主题"), ("F9", "全部快捷键")]
            elif h < 32:
                quick = [("Alt+T", "换主题"), ("Ctrl+P", "命令面板"), ("F2", "换模型"), ("F9", "全部快捷键")]
            for idx, (k, desc) in enumerate(quick):
                t.append(_pad_to(k, 11), style=self._c("ACCENT2"))
                t.append(desc + ("\n" if idx < len(quick) - 1 else ""), style=self._c("TEXT"))
            self._safe_fill_insp("#insp-keys", t)

        def _safe_fill_insp(self, selector, text_obj):
            try:
                self._fill(self.query_one(selector), text_obj)
            except Exception:
                pass

        # ── 右栏开关与快捷键速查浮层 ──

        def action_toggle_inspector(self):
            """F6：右栏开关。W>=104 切换停靠列；80<=W<104 切换右侧浮层抽屉。"""
            try:
                w = self.size.width or 120
            except Exception:
                w = 120
            if w >= 104:
                self._inspector_pref = not getattr(self, "_inspector_pref", True)
                self._inspector_drawer = False
            else:
                self._inspector_drawer = not getattr(self, "_inspector_drawer", False)
                self._inspector_pref = True
            self._apply_responsive()
            if self.query_one("#inspector").display:
                self._update_inspector()
            # D2：持久化右栏/抽屉偏好
            self.prefs.set("inspector_visible", bool(getattr(self, "_inspector_pref", True)))
            self.prefs.set("inspector_drawer", bool(getattr(self, "_inspector_drawer", False)))

        def action_show_keys(self):
            """F9 / Ctrl+G / ?（非输入框）/ /keys：开关快捷键速查浮层。"""
            try:
                ov = self.query_one("#keys-overlay")
            except Exception:
                return
            is_open = bool(ov.display)
            if is_open:
                ov.display = False
                ov.styles.display = "none"
                try:
                    self._user_input().focus()
                except Exception:
                    pass
                return
            self._close_other_overlays(keep="keys")
            self._render_keys_overlay()
            ov.can_focus = True
            ov.display = True
            ov.styles.display = "block"
            ov.focus()

        def _render_keys_overlay(self):
            from rich.text import Text
            from rich.cells import cell_len

            def cpad(s: str, n: int) -> str:
                out, acc = [], 0
                for ch in s:
                    cw = cell_len(ch)
                    if acc + cw > n:
                        break
                    out.append(ch)
                    acc += cw
                return "".join(out) + " " * max(0, n - acc)

            try:
                w = self.size.width or 120
                h = self.size.height or 34
            except Exception:
                w, h = 120, 34
            narrow = w < 100 or h < 28
            t = Text()
            t.append(" Lix CLI 快捷键速查\n", style=self._c("ACCENT"))
            t.append(" 关闭: Esc / Enter / Space / F9 / Ctrl+G\n\n", style=self._c("TEXT_MUTED"))
            t.append(" 为什么按 t 会打出字母? 光标在输入框里时，字母键优先打字。\n", style=self._c("WARNING"))
            t.append(" 下面带 Ctrl / Alt / F 的组合键，在输入框里直接生效，不用切焦点:\n\n", style=self._c("TEXT_DIM"))

            left = [
                ("Alt+P", "功能总控面板(全部图形面板)"),
                ("F7 / F8", "主题与样式面板 / 通知中心"),
                ("F9 / Ctrl+G", "打开/关闭本教程"),
                ("Alt+T / F5", "循环切换主题(含自定义)"),
                ("Ctrl+P", "命令面板(搜所有功能)"),
                ("F2", "切换模型"),
                ("F1 / F6", "开关左栏 / 右栏"),
                ("Shift+Tab / Alt+M", "换模式(智能/YOLO/计划)"),
                ("Ctrl+T", "切换思考挡位"),
                ("Ctrl+O", "计划模式开关"),
                ("Ctrl+N / Ctrl+L", "新对话 / 清屏"),
                ("F3 / F4", "历史输入 / 折叠工具"),
                ("Enter / Shift+Enter", "发送 / 换行"),
                ("Esc", "取消生成 / 关闭面板与通知"),
            ]
            right = [
                ("面板内 R / D", "会话重命名 / 删除(确认框)"),
                ("顶栏按钮", "鼠标点左栏/右栏/功能/会话/手机/模型/主题/通知"),
                ("/setup", "重新进入 4 步首启向导"),
                ("/theme [名]", "主题面板 / 切换内置或自定义主题"),
                ("/ 或 @", "命令候选 / 引用文件"),
                ("Tab", "补全候选，不执行"),
                ("Ctrl+Space", "输入框与聊天区切换焦点"),
                ("t (聊天区聚焦)", "换主题"),
                ("j / k (聊天区)", "上下滚动"),
                ("Ctrl+F / Ctrl+B", "翻页下 / 翻页上"),
                ("i (聊天区)", "回到输入框"),
                ("Ctrl+X", "前缀: n新会话 c压缩 x导出 q退出 ?帮助"),
                ("/help", "列出全部斜杠命令"),
                ("/keys", "斜杠命令打开本教程"),
            ]
            if not narrow:
                for (lk, ld), (rk, rd) in zip(left, right):
                    row = Text()
                    row.append("  " + cpad(lk, 20), style=self._c("ACCENT2"))
                    row.append(cpad(ld, 28), style=self._c("TEXT"))
                    row.append("  ")
                    if rk or rd:
                        row.append(cpad(rk, 20), style=self._c("ACCENT2"))
                        row.append(rd, style=self._c("TEXT"))
                    row.append("\n")
                    t.append_text(row)
            else:
                compact_rows = left[:10] + [("面板内 R / D", "会话重命名 / 删除(确认框)")]
                for k, d in compact_rows:
                    t.append("  " + cpad(k, 18), style=self._c("ACCENT2"))
                    t.append(_clip(d, max(10, min(36, w - 26))) + "\n", style=self._c("TEXT"))
                t.append("\n  窗口拉宽(>=100列)可看两栏完整教程", style=self._c("TEXT_MUTED"))

            try:
                card = self.query_one("#keys-card", Static)
                card.update(t)
                card.styles.width = min(98, max(40, w - 8))
            except Exception:
                pass

        # ── 标签页切换 ──

        def _sync_tab_highlight(self):
            """同步标签高亮状态"""
            tab_map = {"sessions": "tab-sessions", "files": "tab-files",
                       "engine": "tab-engine", "status": "tab-status"}
            for tid in tab_map.values():
                try:
                    w = self.query_one(f"#{tid}")
                    if tid == tab_map.get(self._sidebar_tab, ""):
                        w.add_class("sidebar-tab-active")
                    else:
                        w.remove_class("sidebar-tab-active")
                except Exception:
                    pass

        def _switch_sidebar_tab(self, tab: str):
            """侧栏为分节盒常显（opencode 式），tab 记忆仅用于快捷键高亮"""
            self._sidebar_tab = tab
            self._update_sidebar()

        def action_tab_engine(self):
            if self._guard_chat():
                return
            self._switch_sidebar_tab("engine")

        def action_tab_files(self):
            if self._guard_chat():
                return
            self._switch_sidebar_tab("files")

        def action_tab_sessions(self):
            if self._guard_chat():
                return
            self._switch_sidebar_tab("sessions")

        def action_tab_status(self):
            if self._guard_chat():
                return
            self._switch_sidebar_tab("status")

        def _update_header(self):
            """顶栏 1 行：◆ Lix CLI │ 工作区 │ 引擎 [PLAN] …… 主题名 时间"""
            try:
                hdr = self.query_one("#tui-header", expect_type=Static)
            except Exception:
                return
            from rich.text import Text
            from datetime import datetime

            engine = self.bridge.current_engine()
            plan_tag = " [PLAN]" if self.bridge.plan_mode() else ""
            workspace = os.path.basename(self.bridge.cwd()) or self.bridge.cwd()
            left_raw = f"Lix CLI │ {workspace} │ {engine}{plan_tag}"
            # 顶栏 padding 0 1（2 列）+ "◆ "（2 列），故内容预算 = W − 4
            avail = max(24, (self.size.width or 120) - 4)
            disp_theme = self._current_theme_display_name()
            theme_cn = {"obsidian": "深色", "amber": "琥珀", "paper": "纸白"}.get(disp_theme, disp_theme)
            right = f"主题·{theme_cn}  {datetime.now():%H:%M}"
            left = _clip(left_raw, max(12, avail - _w(right) - 2))
            pad = " " * max(1, avail - _w(left) - _w(right))

            t = Text()
            t.append("◆ ", style=self._c("ACCENT"))
            t.append(left, style=self._c("TEXT_DIM"))
            t.append(pad + right, style=self._c("TEXT_MUTED"))
            hdr.update(t)

        def _update_status(self, text: str):
            self._footer_left = text
            self._update_footer()

        def _update_footer(self):
            """状态栏两行（H<24 时 L2 信息并入 L1）：
                L1: <模型> · <上下文剩余> · <模式>
                L2: cwd <路径> · <思考挡位> · t 主题 · f5 输入框内换主题
            """
            try:
                l1 = self.query_one("#status-line-1", expect_type=Static)
                l2 = self.query_one("#status-line-2", expect_type=Static)
            except Exception:
                return
            from rich.text import Text

            engine = self.bridge.current_engine()
            eobj = getattr(self.cli, 'current_engine', None)
            try:
                model = (eobj.current_model_name() if eobj else '') or engine
            except Exception:
                model = engine
            ctx = self._context_left_text()
            try:
                w = self.size.width or 120
            except Exception:
                w = 120
            compact = w < 104

            # ── L1：两栏时把上下文进度迁入（§4 信息迁移）──
            t1 = Text()
            t1.append(model, style=self._c("STATUS"))
            if ctx:
                t1.append("  " + ctx.strip(), style=self._c("TEXT_DIM"))
            if compact:
                tok = self._token_str()
                if tok:
                    t1.append(_clip(tok, max(0, w - 24)), style=self._c("TEXT_MUTED"))
            t1.append("  ·  ", style=self._c("TEXT_MUTED"))
            t1.append(self._mode_name(), style=self._c("ACCENT"))
            fb = (getattr(self, "_footer_left", "") or "").strip()
            if fb and fb != "就绪":
                t1.append("  ·  ", style=self._c("TEXT_MUTED"))
                t1.append(_clip(fb, max(12, w - 30)), style=self._c("ACCENT2"))
            l1.update(t1)

            # ── L2 ──
            try:
                cwd = self.bridge.cwd()
            except Exception:
                cwd = getattr(self, "_footer_left", "~") or "~"
            think = self._thinking_footer_text()
            # 快捷键提示优先保证完整显示，cwd 只给剩余宽度（从左侧截断保留目录名）
            if w >= 140:
                hint = "F9 快捷键 · Alt+T 主题 · Ctrl+P 命令 · F2 模型 · F6 右栏 · Esc 取消"
            elif w >= 104:
                hint = "F9 快捷键 · Alt+T 主题 · Ctrl+P 命令 · F6 右栏"
            else:
                hint = "F9 教程 · Alt+T 主题"
            tail = ("  ·  " + think.strip()) if think else ""
            tail += "  ·  " + hint
            room = max(8, w - _w("cwd ") - _w(tail) - 4)
            show_cwd = cwd if _w(cwd) <= room else ("…" + cwd[-max(1, room - 1):])
            t2 = Text()
            t2.append("cwd ", style=self._c("TEXT_MUTED"))
            t2.append(show_cwd, style=self._c("TEXT_DIM"))
            if think:
                t2.append("  ·  ", style=self._c("TEXT_MUTED"))
                t2.append(think.strip(), style=self._c("ACCENT2"))
            t2.append("  ·  ", style=self._c("TEXT_MUTED"))
            t2.append(hint, style=self._c("ACCENT2"))
            l2.update(t2)


        def _context_left_text(self):
            """iflow 实测文案：` 上下文剩余 N%`（N = 100 - 已用比例）"""
            e = getattr(self.cli, 'current_engine', None)
            if not e:
                return ""
            used = getattr(e, 'last_prompt_tokens', None)
            win = None
            if hasattr(e, 'context_window'):
                try:
                    win = e.context_window()
                except Exception:
                    win = None
            if used is None or not win:
                return " 上下文剩余 100%"
            ratio = min(1.0, max(0.0, used / win))
            left = int(round((1.0 - ratio) * 100))
            return f" 上下文剩余 {left}%"

        def _token_str(self):
            """token 用量进度（token 感知压缩联动，引擎支持时显示）"""
            e = getattr(self.cli, 'current_engine', None)
            if not e:
                return ""
            used = getattr(e, 'last_prompt_tokens', None)
            win = None
            if hasattr(e, 'context_window'):
                try:
                    win = e.context_window()
                except Exception:
                    win = None
            if used and win:
                ratio = min(1.0, used / win)
                filled = int(ratio * 10)
                bar_s = "▓" * filled + "░" * (10 - filled)
                return f" | {used}/{win} {bar_s}"
            if used:
                return f" | {used} tok"
            return ""

        # ── 消息追加（opencode 式 role 标记：❯ 用户 / ● Lix / ◈ 工具）──

        def _append(self, widget):
            scroll = self.query_one("#chat-scroll")
            scroll.mount(widget)
            try:
                scroll.scroll_end(animate=False)
            except Exception:
                pass

        def _add(self, text, cls="msg-dim"):
            widget = MessageBubble(text, classes=cls)
            self._append(widget)

        def _add_markup(self, markup: str, cls="msg-ai") -> bool:
            """把 Rich 标记字符串渲染成带样式的行；解析失败返回 False 走原路径"""
            try:
                from rich.text import Text
                t = Text.from_markup(markup)
            except Exception:
                return False
            try:
                self._append(MessageBubble(t, classes=cls))
                return True
            except Exception:
                return False

        def _add_renderable(self, renderable, cls="msg-ai") -> bool:
            """直接塞一个 rich 可渲染对象（Panel / Table / Group）"""
            try:
                self._append(MessageBubble(renderable, classes=cls))
                return True
            except Exception:
                return False

        def _user_msg(self, text):
            """iflow 扁平风用户消息：蓝色 > 前缀 + 正文，下面一行 You·时间"""
            self._exit_home()
            try:
                from rich.text import Text
                t = Text()
                t.append("> ", style=self._c("USER"))
                t.append(str(text), style=self._c("TEXT"))
                self._append(Static(t, classes="msg-user-box", markup=False))
            except Exception:
                self._append(Static(f"> {text}", classes="msg-user-box", markup=False))
            try:
                from datetime import datetime
                stamp = f"You · {datetime.now():%H:%M}"
            except Exception:
                stamp = "You"
            self._append(Static(stamp, classes="msg-user-meta", markup=False))

        def _ai_msg(self, text):
            """opencode 式 AI 回复：markdown 渲染 + 代码块带框/语言标签（renderable 直传保高亮）"""
            try:
                from rich.markdown import Markdown
                parts = re.split(r'```(\w*)\n(.*?)```', str(text), flags=re.DOTALL)
                for i, part in enumerate(parts):
                    if not part.strip():
                        continue
                    if i % 3 == 0:
                        md = Markdown(part, code_theme=self._code_theme(), hyperlinks=False)
                        self._append(MessageBubble(md, classes="md-body"))
                    elif i % 3 == 2:
                        lang = parts[i - 1] if i > 1 else ""
                        syntax = Syntax(part, lang or "text", theme=self._code_theme(),
                                        line_numbers=True, word_wrap=True)
                        panel = Panel(syntax, title=lang or "code",
                                      border_style=f"dim {self._c('BORDER')}",
                                      box=ROUNDED, padding=(0, 1))
                        self._append(MessageBubble(panel, classes="code-block"))
            except Exception:
                self._add(f"● {str(text)}", "msg-ai")

        def _render_with_code(self, text):
            """非代码段按 Markdown 富文本渲染（E1），代码块保持 Syntax 高亮。"""
            parts = re.split(r'```(\w*)\n(.*?)```', text, flags=re.DOTALL)
            i = 0
            while i < len(parts):
                if i % 3 == 0:
                    if parts[i].strip():
                        try:
                            from rich.markdown import Markdown
                            self._add_renderable(
                                Markdown(parts[i].strip(), code_theme=self._code_theme(),
                                         hyperlinks=False), "msg-ai")
                        except Exception:
                            for line in parts[i].strip().split('\n'):
                                self._add(f"  ● {line}", "msg-ai")
                elif i % 3 == 2:
                    code = parts[i]
                    lang = parts[i-1] if i > 1 else ""
                    try:
                        syntax = Syntax(code, lang or "python", theme=self._code_theme(),
                                        line_numbers=True, word_wrap=True)
                        panel = Panel(syntax, title=lang or "code",
                                      border_style=f"dim {self._c('BORDER')}",
                                      box=ROUNDED, padding=(0, 1))
                        widget = MessageBubble(panel, classes="code-block")
                        self._append(widget)
                    except Exception:
                        for line in code.split('\n'):
                            self._add(f"    {line}", "msg-dim")
                i += 1

        def _tool_ok(self, name, args):
            self._tool_row(name, args, ok=True)

        def _tool_err(self, name, args):
            self._tool_row(name, args, ok=False)

        def _tool_row(self, name, args, ok):
            """opencode InlineToolRow 式：折叠单行摘要，展开附参数细节"""
            mark = "✓" if ok else "✗"
            cls = "tool-row" if ok else "msg-tool-err"
            if self._tool_folded:
                self._add(f"  ◈ {name}  {mark}", cls)
                return
            summary = str(args or "").strip().replace("\n", " ")[:50]
            self._add(f"  ◈ {name}  {summary}  {mark}", cls)
            for ln in str(args or "").split('\n')[:6]:
                self._add(f"    {ln}", "tool-detail")

        # ── 等待指示条（防「误判卡死」）──
        #
        # 为什么不复用消息流里的 ThinkingSpinner：那个挂在 #chat-scroll 内，
        # 新消息 _add 会追加到它后面把它顶上去，必须频繁摘挂重建（计时归零、
        # 且有 AwaitRemove 堵泵风险）。改成固定一行后，全程只 update 文本，
        # 不参与挂载生命周期，计时连续、零竞态。

        STAGE_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

        def _stage_speed_text(self):
            """正在流式接收时追加「· ≈128 tok/s」；拿不到速度就返回空串。

            数字带 ≈ 表示按字符估算（流式里拿不到真 token 数）；
            端点自己吐了 usage 才会显示真值（无 ≈）。
            """
            try:
                eng = getattr(self.cli, "current_engine", None)
                snap = eng.speed_snapshot() if eng is not None else None
            except Exception:
                return ""
            if not snap or not snap.get("generating"):
                return ""
            tps = snap.get("tps_now") or 0
            if tps < 1:
                return ""
            mark = "" if snap.get("exact") else "≈"
            return f"  ·  {mark}{tps:.0f} tok/s"

        def _stage_paint(self):
            """重绘指示条。秒数持续增长 = 进程还活着，这是防误判最直接的信号。"""
            if self._stage_depth <= 0:
                return
            w = self._stage_widget
            if w is None:
                try:
                    w = self._stage_widget = self.query_one("#stage-line", Static)
                except Exception:
                    return
            spin = self.STAGE_FRAMES[self._stage_frame % len(self.STAGE_FRAMES)]
            self._stage_frame += 1
            el = int(time.monotonic() - self._stage_t0)
            try:
                w.update(f"  {spin} {self._stage_text}  {el}s{self._stage_speed_text()}")
            except Exception:
                pass

        def _tick_stage(self):
            """定时器（0.1s）：无活跃阶段时直接返回，空闲零开销。"""
            if self._stage_depth > 0:
                self._stage_paint()

        def _tui_stage(self, text):
            """cli 线程回调：设置等待阶段。

            text 非空 → 该层开始工作（计数 +1、切阶段文字、显示指示条）；
            text=None → 该层结束（计数 -1，归零才隐藏）。

            必须用引用计数：FC 工具执行会经 process_conversation 再入下一轮请求，
            嵌套时内层先退。用单个布尔量的话，内层先结束时会把外层的指示条
            提前关掉——正好又变成「干等、屏幕不动」。
            """
            def _apply():
                w = self._stage_widget
                if w is None:
                    try:
                        w = self._stage_widget = self.query_one("#stage-line", Static)
                    except Exception:
                        return
                if text is None:
                    self._stage_depth = max(0, self._stage_depth - 1)
                    if self._stage_depth == 0:
                        w.remove_class("active")
                        # 文本一并清空：只靠 CSS 隐藏的话，万一某个主题改了
                        # display 规则，旧速度数字会以残影留在底行
                        try:
                            w.update("")
                        except Exception:
                            pass
                    else:
                        self._stage_text = "思考中"
                        self._stage_paint()
                    return

                if text == "等待模型响应":
                    # 每轮请求的边界（FC 工具执行完会再来一轮）：
                    # 思考块与正文气泡各自另起，别把两轮内容糊进同一个块。
                    self._think_widget = None
                    self._stream_widget = None
                    self._stream_buf = ""

                if self._stage_depth == 0:
                    self._stage_t0 = time.monotonic()
                    self._stage_frame = 0
                self._stage_depth += 1
                self._stage_text = text
                w.add_class("active")
                self._stage_paint()
                self._update_toast_bar_live(f"状态 · {text}")

            try:
                self.call_from_thread(_apply)
            except RuntimeError:
                # 已在 UI 线程
                try:
                    self.call_after_refresh(_apply)
                except Exception:
                    pass
            except Exception:
                pass

        def _show_thinking(self):
            """显示动画思考指示器"""
            self._remove_thinking()
            spinner = ThinkingSpinner(classes="thinking-indicator")
            scroll = self.query_one("#chat-scroll")
            scroll.mount(spinner)
            try:
                scroll.scroll_end(animate=False)
            except Exception:
                pass
            self._thinking_widget = spinner

        def _remove_thinking(self):
            """移除思考指示器（等待式卸载，防 AwaitRemove 悬挂堵泵）"""
            w = self._thinking_widget
            self._thinking_widget = None
            if w is not None:
                self._safe_unmount(w, "rm-thinking")

        def _show_typing_indicator(self):
            """显示打字指示器"""
            self._remove_typing_indicator()
            indicator = TypingIndicator(classes="thinking-indicator")
            scroll = self.query_one("#chat-scroll")
            scroll.mount(indicator)
            try:
                scroll.scroll_end(animate=False)
            except Exception:
                pass
            self._typing_widget = indicator

        def _remove_typing_indicator(self):
            """移除打字指示器（等待式卸载）"""
            w = self._typing_widget
            self._typing_widget = None
            if w is not None:
                self._safe_unmount(w, "rm-typing")

        def _safe_unmount(self, w, group):
            """等待式卸载：裸 remove() 返回未等待的 AwaitRemove 会堵死消息泵"""
            try:
                w.stop()
            except Exception:
                pass

            async def _job():
                try:
                    await w.remove()
                except Exception:
                    pass

            try:
                self.run_worker(_job(), group=group, exclusive=False)
            except Exception:
                pass

        def _thinking(self):
            """兼容旧接口"""
            self._show_thinking()

        _MD_HINT = re.compile(
            r"(?m)^\s*(#{1,6}\s|> |[-*+]\s|\d+\.\s|\|.*\|)|"
            r"\*\*[^*]+\*\*|\[[^\]]+\]\([^)]+\)|```", re.MULTILINE)

        def _system(self, text):
            """系统/控制面提示：含 Markdown 语法时渲染富文本（E1），纯文本保持原样。"""
            s = str(text)
            if self._MD_HINT.search(s) and len(s) < 4000:
                try:
                    from rich.markdown import Markdown
                    if self._add_renderable(Markdown(s, code_theme=self._code_theme(),
                                                     hyperlinks=False), "msg-system"):
                        return
                except Exception:
                    pass
            self._add(f"  ℹ  {s}", "msg-system")

        def _ok(self, text):
            self._add(f"  ✓  {text}", "msg-system")

        def _error(self, text):
            # iflow 同款：错误/用法提示统一 ✕ 前缀，一眼区分
            self._add(f"  ✕  {text}", "msg-error")

        # ── 多行输入处理 ──

        def action_newline(self):
            """Shift+Enter 在输入框插入换行"""
            text_area = self.query_one("#user-input")
            if text_area.has_focus:
                text_area.insert("\n")

        def action_send_message(self):
            """回车发送消息（菜单打开时 = 选中候选；添加模型向导中 = 提交当前项）"""
            # 添加模型向导优先：这一轮的输入是参数，不是对话
            if getattr(self, "_wiz", None):
                ta = self._user_input()
                text = ta.text
                ta.clear()
                try:
                    self._wiz_submit(text)
                except Exception as e:
                    self._error(f"向导异常: {e}")
                    self._wiz = None
                return

            menu = self._slash_menu()
            if menu is not None and menu.is_open():
                self.action_slash_accept()
                return
            if getattr(self, "_just_accepted", False):
                # 刚由菜单补全，这一次 Enter 不再当作发送
                return
            if self.is_generating:
                self._system("生成中…（Esc 取消当前任务后再发）")
                return
            text_area = self.query_one("#user-input")
            text = text_area.text.strip()
            if not text:
                return

            # 清空输入框 + 记录历史（f3 回溯 / 上下键翻找）
            text_area.clear()
            if not self._input_history or self._input_history[-1] != text:
                self._input_history.append(text)
                if len(self._input_history) > 200:
                    self._input_history = self._input_history[-200:]
            self._hist_idx = None

            if text.startswith('!'):
                # iflow 同款：!命令 直接跑 shell
                self._exit_home()
                self._run_shell(text[1:].strip())
                return

            if text.startswith('/'):
                # 命令输出都写在对话区：首页态下对话区是隐藏的，先切出去，
                # 否则用户敲完 /help、/model 之类看不到任何反馈。
                self._exit_home()
                self._handle_command(text)
                return

            self._user_msg(text)
            self._show_thinking()
            self.is_generating = True
            self._update_status(" 思考中...")
            self.run_worker(self._generate(text), exclusive=True)

        # ── 输入框高度自适应 ──

        @on(TextArea.Changed, "#user-input")
        def on_textarea_changed(self, event):
            """输入框内容变化：调高度 + 斜杠命令补全提示"""
            text_area = event.text_area
            # 高度交给 CSS 的 height:auto 处理（含下面的候选菜单），
            # 这里不再写死行数——写死会把展开的菜单裁到父容器外。
            self._update_slash_suggest(text_area.text)

        # ── 斜杠命令补全（opencode prompt.autocomplete 式）──

        def _slash_matches(self, text: str):
            """输入以 / 开头时返回匹配命令名列表（模糊，最多 8 个）"""
            q = text.strip().lstrip('/')
            if not text.startswith('/') or ' ' in text.strip():
                return []
            out = []
            for name in self._command_table():
                s = _fuzzy_score(q, name)
                if s > 0:
                    out.append((s, name))
            out.sort(key=lambda x: -x[0])
            return [n for _, n in out[:8]]

        def _update_slash_suggest(self, text: str):
            """输入以 / 或 @ 开头时打开内联候选菜单（iflow 同款）"""
            # 添加模型向导期间不弹补全菜单（输入的是参数）
            if getattr(self, "_wiz", None):
                try:
                    self.query_one("#slash-menu", expect_type=SlashMenu).close()
                except Exception:
                    pass
                return
            try:
                menu = self.query_one("#slash-menu", expect_type=SlashMenu)
            except Exception:
                return

            # ── 斜杠命令：只在首行、且尚未输入参数时触发（打空格即关闭，同 iflow）──
            if text.startswith('/') and ' ' not in text and '\n' not in text:
                items = self._slash_items(text.lstrip('/'))
                if items:
                    menu.open(items, kind="slash", query=text.lstrip('/'))
                    return
                menu.close()
                return

            # ── @文件：取光标前最后一个 @ 开头的片段 ──
            frag = self._at_fragment(text)
            if frag is not None:
                items = self._file_items(frag)
                if items:
                    menu.open(items, kind="at", query=frag)
                    return
            menu.close()

        def _at_fragment(self, text: str):
            """返回正在补全的 @片段（不含 @）；不在补全状态返回 None"""
            if '@' not in text:
                return None
            head = text.rsplit('@', 1)[1]
            if ' ' in head or '\n' in head:
                return None
            return head

        def _slash_items(self, query: str):
            """斜杠命令候选：(名称, 说明)，按模糊分排序

            说明取「用途说明 + 用法」两段拼起来——
            只给用途的话用户不知道参数怎么写。
            """
            scored = []
            for name in self._command_table():
                doc = self._cmd_docs.get(name, "") or "命令"
                usage = self._cmd_usage.get(name, "")
                if usage:
                    doc = f"{doc}   {usage}"
                s = _fuzzy_score(query, name)
                if s > 0:
                    scored.append((s, (name, doc)))
            scored.sort(key=lambda x: -x[0])
            return [it for _, it in scored[:40]]

        def _file_items(self, frag: str):
            """@文件候选：(文件名, 相对路径)。全目录扫描预算内按文件名/路径匹配度排序，不再前 60 名截断。"""
            try:
                import os as _os
                root = self.bridge.cwd() or _os.getcwd()
            except Exception:
                return []
            skip = {'.git', 'node_modules', '__pycache__', '.venv', 'venv',
                    'dist', 'build', '.tui_snapshots', '.idea', '.pytest_cache'}
            scored = []
            f = (frag or "").strip().replace('\\', '/').lower()
            scanned = 0
            try:
                for dirpath, dirnames, filenames in _os.walk(root):
                    dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith('.'))
                    for fn in sorted(filenames):
                        if fn.startswith('.'):
                            continue
                        scanned += 1
                        rel = _os.path.relpath(_os.path.join(dirpath, fn), root).replace('\\', '/')
                        if f:
                            s_fn = _fuzzy_score(f, fn.lower())
                            s_rel = _fuzzy_score(f, rel.lower())
                            if s_fn <= 0 and s_rel <= 0:
                                continue
                            # 文件名直接子串命中优先于纯路径命中
                            bonus = 500 if f in fn.lower() else 0
                            score = max(s_fn + 200, s_rel) + bonus
                        else:
                            score = 0
                        scored.append((score, len(rel), (fn, rel)))
                        if scanned >= 15000:
                            break
                    if scanned >= 15000:
                        break
            except Exception:
                return []
            scored.sort(key=lambda x: (-x[0], x[1], x[2][1]))
            return [it for _, _, it in scored[:40]]

        def action_complete_slash(self):
            """Tab：接受菜单当前选中项（无菜单时退回旧的前缀补全）"""
            menu = self._slash_menu()
            if menu is not None and menu.is_open():
                self.action_slash_accept()
                return
            ta = self._user_input()
            text = ta.text
            matches = self._slash_matches(text)
            if not matches:
                return
            if len(matches) == 1:
                ta.text = f"/{matches[0]} "
            else:
                prefix = os.path.commonprefix(matches)
                if prefix and len(prefix) > len(text.strip().lstrip('/')):
                    ta.text = f"/{prefix}"

        # ── 内联菜单交互（iflow：↑↓ 选择，回车/Tab 确认，Esc 关闭）──

        def _slash_menu(self):
            try:
                return self.query_one("#slash-menu", expect_type=SlashMenu)
            except Exception:
                return None

        def _slash_menu_handle_key(self, event) -> bool:
            """菜单打开时优先吃键（↑↓ 选择 / 回车&Tab 确认 / Esc 关闭）。

            必须放在所有输入框按键逻辑最前面：VimSendTextArea 会整体覆盖
            SendTextArea 的按键处理，Esc 在那里会被 vim 模式先吃掉。
            """
            menu = self._slash_menu()
            if menu is None or not menu.is_open():
                return False
            key = event.key
            try:
                if key in ("up", "down"):
                    event.prevent_default()
                    event.stop()
                    self.action_slash_move(-1 if key == "up" else 1)
                    return True
                if key in ("enter", "\r", "\n"):
                    # 回车 = 选中并立刻执行（否则"敲完命令没反应"）
                    event.prevent_default()
                    event.stop()
                    self.action_slash_accept(execute=True)
                    return True
                if key == "tab":
                    # Tab = 只补全，不执行
                    event.prevent_default()
                    event.stop()
                    self.action_slash_accept(execute=False)
                    return True
                if key == "escape":
                    event.prevent_default()
                    event.stop()
                    self.action_slash_close()
                    return True
            except Exception:
                return False
            return False

        def action_slash_move(self, delta: int):
            menu = self._slash_menu()
            if menu is not None and menu.is_open():
                menu.move(delta)

        def action_slash_close(self):
            menu = self._slash_menu()
            if menu is not None and menu.is_open():
                menu.close()

        def action_slash_accept(self, execute=False):
            """接受当前候选。

            命令 → 覆写为 /name；execute=True（回车）时顺手执行，
            execute=False（Tab）只补全留给你继续填参数。
            文件 → 把 @片段替换为完整路径，永远不自动发送。
            """
            menu = self._slash_menu()
            if menu is None or not menu.is_open():
                return False
            item = menu.current()
            if item is None:
                menu.close()
                return False
            name, extra = item
            ta = self._user_input()
            # 同一次 Enter 可能还会触发一次发送：短暂上闸，避免刚补全就被发出去
            self._just_accepted = True
            try:
                self.set_timer(0.3, lambda: setattr(self, "_just_accepted", False))
            except Exception:
                self._just_accepted = False
            if menu.kind() == "slash":
                ta.text = f"/{name} "
                menu.close()
                if execute:
                    ta.clear()
                    self._run_slash_now(f"/{name}")
                else:
                    try:
                        ta.move_cursor(ta.document.end)
                    except Exception:
                        pass
                return True
            text = ta.text
            head, _, _ = text.rpartition('@')
            ta.text = f"{head}@{extra} "
            menu.close()
            try:
                ta.move_cursor(ta.document.end)
            except Exception:
                pass
            return True

        def _run_slash_now(self, cmd):
            """直接执行一条命令（菜单回车的执行路径，绕开再次进菜单）"""
            if getattr(self, "_wiz", None):
                return
            self._exit_home()
            try:
                self._handle_command(cmd)
            except Exception as e:
                self._error(f"命令执行失败: {e}")

        # ── 命令面板 / 模型切换 / 历史 / 工具折叠（opencode 体验三件套）──

        # 命令说明：斜杠菜单与命令面板共用。
        # 写法：「做什么」+「怎么用」，参数用法写全，别只写两个字。
        _cmd_docs = {
            # ── 常用 ──
            'help': '帮助：列出全部命令、快捷键、Vim 键位与斜杠用法',
            'keys': '快捷键速查：弹出可视化快捷键教程（等同 F9 / Ctrl+G）',
            'clear': '清空当前对话区（保留会话记录，随时可恢复）',
            'cls': '清空当前对话区（同 /clear）',
            'model': '模型管理：无参选模型 · add 新增 · rm 删除 · test 测速',
            'engine': '模型管理（同 /model）',
            'think': '思考挡位：查看当前 · /think high 切挡位 · 自定义标签',
            'plan': '进入 PLAN 模式：只规划不执行，批准后用 /build 落地',
            'build': '批准 PLAN 并开始执行（需先有已批准的计划）',
            'persistent': '持续模式开关（Codex Persistent 同款）：未验证完成自动续跑，超预算硬停',
            'goal': '设定持续目标并立即开工：到完成验证或预算上限才停',
            'chat': '工作区：列出 / 切换 / 新建（切换后文件树与会话跟随）',
            'sessions': '列出全部历史会话（可 /resume <ID> 恢复某一条）',
            'session': '会话操作：/session list 列出 · /session rm <ID> 删除',
            'resume': '恢复指定会话：/resume <会话名或ID>',
            'diff': 'AI 改文件后的对比方式：popup 弹窗 · inline 内联 · off 关闭',
            'palette': '打开命令面板（等同 Ctrl+P，模糊搜索命令/工具/引擎/会话）',
            'gui': '桌面 computer use：status 状态 · look 截图 · click 点坐标',
            'vim': 'Vim 键位开关：无参选面板 · /vim on · /vim off',
            'sound': '提示音开关：无参选面板 · /sound on · /sound off',
            'copy': '把最近一条 AI 回复复制到剪贴板',
            'export': '导出对话：/export file 存文件 · /export clipboard 复制',
            'init': '生成 LIX.md（项目说明，供后续会话快速了解项目）',
            'memory': '记忆：show 查看 · add <文本> 新增 · list 列出',
            'stats': '会话用量统计：/stats model 看模型 · /stats tools 看工具',
            'mcp': '列出 MCP 服务器与桥接进来的工具',
            'skills': '列出已加载的技能（来自技能目录的产物）',
            'agents': '列出已加载的子代理',
            'tools': '列出当前可用的工具插件',
            'engines': '列出已配置的模型引擎',
            'status': '系统状态：版本、路径、配置、运行信息',
            'about': '关于：版本与能力一览',
            'log': '打印日志文件位置',
            'snapshot': '把当前 TUI 界面导出为 SVG 截图',
            'screenshot': '把当前 TUI 界面导出为 SVG 截图（同 /snapshot）',
            'cli': '切到命令行模式（退出 TUI，保留上下文）',
            'tui': '已在 TUI 模式中（此命令无实际动作）',
            'manual': '已随引擎架构移除，一切模型皆 OpenAI 兼容协议',
            # ── 退出 ──
            'quit': '退出 Lix（会话已自动保存，下次 /resume 可继续）',
            'q': '退出 Lix（会话已自动保存，下次 /resume 可继续）',
            'exit': '退出 Lix（会话已自动保存，下次 /resume 可继续）',
        }

        # 命令的补充用法（出现在面板详情行，说明「参数怎么写」）
        _cmd_usage = {
            'model': '用法：/model  |  /model add  |  /model rm  |  /model test',
            'think': '用法：/think  |  /think high  |  /think 死磕=max',
            'persistent': '用法：/persistent（弹窗选预算） | /persistent 2h | /persistent off | /persistent status',
            'goal': '用法：/goal [30m|2h|token=50w] <目标与验收条件>  |  /goal clear',
            'diff': '用法：/diff  |  /diff popup  |  /diff inline  |  /diff off',
            'resume': '用法：/resume <会话名或ID>',
            'export': '用法：/export file  |  /export clipboard',
            'memory': '用法：/memory  |  /memory add <文本>  |  /memory list',
            'stats': '用法：/stats  |  /stats model  |  /stats tools',
            'gui': '用法：/gui status  |  /gui look  |  /gui click <x> <y>',
            'vim': '用法：/vim  |  /vim on  |  /vim off',
            'sound': '用法：/sound  |  /sound on  |  /sound off',
            'session': '用法：/session list  |  /session rm <ID>',
            'chat': '用法：/chat  |  /chat list  |  /chat new <名称>',
        }

        def _palette_items(self):
            """汇总面板条目：命令 + 工具 + 引擎 + 会话

            条目结构：(标签, 说明, 类别, 载荷, 详情)
            第 5 位「详情」显示在面板底部——命令类放具体用法，模型类放规格。
            """
            items = []
            for name, fn in self._command_table().items():
                doc = self._cmd_docs.get(name, "")
                usage = self._cmd_usage.get(name, "")
                items.append((f"/{name}", doc or "命令", "cmd", name, usage))
            for t in self.bridge.tools():
                items.append((t.get('name', '?'), (t.get('description', '') or '')[:42],
                              "tool", t.get('name', ''), "在对话中直接说出需求，AI 会自动调用"))
            cur = self.bridge.current_engine()
            for name in self.bridge.engines():
                mark = "（当前）" if name == cur else ""
                items.append((name, f"切换引擎{mark}", "engine", name,
                              "当前模型" if name == cur else "回车切换到此引擎"))
            for s in self.bridge.sessions()[:10]:
                title = (s.title or s.id)[:36]
                items.append((title, f"恢复会话 {s.id} · {self._format_rel_time(s.updated_at)}",
                              "session", s.id, f"会话 ID：{s.id}"))
            return items

        def action_command_palette(self):
            """ctrl+p：模糊命令面板（命令/工具/引擎/会话）——同屏覆盖层"""
            pal = self.query_one(CommandPalette)
            if pal.is_open():
                pal.close(None)
                return

            def _on_pick(pick):
                if not pick:
                    return
                try:
                    # _palette_items 产出 5 元组（含详情），取前 4 位兼容旧 4 元组调用
                    label, desc, kind, payload = pick[:4]
                    if kind == "cmd":
                        self._handle_command(f"/{payload}")
                    elif kind == "engine":
                        self._switch_model(payload)
                    elif kind == "session":
                        self._tui_resume(str(payload))
                    elif kind == "tool":
                        self._system(f"  工具 {payload}: 在对话中直接说出需求，AI 会自动调用")
                    elif kind == "diff":
                        self._apply_diff_mode(str(payload))
                except Exception as e:
                    # 面板回调绝不让异常破坏界面（否则整个 UI 卡死）
                    try:
                        self._error(f"执行失败: {e}")
                    except Exception:
                        pass

            pal.open(self._palette_items(), _on_pick)

        # ── Diff 显示方式（AI 改文件后的对比，与 CLI 共用同一份配置）──

        DIFF_CHOICES = (
            ("弹窗显示", "修改前后各开一个终端窗口并排看（需要可用的终端）"),
            ("主终端内显示", "直接把 +/− 差异画在对话区（SSH 也正常，推荐）"),
            ("关闭", "AI 改完文件不弹对比"),
        )

        def _diff_mode(self):
            """当前 diff 显示方式：popup / inline / off；未配置返回 None"""
            try:
                from .config import get_system_config
                v = get_system_config('diff_display', None)
                if v in ('popup', 'inline', 'off'):
                    return v
                b = get_system_config('diff_popup_mode', None)
                if b is None:
                    return None
                return 'popup' if b else 'inline'
            except Exception:
                return None

        def _diff_label(self, mode):
            return {'popup': '弹窗显示', 'inline': '主终端内显示', 'off': '关闭'}.get(mode, '未配置')

        def _apply_diff_mode(self, mode):
            """写入配置并同步到 code_editor 插件（CLI 与 TUI 共用）"""
            mode = (mode or '').lower()
            if mode not in ('popup', 'inline', 'off'):
                return
            plugin = None
            try:
                plugin = self.cli._get_code_editor_plugin()
            except Exception:
                plugin = None
            if plugin is not None:
                try:
                    plugin.diff_popup_mode = (mode == 'popup')
                    plugin.diff_popup_enabled = (mode != 'off')
                except Exception:
                    pass
            try:
                from .config import set_system_config
                set_system_config('diff_popup_mode', mode == 'popup')
                set_system_config('diff_display', mode)
            except Exception as e:
                self._error(f"保存配置失败: {e}")
            tip = "" if mode != 'popup' else "  （弹窗不可用时请改用「主终端内显示」）"
            self._system(f"Diff 显示方式: {self._diff_label(mode)}{tip}")
            # 首页态下对话区是隐藏的，把结果临时顶到提示行上，保证立即可见
            if getattr(self, "_home_active", False):
                self._home_tip_override = f"Diff 显示方式已设为：{self._diff_label(mode)}"
                try:
                    self._render_home()
                except Exception:
                    pass

        def _open_diff_picker(self, first_run=False):
            """用命令面板做选择器，避免 ModalScreen 的剪枝死锁"""
            pal = self.query_one(CommandPalette)
            cur = self._diff_mode()
            modes = ('popup', 'inline', 'off')
            items = []
            for (label, desc), mode in zip(self.DIFF_CHOICES, modes):
                mark = "（当前）" if mode == cur else ""
                items.append((label, desc + mark, "diff", mode))

            def _on_pick(pick):
                if not pick:
                    return
                try:
                    self._apply_diff_mode(str(pick[3]))
                except Exception as e:
                    self._error(f"设置失败: {e}")

            if first_run:
                title = "Diff 显示方式 · 首次配置"
                hint = "选择后按 Enter 保存，之后随时可用 /diff 修改"
            else:
                title = "Diff 显示方式"
                hint = "↑↓ 选择   Enter 保存   Esc 取消"
            pal.open(items, _on_pick, title=title, hint=hint,
                     placeholder="输入关键字过滤…")

        def _maybe_diff_setup(self):
            """首次运行：交互式完成 diff 显示方式的快捷配置"""
            try:
                if self.query_one("#form-overlay", expect_type=FormOverlay).is_open():
                    return
            except Exception:
                pass
            if self._diff_mode() is not None:
                return
            if not self._code_editor_available():
                return
            self._open_diff_picker(first_run=True)

        def _code_editor_available(self):
            try:
                return self.cli._get_code_editor_plugin() is not None
            except Exception:
                return False

        def _tui_diff(self, args):
            """/diff [popup|inline|off]：查看或修改 diff 显示方式"""
            args = (args or "").strip().lower()
            if not self._code_editor_available():
                self._error("code_editor 插件未加载，无法设置 diff 显示方式")
                return
            if not args:
                cur = self._diff_mode()
                self._system(f"当前 Diff 显示: {self._diff_label(cur)}")
                self._open_diff_picker()
                return
            mapping = {
                'popup': 'popup', '1': 'popup', '弹窗': 'popup',
                'inline': 'inline', '2': 'inline', '内联': 'inline', '主终端': 'inline',
                'off': 'off', '0': 'off', '关': 'off', '关闭': 'off',
            }
            mode = mapping.get(args)
            if mode is None:
                self._error("用法: /diff [popup|inline|off]")
                return
            self._apply_diff_mode(mode)

        # ── 设置类命令：敲命令直接进 TUI 选择器（复用命令面板浮层）──

        def _open_picker(self, title, items, cb, select=None, keys=None, hint=None):
            """统一的选择器入口；Esc 取消 = cb(None)，不会误改任何设置

            title: 面板标题（纯标题，不再往里塞操作说明）
            hint:  操作指引（显示在标题下方独立一行）
            select: 打开时预选第几条；keys: 面板内专属按键 → 回调。
            """
            pal = self.query_one(CommandPalette)
            if pal.is_open():
                pal.close(None)
            pal.open(items, cb, title=title, placeholder="输入关键字过滤…",
                     select=select, keys=keys, hint=hint)

        def _model_detail(self, m):
            """高亮项的规格行：只写配置里真有的字段，没有价格就别编"""
            from .model_registry import format_context_k
            bits = []
            try:
                bits.append("上下文 " + format_context_k(int(m.get("max_input") or 0)))
            except Exception:
                pass
            bits.append(str(m.get("protocol") or "openai_chat"))
            caps = "".join(label for key, label in
                           (("image_input", "图"), ("video_input", "视"), ("audio_input", "音"))
                           if m.get(key))
            if caps:
                bits.append(caps)
            if m.get("thinking"):
                levels = [lv for lv in (m.get("thinking_levels") or []) if lv]
                bits.append("思考 " + ("/".join(levels) if levels else "开"))
            if not m.get("api_key"):
                bits.append("无密钥")
            return "  " + " · ".join(bits)

        def _open_model_picker(self):
            from .model_registry import recent_order
            models, current = self._model_registry()
            models = recent_order(models)
            items = []
            current_index = 0
            for idx, m in enumerate(models):
                if m.get("name") == current:
                    current_index = idx
                mark = "● " if m.get("name") == current else "  "
                items.append((f"{mark}{m.get('name')}",
                              f"{m.get('model')} @ {m.get('base_url')}  {self._caps_text(m)}",
                              "model", m.get("name"), self._model_detail(m)))
            items.append(("＋ 添加模型…", "填写参数 → 测试连接 → 确认 → 保存", "model_add", ""))

            def _cb(pick):
                if not pick:
                    return
                kind, payload = pick[2], pick[3]
                if kind == "model":
                    self._switch_model(str(payload))
                elif kind == "model_add":
                    self.action_model_add()

            self._open_picker(
                "模型管理",
                items, _cb, select=current_index,
                hint="↑↓ 选择   Enter 切换   Ctrl+T 测试   Ctrl+X 删除   Esc 取消",
                keys={
                    "ctrl+t": lambda _cur: self._test_model(""),
                    "ctrl+x": lambda _cur: self._open_model_remove_picker(),
                })

        def _open_model_remove_picker(self):
            models, _ = self._model_registry()
            if not models:
                self._system("还没有配置模型")
                return
            items = [(m.get("name"), f"{m.get('model')} @ {m.get('base_url')}", "rm", m.get("name"))
                     for m in models]

            def _cb(pick):
                if pick:
                    self._remove_model(str(pick[3]))

            self._open_picker("删除模型", items, _cb,
                           hint="↑↓ 选择   Enter 删除   Esc 取消")

        def _open_vim_picker(self):
            on = bool(getattr(self._user_input(), "vim_enabled", True))
            items = [
                ("开", "Esc 在 NORMAL / INSERT 间切换" + ("（当前）" if on else ""), "vim", True),
                ("关", "普通输入框" + ("" if on else "（当前）"), "vim", False),
            ]

            def _cb(pick):
                if pick:
                    self._set_vim(bool(pick[3]))

            self._open_picker("Vim 键位", items, _cb,
                           hint="↑↓ 选择   Enter 保存   Esc 取消")

        def _set_vim(self, on):
            ta = self._user_input()
            ta.vim_enabled = bool(on)
            self._system("Vim 键位: 开（Esc 在 NORMAL/INSERT 间切换）" if on
                         else "Vim 键位: 关（普通输入）")
            self._update_vim_mode_display()

        def _open_sound_picker(self):
            try:
                from .notify_sound import is_enabled
                on = bool(is_enabled())
            except Exception:
                on = False
            items = [
                ("开", "完成 / 待确认 / 开工 三种提示音" + ("（当前）" if on else ""), "snd", True),
                ("关", "静音" + ("" if on else "（当前）"), "snd", False),
            ]

            def _cb(pick):
                if pick:
                    self._set_sound(bool(pick[3]))

            self._open_picker("提示音", items, _cb,
                           hint="↑↓ 选择   Enter 保存   Esc 取消")

        def _set_sound(self, on):
            try:
                from .notify_sound import set_enabled, play
                set_enabled(bool(on))
                self._system(f"提示音: {'开' if on else '关'}"
                             + ("（完成=成就音/待确认=气泡音/开工=发现音）" if on else ""))
                if on:
                    play("done")
            except Exception as e:
                self._error(f"提示音设置失败: {e}")

        def _open_mode_picker(self):
            cur = self._mode_name()
            labels = {"smart": self.MODE_SMART, "yolo": self.MODE_YOLO, "plan": self.MODE_PLAN}
            descs = {
                "smart": "按 AI 风险分析决定是否放行工具",
                "yolo": "所有工具直接执行，不再询问",
                "plan": "只读调研，写操作等 /build 批准",
            }
            items = []
            for key in ("smart", "yolo", "plan"):
                mark = "（当前）" if labels[key] == cur else ""
                items.append((labels[key], descs[key] + mark, "mode", key))

            def _cb(pick):
                if pick:
                    self._set_mode(labels[pick[3]])
                    self._system(f"模式: {self._mode_name()}")

            self._open_picker("运行模式", items, _cb,
                           hint="↑↓ 选择   Enter 切换   Esc 取消")

        # ── 思考挡位（运行时切换当前模型的 reasoning_effort）──

        def _think_cmd(self, args):
            """/think [挡位] —— 查看或切换当前模型的思考挡位"""
            models, current = self._model_registry()
            entry = next((m for m in models if m.get("name") == current), None)
            if entry is None:
                self._error("还没有当前模型，先 /model add 添加")
                return
            if not entry.get("thinking"):
                self._error(f"当前模型 {current} 未标记为支持思考；"
                            f"重新 /model add 或改 config.json 的 thinking 字段")
                return
            levels = entry.get("thinking_levels") or []
            cur = entry.get("thinking_default") or (levels[0] if levels else "")
            arg = (args or "").strip().lower()
            if arg:
                # 自定义标签直接生效：没登记过就按 effort:<arg> 落一条
                self._set_thinking_level(current, arg)
                return
            if not levels:
                self._system(f"{current} 支持思考，但没声明挡位；用 /think <挡位名> 直接指定")
                return
            items = [(lv, "（当前）" if lv == cur else "", "think", lv) for lv in levels]

            def _cb(pick):
                if pick:
                    self._set_thinking_level(current, str(pick[3]))

            self._open_picker(f"{current} 的思考挡位",
                              items, _cb,
                              hint="↑↓ 选择   Enter 保存   Esc 取消")

        def action_cycle_thinking(self):
            """Ctrl+T 切思考：
               ① 模型声明了挡位 → 循环切挡位（写盘）
               ② 只声明支持思考、没给挡位 → 开关思考
               ③ 没勾选思考 → 静默忽略（状态栏也不显示思考段）"""
            models, current = self._model_registry()
            entry = next((m for m in models if m.get("name") == current), None)
            if entry is None or not entry.get("thinking"):
                return
            levels = entry.get("thinking_levels") or []
            if levels:
                cur = entry.get("thinking_default") or levels[0]
                try:
                    nxt = levels[(levels.index(cur) + 1) % len(levels)]
                except ValueError:
                    nxt = levels[0]
                self._set_thinking_level(current, nxt)
                self._update_footer()
                return
            eng = getattr(self.cli, "current_engine", None)
            if eng is not None:
                eng.thinking_on = not bool(getattr(eng, "thinking_on", True))
                self._ok(f"思考：{'开' if eng.thinking_on else '关'}")
            self._update_footer()

        def _thinking_footer_text(self):
            """状态栏里的思考段：只有启用时才有值"""
            models, current = self._model_registry()
            entry = next((m for m in models if m.get("name") == current), None)
            if entry is None or not entry.get("thinking"):
                return ""
            levels = entry.get("thinking_levels") or []
            if levels:
                lv = entry.get("thinking_default") or levels[0]
                return f" 思考:{lv}"
            eng = getattr(self.cli, "current_engine", None)
            if eng is not None and not bool(getattr(eng, "thinking_on", True)):
                return " 思考:关"
            return " 思考:开"

        def _set_thinking_level(self, name, level):
            """写回注册表并把新挡位同步到当前连接。

            level 三种写法：
                ``high``      → 用已登记的映射
                ``死磕=max``   → 现场登记自定义标签（等号右边是要下发的档位名）
                ``死磕``       → 未登记，拒绝。不能瞎发 ``effort:死磕``，服务端必 400。
            """
            try:
                from .model_registry import add_model, derive_thinking_map
                label, _, raw = str(level or "").partition("=")
                label, raw = label.strip(), raw.strip().lower()
                if not label:
                    self._error("挡位不能为空")
                    return
                models, _ = self._model_registry()
                entry = next((m for m in models if m.get("name") == name), None)
                if entry is None:
                    self._error(f"未找到模型 {name}")
                    return
                entry = dict(entry)
                tmap = derive_thinking_map(entry.get("thinking_levels") or [],
                                           entry.get("thinking_map") or {})
                if raw:
                    tmap[label] = "off" if raw in ("off", "关") else f"effort:{raw}"
                elif label == "off":
                    tmap["off"] = "off"        # 保留字，不需要登记映射
                spec = tmap.get(label) or ""
                if not spec:
                    self._error(f"挡位 {label} 没登记下发档位；用 /think {label}=high 这样指定")
                    return
                entry["thinking_default"] = label
                # 自定义标签也要能切
                lv = list(dict.fromkeys(list(entry.get("thinking_levels") or []) + [label]))
                entry["thinking_levels"] = lv
                entry["thinking_map"] = {k: tmap.get(k, "") for k in lv}
                add_model(entry)
                eng = getattr(self.cli, "current_engine", None)
                if eng is not None and getattr(eng, "name", None) == name:
                    eng.thinking_level = label
                    eng.thinking_levels = lv
                    eng.thinking_map = entry["thinking_map"]
                if spec.startswith("effort:"):
                    tail = f"（下发 {spec.split(':', 1)[1]}）"
                elif spec == "off":
                    tail = "（不下发，用服务端默认）"
                else:
                    tail = ""
                self._ok(f"{name} 的思考挡位 → {label}{tail}")
            except Exception as e:
                self._error(f"设置失败: {e}")

        def action_cycle_model(self):
            """f2：循环切换引擎（opencode model_cycle_recent）"""
            engines = self.bridge.engines()
            if not engines:
                self._error("无可用引擎")
                return
            cur = self.bridge.current_engine()
            try:
                idx = engines.index(cur)
            except ValueError:
                idx = -1
            nxt = engines[(idx + 1) % len(engines)]
            self._switch_model(nxt)

        def action_history_search(self):
            """f3：翻出最近一条历史输入到输入框（连按回溯更早）"""
            self.action_history_step(previous=True)

        def action_history_step(self, previous=True):
            """历史翻找：previous=True 往更早翻，False 往回（opencode up/down）"""
            if not self._input_history:
                self._system("暂无输入历史")
                return
            if self._hist_idx is None:
                if previous:
                    self._hist_idx = len(self._input_history) - 1
                else:
                    return
            else:
                delta = -1 if previous else 1
                self._hist_idx += delta
                if self._hist_idx >= len(self._input_history):
                    self._hist_idx = None
                    self._user_input().text = ""
                    return
                self._hist_idx = max(0, self._hist_idx)
            ta = self._user_input()
            ta.text = self._input_history[self._hist_idx]
            ta.focus()
            self._update_vim_mode_display()

        def action_toggle_tool_fold(self):
            """f4：工具调用折叠/展开"""
            self._tool_folded = not self._tool_folded
            self._system("工具调用显示: " + ("折叠" if self._tool_folded else "展开"))
            self._update_sidebar()

        def _command_table(self):
            """命令名 -> handler(args)（供面板与 _handle_command 共用；统一收一个可选 args）"""
            return {
                'help': lambda a="": self._show_help(),
                'keys': lambda a="": self.action_show_keys(),
                'quit': lambda a="": self.exit(),
                'q': lambda a="": self.exit(),
                'exit': lambda a="": self.exit(),
                'cli': lambda a="": self._switch_cli(),
                'clear': lambda a="": self.action_clear(),
                'cls': lambda a="": self.action_clear(),
                'model': lambda a="": self._model_cmd(a),
                'engine': lambda a="": self._model_cmd(a),
                'about': lambda a="": self._about_cmd(),
                'stats': lambda a="": self._stats_cmd(a),
                'agents': lambda a="": self._agents_cmd(a),
                'mcp': lambda a="": self._mcp_cmd(a),
                'skills': lambda a="": self._skills_cmd(a),
                'memory': lambda a="": self._memory_cmd(a),
                'log': lambda a="": self._log_cmd(),
                'copy': lambda a="": self._copy_cmd(a),
                'export': lambda a="": self._export_cmd(a),
                'init': lambda a="": self._init_cmd(),
                'status': lambda a="": self._show_status(),
                'tools': lambda a="": self._show_tools(),
                'engines': lambda a="": self._show_engines(),
                'tui': lambda a="": self._system("已在 TUI 模式中"),
                'manual': lambda a="": self._handle_manual(a),
                'plan': lambda a="": self._tui_plan(a),
                'build': lambda a="": self._tui_build(),
                'persistent': lambda a="": self._tui_persistent(a),
                'goal': lambda a="": self._tui_goal(a),
                'chat': lambda a="": self._tui_chat(a),
                'sessions': lambda a="": self._tui_sessions(),
                'session': lambda a="": self._tui_session(a),
                'resume': lambda a="": self._tui_resume(a),
                'snapshot': lambda a="": self._save_screenshot(),
                'screenshot': lambda a="": self._save_screenshot(),
                'vim': lambda a="": self._toggle_vim(a),
                'diff': lambda a="": self._tui_diff(a),
                'think': lambda a="": self._think_cmd(a),
                'sound': lambda a="": self._toggle_sound(a),
                'palette': lambda a="": self.action_command_palette(),
                'gui': lambda a="": self._tui_gui(a),
                'remote': lambda a="": self._forward_to_cli(f"/remote {a}".rstrip()),
            }

        def _tui_persistent(self, args: str):
            """/persistent [off|status|预算]：TUI 下用命令面板弹预算选择卡，避免 ModalScreen 剪枝问题。"""
            args = (args or "").strip()
            if args:
                # 显式参数（off/status/30m/1h 等）不弹窗直接生效；off 在生成中也可立即关掉后续续跑
                try:
                    self.cli.handle_persistent_slash(args)
                except Exception as e:
                    self._error(f"持续模式设置失败: {e}")
                self.call_after_refresh(self._update_sidebar)
                self.call_after_refresh(self._update_header)
                return
            self._open_persistent_budget_picker(goal_text="")

        def _open_persistent_budget_picker(self, goal_text=""):
            """打开预算选择面板；goal_text 非空时选完预算立即作为 /goal 任务开工。"""
            pal = self.query_one(CommandPalette)
            active = False
            try:
                active = bool(self.cli._get_persistent().is_running())
            except Exception:
                pass
            presets = [
                ("30 分钟", "适合明确的小任务：改完跑测试，通过即停", "30m"),
                ("1 小时", "适合单模块修复 / 中小型改造", "1h"),
                ("2 小时（推荐默认）", "与非交互 headless 默认预算一致", "2h"),
                ("4 小时", "适合多阶段迁移 / 大型重构", "4h"),
                ("8 小时", "适合超长链路任务，token 消耗可能较大", "8h"),
            ]
            items = []
            if active and not goal_text:
                items.append(("关闭持续模式", "立即停止自动续跑（之后回到普通对话）", "persistent", "off"))
            for label, desc, spec in presets:
                items.append((label, desc, "persistent", spec))

            def _on_pick(pick):
                if not pick:
                    return
                spec = str(pick[3])
                try:
                    if goal_text:
                        self._user_msg(goal_text)
                        self._forward_to_cli(f"/goal {spec} {goal_text}")
                    else:
                        self.cli.handle_persistent_slash(spec)
                        self.call_after_refresh(self._update_sidebar)
                        self.call_after_refresh(self._update_header)
                except Exception as e:
                    self._error(f"持续模式启动失败: {e}")

            title = "持续目标 · 选择本次预算" if goal_text else ("持续模式已开启 · 重选预算或关闭" if active else "开启持续模式 · 选择本次预算")
            pal.open(items, _on_pick, title=title,
                     hint="↑↓ 选择   Enter 确认   Esc 取消   （自定义预算可直接输 /persistent 45m 或 /goal 45m <目标>）",
                     placeholder="选择时长，或搜索 30 / 2h …")

        def _tui_goal(self, args: str):
            """/goal [预算] <目标>：设定持续目标并立即推进到验证完成或预算耗尽。"""
            args = (args or "").strip()
            if not args or args.lower() in ("clear", "off", "stop", "done", "complete", "取消", "清除"):
                self._forward_to_cli(f"/goal {args}".rstrip())
                return
            if args.lower() == "status":
                self._system(self.cli._get_persistent().summary_text())
                return
            if self.is_generating:
                self._error("当前正在生成中，请先按 Esc 取消或等本轮结束再启动新目标")
                return
            try:
                from .persistent_mode import parse_budget_spec
                b, tok, goal_text = parse_budget_spec(args)
            except Exception:
                b, tok, goal_text = None, 0, args
            if b is not None:
                goal_text = goal_text or args
                self._user_msg(goal_text)
                self._forward_to_cli(f"/goal {args}")
            else:
                self._open_persistent_budget_picker(goal_text=args)

        def _tui_gui(self, args: str):
            """/gui —— TUI 下的桌面 computer use（UIA/像素/系统级，仅 Windows）。"""
            try:
                from .gui_ctrl import desktop
            except Exception as e:
                self._error(f"桌面控制模块不可用: {e}")
                return

            args = (args or "").strip()
            if not args or args in ("help", "h", "?"):
                self._gui_tui_help()
                return

            sub = args.split()[0].lower()
            rest = args[len(sub):].strip()

            if sub == "status":
                st = desktop.gui_status()
                self._system(f"桌面控制: {st['screen'][0]}x{st['screen'][1]} | "
                             f"显示器 {st['monitors']} | "
                             f"{'UIA 可用' if st['uia_available'] else 'UIA 不可用，降级窗口树'}")

            elif sub == "windows":
                ws = desktop.windows_list()
                self._system(f"窗口列表（{len(ws)}）")
                for w in ws[:30]:
                    self._system(f"  [{w['hwnd']}] {w['title'][:36]} ({w['class']})")
                if len(ws) > 30:
                    self._system(f"  … 其余 {len(ws) - 30} 个已省略")

            elif sub == "look":
                import os, time
                img = desktop.look()
                d = os.path.join(os.path.expanduser("~"), ".lix", "gui-shots")
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, f"gui_look_{int(time.time())}.png")
                img.save(path)
                self._ok(f"截图已保存: {path}")

            elif sub == "click":
                parts = rest.split()
                if len(parts) < 2:
                    self._error("用法: /gui click <x> <y>")
                    return
                try:
                    x, y = int(parts[0]), int(parts[1])
                except ValueError:
                    self._error("坐标需为整数")
                    return
                pos = desktop.click_at(x, y)
                self._ok(f"点击完成，光标位置: {pos}")

            elif sub == "type":
                if not rest:
                    self._error("用法: /gui type <文本>")
                    return
                n = desktop.type_text(rest)
                self._ok(f"已输入 {n} 字")

            elif sub == "press":
                if not rest:
                    self._error("用法: /gui press <键>")
                    return
                desktop.press(rest)
                self._ok(f"已按下: {rest}")

            elif sub == "hotkey":
                if not rest:
                    self._error("用法: /gui hotkey <组合键>")
                    return
                desktop.hotkey(rest)
                self._ok(f"已发送组合键: {rest}")

            elif sub == "scroll":
                if not rest:
                    self._error("用法: /gui scroll <格数>")
                    return
                try:
                    desktop.scroll(int(rest))
                    self._ok(f"已滚动 {rest} 格")
                except ValueError:
                    self._error("格数需为整数")

            elif sub == "find":
                if not rest:
                    self._error("用法: /gui find <文本>")
                    return
                pt = desktop.click_text(rest)
                if pt:
                    self._ok(f"找到并点击: {pt}")
                else:
                    self._error(f"未找到: {rest}")

            elif sub == "findimg":
                if not rest:
                    self._error("用法: /gui findimg <模板路径>")
                    return
                pt = desktop.click_image(rest)
                if pt:
                    self._ok(f"找到并点击: {pt}")
                else:
                    self._error(f"未找到图片: {rest}")

            elif sub == "activate":
                if not rest:
                    self._error("用法: /gui activate <窗口标题>")
                    return
                r = desktop.activate(rest)
                if r:
                    self._ok(f"已激活窗口: {r['hwnd']}")
                else:
                    self._error(f"未找到窗口: {rest}")

            else:
                self._error(f"未知子命令: {sub}")
                self._gui_tui_help()

        def _gui_tui_help(self):
            self._system("/gui 桌面 computer use 命令")
            for line in (
                "  status            环境与能力状态",
                "  windows           列出可见窗口",
                "  look              截图并保存到 ~/.lix/gui-shots",
                "  click <x> <y>     点击坐标",
                "  type <文本>       输入文本",
                "  press <键>        按下一个键",
                "  hotkey <组合键>   组合键（如 ctrl+c）",
                "  scroll <格数>     滚动滚轮",
                "  find <文本>       找文本并点击",
                "  findimg <模板>   找图并点击",
                "  activate <标题>   激活窗口",
            ):
                self._system(line)

        # ── 命令处理 ──

        def _handle_command(self, cmd):
            parts = cmd[1:].split(maxsplit=1)
            name = parts[0].lower()
            args = parts[1] if len(parts) > 1 else ""

            # C2 兼容：保留旧斜杠命令入口，控制面命令触发交互面板
            hub = getattr(self, "control_hub", None)
            if hub is not None:
                raw_theme_arg = args.strip()
                if name == "theme" and raw_theme_arg.lower() not in ("", "list", "import", "gui"):
                    target = raw_theme_arg
                    ok = self._apply_user_theme(target, persist=True)
                    if ok:
                        self._system(f"主题已切换：{self._current_theme_display_name()}")
                    else:
                        self._error(f"未找到主题：{target}（已回落 obsidian）")
                    return
                panel = hub.COMMAND_TO_PANEL.get(name)
                if panel and _is_interactive_trigger(name, args):
                    self.open_control(panel)
                    return

            handler = self._command_table().get(name)
            if handler:
                handler(args)
                return
            if name in self.cli.liugin_commands:
                try:
                    result = self.cli.liugin_commands[name](args)
                    if result:
                        self._system(result[:500])
                    else:
                        # 无返回值的插件命令也要给个回执，避免"敲完没反应"
                        self._system(f"已执行插件命令: /{name} {args}".rstrip())
                except Exception as e:
                    self._error(f"插件命令失败: {e}")
                return
            # 未知命令转发给 cli 完整路由（/agent /providers /chat 等）
            self._forward_to_cli(cmd)

        # ── 分节卡片：仿 iflow 的帮助版式（标题 + 圆角框 + 每行 `名称 - 说明`）──

        def _card(self, title, rows, key_style=None, sep=" - "):
            """rows = [(名称, 说明), ...]；返回一个带边框的 rich Panel。

            sep 用 " - " 是 iflow 的列表写法（/help、/tools）；
            key–value 表（/about、/status）用空格分隔，跟 iflow 一致。"""
            from rich.panel import Panel
            from rich.table import Table
            key_style = key_style or self._c("ACCENT")

            grid = Table.grid(padding=(0, 0))
            grid.add_column(style=key_style, no_wrap=True)
            grid.add_column(style=self._c("BORDER"), no_wrap=True)
            grid.add_column(style=self._c("TEXT"), no_wrap=True)
            for name, desc in rows:
                grid.add_row("  " + name, (sep if desc else ""), desc)

            return Panel(
                grid,
                title=f" {title} ",
                title_align="left",
                border_style=self._c("BORDER"),
                padding=(0, 1),
                expand=True,
            )

        def _card_body(self, role, title, rows):
            """iflow 的写法：像聊天消息一样挂在对话区"""
            self._add_renderable(self._card(title, rows))

        def _show_help(self):
            """帮助：分节卡片（命令 / 快捷键 / Vim / 斜杠与 @），不再堆成一坨"""
            command_rows = [
                ("/help", "帮助（分节卡片）"),
                ("/keys", "快捷键速查浮层（同 F9 / Ctrl+G）"),
                ("/setup", "4 步首启向导（模型 / 主题配置）"),
                ("/theme", "主题与自定义样式面板（/theme <名称> 切换）"),
                ("/model", "模型：切换 / 添加 / 测连 / 删除"),
                ("/team", "Team Agent 多模型协作面板"),
                ("/link", "多端互联 Lix Link 面板"),
                ("/budget", "四级预算与状态面板"),
                ("/plugin", "插件与工具面板"),
                ("/toasts", "通知中心（同 F8）"),
                ("/think", "思考挡位：查看 / 切换 / 自定义标签"),
                ("/plan", "模式：智能 / YOLO / 计划"),
                ("/build", "批准 PLAN 并开始执行"),
                ("/persistent", "持续模式开关：选预算后持续推进，未完成不停"),
                ("/goal", "持续目标：/goal [2h] <目标> 开工，/goal clear 清除"),
                ("/diff", "Diff 显示方式"),
                ("/gui", "桌面 computer use：状态 / 截图 / 点击"),
                ("/remote", "手机端桥接：bridge <token> / start / status / stop"),
                ("/vim", "Vim 键位开关"),
                ("/sound", "提示音开关"),
                ("/palette", "命令面板（等同 Ctrl+P）"),
                ("/status", "系统状态"),
                ("/about", "关于：版本与能力一览"),
                ("/stats", "会话统计"),
                ("/tools", "可用工具"),
                ("/engines", "已配置的模型引擎"),
                ("/agents", "子代理"),
                ("/mcp", "MCP 服务器与工具"),
                ("/skills", "已加载技能"),
                ("/memory", "记忆：show / add / list"),
                ("/chat", "工作区：列出 / 切换 / 新建对话目录"),
                ("/sessions", "历史会话"),
                ("/session", "会话操作：列出 / 删除"),
                ("/resume", "恢复指定会话（/resume <ID>）"),
                ("/copy", "复制最近回复"),
                ("/export", "导出对话"),
                ("/init", "生成 LIX.md"),
                ("/log", "日志位置"),
                ("/snapshot", "导出当前界面"),
                ("/clear", "清屏"),
                ("/cli", "切到命令行模式"),
                ("/quit", "退出"),
            ]
            key_rows = [
                ("Alt+P", "功能总控面板（全部图形化入口）"),
                ("F7 / F8", "主题与样式面板 / 通知中心"),
                ("F9 / Ctrl+G", "快捷键速查浮层（输入框内可用）"),
                ("Alt+T / F5", "换主题（输入框内直接生效；t 仅输入框外可用）"),
                ("F6", "右栏开关（宽窗停靠列 / 窄窗浮层抽屉）"),
                ("Ctrl+P", "命令面板"),
                ("面板内 R / D", "重命名会话 / 删除会话·主题·模型（带确认框）"),
                ("F2", "换模型"),
                ("F3", "历史输入"),
                ("F4", "工具折叠"),
                ("Shift+Tab / Alt+M", "切换模式"),
                ("Ctrl+O", "计划模式"),
                ("Ctrl+T", "切思考挡位"),
                ("Ctrl+N", "新对话"),
                ("Ctrl+L", "清屏"),
                ("F1", "侧栏"),
                ("Ctrl+Space", "输入框与聊天区切换焦点"),
                ("Esc", "取消 / 关闭"),
                ("Shift+Enter", "换行"),
                ("Enter", "发送"),
            ]
            input_rows = [
                ("/", "命令候选菜单"),
                ("@", "文件候选菜单"),
                ("↑ ↓", "菜单选择 / 空输入时翻历史"),
                ("Tab", "补全候选，不执行"),
            ]
            vim_rows = [
                ("hjkl", "移动"),
                ("w / b", "按词跳"),
                ("0 / $", "行首 / 行尾"),
                ("gg / G", "文首 / 文末"),
                ("i a o", "插入 / 追加 / 换行"),
                ("dd / x", "删行 / 删字"),
                ("u", "撤销"),
                ("Esc", "进入普通模式"),
            ]
            for title, rows, style in (
                ("命令", command_rows, self._c("ACCENT")),
                ("输入", input_rows, self._c("ACCENT2")),
                ("快捷键", key_rows, self._c("ACCENT2")),
                ("Vim 输入（默认开）", vim_rows, self._c("SUCCESS")),
            ):
                self._add_renderable(self._card(title, rows, style))
            self._system("提示：设置类命令（/model /plan /vim /sound /diff）敲下去会直接打开面板")

        def _handle_manual(self, args):
            """/manual 已随引擎架构删除（一切模型皆 OpenAI 格式）"""
            self._system("/manual 已移除：用 /model add 添加模型、/model 切换")

        def _switch_cli(self):
            self._system("切换到命令行模式...")
            self.cli.tui_output_callback = None
            self.cli._switch_to_cli = True
            self.exit()

        def _switch_model(self, name):
            name = name.strip()
            if not name:
                self._show_models()
                return
            eng = getattr(self.cli, "current_engine", None)
            ok = False
            try:
                ok = bool(eng is not None and eng.set_registry_model(name))
            except Exception:
                ok = False
            if not ok:
                ok = bool(self.bridge.switch_engine(name))
            if ok:
                self._system(f"已切换到: {name}")
                self._update_sidebar()
                self._update_footer()
            else:
                self._error(f"未找到模型: {name}（/model 查看列表）")

        # ── 模型管理（主流 harness 流程：添加 → 填参数 → 测连 → 确认）──

        # 三种线缆格式；OpenAI 格式的两种端点形态由 base_url 自动判定
        WIZ_PROTOCOLS = (
            ("openai", "OpenAI 格式", "chat/completions；地址以 /responses 结尾则走 responses"),
            ("anthropic", "Anthropic 格式", "/v1/messages，x-api-key 鉴权"),
            ("google", "Google 格式", "generateContent，key 走 query"),
        )

        # 向导步骤：协议 → 地址 → 密钥 → 模型名 → 显示名 → 高级项（[思考挡位] → 测连）
        WIZ_FIELDS = (
            ("base_url", "接口地址", None),
            ("api_key", "API 密钥", ""),
            ("model", "上游模型名", None),
            ("name", "本机显示名", None),
        )
        WIZ_TOTAL_STEPS = 6   # 协议 + 4 个字段 + 1 次高级项

        # 思考挡位候选：全集来自注册表，各模型只支持其中一部分，向导里会标注
        @property
        def THINKING_CANDIDATES(self):
            try:
                from .model_registry import THINKING_LEVEL_CANDIDATES
                return THINKING_LEVEL_CANDIDATES
            except Exception:
                return ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

        def _model_cmd(self, args):
            """/model —— 无参开选择器；add 走六步向导；rm/test 子命令；其余当切换"""
            a = (args or "").strip()
            if not a:
                # 敲 /model 直接进选择器；/model list 看纯文本清单
                self._open_model_picker()
                return
            if a in ("list", "ls"):
                self._show_models()
                return
            parts = a.split(maxsplit=1)
            cmd, rest = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
            if cmd in ("add", "new", "新增", "+"):
                self.action_model_add()
                return
            if cmd in ("rm", "remove", "del", "删除"):
                self._remove_model(rest)
                return
            if cmd in ("test", "check", "测"):
                self._test_model(rest)
                return
            self._switch_model(a)

        def _model_registry(self):
            eng = getattr(self.cli, "current_engine", None)
            if eng is None:
                return [], None
            try:
                models, current = eng.list_registry_models()
                return models, current
            except Exception:
                return [], None

        def _caps_text(self, m):
            """能力简写：图/视/音/思(挡位)"""
            caps = "".join(c for c, on in (("图", m.get("image_input")),
                                           ("视", m.get("video_input")),
                                           ("音", m.get("audio_input"))) if on)
            if m.get("thinking"):
                lv = m.get("thinking_default") or ""
                caps += "思" + (f"({lv})" if lv else "")
            return caps or "文本"

        def _show_models(self):
            models, current = self._model_registry()
            if not models:
                self._system("  还没有配置模型。用 /model add 添加（选格式 → 填地址与模型名 → 测连 → 确认）")
                return
            rows = []
            for m in models:
                mark = "● " if m.get("name") == current else "  "
                desc = (f"{m.get('model')} @ {m.get('base_url') or '无 base_url'}  "
                        f"上下文 {format_context_k(m.get('max_input'))}/出 {m.get('max_output')} "
                        f"{m.get('protocol') or 'openai_chat'}  {self._caps_text(m)}")
                rows.append((mark + str(m.get("name")), desc))
            self._add_renderable(self._card("已配置模型", rows))

        def _remove_model(self, name):
            if not name:
                self._error("用法: /model rm <名称>")
                return
            eng = getattr(self.cli, "current_engine", None)
            ok = False
            try:
                ok = bool(eng is not None and eng.remove_model(name))
            except Exception:
                ok = False
            if ok:
                self._system(f"已删除模型: {name}")
                self._update_footer()
            else:
                self._error(f"未找到模型: {name}")

        def _test_model(self, name):
            models, current = self._model_registry()
            target = name or current
            entry = next((m for m in models if m.get("name") == target), None)
            if entry is None:
                self._error(f"未找到模型: {target or '(空)'}")
                return
            self._system(f"测试 {entry.get('name')} …  {entry.get('base_url')} → {entry.get('model')}")
            self.run_worker(self._run_model_test(entry), exclusive=True)

        async def _run_model_test(self, entry):
            try:
                loop = asyncio.get_running_loop()
                from .model_registry import test_model_connection
                r = await loop.run_in_executor(None, lambda: test_model_connection(entry, timeout=12))
                for line in self._format_test_result(r):
                    self.call_after_refresh(self._system, line)
            except Exception as e:
                self.call_after_refresh(self._error, f"测试失败: {e}")

        # ── 添加向导：协议 → 地址 → 密钥 → 模型名 → 显示名 → 高级项（逐项提问，回车提交）──

        def action_model_add(self):
            if getattr(self, "_wiz", None):
                self._system("已在添加流程中：继续输入，或输入 cancel 取消")
                return
            self._wiz = {"i": "protocol", "data": {}}
            self._exit_home()
            self._wiz_card = None
            self._wiz_prompt()

        # 每一步的补充说明（卡片第二行）
        _WIZ_HINTS = {
            "base_url": "服务根地址，不带结尾斜杠；本地 Ollama 填 http://localhost:11434/v1",
            "api_key": "本地服务可留空，直接回车跳过",
            "model": "上游真实模型名，如 gpt-4o / claude-sonnet-4 / gemini-3",
            "name": "本机显示名，回车沿用模型名",
        }
        # 高级项全默认：一路回车不改变任何能力
        _WIZ_ADV_DEFAULT = {
            "max_input": 131072, "max_output": 4096,
            "image_input": False, "video_input": False, "audio_input": False,
            "thinking": False,
        }

        def _wiz_panel(self):
            """把向导渲染成一张卡片：步骤点 + 已填摘要 + 当前问题"""
            from rich.panel import Panel
            from rich.text import Text

            i = self._wiz.get("i", "protocol")
            total = self.WIZ_TOTAL_STEPS
            data = self._wiz.get("data", {})

            # 步骤序号：协议=1，四个字段=2..5，高级项/挡位/测连=6
            if i == "protocol":
                step = 1
            elif isinstance(i, int):
                step = 2 + i
            else:
                step = total

            body = Text()
            body.append(f" 第 {step} 步，共 {total} 步  ", style=self._c("TEXT"))
            body.append("●" * step + "○" * max(0, total - step) + "\n\n", style=self._c("ACCENT"))

            # 已填字段摘要（键对齐）
            labels = {"protocol": "协议", "base_url": "地址", "api_key": "密钥",
                      "model": "模型", "name": "名称"}
            filled = [(labels.get(k, k), v) for k, v in data.items()
                      if k in labels]
            if filled:
                width = max(len(k) for k, _ in filled)
                proto_names = {key: name for key, name, _ in self.WIZ_PROTOCOLS}
                for k, v in filled:
                    if k == "协议":
                        shown = proto_names.get(v, v)
                    elif k == "密钥" and v:
                        shown = "已填写"
                    else:
                        shown = v if v != "" else "（空）"
                    body.append(" " + k.ljust(width) + "  ", style=self._c("BORDER"))
                    body.append(str(shown) + "\n", style=self._c("TEXT"))
                body.append("\n")

            if i == "protocol":
                body.append(" 上游是哪种线缆格式？（输入编号，回车默认 1）\n\n",
                            style=self._c("ACCENT"))
                for n, (_key, name, desc) in enumerate(self.WIZ_PROTOCOLS, 1):
                    body.append(f"  {n}. {name}\n", style=self._c("BORDER"))
                    body.append(f"     {desc}\n", style=self._c("TEXT_MUTED"))
                body.append("\n 输入 cancel 取消", style=self._c("BORDER"))
            elif isinstance(i, int) and i < len(self.WIZ_FIELDS):
                key, label, _default = self.WIZ_FIELDS[i]
                body.append(" " + label + "\n", style=self._c("ACCENT"))
                body.append(" " + self._WIZ_HINTS.get(key, "") + "\n", style=self._c("BORDER"))
                body.append("\n 回车确认 · 输入 cancel 取消", style=self._c("BORDER"))
            elif i == "advanced":
                d = self._WIZ_ADV_DEFAULT
                body.append(" 高级项（直接回车全部用默认值）\n\n", style=self._c("ACCENT"))
                body.append(f"  上下文      {format_context_k(d['max_input'])}\n", style=self._c("TEXT"))
                body.append(f"  最大输出    {d['max_output']} token\n", style=self._c("TEXT"))
                body.append("  多模态      关（图/视/音都不开）\n", style=self._c("TEXT"))
                body.append("  思考        关\n\n", style=self._c("TEXT"))
                body.append(" 要改就输入，空格分隔：上下文K  最大输出  能力\n", style=self._c("BORDER"))
                body.append(" 例：128 4096 图思\n", style=self._c("TEXT_MUTED"))
                body.append(" 例：256 8192 图视音", style=self._c("TEXT_MUTED"))
            elif i == "levels":
                body.append(" 思考挡位（第一个作为默认；回车用 low/medium/high）\n\n",
                            style=self._c("ACCENT"))
                chosen = set(data.get("thinking_levels") or [])
                try:
                    from .model_registry import THINKING_LEVEL_NOTES as _notes
                except Exception:
                    _notes = {}
                for n, lv in enumerate(self.THINKING_CANDIDATES, 1):
                    mark = "●" if lv in chosen else "○"
                    body.append(f"  {n}. {lv:<9}", style=self._c("BORDER"))
                    body.append(mark, style=self._c("SUCCESS") if lv in chosen else self._c("TEXT_MUTED"))
                    note = _notes.get(lv)
                    if note:
                        body.append(f"  {note}", style=self._c("TEXT_MUTED"))
                    body.append("\n")
                body.append("\n 输入编号（如 3,4,5）或挡位名（low,high）；回车用 low/medium/high\n",
                            style=self._c("BORDER"))
                body.append(" 自定义标签：省=low 死磕=max（等号右边是要下发的档位名）\n",
                            style=self._c("TEXT_MUTED"))
                body.append(" 不下发思考字段：off", style=self._c("TEXT_MUTED"))
            elif i == "testing":
                body.append(" 正在测试连接…\n", style=self._c("ACCENT"))
            elif i == "confirm":
                body.append(" 测连完成，见下方结果\n", style=self._c("BORDER"))

            return Panel(body, title=" 添加模型 ", title_align="left",
                         border_style=self._c("BORDER"), padding=(0, 1), expand=True)

        def _wiz_prompt(self):
            """刷新那张卡片（同一张卡原地更新，不堆消息）"""
            i = self._wiz.get("i", 0)
            panel = self._wiz_panel()
            card = getattr(self, "_wiz_card", None)
            if card is not None:
                try:
                    card.update(panel)
                    return
                except Exception:
                    self._wiz_card = None
            self._wiz_card = MessageBubble(panel, classes="msg-ai")
            self._append(self._wiz_card)

        def _wiz_submit(self, text):
            wiz = self._wiz
            val = (text or "").strip()
            if val.lower() in ("cancel", "esc", "取消", "q"):
                self._wiz = None
                self._wiz_card = None
                self._system("已取消添加模型")
                return

            i = wiz.get("i", 0)
            if i == "confirm":
                self._wiz_confirm(val)
                return
            if i == "protocol":
                self._wiz_protocol(val)
                return
            if i == "advanced":
                self._wiz_advanced(val)
                return
            if i == "levels":
                self._wiz_levels(val)
                return

            key, label, default = self.WIZ_FIELDS[i]
            if not val and key == "name":
                # 显示名默认沿用上游模型名，少打一次字
                val = str(wiz["data"].get("model") or "")
            if not val and default is not None:
                val = default
            if key == "base_url":
                if not val:
                    self._error("base_url 不能为空，请重新输入")
                    return
                if not val.startswith(("http://", "https://")):
                    self._error("base_url 需以 http:// 或 https:// 开头，请重新输入")
                    return
                val = val.rstrip("/")
            elif key in ("name", "model") and not val:
                self._error("该项不能为空，请重新输入")
                return

            wiz["data"][key] = val
            wiz["i"] = i + 1
            if wiz["i"] >= len(self.WIZ_FIELDS):
                wiz["i"] = "advanced"      # 字段填完 → 高级项 → [挡位] → 测连
            self._wiz_prompt()

        def _wiz_protocol(self, val):
            """第 1 步：上游线缆格式。1 OpenAI / 2 Anthropic / 3 Google，回车默认 1"""
            data = self._wiz["data"]
            t = (val or "").strip().lower()
            key = "openai"
            if t:
                by_num = {str(n): k for n, (k, _name, _d) in enumerate(self.WIZ_PROTOCOLS, 1)}
                if t in by_num:
                    key = by_num[t]
                else:
                    hit = next((k for k, name, _d in self.WIZ_PROTOCOLS
                                if t in (k, name.lower(), name.replace("格式", "").strip().lower())), None)
                    if hit is None:
                        self._error("输入 1 / 2 / 3 选择格式，或 cancel 取消")
                        return
                    key = hit
            data["protocol"] = key
            self._wiz["i"] = 0
            self._wiz_prompt()

        def _wiz_advanced(self, val):
            """第 6 步：高级项。回车全默认；否则按空格分隔覆盖（上下文K 最大输出 能力）"""
            data = self._wiz["data"]
            data.update(self._WIZ_ADV_DEFAULT)
            text = (val or "").strip().replace("，", ",")
            nums, caps, bad = [], [], ""
            for token in text.replace(",", " ").split():
                if token.isdigit():
                    nums.append(int(token))
                elif token in ("图", "图片", "视", "视频", "音", "音频", "思", "思考"):
                    caps.append(token)
                elif token and all(ch in "图视音思" for ch in token):
                    caps.extend(token)      # 连着写的「图思」按单字拆开
                else:
                    bad = token
            if bad:
                self._error(f"看不懂这一段: {bad}（只要数字或 图/视/音/思）")
                return
            if len(nums) > 2:
                self._error("最多两个数字：上下文K、最大输出")
                return
            if nums:
                tokens = parse_context_k(str(nums[0]))
                if tokens is None:
                    self._error("上下文需填数字，单位 K（如 128）")
                    return
                data["max_input"] = tokens
            if len(nums) > 1:
                data["max_output"] = nums[1]
            for c in caps:
                if c in ("图", "图片"):
                    data["image_input"] = True
                elif c in ("视", "视频"):
                    data["video_input"] = True
                elif c in ("音", "音频"):
                    data["audio_input"] = True
                elif c in ("思", "思考"):
                    data["thinking"] = True
            if data.get("thinking"):
                self._wiz["i"] = "levels"
                self._wiz_prompt()
                return
            data["thinking_levels"] = []
            data["thinking_default"] = ""
            data["thinking_map"] = {}
            self._wiz["i"] = "testing"
            self._wiz_prompt()
            self.run_worker(self._wiz_test(), exclusive=True)

        def _wiz_levels(self, val):
            """第 8 步：录思考挡位。

            回车           → 默认 low/medium/high（普遍被接受，不容易 400）
            数字           → 按候选表取（1 none / 2 minimal / 3 low / 4 medium
                             / 5 high / 6 xhigh / 7 max / 8 ultra）
            low high       → 档位名直接当标签
            省=low 死磕=max  → 自定义标签，等号右边是要下发的档位名
            off / 关       → 不下发思考字段，用服务端默认
            """
            data = self._wiz["data"]
            text = (val or "").strip().replace("，", ",")
            cands = list(self.THINKING_CANDIDATES)
            try:
                from .model_registry import _looks_like_level
            except Exception:
                def _looks_like_level(x):
                    return str(x).isascii() and str(x).isalpha()
            levels, tmap = [], {}
            if not text:
                try:
                    from .model_registry import DEFAULT_THINKING_LEVELS
                    levels = list(DEFAULT_THINKING_LEVELS)
                except Exception:
                    levels = ["low", "medium", "high"]
            else:
                for token in text.replace(" ", ",").split(","):
                    token = token.strip()
                    if not token:
                        continue
                    if token.isdigit():
                        idx = int(token) - 1
                        if not (0 <= idx < len(cands)):
                            self._error(f"挡位编号越界：{token}（可选 1-{len(cands)}）")
                            return
                        label = cands[idx]
                        levels.append(label)
                        tmap[label] = f"effort:{label}"
                        continue
                    if "=" in token:
                        label, _, spec = token.partition("=")
                        label, spec = label.strip(), spec.strip().lower()
                        if not label or not spec:
                            self._error(f"自定义挡位要写成 标签=档位：{token}")
                            return
                        levels.append(label)
                        tmap[label] = "off" if spec in ("off", "关") else f"effort:{spec}"
                        continue
                    low = token.lower()
                    if not _looks_like_level(low) and low not in ("off", "关"):
                        self._error(f"自定义标签要写成 标签=档位，比如 {token}=high")
                        return
                    levels.append(low)
                    tmap[low] = "off" if low in ("off", "关") else f"effort:{low}"
            seen, uniq = set(), []
            for lv in levels:
                if lv not in seen:
                    seen.add(lv)
                    uniq.append(lv)
            if not uniq:
                self._error("至少要给一个挡位")
                return
            data["thinking_levels"] = uniq
            data["thinking_map"] = {k: tmap.get(k, f"effort:{k}") for k in uniq}
            data["thinking_default"] = uniq[0]
            self._wiz["i"] = "testing"
            self._wiz_prompt()
            self.run_worker(self._wiz_test(), exclusive=True)

        def _wiz_resolved(self, data):
            """把向导里选的「OpenAI 格式」解析成真实协议键，测连与保存共用同一判定"""
            entry = dict(data)
            proto = entry.get("protocol") or "openai_chat"
            if proto == "openai":
                base = str(entry.get("base_url") or "").rstrip("/")
                proto = "openai_responses" if base.endswith("/responses") else "openai_chat"
            entry["protocol"] = proto
            return entry

        async def _wiz_test(self):
            data = self._wiz_resolved(self._wiz.get("data", {}))
            try:
                loop = asyncio.get_running_loop()
                from .model_registry import test_model_connection
                r = await loop.run_in_executor(
                    None, lambda: test_model_connection(data, timeout=12))
            except Exception as e:
                r = {"ok": False, "latency_ms": 0, "error": f"测试异常: {e}",
                     "models_ok": False, "hint": ""}
            if self._wiz is None:
                return
            self._wiz["result"] = r
            self._wiz["i"] = "confirm"
            # 卡片原地切到"已填完 + 结果"
            self.call_after_refresh(self._wiz_prompt)
            for line in self._format_test_result(r):
                self.call_after_refresh(self._system, line)
            if r.get("ok"):
                self.call_after_refresh(
                    self._system, "保存并切换到这个模型？ [Y/n]（y 保存 · n 放弃 · r 重填）")
            else:
                self.call_after_refresh(
                    self._system, "未连通：[r] 重填参数 · [e] 仍然保存 · [n] 放弃")

        def _wiz_confirm(self, val):
            wiz = self._wiz
            v = (val or "").strip().lower()
            if v in ("r", "retry", "重填"):
                self._wiz = {"i": "protocol", "data": {}}
                self._wiz_card = None
                self._system("重新填写参数")
                self._wiz_prompt()
                return
            result = wiz.get("result") or {}
            if v in ("e", "force", "强行", "仍然保存"):
                pass
            elif v in ("n", "no", "q", "放弃"):
                self._wiz = None
                self._wiz_card = None
                self._system("已放弃（未保存）")
                return
            elif v in ("", "y", "yes", "保存"):
                if not result.get("ok") and v == "":
                    # 未连通时回车不当作默认保存，避免误存
                    self._error("未连通：输入 e 仍然保存，或 r 重填，或 n 放弃")
                    return
            else:
                self._error("请输入 y（保存）/ n（放弃）/ r（重填）/ e（未连通也保存）")
                return

            data = self._wiz_resolved(wiz.get("data") or {})
            self._wiz = None
            self._wiz_card = None
            eng = getattr(self.cli, "current_engine", None)
            try:
                eng.add_model(data)
                eng.set_registry_model(data["name"])
                try:
                    self.cli.current_model = data["name"]
                except Exception:
                    pass
                self._ok(f"已保存并切换到: {data['name']}")
                self._update_footer()
                self._update_sidebar()
            except Exception as e:
                self._error(f"保存失败: {e}")

        def _format_test_result(self, r):
            """把测连结果排成给人看的几行（CLI 与 TUI 共用同一套字段）"""
            out = []
            if r.get("ok"):
                out.append(f"  ✓ 连通  {r.get('latency_ms', 0)} ms  |  chat/completions 200")
            else:
                out.append(f"  ✗ 未连通  {r.get('latency_ms', 0)} ms")
            if r.get("models_ok"):
                extra = ""
                if r.get("model_found") is True:
                    extra = "，包含该模型"
                elif r.get("model_found") is False:
                    extra = "，但列表里没有该 model"
                out.append(f"  · /models 可用  共 {r.get('model_count', 0)} 个模型{extra}")
            elif r.get("hint"):
                out.append(f"  · {r['hint']}")
            if r.get("error"):
                out.append(f"  · {r['error']}")
            return out

        def _show_engines(self):
            current = self.bridge.current_engine()
            rows = [(("● " if name == current else "  ") + name, "当前" if name == current else "")
                    for name in self.bridge.engines()]
            if not rows:
                self._system("还没有可用模型，用 /model add 添加")
                return
            self._add_renderable(self._card("引擎", rows))

        def _show_tools(self):
            tools = self.bridge.tools()
            if not tools:
                self._system("没有已加载的工具")
                return
            rows = [(t.get('name', '?'), (t.get('description', '') or '')[:46]) for t in tools]
            self._add_renderable(self._card(f"工具（{len(tools)}）", rows, self._c("ACCENT2")))

        def _show_status(self):
            models, current = self._model_registry()
            rows = [
                ("当前模型", str(current or "未配置")),
                ("已配置模型", str(len(models))),
                ("工具", f"{len(self.bridge.tools())} 个"),
                ("会话消息", f"{len(self.bridge.history())} 条"),
                ("模式", self._mode_name()),
                ("工作目录", self.bridge.cwd()),
            ]
            self._add_renderable(self._card("系统状态", rows, self._c("ACCENT"), sep="  "))

        # ── iflow 同款信息类命令（带参数 → 卡片）──

        def _about_cmd(self):
            """对齐 iflow /about：两列 key-value 卡片"""
            import platform as _pf
            from .constants import VERSION
            models, current = self._model_registry()
            try:
                reasoner = type(getattr(self.cli, "current_engine", None)).__name__
            except Exception:
                reasoner = "-"
            rows = [
                ("CLI 版本", VERSION),
                ("模型", str(current or "未配置")),
                ("已配置模型", f"{len(models)} 个"),
                ("工具", f"{len(self.bridge.tools())} 个"),
                ("操作系统", f"{_pf.system()} {_pf.release()}"),
                ("Python", _pf.python_version()),
                ("TUI", "Textual"),
                ("工作目录", self.bridge.cwd()),
                ("模式", self._mode_name()),
            ]
            self._add_renderable(self._card("关于 Lix CLI", rows, self._c("ACCENT"), sep="  "))

        def _stats_cmd(self, args):
            """/stats [model|tools] —— 会话内用量统计"""
            which = (args or "").strip().lower()
            rows = []
            if which in ("", "model"):
                eng = getattr(self.cli, "current_engine", None)
                used = getattr(eng, "last_prompt_tokens", None)
                win = None
                try:
                    win = eng.context_window() if eng else None
                except Exception:
                    win = None
                rows.append(("本会话输入 token", str(used) if used else "尚未调用模型"))
                rows.append(("上下文窗口", str(win) if win else "-"))
                rows.append(("对话消息", f"{len(self.bridge.history())} 条"))
            if which in ("", "tools"):
                tools = self.bridge.tools()
                rows.append(("已加载工具", f"{len(tools)} 个"))
                rows.append(("工具调用", "见对话区的 ◈ 行"))
            if not rows:
                self._error("用法: /stats [model|tools]")
                return
            self._add_renderable(self._card("会话统计", rows, self._c("ACCENT2"), sep="  "))

        def _agents_cmd(self, args):
            """/agents —— 列出已加载的子代理"""
            mgr = getattr(self.cli, "agent_manager", None)
            defs = []
            try:
                defs = mgr.list() if mgr is not None else []
            except Exception:
                defs = []
            if not defs:
                self._system("没有已加载的子代理（在 agents/ 目录放 .md 定义即可）")
                return
            rows = [(getattr(d, "name", "?"), (getattr(d, "description", "") or "")[:50])
                    for d in defs]
            self._add_renderable(self._card(f"子代理（{len(rows)}）", rows, self._c("SUCCESS")))

        def _mcp_cmd(self, args):
            """/mcp —— 列出 MCP 服务器与桥接的工具"""
            mgr = getattr(self.cli, "liugin_manager", None)
            tools = []
            try:
                tools = mgr.get_mcp_tools() if hasattr(mgr, "get_mcp_tools") else []
            except Exception:
                tools = []
            if not tools:
                self._system("没有已连接的 MCP 服务器（在 config.json 的 mcpServers 段配置）")
                return
            rows = []
            for t in tools[:40]:
                name = t.get("name", "?") if isinstance(t, dict) else str(t)
                desc = (t.get("description", "") or "")[:46] if isinstance(t, dict) else ""
                rows.append((name, desc))
            self._add_renderable(self._card(f"MCP 工具（{len(rows)}）", rows, self._c("ACCENT2")))

        def _skills_cmd(self, args):
            """/skills —— 列出已加载的技能（来自技能目录的产物）"""
            mgr = getattr(self.cli, "liugin_manager", None)
            names = []
            for t in (getattr(mgr, "tools", None) or []):
                n = t.get("name", "") if isinstance(t, dict) else ""
                if n.startswith("skill_"):
                    names.append((n[len("skill_"):], (t.get("description", "") or "")[:46]))
            if not names:
                self._system("没有已加载的技能（把 SKILL.md 放进 skills/ 目录）")
                return
            self._add_renderable(self._card(f"技能（{len(names)}）", names, self._c("SUCCESS")))

        def _memory_cmd(self, args):
            """/memory [show|add <文本>|list]"""
            import os as _os
            parts = (args or "").strip().split(maxsplit=1)
            sub = parts[0].lower() if parts else "show"
            rest = parts[1].strip() if len(parts) > 1 else ""
            mem_dir = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "memory")
            mem_file = _os.path.join(mem_dir, "MEMORY.md")
            if sub in ("show", ""):
                text = ""
                try:
                    if _os.path.exists(mem_file):
                        text = open(mem_file, encoding="utf-8").read()
                except Exception as e:
                    self._error(f"读取记忆失败: {e}")
                    return
                if not text.strip():
                    self._system("记忆为空。用 /memory add <文本> 写入")
                    return
                rows = [(ln.strip()[:60], "") for ln in text.splitlines() if ln.strip()][:20]
                self._add_renderable(self._card("记忆（MEMORY.md 前 20 行）", rows, self._c("ACCENT")))
                return
            if sub == "add":
                if not rest:
                    self._error("用法：/memory add <要记住的文本>")
                    return
                try:
                    _os.makedirs(mem_dir, exist_ok=True)
                    with open(mem_file, "a", encoding="utf-8") as f:
                        f.write(f"\n- {rest}\n")
                    self._ok(f"已写入记忆：{rest[:40]}")
                except Exception as e:
                    self._error(f"写入记忆失败: {e}")
                return
            if sub in ("list", "ls"):
                try:
                    files = _os.listdir(mem_dir) if _os.path.isdir(mem_dir) else []
                except Exception:
                    files = []
                if not files:
                    self._system("记忆目录为空")
                    return
                self._add_renderable(self._card("记忆文件", [(f, "") for f in files], self._c("ACCENT2")))
                return
            self._error("用法：/memory [show|add <文本>|list]")

        def _log_cmd(self):
            import os as _os
            try:
                from .config import log_file_path
                p = log_file_path()
            except Exception:
                p = _os.environ.get("LIX_LOG_FILE") or _os.path.join(
                    _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                    "lix_cli.log")
            exists = _os.path.exists(p)
            size = f"{_os.path.getsize(p) / 1024:.0f} KB" if exists else "-"
            self._add_renderable(self._card("日志", [
                ("路径", p),
                ("状态", "存在" if exists else "尚未生成"),
                ("大小", size),
            ], self._c("ACCENT2"), sep="  "))

        def _copy_cmd(self, args):
            """/copy —— 复制最近一条 AI 回复到剪贴板"""
            text = ""
            try:
                for role, content in reversed(self.cli.shared_conversation_history):
                    if role == "assistant" and content:
                        text = content
                        break
            except Exception:
                text = ""
            if not text:
                self._error("没有可复制的回复")
                return
            try:
                import pyperclip
                pyperclip.copy(text)
                self._ok(f"已复制 {len(text)} 字符到剪贴板")
                return
            except Exception:
                pass
            try:
                self._add_renderable(self._card("最近一条回复（未装 pyperclip，手动复制）",
                                                [(ln.strip()[:60], "") for ln in text.splitlines()[:15]]))
            except Exception as e:
                self._error(f"复制失败: {e}")

        def _export_cmd(self, args):
            """/export [file|clipboard] —— 导出对话"""
            mode = (args or "file").strip().lower()
            history = []
            try:
                history = list(self.cli.shared_conversation_history)
            except Exception:
                history = []
            if not history:
                self._error("当前没有对话可导出")
                return
            lines = []
            for role, content in history:
                tag = "用户" if role == "user" else ("助手" if role == "assistant" else role)
                lines.append(f"## {tag}\n\n{content}\n")
            body = "\n".join(lines)
            if mode.startswith("clip"):
                try:
                    import pyperclip
                    pyperclip.copy(body)
                    self._ok(f"已复制对话（{len(history)} 条）到剪贴板")
                except Exception as e:
                    self._error(f"复制失败（需 pyperclip）: {e}")
                return
            import os as _os
            from datetime import datetime
            out = _os.path.join(self.bridge.cwd(), f"lix-chat-{datetime.now():%Y%m%d-%H%M%S}.md")
            try:
                with open(out, "w", encoding="utf-8") as f:
                    f.write(body)
                self._ok(f"已导出到 {out}")
            except Exception as e:
                self._error(f"导出失败: {e}")

        def _init_cmd(self):
            """/init —— 生成项目说明文件（对齐 iflow 的 IFLOW.md）"""
            import os as _os
            target = _os.path.join(self.bridge.cwd(), "LIX.md")
            if _os.path.exists(target):
                self._system(f"已存在 {target}，不覆盖")
                return
            content = (
                "# 项目约定（LIX.md）\n\n"
                "> 本文件由 `/init` 生成，Lix CLI 每次对话会读取它作为项目上下文。\n\n"
                "## 项目概览\n- 语言/框架：\n- 入口文件：\n- 运行方式：\n\n"
                "## 代码约定\n- 风格：\n- 测试：\n\n"
                "## 注意事项\n-\n"
            )
            try:
                with open(target, "w", encoding="utf-8") as f:
                    f.write(content)
                self._ok(f"已创建 {target}")
            except Exception as e:
                self._error(f"创建失败: {e}")

        def _run_shell(self, cmd):
            """`!命令` —— 跑 shell 并把输出贴回对话区"""
            import subprocess
            self._user_msg(f"!{cmd}")
            try:
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                                   timeout=60, cwd=self.bridge.cwd())
                out = (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
                out = out.rstrip()
                if out:
                    for line in out.splitlines()[:40]:
                        self._add(f"  {line}", "msg-dim")
                if r.returncode != 0:
                    self._error(f"退出码 {r.returncode}")
            except subprocess.TimeoutExpired:
                self._error("命令超时（60s）")
            except Exception as e:
                self._error(f"执行失败: {e}")

        # ── Plan 模式 / 会话 委派 ──

        def _tui_plan(self, args):
            args = (args or "").strip()
            if not args:
                # 无参 → 直接进模式选择器（设置类命令一律先给 TUI）
                self._open_mode_picker()
                return
            if args in ('off', 'exit', '退出', 'cancel'):
                self._set_plan_mode(False)
                self._system("已退出 PLAN 模式（计划未执行）")
                return
            self._set_plan_mode(True)
            try:
                from .notify_sound import play
                play("notify")   # 待你确认/批准 → 气泡音
            except Exception:
                pass
            if args:
                self._system(f"[PLAN] 已进入 PLAN 模式，正在只读调研: {args}")
                self._user_msg(f"/plan {args}")
                self._show_thinking()
                self.is_generating = True
                self._update_status("思考中 (PLAN)...")
                self.run_worker(self._generate(args), exclusive=True)
            else:
                self._system("[PLAN] 已进入 PLAN 模式。描述任务，AI 将只做只读调研并给出实施计划；/build 批准执行，/plan off 取消。")

        def _tui_build(self):
            if not self.bridge.plan_mode() and not self.bridge.current_plan().strip():
                self._system("当前不在 PLAN 模式，且无已生成的计划")
                return
            self._system("✓ 已批准 PLAN，开始执行…")
            try:
                from .notify_sound import play
                play("special")   # 特殊节点：开工
            except Exception:
                pass
            self.is_generating = True
            self._show_thinking()
            self._update_status("执行 PLAN…")
            self.run_worker(self._run_build(), exclusive=True)

        async def _run_build(self):
            """真执行：委托 cli.handle_build_command（计划驱动 process_conversation 走工具链）"""
            try:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, self.cli.handle_build_command)
            except Exception as e:
                self.call_after_refresh(self._error, str(e))
            finally:
                self.call_after_refresh(self._remove_thinking)
                self.is_generating = False
                self.call_after_refresh(self._sync_plan)
                self.call_after_refresh(self._update_sidebar)
                self.call_after_refresh(self._update_header)
                self.call_after_refresh(lambda: self._update_status("就绪"))

        def _tui_chat(self, args=""):
            """/chat 工作区选择器：列出 / 切换 / 新建（切换后文件树与会话列表跟随）。"""
            raw = (args or "").strip()
            if not raw:
                for line in self.cli.format_workspace_list():
                    self._system("  " + line)
                return
            path, err = self.cli.switch_workspace(raw)
            if err:
                self._error(err)
                return
            self._system(f"已切换工作区: {path}")
            self._system(f"会话库: {self.cli.chat_history_dir}")
            self.call_after_refresh(self._update_sidebar)
            self.call_after_refresh(self._update_header)
            try:
                self._tui_sessions()
            except Exception:
                pass

        def _tui_sessions(self):
            sessions = self.bridge.sessions()
            if not sessions:
                self._system("  无历史会话")
                return
            lines = ["  历史会话:"]
            for i, s in enumerate(sessions[:10], 1):
                title = (s.title or s.id)[:30]
                t = self._format_rel_time(s.updated_at)
                lines.append(f"  {i}. {title}  ({t})")
            self._system('\n'.join(lines))

        def _tui_session(self, args):
            args = (args or "").strip()
            if not args:
                self._tui_sessions()
                return
            if args == 'new':
                self.action_new_chat()
                return
            self._forward_to_cli(f"/resume {args}")

        def _tui_resume(self, args):
            self._forward_to_cli(f"/resume {args}")

        def _forward_to_cli(self, cmd: str):
            """把未知/委派命令交给 cli 完整路由（_handle_cli_command 真命令路由，
            不再走 process_conversation 把命令喂给 AI）；worker 线程执行，不阻塞 UI。"""
            self.is_generating = True
            self._update_status(f"执行 {cmd.split()[0]} …")
            self.run_worker(self._run_cli_command(cmd), exclusive=True)

        async def _run_cli_command(self, cmd: str):
            try:
                loop = asyncio.get_running_loop()
                import contextlib

                def _dispatch():
                    # CLI 侧处理器大量用 print()：在 TUI 里必须截流转到对话区
                    bridge = _StdoutBridge(self._tui_push)
                    try:
                        with contextlib.redirect_stdout(bridge):
                            fn = getattr(self.cli, '_handle_cli_command', None)
                            if fn is not None:
                                return bool(fn(cmd))
                            self.cli.process_conversation(cmd)
                            return True
                    finally:
                        bridge.flush()

                handled = await loop.run_in_executor(None, _dispatch)
                if not handled:
                    # cli 也没认出 → 与 CLI 行为一致，当作普通对话（同样截流）
                    def _fallback():
                        bridge = _StdoutBridge(self._tui_push)
                        try:
                            with contextlib.redirect_stdout(bridge):
                                self.cli.process_conversation(cmd)
                        finally:
                            bridge.flush()
                    await loop.run_in_executor(None, _fallback)
            except Exception as e:
                self.call_after_refresh(self._error, str(e))
            finally:
                self.is_generating = False
                self.call_after_refresh(self._sync_plan)
                self.call_after_refresh(self._update_sidebar)
                self.call_after_refresh(lambda: self._update_status("就绪"))

        def _set_plan_mode(self, on: bool):
            self.plan_mode = on
            try:
                self.cli.plan_mode = on
                if not on:
                    self.cli.current_plan = ""
            except Exception:
                pass
            self._update_sidebar()
            self._update_header()
            self._update_status("[PLAN] PLAN" if on else "就绪")

        def _sync_plan(self):
            """从 cli 同步 plan 状态到 TUI 反应变量。"""
            remote = self.bridge.plan_mode()
            if remote != self.plan_mode:
                self.plan_mode = remote
                self._update_sidebar()
                self._update_header()

        # ── AI 生成 ──

        async def _generate(self, user_input):
            import threading
            try:
                self.call_after_refresh(self._remove_thinking)
                self.call_after_refresh(self._show_typing_indicator)

                # 输出走持久桥 _tui_push；挂取消事件供 Esc 真取消（轮间生效）
                ev = threading.Event()
                self._cancel_event = ev
                self.cli._tui_cancel = ev

                # 引擎的思考内容接进对话区（浅色），否则会被 print 进黑洞
                try:
                    eng = getattr(self.cli, "current_engine", None)
                    if eng is not None:
                        eng.thinking_callback = self._tui_push_thinking
                        # 思考增量：流式模型边收边贴（走可折叠思考块）
                        eng.thinking_delta_callback = self._tui_thinking_delta
                        # 流式：引擎每收到一段增量就回调，这里贴成实时气泡
                        self._stream_widget = None
                        self._stream_buf = ""
                        self._think_widget = None
                        self._stream_discarded = False
                        eng.stream_callback = self._tui_stream_delta
                except Exception:
                    pass

                try:
                    loop = asyncio.get_running_loop()
                    await loop.run_in_executor(
                        None, self.cli.process_conversation, user_input
                    )
                finally:
                    # 流结束：让打字机气泡把剩余内容补完（不等它慢慢显示完，
                    # 直接一次补齐，避免用户看到半截正文停住）
                    try:
                        self.call_after_refresh(self._stream_finish)
                    except Exception:
                        pass
                    # PLAN 模式下把最后一条 assistant 回复同步为当前计划（否则 /build 无计划可执行）
                    try:
                        self.call_after_refresh(self._emit_speed_note)
                    except Exception:
                        pass
                    # 回答被 max_tokens 截断时给一行提示（独立于速度小结）
                    try:
                        self.call_after_refresh(self._emit_truncation_note)
                    except Exception:
                        pass
                    try:
                        self.cli._sync_current_plan()
                    except Exception:
                        pass
                    # 任务完成提示音（取消则不响）
                    try:
                        if not ev.is_set():
                            from .notify_sound import play
                            play("done")
                    except Exception:
                        pass
                    self.cli._tui_cancel = None
                    self._cancel_event = None

            except Exception as e:
                self.call_after_refresh(self._remove_typing_indicator)
                self.call_after_refresh(self._error, str(e))
            finally:
                self.call_after_refresh(self._remove_thinking)
                self.call_after_refresh(self._remove_typing_indicator)
                self.is_generating = False
                self.call_after_refresh(self._sync_plan)
                self.call_after_refresh(lambda: self._update_status("就绪"))
                self.call_after_refresh(self._update_sidebar)
                self.call_after_refresh(self._update_header)

        _ansi_pat = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')

        def _tui_stream_delta(self, chunk):
            """引擎线程回调：只把分片塞进缓冲，UI 侧 66ms 定时器统一 flush。

            旧实现每分片一次 call_from_thread + query_one + scroll_end，
            effort=max 思考流每秒几十片会把 UI 消息队列打满 → 输入卡顿。
            现在引擎线程只做一次加锁 append（微秒级），重活全在定时器帧里。
            """
            import time as _time
            arrived_at = _time.monotonic() if chunk is not None else None
            try:
                with self._stream_pending_lock:
                    self._stream_pending.append((chunk, arrived_at))
            except Exception:
                # 缓冲不可用（不应发生）时退回旧路径，至少不丢内容
                def _fallback():
                    self._stream_feed_one(str(chunk) if chunk is not None else "",
                                          arrived_at, discard=(chunk is None))
                    self._scroll_chat_end()
                try:
                    self.call_from_thread(_fallback)
                except Exception:
                    pass

        def _stream_feed_one(self, text, arrived_at, discard=False):
            """把一个分片落进 UI（UI 线程调用）。discard=True 表示丢弃本轮正文。"""
            if discard:
                self._stream_discard()
                return
            # 标记：这一轮正文已经流式上屏了，收尾时不要再整段重发一遍
            self._stream_discarded = False
            try:
                self.cli._stream_echoed = True
            except Exception:
                pass
            self._stream_buf = getattr(self, "_stream_buf", "") + text
            w = getattr(self, "_stream_widget", None)
            if w is None:
                self._remove_typing_indicator()
                self._remove_thinking()
                w = TypewriterBubble(classes="msg-ai")
                self._stream_widget = w
                self._append(w)
            # 只喂增量，显示节奏交给气泡自己的定时器
            try:
                w.feed(text, arrived_at)
            except Exception:
                # 气泡不可用时退化为整段刷新（旧行为，至少不丢内容）
                try:
                    w.update(self._stream_buf)
                except Exception:
                    pass

        def _stream_flush(self):
            """UI 定时器（66ms）：统一处理正文流与思考流的积压分片。

            空缓冲时直接返回（空闲期每帧只是一次函数调用）。
            """
            # ── 正文流 ──
            try:
                with self._stream_pending_lock:
                    pending = self._stream_pending
                    self._stream_pending = []
            except Exception:
                pending = []
            if pending:
                for chunk, arrived_at in pending:
                    try:
                        self._stream_feed_one(
                            str(chunk) if chunk is not None else "",
                            arrived_at,
                            discard=(chunk is None))
                    except Exception:
                        pass
                self._scroll_chat_end()
            # ── 思考流 ──
            try:
                with self._think_pending_lock:
                    think = self._think_pending
                    self._think_pending = []
            except Exception:
                think = []
            if think:
                w = getattr(self, "_think_widget", None)
                if w is None:
                    try:
                        self._remove_typing_indicator()
                        w = ThinkingBlock()
                        self._think_widget = w
                        self._append(w)
                    except Exception:
                        w = None
                if w is not None:
                    try:
                        w.append("".join(think))
                    except Exception:
                        pass
                self._scroll_chat_end()

        def _scroll_chat_end(self):
            """聊天区滚到底（animate=False）。flush 帧里每批只调一次。"""
            try:
                self.query_one("#chat-scroll").scroll_end(animate=False)
            except Exception:
                pass

        def _stream_finish(self):
            """流结束：把打字机气泡里没显示完的内容一次补齐。

            先同步冲掉引擎线程还压在缓冲里的末尾分片，再进入收尾，
            保证 finish 的补齐计算包含全部内容。
            本方法由 UI 线程的 call_after_refresh 调用（见 _generate 的 finally），
            而缓冲写入走引擎线程锁——这里同步冲一次即可，不会丢尾部文字。
            """
            try:
                self._stream_flush()
            except Exception:
                pass
            w = getattr(self, "_stream_widget", None)
            if w is None:
                return
            try:
                w.finish(callback=lambda: self._promote_stream_markdown(w))
            except Exception:
                pass

        def _promote_stream_markdown(self, w):
            """流式正文打完后升级为 Markdown 富文本（E1）——流式路径下 _display_response
            不再重发整段正文，若这里不升级，用户看到的 AI 回复就永远是纯文本。"""
            if getattr(self, "_stream_widget", None) is not w:
                return
            text = getattr(w, "_text", "") or getattr(self, "_stream_buf", "")
            if not text or not text.strip():
                return
            try:
                from rich.markdown import Markdown
                w.promote_markdown(Markdown(
                    text, code_theme=self._code_theme(), hyperlinks=False))
            except Exception:
                pass

        def _stream_discard(self):
            """丢掉流式气泡（这一轮其实是工具调用，已流出的正文作废）"""
            w = getattr(self, "_stream_widget", None)
            self._stream_widget = None
            self._stream_buf = ""
            self._stream_discarded = True
            if w is not None:
                self._safe_unmount(w, "rm-stream")

        def _emit_speed_note(self):
            """一轮对话结束后留一行速度小结。

            只在真的流过正文时输出：最后一轮若是工具调用，正文已被作废，
            报这一轮的速度没有意义。token 数带 ≈ 表示按字符估算。
            """
            if getattr(self, "_stream_discarded", False):
                return
            try:
                eng = getattr(self.cli, "current_engine", None)
                snap = eng.speed_snapshot() if eng is not None else None
            except Exception:
                return
            if not snap or snap.get("tokens", 0) < 8:
                return
            mark = "" if snap.get("exact") else "≈"
            parts = [f"用时 {snap['elapsed']:.1f}s"]
            if snap.get("ttft") is not None:
                parts.append(f"首字 {snap['ttft']:.2f}s")
            parts.append(f"输出 {mark}{snap['tokens']} tok")
            if snap.get("tps_avg"):
                parts.append(f"{mark}{snap['tps_avg']:.0f} tok/s")
            if snap.get("think_chars"):
                parts.append(f"含思考 {snap['think_chars']} 字")
            self._add("  " + " · ".join(parts), "msg-dim")

        def _emit_truncation_note(self):
            """回答被 max_tokens 截断时留一行提示。

            独立于速度小结：被截断的轮次常常正文极短（甚至为空），
            速度小结会因为 token 数不足而早退，提示必须能独立显示。
            """
            try:
                eng = getattr(self.cli, "current_engine", None)
                if eng is None:
                    return
                notice = eng.consume_truncation_notice()
            except Exception:
                return
            if notice:
                self._add("  ! " + notice, "msg-warn")

        def _tui_push_thinking(self, text):
            """整段思考（非流式模型 / 正文里剥出的  thinking…</think>）→ 灌进思考块"""
            if text:
                self._tui_thinking_delta(text)

        def _tui_thinking_delta(self, chunk):
            """引擎线程回调：思考增量只入缓冲（UI 侧 66ms 定时器统一 flush）。

            收起态下 flush 帧只改标题里的字数与末尾一句，「流」本身可见，
            又不会把整屏刷掉；用户点一下就地展开看全文。
            """
            if chunk is None or chunk == "":
                return
            try:
                with self._think_pending_lock:
                    self._think_pending.append(str(chunk))
            except Exception:
                pass
            except Exception:
                pass

        def _tui_push(self, msg):
            """线程安全输出桥：cli 任意线程（含孤儿生成线程）的输出 → TUI 渲染。
            持久挂载于 cli.tui_output_callback，任何 print/_output 都不会落到 stdout 花屏。"""
            text = self._ansi_pat.sub('', str(msg))

            def _apply():
                self._remove_typing_indicator()
                self._write_raw(text)

            try:
                self.call_from_thread(_apply)
            except RuntimeError:
                # 已在 UI 线程
                try:
                    self.call_after_refresh(_apply)
                except Exception:
                    pass

        def _write_raw(self, msg):
            # 带 Rich 标记的行（code_editor 的 diff 输出、FC 调用提示等）按样式渲染，
            # 否则 "[white on green] +x [/]" 会原样显示成方括号。
            if "[/]" in msg or "[/ " in msg:
                if self._add_markup(msg):
                    return
            if '\u2705' in msg or 'OK 工具' in msg:
                self._add(f"  {msg}" if not self._tool_folded else f"  ◈ ✓", "msg-tool-ok")
            elif '\u274c' in msg or 'X 工具' in msg or '错误' in msg:
                self._add(f"  {msg}" if not self._tool_folded else f"  ◈ ✗", "msg-tool-err")
            elif '\U0001f916' in msg:
                # 流式已经把内容贴出来了：撤掉实时气泡，交给正式渲染（带 markdown/代码块）
                if getattr(self, "_stream_widget", None) is not None:
                    w = self._stream_widget
                    self._stream_widget = None
                    self._stream_buf = ""
                    self._safe_unmount(w, "rm-stream")
                self._ai_msg(msg.replace('\U0001f916', '', 1).replace('(续)', '', 1).strip())
            elif '工具' in msg and ('调用' in msg or '执行' in msg):
                if self._tool_folded:
                    return  # 折叠模式下吞掉工具流水行，只留结果标记
                self._add(f"  {msg}", "msg-tool-ok")
            else:
                self._add(f"  {msg}", "msg-ai")

        # ── 动作 ──

        def action_clear(self):
            self.run_worker(self._clear_chat_area(), exclusive=True, group="clear-chat")

        async def _clear_chat_area(self):
            """安全清空消息区（await remove_children；未等待的移除会堵死消息泵）"""
            try:
                await self.query_one("#chat-scroll").remove_children()
            except Exception:
                pass
            self._enter_home()

        def action_new_chat(self):
            self.cli.shared_conversation_history.clear()
            self.action_clear()
            self._system("已开始新对话")

        def action_toggle_sidebar(self):
            """F1 呼出/收起左栏：宽屏切显隐，W<80 切浮层抽屉（D2 持久化）。"""
            self.sidebar_visible = not self.sidebar_visible
            self.prefs.set("sidebar_visible", bool(self.sidebar_visible))
            self._apply_responsive()
            if self.sidebar_visible:
                self._update_sidebar()

        # ═══════════════════════════════════════════════════════════
        #  控制面交互骨架（GUI 感 / 点击+键盘双通道 / 主题开放）
        # ═══════════════════════════════════════════════════════════

        @staticmethod
        def _is_dark_color(color_str: str) -> bool:
            """根据背景色亮度判断深色/浅色主题，解析失败默认深色。"""
            s = str(color_str or "").strip()
            r = g = b = 0
            try:
                if s.startswith("#"):
                    hx = s[1:]
                    if len(hx) == 3:
                        r, g, b = (int(c * 2, 16) for c in hx)
                    elif len(hx) == 6:
                        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
                    else:
                        return True
                else:
                    m = re.match(r"^rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$", s, re.IGNORECASE)
                    if not m:
                        return True
                    r, g, b = (int(x) for x in m.groups())
                luma = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
                return luma < 0.5
            except Exception:
                return True

        def _current_theme_display_name(self) -> str:
            """把内部 Textual theme 名（ASCII slug 或内置名）还原为用户可读显示名。"""
            cur = getattr(self, "theme", "obsidian") or "obsidian"
            return getattr(self, "_theme_slug_to_name", {}).get(cur, cur)

        def _apply_user_theme_registration(self):
            """把 A 结构化 JSON 与 B Textual CSS 用户主题统一注册为 Textual Theme。

            所有自定义主题用合法且唯一的 ASCII slug 注册，缺省变量继承内置 obsidian 兜底，
            同时维护 显示名 ↔ 内部 slug 双向映射。
            """
            reg = getattr(self, "_user_themes", None)
            if reg is None:
                return
            self._theme_name_to_slug = {}
            self._theme_slug_to_name = {}
            base_vars = {k: v for k, v in _THEME_SPECS["obsidian"].items() if k != "logo-grad"}
            for t in reg.list():
                if t.kind not in ("structured", "css"):
                    continue
                merged = dict(base_vars)
                raw_data = dict(t.data or {})
                for k, v in raw_data.items():
                    if k in ("font", "font-size", "spacing", "radius"):
                        continue
                    key = "accent2" if k == "accent-2" else k
                    merged[key] = v
                # 关联语义色在用户未显式指定时保持视觉协调
                if "accent" in raw_data and "border-focus" not in raw_data:
                    merged["border-focus"] = merged["accent"]
                if "text" in raw_data and "ai" not in raw_data:
                    merged["ai"] = merged["text"]
                slug = t.slug
                is_dark = self._is_dark_color(merged.get("bg", "#06080b"))
                try:
                    self.register_theme(Theme(
                        name=slug,
                        primary=merged.get("accent", "#5eead4"),
                        secondary=merged.get("accent2", "#38bdf8"),
                        accent=merged.get("accent", "#5eead4"),
                        background=merged.get("bg", "#06080b"),
                        surface=merged.get("bg-light", "#0a0e14"),
                        panel=merged.get("bg-light", "#0a0e14"),
                        foreground=merged.get("text", "#c7d5e6"),
                        error=merged.get("error", "#f87171"),
                        warning=merged.get("warning", "#fbbf24"),
                        success=merged.get("success", "#4ade80"),
                        dark=is_dark,
                        variables=merged,
                    ))
                    self._theme_name_to_slug[t.name] = slug
                    self._theme_slug_to_name[slug] = t.name
                except Exception:
                    pass

        def _apply_user_theme(self, name: str, persist: bool = True) -> bool:
            """统一应用内置主题或 A/B 自定义主题（支持显示名与内部 slug），缺省回落 obsidian。"""
            target = str(name or "").strip() or "obsidian"
            if target in THEME_ORDER:
                self.theme = target
                self._active = dict(self.get_css_variables())
                if persist:
                    self.prefs.set("theme", target)
                return True

            reg = getattr(self, "_user_themes", None)
            t = (reg.get(target) or reg.get_by_slug(target)) if reg else None
            if t is None and reg is not None:
                reg.reload()
                t = reg.get(target) or reg.get_by_slug(target)
                if t is not None:
                    self._apply_user_theme_registration()

            if t is not None:
                if t.slug not in getattr(self, "available_themes", {}):
                    self._apply_user_theme_registration()
                try:
                    self.theme = t.slug
                    self._active = dict(self.get_css_variables())
                    if persist:
                        self.prefs.set("theme", t.name)
                    return True
                except Exception:
                    pass

            # 未知或已删除主题：安全回落 obsidian
            self.theme = "obsidian"
            self._active = dict(self.get_css_variables())
            if persist or str(self.prefs.get("theme", "") or "") == target:
                self.prefs.set("theme", "obsidian")
            return False

        def _close_other_overlays(self, keep: Optional[str] = None):
            """保证任一时刻最多只有一个覆盖层打开，避免不同 layer 叠加抢焦点。"""
            if keep != "form":
                try:
                    ov = self.query_one("#form-overlay", expect_type=FormOverlay)
                    if ov.is_open():
                        ov.close(None, None, silent=True)
                except Exception:
                    pass
            if keep != "pal":
                try:
                    pal = self.query_one("#pal-overlay", expect_type=CommandPalette)
                    if pal.is_open():
                        pal.close(None, silent=True)
                except Exception:
                    pass
            if keep != "keys":
                try:
                    kov = self.query_one("#keys-overlay")
                    if kov.display:
                        kov.display = False
                        kov.styles.display = "none"
                except Exception:
                    pass

        def _is_any_overlay_open(self) -> bool:
            try:
                if self.query_one("#form-overlay", expect_type=FormOverlay).is_open():
                    return True
            except Exception:
                pass
            try:
                if self.query_one("#pal-overlay", expect_type=CommandPalette).is_open():
                    return True
            except Exception:
                pass
            return self._keys_overlay_open()

        def _update_toast_bar_live(self, text: str):
            """实时刷新底部非模态通知条（不重复写入 ToastCenter 历史，不遮挡输入框）。"""
            if self._is_any_overlay_open():
                return
            try:
                bar = self.query_one("#toast-bar", expect_type=Static)
                bar.update(f"{text[:96]}  [点击/Esc 关闭 · F8 全部]")
                bar.display = True
            except Exception:
                pass

        def _dismiss_toast(self):
            """一键隐藏通知条并清理自动隐藏定时器。"""
            timer = getattr(self, "_toast_timer", None)
            self._toast_timer = None
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
            try:
                bar = self.query_one("#toast-bar", expect_type=Static)
                bar.display = False
                bar.update("")
            except Exception:
                pass

        def action_dismiss_toast(self):
            self._dismiss_toast()

        def _toast(self, text: str, level: str = "info", action: Optional[str] = None,
                   progress: Optional[float] = None, auto_hide: float = 6.0):
            """非模态文字通知（F2），不输出虚假静态百分比，不阻塞输入区，支持定时自动隐藏。"""
            hub = getattr(self, "control_hub", None)
            if hub is None:
                return
            hub.toasts.push(text, level=level, action=action, progress=progress)
            old_timer = getattr(self, "_toast_timer", None)
            self._toast_timer = None
            if old_timer is not None:
                try:
                    old_timer.stop()
                except Exception:
                    pass
            try:
                bar = self.query_one("#toast-bar", expect_type=Static)
                bar.update(f"通知 · {str(text)[:96]}  [点击/Esc 关闭 · F8 全部]")
                if not self._is_any_overlay_open():
                    bar.display = True
            except Exception:
                pass
            if auto_hide and auto_hide > 0 and getattr(self, "is_mounted", False):
                try:
                    self._toast_timer = self.set_timer(auto_hide, self._dismiss_toast)
                except Exception:
                    pass

        def _tick_toast(self):
            hub = getattr(self, "control_hub", None)
            if hub is None:
                return
            try:
                bar = self.query_one("#toast-bar", expect_type=Static)
                if not hub.toasts.list(1):
                    bar.display = False
            except Exception:
                pass

        def on_click(self, event):
            """点击底部 #toast-bar 一键关闭通知条。"""
            wid = (getattr(getattr(event, "widget", None), "id", None)
                   or getattr(getattr(event, "control", None), "id", None))
            if wid == "toast-bar":
                event.prevent_default()
                event.stop()
                self._dismiss_toast()

        def _open_onboarding_step(self, step: int, reset: bool = False):
            """F3 多步骤首启向导（复用 FormOverlay，不使用 ModalScreen）。"""
            hub = getattr(self, "control_hub", None)
            if hub is None:
                return
            if reset or not isinstance(getattr(self, "_onboarding_state", None), dict):
                _models, cur_model, _themes, cur_theme = hub.onboarding_candidates()
                self._onboarding_state = {"model": cur_model, "theme": cur_theme}
            spec = hub.onboarding_step_spec(step, self._onboarding_state)
            try:
                pal = self.query_one("#pal-overlay", expect_type=CommandPalette)
                if pal.is_open():
                    pal.close(None)
            except Exception:
                pass
            try:
                self.query_one("#form-overlay", expect_type=FormOverlay).open(
                    spec, lambda vals, act: self._on_onboarding_step(step, vals, act))
            except Exception as e:
                self._error(f"打开首启向导失败: {e}")

        def _apply_onboarding_model(self, chosen_model: str) -> bool:
            """通过已有模型设置接口切换并持久化默认模型（绝不发明落盘格式或碰真实密钥）。"""
            name = (chosen_model or "").strip()
            if not name:
                return False
            eng = getattr(self.cli, "current_engine", None)
            try:
                if eng is not None and hasattr(eng, "set_registry_model") and eng.set_registry_model(name):
                    return True
            except Exception:
                pass
            try:
                from . import model_registry
                if model_registry.get_model(name) is not None and model_registry.set_current(name):
                    return True
            except Exception:
                pass
            try:
                if self.bridge.switch_engine(name):
                    return True
            except Exception:
                pass
            return False

        def _on_onboarding_step(self, step: int, values: Optional[Dict[str, str]],
                                action: Optional[str]):
            hub = getattr(self, "control_hub", None)
            if hub is None:
                return
            models, cur_model, themes, cur_theme = hub.onboarding_candidates()
            state = dict(getattr(self, "_onboarding_state", None)
                         or {"model": cur_model, "theme": cur_theme})
            if isinstance(values, dict):
                if step == 2:
                    state["model"] = hub.resolve_onboarding_choice(
                        values.get("model", ""), models, state.get("model") or cur_model)
                elif step == 3:
                    state["theme"] = hub.resolve_onboarding_choice(
                        values.get("theme", ""), themes, state.get("theme") or cur_theme)
            self._onboarding_state = state

            if action in ("cancel", "skip", None):
                self.prefs.set("onboarded", True)
                self._onboarding_state = None
                self._toast("已跳过首启向导（随时可输入 /setup 重新进入）", "info")
                return
            if action in ("prev", "back"):
                self._open_onboarding_step(max(1, step - 1), reset=False)
                return
            if step < 4 and action in ("next", "submit"):
                self._open_onboarding_step(step + 1, reset=False)
                return

            # 第 4 步完成：应用并持久化所选主题与模型，标记 onboarded=True
            chosen_theme = state.get("theme") or "obsidian"
            chosen_model = (state.get("model") or "").strip()
            self._apply_user_theme(chosen_theme, persist=True)
            if chosen_model:
                self._apply_onboarding_model(chosen_model)
            self.prefs.set("onboarded", True)
            self._onboarding_state = None
            try:
                self._update_header()
                self._update_footer()
                self._update_sidebar()
            except Exception:
                pass
            disp_theme = self._current_theme_display_name()
            self._toast(f"首启向导完成：模型 {chosen_model or '默认'} · 主题 {disp_theme}", "success")

        def open_control(self, panel_id: str):
            """统一控制面入口：列表型复用 CommandPalette，表单/向导/确认走 FormOverlay。"""
            hub = getattr(self, "control_hub", None)
            if hub is None:
                return
            gui_map = {
                "gui-sidebar": "toggle_sidebar", "gui-inspector": "toggle_inspector",
                "gui-hub": "main", "gui-sessions": "sessions", "gui-remote": "remote_bridge",
                "gui-model": "model_panel", "gui-theme": "themes", "gui-toasts": "toasts",
            }
            if panel_id in gui_map:
                panel_id = gui_map[panel_id]
            if panel_id == "onboarding":
                self._open_onboarding_step(1, reset=True)
                return
            if panel_id == "palette":
                self.action_command_palette()
                return
            if panel_id == "toggle_sidebar":
                self.action_toggle_sidebar()
                return
            if panel_id == "toggle_inspector":
                self.action_toggle_inspector()
                return
            if panel_id == "workspace_new":
                self.open_control("workspaces")
                self._system("新建工作区：请在输入框输入 /chat new <目录路径>")
                return

            spec = hub.form_spec(panel_id)
            if spec is not None:
                try:
                    self.query_one("#form-overlay", expect_type=FormOverlay).open(
                        spec, lambda vals, action: self._on_form_done(panel_id, vals, action))
                except Exception as e:
                    self._error(f"打开表单失败: {e}")
                return

            items = hub.list_items(panel_id)
            if not items:
                self._system(f"面板 {panel_id} 暂无可显示项")
                return
            pal = self.query_one(CommandPalette)
            if pal.is_open():
                pal.close(None, silent=True)
            pkeys = {}
            pguards = {}
            for key, fn in hub.panel_keys(panel_id).items():
                def _mk(f=fn):
                    def _cb(cur):
                        self._on_panel_shortcut(panel_id, f(cur))
                    return _cb
                def _mg(f=fn):
                    def _gd(cur):
                        return f(cur) is not None
                    return _gd
                pkeys[key] = _mk()
                pguards[key] = _mg()
            pal.open(items, lambda pick: self._on_panel_pick(panel_id, pick),
                     title=panel_id, keys=pkeys, key_guards=pguards,
                     placeholder="搜索 / ↑↓ 选择 / Enter 执行 / 点击行直达…",
                     hint="↑↓ 或点击选择 · Enter 执行 · R 重命名 / D 删除 · Esc 关闭")

        def _on_panel_pick(self, panel_id: str, pick):
            hub = getattr(self, "control_hub", None)
            if not pick or hub is None:
                return
            label, desc, kind, payload = pick[:4]
            if kind == "sep" or kind == "msg":
                self.open_control(panel_id)
                return
            if panel_id == "main" and kind == "panel":
                self.open_control(payload)
                return
            if panel_id == "main" and kind == "act":
                self.open_control(payload)
                return
            if kind == "act" and payload == "toasts_clear":
                hub.toasts.clear()
                self._dismiss_toast()
                return
            if kind == "theme":
                ok = self._apply_user_theme(payload, persist=True)
                msg = (f"主题已切换：{self._current_theme_display_name()}"
                       if ok else f"未找到主题：{payload}（已回落 obsidian）")
                self._system(msg)
                self._toast(msg, "success" if ok else "warn", "themes")
                return
            if kind == "model":
                self._switch_model(payload)
                self._toast(f"已切换模型：{payload}", "success", "model_panel")
                return
            if kind == "session":
                self._tui_resume(payload)
                self._toast(f"已恢复会话：{payload}", "info", "sessions")
                return
            if kind == "workspace":
                self._tui_chat(payload)
                self._toast(f"已切换工作区：{payload}", "info", "workspaces")
                return
            msg, nxt = hub.act(panel_id, kind, payload)
            if msg:
                self._system(msg)
                self._toast(msg, "success" if "失败" not in msg else "error", nxt)
            if nxt:
                self.open_control(nxt)

        def _on_panel_shortcut(self, panel_id: str, spec_tuple):
            """面板内 R/D 快捷键：重命名表单或 F4 确认框（仅真不可逆项）。"""
            if not spec_tuple:
                return
            kind, payload = spec_tuple
            hub = getattr(self, "control_hub", None)
            if hub is None:
                return
            if kind == "session_rename":
                spec = hub.rename_spec(payload)
                spec.hidden = {"id": payload}
            else:
                spec = hub.confirm_spec(kind, payload)
            if spec is None:
                return
            try:
                self.query_one("#form-overlay", expect_type=FormOverlay).open(
                    spec, lambda vals, action: self._on_form_done(spec.name, vals, action))
            except Exception as e:
                self._error(f"打开操作失败: {e}")

        def _on_form_done(self, panel_id: str, values, action):
            hub = getattr(self, "control_hub", None)
            if hub is None or values is None or action == "cancel":
                return
            deleted_name = (
                unicodedata.normalize("NFC", (values.get("payload") or "").strip())
                if panel_id == "confirm_delete_theme" else ""
            )
            reg = getattr(self, "_user_themes", None)
            deleted_theme = ((reg.get(deleted_name) or reg.get_by_slug(deleted_name))
                             if (deleted_name and reg is not None) else None)
            canonical_name = deleted_theme.name if deleted_theme is not None else deleted_name
            deleted_slug = (deleted_theme.slug if deleted_theme is not None
                            else self._theme_name_to_slug.get(deleted_name))
            cur_disp = unicodedata.normalize("NFC", self._current_theme_display_name())
            pref_theme = unicodedata.normalize("NFC", str(self.prefs.get("theme", "") or ""))
            was_active_theme = bool(deleted_name) and (
                cur_disp in (deleted_name, canonical_name)
                or pref_theme in (deleted_name, canonical_name)
                or self.theme == deleted_name
                or (deleted_slug is not None and self.theme == deleted_slug)
            )

            msg = hub.submit(panel_id, values, action or "submit")
            if msg:
                self._system(msg)
                is_err = any(k in msg for k in ("失败", "错误", "拒绝", "不能", "缺少", "不支持", "非法", "超过", "为空"))
                self._toast(msg, "error" if is_err else "success")
            if action in ("submit", "confirm_ok", "bridge_start", "bridge_stop"):
                if panel_id in ("theme_import_json", "theme_import_css"):
                    if getattr(self, "_user_themes", None) is not None:
                        self._user_themes.reload()
                    self._apply_user_theme_registration()
                    imported_name = (values.get("name") or "").strip()
                    if "已导入" in msg and imported_name:
                        self._apply_user_theme(imported_name, persist=True)
                elif panel_id == "confirm_delete_theme":
                    if "已删除主题" in msg:
                        if was_active_theme:
                            self.theme = "obsidian"
                            self._active = dict(self.get_css_variables())
                            self.prefs.set("theme", "obsidian")
                        if deleted_slug and hasattr(self, "unregister_theme"):
                            try:
                                self.unregister_theme(deleted_slug)
                            except Exception:
                                pass
                        if getattr(self, "_user_themes", None) is not None:
                            self._user_themes.reload()
                        self._apply_user_theme_registration()
                elif panel_id in ("model_form", "remote_bridge"):
                    self._apply_user_theme_registration()
                if panel_id.startswith("confirm_") or panel_id == "session_rename":
                    refresh = {
                        "confirm_delete_session": "sessions",
                        "session_rename": "sessions",
                        "confirm_delete_theme": "themes",
                        "confirm_delete_model": "model_panel",
                        "confirm_clear_history": "sessions",
                    }.get(panel_id)
                    if refresh:
                        self.open_control(refresh)

        def action_control_hub(self):
            """Alt+P：全部功能总览面板。"""
            self.open_control("main")

        def action_theme_panel(self):
            """F7：主题与 TUI 样式面板。"""
            self.open_control("themes")

        def action_toasts(self):
            """F8：通知与进度中心。"""
            self.open_control("toasts")

        def action_onboarding(self):
            """/setup：多步骤首启向导。"""
            self._open_onboarding_step(1, reset=True)

        def on_button_pressed(self, event):
            """顶栏 GUI 按钮与表单按钮统一入口。"""
            bid = getattr(event.button, "id", None) or ""
            mapping = {
                "gui-sidebar": "toggle_sidebar",
                "gui-inspector": "toggle_inspector",
                "gui-hub": "main",
                "gui-sessions": "sessions",
                "gui-remote": "remote_bridge",
                "gui-model": "model_panel",
                "gui-theme": "themes",
                "gui-toasts": "toasts",
            }
            if bid in mapping:
                event.prevent_default()
                event.stop()
                try:
                    event.button.remove_class("-active")
                except Exception:
                    pass
                self.open_control(mapping[bid])

        def action_toggle_plan(self):
            self._set_plan_mode(not self.plan_mode)
            self._system("PLAN 模式: " + ("开" if self.plan_mode else "关"))

        # ── 三模式环（iflow 同款：智能 → YOLO → 计划，shift+tab / alt+m）──

        MODE_SMART = "智能模式"
        MODE_YOLO = "YOLO模式"
        MODE_PLAN = "计划模式"

        def _mode_name(self) -> str:
            """当前生效模式名（计划 > YOLO > 智能）"""
            if self.bridge.plan_mode():
                return self.MODE_PLAN
            try:
                from .safety import get_safety, MODE_UNRESTRICTED
                if get_safety().mode == MODE_UNRESTRICTED:
                    return self.MODE_YOLO
            except Exception:
                pass
            return self.MODE_SMART

        def _set_mode(self, name: str):
            """切换到一个模式：计划模式复用 plan_mode；YOLO 用 safety 的无限制档"""
            try:
                from .safety import get_safety, MODE_UNRESTRICTED, MODE_NORMAL
                safety = get_safety()
            except Exception:
                safety = None
            if name == self.MODE_PLAN:
                if safety is not None:
                    safety.set_mode(MODE_NORMAL)
                self._set_plan_mode(True)
            elif name == self.MODE_YOLO:
                self._set_plan_mode(False)
                if safety is not None:
                    safety.set_mode(MODE_UNRESTRICTED)
            else:
                self._set_plan_mode(False)
                if safety is not None:
                    safety.set_mode(MODE_NORMAL)
            self._update_footer()

        def action_cycle_mode(self):
            """shift+tab / alt+m：在三个模式间循环（iflow 实测顺序）"""
            order = (self.MODE_SMART, self.MODE_YOLO, self.MODE_PLAN)
            cur = self._mode_name()
            try:
                nxt = order[(order.index(cur) + 1) % len(order)]
            except ValueError:
                nxt = order[0]
            self._set_mode(nxt)
            self._system(f"模式: {nxt}")

        def action_cancel(self):
            if self.is_generating:
                if self._cancel_event is not None:
                    self._cancel_event.set()
                self._cancelled_turn = True
                self._remove_thinking()
                self._remove_typing_indicator()
                self._system("已取消（当前轮结束后停止，输出不入流）")
                self._toast("已取消生成", "warn", auto_hide=4.0)
                self.is_generating = False
                return
            try:
                bar = self.query_one("#toast-bar", expect_type=Static)
                if bar.display:
                    self._dismiss_toast()
            except Exception:
                pass

        # ── leader chord（opencode ctrl+x 前缀体系）──

        def action_leader(self):
            self._leader_pending = True
            self._update_status("ctrl+x: n新会话 c压缩 x导出 q退出 m模型 l会话 ?帮助 esc取消")

        def _keys_overlay_open(self) -> bool:
            try:
                return bool(self.query_one("#keys-overlay").display)
            except Exception:
                return False

        def on_key(self, event):
            """chat 区聚焦时的 chord 键处理（输入框聚焦路径在 VimSendTextArea._on_key）"""
            if self._keys_overlay_open():
                event.prevent_default()
                event.stop()
                if event.key in ("escape", "enter", "space", "f9", "ctrl+g", "q"):
                    self.action_show_keys()
                return
            if self._leader_pending:
                event.prevent_default()
                event.stop()
                self._leader_execute(event.key)

        def _leader_execute(self, key):
            self._leader_pending = False
            table = {
                'n': self.action_new_chat,
                'c': lambda: self._forward_to_cli('/compress'),
                'x': self._export_chat,
                'q': self.exit,
                'm': self.action_command_palette,
                'l': self._tui_sessions,
                '?': self._show_help,
            }
            fn = table.get(key)
            if fn is not None:
                fn()
            else:
                self._system(f"ctrl+x {key}: 未知 chord（n/c/x/q/m/l/?）")
            self._footer_left = "就绪"
            self._update_footer()

        def _export_chat(self):
            """ctrl+x x：导出当前对话为 Markdown"""
            try:
                os.makedirs("chat_history", exist_ok=True)
                from datetime import datetime
                path = os.path.join("chat_history", f"export_{datetime.now():%Y%m%d_%H%M%S}.md")
                lines = []
                for m in self.bridge.history():
                    if isinstance(m, dict):
                        lines.append(f"## {m.get('role', '?')}\n\n{m.get('content', '')}\n")
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines))
                self._system(f"对话已导出: {os.path.abspath(path)}")
            except Exception as e:
                self._error(f"导出失败: {e}")

        # ── Vim 风格：聊天区滚动 / 聚焦切换 ──
        def _user_input(self):
            return self.query_one("#user-input")

        def _chat_scroll(self):
            return self.query_one("#chat-scroll")

        def action_toggle_focus(self):
            """Ctrl+Space：在输入框与聊天区之间切换焦点。"""
            ta = self._user_input()
            if ta.has_focus:
                self.screen.set_focus(None)
            else:
                ta.focus()
                if getattr(ta, "vim_enabled", False):
                    ta.vim.mode = "INSERT"
                self._update_vim_mode_display()

        def action_focus_insert(self):
            """i：输入框未聚焦时聚焦并进入 INSERT（模仿 vim 按 i 开始输入）。"""
            ta = self._user_input()
            if ta.has_focus:
                return
            ta.focus()
            if getattr(ta, "vim_enabled", False):
                ta.vim.mode = "INSERT"
            self._update_vim_mode_display()

        def _guard_chat(self):
            """聊天导航仅在输入框未聚焦时生效，避免与输入冲突。"""
            return self._user_input().has_focus

        def action_chat_down(self):
            if self._guard_chat():
                return
            self._chat_scroll().scroll_relative(y=3)

        def action_chat_up(self):
            if self._guard_chat():
                return
            self._chat_scroll().scroll_relative(y=-3)

        def action_chat_page_down(self):
            if self._guard_chat():
                return
            self._chat_scroll().scroll_page_down()

        def action_chat_page_up(self):
            if self._guard_chat():
                return
            self._chat_scroll().scroll_page_up()

        def action_chat_half_down(self):
            if self._guard_chat():
                return
            self._chat_scroll().scroll_relative(y=20)

        def action_chat_half_up(self):
            if self._guard_chat():
                return
            self._chat_scroll().scroll_relative(y=-20)

        def _update_vim_mode_display(self):
            """在输入框下方提示栏显示当前 Vim 模式（opencode 式 -- INSERT -- 标签）。"""
            try:
                hint = self.query_one("#input-hint")
                ta = self._user_input()
            except Exception:
                return
            if not getattr(ta, "vim_enabled", False):
                hint.update("  回车发送 | Shift+回车换行 | Ctrl+L 清屏 | F1 侧栏 | Ctrl+P 面板 | Ctrl+O PLAN")
                return
            # vim 分支末尾附带快捷键提示（虽当前 height:0 隐藏，保持文案正确）
            mode = getattr(getattr(ta, "vim", None), "mode", "INSERT")
            tag = "-- INSERT --" if mode == "INSERT" else "-- NORMAL --"
            hint.update(f"  {tag}  │  Esc 切模式  │  i插入 a追加 o换行  hjkl移动  dd删行 x删字  u撤销")

        def _toggle_vim(self, args=""):
            """ /vim 无参 → 弹选择器；/vim on|off → 直接设定 """
            a = (args or "").strip().lower()
            if not a:
                self._open_vim_picker()
                return
            if a in ("on", "开", "1", "true", "yes"):
                self._set_vim(True)
                return
            if a in ("off", "关", "0", "false", "no"):
                self._set_vim(False)
                return
            ta = self._user_input()
            self._set_vim(not getattr(ta, "vim_enabled", True))

        def _toggle_sound(self, args=""):
            """ /sound 无参 → 弹选择器；/sound on|off → 直接设定 """
            a = (args or "").strip().lower()
            if not a:
                self._open_sound_picker()
                return
            if a in ("on", "开", "1", "true", "yes"):
                self._set_sound(True)
                return
            if a in ("off", "关", "0", "false", "no"):
                self._set_sound(False)
                return
            try:
                from .notify_sound import is_enabled
                self._set_sound(not is_enabled())
            except Exception as e:
                self._error(f"提示音设置失败: {e}")

        def _save_screenshot(self):
            """导出当前 TUI 屏幕截图（SVG）——AI 可据此自验实时渲染（/snapshot）"""
            import os
            out_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".tui_snapshots"
            )
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, "live.svg")
            try:
                svg = self.export_screenshot()
                with open(path, "w", encoding="utf-8") as f:
                    f.write(svg)
                self._system(f"截图已保存: {path}")
            except Exception as e:
                self._error(f"截图失败: {e}")

else:
    # Textual 不可用时的占位类
    class LixTUI:
        """Textual 未安装时的占位类"""
        def __init__(self, *args, **kwargs):
            pass
        def run(self, *args, **kwargs):
            print("TUI 模式不可用：Textual 库未安装")
            print("请运行: pip install textual rich")
