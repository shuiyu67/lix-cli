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

import hashlib
import json
import os
import re
import threading
import time
import unicodedata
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


def themes_dir(data_dir: Optional[str] = None) -> str:
    root = data_dir or os.path.join(str(Path.home()), ".lix")
    return os.path.join(root, "themes")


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
_COLOR_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_COLOR_RGB_RE = re.compile(r"^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$", re.IGNORECASE)
# B Textual CSS 安全隔离：禁 @import / url( / data: / 外部访问 / 脚本 / 全局覆写
CSS_FORBIDDEN = re.compile(
    r"@import|url\s*\(|expression\s*\(|javascript:|data:|file:|"
    r"<\s*script|</|>\s*script|@plugin|@load|screen\s*\{|app\s*\{",
    re.IGNORECASE,
)

# B 类 CSS 白名单颜色变量及别名映射（映射到 Textual Theme / Lix CSS 变量名）
CSS_COLOR_ALIASES: Dict[str, str] = {
    "background": "bg",
    "panel": "bg-light",
    "surface": "bg-light",
    "foreground": "text",
    "primary": "accent",
    "secondary": "accent2",
    "accent-2": "accent2",
}

CSS_ALLOWED_COLOR_VARS = frozenset({
    "bg", "bg-light", "bg-dark", "bg-input",
    "border", "border-focus", "border-strong",
    "text", "text-dim", "text-muted",
    "accent", "accent2",
    "success", "warning", "error",
    "user", "ai", "tool", "tool-err",
    "code-bg", "glow", "thinking", "welcome-accent", "black",
    "cmd", "link", "status", "label", "icon", "faint",
})

_NAME_FORBIDDEN_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_CSS_VAR_DECL_RE = re.compile(r"(?:\$|--)([a-zA-Z][\w-]*)\s*:\s*([^;{}\n]+)\s*;")


def theme_slug(name: str) -> str:
    """将用户主题显示名（支持中文/空格）映射为合法且唯一的 ASCII Textual 主题名。"""
    norm = unicodedata.normalize("NFC", str(name or "").strip())
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    return f"custom-{digest}"


def is_valid_color(val: str) -> bool:
    """严格校验 #RGB / #RRGGBB / rgb(0..255, 0..255, 0..255) 颜色格式。"""
    s = str(val or "").strip()
    if _COLOR_HEX_RE.match(s):
        return True
    m = _COLOR_RGB_RE.match(s)
    if m:
        return all(0 <= int(g) <= 255 for g in m.groups())
    return False


def parse_css_theme_vars(raw: str) -> Dict[str, str]:
    """安全隔离解析 B 类 Textual CSS 中的白名单颜色变量（$var / --var）。

    先于注释剥离前执行危险指令检测；仅提取白名单颜色变量并做 hex/rgb 校验。
    """
    if not isinstance(raw, str):
        raise ValueError("CSS 内容必须为文本")
    hit = CSS_FORBIDDEN.search(raw)
    if hit:
        raise ValueError(f"安全隔离拒绝危险指令: {hit.group(0)[:40]}")
    cleaned = re.sub(r"/\*.*?\*/", "", raw, flags=re.DOTALL)
    hit_cleaned = CSS_FORBIDDEN.search(cleaned)
    if hit_cleaned:
        raise ValueError(f"安全隔离拒绝危险指令: {hit_cleaned.group(0)[:40]}")
    out: Dict[str, str] = {}
    for m in _CSS_VAR_DECL_RE.finditer(cleaned):
        raw_key = m.group(1).lower()
        key = CSS_COLOR_ALIASES.get(raw_key, raw_key)
        if key not in CSS_ALLOWED_COLOR_VARS:
            continue
        val = m.group(2).strip()
        if is_valid_color(val):
            out[key] = val
    return out


@dataclass
class CustomTheme:
    name: str
    kind: str                       # "structured" | "css"
    source: str                     # 文件路径
    data: Dict[str, str] = field(default_factory=dict)
    css: str = ""
    description: str = ""
    slug: str = ""

    def __post_init__(self):
        self.name = unicodedata.normalize("NFC", str(self.name or "").strip())
        if not self.slug:
            self.slug = theme_slug(self.name)


