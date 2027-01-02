# Lix CLI TUI 全面 GUI 交互化改造方案（含 v10.0.1 进度台账与接续提示词）

> 状态：**主体与收尾任务已完成（工作分支 `feat/tui-gui-finish`，基于临时快照 `v10.0.1`；私有真机模型 `spark-x2.6-4b` TUI 联调与正式发版留待原作者本机收口）**
> 代码基线：`shuiyu67/lix-cli` `master` tag `v10.0.1`（基于 `v10.0.0` `c4710d0` 之上），`VERSION` 保持 `10.0.1` 未改
> 历史基线（`v10.0.1`）：`python -m pytest tests/ -q` → **854 passed, 30 skipped**；`tests/test_tui_interactive_gui.py` **15 passed**；真渲染 5 张 SVG 证据 **GUI_RENDER_PASS**；`spark-x2.6-4b` headless 真机冒烟 3.6s 通过。本轮在 `tests/test_tui_interactive_gui.py` 追加覆盖任务 A–F 及回归用例，并新增 `tests/conftest.py` 隔离测试期用户目录。

---

## 一、原始目标与硬约束

把 Lix CLI 的 Textual TUI 从「纯命令行 + 键盘快捷键」升级为「**像 WorkBuddy 一样好用、有 GUI 感、可点击、可扩展**」的交互界面。

**不可破坏的硬约束：**
1. **零新第三方依赖**：只用现有 `textual`、`rich` 与 Python 标准库。
2. **兼容优先（C2）**：现有斜杠命令、F1~F9 快捷键、纯键盘流全部保留可用；不许为了面板化删掉老命令或改变脚本/headless 行为。
3. **禁 ModalScreen 剪枝死锁**：新面板一律走「同屏覆盖层」模式（`display` 开关常驻单件、隐藏底层组件而不是 push_screen），参照现有 `#pal-overlay`。
4. **面板固定单件、只 `update()` 刷新**：不要每次打开 `mount`/`remove_children` 新建一堆控件，避免堵泵竞态。
5. **点击 + 键盘双通道**：每个面板既能鼠标点行/点按钮，也能 ↑↓ + Enter + 快捷键 + Esc 走完；宽屏不空、窄屏不挤（继承 `_apply_responsive`）。
6. **真不可逆操作必须弹 F4 确认框**（删会话、删主题等），普通面板切换不打断对话。
7. **测试不回退**：每次交付前 `python -m pytest tests/ -q` 全绿，且新功能必须有对应测试。

---

## 二、总体架构（四层）

```
用户输入（鼠标点 #gui-bar / 点面板行 / 键盘 F 键 / 斜杠命令）
        │
        ▼
LixTUI (lix_core/tui.py)
  ├─ #gui-bar 顶栏 GUI 按钮条（1 行，可点击）
  ├─ #toast-bar 底部非模态通知条（F2）
  ├─ #pal-overlay CommandPalette（改造：支持鼠标点行、支持面板级快捷键 panel_keys）
  ├─ #form-overlay FormOverlay（新增：表单/确认框固定控件池覆盖层）
  └─ open_control(panel_id) 统一入口 ──► ControlHub (lix_core/tui_hub.py)
                                            ├─ list_items(panel_id) 列表数据
                                            ├─ form_spec(panel_id) 表单/确认描述 PanelSpec
                                            ├─ panel_keys(panel_id) 面板快捷键（R 重命名 / D 删除等）
                                            ├─ submit(panel_id, values, action) 表单提交执行
                                            └─ act(panel_id, kind, payload) 列表项动作执行
底层纯逻辑模块（不依赖 Textual 控件生命周期，方便单测）：
  lix_core/tui_controls.py
    ├─ LayoutPrefs      布局/主题/开关持久化（JSON 原子写）
    ├─ ToastCenter      通知与进度队列
    ├─ PanelSpec/Field  声明式表单与面板描述
    └─ ThemeRegistry    A 结构化 JSON 主题 + B Textual CSS 主题导入/校验/落盘/删除
```

---

## 三、六阶段实施计划与完成度台账

