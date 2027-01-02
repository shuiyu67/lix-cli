# 更新日志

所有重要更改都记录在此文件中。格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)。

---

## v10.0.1 (2027-01-02) — 临时快照：TUI 全面 GUI 交互化改造（第一阶段落地，未完结）

> 本版本为**临时开发快照提交**（用户要求先以 10.0.1 暂存已写代码，剩余任务交由后续会话接续）。功能主体可跑，全量 pytest 854 passed / 30 skipped，新增交互测试 15 passed，GUI 真渲染 5 张 SVG 证据通过；但仍存在 B 类 CSS 主题注入不完整、多页向导未实现、真鼠标点击全链路未测等已知缺口，完整清单与接续提示词见 `docs/PLAN_TUI_GUI.md`。

- 新增 `lix_core/tui_controls.py`：LayoutPrefs（布局/主题 JSON 持久化）、ToastCenter（非模态通知+进度）、PanelSpec/PanelField 声明式面板描述、ThemeRegistry（内置三主题 + A 结构化 JSON + B CSS 导入/校验/保存/删除）
- 新增 `lix_core/tui_forms.py`：FormOverlay 固定控件池表单/确认框覆盖层（避开 ModalScreen 剪枝死锁，支持按钮点击与 Esc/Enter 键盘通道、字段校验、Tab 焦点顺序）
- 新增 `lix_core/tui_hub.py`：ControlHub 统一面板中枢（总控、会话、工作区、模型、Team Agent、Lix Link、状态/预算、插件、主题、通知、remote bridge 表单、模型新增表单、首启引导表单、不可逆操作 F4 确认与 R/D 快捷键）
- 修改 `lix_core/tui.py`：顶栏 GUI 按钮条 `#gui-bar`、底部通知条 `#toast-bar`、CommandPalette 行点击与面板快捷键透传、控制面命令兼容拦截（C2）、`_system`/正文非代码段 Markdown 富文本渲染（E1）、主题切换/导入持久化、首启非模态引导提示（F3 轻量版）
- 修改 `lix_core/session.py`：补 `rename_session` / `delete_session` 会话管理能力

## v10.0.0 (2027-01-02) — 全场景通用 Agent：执行引擎 / Team Agent / 跨端交互

v10.0.0 是一次架构级大版本，把 Lix CLI 从单模型串行智能体升级为「并发执行引擎 + 多模型多角色协作 + 跨端互联 + 预算守卫」的全场景通用 Agent。全程经 G1-G6 阶段门与整机真机实测（839 passed / 30 skipped），规划案见 `docs/PLAN_v10.0.0.md`。

### 新架构：执行引擎（G2）

- **`lix_core/orchestration/` 包**：把主链路从「串行工具循环」升级为「并发执行器 + 四级预算守卫 + 事件日志 + 媒体协商」，为后续 Team Agent / 跨端提供统一底座
- **并发执行器**：同轮多个只读工具调用走并发路径（read 组并发、write+exec 组串行），工具调用按 `ToolCallSpec` 预登记，执行结果按下标回填，顺序与调用序号一致；批超时对在飞调用立即标记 timeout
- **四级预算守卫**：会话 / 任务 / 单轮 / 单工具四级，取最小剩余，触发即本地确定性收尾并列出未完成项（含 tool_call_id 与原因），不自动续跑扣费；参数 `--budget-session/task/turn/tool`，env `LIX_BUDGET_*`，任一级设 0 或 `LIX_BUDGET_DISABLED=1` 全关
- **调用级媒体隔离**：`begin_invocation`/`end_invocation` 按调用隔离媒体上下文，worker 禁写历史，避免并发执行互相污染媒体回传
- **事件日志**：环形 5000，记录 tool_start/tool_end/batch_summary/budget_warn/budget_finalized

### Team Agent（G3/G4，默认启用）

- **默认启用**：`ENABLE_TEAM_AGENT = True`，`/team` 命令族随插件加载直接注册可用，不隐藏；`/team off` 销毁全部角色 engine 回到单模型路径（AC-10）
- **四维探测（D1）**：`/team probe` 对注册表模型做健康 / 能力 / 延迟 / 成本探测；数据源仅 `model_registry` 全集；密钥绝不回显，未声明能力一律 `unknown` 不推断；单模型超时/鉴权失败不影响其余模型
- **引擎池（D2）**：`RoleEnginePool` 按 `(session_id, model_name)` 缓存角色引擎，凭据隔离，三路径 `dispose_all` 清理；鉴权失败抛 `EngineAuthError`
- **plan 闸门（D3）**：职能分配表 schema 校验（必填 / 环 / retry / model 归属），改选模型后旧 plan 置 stale 要求重新确认；未确认 `team_plan` 时派发次数为 0
- **真实分派与三级降级（D4/D5）**：DAG 拓扑分派、角色历史独立不写主会话；L1 单角色 fallback ≤1 次；L2 失败 >50% 整体降级；分歧结论并列汇总不静默取其一；机械裁定 `unverified` 禁止宣称「已全部验证」
- **命令族**：`/team on|probe|models|plan|status|off`；模型名支持含空格（如「Lix auto 4019」）
- **成本护栏**：`LIX_TEAM_BUDGET_USD` 限额，触发即停派

### 跨端交互（G5）

- **Lix Link 2.0 协商（B1）**：`auth.hello/auth.ok` payload 新增 `capabilities` 加法字段（`batch.fanout/1` / `reconnect.resume/1`）；1.0 解析器对未知键忽略不报 `INVALID_MESSAGE`，1.0 节点与 2.0 节点互通
- **断线续查与去重（B2）**：重连后 ≤5s 恢复 pending 任务状态，`(task_id, seq)` 去重不重复重放，终态任务绝不重新执行/查询
- **多端扇出（B3）**：一次提交向多端派发，不支持 `batch.fanout/1` 时退化为逐端串行；冲突结论并列汇总；`result_id` 幂等去重
- **检查点（C3）**：`CheckpointStore` 会话级检查点，默认仅存内存，落盘默认关闭（0600，仅非敏感字段）
- **进度面板（C2）**：TUI 右栏新增 `#insp-team` 面板，展示预算 / 并发 / Team 状态，三主题自适应，极简模式隐藏

### G1 契约冻结

- **`image_input` 默认开**：新模型默认启用图像输入，旧配置不动（向后兼容）；上游协议不收图自动退回纯文本不报错；`LIX_*_INPUT` 仍为强制覆盖（含强制关）
- **LK-08 定向验证**：1.0 解析器对未知 payload/信封键放行转发，不报 `INVALID_MESSAGE`
- **标准任务集**：100 题（5 类 × 20）+ 基线采集脚本，`--selfcheck` 100/100 验证任务集自洽

### 真机修复

- **FC 空内容兜底**：上游 tool_calls 轮返回 `None` 时不再触发 `_process_code_blocks(None)` 崩溃
- **通用工作目录 `LIX_CWD`**：配置即可覆盖进程工作目录，评测与用户同一默认；不设保持启动目录
- **`/team models` 含空格模型名**：按子命令原始串逗号切分，不再被 Windows shlex 拆碎误报

### 兼容性

- 9.x 配置、插件接口、`lix-link/1.0` 帧与错误码、TUI 三主题、`sub_agent.py`、`safety.py` 全部零改动；评测与用户同一安装包同一默认行为，无评测分支开关
- 全量测试 **839 passed / 30 skipped**（v9.6.2 基线 745/30，+94 零回退）

---

## v9.6.2 (2027-01-02) — TUI 流畅度修复与输入体验

- **流式渲染合帧（主修复）**：此前引擎每个流式分片都直接投递一次 UI 消息并各做一次 DOM 查询与滚动（effort=max 思考流每秒数十片），UI 消息队列被打满导致严重卡顿与输入延迟；现改为引擎线程仅加锁入缓冲，UI 侧 66ms 定时器统一落屏，滚动每批一次，思考块 100ms 节流重画
- **长文降帧**：打字机气泡正文超 4000 字后渲染间隔自动放宽（0.045s → 0.11s），每帧字符数按真实间隔补偿，总显示速度不掉，消除长回答尾段的每帧全量重排卡顿
- **流结束冲缓冲**：`_stream_finish` 先同步冲缓冲再收尾，保证不丢尾部文字
- **vim 模式默认改关**：旧默认开存在陷阱——误按一次 Esc 进入 NORMAL 模式后字母被当 vim 指令吞掉（`x` 删字、`u` 撤销），症状即"快打字输入不进去"；现默认 INSERT 直打，需要 vim 用 `/vim` 开或配置 `vim_mode: true`
- **修复 spinner 不转**：Textual `Widget.__init__` 内部 `self._animate = None` 实例属性会盖掉 `ThinkingSpinner` 同名类方法，导致定时器注册到 `None`、「思考中」转圈永远停第一帧；方法改名 `_spin_tick` 并加注释防回归
- **升级 textual 7.4.0 → 8.2.8**：上游 8.2.8 修复按键解析 bug（#6592 等），全量测试零破坏
- **新增回归测试** `tests/test_tui_fast_typing.py`：流式渲染进行中 40 键零间隔连发，断言无丢键无乱序
- **测试**：全量 746 passed / 30 skipped

---

## v9.6.1 (2027-01-02) — 补齐 TUI 三主题与极简/持续模式

- **修复 v9.6.0 漏提交**：v9.6.0 发版时仅收口 Lix Link 相关文件，导致此前已完成的 TUI 三主题改造、极简模式与持续模式留在工作区未发布；本版全量合入
- **TUI 三主题**：`obsidian` / `amber` / `paper` 三套语义色板（28 个语义名 + `$faint` / `$border-strong`），`paper` 的 SUCCESS/WARNING 做无障碍修正；移除 emoji 图标，统一用几何符号
- **极简模式**：新增 `lix_core/minimal_tools.py`，对齐 dsh minimal 的 `bash` / `pwsh` / `str_replace_editor` 三工具与对应安全分级
- **持续模式**：新增 `lix_core/persistent_mode.py`，交互式先确认预算、非交互默认 2 小时的 Harness 通用持续执行
- **安全策略补齐**：`lix_link` 的 `start_node` / `stop_node` 显式登记进 `TOOL_POLICY.write_ops` 与 `PLAN_WRITE_RULES`，修复 `test_every_operation_explicitly_classified`
- **测试**：`test_minimal_mode.py` + `test_persistent_mode.py` + `test_lix_link_client.py` 共 58 passed / 1 skipped；全量 745 passed / 30 skipped（同步修正 `test_model_registry` 对内置 Lix auto 的隔离，消除历史断言遗留）

---

## v9.6.0 (2027-01-02) — 多端互联 Lix Link（独立内置功能）

- **新增内置多端互联功能 `lix_link`**：Lix CLI 各设备之间经局域网直连或自建中继服务器互联，按设备名 + HMAC-SHA256 挑战应答确认身份，支持任意数量节点（A/B/C/D/E…）扩展，独立于 `lix-apk` 手机桥接体系（不共用端口与代码）
- **跨设备派发任务并主动唤醒**：`/link send <设备> <提示词> [--file 路径]` 或 `lix_link` 工具 `send` 操作，向指定设备投递任务提示词并可附带多个附件（SHA256 + 大小校验、文件名消毒、默认单文件 16MB/合计 48MB），目标端接单后自动唤醒 Lix CLI 子进程执行
- **状态/进度回报与文件回传**：目标端执行期间按 `seq` 单调递增上报 `task.event`（进度 0–100、阶段、消息），完成后回报 `task.result` 并回传 `outbox/` 或 `<lix_link_return>` 指定产物文件；来源端接收后落盘到 `results/<task_id>/files/` 并返回路径
- **多跳链路与来源追踪**：任务可继续委派到更多端（A→B→C→D→E），每跳继承 `root_task_id` / `origin_device`，记录 `parent_task_id` / `source_device` / `hop_chain` / `report_to`；内置跳数上限与环路检测（`HOP_LIMIT_EXCEEDED` / `CYCLE_DETECTED`）
- **两种组网方式**：纯局域网直连（节点监听 9295，`--mode direct`）或经中继服务器跨网（默认 9294，`/ws`）；`auto` 模式直连优先、失败回退中继；中继按 `to` 路由且不执行模型，离线消息暂存（SQLite WAL，默认 TTL 24h），节点断线重连自动补投
- **安全与隔离**：传输层来源校验（`ack/event/result` 只认已认证的 `from == 目标设备`，不采信 payload 自报字段）；±120s 时间窗 + nonce 防重放；同名冲突 `4409`（`--allow-takeover` 可接管）；子进程只读取脱敏配置，env 与任务目录不含网络密钥；支持 `device_keys` 分设备密钥
- **使用入口**：TUI/CLI 斜杠命令 `/link start|stop|status|peers|tasks|send|result|cancel|config`；模型工具 `lix_link`（`send/status/result/events/peers/list_tasks/cancel/start_node/stop_node`）；节点守护进程 `python -m lix_link.daemon --name <设备名> ...`；中继服务端单独开源：https://github.com/shuiyu67/lix-link-server
- **测试**：客户端单测 `tests/test_lix_link_client.py`（19 例）+ 服务端 41 例 + 黑盒验收 43 例全部通过