class ThemeRegistry:
    """用户主题导入、校验、持久化。内置三主题永不修改、可被用户主题覆盖名禁止。"""

    def __init__(self, user_dir: Optional[str] = None):
        self.user_dir = user_dir or themes_dir()
        self._themes: Dict[str, CustomTheme] = {}
        self.reload()

    def reload(self) -> Dict[str, CustomTheme]:
        self._themes.clear()
        try:
            os.makedirs(self.user_dir, exist_ok=True)
            for fn in sorted(os.listdir(self.user_dir)):
                path = os.path.join(self.user_dir, fn)
                if not os.path.isfile(path):
                    continue
                if fn.endswith((".json", ".tcss", ".css")):
                    self.import_file(path)
        except Exception:
            pass
        return self._themes

    def list(self) -> List[CustomTheme]:
        return list(self._themes.values())

    def get(self, name: str) -> Optional[CustomTheme]:
        key = unicodedata.normalize("NFC", str(name or "").strip())
        return self._themes.get(key)

    def get_by_slug(self, slug: str) -> Optional[CustomTheme]:
        target = str(slug or "").strip()
        for t in self._themes.values():
            if t.slug == target:
                return t
        return None

    def validate_name(self, name: str) -> Tuple[bool, str]:
        s = unicodedata.normalize("NFC", str(name or "").strip())
        if not s or len(s) > 40:
            return False, "主题名不能为空且长度不超过 40"
        if s.lower() in BUILTIN_THEMES:
            return False, f"不能覆盖内置主题 {s}"
        if s.startswith(".") or ".." in s or _NAME_FORBIDDEN_RE.search(s):
            return False, "主题名不能包含路径分隔符、控制字符或以点开头"
        if not any(ch.isalnum() for ch in s):
            return False, "主题名至少包含一个字母、数字或汉字"
        return True, ""

    def import_file(self, path: str) -> Tuple[bool, str]:
        """导入 .json（A 结构化）或 .tcss/.css（B Textual CSS），返回 (ok, msg)。"""
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            base = unicodedata.normalize("NFC", os.path.basename(path))
            if base.endswith(".json"):
                return self.import_structured(raw, base[:-5], path)
            if base.endswith(".tcss") or base.endswith(".css"):
                return self.import_css(raw, base.rsplit(".", 1)[0], path)
            return False, "仅支持 .json（结构化样式）或 .tcss/.css（Textual CSS）"
        except Exception as e:
            return False, f"读取主题失败: {type(e).__name__}: {str(e)[:120]}"

    def import_structured(self, raw: str, name: str, source: str = "") -> Tuple[bool, str]:
        try:
            obj = json.loads(raw)
        except Exception as e:
            return False, f"JSON 解析失败: {str(e)[:120]}"
        if not isinstance(obj, dict):
            return False, "结构化样式顶层必须是对象"
        name = unicodedata.normalize("NFC", str(name or "").strip())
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
            elif not is_valid_color(s):
                return False, f"变量 {k} 需为 #RGB/#RRGGBB/rgb(r,g,b)，实际: {s[:40]}"
            data[key] = s
        meta = obj.get("meta") or {}
        theme = CustomTheme(name=name, kind="structured", source=source, data=data,
                            description=str(meta.get("description", ""))[:200],
                            slug=theme_slug(name))
        self._themes[name] = theme
        return True, f"已导入结构化主题 {name}（{len(data)} 项）"

    def import_css(self, raw: str, name: str, source: str = "") -> Tuple[bool, str]:
        name = unicodedata.normalize("NFC", str(name or "").strip())
        ok, msg = self.validate_name(name)
        if not ok:
            return False, msg
        if len(raw) > 64 * 1024:
            return False, "CSS 超过 64KB 上限"
        try:
            extracted = parse_css_theme_vars(raw)
        except ValueError as e:
            return False, str(e)
        has_block = ("{" in raw and "}" in raw)
        if not extracted and not has_block:
            return False, "CSS 内容为空或无有效颜色变量/规则块"
        theme = CustomTheme(name=name, kind="css", source=source,
                            data=extracted, css=raw, slug=theme_slug(name))
        self._themes[name] = theme
        return True, f"已导入 Textual CSS 主题 {name}（提取 {len(extracted)} 项颜色变量，隔离校验通过）"

    def save_upload(self, name: str, content: str, kind: str) -> Tuple[bool, str]:
        """把用户粘贴的内容落盘到用户主题目录并导入。"""
        name = unicodedata.normalize("NFC", str(name or "").strip())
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

    def delete(self, name: str) -> Tuple[bool, str]:
        """删除自定义主题文件并刷新缓存；禁止删除内置主题。"""
        key = unicodedata.normalize("NFC", str(name or "").strip())
        if key.lower() in BUILTIN_THEMES:
            return False, f"不能删除内置主题 {key}"
        t = self._themes.get(key) or self.get_by_slug(key)
        if t is None:
            return False, f"删除主题失败：未找到 {key}"
        if t.source and os.path.isfile(t.source):
            try:
                os.remove(t.source)
            except OSError as e:
                return False, f"删除主题失败: {str(e)[:100]}"
        self._themes.pop(t.name, None)
        self.reload()
        return True, f"已删除主题 {t.name}"

    def css_variables(self, name: str) -> Dict[str, str]:
        """将 A/B 自定义主题提取的变量转为 $var 映射；无则空。"""
        t = self.get(name) or self.get_by_slug(name)
        if not t or not t.data:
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
