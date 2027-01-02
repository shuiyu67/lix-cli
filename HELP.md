# Lix CLI 使用指南

## 快速上手

### 启动

```bash
python ai_cli.py
```

### 基本操作

- **退出**: `/quit` 或 `Ctrl+C`
- **帮助**: `/help`
- **版本**: `/about`

---

## TUI 快捷键

`/help` 会以卡片形式分「命令 / 输入 / 快捷键 / Vim」四块展示，下表是速查版。

| 按键 | 作用 |
|------|------|
| `回车` | 发送（菜单打开时 = 选中当前候选） |
| `Shift+回车` | 换行 |
| `Shift+Tab` / `Alt+M` | 切换模式：智能模式 → YOLO模式 → 计划模式 |
| `Ctrl+T` | 切思考：有挡位则循环换挡，无挡位则开关思考（未勾选思考时无效） |
| `/` | 打开命令候选菜单，边打边过滤 |
| `@` | 打开文件候选菜单 |
| `↑` `↓` | 菜单内选择；输入为空时翻历史 |
| `Tab` | 补全当前候选 |
| `Esc` | 关闭菜单或面板 / 取消生成 / 空闲时关闭底部通知条 / 进 Vim 普通模式 |
| `Ctrl+P` | 命令面板（模糊搜索命令 / 工具 / 模型 / 会话） |
| `Alt+P` | 功能总控面板（图形化面板总入口） |
| `Ctrl+O` | PLAN 模式开关 |
| `Ctrl+N` / `Ctrl+L` | 新对话 / 清屏 |
| `F1` | 左栏显隐（宽屏切显隐 / 窄屏切浮层抽屉） |
| `F2` / `F3` / `F4` | 换模型 / 历史输入 / 工具折叠 |
| `F5` / `Alt+T` | 循环切换主题（内置 `obsidian`/`amber`/`paper` + 自定义主题；聊天区聚焦时 `t` 同效） |
| `F6` | 右栏开关（宽屏停靠列 / 窄屏浮层抽屉） |
| `F7` | 打开主题与样式面板（等同 `/theme`） |
| `F8` | 打开通知中心（等同 `/toasts`） |
| `F9` / `Ctrl+G` | 打开/关闭快捷键速查浮层（非输入框聚焦时 `?` 同效） |
| 面板内 `R` / `D` | 会话面板 `R` 重命名；会话 / 主题 / 模型面板 `D` 删除（弹二次确认框，防误删） |

> **模式说明**：智能模式按 AI 风险分析决定是否放行工具；YOLO模式等价于无限制档，
> 所有工具直接执行；计划模式只做只读调研，写操作暂挂待 `/build` 批准。

---

## 图形化交互面板与自定义主题

TUI 顶部提供 `#gui-bar` 快捷按钮条，所有面板支持**鼠标点击 + 键盘（`↑↓` / `Enter` / 快捷键 / `Esc`）双通道**，旧斜杠命令与纯键盘操作完全保留。

### 顶栏按钮与常用入口

- **顶栏按钮**：`☰ 左栏`（`F1`）、`◫ 右栏`（`F6`）、`⌘ 功能`（`Alt+P` 总控）、`⇄ 会话`（`/resume`）、`◉ 手机`（`/remote` 桥接）、`◆ 模型`（`/model`）、`✦ 主题`（`F7` / `/theme`）、`▤ 通知`（`F8` / `/toasts`）。
- **面板内快捷操作**：会话面板按 `R` 重命名；会话、自定义主题、模型面板按 `D` 删除，所有不可逆删除均弹出二次确认框。
- **底部通知条**：非模态显示且不遮挡输入区，点击通知条或空闲时按 `Esc` 可立即关闭（默认超时自动隐藏），也可按 `F8` 进入通知中心点击「清空通知」一键清空。
- **裸命令兼容**：无参输入 `/theme`、`/model`、`/remote`、`/team`、`/link`、`/resume`、`/chat`、`/plugin`、`/budget`、`/toasts`、`/setup` 会弹出对应交互面板；带完整参数（如 `/theme obsidian`、`/remote bridge 9080 <token>`）继续走原命令行处理。