---

- **读取工具 `read` 统一支持媒体直传**：传入图片/音频/视频路径时按魔数优先、扩展名兜底识别媒体类型；模型配置勾选对应能力（`image_input` / `audio_input` / `video_input`）后，文件内容按**当前模型协议原生格式**随文本的「文件元信息」块一起回传给模型；文本文件继续按原有行号输出，行为不变
- **文本元信息随媒体同发**：`role=tool` 消息以 `[text(元信息), media_part]` 形式发送，包含文件名、完整路径、类型/MIME、字节数（附 KB/MB）、修改时间、图片尺寸（PNG/JPEG/GIF/WEBP/BMP）、WAV 采样率与声道、模型协议与传输方式；解析不到的字段不编造
- **按当前模型协议直接产出原生 part**：`openai_chat` 用 `image_url` / `input_audio` / `audio_url` / `video_url`；`anthropic` 用 `image.source.base64`；`google` 用 `inlineData`；`openai_responses` 用 `input_image`。同步修复三个协议适配器此前会把 `role=tool` 中的媒体静默拍平成文本丢弃的问题
- **未勾选或不支持时明确降级**：返回「该模型不支持图片/音频/视频输入（需勾选 X_input）」及完整文件元信息，不静默失败；超体积限制同样给出明确说明（图片 8MB / 音频 20MB / 视频 32MB）
- **历史媒体瘦身防上下文膨胀**：对话历史仅保留最近 2 条媒体 part，更早的降级为纯文本元信息占位，避免 base64 每轮重发
- **环境变量与测试**：`env_model_entry` 支持 `LIX_IMAGE_INPUT` / `LIX_AUDIO_INPUT` / `LIX_VIDEO_INPUT`；新增 `tests/test_multimodal_read.py`（9 例）与协议层媒体保留用例，四协议 × 勾选/未勾选端到端实测通过

---

## v9.5.0 (2027-01-01) — 全面通用 Agent 能力

- **定位升级为全场景通用智能体**：系统提示词从「编程施工助手」升级为通用 Agent（编程、网页信息与搜索、办公文档/表格/数据、脚本与定时自动化、多工具编排）；移除原提示词里已不存在或已合并的幽灵工具引导（旧版引导模型调用独立的 `code_search` 工具，实际已并入 `code_editor`；默认未装 `browser_auto` 插件时不再误导模型直接调用它），改为准确列出 8 类真实内置工具
- **新增 `office_tools` 通用办公与数据工具**（`plugins/office_tools.py`，纯标准库零第三方依赖读写）：
  - `read`：读取 `.docx`（段落+表格保序转 Markdown）、`.xlsx`（共享字符串/内联字符串/多工作表/稀疏单元格列对齐/分页行读取）、`.csv/.tsv`（自动兼容 UTF-8 BOM 与 GB18030）、`.json/.jsonl`、`.pdf`（`pypdf` 优先 + stdlib 文本流兜底，提不到文字明确报错不编造）
  - `write`：零依赖生成合法 `.docx`（标题层级/列表/表格边框）与 `.xlsx`（多工作表、二维数组或对象数组自动表头、中文 UTF-8）、写 UTF-8 BOM `.csv`（Excel 双击不乱码）、`.json/.txt/.md`
  - `stats` / `query`：数值列 sum/mean/min/max 与文本列去重统计；按条件（`== != > >= < <= contains`）筛选和列投影，不使用 `eval`
  - 安全分级：`safety.py` 中 `read/stats/query` 归只读、`write` 归写操作；Plan 模式只放行只读操作
- **长短任务自适应与思考自主**：简单任务一次思考直接出（一次写全、不拆多轮小改、不写多余计划书），长任务分步去做（≤5 步清单、按结果反馈推进）；思考深度由模型自主决定，客户端 `thinking_default` 为空时不再拿首个挡位强塞 `reasoning_effort`
- **去复述与去停工**：移除系统提示词中的强制复述步骤与「问完就停下等回答 / 一次只做一步 / 强制先列 3–7 步计划」等短任务刹车；非交互模式下非关键歧义按合理假设先做
- **非交互执行兜底修复**：修复「只说不做」提示布尔标记只生效一次的问题（改为上限 3 次计数）；修复 headless 下模型以问句或后续计划收尾时直接误判完成任务退出的问题（真实任务自动续跑上限 3 次，纯寒暄输入不误拦）
- **客户端默认思考参数**：用户未显式选择思考挡位时不强行下发 `reasoning_effort`，由模型/服务端自主决定思考长短

---

## v9.4.2 (2026-12-29) — 内置官方免费入口 Lix auto（元旦活动）

- **模型列表内置 `Lix auto`**：`/model` 或 TUI `/model` 选择器可直接切换，无需手动填写 base_url 或 API Key；全新未配置模型时默认选中 `Lix auto`，开箱即用
- **官方活动网关**：内置地址指向官方免费活动入口，客户端自动附带 `X-Lix-Client` 标识头；活动未到开始时间时界面直接显示「未到活动时间」及开启时间，到点由服务端自动开放
- **切换模型修复**：`set_registry_model` 现在同步刷新 `extra_headers` 与 `protocol`（此前切换后自定义请求头与协议类型不更新）
- **删除内置条目**：对 `Lix auto` 执行删除改为本地隐藏（写入 `lix_auto.hidden`），可随时恢复；环境变量注入模型的评测模式不注入内置入口

> 注：本次发布不改动 `deploy/frontierharness`，FrontierHarness Eval / Arena 评测仍沿用 v9.4.0 部署包。

---

## v9.4.1 (2026-12-26) — Bridge 取消语义修复

修复手机端通过 Lix Bridge 点击「停止」时可能收到上一轮回答的问题：

- **按连接与请求 ID 登记取消事件**：接收消息并取得忙锁时即登记，只接受同一 WebSocket 上、与当前请求 ID 一致的取消；兼容旧客户端省略 ID 的用法，避免多客户端互相干扰
- **附件处理与生成期间均可取消**：附件保存阶段收到取消就跳过后续文件和模型调用；生成期间复用现有 CLI 轮间取消机制并停止转发增量
- **明确的终止帧**：释放忙锁后发送 `{"type":"done","id":"r1","cancelled":true,"content":""}`，不再回传历史回答；保留原有终止帧类型并更新协议说明
- 取消不中断已在执行的底层模型请求或工具，也不会撤销已写入文件；客户端应等待终止帧再发下一条

验证：`tests/test_bridge_server.py` 在 websockets 12.0 / 17.4 下各 21 项通过；Operit2 联调 15 项通过；Android 15 模拟器联调及连续取消 65 轮无串答。

> 注：FrontierHarness Eval / Arena 当前评测仍以 v9.4.0 部署包为准，本次发布不改动 `deploy/frontierharness`。

---

## v9.4.0 (2026-12-24) — Headless 非交互入口 + Linux / 容器兼容

为 FrontierHarness Eval（Harbor + Runta）这类评测环境补齐「一次性跑完即退出」的能力：
不读 stdin、不进 TUI/CLI 循环、不依赖交互终端，只靠环境变量注入模型即可运行。

### Headless 入口

- **`main()` 参数解析**：`--prompt/-p`、`--prompt-file`、`--safe/--permission-mode {off,normal,manual}`、
  `--model`、`--max-loops`、`--headless`、`--quiet`；不传 `--prompt` 时自动读环境变量
  `INSTRUCTION_FILE`（Harbor `CommandAgent` 的注入方式）
- **`AICLI.run_headless()`**：设安全模式 → 可选切模型（注册表名或 `model` 字段值都认）→
  `process_conversation()` → 会话落盘；**退出码 0 / 1 / 130**，模型调用失败（401、端点不存在、
  连接失败、base_url 缺失等）走 stderr 并返回 1
- headless 下自动关闭：进程保护（单实例锁会让并发 trial 互踢；看门狗线程 + SIGTERM handler 会干扰退出码）、
  桌面通知、启动横幅、工具加载提示；`_display_response` 纯文本直出（无 `[用户ID: …]`、无展示层截断）
- FC 工具调用提示行按输出通道分流：TUI 走 Rich 标记，CLI 走 ANSI（非 TTY 下 colorama 自动剥离，
  管道/评测日志里不再出现字面量 `[green]`）

### 模型配置环境变量注入

- **`config.env_model_entry()`**：`LIX_BASE_URL > OPENAI_BASE_URL > LIX_API_BASE`、
  `LIX_MODEL > OPENAI_MODEL`、`LIX_API_KEY > OPENAI_API_KEY`，外加
  `LIX_MAX_INPUT / LIX_MAX_OUTPUT / LIX_THINKING_EFFORT / LIX_PROTOCOL / LIX_MODEL_NAME`
- `model_registry.list_models()`：`config.json` 里没有任何模型时回退到环境变量拼出的隐式模型
- `config.load_config()/save_config()` 动态读 `LIX_CONFIG_FILE`；`add_model()` 在完全空白配置下
  不再造 `base_url` 为空的幽灵条目，首条模型自动成为 current
- 安全层非 TTY 提示文案 `/mode unrestricted` 改为真实存在的 `/safe off`（保留 `unrestricted` 字样）

### Linux / 容器兼容

- 新增 **`requirements-core.txt`**（colorama / requests / openai / jedi / textual / rich / websockets / pyyaml），
  `requirements.txt` 补上此前漏掉的 `websockets`、`pyyaml`
- **`LIX_DATA_DIR`**：chat_history / memory / MEMORY.md / agents / `.fc_support.json` 的根目录；
  工程目录只读时自动回退到系统临时目录（`data_dir()`）
- 日志文件：`LIX_LOG_FILE` 可指定；默认写 `LIX_DATA_DIR/lix_cli.log`（工程目录只读时 `data_dir()` 自动回退临时目录），打开失败退回只上控制台，不再因 cwd 只读而崩
- 验证：屏蔽 `win32* / msvcrt / winsound / cv2 / PIL / pygame / mss / pyautogui / numpy` 等
  桌面与 Windows 专属包后，`AICLI()` 仍能正常构造并加载 24 个工具

### 工具循环与错误处理

- **去除 20 轮上限**：`process_conversation` 的 `max_loops` 默认改为 `None`（不限轮次，模型给出
  最终回答即结束）；`--max-loops N` 保留为可选安全阀（`<= 0` 也表示不限），触顶时才输出
  「已达到最大处理次数」并记 `WARNING` 日志。`websocket_server.py` 两处 clawli 循环同步改为
  读 `cli.max_loops`（默认不限），不再硬编码 10 轮
- **模型返回错误处理**：`process_conversation` 每轮先判定模型返回是否为错误（`_headless_error_text`），
  命中即记入历史、写 `ERROR` 日志并结束本轮，不再把错误文案当普通回答继续解析/催办；
  `_headless_error_text` 补齐协议适配器 `describe_error` 文案（`anthropic: 认证失败（401）`、
  `端点不存在（404）`、`限流或额度不足（429）`、`API key 无效（400）`、`权限不足或未开通（403）`、
  `<proto>: HTTP <code> — …`）与 `[AI请求已取消]`；`generate_response` / `_generate_by_protocol`
  所有失败路径统一走 `_fail()` 记 `ERROR` 日志；`_handle_fc_response` 解析失败不再静默吞掉
  （`WARNING` 日志）；工具失败判定抽成 `_is_tool_error()`（覆盖 `[内部错误]` 等 ToolResult 前缀），
  工具失败只记日志、不影响退出码
