# -*- coding: utf-8 -*-
"""Lix TUI 控制面交互层（v10.1 交互化改造）。

全部基于 Textual 现有控件与「同屏覆盖层」实现，刻意不使用 ModalScreen
（本机实测 ModalScreen dismiss 的 AwaitRemove 剪枝会堵死消息泵，见 CommandPalette 注释）。

提供：
- ControlOverlay：统一交互面板（列表点选 / 表单 / 向导 / 确认框），点击 + 键盘双通道
- LayoutPrefs：左栏/右栏/面板/命令面板偏好持久化
- ThemeRegistry：A 结构化 JSON 样式 + B Textual CSS 样式的导入、校验、安全隔离
- ToastCenter：非模态通知与进度条数据

不引入任何新依赖，不触碰模型对话流。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ── 布局与偏好持久化 ──────────────────────────────────────────────────────

DEFAULTS: Dict[str, Any] = {
    "sidebar_visible": True,
    "inspector_visible": True,
    "inspector_drawer": False,
    "palette_height": 14,
    "collapsed_panels": [],
    "theme": "obsidian",
    "onboarded": False,
}


def prefs_path(data_dir: Optional[str] = None) -> str:
    root = data_dir or os.path.join(str(Path.home()), ".lix")
    return os.path.join(root, "tui_prefs.json")


class LayoutPrefs:
    """TUI 布局与交互偏好，落盘 JSON，读写失败不阻断启动。"""

    def __init__(self, path: Optional[str] = None):
        self.path = path or prefs_path()
        self.data: Dict[str, Any] = dict(DEFAULTS)
        self.load()

    def load(self) -> Dict[str, Any]:
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    obj = json.load(f)
                if isinstance(obj, dict):
                    for k in DEFAULTS:
                        if k in obj:
                            self.data[k] = obj[k]
        except Exception:
            pass
        return self.data

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, DEFAULTS.get(key, default))

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
        self.save()

    def save(self) -> bool:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
            return True
        except Exception:
            return False


# ── 通知与进度中心 ────────────────────────────────────────────────────────

@dataclass
class Toast:
    id: str
    text: str
    level: str = "info"          # info | success | warn | error
    created: float = field(default_factory=time.time)
    action: Optional[str] = None  # 可点击跳转的控制面板名
    progress: Optional[float] = None  # 0..100，None 表示非进度提示


class ToastCenter:
    """线程安全的非模态通知 + 进度中心，环形保留最近 30 条。"""

    def __init__(self, max_items: int = 30):
        self.max_items = max_items
        self._items: List[Toast] = []
        self._seq = 0
        self._lock = threading.Lock()

    def push(self, text: str, level: str = "info",
             action: Optional[str] = None, progress: Optional[float] = None) -> Toast:
        with self._lock:
            self._seq += 1
            t = Toast(id=f"t-{self._seq}", text=str(text)[:240], level=level,
                      action=action, progress=progress)
            self._items.append(t)
            if len(self._items) > self.max_items:
                self._items = self._items[-self.max_items:]
            return t

    def list(self, limit: int = 5) -> List[Toast]:
        with self._lock:
            return list(self._items[-max(1, limit):])

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


# ── 面板数据模型 ──────────────────────────────────────────────────────────

@dataclass
class PanelItem:
    key: str
    title: str
    detail: str = ""
    meta: Any = None


@dataclass
class PanelField:
    name: str
    label: str
    value: str = ""
    placeholder: str = ""
    required: bool = False
    secret: bool = False
    choices: Optional[List[str]] = None   # 有 choices 时渲染为 Select


@dataclass
class PanelSpec:
    """统一面板规格：list / form / wizard / confirm 四种形态。"""
    name: str
    title: str
    kind: str = "list"                    # list | form | wizard | confirm
    subtitle: str = ""
    items: List[PanelItem] = field(default_factory=list)
    fields: List[PanelField] = field(default_factory=list)
    actions: List[Tuple[str, str]] = field(default_factory=list)  # (按键/按钮标签, action_id)
    confirm_text: str = ""
    hidden: Dict[str, str] = field(default_factory=dict)
    on_submit: Optional[Callable[[Any], Any]] = None
    on_action: Optional[Callable[[str, Any], Any]] = None


# ── 主题开放（A 结构化 JSON + B Textual CSS）──────────────────────────────

BUILTIN_THEMES = ("obsidian", "amber", "paper")

# A 结构化样式允许的全部维度（只能取这些键，杜绝任意注入）
STRUCTURED_KEYS = frozenset({
    "bg", "bg-light", "bg-dark", "border", "border-strong",
    "text", "text-muted", "text-dim", "accent", "accent-2",
    "success", "warning", "error", "label", "faint",
    "font", "font-size", "spacing", "radius",
})

COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?$|^rgb\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\)$")
# B Textual CSS 安全隔离：禁 @import / url( / 外部访问 / 危险指令
CSS_FORBIDDEN = re.compile(
    r"@import|url\s*\(|expression\s*\(|javascript:|file:|</|>\s*script|"
    r"@plugin|@load|screen\s*\{|app\s*\{", re.IGNORECASE)


@dataclass
class CustomTheme:
    name: str
    kind: str                       # "structured" | "css"
    source: str                     # 文件路径
    data: Dict[str, str] = field(default_factory=dict)
    css: str = ""
    description: str = ""


class ThemeRegistry:
    """用户主题导入、校验、持久化。内置三主题永不修改、可被用户主题覆盖名禁止。"""

    def __init__(self, user_dir: Optional[str] = None):
        self.user_dir = user_dir or os.path.join(str(Path.home()), ".lix", "themes")
        self._themes: Dict[str, CustomTheme] = {}
        self.reload()

    def reload(self) -> Dict[str, CustomTheme]:
        self._themes.clear()
        try:
            os.makedirs(self.user_dir, exist_ok=True)
            for fn in sorted(os.listdir(self.user_dir)):
                path = os.path.join(self.user_dir, fn)
                if fn.endswith(".json"):
                    self.import_file(path)
                elif fn.endswith(".tcss"):
                    self.import_file(path)
        except Exception:
            pass
        return self._themes

    def list(self) -> List[CustomTheme]:
        return list(self._themes.values())

    def get(self, name: str) -> Optional[CustomTheme]:
        return self._themes.get(name)

    def validate_name(self, name: str) -> Tuple[bool, str]:
        if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,40}", name):
            return False, "主题名只能含字母/数字/_/./-，长度 1~41"
        if name in BUILTIN_THEMES:
            return False, f"不能覆盖内置主题 {name}"
        return True, ""

    def import_file(self, path: str) -> Tuple[bool, str]:
        """导入 .json（A 结构化）或 .tcss（B Textual CSS），返回 (ok, msg)。"""
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            if path.endswith(".json"):
                return self.import_structured(raw, os.path.basename(path)[:-5], path)
            if path.endswith(".tcss") or path.endswith(".css"):
                return self.import_css(raw, os.path.basename(path).rsplit(".", 1)[0], path)
            return False, "仅支持 .json（结构化样式）或 .tcss（Textual CSS）"
        except Exception as e:
            return False, f"读取主题失败: {type(e).__name__}: {str(e)[:120]}"

    def import_structured(self, raw: str, name: str, source: str = "") -> Tuple[bool, str]:
        try:
            obj = json.loads(raw)
        except Exception as e:
            return False, f"JSON 解析失败: {str(e)[:120]}"
        if not isinstance(obj, dict):
            return False, "结构化样式顶层必须是对象"
        ok, msg = self.validate_name(name)
        if not ok:
            return False, msg
        palette = obj.get("colors") or obj.get("variables") or {}
        if not isinstance(palette, dict) or not palette:
            return False, "缺少 colors 色板对象"
        data: Dict[str, str] = {}
        for k, v in palette.items():
            key = k.lstrip("$").lower()
            if key not in STRUCTURED_KEYS:
                return False, f"不支持的样式变量: {k}（允许: {', '.join(sorted(STRUCTURED_KEYS))}）"
            s = str(v).strip()
            if key in ("font", "font-size", "spacing", "radius"):
                if not s or len(s) > 80:
                    return False, f"变量 {k} 取值非法"
            elif not COLOR_RE.match(s):
                return False, f"变量 {k} 需为 #RGB/#RRGGBB/rgb(r,g,b)，实际: {s[:40]}"
            data[key] = s
        meta = obj.get("meta") or {}
        theme = CustomTheme(name=name, kind="structured", source=source, data=data,
                            description=str(meta.get("description", ""))[:200])
        self._themes[name] = theme
        return True, f"已导入结构化主题 {name}（{len(data)} 项）"

    def import_css(self, raw: str, name: str, source: str = "") -> Tuple[bool, str]:
        ok, msg = self.validate_name(name)
        if not ok:
            return False, msg
        if len(raw) > 64 * 1024:
            return False, "CSS 超过 64KB 上限"
        hit = CSS_FORBIDDEN.search(raw)
        if hit:
            return False, f"安全隔离拒绝危险指令: {hit.group(0)[:40]}"
        if "{" not in raw or "}" not in raw:
            return False, "CSS 内容为空或无规则块"
        # 仅允许 SCREEN/CSS 变量及控件样式选择器，禁止全局 App/Screen 覆写
        theme = CustomTheme(name=name, kind="css", source=source, css=raw)
        self._themes[name] = theme
        return True, f"已导入 Textual CSS 主题 {name}（{len(raw)} 字节，隔离校验通过）"

    def save_upload(self, name: str, content: str, kind: str) -> Tuple[bool, str]:
        """把用户粘贴的内容落盘到用户主题目录并导入。"""
        ext = ".tcss" if kind == "css" else ".json"
        ok, msg = (self.import_css(content, name) if kind == "css"
                   else self.import_structured(content, name))
        if not ok:
            return False, msg
        try:
            os.makedirs(self.user_dir, exist_ok=True)
            path = os.path.join(self.user_dir, name + ext)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            if name in self._themes:
                self._themes[name].source = path
        except Exception as e:
            return False, f"主题已临时加载但保存失败: {str(e)[:80]}"
        return True, msg

    def css_variables(self, name: str) -> Dict[str, str]:
        """A 结构化主题转为 Textual 变量表；无则空。"""
        t = self._themes.get(name)
        if not t or t.kind != "structured":
            return {}
        return {("$" + k if not k.startswith("$") else k): v for k, v in t.data.items()}


# ── GUI 感：命令注册表（供顶栏与命令面板统一消费）──────────────────────────

GUI_ACTIONS: List[Tuple[str, str, str]] = [
    # (显示名, 面板/动作 ID, 快捷键说明)
    ("会话管理", "sessions", "3 / Ctrl+P"),
    ("连接手机 APK", "remote_bridge", "/remote bridge"),
    ("模型配置", "model_form", "/model add"),
    ("Team Agent", "team", "/team"),
    ("多端互联", "link", "/link"),
    ("状态与预算", "status", "4"),
    ("插件管理", "plugins", "/plugin"),
    ("主题与样式", "themes", "F5 / /theme"),
    ("通知中心", "toasts", "F8"),
    ("首启向导", "onboarding", "/setup"),
    ("命令面板", "palette", "Ctrl+P"),
    ("切换左栏", "toggle_sidebar", "F1"),
    ("切换右栏", "toggle_inspector", "F6"),
]

DESTRUCTIVE_IDS = frozenset({
    "clear_history", "delete_session", "reset_config", "delete_node",
    "clear_files", "delete_theme", "clear_memory",
})