### 首启引导向导（`/setup`）

首次启动会自动弹出 4 步同屏向导（标题显示进度 `1/4` ~ `4/4`）：

1. **`1/4` 欢迎页** — 概览顶栏按钮与常用快捷键
2. **`2/4` 选择默认模型** — 从已配置模型列表中选择（支持输入序号或名称，留空保持当前）
3. **`3/4` 选择界面主题** — 在内置三主题及已导入自定义主题间选择
4. **`4/4` 完成摘要** — 确认所选模型与主题并保存生效

每步均支持「下一步 / 上一步 / 跳过」；完成或跳过后写入偏好标记，后续启动不再打扰。随时可输入 `/setup` 或在 `Alt+P` 总控面板选择「首启向导」重新进入。

### 自定义主题（A 结构化 JSON / B Textual CSS）

用户主题文件存放在 **`~/.lix/themes/`**，可在 `F7` / `/theme` 面板直接粘贴导入或切换，支持中英文显示名，不可覆盖内置三主题（`obsidian` / `amber` / `paper`）。

**A 类：结构化 JSON（`.json`）**，示例 `~/.lix/themes/midnight.json`：

```json
{
  "meta": { "description": "午夜蓝" },
  "colors": {
    "bg": "#12141a",
    "bg-light": "#1b1e27",
    "border": "#333947",
    "border-strong": "#4a5263",
    "text": "#e6e8ee",
    "text-muted": "#99a1b3",
    "accent": "#7aa2f7",
    "success": "#9ece6a",
    "warning": "#e0af68",
    "error": "#f7768e"
  }
}
```

支持 `#RGB`、`#RRGGBB` 及 `rgb(r, g, b)` 色值，未填写的颜色变量自动从内置 `obsidian` 主题继承。

**B 类：Textual CSS（`.tcss` / `.css`）**，示例 `~/.lix/themes/ocean.tcss`：

```css
$bg: #10161d;
$text: #e2e8f0;
$accent: #38bdf8;
```

安全隔离校验会拒绝 `@import`、外网 `url(http...)`、脚本及全局覆写指令，仅白名单提取合法颜色变量（如 `$bg`/`$background`、`$bg-light`/`$panel`/`$surface`、`$text`/`$foreground`、`$accent`/`$primary`、`$border`、`$error`、`$warning`、`$success` 等），缺失项自动继承 `obsidian` 以保证可读性。

**切回内置 `obsidian` 主题**：执行 `/theme obsidian`，或按 `F5` / `Alt+T` 循环切换，或在 `F7`（`/theme`）面板选中 `obsidian`。删除当前正在使用的自定义主题时也会自动回落到 `obsidian`。

---

## 模型配置

所有模型统一走 OpenAI 兼容格式，不再是「引擎」概念。一个模型条目包含：

| 参数 | 说明 | 示例 |
|------|------|------|
| `name` | 本机显示名，切换时用 | `gpt4o` / `讯飞xop` |
| `base_url` | OpenAI 兼容根地址（到 `/v1` 为止） | `https://api.openai.com/v1` |
| `api_key` | 本地服务可留空 | `sk-...` |
| `model` | 上游真实模型名 | `gpt-4o` / `deepseek-chat` |
| `max_input` / `max_output` | 上下文与输出上限（token） | `32768` / `4096` |
| `image_input` | 是否支持图片输入 | 开 / 关 |
| `video_input` | 是否支持视频输入 | 开 / 关 |
| `audio_input` | 是否支持音频输入 | 开 / 关 |
| `thinking` | 是否支持思考（推理） | 开 / 关 |
| `thinking_levels` | 支持哪些思考挡位 | `low,medium,high` |
| `thinking_default` | 默认挡位（也是当前生效挡位） | `medium` |

> 思考挡位会以 OpenAI 兼容的 `reasoning_effort` 随请求下发；只在 `thinking` 为开、
> 且设了默认挡位时才发送，避免给不支持的模型塞未知字段。

### 添加模型（四步）

```
/model add
```