- **修复日志**：
  - 日志路径统一由 `config.log_file_path()` 决定：`LIX_LOG_FILE` > `LIX_DATA_DIR/lix_cli.log`
    （不再写共享的 `/tmp/lix_cli.log`，256 并发 trial 各写各的）；TUI `/log` 命令改用同一路径
  - `_setup_logging()` 显式把文件 handler 挂到 root logger（不依赖 `logging.basicConfig`——
    root 已有 handler 时它是 no-op，文件 handler 会静默挂不上）；支持重复调用（重载时摘掉旧 handler）
  - headless 下不挂控制台 handler：stderr 只留错误原文，全量日志走文件
  - 噪声 logger 补充 `websockets` / `websocket` / `comtypes` / `textual`；`lix_core/__init__.py`
    静音 `RequestsDependencyWarning`（urllib3 版本不匹配时混进 stderr）
  - `run_headless` 关键节点（开始 / 模型错误 / 失败 / 完成 / 异常）写日志，错误路径不再产出 0 字节日志文件
- `deploy/frontierharness/lix-agent.json` 的 `run` 显式设 `LIX_LOG_FILE=$STATE/lix-data/lix_cli.log`

### 测试

- 新增 `tests/test_headless.py` 16 例：参数解析、env 模型注入（LIX_* 与 OPENAI_*）、
  假 OpenAI 端点端到端（FC 工具调用 → 安全层执行 → 收尾文本 → 退出码）、
  非 TTY normal 拦写 / off 放行、401 与空配置退出码、`--model` 覆盖、错误文本判定
  （含协议适配器文案 / ESC 取消 / 正常回答不误判）、默认不限轮次（25 轮工具调用跑通）、
  显式 `--max-loops 3` 仍封顶、anthropic 401 退出码 1、`_is_tool_error` 判定、日志路径与落盘
- 新增 `tests/_e2e_headless_runner.py`：真子进程 + `stdin=DEVNULL` 模拟 Harbor 调用，
  覆盖 `--prompt`、`INSTRUCTION_FILE`、normal 拒写、端点不可达四场景
- 全量 **643 passed / 29 skipped**（上一版 627 passed）

### 部署包（deploy/frontierharness/）

- `build_lix_package.py`：打 Linux 评测包 `jobs/lix-cli-9.4.0.tar.gz`（源码 + 插件 + 技能 +
  资源 + `requirements-core.txt`，不打 tests/config.json/运行时数据），并校验 `lix-agent.json`
  的版本号与 uploads 一致
- `merge_into_suite.py`：把 `lix-agent.json` 合并进上游 `suites/baseten-eval.json` 的
  `agents[]`（幂等，`--check` 只校验；不依赖上游文本替换格式）
- `lix-agent.json`：`CommandAgent` 条目——install 装 python3/pip、解包 `/opt/lix`、
  `pip install --target /opt/lix/vendor`，run 注入 `LIX_HEADLESS=1` / `LIX_DATA_DIR` /
  `LIX_CONFIG_FILE` 后 `lix --safe off --quiet`（任务文本走 `$INSTRUCTION_FILE`）
- `README.md`：远端 Harbor / Runta 安装、登录、dry-run 冒烟、正式跑命令与注意事项

---

## v9.3.0 (2026-12-20) — Lix Bridge：Operit2 手机端桥接

给 Operit2（手机端）做了一条专用 WebSocket 通道 `Lix Bridge`，手机发消息让电脑上的
AI 干活，回答边生成边回传，工具调用状态实时可见，支持把手机文件发给电脑。
旧的 Clawli 通道（`/remote start`）保持原样，两条通道互不干扰。

### PC 端

- **新增 `lix_core/bridge_server.py`**：独立线程 + 独立事件循环的 WebSocket 服务端
  - 全 JSON 帧协议：`auth{token}` → `auth_ok{version,busy}` / `auth_failed`；
    `message{id,content,files[]}` → `ack` / `delta` / `thinking` / `tool` / `notice` / `done` / `error`；
    `cancel{id}`、`status` → `status_result`、`ping` → `pong`
  - token 认证（≥8 字符），单帧上限 64MB，单消息串行（忙时直接回 error 不排队）
  - 生成跑在 worker 线程，事件用 `run_coroutine_threadsafe` 发回事件循环，不阻塞收帧
  - **`done`/`error` 终止帧在释放忙锁之后才发**：客户端收到 `done` 立刻发下一条不会撞「正在处理上一条消息」
  - 手机上传的文件落到 `clawli_files/`（与旧通道同目录）：文件名消毒 + 时间戳+随机前缀防重名/防穿越；
    ≤64KB 且不含 NUL 的文本内联进 prompt，图片只给路径，其余二进制只给路径+大小
  - 每轮对话结束自动还原 `engine.stream_callback` / `thinking_delta_callback` / `cli.tool_event_callback` / `cli._tui_cancel`
- **新增 `/remote bridge [端口] <token>`**（默认端口 9080）：启动并打印本机 IP、端口、掩码后的 token 与手机端连接指引；
  `/remote status` 同时显示旧服务与 Bridge 状态；`/remote stop` 两者都停；`/remote ip` 提示改为「Clawli 应用或 Operit2 插件」
- **新增工具事件钩子 `cli.tool_event_callback`**（`_emit_tool_event`）：FC 路径（`_handle_fc_response`）与
  JSON 协议路径（`process_tool_call`）都会在调用前/后各发一条 `calling` → `success|error`，
  无回调时零开销；`process_tool_call` 拆为外层发事件 + `_process_tool_call_inner` 原逻辑
- **TUI 接入 `/remote`**：命令表新增 `remote` 转发，帮助列表补一行
- **修 `/remote status` 崩溃**：原代码直接调 `clawli_server.get_status()`，但该模块只有 `is_running()`，
  一执行就 `AttributeError`；改为先探测 `get_status` 再回退 `is_running`
- `cleanup_resources()` 退出时顺带停掉 Bridge

### 手机端插件 `integrations/operit2_lix_bridge`

- 单文件脚本包（Operit2 ToolPkg API **2.0.1**），成品 `dist/lix_bridge.js`（约 20KB，无外部依赖，直接导入）
- 工具：`send_message`、`send_file`、`check_status`、`usage_guide`（`advice: true`）
  - 所有工具支持 `host`/`port`/`token` 传参或 `LIX_BRIDGE_HOST`/`LIX_BRIDGE_PORT`/`LIX_BRIDGE_TOKEN` 环境变量
  - 用 `Tools.Net.webSocket` 轮询收发（50ms 间隔），`opened` 事件后才发送，`sendIntermediateResult`
    推送正文增量（150ms 合并）、思考、工具调用、notice
  - 返回 `{success, message, data:{reply, tool_calls[], notice?}}`
  - 上传走 `Tools.Files.readBinary` → base64，单次上限约 2MB（受 Operit2 单帧 4MiB 约束）
- 源码 `src/lix_bridge.ts` + `tsconfig.json` + `package.json`；`scripts/fetch_types.py` 拉取官方 v2.0.1 类型声明
- 官方类型声明（33 文件 / 705KB）与 `node_modules/` 不入库；`dist/` 放行入库
- `test/e2e_node.mjs` + `test/run_e2e.py`：Node 里按 Operit2 宿主语义 mock 后连真实 Python BridgeServer 跑通 15 项断言
- 文档：`integrations/operit2_lix_bridge/README.md`（安装、环境变量、协议、安全、市场发布）；根 README 中英文各加一段

### 测试

- 新增 `tests/test_bridge_server.py` 18 个用例：鉴权失败/成功、ping/status、非法 JSON、流式 delta 顺序、
  thinking/tool/notice/done、无引擎报错、忙拒绝、取消、文件上传消毒/分类/内联/坏 base64、
  `/remote bridge` 参数校验与启停、`_emit_tool_event` 守卫
- 全量 **627 passed / 29 skipped**（上版 609 passed）

---

## v9.2.0 (2026-12-20) — TUI 重做、打字机流式、协议统一、沙箱 v3

从 v9.1.1 之后累积的两次已推送提交与本轮改动合并发布。
命令行模式行为不变，改动集中在 TUI 观感、模型协议层与代码沙箱。

### 模型面板重做与思考挡位全集

- 模型选择器：最近用过的置顶、打开时预选当前项、底部一行详情（上下文 / 协议 / 能力）
- `Ctrl+T` 测试连接、`Ctrl+X` 删除，替代列表里原本的三个动作项
- 添加向导 7 步收为 6 步（协议 → 地址 → 密钥 → 模型名 → 显示名 → 高级项）
- **补上 `protocol` 字段**：原先向导不采集协议，无论填什么端点都按 `chat/completions` 发请求，
  非 OpenAI 端点必然连不上且没有入口改。OpenAI 格式按 `base_url` 是否以 `/responses` 结尾
  自动判定 `openai_responses`，不多占一步
- 思考挡位全集 8 个：`none minimal low medium high xhigh max ultra`，默认只建议 `low/medium/high`
- 新增 `thinking_map`：`{标签: effort:<档位名> | off}`，标签可自定义；非 ASCII 标签没有显式映射
  时不下发，避免 `effort:死磕` 这类必被拒的请求。`off`（本地不发思考字段）与 `none`
  （真发 `reasoning_effort:none`）分开
- token 速度：流式每段增量计入字符数（CJK 1 字/token、ASCII 3.5 字符/token 估算），
  端点自带 `usage` 时用于校准，比率按模型名记忆并夹在 0.3~3.0；状态条显示最近 2 秒滑动窗口速度

### 修 Windows 底行溢出触发整屏上滚与重影

底行（等待指示条 / 状态栏）写满时，conhost 会因 `ENABLE_WRAP_AT_EOL_OUTPUT` 自动换行并
硬件上滚整屏，表现为整屏跳一下、留下残影。

- 挂载时清掉 `ENABLE_WRAP_AT_EOL_OUTPUT`、保留下 `ENABLE_VIRTUAL_TERMINAL_PROCESSING`，
  并下发 DECAWM（`\x1b[?7l`）；卸载时完整还原
- DECAWM 与控制台模式位各自独立还原，避免 `GetConsoleMode` 失败而序列已下发时终端留在不换行状态
- 只在真实 Windows 控制台生效：非 win32、无 TTY、Headless 驱动一律跳过
- 提供 `LIX_NO_ANTI_WRAP=1` 整体禁用，终端兼容性出问题时用它自救

### TUI 视觉重做

- **字符画 logo 重做**：6×6 点阵字模生成 LIX，20 显示列，笔画统一 2 列宽，X 用逐行平移的
  连通斜线；行级渐变 mauve→blue→sky（4 色，整数分档避免相邻同色断层）
- **视觉轴统一**：logo 相对信息卡居中、信息卡相对终端居中、问候语与卡片左缘对齐
- **信息卡重排**：四组带图标分组（`*` `?` `>` `-`），组间加空行；卡片宽度 95% → 62%
  （下限 54 列、上限 72 列）
- **强调色语义拆分**：新增 `CMD`(紫，命令) / `LINK`(蓝，链接) / `STATUS`(青，状态标签) /
  `LABEL` / `ICON`，蓝色不再同时兼任 logo、`/help`、分隔线、模式名
- **状态栏重排**：L1 = 模型(青)·上下文·模式(蓝)；L2 = cwd·思考挡位(紫)
- 窄终端（<58 列）文案自动降级 + `_clip_to_width` 按显示宽度截断，49/58/72/100/120/160
  六种宽度均无溢出

### 流式输出改打字机

流式本身是逐 token 推的，问题在渲染层每次重画整个缓冲区、Textual 把密集 update 合并成一帧，
视觉上就是「整块突然出现」。新增 `TypewriterBubble(Static)`：

- 双游标 `_recv` / `_shown`，定时器按速率推进 `_shown`（`TICK=0.045s`）
- **速率跟随模型流速**：按各片到达时刻估算 cps，显示速度贴着模型走
- **落后兜底**：落后 >300 字按比例提速，上限 80 字/帧
- **快速收尾**：流结束按剩余量 15%/帧 打完（≈0.3s），观感是「写完最后几个字」而不是「啪一下全出来」
- 到达时刻在引擎线程取（UI 线程里多片会被批处理成同一时刻 → 速率永远估成 0）

实测（真 HTTP SSE mock）：26 个不同长度 `0→5→10→…→110`，单调不减，**0 次单帧跳跃 >30**；
129 字一字不丢。

### 斜杠菜单 / 命令面板 / 二级选择器重做