### 阶段 1：统一交互面板骨架 + 顶栏入口 + 布局持久化（D2）—— ✅ 已完成
- [x] 同屏覆盖层 `FormOverlay`（`lix_core/tui_forms.py`）：固定 8 字段槽位池 + 4 按钮槽位池（`MAX_FIELDS=8` / `MAX_BUTTONS=4`）、自定义动作按钮路由（`submit`/`confirm_ok`/`next`/`prev`/`skip`/`finish`/`bridge_start`/`bridge_stop`/`cancel`）、Esc 关闭、Enter 提交、Tab 跨字段/按钮切焦点、窄屏可滚动（`overflow-y: auto`）、打开时互斥关闭其他覆盖层并隐藏底层组件（含 `#gui-bar`）、关闭恢复。
- [x] `CommandPalette` 扩展：支持 `open(..., keys=...)` 面板级快捷键与 `_PalInput` 守卫（`R`/`D` 仅在合法目标行触发、不误拦截搜索输入）、鼠标点击行直接执行（`on_click` 命中行号）、窄屏 `max-width: 96%` 适配。
- [x] 顶栏 GUI 按钮条 `#gui-bar`：左栏、右栏、功能总控、会话、远程桥接、模型、主题、通知 8 个可点按钮；窄屏 tiny 时自动隐藏。
- [x] 底部通知条 `#toast-bar`（高度 1，初始隐藏，不遮挡 `#input-area`）。
- [x] `LayoutPrefs`（`~/.lix/tui_prefs.json`）持久化：左右栏开关、抽屉状态、当前主题、`onboarded` 标记；`on_mount` 统一恢复（D2）。
- [x] 快捷键：`Alt+P` 功能总控面板、`F7` 主题面板、`F8` 通知中心、`F9`/`Ctrl+G` 快捷键速查（`action_onboarding` 走 `/setup`）。

### 阶段 2：控制面面板化（高痛点优先）—— ✅ 已完成
由 `ControlHub` 统一提供数据与执行，列表型走 `CommandPalette`，表单型走 `FormOverlay`：
- [x] 总控面板 `main`（所有子面板入口聚合）。
- [x] `/remote bridge` 连接 APK 向导表单 `remote_bridge`（端口 / token，支持启动/停止/取消），对接 `bridge_server`。
- [x] 模型新增表单 `model_form`（名称、base_url、api_key、模型 ID 等）对接 `model_registry` 落盘；模型列表面板 `model_panel`（Enter 同步切换 `current_engine` 与 `model_registry`）。
- [x] Team Agent 面板 `team`（角色/模型/状态查看与启停动作入口）。
- [x] Lix Link 节点/任务面板 `link` + 启动节点 `link_start` / 发送任务 `link_send` 表单。
- [x] 状态与预算面板 `status` + 预算调整表单 `budget_form`。
- [x] 配置/插件面板 `plugins`。
- [x] 命令兼容拦截（C2）：`_handle_command` 开头查 `COMMAND_TO_PANEL`，裸命令（无参数）弹面板，带参数（如 `/theme obsidian`、`/theme <含空格主题名>`、`/plugin list`、`/remote bridge 9080 <token>`）继续走原 handler。

### 阶段 3：历史会话管理面板（对标 WorkBuddy）—— ✅ 已完成
- [x] 会话独立实体列表 `sessions`：读取 `session_manager.list_sessions()`，按 `updated_at` 时间倒序，展示标题 + 更新时间 + 引擎/模型 + 消息数。
- [x] 工作区绑定展示 `workspaces`（当前工作区目录/会话归属，选择后真实调用切换）。
- [x] 会话操作：Enter 恢复/浏览会话、`R` 重命名（弹 `session_rename` 表单）、`D` 删除（弹 F4 不可逆确认框 `confirm_delete_session`，且仅对会话行生效）。
- [x] `lix_core/session.py` 新增 `rename_session(session_id, new_title)` 与 `delete_session(session_id)`。
- [x] 与命令面板/总控面板打通。

