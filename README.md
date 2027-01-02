# Lix CLI

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <img src="assets/brand/logo-light.svg" width="240" alt="Lix CLI logo">
  </picture>
</p>

<p align="center">
  <strong>智能编程助手 — 代码编辑 · Git 集成 · 浏览器自动化 · 多 Agent 协作 · 图像生成 · 记忆系统</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-9.6.1-blue" alt="version">
  <img src="https://img.shields.io/badge/python-3.10+-green" alt="python">
  <img src="https://img.shields.io/badge/license-MIT-orange" alt="license">
  <img src="https://img.shields.io/badge/tests-744%20passed-brightgreen" alt="tests">
  <img src="https://img.shields.io/badge/plugins-20-blueviolet" alt="plugins">
</p>

---

## 简介

Lix CLI 是一款基于 Python 的智能编程助手，集成了代码编辑、版本控制、浏览器自动化、图像生成、记忆系统等功能，支持多种 AI 引擎，帮助开发者提升工作效率。

## v8.0 新特性

- **Textual 全屏 TUI（默认）** — 观感按 iFlow CLI 实机抓屏重建（Catppuccin Mocha 配色、不刷背景、95% 宽信息框、双分隔线输入区）；斜杠命令内联菜单、`@` 文件补全、`Shift+Tab` 智能/YOLO/计划三模式环、AI 改文件后的 `+/-` 差异直接画在对话区（首次运行引导配置）。自带**快照出口**（导出 text/svg/html），AI 开发界面时能把渲染结果读回自验。输入 `/tui` 进入，`/snapshot` 随时导出当前界面。
- **Token 感知压缩** — 自动读取 OpenAI 格式返回的 `usage.prompt_tokens`，当 `已用 token / 模型上下文窗口 ≥ 0.7`（可在 `config.json` 设 `system.compress_ratio` / `system.context_window` 覆盖）即触发上下文压缩，消息数阈值作为兜底，避免超窗截断。
- **记忆模式** — 持久化 `MEMORY.md` + 每日日记 + 自动保存聊天记录 + 关键词检索；新增 `/memory mode <companion|work>` 切换与 `/compress` 手动压缩。

## 特性

- **双 AI 引擎** — Ollama 本地模型 + OpenAI 兼容格式（DeepSeek、Grok、硅基流动等）
- **代码编辑与搜索** — 精准替换、批量编辑、符号提取、依赖分析、正则搜索、自动语法检查
- **Git 版本控制** — 完整 Git 操作 + 工作流自动化（smart-commit、changelog）
- **浏览器自动化** — Playwright 驱动，导航、交互、截图、JS 执行、PDF 导出
- **子 Agent 系统** — 多 Agent 并行协作，独立任务分配与结果回收
- **图像生成** — 基于 ComfyUI 在线服务，自然语言/Tag 双模式，支持中文描述
- **记忆系统** — 长期记忆 + 每日日记 + AI 写日记 + 全局搜索 + 自动保存对话
- **远程通信** — PC 与手机 WebSocket 双向通信
- **定时任务** — 支持相对时间、绝对时间、重复任务，到期自动激活 AI
- **系统通知** — 跨平台任务完成通知（Windows / macOS / Linux）
- **MCP 协议** — 19 个插件全部实现 MCP 定义，支持 Function Calling 原生调用
- **进程保护** — 跨平台单实例保护 + 进程优先级提升 + Windows PPL 风格保护 + 看门狗监控 + 优雅关闭
- **19 个插件 161+ 个操作** — 代码编辑、Git、浏览器、工程化、文件管理、图像生成、记忆等
- **双模式界面** — TUI 图形化（主入口，流式输出）+ 传统命令行（`--cli` 备用入口，一次性输出）
- **454 个自动化测试** — pytest 覆盖全部插件和核心模块

## 快速开始

### 安装

```bash
git clone https://gitee.com/shuiyu1123/lix-cli.git
cd lix-cli
pip install -r requirements.txt
```

### 启动

```bash
# CLI 模式
python ai_cli.py

# 指定引擎
python ai_cli.py --engine openai

# Windows 一键启动
launcher.exe
```

## AI 引擎

| 引擎 | 类型 | 说明 |
|------|------|------|
| `ollama` | 本地 | Ollama 本地模型，无需 API 密钥 |
| `openai` | 云端/本地 | OpenAI 兼容格式，支持 DeepSeek、Grok、硅基流动、本地 vLLM 等 |

### 配置示例 (config.json)