- **斜杠菜单**：`#slash-menu` 加 `dock: top` 浮到输入框正上方；自绘圆角边框 + 深底色；
  选中行 `›` 箭头 + 亮色；底部操作提示行（`↑↓ 选择 Tab 补全 Enter 执行 Esc 关闭` + 计数）
- **命令面板**：`#pal-input` 显式 `border: none`（去掉 Input 自带边框，消除双层框线）；
  新增 `#pal-hint` 独立一行放操作指引；标题 / 指引 / 搜索框 / 列表 / 详情五行结构
- **分组标题**：按 kind 分组（命令 / 工具 / 引擎 / 会话 / 模型 / 删除模型 / Vim / 提示音 /
  运行模式 / 思考挡位 / Diff），组间插 `── 命令 ──` 行
- **标题 / 指引拆分**：新增 `_paint_title(title, hint)` 统一成标题一行 + 指引一行；
  旧格式（带 `│`）自动拆解兼容
- **命令说明扩写**：`_cmd_docs` 从一个词扩成「做什么 + 怎么用」，新增 `_cmd_usage` 写具体参数用法
  （12 条带参命令）；详情行优先显示用法
- **help 卡片补全**：补上原先缺失的 16 条命令

### 协议层统一与截断提示

- **openai_chat 接上适配器**：`_chat_request(messages, tools, stream)` 统一走
  `protocols.get_adapter("openai_chat")`，适配器不可用时退回等价内联构造。
  此前 openai_chat 永远不调用 `OpenAIChatAdapter`，四种协议里 1 种是死代码路径
- `_fc_supported()` 判断提到两条构造路径**之前**，否则适配器路径漏掉「已知不支持 FC 就别带 tools」
- **`finish_reason` 不再丢**：新增 `last_finish_reason`，`_normalize_finish_reason()` 把四协议的
  截断标记归一成 `"length"`（OpenAI `length` / Anthropic `max_tokens` / Gemini `MAX_TOKENS` /
  Responses `incomplete_details.reason`）
- 四个适配器的 `iter_stream` 都采集结束原因（Anthropic 在 `message_delta.delta.stop_reason`，
  `message_stop` 本身不带）；`_stream_by_protocol` 补上 `done.finish_reason` 与 `usage` 事件
- **截断提示只走展示层**：`truncation_notice()` / `consume_truncation_notice()` 给一句可执行提示，
  不混进正文（混进正文会污染历史，模型下一轮会当成自己说过的话）
- `_speed_reset()` 里清空 `last_finish_reason`，避免上一轮的 `"length"` 残留成误报

### 代码沙箱 v3（Windows Job Object）

- 删除 AST 静态检查层（v2 的 `_SandboxASTChecker`、`_BLOCKED_*` 常量）与 POSIX `resource` 模块
- 新增 Windows Job Object 资源限制：内存 256MB、CPU 30s、进程数 10、`KILL_ON_JOB_CLOSE`
- 保留白名单导入、网络阻断、子进程隔离、环境剥离
- 修 4 个致命 bug（此前限制**一条都没生效**）：
  1. `LimitFlags` 写错层级（`ext.LimitFlags` → `ext.BasicLimitInformation.LimitFlags`）
  2. `assign_process_to_job` 返回值写反（`return hr == 0` → `bool(hr)`）
  3. `OpenProcess` 权限不足（`0x0400` → `0x0400 | 0x0100 | 0x0001`）
  4. 常量值错误（`ACTIVE_PROCESS` 写成 `0x0800` 实为 `BREAKAWAY_OK`；`PROCESS_TIME` 与
     `JOB_TIME` 拆开）
- 行为级验证：`LimitFlags` 回读 `0x230c`；400MB 分配抛 `MemoryError`；spawn 第 10 个起报
  `WinError 1816`；死循环被内核终止；关句柄后进程终止

### 桌面控制 `/gui`（Windows）

新增 `lix_core/gui_ctrl/` 分层能力包：感知层 `screen`（截图 / 找图 / 找色）、
操作层 `mouse` / `keyboard`、系统层 `windows` / `clipboard` / `uia` / `ia`、组合层 `desktop`。
UIA → IAccessible → 窗口树 三级降级；`/gui status|look|click|type|press|hotkey|scroll|find|findimg|activate`。

### 修启动器冻结态进程递归

`quick_check()` 把 `sys.executable` 当 Python 候选，冻结态下它是 `launcher.exe` 自己，
于是 `subprocess.run([自己, '--version'])` 无限递归（实测 5 秒内 17 个进程）。
冻结态不再把自己当候选。

### 验证

- 全量 **609 passed / 29 skipped**（v9.1.1 基线 593，新增 16 条协议 / 截断测试）
- 新增 `tests/test_protocols.py` 16 条：四协议截断标记归一、四个 `iter_stream` 的
  `done.finish_reason`、非流式解析、mock server 下四协议 × 流式 / 非流式 8 组端到端
- 自检：沙箱行为级 27/27、TUI 视觉 17/17、打字机 20/20、菜单 21/21、协议统一 33/33、
  真实端点 12/12、launcher 冻结态回归通过
- `./dist/launcher.exe --setup` 正常进向导；根目录 `./launcher.exe --cli` 透传参数、无递归进程

**未覆盖**：真实 conhost 长时间观感未逐帧验；`max` / `xhigh` / `ultra` 挡位未在真实端点跑过。

### 版本号 9.1.1 → 9.2.0

13 处：`constants.py`、`rich_tui.py`、`tui.py` ×3、`lsp_client.py`、`mcp_client.py`、
`about.txt`、`launcher.bat` ×2、`README.md`、`README.en.md`、`tools/tui_visual_review.py`。
`about.txt` 内部构建号 `20261213` → `20261220`。

---

## v9.1.1 (2026-12-13) — 等待指示、真实流式、思考折叠

三项体验修复，全部在 TUI（用户默认交互形态）侧，命令行模式行为不变。

### 等待期间指示条全程可见

`_generate` 只在用户按回车时执行一次，`process_conversation` 的 while 循环续发下一轮请求时
不再经过它 —— 第二轮及以后、以及整个工具执行期间，屏幕一个像素都不变，用户会误判卡死。

不复用消息流里的 `TypingIndicator`：它挂在 `#chat-scroll` 内，新消息会把它顶走，想让它一直在
就得反复重挂，而重挂必然重建、秒数归零。改为在 `#chat-scroll` 与 `#input-area` 之间新增固定行
`#stage-line`，全程只更新文本、不参与挂载：

- 形态 `⠼ 等待模型响应 12s`：spinner 每 0.1s 刷帧 + 秒数持续增长 + 阶段文字可切换。
  秒数是防误判最有效的手段 —— 数字在涨，用户立刻知道进程没死，还能自己估还要等多久
- 阶段文字三处驱动：`cli_core` 请求前 `等待模型响应`；`cli_tools` 单个工具 `执行 <名称>`、
  批量 `执行 N 个工具`
- `_tui_stage` 用**引用计数**而非布尔标志：工具执行会再入下一轮请求形成嵌套，
  布尔值会在内层先退出时把外层指示条提前关掉，正好又变成屏幕不动
- 请求包在 `try/finally` 里收尾，异常路径也必须关掉，否则指示条永久留在屏幕上

### 真实流式（正文 + 思考）

`requests.iter_lines()` 默认 `chunk_size=512`，底层 urllib3 要攒够 512 字节才交出一块。
一条 SSE `data:` 帧只有几十字节，真实模型上等于每秒只刷一两次、每次跳一大段，观感与一次性输出无异。

本地 mock SSE（每 0.15s 推一片，共六片）实测到达时刻：

| 读法 | 六片到达时刻 | 跨度 |
|---|---|---|
| `iter_lines()` 默认 | 0.910 × 6，全在同一毫秒 | **0.000s** |
| `iter_lines(chunk_size=1)` | 0.005 / 0.156 / 0.306 / 0.457 / 0.607 / 0.759 | 0.754s，间隔稳定 0.15s |

三处读取点（`chat_completions`、协议适配器、`openai_chat` 主路径）统一改为 `chunk_size=1`。

思考内容原先在循环结束后一次性 `_output_thinking("".join(reasoning))`，实测只触发 1 次回调。
改为 `reasoning` 分片到达即回调，实测 3 次、间隔 0.150s，与正文同节奏。

### 思考可折叠

新增 `ThinkingBlock`，**默认收起**只占一行：

```
┆ 思考 27 字 ▸  先看目录结构， 再决定读哪个文件， 目录里可能有配置。
```

字数随分片实时增长（这是「它在流」的直接证据），同时不刷屏。点击该行展开看全文，再点收起；
展开态超过 300 行时保留头尾、中间省略。

### 修掉正文重复显示

流式气泡已经把正文贴出来了，`_display_response` 又在 TUI 模式下把完整回复整段 `_output` 一次，
界面上出现两份。加抑制标记，实测 `msg-ai` 气泡数 = 1。

### 验证

- 端到端（mock SSE → 真实 `ModelConn` → 真实 `LixTUI`）：**17/17 通过**
- 组件自检（headless `run_test`）：9/9，含嵌套切阶段、退一层仍显示、连续 4 帧内容持续变化
- cli 层 stage 序列：正常 `['等待模型响应', None]`、异常同样以 `None` 收尾、
  工具 `['执行 shell', None]`、**非 TUI `[]`**（命令行模式未被影响）
- 全量回归 **593 passed / 29 skipped**，与 v9.1.0 基线一致
- 截图文本层实测：思考行 y=20、正文 y=44，`#stage-line` 区域 `Region(x=0, y=25, width=110, height=1)`，
  正好在 `>` 输入框上方，与消息区、输入框均不重叠

**未覆盖**：真实模型的端到端没跑（本机无可用 key）。流式节奏由 mock 服务端验证，协议层是真实的，
但上游网关自身的缓冲行为只能实机确认。

### 版本号 9.1.0 → 9.1.1

13 处：`constants.py`、`rich_tui.py`、`tui.py` ×3、`lsp_client.py`、`mcp_client.py`、
`about.txt`、`launcher.bat` ×2、`README.md`、`README.en.md`、`tools/tui_visual_review.py`。
`about.txt` 内部构建号 `20261212` → `20261213`。

---

## v9.1.0 (2026-12-12) — 真实链路回归 & 品牌标识更新

主体改动来自「把我自己当模型接进 CLI」的实测：手工接管模型侧，其余全走真实代码与真实工具执行，
逐条记录我作为模型读到的原文。另含品牌标识更新：README 换成新版几何 logo，按主题自动切换。

### file_manager：路径回显与未找到文案

- 回显 8.3 短名（`C:/Users/ADMINI~1/...`）会让模型把短名当成"正确路径"继续用。
  `_resolve_cross_platform_path` 结尾统一走 `realpath`，回执里一律是长路径
  （`C:/Users/Administrator/...`）
- `not_found(f"文件: {path}")` 拼出「文件: C:/x不存在」——路径与「不存在」粘连，
  实测模型复述成 `missing.txt不存在`，下一轮拿它当新路径重试，白掉一轮请求。
  新增 `ToolResult.missing_path(kind, path)`，统一成「文件不存在: <完整路径>」，
  错误码为 `FILE_NOT_FOUND(201)`（不属于 1xx，不会误附 schema 提示）
- 递归 `list` 的目录缩进写成 `depth-1`、文件 `depth+1`，文件比自己的父目录还深两格，
  读出来的层级挂错。改为目录 `depth`、文件 `depth+1`，同级文件与子目录对齐
- 非递归 `list` 去掉恒为空的条件分支（`'' if t == 'dir' else ''`），缩进与递归统一为 2 空格
- 把目录当文件用时说法改了：`read <目录>` 旧回「文件不存在: <该目录>」（像是路径写错），
  现在回「是目录，不能当文件读。看目录内容请用 list」；`write <目录>` 旧回
  「文件操作错误: [Errno 13] Permission denied」，现在直接说目标是目录
- `copy` / `move` 落到已存在目录时，回执给最终路径（`<目录>/<文件名>`），
  旧版只写目录名，模型下一轮去读那个路径会读到目录
- 未知操作回执不再重复同一句：「[不支持的操作] 未知操作 'x'。支持: list, read, …」

### cmd_executor：回执文本归一

- Windows 输出是 CRLF，`\r\n` 直接进回执。统一成 `\n`（含孤立 `\r`），模型按行引用
  不会带多余回车