### 阶段 4：通知中心、首启向导、确认框、Markdown 渲染（F2/F3/F4/E1）—— ✅ 已完成
- [x] F2：非模态通知条 `#toast-bar` + `ToastCenter` + `F8` 通知列表面板 `toasts`；不遮挡 `#input-area`，打开覆盖层时自动隐藏；支持点击通知条关闭、空闲时按 `Esc` 关闭、`is_mounted` 守卫的 `set_timer` 自动隐藏，以及 `F8` 面板「清空通知」（清空 `ToastCenter` 并隐藏通知条，不再回弹新通知）。
- [x] F4：真不可逆确认框机制（`confirm_spec` + 确认/取消按钮），已接入「删除会话」「删除自定义主题」「删除模型」；内置主题与非目标行受种类守卫保护。
- [x] E1：`_system()` 检测 Markdown 语法时用 `rich.markdown.Markdown` 富文本渲染；AI 正文非代码段也走 Markdown 富文本 + 代码块 Syntax 高亮。
- [x] F3 首启向导：升级为真正的 4 步同屏向导（`1/4` 欢迎页 → `2/4` 选择默认模型 → `3/4` 选择主题 → `4/4` 完成摘要），复用单件 `FormOverlay`（零 `ModalScreen`），支持「下一步 / 上一步 / 跳过 / 完成 / Esc」；完成时经既有模型与主题持久化接口生效并置 `prefs["onboarded"]=True`，首次启动自动弹出（与 `_maybe_diff_setup` 互斥），后续启动不再打扰；`/setup`、`action_onboarding` 与总控面板可随时重进。
- [x] 进度通知收口：确认开放式生成/工具循环无可靠 0..100% 静态进度源，去掉 `#toast-bar` 与 `_items_toasts` 中易误导的静态 `[xx%]` 展示（保留 `Toast.progress` / `ToastCenter.push(..., progress=...)` 兼容签名），将 `is_generating` 与 `_tui_stage` 真实状态接入文字通知。

### 阶段 5：主题 / TUI 样式开放（A + B 双格式）—— ✅ 已完成
- [x] 内置三主题 `obsidian` / `amber` / `paper` 保持兼容（`THEME_ORDER` 循环不变，自定义主题一并纳入循环）。
- [x] A 结构化 JSON 主题：校验字段与严格颜色格式（`#RGB`/`#RRGGBB`/`rgb(0..255)`）、与 B 类统一注册为 Textual `Theme`、支持中英文及含空格显示名与确定性 ASCII slug（`custom-<sha1_8>`）双向映射、缺省变量继承 `obsidian` 并按背景亮度自动判定 `dark`、导入后立即切换并持久化 `prefs["theme"]`。
- [x] B Textual CSS 主题：支持 `.tcss`/`.css` 文件或粘贴导入（兼容纯变量声明与安全规则块）；安全隔离在去注释前后双重拦截 `@import`、外网 `url(http...)`、`data:`、`<script`、`expression(` 及注释混淆指令，白名单提取合法颜色变量（含 `background`/`panel`/`surface`/`foreground`/`primary`/`secondary` 别名）并统一注册为 Textual `Theme`。
- [x] `/theme` 面板 `themes`：列出内置 + 自定义主题，Enter 真正调用 `_apply_user_theme` 切换，`D` 删除自定义主题（F4 确认，拒绝删除内置主题）。
- [x] **已修 B1**：A/B 两类主题统一走「提取并校验颜色变量 → 合并 `obsidian` 缺省项 → `register_theme(Theme(name=slug, ...))` → 设置 `self.theme = slug`」，Textual CSS 变量与视图实时生效。
- [x] **已修 B2**：`on_mount` 恢复持久化主题统一调用 `_apply_user_theme(saved_theme, persist=False)`，A 类与 B 类自定义主题重启后均可准确恢复，缺失时安全回落 `obsidian`。
- [x] **已修 B3**：`ThemeRegistry.delete()` 删除文件后自动 `reload()`，且 `ControlHub` 与 `LixTUI` 共享同一 `_user_themes` 实例；删除当前激活主题（含显示名、NFC/NFD 变体或 slug）时自动回落 `obsidian`、同步 `prefs["theme"] = "obsidian"` 并注销旧 slug。