1. **填写参数** —— 名称 → base_url → api_key → model → 最大输入 → 最大输出（后两项回车取默认）
2. **勾选能力** —— 一张卡片里按编号切换：`1` 图片 / `2` 视频 / `3` 音频 / `4` 思考；
   开了思考会多一步勾选挡位（回车 = 全部候选）
3. **测试连接** —— 先 `GET {base_url}/models`，再用 `max_tokens=1` 真发一次 `chat/completions`
4. **确认保存** —— 测连通过后写盘并切换为当前模型

> 只有 `chat/completions` 真正返回 200 才算连通（防止「`/models` 通但模型名写错」）。
> 测连失败时可以选 `r` 重填、`e` 仍然保存、`n` 放弃；TUI 里测连失败时直接回车不会误存。

### 其它模型命令

```
/model                     # 打开模型选择器（切换 / 添加 / 测连 / 删除）
/model list                # 纯文本清单（含 图/视/音/思(挡位) 标记）
/model <名称>              # 直接切换
/model test [名称]         # 重测连通性（默认当前模型）
/model rm <名称>           # 删除
/think [挡位]              # 查看/切换当前模型的思考挡位
```

### 查看类命令（都是卡片，不是堆文字）

| 命令 | 内容 |
|------|------|
| `/about` | 版本 / 模型 / 系统 / 工作目录（两列 key-value） |
| `/status` | 当前模型、工具数、消息数、模式、工作目录 |
| `/stats [model\|tools]` | 会话内 token、上下文窗口、工具数 |
| `/tools` | 已加载工具清单 |
| `/agents` | 子代理清单 |
| `/mcp` | MCP 服务器桥接的工具 |
| `/skills` | 已加载技能 |
| `/memory [show\|add <文本>\|list]` | 记忆读写 |
| `/log` | 日志文件位置与大小 |

### 其它

```
/copy            复制最近一条 AI 回复到剪贴板
/export [file]   把对话导出成 Markdown（默认写到当前目录）
/init            生成 LIX.md 项目说明
!<命令>          直接执行 shell（如 !git status）
```

### 多端互联 `/link`

```
/link start                       启动本机节点守护进程
/link status                      节点与连接状态
/link peers                       在线设备列表
/link send <设备> <提示词> [--file 路径]   派发任务（可带附件，目标端自动唤醒执行）
/link tasks                       本机任务列表
/link result <task_id>            查看任务结果（含回传文件路径）
/link cancel <task_id>            取消任务
/link config                      查看当前节点配置
```

### 设置与控制面命令都会弹出交互面板

`/model`、`/theme`、`/setup`、`/remote`、`/team`、`/link`、`/resume`、`/chat`、`/plugin`、`/budget`、`/toasts` 以及 `/plan`、`/vim`、`/sound`、`/diff` 无参输入会直接进入 TUI 交互面板：支持鼠标点击或 `↑↓` 选择、`回车` 生效、`Esc` 取消。
带参数的老用法照旧可用：`/theme obsidian`、`/vim on`、`/sound off`、`/plan <任务>`、`/diff inline`。

---

## 安全模式

### 切换模式

```
/safe            # 循环切换: 普通 → 人工确认 → 无限制
/safe off        # 直接切换到无限制模式
/safe on         # 切换到普通模式
/safe manual     # 切换到人工确认模式
```

### 三种模式

| 模式 | 图标 | 说明 |
|------|------|------|
| **普通模式** (默认) |  | AI 自动识别风险，有风险才请求确认 |
| **人工确认** |  | 所有指令都需要用户 y/n 确认 |
| **无限制** |  | 直接执行，不检查 |

### 风险检查流程

当 AI 调用工具时，安全层会：
1. 快速预检 — 读取/查询类操作直接放行
2. AI 分析 — 调用引擎独立评估风险（不带历史对话）
3. 展示风险 — 如果有风险，显示指令、风险等级、可能影响
4. 用户确认 — 输入 y 执行，n 取消

特殊指令（`rm`、`delete`、`chmod` 等）无论哪个模式都需要确认。

---

## 核心工具

### 代码编辑 (`code_editor`)