- 非零退出且零输出时补 `[无 stdout/stderr 输出]`（区分「静默失败」与「输出丢失」）

### 测试：修掉静默丢用例

- `tests/test_plugins.py` 的 `TestFileManagerRecursive` 被整段粘贴两遍，前 4 个用例
  一条都没被收集；`tests/test_arg_validation.py` 有 5 个重复函数同理会静默覆盖
- 新增 `test_no_duplicate_test_definitions`：AST 扫全目录，同名 `Test*`/`test_*`
  重复定义直接失败
- 新增回归：`test_missing_path_receipt_keeps_path_readable`、
  `test_short_path_echo_expanded`（用 `GetShortPathNameW` 造短名，未启用 8.3 时 skip）、
  `test_recursive_indent_matches_parent`、
  `test_trim_keeps_parallel_tool_calls_answered`（一条 assistant 带两个 tool_calls 时，
  切点落在两条回执中间也不能只留一条，否则必 400）

### code_editor：结构化参数完全走不到处理器（严重）

`_rules()` 把所有 24 个操作统一映射成 `(path, content)` 两个位置参数，于是
`old_text` / `new_text` / `line_number` / `start_line` / `pattern` / `operations`
全部落在空串上：

- `edit` → 「格式: edit <文件> <old_text> <<<>>> <new_text>」（让模型猜 schema 里没有的分隔符）
- `insert` → 「行号必须是整数」（行号根本没传进去）
- `find` → 「请提供搜索关键词」；`delete_lines` → 「格式: delete_lines ...」
- `multi`、`read_range`、`context`、`callers`、`structure`、`diff` 同理会走默认值

改为按操作拼第二段：edit→`old <<<>>> new`、insert→`行号 内容`、find/regex/callers→
`关键词 文件模式`、delete_lines→`起 止`、multi→`operations` 的 JSON、structure→`depth`；
旧写法（把整段塞 `content`）保留兼容。schema 补 `path2`（diff 第二个文件）、`depth`。
失败回执去掉重复的「错误：」前缀（原先回执是「[执行失败] 错误：文件已存在」）。
`diff` 漏传第二个文件时把空串 norm 成当前目录、接着 open 目录抛 PermissionError，
模型只看到「[内部错误] [Errno 13]」；改为明确回「diff 需要两个文件路径（path 与 path2）」，
传目录也直接拒掉。
`_norm()` 改走 `realpath`，回执不再回显 `ADMINI~1` 短名。

### safety：拒绝回执指明是哪一次调用

非交互环境 fail-closed 的回执原来只写工具名（「无 TTY）: code_editor」），
模型分不清被拒的是读还是写、哪个路径，容易换条路径再试。现在带上
`operation=` / `path=` 短摘要（`_args_brief`）。

### 历史：保留 tool_calls 之前的说明文本

模型常常先说一句「我先把目录改成 X」再发 `tool_calls`，历史里那条 assistant 的
`content` 被固定写成 `None`，这句解释直接丢失，下一轮容易自相矛盾或重复解释。
改为从 `raw_message.content` 取回。

### 实测结果（十个任务，共 39 次真实请求）

- 协议校验全绿：无孤儿 `tool`、无重复 `user`、无 `_fc` 原文入库、无 `\r` 残留
- 并行调用（一次回复 2 个 `tool_calls`）回执配对正确，历史 9 条无错位
- 三类失败回执互不混淆：文件不存在 / 命令静默非零退出（带退出码）/ 命令抛异常（带回溯）
- `code_editor` 五步（create/edit/insert/read_range/find）全部按 schema 字段执行成功，
  没有一步再出现「参数按 schema 传了却被说格式错」
- 递归列表层级正确：同级文件与子目录对齐、子项比父项深一级
- 测试 **574 → 593 passed / 29 skipped**（含 19 条新增）
- README 的 tests badge `454 passed` 同步为 `593 passed`（一直没跟上）

### 品牌：新版几何 logo（双主题）

`assets/brand/` 新增四个文件，全部由 `logo-geometric.svg` 派生，path 一个字节未改：

| 文件 | 用途 |
|---|---|
| `logo-dark.svg` | 深色主题的 README 配图，外框提亮到 `#514D5A` |
| `logo-light.svg` | 浅色主题的 README 配图，外框 `#C9C2D9` + 渐变整体压暗 |
| `logo-square-dark.svg` / `logo-square-light.svg` | 同上，保留 1536² 方形画布备用 |

这个 logo 只用在 GitHub / Gitee 的仓库介绍页（README）与 `assets/brand/` 目录本身，
不出现在 CLI 运行时输出、官网或任何其它物料上。

- 去掉原文件的纯黑 `rect` 背景，改成透明底，可叠任意底色
- 外框原 `#3C3943` 对 `#000` 只有 1.86:1、对 `#0D1117` 只有 1.67:1，即便放到 240px 也糊进背景；
  深底版提到 `#514D5A`（对 `#0D1117` 2.31:1）
- 原渐变 `#D4A4F9 → #9BDBE8` 对白底只有 1.5~1.7:1，浅底版逐 stop 压暗（色相不变、饱和度收 18%），
  全部落在白底 4.5:1 以上，实测映射 `#A14CE2 → #2F8091`
- `viewBox` 从 `0 0 1536 1536` 裁到 frame bbox + 8% padding（`234 277 1070 982`），
  图形从占画布 61% 提到 88%
- README 显示宽度定为 `240`：最小圆弧半径 7.47 单位缩到 240px 后约 1.68px，圆弧不会退化成直角
  （原先 `120` 只剩 0.84px，尖角会毛刺）
- README.md / README.en.md 改用 `<picture>` + `prefers-color-scheme`，GitHub 按主题自动选版本；
  Gitee 不支持 media query，会回退到 `<img>` 的浅色版，在其白底默认主题下正常
- 删除根目录 `logo.png`（256×256 二次元角色头像，不透明 RGB 无 alpha）：几何 logo 上线后已被取代，
  全仓无任何引用。历史提交 `7ada90a` 仍可追溯

### 版本号 9.0.0 → 9.1.0

- `constants.py`、`about.txt`、`launcher.bat`、`rich_tui.py`、`tui.py`、`lsp_client.py`、
  `mcp_client.py`、`README.md`、`README.en.md`、`tools/tui_visual_review.py` 共 13 行
- `about.txt` 内部构建号 `20261208` → `20261212`

---

## v9.0.0 (2026-12-08) — 仓库清理 & 无数据初始化

### 仓库清理：删除 5 个已跟踪的临时文件

- 删除 `_e2e_live.py` / `_e2e_stream_live.py` / `_e2e_ws_live.py`：改名与流式联调时的一次性脚本，
  依赖本机进程与环境，对使用者无价值
- 删除 `clawli_files/测试_图_9589633.png`：Clawli 上传功能的调试残留图片
- 删除 `scheduler_tasks.json`：提醒任务的运行时持久化文件，由 `scheduler` 插件在首次写入时自建
- `.gitignore` 新增 `clawli_files/`、`scheduler_tasks.json`，防止运行时数据再次入库
- 已跟踪文件 **132 → 127**

### 无数据初始化（仓库交付零残留数据）

- 清空 `chat_history/`（268 个会话 JSON，含旧路径工作区库）
- 删除 `config.json`（本机模型配置，含真实引擎参数）——首次启动由 `config.json.example` 模板重新配置
- 清空 `memory/`、`work/`、`test_skill_dir/`、`.tui_snapshots/`、`.pytest_cache/`、全部 `__pycache__/`、`*.log`

### 版本号 8.1.0 → 9.0.0

- `lix_core/constants.py`、`about.txt`、`launcher.bat`、`lix_core/rich_tui.py`、`lix_core/tui.py`、
  `lsp_client.py`、`mcp_client.py`、`README.md`、`README.en.md`、`tools/tui_visual_review.py` 共 16 行
- `about.txt` 内部构建号 `20260801` → `20261208`
- 仓库改名：GitHub `XiaoLi-CLI` → `lix-cli`，Gitee `xiaoli-cli` → `lix-cli`

### 全面更名 Lix CLI（模块名 / 目录 / 入口）

- **Python 包 `xcli_core` → `lix_core`**：143 处引用（源码、测试、工具脚本、文档）同步替换
- **仓库目录 `xiaoli-cli` → `lix-cli`**：`chat_history/projects/index.json` 的工作区 slug 按新路径重算，
  旧历史库目录一并迁移（29 个会话实测无丢失）
- **类 `XiaoliTUI` → `LixTUI`**
- **环境变量 `XIAOLI_ENABLED_PLUGINS` → `LIX_ENABLED_PLUGINS`**（⚠️ 破坏性：外部脚本若手动设过旧变量需改名，
  程序内部的启动器与插件加载器已同步）
- 日志文件 `xiaoli_cli.log` → `lix_cli.log`；临时文件前缀 `xiaoli_diff_` / `xiaoli_sandbox_` → `lix_*`；
  MCP 服务名与 logger `xiaoli-mcp` → `lix-mcp`；启动器像素 logo 由 `xiaoli` 改为 `lix`
- **刻意保留**：Gitee 仓库地址（`xiaoli-cli` / `xiaoli-cli-plugins`，仓库未改名，改了链接即 404）、
  旧配置目录名 `Xiaoli Pro-CLI 3` / `xiaoli-pro-cli-3`（`platform_utils` 的自动迁移逻辑依赖它）、
  本文件的历史条目（历史即历史，不追改）

### 移除 WebUI 前端

- 删除 `webui_server.py`（469 行）与 `webui.html`（438 行），共 -907 行
- 连带清掉 `constants.WEB_SERVER_DEFAULT_PORT` 死常量
- **保留** `websocket_server.py` / `clawli_server.py`：那是 Clawli 安卓客户端通道，与 WebUI 无关，
  `send_images` 插件依赖
- 界面收敛为两个：**TUI（主入口，流式输出）+ CLI（`--cli` 备用入口，一次性输出）**
- **无 TTY 环境（纯管道 / CI / 无终端 SSH）将无法运行**，这是只留 TUI 的硬代价

### 流式显示：TUI 端到端验证

- 引擎 `_stream_chat` + `stream_callback` 原本已实现，本次补齐 TUI 侧的回归证据：
  `tests/test_tui_streaming.py` 三条 —— 增量回调使气泡分次增长、`chunk=None` 整块丢弃、
  本地 SSE 服务器（逐帧 0.25s）→ 真 `ModelConnection` → 真 TUI 气泡的端到端链路
- 实测上游形态差异：`spark-x2.6-4b`（讯飞 MaaS）在带系统提示时先静默思考约 19s 再整段吐完，
  裸请求则 16ms 一块逐块推（42 块 / 703ms）。**客户端 SSE 解析两条路径都正确**，
  体感是否逐字取决于上游是否分时 flush

### 改为纯 FC（function calling）模式

- 系统提示词删掉全部 JSON 协议教学：`{"action":"use_tool",...}` 格式、强制 tool_search 规则、
  参数格式速查表、continue 格式 —— 提示词从约 2.2k 字降到 1239 字，降幅约 44%
- 工具调用只走 OpenAI function calling（`tools` + `tool_choice=auto`）；
  追问文案也从"输出 JSON 指令"改成"使用工具（function calling）"
- 引擎不支持 FC 时，系统提示追加一段明确说明（工具无法自动执行，不要输出 JSON 冒充执行），
  不再静默降级
- **保留兼容执行路径**：非 FC 响应里如果仍出现 `use_tool` JSON，`_dispatch_*` 照旧分发执行。
  这样没声明 FC 的模型不会突然失去工具能力（测试 `test_pure_json.py` 锁住这条）

### 修复：模型「只说不做」（描述了计划却不调用工具）

- 根因：纯 JSON 指令这条路上，模型若只回一段"我先用 code_editor 看一下…"而没有 JSON，
  `_dispatch_round` 直接 `break`，这一轮就结束了，工具一次都没执行
- 新增「只说不做」检测 `_should_nudge()`：正文出现具体工具名 + 动作词（调用/执行/查看/看一下…）
  且不是在汇报结果、也不是以问句结尾时，判定为"只描述没动手"
- 命中后追问**一次**（`_nudge_prompt`）要求立刻输出 JSON 指令；每轮对话最多催一次，计入 `max_loops`
- 顺带修：`_execute_single_tool` 对 `args` 是 dict/list 的情况做序列化。
  之前模型把 args 写成对象时 `len(tool_args)` 直接抛异常，表现同样是"工具没执行"