### 阶段 6：全量验证、真机交互与发布收尾 —— ✅ 收尾完成（仅私有真机模型留待原作者本机复测）
- [x] 历史基线 pytest（`v10.0.1`）：854 passed, 30 skipped；本轮在 `feat/tui-gui-finish` 上全量与 TUI 子集回归通过（新增 `tests/conftest.py` 隔离临时 `prefs_path` / `themes_dir`，不污染真实 `~/.lix/`）。
- [x] 扩充 `tests/test_tui_interactive_gui.py`：在保留原 15 个用例基础上，追加覆盖任务 A（A/B 主题导入/中文与空格名/安全隔离/CSS 变量生效/重启恢复/删除激活主题回落）、任务 B（首启自动弹 4 步向导/上一步下一步跳过/持久化/二次启动静默/`/setup` 重进）、任务 D（去假 `%`/点击与 Esc 与清空关闭/不遮挡输入区）、任务 E（F9 宽窄屏键位核对）及覆盖层互斥、`/plugin <args>` C2 兼容与面板 `R`/`D` 快捷键回归。
- [x] 修复 `tests/test_tui_streaming.py` 两处流式时序偶发失败（改为轮询等待超时放宽 + 检查正文变化，非放宽断言造假）。
- [x] 真渲染冒烟截图脚本：`.design` 外的临时脚本 `../_render_gui_evidence.py`（在工作区根目录，不在包内），运行产出 5 张 SVG 到 `.design/lix_cli_10/qa_evidence/gui/`：01 首页+顶栏、02 会话面板、03 remote bridge 表单、04 主题面板、05 关闭左栏。
- [x] 真机模型 `spark-x2.6-4b` headless 冒烟通过（输出 `Lix10OK`，3.6s）。
- [x] Textual `pilot` 真鼠标点击端到端测试：覆盖 `pilot.click("#gui-sessions")`、`pilot.click("#pal-row-...")`、`remote_bridge`（`#form-btn-0` 提交 / `#form-btn-2` 取消）及 2 按钮/确认表单（`#form-btn-0` / `#form-btn-1`）、Esc 关闭恢复底层组件与焦点。
- [x] 窄屏测试：`size=(70, 24)` 与 `size=(110, 32)` 下循环打开并 Esc 关闭 `main` / `sessions` / `themes` / `remote_bridge` / `model_form`，断言零异常、无溢出崩溃、底层与输入区完整恢复。
- [x] 跨设备端到端流式 + 覆盖层验证（§4.F 情况 2）：复用本地 `_SlowSSE` HTTP SSE 服务 + 真 `ModelConnection`（`_RealEngineCli`），跑通「提问 1 → 流式上屏 → 打开/关闭总控面板 → 继续提问 2 完成」全链路不卡泵。
- [x] 文档与快捷键速查同步：`HELP.md`、`README.md` 与 `tui.py` 的 F9 `_render_keys_overlay`（宽/窄屏）、`_show_help` 已完整同步 `#gui-bar`、`Alt+P`、`F7`、`F8`、`F9`、面板内 `R`/`D`、`/setup` 向导、A/B 主题示例与 `~/.lix/themes/` 目录及切回 `obsidian` 方法。
- [ ] **留待原作者本机复测（§4.F 情况 1 / §4.G）**：私有模型 `spark-x2.6-4b` 在 TUI 内的真实联网收发联调、合并回 `master` 及正式版本号/Release 决策（本轮未改 `VERSION`、未动 `v10.0.1` tag）。

---

## 四、第二模型接续提示词（v10.0.1 历史交接存档；上述任务已于 `feat/tui-gui-finish` 完成）

