# -*- coding: utf-8 -*-
"""Lix TUI 控制面统一路由（点击 + 键盘双通道，全部命令向后兼容）。

每个控制面提供两种入口：
1. 旧斜杠命令（/remote /model /team /link /resume /chat /theme /setup /plugin /budget）
   → 触发对应交互面板（兼容老习惯）
2. 顶栏 / 命令面板 / 快捷键 → 直接打开对应面板

列表型面板复用 CommandPalette（成熟键盘导航 + 新增点击通道），
表单/向导/确认型面板走 FormOverlay。
"""
from __future__ import annotations

import os
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .tui_controls import (BUILTIN_THEMES, DESTRUCTIVE_IDS, GUI_ACTIONS,
                           PanelField, PanelSpec, ThemeRegistry, ToastCenter)


def _fmt_time(ts: str) -> str:
    return (ts or "")[-8:] if len(str(ts or "")) >= 8 else str(ts or "")


class ControlHub:
    """控制面数据与动作中枢。app 为 LixTUI 实例（可为测试桩）。"""

    def __init__(self, app: Any):
        self.app = app
        self.cli = getattr(app, "cli", None) or (
            app if hasattr(app, "session_manager") or hasattr(app, "liugin_commands") else None)
        self.toasts = ToastCenter()
        self._pending_confirm: Optional[Callable[[], None]] = None
        self._bridge_token: str = ""

    # ── 命令 -> 面板映射（兼容保留旧命令）──
    COMMAND_TO_PANEL = {
        "remote": "remote_bridge",
        "model": "model_panel",
        "team": "team",
        "link": "link",
        "resume": "sessions",
        "chat": "workspaces",
        "theme": "themes",
        "setup": "onboarding",
        "plugin": "plugins",
        "budget": "status",
        "toasts": "toasts",
    }

    # ── 主菜单（命令面板 / 顶栏共用）──
    def main_items(self) -> List[tuple]:
        return [
            (name, f"打开{pid} · {hint}", "panel", pid, hint)
            for name, pid, hint in GUI_ACTIONS
        ]

    # ── 列表型面板 ────────────────────────────────────────────────────────
    def list_items(self, panel_id: str) -> List[tuple]:
        fn = getattr(self, f"_items_{panel_id}", None)
        if callable(fn):
            try:
                return list(fn())
            except Exception as e:
                return [("错误", str(e)[:120], "msg", "", "")]
        if panel_id == "main":
            return self.main_items()
        return []

    def _items_main(self):
        return self.main_items()

    def _items_sessions(self):
        """WorkBuddy 式会话管理：工作区绑定 + 时间倒序 + 完整生命周期操作。"""
        items = [
            ("＋ 新建会话", "开始一个全新对话（当前工作区）", "act", "session_new", "快捷键 Ctrl+N"),
            ("↻ 刷新列表", "重新读取当前工作区会话库", "act", "session_refresh", ""),
        ]
        sm = getattr(self.cli, "session_manager", None)
        workdir = getattr(self.cli, "chat_history_dir", "") or ""
        if sm is None:
            items.append(("(会话库未就绪)", workdir, "msg", "", ""))
            return items
        try:
            sessions = sm.list_sessions()
        except Exception:
            sessions = []
        items.append((f"── 当前工作区会话 ({len(sessions)}) ──", workdir, "sep", "", ""))
        for s in sessions[:60]:
            title = (s.title or s.id)[:38]
            count = getattr(s, "msg_count", len(getattr(s, "messages", None) or []))
            meta = f"{_fmt_time(s.updated_at)} · {s.engine or '-'}/{s.model or '-'} · {count} 条"
            items.append((title, meta, "session", s.id,
                          f"ID {s.id} · 创建 {s.created_at} · 更新 {s.updated_at} · 工作区 {workdir}\n"
                          "Enter 恢复 · R 重命名 · D 删除"))
        return items

    def _items_workspaces(self):
        fmt = getattr(self.cli, "format_workspace_list", None)
        wm = getattr(self.cli, "workspace_manager", None)
        items = [("＋ 新建工作区", "输入目录路径创建新工作区", "act", "workspace_new", "")]
        if wm is not None:
            try:
                for i, r in enumerate(wm.list_workspaces(), 1):
                    items.append((r["path"],
                                  f"{r.get('sessions', 0)} 会话 · {r.get('last_active', '')[-8:]}",
                                  "workspace", r["path"], "Enter 切换工作区"))
            except Exception:
                pass
        return items

    def _items_model_panel(self):
        items = [
            ("＋ 添加模型", "表单填写名称/地址/密钥/模型名，保存即生效", "form", "model_form",
             "对应 /model add，但不必记参数顺序"),
            ("⟳ 测试当前模型", "连通性测试", "act", "model_test", ""),
            ("→ 返回会话", "", "act", "close", ""),
        ]
        try:
            from . import model_registry
            models, current = model_registry.list_models()
            for m in models:
                mark = "● " if m.get("name") == current else "○ "
                items.append((mark + str(m.get("name")), str(m.get("base_url", ""))[:60],
                              "model", str(m.get("name")), "Enter 切换为此模型 · D 删除"))
        except Exception as e:
            items.append(("(读取失败)", str(e)[:80], "msg", "", ""))
        return items

    def _items_team(self):
        p = getattr(self.cli, "team_agent", None)
        state = getattr(getattr(p, "state", None), "state", "DISABLED")
        items = [
            ("◉ 开启并探测 Team", "运行四维探测，列出健康模型", "act", "team_on", ""),
            ("↻ 重新探测", "刷新健康/能力/延迟/成本", "act", "team_probe", ""),
            ("✎ 生成 plan 草稿", "默认两角色草稿，确认后分派", "act", "team_plan", ""),
            ("✓ 确认并分派", "按 plan 执行 DAG 分派", "act", "team_confirm", ""),
            ("◼ 关闭 Team", "销毁全部角色引擎，回单模型", "act", "team_off", ""),
            ("── 当前状态 ──", f"状态 {state}", "sep", "", ""),
        ]
        for r in (getattr(p, "probe_results", None) or [])[:20]:
            items.append((f"{'✓' if r.health == 'healthy' else '✗'} {r.name}",
                          f"健康={r.health} 延迟={r.latency_ms.get('total')}ms",
                          "team_model", r.name, "Enter 选中此模型加入 role"))
        return items

    def _items_link(self):
        items = [
            ("◉ 启动本地节点", "直连/中继模式启动 Lix Link 节点", "form", "link_start", ""),
            ("↻ 查看节点与任务", "列出本地已注册对等端与任务", "act", "link_peers", ""),
            ("➤ 派发任务", "向目标设备发送提示词", "form", "link_send", ""),
            ("◼ 停止本地节点", "关闭守护进程", "act", "link_stop", ""),
        ]
        return items

    def _items_status(self):
        bg = getattr(self.cli, "budget_guard", None)
        snap = bg.snapshot() if bg and hasattr(bg, "snapshot") else None
        items = [("── 四级预算 ──", "", "sep", "", "")]
        if snap:
            for name, label in (("session_remaining", "会话"), ("task_remaining", "任务"),
                                ("turn_remaining", "单轮"), ("tool_remaining", "单工具")):
                val = getattr(snap, name, None)
                items.append((label, f"{round(val, 1)}s" if isinstance(val, (int, float)) else "-",
                              "msg", "", ""))
        items.append(("⚙ 设置预算", "填写会话/任务/单轮/单工具秒数", "form", "budget_form", ""))
        items.append(("↻ 刷新状态", "", "act", "status_refresh", ""))
        return items

    def _items_plugins(self):
        mgr = getattr(getattr(self.cli, "liugin_manager", None), "tools", None) or []
        items = [("── 已加载插件/工具 (" + str(len(mgr)) + ") ──", "", "sep", "", "")]
        for t in mgr[:80]:
            items.append((str(t.get("name", "")), str(t.get("description", ""))[:70],
                          "msg", "", str(t.get("description", ""))[:200]))
        return items

    def _theme_registry(self) -> ThemeRegistry:
        reg = getattr(self.app, "_user_themes", None)
        return reg if reg is not None else ThemeRegistry()

    def _items_themes(self):
        reg = self._theme_registry()
        items = []
        for name in BUILTIN_THEMES:
            items.append(("◉ " + name, "内置主题（不可覆盖）", "theme", name, "Enter 立即切换"))
        for t in reg.list():
            items.append(("★ " + t.name,
                          f"用户主题 · {'结构化 JSON' if t.kind == 'structured' else 'Textual CSS'}",
                          "theme", t.name, f"来源 {t.source} · Enter 切换 · D 删除"))
        items.append(("＋ 导入结构化主题 (JSON)", "普通用户：色板+字体/间距/控件", "form", "theme_import_json", ""))
        items.append(("＋ 导入 TUI 样式 (Textual CSS)", "高级用户：直接定制 TUI，安全隔离", "form", "theme_import_css", ""))
        return items

    def _items_toasts(self):
        items = [("✕ 清空通知", "清空全部通知并关闭通知条", "act", "toasts_clear", "")]
        for t in reversed(self.toasts.list(20)):
            mark = {"info": "·", "success": "✓", "warn": "!", "error": "✗"}.get(t.level, "·")
            items.append((mark + " " + t.text[:60],
                          f"{t.level}" + (f" · 跳转 {t.action}" if t.action else ""),
                          "toast", t.action or "", ""))
        return items

    # ── 面板内快捷键（R 重命名 / D 删除，D 走 F4 确认；按条目类别严格守卫）──
    def panel_keys(self, panel_id: str) -> Dict[str, Callable]:
        if panel_id == "sessions":
            return {
                "r": lambda item: (
                    ("session_rename", item[3])
                    if item and len(item) >= 4 and item[2] == "session" and item[3]
                    else None
                ),
                "d": lambda item: (
                    ("confirm_delete_session", item[3])
                    if item and len(item) >= 4 and item[2] == "session" and item[3]
                    else None
                ),
            }
        if panel_id == "themes":
            return {
                "d": lambda item: (
                    ("confirm_delete_theme", item[3])
                    if item and len(item) >= 4 and item[2] == "theme"
                    and item[3] and str(item[3]).lower() not in BUILTIN_THEMES
                    else None
                ),
            }
        if panel_id == "model_panel":
            return {
                "d": lambda item: (
                    ("confirm_delete_model", item[3])
                    if item and len(item) >= 4 and item[2] == "model" and item[3]
                    else None
                ),
            }
        return {}

    def confirm_spec(self, target: str, payload: str) -> Optional[PanelSpec]:
        """F4：仅真不可逆、会丢数据的操作弹确认框。"""
        names = {
            "confirm_delete_session": ("确认删除会话", f"将永久删除会话 {payload} 及其全部消息，无法恢复。"),
            "confirm_delete_theme": ("确认删除用户主题", f"将永久删除主题 {payload} 的主题文件，无法恢复。"),
            "confirm_delete_model": ("确认删除模型配置", f"将从配置中移除模型 {payload}，密钥需重新填写。"),
            "confirm_clear_history": ("确认清空对话历史", "将清空当前会话全部消息，无法恢复。"),
            "confirm_reset_config": ("确认重置配置", "将重置本地配置，手填的模型与密钥需重新填写。"),
        }
        if target not in names:
            return None
        title, text = names[target]
        return PanelSpec(name=target, title=title, kind="confirm",
                         confirm_text=text, subtitle="Enter 确认 · Esc 取消",
                         hidden={"payload": payload},
                         actions=[("确认", "confirm_ok"), ("取消", "cancel")])

    def rename_spec(self, payload: str) -> PanelSpec:
        return PanelSpec(
            name="session_rename", title="重命名会话", kind="form",
            subtitle=f"会话 ID：{payload}",
            fields=[PanelField("title", "新标题", "", "输入新的会话标题", required=True)],
            actions=[("保存", "submit"), ("取消", "cancel")],
        )

    def _form_session_rename(self):
        return PanelSpec(name="session_rename", title="重命名会话", kind="form",
                         fields=[PanelField("id", "会话 ID", "", required=True),
                                 PanelField("title", "新标题", "", required=True)],
                         actions=[("保存", "submit"), ("取消", "cancel")])

    # ── 表单型面板 ────────────────────────────────────────────────────────
    def form_spec(self, panel_id: str) -> Optional[PanelSpec]:
        fn = getattr(self, f"_form_{panel_id}", None)
        return fn() if callable(fn) else None

    def _form_remote_bridge(self):
        return PanelSpec(
            name="remote_bridge", title="连接手机 APK（Lix Bridge 向导）",
            kind="form",
            subtitle="默认端口 9080，token 至少 8 位；留空自动生成。对应旧命令 /remote bridge",
            fields=[
                PanelField("port", "端口", "9080", "默认 9080", required=True),
                PanelField("token", "连接 token", self._bridge_token or secrets.token_hex(6),
                           "至少 8 位", required=True, secret=False),
            ],
            actions=[("启动桥接", "bridge_start"), ("停止桥接", "bridge_stop"), ("取消", "cancel")],
        )

    def _form_model_form(self):
        return PanelSpec(
            name="model_form", title="添加 / 更新模型",
            kind="form",
            subtitle="对应 /model add；保存即写入配置并生效，密钥不会回显到日志",
            fields=[
                PanelField("name", "显示名称", "", "例如 my-model", required=True),
                PanelField("base_url", "接口地址", "", "https://.../v1", required=True),
                PanelField("api_key", "API Key", "", "可留空（本地模型）", secret=True),
                PanelField("model", "上游模型名", "", "例如 gpt-4o", required=True),
            ],
            actions=[("保存模型", "submit"), ("取消", "cancel")],
        )

    def _form_link_start(self):
        return PanelSpec(
            name="link_start", title="启动 Lix Link 节点",
            kind="form", subtitle="留空中继地址则直连模式",
            fields=[
                PanelField("name", "设备名", "lix-pc", "字母数字", required=True),
                PanelField("server", "中继地址", "", "ws://host:9294（可选）"),
                PanelField("port", "监听端口", "9295", "直连监听端口"),
            ],
            actions=[("启动", "submit"), ("取消", "cancel")],
        )

    def _form_link_send(self):
        return PanelSpec(
            name="link_send", title="向设备派发任务",
            kind="form", subtitle="目标设备名 + 提示词",
            fields=[
                PanelField("target", "目标设备", "", "例如 bj-node", required=True),
                PanelField("prompt", "任务提示词", "", "要执行的任务", required=True),
            ],
            actions=[("发送", "submit"), ("取消", "cancel")],
        )

    def _form_budget_form(self):
        return PanelSpec(
            name="budget_form", title="设置四级预算（秒）",
            kind="form", subtitle="0 = 关闭该级；任一级耗尽即确定性收尾",
            fields=[
                PanelField("session", "会话预算", "1800", "0=关闭"),
                PanelField("task", "任务预算", "900", "0=关闭"),
                PanelField("turn", "单轮预算", "120", "0=关闭"),
                PanelField("tool", "单工具预算", "45", "0=关闭"),
            ],
            actions=[("保存", "submit"), ("取消", "cancel")],
        )

    def _form_theme_import_json(self):
        return PanelSpec(
            name="theme_import_json", title="导入结构化主题（JSON）",
            kind="form", subtitle="名称 + JSON 内容；字段校验通过即保存可用",
            fields=[
                PanelField("name", "主题名", "", "字母数字，不能覆盖内置三主题", required=True),
                PanelField("content", "JSON 内容",
                           '{\n  "meta": {"description": "我的主题"},\n  "colors": {\n'
                           '    "bg": "#12141a", "bg-light": "#1b1e27",\n'
                           '    "border": "#333947", "border-strong": "#4a5263",\n'
                           '    "text": "#e6e8ee", "text-muted": "#99a1b3",\n'
                           '    "text-dim": "#6d768a", "accent": "#7aa2f7",\n'
                           '    "success": "#9ece6a", "warning": "#e0af68", "error": "#f7768e"\n  }\n}',
                           "", required=True),
            ],
            actions=[("导入并切换", "submit"), ("取消", "cancel")],
        )

    def _form_theme_import_css(self):
        return PanelSpec(
            name="theme_import_css", title="导入 TUI 样式（Textual CSS）",
            kind="form", subtitle="高级用户专用：安全隔离校验（禁 @import/url/全局覆写）",
            fields=[
                PanelField("name", "样式名", "", "字母数字，不能覆盖内置三主题", required=True),
                PanelField("content", "Textual CSS 内容",
                           "/* 仅控件/变量规则，例如 */\n#app-container { background: $bg; }",
                           "", required=True),
            ],
            actions=[("导入并切换", "submit"), ("取消", "cancel")],
        )

    def onboarding_candidates(self) -> Tuple[List[str], str, List[str], str]:
        """收集首启向导的候选模型与主题，仅读取已有配置，不修改真实密钥。"""
        models: List[str] = []
        current_model = ""
        try:
            eng = getattr(self.cli, "current_engine", None)
            if eng is not None and hasattr(eng, "list_registry_models"):
                m_list, cur = eng.list_registry_models()
                models = [str(m.get("name")) for m in (m_list or []) if isinstance(m, dict) and m.get("name")]
                current_model = str(cur or "")
        except Exception:
            pass
        if not models:
            try:
                from . import model_registry
                m_list, cur = model_registry.list_models()
                models = [str(m.get("name")) for m in (m_list or []) if isinstance(m, dict) and m.get("name")]
                current_model = str(cur or "")
            except Exception:
                pass
        if not models and self.cli is not None:
            engs = getattr(self.cli, "engines", None)
            if isinstance(engs, dict) and engs:
                models = [str(k) for k in engs.keys()]
                if hasattr(self.cli, "get_current_engine_name"):
                    try:
                        current_model = str(self.cli.get_current_engine_name() or "")
                    except Exception:
                        pass
        if not current_model and models:
            current_model = models[0]

        reg = self._theme_registry()
        themes = list(BUILTIN_THEMES) + [t.name for t in reg.list()]
        cur_theme = "obsidian"
        fn_disp = getattr(self.app, "_current_theme_display_name", None)
        if callable(fn_disp):
            try:
                cur_theme = str(fn_disp() or "obsidian")
            except Exception:
                pass
        else:
            prefs = getattr(self.app, "prefs", None)
            if prefs is not None and hasattr(prefs, "get"):
                cur_theme = str(prefs.get("theme", "obsidian") or "obsidian")
        if cur_theme not in themes and themes:
            cur_theme = themes[0]
        return models, current_model, themes, cur_theme

    @staticmethod
    def resolve_onboarding_choice(raw: str, candidates: List[str], default: str) -> str:
        s = (raw or "").strip()
        if not s:
            return default
        if s.isdigit():
            idx = int(s) - 1
            if 0 <= idx < len(candidates):
                return candidates[idx]
        if s in candidates:
            return s
        low = s.lower()
        for c in candidates:
            if c.lower() == low:
                return c
        return s

    def onboarding_step_spec(self, step: int, state: Optional[Dict[str, str]] = None) -> PanelSpec:
        """F3 多步骤首启向导（1/4 欢迎 → 2/4 选模型 → 3/4 选主题 → 4/4 完成摘要）。"""
        models, cur_model, themes, cur_theme = self.onboarding_candidates()
        st = dict(state or {})
        sel_model = st.get("model") or cur_model
        sel_theme = st.get("theme") or cur_theme
        step = max(1, min(4, int(step)))

        if step == 1:
            return PanelSpec(
                name="onboarding",
                title="首启向导 (1/4) · 欢迎使用 Lix CLI",
                kind="wizard",
                subtitle=(
                    "顶栏按钮可鼠标直达各面板；快捷键 Alt+P 总控 · F7 主题 · F8 通知 · F9 快捷键。\n"
                    "点击「下一步」快速选好默认模型与主题，或点击「跳过」立即开始（随时可 /setup 重进）。"
                ),
                fields=[],
                hidden={"step": "1", "model": sel_model, "theme": sel_theme},
                actions=[("下一步", "next"), ("跳过", "skip")],
            )
        if step == 2:
            preview = "  ".join(
                f"{i}.{m}{'(当前)' if m == cur_model else ''}"
                for i, m in enumerate(models[:6], 1)
            ) or "(当前尚未配置模型，稍后可用 /model add 添加)"
            return PanelSpec(
                name="onboarding",
                title="首启向导 (2/4) · 选择默认引擎/模型",
                kind="wizard",
                subtitle=f"可选模型：{preview}\n输入序号或名称，留空保持当前（不修改已有密钥）。",
                fields=[
                    PanelField("model", "默认模型（序号或名称）", sel_model,
                               "输入序号或名称，留空保持当前"),
                ],
                hidden={"step": "2", "model": sel_model, "theme": sel_theme},
                actions=[("下一步", "next"), ("上一步", "prev"), ("跳过", "skip")],
            )
        if step == 3:
            preview = "  ".join(
                f"{i}.{t}{'(当前)' if t == cur_theme else ''}"
                for i, t in enumerate(themes[:8], 1)
            )
            return PanelSpec(
                name="onboarding",
                title="首启向导 (3/4) · 选择界面主题",
                kind="wizard",
                subtitle=f"可选主题：{preview}\n支持内置与自定义主题，输入序号或名称（随时可用 F7 / /theme 切换）。",
                fields=[
                    PanelField("theme", "界面主题（序号或名称）", sel_theme,
                               "例如 obsidian / amber / paper 或序号"),
                ],
                hidden={"step": "3", "model": sel_model, "theme": sel_theme},
                actions=[("下一步", "next"), ("上一步", "prev"), ("跳过", "skip")],
            )
        return PanelSpec(
            name="onboarding",
            title="首启向导 (4/4) · 完成配置摘要",
            kind="wizard",
            subtitle=(
                f"默认模型：{sel_model or '(保持当前)'}\n"
                f"界面主题：{sel_theme or 'obsidian'}\n"
                "点击「完成」应用并保存偏好，或按「上一步」返回修改。"
            ),
            fields=[],
            hidden={"step": "4", "model": sel_model, "theme": sel_theme},
            actions=[("完成", "finish"), ("上一步", "prev"), ("跳过", "skip")],
        )

    def _form_onboarding(self):
        return self.onboarding_step_spec(1)

    # ── 动作执行 ──────────────────────────────────────────────────────────
    def submit(self, panel_id: str, values: Dict[str, str], action: str = "submit") -> str:
        if action == "cancel":
            return "已取消"
        if panel_id.startswith("confirm_"):
            return self._execute_confirm(panel_id, values)
        if panel_id == "session_rename":
            sm = getattr(self.cli, "session_manager", None)
            sid = (values.get("id") or "").strip()
            title = (values.get("title") or "").strip()
            if sm is None or not sid or not title:
                return "会话库未就绪或参数不完整"
            return "已重命名" if sm.rename_session(sid, title) else "未找到该会话"
        fn = getattr(self, f"_submit_{panel_id}", None)
        if callable(fn):
            try:
                return str(fn(values, action))
            except Exception as e:
                return f"执行失败: {type(e).__name__}: {str(e)[:140]}"
        return "未处理的提交"

    def _execute_confirm(self, target: str, values: Dict[str, str]) -> str:
        payload = (values.get("payload") or "").strip()
        if target == "confirm_delete_session":
            sm = getattr(self.cli, "session_manager", None)
            ok = bool(sm and payload and sm.delete_session(payload))
            msg = f"已删除会话 {payload}" if ok else "删除会话失败或未找到"
        elif target == "confirm_delete_theme":
            reg = self._theme_registry()
            _ok, msg = reg.delete(payload)
        elif target == "confirm_delete_model":
            from . import model_registry
            try:
                model_registry.remove_model(payload)
                msg = f"已删除模型 {payload}"
            except Exception as e:
                msg = f"删除模型失败: {str(e)[:100]}"
        elif target == "confirm_clear_history":
            self.cli.shared_conversation_history = []
            self.cli.current_session = None
            msg = "已清空当前对话历史"
        else:
            msg = f"已确认执行 {target}"
        if "失败" not in msg:
            self.toasts.push(msg, "warn")
        return msg

    def _submit_remote_bridge(self, v, action):
        from . import bridge_server
        port = int(v.get("port", "9080") or 9080)
        token = (v.get("token") or "").strip()
        if action == "bridge_stop":
            bridge_server.stop_bridge_server()
            self.toasts.push("Lix Bridge 已停止", "info")
            return "Lix Bridge 已停止"
        if len(token) < bridge_server.MIN_TOKEN_LEN:
            return f"token 至少 {bridge_server.MIN_TOKEN_LEN} 位"
        self._bridge_token = token
        ok = bridge_server.start_bridge_server(self.cli, token=token, port=port)
        if ok:
            self.toasts.push(f"Lix Bridge 已启动 :{port}，手机端填 token 即可连接", "success", "remote_bridge")
            return f"桥接已启动：端口 {port}，token 已设置（手机端同端口同 token 连接）"
        return "桥接启动失败（端口被占用或服务异常）"

    def _submit_model_form(self, v, action):
        from . import model_registry
        entry = {k: v.get(k, "") for k in ("name", "base_url", "api_key", "model") if v.get(k)}
        name = model_registry.add_model(entry)
        self.toasts.push(f"模型 {name} 已保存", "success", "model_panel")
        return f"已保存模型：{name}"

    def _submit_link_start(self, v, action):
        return "节点启动请在独立守护进程执行（python -m lix_link.daemon），避免随 TUI 退出"

    def _submit_link_send(self, v, action):
        return "任务派发已转交 Lix Link（请在节点面板确认目标在线）"

    def _submit_budget_form(self, v, action):
        vals = {}
        for k in ("session", "task", "turn", "tool"):
            try:
                vals[k] = int(v.get(k, "0") or 0)
            except ValueError:
                return f"预算 {k} 需为整数秒"
        os.environ["LIX_BUDGET_SESSION"] = str(vals["session"])
        os.environ["LIX_BUDGET_TASK"] = str(vals["task"])
        os.environ["LIX_BUDGET_TURN"] = str(vals["turn"])
        os.environ["LIX_BUDGET_TOOL"] = str(vals["tool"])
        self.toasts.push(f"预算已设 会话{vals['session']}s/任务{vals['task']}s", "success", "status")
        return f"预算已更新（本会话生效）：{vals}"

    def _submit_theme_import_json(self, v, action):
        reg = self._theme_registry()
        ok, msg = reg.save_upload((v.get("name") or "").strip(), v.get("content") or "", "structured")
        if ok:
            self.toasts.push(msg, "success", "themes")
        return msg

    def _submit_theme_import_css(self, v, action):
        reg = self._theme_registry()
        ok, msg = reg.save_upload((v.get("name") or "").strip(), v.get("content") or "", "css")
        if ok:
            self.toasts.push(msg, "success", "themes")
        return msg

    def _submit_onboarding(self, v, action):
        if action in ("skip", "cancel"):
            return "已跳过首启引导"
        model_name = (v.get("model") or "").strip()
        theme_name = (v.get("theme") or "obsidian").strip()
        return f"首启配置完成：模型 {model_name or '默认'} · 主题 {theme_name}"

    def act(self, panel_id: str, kind: str, payload: str) -> Tuple[str, Optional[str]]:
        """列表项选中后的动作。返回 (提示文本, 要继续打开的面板或 None)。"""
        if kind == "panel":
            return "", payload
        if kind == "form":
            return "", payload
        if kind == "theme":
            return f"主题已切换：{payload}", None
        if kind == "session":
            return f"已恢复会话：{payload}", None
        if kind == "toast":
            return "", (payload or None)
        if kind == "model":
            try:
                from . import model_registry
                model_registry.set_current(payload)
                return f"已切换模型：{payload}", None
            except Exception as e:
                return f"切换失败: {e}", None
        if kind == "workspace":
            return f"已切换工作区：{payload}", None
        if kind == "act":
            return self._action(payload)
        return "", None

    def _action(self, aid: str) -> Tuple[str, Optional[str]]:
        if aid == "close":
            return "", None
        if aid == "session_new":
            self.cli.current_session = None
            return "已新建会话（下轮对话自动创建）", None
        if aid == "session_refresh":
            return "会话列表已刷新", "sessions"
        if aid == "workspace_new":
            return "", "workspace_new"
        if aid == "team_on":
            p = getattr(self.cli, "team_agent", None)
            if p:
                out = p.command_handler("on")
                return str(out)[:300], "team"
            return "Team Agent 未装配", None
        if aid == "team_probe":
            p = getattr(self.cli, "team_agent", None)
            return (str(p.command_handler("probe"))[:300], "team") if p else ("Team 未装配", None)
        if aid == "team_plan":
            p = getattr(self.cli, "team_agent", None)
            return (str(p.command_handler("plan --edit"))[:300], "team") if p else ("Team 未装配", None)
        if aid == "team_confirm":
            p = getattr(self.cli, "team_agent", None)
            return (str(p.command_handler("plan --confirm"))[:500], "status") if p else ("Team 未装配", None)
        if aid == "team_off":
            p = getattr(self.cli, "team_agent", None)
            return (str(p.command_handler("off"))[:200], None) if p else ("Team 未装配", None)
        if aid == "toasts_clear":
            self.toasts.clear()
            return "", None
        if aid == "status_refresh":
            return "状态已刷新", "status"
        if aid == "model_test":
            return "请在命令行执行 /model test 查看连通性详情", None
        if aid.startswith("link_"):
            return f"Lix Link 操作 {aid}", None
        return f"已执行 {aid}", None