- 新增 `tests/test_nudge.py` 三条断言：检测命中/不命中六种措辞、追问后工具真的执行、
  普通问答不会被误催

### 流式输出（SSE）


- `ModelConnection.generate_response` 新增流式分支：TUI 注入 `stream_callback` 后走
  `requests.post(stream=True)` + SSE 解析，逐段回调；未注入时行为不变
- TUI 侧每段增量贴进一个**实时气泡**并自动滚到底；流结束后撤掉实时气泡，交给正式渲染
  （保留 markdown / 代码块格式），避免内容重复
- 流式里若出现 `tool_calls`：通过 `on_delta(None)` 通知丢弃已流出的正文，仍按原 FC 结构返回，
  工具调用逻辑零改动
- 流式请求失败（非 200 / 网络异常）自动降级为原来的一次性请求，不影响可用性
- 实测（真 chunked SSE 服务）：增量到达时刻 `0.01s / 0.41s / 0.81s / 1.21s`，与发送间隔 0.4s 吻合；
  终端抓屏中途只显示前半句、结束补全
- 新增 `tests/test_streaming.py` 三条断言：真增量（到达跨度 ≥ 0.2s）、FC 丢弃信号、失败降级

### 固定协作规则（施工方模式）


- 新增 `xcli_core/prompts.py::AGENT_RULES`：不猜 / 不吹 / 不超范围三条铁律，
  四步流程（复述 → 计划 → 施工 → 验收），输出约定与禁止清单
- `_build_system_prompt` 把它拼在**系统提示最前面**，优先级高于工具说明；
  CLI 与 TUI 共用同一份，改提示词不用碰 cli_core
- 新增 `tests/test_prompts.py` 三条断言：规则存在、排在最前、带插件提示词时仍排最前且只出现一次

### 模型配置重构为 harness 式四步流程

- **新增「测试连接」环节**：`xcli_core/model_registry.test_model_connection(entry)`
  先 `GET {base_url}/models` 验证地址与鉴权并取回模型清单，再用 `max_tokens=1`
  真发一次 `chat/completions`。**只有真实出字才算连通**，避免「`/models` 通但模型名写错」
- `/model add` 改为四步：**填参数 → 测连 → 确认 → 保存**（CLI 与 TUI 同一套语义）：
  - CLI：测连失败可选 `r` 重填 / `e` 仍然保存 / `n` 放弃
  - TUI：逐项提问（1/6…6/6），后台线程测连不阻塞界面；失败时回车不会误存，
    必须显式 `e` 才强制保存
- 最大输入 / 最大输出可回车取默认（32768 / 4096），不再强制手打
- 新增 `/model test [名称]` 重测已存模型；`/model` 列出 `▸当前 + 模型名 @ base_url + 限额 + 能力`；
  `/model rm <名称>` 删除
- 测连结果统一输出：✓ 连通 + 延迟 + `chat/completions 200`、`/models` 可用模型数、
  是否包含目标模型；失败附 HTTP 状态与错误摘要
- 测试同步：`tests/test_model_registry.py` 补「测连通过才保存」「测连失败并放弃不写入」两条断言

### TUI 观感（按 iFlow CLI 0.5.19 实机抓屏重建）

- 用 ConPTY 真跑 iflow（80 / 120 / 160 三档）逐格解 ANSI 取色，按实测尺寸重写 Home 屏：
  Catppuccin Mocha 四色（`#6c7086` / `#89b4fa` / `#cba6f7` / `#f9e2af`）、**不刷背景**（`ansi_default`）、
  内容顶对齐、信息框与分隔线宽度 = 终端宽 × 95%、`>` 提示符为 mauve、
  状态栏两行（`模型 上下文剩余 N% | 模式 (shift + tab / alt + m 切换)` + `cwd: …`）
- 首页字标改为自绘 LIX（ANSI Shadow 体，6 行 × 19 列）。iflow 原图是 63 列品牌字，不照抄
- 侧栏默认隐藏（F1 呼出），保持 iflow 的单列观感

### TUI 功能（对齐 iFlow）

- **斜杠命令内联菜单**：名称列 + 固定第 47 列描述 + `▼` + `(i/N)`；`↑↓` 选择、回车 / Tab 确认、
  Esc 关闭、打字实时过滤、超过 8 条时窗口跟随光标
- **@ 文件补全**：输入 `@` 列出工程文件（跳过 `.git` / `node_modules` 等，深度 3，上限 60 条），
  选中后把 `@片段` 替换为相对路径
- **三模式环**：智能模式 → YOLO模式 → 计划模式，`shift+tab` / `alt+m` 循环切换；
  YOLO 映射 safety 无限制档，计划映射 PLAN 只读约束，状态栏实时反映

### Diff 显示进 TUI

- 修复：code_editor 的 diff 输出走的是 Rich 标记，TUI 之前按纯文本渲染，屏幕上会直接露出
  `[white on green]` 方括号；现在对话区解析标记，`+` 行绿底 / `-` 行红底 / `@@` 青色 / 统计行着色
- 首次运行弹「Diff 显示方式」三选一（弹窗 / 主终端内显示 / 关闭），写入
  `system.diff_display` + `system.diff_popup_mode`（与 CLI 共用同一份配置），首页即时可见结果
- 新增 `/diff [popup|inline|off]`：无参时显示当前值并打开选择器

### 修复：模型思考在 TUI 里完全看不到

- 根因：`_process_thinking_content` 用 `print()` 打思考（TUI 里 stdout 归 Textual 管，直接被吞），
  之后又把 `<think>…</think>` 从回复里**剥掉**，两头都不留痕
- 现在思考走 `thinking_callback`：TUI 渲染成浅色斜体（`#6c7086`）带 `┆` 侧栏，正文保持正常色；
  CLI 仍是原来的暗灰 `[思考] …`
- 同时支持两种来源：正文里的 `<think>…</think>` 标记，以及厂商单独返回的
  `reasoning_content` / `reasoning` 字段（DeepSeek、讯飞等）
- 思考过长时只显示前 40 行并标注总行数，避免刷屏

### 模型参数扩展到「能力 + 思考挡位」


- **`Ctrl+T` 一键切思考**，三种情况自动降级：
  ① 模型声明了挡位 → 循环切换并写盘（`low → medium → high → low`）
  ② 只声明支持思考、没给挡位 → 开关思考（下发 `enable_thinking: false` 时才带字段）
  ③ 没勾选思考 → 按键无动作，状态栏也不出现思考段
- 状态栏新增思考段（仅在启用时显示）：`模型 上下文剩余 N% | 思考:medium | 智能模式`

- 模型条目新增四个能力维度：`image_input` / `video_input` / `audio_input` / `thinking`，
  以及思考的两项：`thinking_levels`（该模型支持哪些挡位）与 `thinking_default`（默认挡位）
- **思考挡位真的会下发**：`ModelConnection.generate_response` 在 `thinking=真 且 有默认挡位` 时，
  往请求体塞 OpenAI 兼容的 `reasoning_effort`；关闭或未设挡位时不发，避免给不支持的模型塞未知字段
  （实测：开思考 → `reasoning_effort: medium`；不开 → 字段不存在）
- 向导新增第 7 步「能力勾选」卡片：`1` 图片 / `2` 视频 / `3` 音频 / `4` 思考，
  按编号切换 `○ 关 / ● 开`，可一次输入 `1,3,4`；开了思考再多一步「挡位勾选」
  （候选 `minimal / low / medium / high`，回车 = 全部候选，第一个作为默认）
- CLI 添加流程同步：图/视/音三问之后加「支持思考?」，回答是则再问挡位（默认 `low,medium,high`）
- 新增 `/think [挡位]`：无参弹出挡位选择器，带参直接设定；写回注册表并同步到当前连接
- `/model` 列表与选择器里每个模型带能力简写：`图 视 音 思(medium)`，一眼看出差别

### 逐条对照 iflow 38 个命令补齐

实测 iflow 全部命令（`/help` 面板 + 逐个执行）后的对齐结果：

| iflow 命令 | Lix 处理 |
|---|---|
| `/help` `/about` `/status` `/tools` | 已复刻为分节卡片 / 两列 key-value 卡片 |
| `/model` | 已复刻（选择器 + 四步添加向导） |
| `/vim` `/theme`(本机主题) `/diff` `/plan` | 已复刻为选择器 |
| `/stats` | 新增，输出会话统计卡片 |
| `/agents` `/mcp` `/skills` `/memory` | 新增，列表卡片；空态给明确提示 |
| `/log` `/copy` `/export` `/init` | 新增：日志路径 / 复制最近回复 / 导出对话 / 生成 LIX.md |
| `!命令` | 新增，直接跑 shell 并贴回输出 |
| `/clear` `/quit` `/resume` `/chat` `/compress` | 原有实现等价 |
| `/auth` `/bug` `/2025` `/qa` `/demo` `/docs` `/ide` `/update` `/terminal-setup` `/setup-github` `/extensions` `/commands` `/plugin` `/directory` `/editor` `/statusline` `/cleanup-*` | 属于 iflow 账号/服务/IDE 生态，Lix 无对应物，不做假实现（`/cleanup-*` 可用 `/chat` 与日志目录手动清理） |

版式对齐要点（均来自实测）：
- 向导改成**单张卡片原地刷新**：`第 N 步，共 6 步  ●●○○○○` + 已填字段对齐摘要 + 当前问题与提示，
  与 iflow `/agents` 的九步安装向导同构
- 结果面板统一 `名称 - 说明`（列表）或 `键  值`（表格）两种排法，`: /about` 用后者
- 消息前缀统一：`ℹ` 信息、`✓` 成功、`✕` 错误（原来错误行没有记号，和正文混在一起）

### 输出改成卡片，不再堆字

- 实测 iflow CLI 的 `/help`、`/model` 后发现它的版式是「分节标题 + 圆角框 + 每行 `名称 - 说明`」，
  而不是多列硬挤。据此重做：
  - `/help` → 四张卡片：命令 / 输入（`/`、`@`、`↑↓`、Tab）/ 快捷键 / Vim 输入，
    名称列按最宽项对齐，描述统一在 ` - ` 之后
  - `/tools`、`/status`、`/model list` 同样改为卡片（工具名对齐全宽、状态为 `项 - 值`）
  - 去掉原来四列错位与 emoji 方框（`⌨` 在部分终端渲染成 `▣`）

### 设置类命令改为直接进 TUI 选择器

- 敲命令不再只打印一段二级提示，而是直接弹出可上下选择、回车即生效的设置面板：
  - `/model`（或 `/engine`）：模型清单（`●` 标当前）+ `＋ 添加模型…` / `◇ 测试当前模型` / `－ 删除模型…`，
    删除会再进一层确认选择
  - `/plan`：智能模式 / YOLO模式 / 计划模式 三选一
  - `/vim`、`/sound`：开 / 关 两选一，当前状态直接标在选项上
  - `/diff`：弹窗 / 主终端内 / 关闭（沿用上一轮）
- `Esc` 取消不改任何设置；带参数的老用法（`/vim on`、`/sound off`、`/plan <任务>`、`/model list`）保持原样
- 选择器占位文案按场景切换（设置面板显示「输入关键字过滤…」，命令面板仍是「搜索命令 / 工具 / 引擎 / 会话…」）

### 修复：命令敲完没有反馈

- **斜杠菜单吃掉回车**：输入 `/status` 后回车只是把命令"填进输入框"，并不执行 —— 看起来毫无反应。
  现在回车 = 选中并立即执行；`Tab` 仍只补全、不执行（留给 `/model rm <名称>` 这类要继续填参数的场景）
- **首页态下输出不可见**：命令结果都写在对话区，而首页态对话区是隐藏的。
  现在执行任何命令前先切出首页，结果直接可见
- **CLI 侧 `print()` 被吞**：`/providers`、`/chat`、`/agent` 等转发给 CLI 路由的命令大量直接用 `print`，
  在 TUI 里 stdout 归 Textual 管，内容直接消失。新增 `_StdoutBridge` 按行截流转进对话区
- **无返回值的插件命令静默**：现在会回一行「已执行插件命令: /<名称>」

### 工具

- `tools/tui_real_snapshot.py` 断言同步新结构（Home hero、两行状态栏、侧栏 DOM 与面板内容），15 项全通过