```text
你在接手 Lix CLI v10.0.1（临时快照）的「TUI 全面 GUI 交互化改造」收尾任务。前一个模型已完成主体骨架和大部分面板，现在由你把它做完、做稳、修好已知缺口。

【仓库与现状】
- 本地路径：`C:\Users\Administrator\WorkBuddy\2026-12-06-19-39-36\lix-cli-latest`
- 当前分支 master，版本号 VERSION="10.0.1"，tag v10.0.1 已推送到 GitHub https://github.com/shuiyu67/lix-cli（这是临时快照，不要 force push 覆盖 v10.0.0 标签；Gitee origin 还是旧版，本次用户只要求推 GitHub）。
- 完整方案、架构图、逐条进度台账见仓库内 docs/PLAN_TUI_GUI.md，开工前必须先读它，再读 lix_core/tui_controls.py、lix_core/tui_forms.py、lix_core/tui_hub.py 与 lix_core/tui.py 中搜「交互骨架」定位新增代码段。
- 验证基线：python -m pytest tests/ -q 当前为 854 passed / 30 skipped（约100秒），不允许回退。

【已经完成（不要重写推翻，在其上修补即可）】
1. 同屏覆盖层 FormOverlay（lix_core/tui_forms.py）：固定字段池表单/确认框，避开 ModalScreen 剪枝死锁；支持按钮点击、Enter/Esc/Tab。
2. CommandPalette（tui.py 内）已支持鼠标点击行执行与面板快捷键 keys 透传。
3. 顶栏 GUI 按钮条 #gui-bar（左栏/右栏/总控/会话/远程/模型/主题/通知 8 个可点按钮）+ on_button_pressed 统一路由；底部非模态通知条 #toast-bar。
4. LayoutPrefs 布局与主题持久化（左右栏开关、主题恢复、onboarded 标记）。
5. ControlHub（tui_hub.py）已接入面板：main 总控、sessions 会话、workspaces 工作区、model_panel/模型新增表单、team 面板、link 面板与新建/发送、status/budget 表单、plugins 面板、themes 主题面板与 JSON/CSS 导入表单、toasts 通知列表、remote_bridge 桥接表单、session_rename 重命名表单。
6. 会话管理：session.py 已加 rename_session / delete_session；支持 Enter 恢复、R 重命名、D 删除（走 F4 确认框）。删除自定义主题也走 F4 确认。
7. C2 兼容：裸斜杠命令（如 /theme、/model）弹面板，带参数走原 handler；主题 /theme <name> 支持切到自定义 A 主题。
8. E1 Markdown：_system() 和 AI 回复非代码段已接入 rich Markdown 渲染，代码块保留 Syntax。
9. F3 轻量版：首启显示非模态 toast 引导 + /setup（action_onboarding）打开引导表单。
10. Theme 主题 A（结构化 JSON）导入/注册 Textual Theme/切换/持久化已通。
11. 测试：tests/test_tui_interactive_gui.py 15 个用例全过；tests/test_tui_streaming.py 的两处偶发时序已修稳；GUI 真渲染 5 张 SVG 已通过（脚本在工作区根目录 _render_gui_evidence.py）。
12. spark-x2.6-4b headless 冒烟通过。

【你这次必须完成的剩余任务（按优先级）】
A. 修好 B 类（Textual CSS）主题真正生效与持久化恢复（tui.py `_apply_user_theme`、`_apply_user_theme_registration` 与 on_mount 的 saved_theme 恢复）：
   - 现状 bug：`_apply_user_theme` 只正则提取 `$var` 改 `self._active` dict，Textual 编译后样式不会因此重算；且 `self.theme = name` 对未注册的自定义名会抛异常回退；on_mount 恢复 saved_theme 不是 obsidian 直接赋 self.theme，自定义主题重启后可能失效。
   - 要求：A 与自定义主题统一走「解析成 Theme 变量集 → register_theme → 设 self.theme = 已注册的安全名字（自定义主题注册时用合法 ASCII slug 作为 Textual theme 名，展示名可中文）」；B 类 CSS 要安全隔离（禁外联 url/@import/脚本，仅提取白名单颜色/边框变量），重启后 `_apply_user_theme` 能准确恢复。删除当前正在用的自定义主题时必须回落 obsidian 并同步 prefs["theme"]。
B. 把 F3 首启引导补成真正的多步向导（欢迎 → 引擎/模型选择 → 主题选择 → 完成摘要），带步骤指示（如 1/3），复用 FormOverlay 或 CommandPalette 分步推进，不引入 ModalScreen；保留「跳过」且只在首次启动自动弹（可配 prefs 标记），日常不打扰。
C. 补真鼠标点击 pilot 端到端测试（tests/test_tui_interactive_gui.py 追加）：
   - `await pilot.click("#gui-sessions")` 能打开会话面板；点列表某行能触发对应动作；打开 remote_bridge 表单后用 pilot 点击「提交/取消」按钮生效。
   - 补窄屏测试（size=(70, 24) 与 size=(110, 32)）断言打开各主要面板不抛异常、Esc 能关闭且底层组件 display 恢复。
D. 补齐进度中心真实联动（轻量即可）：至少把长任务/后台任务或现有生成状态接入 ToastCenter 进度更新（或者明确砍掉没有数据源的假进度条，保证界面不写误导性的静态百分比），并保证通知不遮挡输入区。
E. 同步键位文档：HELP.md 与 F9 快捷键说明浮层补全 Alt+P（总控）、F8（通知）、面板内 R/D 快捷键；README.md 简短补一节「TUI 图形化交互与自定义主题」（说明 A JSON / B 样式格式与存放目录）。
F. 真机验证：用户已在本机配好 `spark-x2.6-4b`，运行一次 TUI 内真实发一条消息（可用 Textual run_test 起真实 cli 并注入一句简单提问，等回复落屏后断言消息区非空且无异常），确认 GUI 骨架在真实引擎下不卡泵。注意不要用外部 AI 服务做无关联网调用，不要动 ~/.workbuddy/projects 目录（有权限禁止规则）。
G. 最终验收与提交：
   - 全量 `python -m pytest tests/ -q` 必须全绿（不低于 854 passed，新增测试也全过）。
   - 清理 `docs/PLAN_TUI_GUI.md` 进度勾选状态为已完成。
   - 提交到 GitHub（https://github.com/shuiyu67/lix-cli 或已配好的 shuiyu67/lix-cli）：用新 commit（如需再发版，版本号用 v10.0.2 或按用户当时指令；不要强推覆盖已有 v10.0.1/v10.0.0 tag）。是否推 Gitee 先问用户，不默认推。

【硬红线（违反即返工）】
- 零新增第三方依赖（不装新 pip 包）。
- 禁用 ModalScreen push_screen 做新面板（防 Textual 剪枝死锁），继续用同屏 display 覆盖层。
- 面板与覆盖层固定复用单件，不要每次打开 new 一堆 widget mount 进去。
- 不删老命令、不破坏 F1-F6 原有快捷键语义；`_handle_command` 裸命令弹面板、带参数走老逻辑的行为要保留。
- 不修改/不触碰 .workbuddy 目录与 _archive 归档代码。
```