```json
{
  "api": {
    "engines": {
      "ollama": {
        "base_url": "http://localhost:11434",
        "model": "gemma4:31b"
      },
      "openai": {
        "api_key": "your-key",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat"
      }
    }
  },
  "system": {
    "default_engine": "ollama",
    "max_history": 50
  }
}
```

## 插件列表 (19 个)

> 更多社区插件请访问 [插件仓库](https://gitee.com/shuiyu1123/xiaoli-cli-plugins)，使用 `/plugin install <插件码>` 一键安装。

### 核心生产力

| 插件 | 操作数 | 说明 |
|------|--------|------|
| `code_editor` | 24 | 代码编辑+搜索。精准替换、批量编辑、find/regex/symbols/imports/callers/todo/structure + 自动语法检查 |
| `git_tools` | 17 | Git 版本控制。status/diff/log/commit/branch + smart-commit/changelog/contributors/stale |
| `cmd_executor` | 1 | Shell 命令执行，跨平台，超时控制 |
| `file_manager` | 10 | 文件系统。list/read/write/copy/move/delete/search/info/mkdir/append |
| `auto_engineer` | 12 | 工程化。lint/format/test/build/deps + 复杂度/安全扫描/质量指标/项目初始化 |
| `task_manager` | 7 | 任务管理。add/list/complete/delete/clear，JSON 持久化 |

### 高级功能

| 插件 | 操作数 | 说明 |
|------|--------|------|
| `sub_agent` | 8 | 子 Agent 系统。spawn/list/status/result/send/kill，多 Agent 并行协作 |
| `browser_auto` | 28 | 浏览器自动化。导航/点击/填写/截图/JS执行/PDF/cookies（基于 Playwright） |
| `gui_auto` | 20 | 桌面 GUI 自动化。基于 Windows UIA，屏幕元素识别/点击/输入/截图（仅 Windows） |
| `ai_image` | — | AI 生图。基于 ai.2x.nz 自然语言生图，异步生成 + WebSocket 进度推送 |
| `image_generator` | 7 | 图像生成。基于 ComfyUI 在线服务，自然语言/Tag 双模式，28 个角色工作流 |
| `memory_plugin` | 11 | 记忆系统。AI 写日记/搜索记忆/管理聊天记录/长期记忆 |
| `scheduler` | 4 | 定时任务。支持相对时间/绝对时间/重复任务，到期自动激活 AI |
| `tool_search` | — | 工具搜索。按关键词发现可用插件 |

### 辅助工具

| 插件 | 说明 |
|------|------|
| `network_tools` | 网络工具。ping/get/status/headers/ip |
| `ai_search` | AI 搜索。jina.ai 智能搜索 + 网页内容提取 |
| `frontend_tester` | 前端测试。HTML/CSS/JS 语法检查、响应式验证 |
| `speech_recognition` | 语音识别。录音 + 语音转文字（Whisper） |
| `audio_player` | 音频播放 |
| `send_image` | 远程模式下发图片到手机 |

## 记忆系统

内置持久化记忆系统，AI 可以记住之前的工作：

| 功能 | 说明 |
|------|------|
| 长期记忆 | `MEMORY.md` — AI 自己维护的精华记忆 |
| 每日日记 | `memory/YYYY-MM-DD.md` — 带时间戳和标签 |
| AI 写日记 | `memory_plugin diary_ai` — 自动标记 [AI观察] |
| 自动保存对话 | 每轮对话后自动存 JSON |
| 上下文压缩 | 超过 50 条自动 AI 总结，保留最近 10 条 |
| 全局搜索 | 搜索 MEMORY + 日记 + 聊天记录 |

```
memory_plugin diary 今天完成了API对接
memory_plugin search 定时任务
memory_plugin remember 用户偏好深色主题
memory_plugin chat_search 图像生成
```

## 远程通信

通过 WebSocket 实现 PC 与手机双向通信：

```bash
/remote bridge my-secret-token   # 启动 Operit2 手机端桥接（推荐，端口 9080，token ≥8 位）
/remote start 9079 mypassword    # 启动旧版 Clawli 本地服务
/remote stop                      # 停止服务（两者都停）
/remote status                    # 查看状态（两者都显示）
/remote ip                        # 查看本机 IP
```

**Operit2 手机端插件（推荐）**：手机装 `integrations/operit2_lix_bridge/dist/lix_bridge.js`
（单文件脚本包，Operit2 ToolPkg API 2.0.1），填上电脑 IP、端口、token 即可：
发消息让电脑上的 AI 干活、流式回传回答与工具调用状态、上传手机文件给电脑。
详见 [integrations/operit2_lix_bridge/README.md](integrations/operit2_lix_bridge/README.md)。

旧版 Clawli 通道（`/remote start`）继续保留可用，与 Lix Bridge 互不干扰。

## 多端互联（Lix Link）

Lix CLI 内置的独立多端互联功能（与上面的手机桥接无关，代码与端口完全独立）。
多台设备经局域网直连或自建中继互联，按设备名 + HMAC-SHA256 确认身份；
A 端可向指定 B 端派发带附件的任务并唤醒其执行，B 端回报进度/结果与回传文件，
任务链可继续委派到 C/D/E…，每跳保留 `root_task_id` / `origin_device` / `hop_chain` 便于溯源。

```bash
# 节点守护进程（每台设备一条；--server 省略即纯局域网直连）
python -m lix_link.daemon --name B --listen 0.0.0.0:9295 --server ws://<中继地址>:9294/ws --key <共享密钥>
# 或在 Lix CLI 会话里
/link start
/link send B 分析这份日志 --file C:/logs/a.txt
/link tasks
```

中继服务端单独开源：https://github.com/shuiyu67/lix-link-server （可选，纯局域网不需要）。

## 安全机制

### 模式切换 (`/safe`)

| 模式 | 说明 |
|------|------|
| **普通模式** (默认) | AI 识别风险，有风险才请求确认 |
| **人工确认** | 所有指令都需要用户确认 |

### 检查流程

```
工具调用 → safety.check()
  ├─ 快速预检（读取/查询类）→ 直接放行
  ├─ 普通模式 → AI 独立分析风险
  │   ├─ safe → 放行
  │   └─ unsafe → 展示风险等级+影响，y/n 确认
  └─ 特殊指令（rm/delete/chmod）→ 始终确认
```

### 代码执行

独立的安全代码执行环境：
- AST 级危险代码检测
- 模块白名单（阻断 25 个高危模块）
- 子进程隔离执行
- 内存限制

## MCP 协议支持

所有 19 个插件均实现 MCP (Model Context Protocol) 定义，支持三种工具调用协议：

| 协议 | 说明 |
|------|------|
| **MCP** | Model Context Protocol 标准定义 |
| **FC** | OpenAI Function Calling 原生调用 |
| **JSON** | 传统 `{"action": "use_tool", ...}` 格式 |

## 图形化交互面板与自定义主题

Lix TUI 在保留全部斜杠命令与纯键盘操作的同时，提供顶部可点击按钮条与同屏覆盖层面板（鼠标点击与键盘双通道操作）：

- **顶栏 `#gui-bar` 按钮**：`☰ 左栏`（`F1`）、`◫ 右栏`（`F6`）、`⌘ 功能`（`Alt+P` 总控）、`⇄ 会话`（`/resume`）、`◉ 手机`（`/remote` 桥接）、`◆ 模型`（`/model`）、`✦ 主题`（`F7` / `/theme`）、`▤ 通知`（`F8` / `/toasts`）。
- **核心快捷键**：`Alt+P` 功能总控、`Ctrl+P` 命令面板、`F1`/`F6` 开关左右栏、`F2` 换模型、`F3` 历史输入、`F4` 工具折叠、`F5`/`Alt+T` 循环主题、`F7` 主题面板、`F8` 通知中心、`F9`/`Ctrl+G` 快捷键速查；会话面板按 `R` 重命名，会话/主题/模型面板按 `D` 删除（均弹二次确认框）。
- **非模态通知条**：不遮挡输入框，点击通知条或空闲时按 `Esc` 可立即关闭（默认自动隐藏），`F8` 通知中心支持一键清空。
- **首启多步向导（`/setup`）**：首次启动自动进入 4 步向导（`1/4` 欢迎 → `2/4` 选默认模型 → `3/4` 选主题 → `4/4` 完成摘要），支持下一步 / 上一步 / 跳过并持久化偏好；日常启动不打扰，随时可用 `/setup` 重新进入。
- **自定义主题（目录 `~/.lix/themes/`）**：支持内置 `obsidian` / `amber` / `paper` 与以下两种自定义格式（可在 `F7` / `/theme` 面板粘贴导入，缺省变量自动从 `obsidian` 继承，切回内置主题可直接 `/theme obsidian`、按 `F5` 或在 `F7` 面板选择 `obsidian`）：

**A 类：结构化 JSON**（`~/.lix/themes/midnight.json`，支持 `#RGB` / `#RRGGBB` / `rgb(r, g, b)`）：

```json
{
  "meta": { "description": "午夜蓝" },
  "colors": {
    "bg": "#12141a", "bg-light": "#1b1e27", "border": "#333947",
    "text": "#e6e8ee", "accent": "#7aa2f7", "error": "#f7768e"
  }
}
```

**B 类：Textual CSS**（`~/.lix/themes/ocean.tcss`，安全隔离：禁 `@import` / 外链 `url(http...)` / 脚本）：

```css
$bg: #10161d;
$text: #e2e8f0;
$accent: #38bdf8;
```

## 命令列表

| 命令 | 说明 |
|------|------|
| `/help` | 显示帮助 |
| `/safe` | 切换安全模式 |
| `/model` | 打开模型面板 / 切换（`/model <名称>`） |
| `/model add` | 添加模型：填参数 → 测连 → 确认 → 保存 |
| `/model test [名称]` | 重测连通性 |
| `/model rm <名称>` | 删除模型 |
| `/theme` | 打开主题面板（`F7`），或 `/theme <名称>` 直接切换（如 `/theme obsidian`） |
| `/setup` | 重新进入 4 步首启引导向导（模型 + 主题配置） |
| `/team` | Team Agent 多模型协作面板与指令 |
| `/budget` | 查看/设置四级执行预算（会话 / 任务 / 单轮 / 单工具） |
| `/plugin` | 插件面板与插件市场管理（`list` / `install` / `remove` / `update`） |
| `/toasts` | 打开通知中心（`F8`） |
| `/chat save/list/open` | 聊天记录与工作区管理 |
| `/file.read <路径>` | 读取文件 |
| `/remote` | 手机桥接配置面板与远程连接命令 |
| `/link` | 多端互联：`/link start\|stop\|status\|peers\|tasks\|send <设备> <提示词> [--file 路径]\|result <task_id>\|cancel <task_id>\|config` |
| `/notify` | 切换任务完成通知 |
| `/scheduler` / `/remind` | 管理定时任务 |
| `/memory` | 管理记忆系统 |
| `/tui` | 切换 TUI 模式 |
| `/diff` | Diff 显示方式（弹窗 / 主终端内 / 关闭） |
| `/quit` | 退出 |

## 运行模式

TUI 是主入口，启动即进；CLI 保留为备用入口，适合脚本化/最小依赖场景；headless 给评测 / 容器 / CI 用。

```bash
python ai_cli.py           # TUI（默认）
python ai_cli.py --cli     # CLI 备用入口
```

TUI 与 CLI 能力一致，差异只有一处：**TUI 流式逐字输出，CLI 一次性输出**。

### Headless 一次性执行（评测 / 容器 / CI）

```bash
# 直接给指令，跑完退出（退出码 0=成功，1=模型调用失败，130=中断）
python ai_cli.py --prompt "把 src 里的 print 改成 logging" --safe off

# 从文件读指令；不传 --prompt 时也认环境变量 INSTRUCTION_FILE（Harbor / 评测注入）
python ai_cli.py --prompt-file task.txt --safe off

# 指定模型 / 可选单轮工具循环上限 / 不打印任何提示
python ai_cli.py -p "解释 README" --model gpt4o --max-loops 40 --quiet
```

- `--safe {off,normal,manual}`：非交互环境没有 TTY，需要人工确认的写/执行类工具会被安全层直接拒绝；
  评测里要真改文件必须显式 `--safe off`（无限制模式）。
- 工具循环**默认不限轮次**（模型给出最终回答即结束）；`--max-loops N` 只是可选安全阀，
  `<= 0` 或不传都表示不限。
- 模型调用失败（401 / 404 / 429 / 5xx、连接失败、`base_url` 缺失、协议适配器报错、ESC 取消）
  会中止本轮并把错误写到 stderr，退出码 1；工具自身失败（参数错 / 被安全层拒绝）只记日志并回执给模型。
- 日志写 `LIX_DATA_DIR/lix_cli.log`（可用 `LIX_LOG_FILE` 覆盖；交互模式默认工程根目录），
  TUI 的 `/log` 显示同一路径；headless 下日志不再上屏，stderr 只留错误原文。
- 模型可以完全不走 `config.json`，由环境变量注入（Harbor 的 `OPENAI_BASE_URL/OPENAI_API_KEY` 直接可用）：

```bash
export LIX_BASE_URL=http://127.0.0.1:4011/v1   # 或 OPENAI_BASE_URL
export LIX_API_KEY=sk-xxx                      # 或 OPENAI_API_KEY
export LIX_MODEL=<模型别名>                     # 或 OPENAI_MODEL
export LIX_DATA_DIR=/tmp/lix-data               # 可选：数据目录（工程目录只读时自动回退到临时目录）
export LIX_CONFIG_FILE=/tmp/lix-config.json     # 可选：配置文件路径（不存在也能跑）
export LIX_LOG_FILE=/tmp/lix-data/lix_cli.log   # 可选：日志文件路径
```

- headless 下自动关闭：进程保护（单实例锁 / 看门狗 / SIGTERM handler）、桌面通知、启动横幅与工具加载提示；
  stdout 只留模型回答（无用户 ID 装饰、无展示层截断），错误走 stderr。
- Linux / macOS / 容器只需核心依赖：`pip install -r requirements-core.txt`
  （不含 `pywin32 / mss / pyautogui / pygame / opencv-python / Pillow / numpy / ascii-magic`）。

## 项目结构

```
lix-cli/
├── ai_cli.py                   # 主入口
├── launcher.py                 # 智能启动器
├── config.json.example         # 配置模板
├── easter_egg.py               # 彩蛋
├── lix_core/                  # 核心模块
│   ├── cli_core.py             # 主循环 + 提示词构建
│   ├── cli_base.py             # 初始化 + 引擎/插件加载
│   ├── cli_tools.py            # 工具调用执行
│   ├── cli_clawli.py           # 远程模式
│   ├── cli_code_exec.py        # 代码执行
│   ├── cli_display.py          # 显示输出
│   ├── cli_history.py          # 聊天记录
│   ├── config.py               # 配置管理
│   ├── constants.py            # 常量定义
│   ├── fc_tools.py             # MCP → FC 格式转换
│   ├── memory.py               # 记忆系统
│   ├── notification.py         # 跨平台系统通知
│   ├── plugin_manager.py       # 插件管理器
│   ├── safety.py               # 统一安全层
│   ├── sandbox.py              # 代码安全沙箱
│   └── tui.py                  # TUI 界面
├── ai_engines/                 # AI 引擎
│   ├── ollama_engine.py
│   └── openai_engine.py
├── plugins/                    # 插件 (19 个)
│   ├── code_editor.py
│   ├── git_tools.py
│   ├── cmd_executor.py
│   ├── file_manager.py
│   ├── auto_engineer.py
│   ├── task_manager.py
│   ├── sub_agent.py
│   ├── browser_auto.py
│   ├── gui_auto.py
│   ├── ai_image.py
│   ├── image_generator.py
│   ├── memory_plugin.py
│   ├── scheduler.py
│   ├── tool_search.py
│   ├── network_tools.py
│   ├── ai_search.py
│   ├── frontend_tester.py
│   ├── speech_recognition.py
│   └── send_image.py
├── skills/                     # 技能
├── image_engine/               # 图像识别引擎
├── tests/                      # 测试套件 (454 用例)
├── love.txt                    # 彩蛋情话
└── about.txt                   # 关于信息
```

## 测试

```bash
# 运行全部测试
python -m pytest tests/ -v

# 语法检查
python -c "import py_compile; py_compile.compile('ai_cli.py', doraise=True)"
```

## 插件开发

Lix支持 `Liugin`（自研协议）和 `Plugin`（通用协议）两种类名，均可被插件管理器自动识别：

```python
class Plugin:
    """我的插件"""

    def __init__(self):
        self.usage = "使用说明"
        self.cli = None

    def set_cli(self, cli):
        self.cli = cli

    def get_tool_info(self):
        return {
            "name": "my_tool",
            "description": "工具描述",
            "keywords": ["关键词"],
            "usage": self.usage
        }

    def get_mcp_definition(self):
        return {
            "name": "my_tool",
            "description": "工具描述",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "args": {"type": "string", "description": "参数"}
                }
            }
        }

    def handle(self, args: str) -> str:
        return "处理结果"
```

## 许可证

[MIT License](LICENSE)

## 链接

- Gitee: https://gitee.com/shuiyu1123/lix-cli
- 插件仓库: https://gitee.com/shuiyu1123/xiaoli-cli-plugins
- [更新日志](CHANGELOG.md)
- [使用指南](HELP.md)

## 任务提示音

任务完成 / 待确认 / 特殊节点 三种事件三种音色（`assets/sounds/`）：

| 事件 | 音色文件 | 来源 |
|---|---|---|
| 任务/AI 回复完成 | `done.mp3`（Steam 成就音） | 爱给网 aigei.com |
| 待确认（PLAN 等） | `notify.mp3`（微信气泡音） | 爱给网 aigei.com |
| 特殊节点（PLAN 批准开工/向导完成） | `special.mp3`（隐藏要素发现音） | 爱给网 aigei.com |

TUI 里 `/sound` 开关；`config.json` 的 `sound` 段可调音量（`volume` 0~1）。pygame 缺失时自动静默。