---

## v8.1.0 (2026-09-27) — 产品改名 Lix CLI & 架构精简

### 改名
- **产品改名：小狸 Pro-CLI → Lix CLI**（品牌显示层全量替换，昵称"小狸"退役；仓库名 `xiaoli-cli` 与模块名 `xcli_core` 不变）
- 配置目录改名 `Lix CLI` / `lix-cli`（旧目录 `Xiaoli Pro-CLI 3` 自动迁移）
- LSP/MCP `clientInfo.name` → `lix-cli`，工具服务名 → `lix-tool-server`

### 架构
- **删除引擎架构，统一 OpenAI 格式模型直配**：`ai_engines/`（openai/ollama/manual）、
  MODEL_FIELDS、引擎发现全删；唯一调用路径 `xcli_core/model_conn.ModelConnection`
- 添加模型 = 一步 5+3 必填（api_key / base_url / model / 最大输入 / 最大输出 + 图/视/音开关）；
  旧 `api.engines` 配置自动迁移为模型条目；ollama 走自带 `/v1` 兼容口
- 模型注册表（`model_registry`）多模型在线切换；界面只显示已配置模型

### TUI（全面对标 opencode）
- 两屏视觉重做：Home 屏（像素 logo / 键帽提示 / 橙 Tip）+ 会话屏（用户竖条盒 / markdown 渲染 /
  工具折叠行 / 分节盒侧栏 / 纯黑 footer），中性灰配色按官方截图逐像素解剖落地
- 命令面板（Ctrl+P 模糊搜索）、leader `ctrl+x` chord、Tab 补全、历史翻找（F3/↑↓）、
  F2 换模型、F4 工具折叠、Esc 真取消、Vim 模态
- P0 修复：命令真路由（不再喂给 AI）、线程安全输出桥、`/build` 真执行、
  面板 CJK 丢字根治（组合层切片）、"按一次就废"消息泵堵死根治
- 全按钮审计工具 `tools/tui_audit.py` + 快照/视觉审查工具入库

### 启动与配套
- 启动链路优化：IMPORT 1324ms → 483ms（特性探测改 `find_spec`），配置询问挪后零阻塞
- launcher TUI 化 + 新手化（一路回车可跑、`--setup` 重进向导、argv 透传、
  requirements.txt 只读不覆写 + import→pip 包名映射）
- 任务提示音体系（done / notify / special 三音色，`/sound` 开关）
- Clawli 手机文件上传落盘 `clawli_files/`（文本进 AI、文件只到电脑，防路径穿越）

---

## v8.0.4 (2026-08-08) — 稳定性 & 存储升级

### 🚀 重大改进

- **会话数据改用 SQLite 存储**（替代原先每个会话一个 JSON 文件）
  - 新增 `xcli_core/session.py` SQLite 后端：库文件 `chat_history/conversations.db`，启用 WAL 模式、`check_same_thread=False`
  - 两张表：`sessions(id,title,created_at,updated_at,engine,model,messages)` 与 `snapshots(name,saved_at,messages)`
  - **首次启动自动迁移**：扫描旧的 `chat_history/*.json`，`id`+`messages` 结构写入 `sessions`、纯 `conversation` 结构写入 `snapshots`，迁移后移入 `_migrated_json/` 并写 `.migrated` 标记；迁移包在 try/except 中，绝不阻塞启动
  - `/chat save|list|open` 与 `/resume` 命令改走 SQLite；`memory.py` 关键词搜索同时检索数据库会话，向后兼容未迁移的 JSON
  - `SessionManager` 的类名与 `new_session/save/list_sessions/resolve/load` 接口保持不变，旧调用方（`cli_history.py`、`tests/test_session.py`）零改动

### 🐛 Bug 修复 / 体验

- **去掉「一直打印加载动画」的根源**
  - 移除流式显示：`_typeprint` 改为一次整段打印（去掉逐字符 `time.sleep` 打字机循环）
  - 移除常驻加载动画：`_generate_response_with_animation` 去掉 `show_animation` 线程、`love_sentences`、`animation_running` 事件与逐帧输出；TTY 仅打印一行静态 `💭 思考中… (按 ESC 取消)`，完成后清除该行
  - 经核查 OpenAI / Ollama 引擎本就用 `stream: False`，「流式」实为打字机 + 逐帧动画，本次一并去除

### ✨ 新功能

- **展示给用户的消息过长自动截断（仅展示层，存储完整）**
  - `cli_display.py` 新增 `_truncate_for_display`：超过 `max_chars=4000` 字符 / `max_lines=160` 行时，保留前若干行与字符，末尾追加 `… (展示已折叠，完整内容共 N 字符 / M 行，已完整保存到会话)`
  - 底层会话数据（`messages`）不做任何截断，完整保存

### 🛠 工程

- **工具调用解析更稳，减少因格式错误浪费 token**
  - `_loads_json` 升级为 4 级兜底修复：①标准 → ②未配对反斜杠转义 → ③字符串内未转义换行/制表符（`\n`/`\t` 修正）→ ④多余尾逗号删除（`{...",}`），全局统一复用
  - 新增 `_extract_last_action_json`：扫描所有「成对错括号」对象（字符串感知，追踪 `in_str`/`esc`），返回键集合与 `CONTROL_KEYS={"action","continue","need_continue","think_more","message"}` 相交的最后一个候选；开头即 `[` 纯数组（多次工具调用）直接返回数组；替代原先脆弱的「方法5/6/7」正则抓取
  - `_build_fc_tools` 去除「续轮剥离 Function Calling 工具」逻辑，续轮也始终下发 FC 工具，模型可用结构化调用而非散文 JSON
  - 配套独立校验脚本 8 用例全过（含未转义换行、纯数组、尾逗号、正文误触发不应判为工具等边界）

- 版本号统一更新至 v8.0.4（含 README 中英 badge、`about.txt`、`xcli_core/constants.py` 中央 `VERSION`、TUI banner、LSP/MCP `clientInfo.version`）

---

## v8.0.3 (2026-08-07) — 体验增强

### ✨ 新功能

- **TUI 新增 Vim 风格键位**（默认开，可用 `/vim` 开关）
  - 输入框**模态编辑**：`Esc` 在 NORMAL / INSERT 间切换；NORMAL 下
    - 移动：`h j k l`、`w / b`（跳词）、`0 / $`（行首/行尾）、`^`（首个非空白）、`gg / G`（文首/文尾）
    - 进入插入：`i / a / o`（插入/追加/下方新行）、`I / A / O`（行首/行尾/上方新行）
    - 编辑：`dd`（删行）、`x`（删字）、`dw`（删词）、`d$`（删到行尾）、`u`（撤销）
    - 普通模式下 `回车` = 下移一行（与 vim 一致）
  - 核心状态机抽成纯模块 `xcli_core/vim_keys.py`（`VimInputState`，不依赖 textual），配 `tests/test_vim_keys.py` 单测，18 项动作全部验证通过
  - 聊天区导航（输入框未聚焦时生效）：`j / k` 逐行滚动、`Ctrl+F / B` 翻页、`Ctrl+D / U` 半页、`Ctrl+Space` 切换焦点、`i` 聚焦并进入插入
  - 输入框下方提示栏实时显示 `-- INSERT --` / `-- NORMAL --` 模式；`/help` 已补充 Vim 键位说明
  - 可通过 `config.json` 的 `vim_mode: false` 默认关闭

### 🛠 工程

- 版本号统一更新至 v8.0.3（含 README 中英 badge、`about.txt`、`xcli_core/constants.py` 中央 `VERSION`、TUI banner、LSP/MCP `clientInfo.version`）

---

## v8.0.2 (2026-08-07) — 小修复版本

### 🐛 Bug 修复

- **加载动画在非 TTY 环境不再污染输出流**（提交 `c81914a`）
  - `_generate_response_with_animation` 的 `show_animation` 用 `print("\r...")` 逐帧（约 10 帧/秒）输出 `love.txt` 情话 + spinner，仅真终端能原地覆盖；被聊天前端 / WebSocket 桥 / 管道 / 日志镜像捕获时每帧变成一行垃圾混进对话显示
  - 加 `sys.stdout.isatty()` 守卫：非 TTY 只输出单行提示、不跑逐帧 `\r` 动画
  - TUI 模式（`tui_output_callback`）本就跳过动画，不受影响
- **非 TTY 环境保留情话「人味」**（提交 `1c52482`）
  - 上一版修复导致聊天界面完全看不到情话，改为：非 TTY 在请求开始输出一句随机情话（`💭` 前缀，只打一次、零残帧）
  - `love.txt` 读取时过滤 `http/https` 行，避免把反战标语 / 网址当情话甩出
  - 真 TTY 逐帧情话 + spinner 动画、TUI 模式均不受影响
- **修复文件管理器跨平台路径串台**（本次提交）
  - 模型在 Windows 主机上常给出 Linux/Mac 风格绝对路径（如 `/home/user/Desktop`、`/Users/<谁>/Desktop`、`/root/Desktop`），`os.path.abspath` 在 Windows 下会错误地拼成 `C:\home\user\Desktop` 并报「路径不存在」
  - 新增 `_resolve_cross_platform_path`：Windows 下把 `/home/<用户>/…`、`/Users/<用户>/…`、`/root/…` 统一映射到当前用户家目录对应位置（`~/Desktop` 等）；Linux/Mac 下这些路径本身合法，原样保留
  - `file_manager` 全部 10 个操作（list/read/write/append/copy/move/delete/search/info/mkdir）的路径解析均改用该归一化函数

### 🛠 工程

- 版本号统一更新至 v8.0.2（含 README 中英 badge、`about.txt`、`xcli_core/constants.py` 中央 `VERSION`、TUI banner、LSP/MCP `clientInfo.version`）

---

## v8.0.1 (2026-08-07) — Release

### ✨ 新增功能

- **Operit 市场插件转译层全面落地**
  - `plugins/operit_loader.py` 增强：`OkHttp.newClient()`、`OkHttpRequest.execute()` 改为异步、`OkHttpResponse` 新增 `json()` 与 `statusMessage()`（基于 `http.HTTPStatus`）
  - `plugins/operit_translate.py` 新增：Operit `.ts` 插件 → xiaoli-cli `.py` 脚手架生成器（自动提取 METADATA、生成 `exports` 胶水，原 TS 作参考注释保留）
  - 接入 5 个已全链路验证的 Operit 市场插件：
    - `market_time` — 时间查询 / 格式化
    - `market_duckduckgo` — 网页内容抓取与清洗
    - `market_crossref` — Crossref 学术文献检索
    - `market_network_test` — HTTP 连通性测试
    - `market_reader` — 本地代码递归搜索

### 🛠 工程

- 版本号统一更新至 v8.0.1（含 README 中英 badge、`about.txt`、`xcli_core/constants.py` 中央 `VERSION`、TUI banner、LSP/MCP `clientInfo.version`）

---

## v5.4.0 (2026-05-09) — Release

### ✨ 新增功能

- **跨平台进程保护模块** (`xcli_core/process_protection.py`)
  - **单实例保护** — 防止重复启动，Windows 使用命名 Mutex，macOS/Linux 使用 fcntl 文件锁（自动清理残留锁文件）
  - **进程优先级提升** — Windows: `SetPriorityClass` (ABOVE_NORMAL/HIGH/REALTIME)，macOS/Linux: `os.nice()` + `renice`
  - **Windows PPL 风格保护** — `SetErrorMode` 抑制系统错误弹窗 (SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX)、`faulthandler` 崩溃堆栈捕获
  - **POSIX 信号保护** — macOS/Linux 忽略 SIGHUP（终端关闭不退出）、注册 SIGTERM 优雅关闭、macOS 忽略 SIGPIPE
  - **看门狗监控** — 后台线程监控父进程状态，父进程退出时自动清理并退出
  - **关闭钩子系统** — 注册自定义清理函数，进程退出时自动执行
  - **一键启用** — `enable_process_protection()` 单函数调用启用全部保护
  - **`/protect` 命令** — CLI 中查看保护状态，`/protect test` 重新测试所有保护

###  改进

- `platform_utils.py` 新增 `is_process_running()`、`get_process_priority()`、`set_process_priority()` 跨平台工具函数
- `cli_base.py` 启动时自动初始化进程保护，退出时自动清理
- `cli_core.py` 启动 banner 显示保护状态图标（单实例/优先级/PPL/看门狗）
- 全版本号统一更新至 v5.4.0