---

## 五、关键文件索引

| 文件 | 作用 |
|---|---|
| `lix_core/tui_controls.py` | LayoutPrefs / ToastCenter / PanelSpec / ThemeRegistry（纯逻辑，零 TUI 依赖） |
| `lix_core/tui_forms.py` | FormOverlay 表单与确认框视图 |
| `lix_core/tui_hub.py` | ControlHub 控制面数据、校验、提交、快捷键与确认框业务 |
| `lix_core/tui.py` | `#gui-bar`、`#toast-bar`、open_control、_apply_user_theme*、on_button_pressed、_system MD |
| `lix_core/session.py` | rename_session / delete_session |
| `tests/conftest.py` | 自动隔离测试期 `prefs_path`（预置 `onboarded: true`）与 `themes_dir`，不污染真实 `~/.lix/` |
| `tests/test_tui_interactive_gui.py` | TUI 交互化验收与回归测试集（含原 15 例 + 任务 A–F 及修复回归用例） |
| `HELP.md` / `README.md` | 图形化交互面板、快捷键速查、`/setup` 向导与 A/B 自定义主题用户文档 |
| `../_render_gui_evidence.py` | 工作区根目录下的真渲染 SVG 证据脚本（输出到工作区 `.design/lix_cli_10/qa_evidence/gui/`） |