| 操作 | 说明 | 示例 |
|------|------|------|
| `edit` | 精准替换（自动检查语法） | `edit file.py old_code <<<>>> new_code` |
| `multi` | 批量编辑（自动检查语法） | `multi file.py [{"old":"a","new":"b"}]` |
| `read_range` | 按行读取 | `read_range file.py 10 20` |
| `find` | 关键词搜索 | `find . keyword *.py` |
| `regex` | 正则搜索 | `regex . def\\s+\\w+ *.py` |
| `symbols` | 符号提取 | `symbols .` |
| `imports` | 导入分析 | `imports file.py` |
| `callers` | 调用查找 | `callers . func_name` |
| `structure` | 项目结构 | `structure .` |
| `stats` | 代码统计 | `stats .` |
| `ast_info` | AST 摘要 | `ast_info file.py` |
| `diff` | 文件对比 | `diff file1.py file2.py` |
| `create` | 创建文件（自动检查语法） | `create new.py content` |
| `write` | 写入文件（自动检查语法） | `write file.py content` |
| `syntax_check` | **主动语法检查** | `syntax_check file.py` |
| `check` | 语法检查简写 | `check file.py` |
| `diff_popup` | **开关 diff 弹窗** | `diff_popup on` / `diff_popup off` |
| `popup` | diff_popup 简写 | `popup` |

> **自动语法检查**: edit/multi/insert/delete_lines/create/write/append 操作完成后，如果是代码文件（.py/.js/.ts/.json/.yaml/.html/.css/.sh/.sql 等），会自动检查语法并报告结果。AI 也可随时用 `syntax_check` 主动检查。

> **Diff 显示**: 每次编辑操作完成后展示修改前后的差异。三种方式：
> 弹窗（新终端窗口并排看）、**主终端内显示**（把 `+`/`-` 直接画在对话区，SSH 也正常，推荐）、关闭。
> 首次进入 TUI 会弹出一次三选一配置，之后用 `/diff` 随时修改：
> `/diff` 打开选择器，或直接 `/diff popup` / `/diff inline` / `/diff off`。
> 命令行模式下仍可用插件参数 `diff_popup on|off` 控制。

### Git 操作 (`git_tools`)

| 操作 | 说明 |
|------|------|
| `status` | 查看状态 |
| `diff` | 查看变更 |
| `log --oneline 10` | 提交历史 |
| `add .` | 暂存所有 |
| `commit message` | 提交 |
| `branch` | 查看分支 |
| `checkout -b name` | 创建分支 |
| `smart-commit` | 智能提交（自动 add + 规范化消息） |
| `changelog` | 生成 CHANGELOG |
| `contributors` | 贡献者统计 |
| `summary` | 变更摘要 |

### 文件管理 (`file_manager`)

| 操作 | 说明 |
|------|------|
| `list . -p "*.py"` | 列出目录 |
| `read file.txt -n 50` | 读取前 50 行 |
| `write file.txt -c "内容"` | 写入文件 |
| `copy src dst` | 复制文件 |
| `move src dst` | 移动/重命名 |
| `delete file.txt` | 删除文件 |
| `delete dir -r` | 递归删除目录 |
| `search . -c "keyword"` | 搜索文件内容 |
| `info file.txt` | 文件详情 |
| `mkdir newdir` | 创建目录 |

### 命令执行 (`cmd_executor`)

```
run ls -la                    # 执行命令
run make build --timeout 60   # 60秒超时
```

### 浏览器自动化 (`browser_auto`)

| 操作 | 说明 |
|------|------|
| `start` | 启动浏览器 |
| `open https://example.com` | 打开网页 |
| `click .btn-primary` | 点击元素 |
| `fill #search keyword` | 填写输入框 |
| `text body` | 获取页面文本 |
| `screenshot page.png` | 页面截图 |
| `eval document.title` | 执行 JS |
| `wait .loaded` | 等待元素 |
| `pdf page.pdf` | 保存 PDF |
| `stop` | 关闭浏览器 |

### 桌面GUI自动化 (`gui_auto`) ⭐ NEW

> 仅支持 Windows，基于 UI Automation API