---

## v5.2.0 (2026-05-08)

### ✨ 新增功能

- **插件内存管理器** (`plugin_memory_manager.py`) — TTL 自动淘汰 + 懒加载机制
  - 后台线程定期扫描空闲插件，超过 TTL（默认 5 分钟）自动从内存卸载，释放资源
  - AI 调用已卸载的插件时自动重新加载（懒加载），对用户完全透明
  - 核心插件（`tool_search`）可钉住永不淘汰，保障基础功能可用
  - 可配置参数：TTL 时间、最大空闲插件数、扫描间隔、钉住列表
  - `/status` 命令和 TUI 侧栏实时显示内存管理状态（已加载/已卸载/统计）
  - `search_tools` 支持搜索已卸载插件（使用缓存的元数据，无需加载实例）

###  统一插件格式

- **统一自研插件入口类名为 `Liugin`** — 18 个插件从 `class Plugin` 统一为 `class Liugin`
  - 加载器保留 `Plugin` 回退兼容，第三方插件仍可用旧格式
  - 测试块中 `Plugin()` 调用同步更新为 `Liugin()`

###  TUI 修复

- **修复消息分类失效** — `_write_raw` 中空字符串 `'' in msg` 永远为 True，导致所有消息显示为工具成功样式；替换为正确的 emoji 标记（✅/❌/🤖）
- **修复侧栏切换失效** — Textual 无 `.visible` 布尔属性，改用 `has_class("hidden")` + CSS 类控制显隐
- **修复侧栏隐藏动画** — CSS `display: none` 阻止过渡动画，改用 `width: 0` + `opacity: 0` 方案
- **修复 TextArea 导入缺失** — `constants.py` 可用性检查未导入 `TextArea`、`Rule`
- **修复 `set_timer(0)` 崩溃** — 欢迎动画首行延迟为 0.0 导致 Textual 8.x 除零错误（`ZeroDivisionError`），使用 `max(0.01, delay)` 修复

###  改进

- `UnifiedToolManager` 重构：集成 `PluginMemoryManager`，所有工具访问统一走 `_ensure_loaded` 路径
- 新增 `get_all_tools_info()` 方法，系统提示词可列出所有注册工具（含已卸载）
- 新增 `get_tool_by_name()` / `memory_manager` 属性，兼容旧 `LiuginManager` 接口

---

## v5.1.4 (2026-04-29)

###  新增功能

- **桌面GUI自动化插件** (`gui_auto`, 20 操作) — 基于 Windows UI Automation (UIA) API，AI 可识别和操控桌面应用
  - 元素树获取 (`snapshot`) — 获取整个屏幕或指定窗口的 UI 元素树，支持自定义遍历深度
  - 元素交互 — 点击/右键/双击（名称模糊匹配 + 坐标点击），文本输入（中文 Unicode）、清空、发送按键
  - 窗口管理 — 列出所有窗口 (`windows`)、聚焦指定窗口 (`focus`)
  - 元素查询 — 查找/查找所有/详情/值/子树/存在检查/状态，共 8 个查询操作
  - 高级功能 — 等待元素出现（带超时）、高亮闪烁元素（GDI 红色边框）、滚动
  - MCP/FC 完整定义，AI 通过 Function Calling 直接调用，非 Windows 环境优雅降级

- **AI 生图插件** (`ai_image`) — 基于 ai.2x.nz 自然语言生图接口
  - 自然语言描述 + 直接 Tag 双模式
  - 工作流切换、画风选择、分辨率调整
  - 异步生成 + WebSocket 进度推送
  - 生成历史记录

- **Web UI 后端** (`webui_server.py`) — WebSocket 实时通信 + 静态文件服务
  - 纯 Python 实现，基于 `websockets` 库
  - 支持命令行参数 (`--port` / `--host`)
  - 与前端 `webui.html` 配合，提供完整的浏览器端 AI 交互体验

###  改进

- **Web UI 前端重写** (`webui.html`) — 从纯静态页面升级为 WebSocket 实时交互
  - 大厂设计感 UI，响应式布局
  - 实时消息流、打字机效果
  - 支持工具调用结果展示

###  文档

- 更新 README.md: 插件列表、项目结构、badge 版本号
- 更新 CHANGELOG.md: v5.1.4 完整变更记录
- 更新 HELP.md: 新增 GUI 自动化使用说明

###  测试

- 新增 gui_auto 插件 30 个单元测试（工具信息、MCP 定义、参数转换、错误处理、操作路由）

---

## v5.1.3 (2026-04-28)

###  新增功能
- **图像生成插件** (`image_generator`) — 基于 ai.2x.nz 的 ComfyUI 在线服务，自然语言/Tag 双模式，支持中文描述，28 个角色工作流可选，分辨率可调（最大 1344×1344）
- **记忆系统插件** (`memory_plugin`) — 包装 `xcli_core/memory.py` 的完整记忆工具，AI 可写日记、读日记、搜索记忆、管理聊天记录、操作长期记忆 MEMORY.md
- **AI 编程助手横评页面** (`compare.html`) — 7 款工具（Claude Code / Codex CLI / Gemini CLI / Aider / Copilot CLI / 小狸 / TG HELPER）25+ 维度同口径对比

###  修复
- 修复记忆系统插件（`Liugin` 类在 `xcli_core/memory.py` 中定义但未被插件管理器加载）导致 AI 无法调用记忆工具的问题，新增 `plugins/memory_plugin.py` 包装层

###  文档
- 全面更新 README.md 至 v5.1.3
- 新增记忆系统、Clawli 远程模式、MCP 协议支持、定时任务、系统通知等功能说明
- 更新插件列表：15 个 → 17 个（+image_generator, +memory_plugin）
- 更新操作数：141 → 141+
- 补充 MCP 协议支持说明（17 个插件全部实现 MCP 定义）
- 补充插件开发文档中 `Liugin` / `Plugin` 双协议说明

###  贡献者
- 感谢 **艾轮 卧壳** 对本版本的贡献 🖤

---

## v5.1.2 (2026-04-26)

###  新增功能
- **自动语法检查系统** — 编辑操作(edit/multi/insert/delete_lines/create/write/append)完成后自动检查代码语法，通过显示 ✓，失败显示详细错误信息（行号、列号、错误描述）
- **主动语法检查** — 新增 `syntax_check <文件>` / `check <文件>` 操作，AI 可随时主动检查任意文件语法
- **多语言支持** — 语法检查覆盖 Python (ast.parse + py_compile)、JavaScript、TypeScript、JSON、YAML、TOML、HTML/XML (标签匹配)、CSS (括号匹配)、Shell (bash -n)、SQL
- **Diff 弹窗** — 每次编辑操作完成后自动弹出新终端窗口，显示修改前/修改后的完整内容（带行号）、diff 差异、新增/删除行数统计。支持 `diff_popup on/off` 开关，默认开启。兼容 Windows (cmd)、macOS (Terminal.app)、Linux (gnome-terminal/xterm/konsole 等)
- **默认模型更新** — Ollama 默认模型从 qwen2.5 更新为 gemma4:31b
- **Web UI** — 新增纯静态 HTML 界面 (`webui.html`)，无需后端，浏览器直接打开。包含对话界面（气泡+快捷指令+打字动画）、代码编辑器（行号+Tab+Ctrl+S）、文件浏览器、系统状态面板、引擎/工具一览、实时日志
- **TUI 动画系统** — 为 TUI 模式添加流畅动画效果，包括启动过渡、消息淡入、光标呼吸等微交互
- **TUI 多行输入** — 支持 Shift+Enter 换行输入，长 prompt 不再受限于单行，编辑体验大幅提升
- **Windows EXE 启动器** — `launcher.exe` 一键启动，无需预装 Python 环境，解压即用
- **Gitee Go CI 流水线** — 新增 `.gitee/pipeline.yml`，支持 Gitee 平台自动化构建与测试

###  修复
- 修复 TUI 模式下部分终端不支持 256 色导致渲染异常的问题
- 修复 `launcher.py` 在 Python 3.12 环境下 `datetime.utcnow()` 弃用警告
- 修复 Gitee Go 流水线 YAML 格式错误导致 CI 失败的问题
- 修复插件加载时 `__pycache__` 缓存文件干扰模块发现的边界情况

###  优化
- TUI 渲染性能优化，减少不必要的屏幕重绘，输入响应延迟降低约 40%
- 启动器依赖检测逻辑重构，离线环境下启动速度提升 2-3 秒
- 终端宽度适配优化，80 列窄终端下不再出现排版错乱
- 移除全局 emoji 依赖，适配无 emoji 字体的终端环境

###  文档
- 全面更新 README.md / README.en.md 版本标识至 v5.1.2
- 更新 CHANGELOG.md 补充 v5.1.2 变更记录

###  贡献者
- 感谢 **艾轮 卧壳** 对本版本的贡献 🖤

---

## v5.1.1 (2026-04-26)

###  新增功能
- **浏览器自动化插件** (`browser_auto`) — 基于 Playwright 的无头浏览器操控，31 个操作：导航/交互/截图/JS 执行/PDF/cookies
- **子 Agent 系统** (`sub_agent`) — 多 Agent 并行协作，spawn/list/status/result/send/kill，独立任务分配与结果回收
- **统一安全层** (`safety.py`) — AI 风险识别 + 三模式切换（普通/人工/无限制），所有工具调用前统一拦截检查
- **OpenAI 兼容引擎** (`openai_engine`) — 支持 DeepSeek、Grok、硅基流动、本地 vLLM 等所有 OpenAI 格式 API
- **自动化测试套件** — 113 个 pytest 用例，覆盖全部 15 个插件 + 引擎 + 核心模块
- **CI 工作流** — GitHub Actions: 语法检查 + ruff lint + pytest (Python 3.10/3.11/3.12 矩阵) + 项目结构验证

###  重构
- **插件大优化** — 17 个插件 → 15 个，5689 行 → 4309 行
  - `code_editor` + `code_search` → `code_editor`（编辑+搜索统一）
  - `git_tools` + `git_workflow` → `git_tools`（基础+工作流统一）
  - `auto_engineer` + `project_analyzer` → `auto_engineer`（质量+分析统一）
  - 删除 `scheduler.py`（空文件）
- **引擎精简** — 移除 7 个旧引擎（MiMo/GLM/QwQ/讯飞/iFlow/MaaS/SDK_openAI），保留 ollama + 新增 openai
- **启动器重写** — `launcher.py` 从 1741 行精简到 666 行，修复重复方法和硬编码引擎名
- **cmd_executor 跨平台** — 移除 Windows-only 限制，支持 Linux/macOS/Windows

###  修复
- 修复 `code_editor` 的 `diff_text` 解析器被 `split(maxsplit=2)` 拆坏分隔符的问题
- 修复 `cmd_executor` 中坏掉的 `from ai_cli import` 循环导入
- 修复 `launcher.py` 中两个重复的 `run()` 和 `show_final_result()` 方法

###  文档
- 全面更新 README.md / README.en.md 适配 v5.1.1
- 新增 `config.json.example` 配置模板

---

## v5.0.0 (2026-04-25)

###  新增功能
- **TUI v2** — 全新 TUI 界面，暗色主题 + 现代布局
- **完整 MCP 协议支持** — 为所有插件添加 MCP (Model Context Protocol) 定义
- **代码统计 Skill** (`code_stats`) — 新增 Skill 协议示例
- **工程化自动化插件** — 新增 `auto_engineer`、`project_analyzer`、`git_workflow`
- **任务调度器** (`scheduler`) — 定时任务支持

###  架构改进
- **重写代码沙箱** — 全新的安全沙箱实现，支持超时控制和资源限制
- **完整测试套件** — 192 个测试用例，覆盖核心功能

---

## v3.6.0-release (2026-04-25)

###  新增功能
- **精准代码编辑器** (`code_editor`) — 搜索替换、批量编辑、diff 对比
- **代码搜索理解** (`code_search`) — 跨文件搜索、正则匹配、符号提取
- **Git 版本控制** (`git_tools`) — 完整 Git 操作支持
- **TUI 默认模式** — 图形化界面为默认启动方式

###  架构重构
- 拆分 `ai_cli.py`（3860行）为模块化 `xcli_core/` 包
- 新增入口点: `python ai_cli.py`

---

## v3.5 (2026-02-12)
- 初始开源版本