| 操作 | 说明 |
|------|------|
| `snapshot [深度]` | 获取屏幕 UI 元素树 |
| `snapshot --window 记事本` | 获取指定窗口元素树 |
| `screenshot [路径]` | 全屏截图 |
| `windows` | 列出所有窗口 |
| `focus 记事本` | 聚焦窗口 |
| `click 确定` | 点击元素（模糊匹配） |
| `click --xy 500 300` | 点击坐标 |
| `type 搜索框 Hello` | 在元素中输入文本 |
| `keys ctrl+s` | 发送按键 |
| `find 保存` | 查找元素 |
| `exists 确定` | 检查元素是否存在 |
| `wait 加载完成 10` | 等待元素出现 |
| `highlight 确定` | 高亮闪烁元素 |

### 子 Agent (`sub_agent`)

| 操作 | 说明 |
|------|------|
| `spawn coder 重构 main.py` | 创建子 Agent 并分配任务 |
| `list` | 列出所有子 Agent |
| `status agent_xxx` | 查看状态 |
| `result agent_xxx` | 获取结果 |
| `send agent_xxx 继续优化` | 发送消息 |
| `kill agent_xxx` | 终止 |
| `clean` | 清理已完成的 |

### 工程化 (`auto_engineer`)

| 操作 | 说明 |
|------|------|
| `lint .` | 代码检查 (ruff/flake8) |
| `format .` | 代码格式化 |
| `test .` | 运行测试 (pytest) |
| `build` | 构建项目 |
| `deps` | 检查过时依赖 |
| `complexity .` | 圈复杂度分析 |
| `security .` | 安全风险扫描 |
| `metrics .` | 代码质量指标 |
| `suggest .` | 改进建议 |
| `info` | 项目信息摘要 |

### 任务管理 (`task_manager`)

| 操作 | 说明 |
|------|------|
| `add 任务描述` | 添加任务 |
| `list` | 列出所有任务 |
| `complete 1` | 标记完成 |
| `in_progress 1` | 标记进行中 |
| `delete 1` | 删除任务 |
| `clear` | 清除已完成的 |

### 工具搜索 (`tool_search`)

```
tool_search 文件        # 搜索与文件相关的工具
tool_search git         # 搜索 Git 相关工具
tool_search 浏览器      # 搜索浏览器相关工具
```

---

## 插件市场

通过 `/plugin` 命令管理插件，支持从远程仓库一键安装。

### 查看可用插件

```
/plugin list                    # 列出所有可用插件（自动同步远程源）
/plugin search 郊狼             # 搜索关键词
/plugin info dglab              # 查看插件详情
```

### 安装插件

```
/plugin install dglab           # 通过插件码安装
/plugin install https://example.com/my_plugin.py   # 从 URL 安装
```

安装后自动：
- 下载插件文件到 `plugins/` 目录
- 在 `plugins_config.py` 中启用
- 尝试动态加载（无需重启）

### 卸载插件

```
/plugin remove dglab_ws         # 卸载指定插件
```

### 更新插件

```
/plugin update dglab            # 重新下载更新
```

### 添加插件源

```
/plugin add-source https://example.com/registry.json   # 同步远程插件源
```

### 插件码注册表

插件码是插件的唯一标识，映射到下载地址。注册表文件：`plugin_registry.json`

---

## 聊天记录

```
/chat save my-session    # 保存当前对话
/chat list               # 列出所有对话
/chat open my-session    # 加载历史对话
```

---

## 自然语言交互

不需要记住命令格式，直接用自然语言：

```
"帮我看看 src/app.py 的第 10 到 20 行"
"搜索项目里所有用到 requests.get 的地方"
"提交代码，消息是修复登录bug"
"统计一下这个项目的代码量"
"打开百度搜索 Python 教程"
"创建一个子agent帮我重构utils.py"
```

AI 会自动选择合适的工具执行。

---

## 使用技巧

1. **引擎选择** — 本地开发用 `ollama`，云端用 `openai`（配 DeepSeek 等）
2. **安全模式** — 日常开发用普通模式，生产环境用人工确认模式
3. **子 Agent** — 复杂任务拆分给多个子 Agent 并行处理
4. **浏览器** — 自动化测试、网页抓取、表单填写
5. **工具搜索** — 不确定用什么工具时，先 `tool_search` 查一下
