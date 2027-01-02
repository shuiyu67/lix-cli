# Lix CLI v10.0.0 规划案（单文件合并版）

> 基线：v9.6.1（c5f0b6c，745 passed / 30 skipped）。本文件由六份规划文档原样合并，供协作者一次性通读后按第 4 部分（SPEC）分工提 PR。
> 硬红线：反特调——评测与用户共用同一份包、同一套默认行为；9.x 配置 / 插件接口 / lix-link/1.0 契约 / TUI 三主题全部向后兼容。

## 目录

1. **文档索引**（INDEX.md）
2. **10 项决策台账**（DECISIONS.md）
3. **产品需求（PRD）**（PRD.md）
4. **技术规格（SPEC）**（SPEC.md）
5. **交互设计**（UX_FLOW.md）
6. **验收计划（QA）**（QA_PLAN.md）
---

# 第 1 部分 · 文档索引（INDEX.md）

# Lix CLI 10.0.0 规划文档索引

> 基线：v9.6.1（`c5f0b6c`），745 passed / 30 skipped。规划阶段已完成：只写文档，未写实现代码。  
> 硬红线（全线一致）：反特调——评测与用户共用同一份包、同一套默认行为；9.x 配置 / 插件接口 / `lix-link/1.0` 契约 / TUI 三主题全部向后兼容。

## 文档清单（阅读顺序）

| # | 文档             |  行数 | 负责      | 内容                                                                                                                                                       |
| - | -------------- | --: | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0 | `DECISIONS.md` |  28 | 主理人拍板   | 10 项决策台账（多模态默认改开、W1 写串行、Team 不设上限、1.0 协商扩展、成本只读配置、图标议题撤销、健康=1 禁确认、非 TTY 退出码 2、AC-07 判 0 不过 G4、MVP 不调 sub_agent）                                          |
| 1 | `PRD.md`       | 242 | 许清楚（PM） | 主张与硬红线、四条能力线 P0/P1/P2、Team Agent 完整产品定义、AC-01–AC-12、G1–G6 阶段门、§8 已拍板                                                                                     |
| 2 | `SPEC.md`      | 751 | 高见远（架构） | `lix_core/orchestration/` 分层架构、并发执行器三阶段流水与四不变量、媒体协商默认开+自动降级、四级预算守卫、Team Agent engine 池与凭据隔离、`lix-link/1.0` 协商扩展、`TEAM_NON_INTERACTIVE` 与 `--format json` |
| 3 | `UX_FLOW.md`   | 374 | 颜好看（设计） | 单主角换幕纪律、`/team` 交互流、探测不伪造数据三铁律、分配表 IA、预算页脚单行、几何符号对照表（图标库议题撤销）、三主题对比度核算                                                                                   |
| 4 | `QA_PLAN.md`   | 360 | 严过关（QA） | 五镜验收、42 TC 映射 AC-01–AC-12、状态覆盖矩阵、17 边界 + 8 反作弊（反特调静态审计）、12 条 P0 一票否决、Go/No-Go；SPEC 占位已回填                                                                 |

## 依赖关系与发布门顺序

```
A1/A2（并发+预算）→ D1-D3（探测/选模/分配表）→ B1/B2+C1 → D4/D5 → B3+C2/C3 → A3+B4+C4
```

## 决策状态

全部 10 项已拍板并同步至四份文档（PRD/SPEC/UX_FLOW/QA_PLAN 回改完成，残留检查通过）。唯一遗留执行期验证项：G1 定向验证「lix-link/1.0 解析器忽略未知 payload 键」。

## 下一步（等用户指令）

- G1 契约冻结已具备条件；G2 起进入实现（写代码），另开工作流执行。
- 25×4 评测收尾与提分复核为独立工作线。

---

# 第 2 部分 · 10 项决策台账（DECISIONS.md）

# Lix CLI 10.0.0 决策台账（DECISIONS.md）

> 拍板人：水鱼（用户）。日期：2027-01-02。来源：PRD §8 五问 + 设计/验收待确认项 + 主理人范围裁决。
> 各成员须按本台账回改对应文档，冲突时以本台账为准。

| # | 决策 | 拍板结果 | 影响 | 待回改 |
|---|------|----------|------|--------|
| 1 | 多模态默认开关 | **逐模型开关保留，默认值由「关」改「开」+ 自动降级**：新模型默认勾「图」；旧配置不动（向后兼容）；上游协议不收图时自动退回纯文本不报错；`LIX_*_INPUT` 保留为强制覆盖（含强制关） | PRD §5 默认行为变化清单、A3 契约；SPEC §10/§13 三段式协商默认值；QA BD-06 判据 | PM/架构/QA |
| 2 | 同轮写冲突策略 | **W1：写/执行串行**；W2 乐观并发仅接口预留不启用 | SPEC §5.6、QA BD-02/03 | 架构（已按此写，确认即可） |
| 3 | Team Agent 准入 | **不设模型上限**（用户明确否决「上限 4」）；护栏不变：每模型需自行配置凭据、四级预算照常生效、探测失败隔离不变 | SPEC §14.2、QA PR-04 判据、PRD §4.1 `max_models` 参数语义改为可配置无硬上限 | PM/架构/QA |
| 4 | Lix Link 2.0 承载 | **`lix-link/1.0` 协商扩展**（capabilities 加法字段 + 双向降级），不做双协议栈；1.0 解析器对未知 payload 键的忽略行为在 G1 定向验证 | SPEC §9、QA LK 用例 | 架构/QA（已按推荐） |
| 5 | 成本探测数据来源 | **只展示配置单价**，无则标「未配置」，不编造、不外接定价表 | PRD §4.2、QA PR-05 | （文档已一致） |
| 6 | 图标库选型 | **议题撤销**：TUI 沿用 9.6.1 现有几何符号 + 文字体系，不引入新图标库、不新增色槽；官网/文档需要矢量图标时按需内联 MIT SVG（单枚拷贝，不做库依赖）；验收线维持「零 emoji 功能图标」 | SPEC §13/IconRegistry 方案作废、UX_FLOW 图标章节改写、QA BD/AT 中图标库字样调整 | 架构/设计/QA |
| 7 | 健康=1 的选择页 | **展示但禁用确认键**（便于诊断），PRD §4.2/§4.3 口径对齐为「<2 个健康模型不可确认派发；=1 可查看探测结果但不进入 ROLE_PLAN」 | PRD §4、UX_FLOW 已按此设计 | PM 对齐口径 |
| 8 | `/team` 非 TTY 行为 | **报错退出码 2**；headless 探测加 `--format json` | SPEC §8、QA 用例 | 架构/QA |
| 9 | AC-07 强度 | 「≥2 个不同 model 标识调用记录」为目标值，但**判 0 时不得通过 G4** | QA_PLAN §2 AC-07 判据 | QA（已按此写，确认即可） |
| 10 | 单模型退化与 sub_agent（QA 上报的 PRD/SPEC 冲突，主理人裁决范围） | **MVP 不调用 sub_agent**：仅启用 1 个模型时 Team 退化为提示 + 单模型正常执行；「以 sub_agent 为执行原语」列入 P2。PRD §4.4 特例按此修订，SPEC §7.7/§16.3 维持 | PRD §4.4、QA TC-AC06-06 | PM/架构/QA |

## 未重新讨论、按既有推荐执行

- PRD §8-④、⑤ 与 #4/#5 相同；设计待确认 3（Remix Icon 建议）被 #6 覆盖。

## 回改完成后动作

- PM：PRD §5 默认行为变化清单、§4.1/§4.2/§4.4 口径修订。
- 架构：SPEC §10/§13/§14.2 与 IconRegistry 章节按 #1/#3/#6/#8 修订。
- 设计：UX_FLOW 图标章节按 #6 改写为「沿用现有几何符号」。
- QA：BD-06/PR-04/AT 图标相关判据按 #1/#3/#6/#9 修订。

---

# 第 3 部分 · 产品需求（PRD）（PRD.md）

# Lix CLI 10.0.0 产品需求文档（PRD）

> 基线：v9.6.1（commit `c5f0b6c`），工作区干净；133 个 py、25 个插件、37 个测试文件；全量 745 passed / 30 skipped。
> 证据来源：主理人已核实的 FrontierHarness Arena 1214 同模型对照、指定代码位置、`.design/lix_link/WIRE_CONTRACT.md`。
> 专家包参考出处（只引结论，不复述原文）：`ROUTER.md` §一/§四；`40-architecture/ai-agent-patterns.md` §三/§五；`00-harness/harness-architecture.md` §三/§四/§五/§七/§八之三/§九；`10-standards/contract-prose.md` §一/§二。

## 0. 一句话主张与硬红线

**主张**：把 Lix CLI 从"单模型串行通用 Agent"升级为"通用并行执行 + 多模型多专家协作 + 跨端协同"的同一套产品能力，让同模型任务跑得更快、更稳、更少超时，并让用户按模型专长组建自己的 Team Agent。

**硬红线（不可协商）**：
- **反特调**：不做任何针对榜单/评测集的代码分支、提示词分支或默认参数分支；评测与真实用户共用同一份安装包、同一套默认行为。所有指标改善必须来自通用产品能力。
- **兼容底线**：9.x 配置、插件接口、`lix-link/1.0` 继续可用。
- **人工闸门**：涉及高爆炸半径（花钱、改对外契约、删数据、碰个人数据）的操作保留用户确认，不因提速或 Team Agent 自动放行（`harness-architecture.md` §七）。
- **图标与文案**：TUI 沿用 9.6.1 现有几何符号与文字体系，不引入新图标库、不新增色槽（DECISIONS.md #6）；官网/文档需要矢量图标时按需内联 MIT 授权的 SVG（单枚拷贝，不做库依赖）；禁止 emoji 作为功能图标；禁止紫色→粉色渐变；禁止 "Welcome to" / "Lorem ipsum" 类占位文案。

## 1. 问题陈述与证据基线

| 事实 | 出处 |
|------|------|
| 头部 harness 98/100 平均 178s；Lix 78/100 平均 512.5s（同模型对照） | FrontierHarness Arena 1214，主理人核实 |
| 超时组 93.8% 轮次仅发 1 个工具调用，通过组 66.7% | 同上 |
| `lix_core/cli_core.py:1253` 同轮多工具调用为 `for tc in tool_calls:` 串行执行 | 代码定位 |
| `lix_core/cli_tools.py:162` `process_tool_calls_concurrent` 在主链路 0 调用 | 代码定位 |
| 无时间预算收尾守卫，预算耗尽后仍继续发起工具调用 | 主理人核实 |
| `lix_core/config.py:88` `image_input`/`audio_input`/`video_input` 默认 False，由 `LIX_*_INPUT` 打开，形成评测与常规使用的两套默认 | 代码定位 |
| `plugins/sub_agent.py:173` spawn 出的子 agent 线程共用 `self.cli.current_engine`，即单模型多专家并行 | 代码定位 |
| `lix_core/model_registry.py:292` `list_models()` 已能列出用户配置、env 注入与内置 `Lix auto` | 代码定位 |

**问题**：用户配置了多个模型，却只能让同一个模型扮演多个专家；同轮工具调用串行、无预算收尾，导致长任务超时、轮次膨胀；跨端任务链路已通但缺少多端并行与可观测编排；多模态默认由 env 控制，通用产品行为不一致。

## 2. 目标用户、指标与非目标

**主要用户**：在终端/TUI 中使用 Lix CLI 完成编码、写作、建模、数据分析等复合任务的个人开发者与知识工作者；已配置 ≥2 个模型账号，关心完成率与等待时长。
**次要用户**：用 Lix Link 在多设备间派发与汇总任务的单机多端用户；沿用 9.x 配置与插件的存量用户。

**指标（1 主 + 2 护栏，均在上线前埋点，下列数值均为目标值、非实测）**：
- 主指标：同模型标准任务集通过率，目标 ≥ 95/100（9.6.1 实测 78/100，头部对照 98/100）。
- 护栏 1：同模型标准任务集平均端到端耗时，目标 ≤ 300s（9.6.1 实测 512.5s）。
- 护栏 2：单位任务模型调用与 token 开销，目标 ≤ 9.6.1 同任务集的 1.2 倍，防止并发与 Team Agent 引入无界成本。

**非目标（每条附理由）**：
1. 不做评测集特调或隐藏配置开关 —— 违反反特调硬红线，且会让线上行为与验收结果不一致。
2. 不做模型训练、微调或内置私有权重 —— 模型能力由宿主提供，harness 只负责上下文、工具编排、验证与闸门（`ai-agent-patterns.md` §三）。
3. 不做 Team Agent 与 Lix Link 的统一跨端调度 —— 两者解耦，避免 `lix-link/1.0` 契约膨胀与双重鉴权面；跨端仍走 task.submit/result 语义。
4. 不做无人工确认的全自动职能分配与任务派发 —— 分配表涉及成本与权限，属人工闸门范围（`harness-architecture.md` §七/§九）。
5. 不做破坏性配置迁移 —— 兼容底线要求 9.x 配置零改动可运行。

## 3. 四条能力线：用户价值、清单、优先级与依赖

优先级定义：**P0** = 10.0.0 发布门必需；**P1** = 同版本内完成，缺失不阻断核心主张；**P2** = 可延后至同版本后续迭代。

### 3.1 能力线 A：执行引擎提速与预算

用户价值：同轮工具调用不再排队，长任务有明确时间上限与收尾结论，减少超时与无效轮次。

| 功能 | 优先级 | 契约要点 |
|------|:---:|------|
| A1 同轮只读工具并发执行 | P0 | 主链路按只读/写分类并发化；只读组并行，写组按冲突策略执行；结果按调用序号回填对话历史 |
| A2 全局与单轮时间预算守卫 | P0 | 会话/任务/单轮/单工具四级预算；预算触发后停止新工具调用并强制产出当前可用结论与未完成项清单 |
| A3 通用媒体能力协商 | P1 | 以模型声明与统一探测结果决定是否回传媒体，取代"仅靠 `LIX_*_INPUT` env 开启"的双轨默认；默认值由"关"改"开"：新模型默认启用图像输入，旧配置不动（向后兼容）；上游协议不收图时自动退回纯文本、不报错；`LIX_*_INPUT` 保留为强制覆盖（含强制关）（DECISIONS.md #1） |
| A4 工具调用并发事件与可观测 | P1 | 向 TUI/日志输出并发度、耗时、取消与失败原因，供预算面板与验收埋点消费 |

### 3.2 能力线 B：Lix Link 2.0 跨端协同

用户价值：多设备任务状态可续查、可并行扇出与汇总，断线不丢任务。

| 功能 | 优先级 | 契约要点 |
|------|:---:|------|
| B1 `lix-link/1.0` 契约与端口保持不变 | P0 | 9294 中继 / 9295 节点、Challenge-Response、字段与错误码、防环与跳数、离线队列 TTL 均不变更 |
| B2 断线重连与任务状态续查 | P0 | 重连后按 `task_id` / `root_task_id` 恢复 pending 状态与事件去重 `(task_id, seq)`；不重复执行已终态任务 |
| B3 多端并行扇出与结果汇总 | P1 | 一次提交向多个目标设备并行派发，汇总各端 `task.result`，冲突结论显式列出；沿用 `max_hops`/`allowed_senders` 校验 |
| B4 设备能力声明与路由提示 | P2 | 节点声明可用模型与工具类别，供 CLI 提示"该端能否承接此任务"；不参与 Team Agent 选模 |

### 3.3 能力线 C：交互与工作流升级

用户价值：预算、并发进度、检查点与角色分配表在 TUI 中可见可控，减少"不知道它在干什么"的等待焦虑。

| 功能 | 优先级 | 契约要点 |
|------|:---:|------|
| C1 `/team` 与 `/team probe\|models\|plan` 命令族 | P0 | 与 `liugin_commands` 斜杠命令体系一致；TUI 与 CLI 均可调用 |
| C2 预算与并发进度面板 | P1 | 展示剩余预算、并发工具数、角色状态；适配 obsidian/amber/paper 三主题；极简模式不混入 Team/Link 面板（沿用 `WIRE_CONTRACT.md` §6 极简白名单纪律） |
| C3 会话检查点与回退 | P1 | 通过验证的状态记为 checkpoint；连续 2 轮无进展停止修订并升级用户；不自动用旧失败日志修订（`harness-architecture.md` §四/§五） |
| C4 会话恢复与命令帮助 | P2 | 重开会话恢复 Team 计划与 Link 任务视图；`/help` 覆盖新命令 |

### 3.4 能力线 D：Team Agent 模式（核心构想，完整定义见 §4）

用户价值：把"单模型多专家并行"升级为"多模型多专家并行"，按模型实际能力与成本分配角色，而非让用户手工试错。

| 功能 | 优先级 | 契约要点 |
|------|:---:|------|
| D1 模型可用性探测（健康/能力/延迟/成本） | P0 | 会话级四维探测，失败隔离 |
| D2 启用模型选择与会话状态机 | P0 | 用户多选，最少 2 个健康模型方可进入协作 |
| D3 职能分配表生成与人工确认 | P0 | 主模型产出候选表，用户确认/改写后才派发 |
| D4 角色任务分派与汇总 | P1 | 按 DAG 依赖并行执行，Coordinator 汇总与冲突标注 |
| D5 分层失败降级与预算护栏 | P1 | 单角色→整体→单模型三级降级，过程对用户可见 |
| D6 以 `sub_agent` 为执行原语的集成 | P2 | MVP 不调用 `sub_agent`（DECISIONS.md #10）；后续版本将其作为 Team Agent 成员内的执行原语 |

### 3.5 依赖关系

```
A1/A2（并发与预算） ──软前置──> D4/D5（多模型并行需可控预算）
A4（并发事件）      ──> C2（预算面板）
D1/D2/D3           ──> C1（命令族）
C1（选择/确认 UI）  ──> D2/D3（用户交互载体）
B1/B2              ──独立──> D（Team Agent 不接管跨端调度）
B3（多端扇出）      ──复用──> A2 预算语义与 C3 检查点语义（不共享执行器）
```

发布门顺序：A1+A2 → D1+D2+D3 → B1+B2+C1 → D4+D5 → B3+C2+C3 → A3+B4+C4。

## 4. Team Agent 模式完整产品定义

本质：把现有单模型多专家并行（`plugins/sub_agent.py`）升级为多模型多专家并行。模型按指令表完成探测、由用户选模、产出职能分配表、经用户确认后分派与汇总。

### 4.1 开启方式与会话状态机

- 开启方式：Team Agent 默认启用（`plugins_config.py` `ENABLE_TEAM_AGENT = True`，`/team` 命令族随插件加载直接可用，不隐藏）；进 TUI 后 `/team on` 启动四维探测并进入会话状态机。配置级 `lix.team.enabled` / `LIX_TEAM_ENABLED` 为 P2，当前未实现，不作为开启入口。
- 关闭：`/team off`（或将 `ENABLE_TEAM_AGENT` 设为 False 并重启）；关闭后所有会话回到 9.6.1 单模型执行路径，角色 engine 全部销毁。
- 状态机：`DISABLED → PROBING → MODEL_SELECT → ROLE_PLAN → ACTIVE`，旁路 `DEGRADED` 与 `DISABLED`。任何一步失败或用户取消均进入明确状态并输出原因，不允许静默停留。
- 会话级参数（默认值均为产品默认）：`lix.team.max_models` 可配置、**无硬上限**（用户明确否决固定上限；护栏不变——每模型需自行配置凭据、四级预算照常生效、探测失败隔离不变）（DECISIONS.md #3）；`lix.team.probe_timeout_sec` 默认 8；`lix.team.probe_total_timeout_sec` 默认 15；`lix.team.enabled_models` 默认空（由用户选择写入会话，不自动修改 `current`）。

### 4.2 模型可用性探测

数据源：`lix_core/model_registry.py:292 list_models()` 的返回全集（用户配置模型、env 注入模型、内置 `Lix auto`），逐个探测，不新增模型来源。

| 维度 | 探测方法 | 失败/未知处理 |
|------|----------|---------------|
| 健康 | 向每个模型发最小成本请求（轻量列表或极短补全），校验 HTTP 2xx、协议可解析、鉴权有效；不发送任何用户数据 | 超时、4xx/5xx、解析失败 → 标 `unavailable` 并记录错误码；仅展示错误码，不回显 `api_key` 或密钥片段 |
| 能力 | 读取配置声明的 `max_input` / `max_output` / `protocol` / 多模态与工具调用支持字段；不由模型自报、不靠模型名称推断 | 配置未声明 → 标 `unknown`，在分配表中按"通用"处理并允许用户手工指定 |
| 延迟 | 记录探测请求端到端耗时（首字节与总耗时），仅作展示与超时预算参考 | 超时按健康维度失败处理；不因慢而自动淘汰模型 |
| 成本 | 仅读取配置中已存在的单价字段；无单价即标 `unknown`，展示为"未配置"档位 | 不估算、不编造价格；成本只作用户提示与预算护栏，不作自动淘汰依据 |

并发与超时：单模型超时目标 ≤ 8s，整体探测目标 ≤ 15s（目标值）；单模型超时或异常不得中断其余模型；结果缓存在会话内，提供 `/team probe --refresh` 主动重探；缓存不落盘密钥。全部模型不可用时，不进入 `MODEL_SELECT`，提示错误码并维持单模型模式。

### 4.3 用户选择启用模型

- TUI 呈现多选表：模型名、来源（`config` / `env` / `内置`）、健康状态、能力标签、探测延迟、成本档位（未知标"未配置"）。
- 准入口径（DECISIONS.md #7）：健康可用模型 < 2 个时**不可确认派发**；其中 = 1 个时选择页仍展示探测结果（便于诊断）但确认键禁用、不进入 `ROLE_PLAN`，明确提示保持单模型模式；= 0 个时不进入有效选择，提示错误码并维持单模型模式。
- 用户勾选后写入会话状态；可随时 `/team models` 改选。改选后 `team_plan` 失效，必须重新生成职能分配表并重新确认（`harness-architecture.md` §六：显式默认，不允许隐式沿用旧表）。
- 选择不改 `model_registry` 的 `current`；Coordinator 仍为当前会话主模型。

### 4.4 职能分配表

- **由谁产出**：当前会话主模型（Coordinator，`current`）基于探测表与当前任务目标生成候选分配表；不让各候选模型自荐角色，避免自评失真（`harness-architecture.md` §三/§九）。
- **依据什么**：只用探测所得的客观字段（上下文窗口、输出上限、协议、多模态/工具调用能力、延迟、成本档位）+ 用户声明的角色偏好 + 任务类型；能力为 `unknown` 的模型只分配"通用"角色或由用户手工指定，禁止凭模型名称猜测专长。
- **表字段（每条必填，未知写 `unknown`）**：角色名、职责描述、绑定模型、输入依赖角色、输出类型、工具权限级别、单角色调用次数/时间预算、失败 fallback。
- **用户确认/改写**：生成后必须展示并等待确认；用户可增删改角色、换绑模型、调整预算与 fallback。未确认零派发。确认结果作为会话 `team_plan`，`/team plan` 可查、`/team plan --edit` 可改写；改写后再次确认生效。
- 特例（DECISIONS.md #10）：仅启用 1 个模型时，Team 模式退化为「提示 + 单模型正常执行」——不生成多模型分配表，MVP **不调用** `sub_agent`；「以 `sub_agent` 为执行原语」的集成列入 P2（§3.4 D6），不伪装成多模型协作。

### 4.5 任务分派与汇总

- **Coordinator**：当前主模型负责拆解任务、按 `team_plan` 分派、汇总与最终交付；成员模型只处理本角色子任务，不直接写主会话历史。
- **分派契约**：每个子任务携带角色说明、输入产物引用、期望输出格式、工具白名单、单角色预算与超时；无依赖的子任务并行执行，有依赖的按 DAG 顺序执行；共享文件写入遵循 A1 的写冲突策略。
- **产物契约**：每个成员返回结构化结果（结论、产物路径、自检命令结果、未决问题）。验证权归位：成员可自检，是否达标由 Coordinator 依据机械验证结果（测试/构建/门禁）裁定，不由成员自评（`harness-architecture.md` §三）。
- **汇总契约**：Coordinator 合并结论，冲突项并列展示并标注分歧模型，不静默取其一；最终输出列明"各角色结论 + 未覆盖项 + 验证方式"，禁止出现"已全部验证"表述（`harness-architecture.md` §八之三）。
- **循环边界**：同一子任务最多 3 轮修订、连续 2 轮无进展停止并升级用户（`harness-architecture.md` §五）。

### 4.6 与现有 `sub_agent` 的关系与边界

| 项目 | `plugins/sub_agent.py`（9.x） | Team Agent（10.0.0） |
|------|-------------------------------|----------------------|
| 模型范围 | 单模型，子线程共用 `self.cli.current_engine`（`sub_agent.py:173`） | 多模型，按 `team_plan` 为各角色绑定独立 engine |
| 角色来源 | 模型在对话中临时 spawn | 探测表 + 用户确认的职能分配表 |
| 接口形态 | `spawn/list/status/result/send/kill/clean/stats` | `/team` 命令族与会话状态机 |
| 关系 | 保留原语义与原接口；MVP 中 Team Agent 不调用它，P2 起作为执行原语（DECISIONS.md #10） | 上层编排器；不替换、不破坏 `sub_agent` 默认 `current_engine` 行为 |

边界：Team Agent 不接管 Lix Link 跨端任务；所有工具调用仍经过 `lix_core/safety.py` 策略与人工闸门；多模型可能需要用户各自配置凭据，单模型鉴权失败不自动切换到未授权模型。

### 4.7 失败降级

1. 单模型探测失败 → 标 `unavailable`，其余模型继续；总体可用 < 2 → 不进入 `ROLE_PLAN`，维持单模型。
2. 单角色执行失败或超时 → 按该角色 `fallback` 指定的备用模型重试至多 1 次；仍失败则由 Coordinator 接管该角色子任务，并在汇总中标注"原模型未完成"。
3. 半数以上角色失败，或 Coordinator 失败/预算耗尽 → 整体降级为单模型会话，停止新分派，输出已完成产物与失败清单。
4. 所有降级必须向用户输出降级原因、受影响角色与已完成产物，并写入会话事件；禁止静默丢弃子任务或静默换模型。

## 5. 兼容与迁移策略

**向后兼容清单（不得破坏）**：
- `config.json` 9.x 字段、扁平 `api_key/base_url/model` 隐式模型、`LIX_*` / `OPENAI_*` env 注入、`Lix auto` 内置条目（`model_registry.py:292`）。
- 25 个插件接口与 `Liugin` 契约；`plugins/sub_agent.py` 全部 operation；`lix_core/safety.py` `TOOL_POLICY` 与 `PLAN_WRITE_RULES`；极简模式白名单。
- `lix-link/1.0` 全量字段、认证握手、错误码、9294/9295 端口、离线队列与防环/跳数语义（`WIRE_CONTRACT.md` §0–§8）。
- TUI 三主题 obsidian/amber/paper 与 `/link` 命令。
- 全量测试 745 passed / 30 skipped 基线不回退。

**默认行为变化清单（需在发布说明显式列出）**：
| 变化 | 9.6.1 | 10.0.0 | 用户处置 |
|------|-------|--------|----------|
| 同轮工具执行 | `cli_core.py:1253` 串行 | 只读并发、写按冲突策略 | 无需改配置；可用预算参数关闭并发 |
| 媒体回传默认 | `image_input` 等默认 False，由 `LIX_*_INPUT` 打开 | 默认由"关"改"开"：新模型默认启用图像输入，旧配置不动（向后兼容）；上游协议不收图自动退回纯文本、不报错（DECISIONS.md #1） | `LIX_*_INPUT` 仍为强制覆盖（含强制关）；发布说明列出受影响模型 |
| Team Agent | 不存在 | 默认启用（`ENABLE_TEAM_AGENT = True`，`/team` 命令族直接可见） | `/team off` 后行为与 9.6.1 一致 |
| 时间预算 | 无收尾守卫 | 默认启用会话/任务/单轮/单工具预算 | 预算值可配置；告警在触发前展示 |
| Lix Link | 1.0 | 1.0 契约不变，新增能力按协商 | 1.0 节点与 2.0 节点互通 |

## 6. 可验收标准（全部数值为目标值，非实测）

| 编号 | 验收标准（可观测、可测量） |
|------|---------------------------|
| AC-01 | 同轮 ≥2 个只读工具调用走并发路径，主链路不再调用 `cli_core.py:1253` 串行分支；固定双只读调用用例 wall-clock 目标 ≤ 串行的 0.7 倍；写工具冲突策略可配置且结果顺序与调用序号一致 |
| AC-02 | 预算耗尽后目标 ≤1 轮内停止新工具调用并输出收尾结论与未完成项；超时组中"单轮仅 1 个工具调用"占比相对 93.8% 下降，目标 ≤ 60% |
| AC-03 | 标准任务集（同模型、同一默认包）通过率目标 ≥ 95/100，平均耗时目标 ≤ 300s，成本相对 9.6.1 同集目标 ≤ 1.2 倍 |
| AC-04 | 3 个可用模型下 `/team probe` 并发探测总耗时目标 ≤ 15s、单模型超时目标 ≤ 8s；任一模型超时/鉴权失败不影响其余模型输出，且输出不含 `api_key` 明文或片段 |
| AC-05 | 健康模型 = 1 时选择页可查看探测结果但确认禁用、不进入 `ROLE_PLAN`；< 2 个健康模型时不可确认派发；未确认 `team_plan` 时派发次数为 0（DECISIONS.md #7） |
| AC-06 | 确认后的 `team_plan` 每行含角色、绑定模型、职责、输入依赖、输出、工具权限、预算、fallback；改选模型后旧 `team_plan` 失效并要求重新确认 |
| AC-07 | 一次 Team Agent 会话中目标 ≥2 个不同 `model` 标识的调用记录；`sub_agent` 未开启 Team 时仍共用 `current_engine`，行为不变 |
| AC-08 | 单角色失败按 fallback 重试 ≤1 次，仍失败由 Coordinator 接管并标注；整体降级时输出已完成产物 + 失败清单，无静默丢弃 |
| AC-09 | 9.x 配置、插件接口、`lix-link/1.0` 帧与错误码、三主题与 `/link` 全量回归通过（745 passed / 30 skipped 不回退） |
| AC-10 | Team Agent 默认启用且 `/team` 命令族可见；执行 `/team off` 后会话行为与 9.6.1 一致；评测与用户使用同一安装包、同一默认行为，无评测分支开关 |
| AC-11 | `lix-link/1.0` 节点与 2.0 节点互通；断线重连后目标 ≤5s 内恢复 pending 任务状态，`(task_id, seq)` 去重不产生重复执行；防环/跳数/发送方白名单不被放宽 |
| AC-12 | TUI 新增面板适配三主题且极简模式不混入 Team/Link；零 emoji 功能图标（统一 SVG 图标库），无占位模板文案 |

## 7. 阶段划分与阶段门（不写时间估计）

| 阶段门 | 准入产出物 | 通过条件 |
|--------|-----------|----------|
| G1 契约冻结 | 10.0.0 兼容清单、探测字段契约、职能分配表结构、标准任务集与基线采集脚本 | 评测包与用户包为同一包；9.6.1 基线可复现；§8 开放问题已拍板 |
| G2 执行引擎与预算 | A1/A2/A4 | AC-01、AC-02、AC-03 达标；全量测试不回退 |
| G3 Team Agent MVP | D1/D2/D3 + C1 命令族 | AC-04、AC-05、AC-06、AC-10 达标；未确认零派发 |
| G4 协作闭环与降级 | D4/D5 + A3 | AC-07、AC-08 达标；成本护栏不被突破 |
| G5 跨端与交互工作流 | B1/B2/B3 + C2/C3 | AC-09、AC-11、AC-12 达标；1.0/2.0 互通 |
| G6 统一验收与发布 | 发布说明、默认行为变化清单、迁移检查表、埋点看板 | AC-01–AC-12 全部通过；无特调分支；默认行为清单与实现逐条一致 |

## 8. 风险与开放问题（五项均已拍板，见 DECISIONS.md）

以下五项已于 2027-01-02 由用户（水鱼）拍板，台账见同目录 `DECISIONS.md`；此处保留原问题与结论以便追溯：

1. **通用多模态默认开关**：已拍板（#1）——逐模型开关保留，默认值由"关"改"开" + 自动降级：新模型默认启用图像输入，旧配置不动，上游协议不收图自动退回纯文本不报错，`LIX_*_INPUT` 保留为强制覆盖（含强制关）。
2. **同轮写工具冲突策略**：已拍板（#2）——W1 写/执行串行；W2 乐观并发仅接口预留不启用。
3. **Team Agent 准入与内置模型**：已拍板（#3）——不设模型上限（用户否决"上限 4"），护栏不变：每模型需自行配置凭据、四级预算照常生效、探测失败隔离不变；内置 `Lix auto` 参与职能分配未另行限制，按探测客观字段处理。
4. **Lix Link 2.0 承载方式**：已拍板（#4）——`lix-link/1.0` 协商扩展（capabilities 加法字段 + 双向降级），不做双协议栈；1.0 解析器对未知 payload 键的忽略行为在 G1 定向验证。
5. **成本探测数据来源**：已拍板（#5）——只展示配置单价，无则标"未配置"，不编造、不外接定价表。

每项决策的日期/选择/解读/影响以 `DECISIONS.md` 为准；§5 默认行为变化清单已同步更新。

## 9. 技术代劳表（细节由架构师补充）

| 决定 | 假定产品选择 | 为什么 | 改的代价 | 架构师确认 |
|------|-------------|--------|---------|-----------|
| 并发执行模型 | 只读组并发、写组按 §8 决策 | 立即消除 `cli_core.py:1253` 串行瓶颈 | 中：影响历史回填顺序与取消语义 | 待补充 |
| Team Agent 引擎绑定 | 按角色独立 engine，Coordinator 用 `current` | 与 `sub_agent.py:173` 单引擎现状解耦 | 高：涉及 engine 生命周期与凭据隔离 | 待补充 |
| Lix Link 2.0 兼容策略 | 按 §8 决策 | 保证 1.0 节点与端口契约不变 | 高：改协议名需双栈 | 待补充 |
| 图标库 | 沿用 9.6.1 几何符号 + 文字体系，不引入新图标库（DECISIONS.md #6） | 遵守 P0 禁令，避免 emoji 功能图标且不新增依赖 | 低：无需替换 | 已按台账确认 |

---

# 第 4 部分 · 技术规格（SPEC）（SPEC.md）

# Lix CLI 10.0.0 架构规格（SPEC.md）

> 需求权威：同目录 `PRD.md`（241 行，已冻结）。本文件是 PRD 的架构落实，不推翻其硬红线。
> 代码基线：v9.6.1 `c5f0b6c`，745 passed / 30 skipped；全部代码位置为本次定向核对，非推测。
> 本文所有性能数值均为**目标值、非实测**；所有"建议默认值"均标注，发布前须主理人确认。

## 0. 阅读约定与证据出处

| 引用简写 | 出处 |
|---|---|
| [PRD §x] | `.design/lix_cli_10/PRD.md` |
| [WC §x] | `.design/lix_link/WIRE_CONTRACT.md`（`lix-link/1.0` 唯一线路契约权威） |
| [spec-as-contract §x] | 专家包 `references/10-standards/spec-as-contract.md` |
| [runtime-defensive §x] | 专家包 `references/10-standards/runtime-defensive.md` |
| [code-organization §x] | 专家包 `references/10-standards/code-organization.md` |
| [ai-agent-patterns §x] | 专家包 `references/40-architecture/ai-agent-patterns.md` |
| 代码定位 | 直接读取 `lix-cli-latest` 源码，标注 `文件:行号` |

本文按 [spec-as-contract §2] 自包含标准编写：点名文件、点名接口签名、明确不做、内嵌已知坑、以端到端验证收尾（§17）。

---

## 1. 架构总图（分层与依赖方向）

依赖铁律（[code-organization §1]）：**依赖只能向下，下层禁止 import 上层**。

```
┌─────────────────────────────────────────────────────────────────────┐
│ 表现层：TUI (lix_core/tui.py, rich_tui.py) / CLI 入口 (ai_cli.py)     │
│   - 斜杠命令注册沿用 liugin_commands（tui.py:4884 现有机制）          │
│   - 预算与并发进度面板（C2，适配 obsidian/amber/paper 三主题）         │
│   - 极简模式不混入 Team/Link 面板 [WC §6]                             │
└──────────────┬──────────────────────────────┬───────────────────────┘
               ↓                              ↓
┌──────────────────────────────┐  ┌──────────────────────────────────┐
│ 命令层：/team 命令族 (C1)     │  │ 命令层：/link 命令（9.x 原样保留）│
│ plugins/team_agent.py        │  │ plugins/lix_link.py（不动）      │
│  只做参数解析与输出组装，      │  │                                  │
│  业务全部下沉编排层            │  │                                  │
└──────────────┬───────────────┘  └───────────────┬──────────────────┘
               ↓                                  ↓
┌─────────────────────────────────────────────────────────────────────┐
│ 编排层（新增包 lix_core/orchestration/，10.0.0 核心增量）             │
│  Coordinator         团队编排总入口（状态机持有者）                   │
│  TeamPlanner         职能分配表生成与 schema 校验                    │
│  BudgetGuard         四级时间预算守卫（§6）                          │
│  ConcurrentToolRunner  同轮工具并发执行（§5）                        │
│  ModelProbe          D1 四维探测（§7.2）                             │
│  RoleEnginePool      每角色独立 engine 生命周期与凭据隔离（§7.4）     │
│  MechanicalVerdict   机械裁定接口（§7.6）                            │
│  LinkGateway(协议)   Lix Link 扇出/续查编排侧接口定义（§9）           │
│  MediaNegotiator     A3 媒体能力协商（§10）                          │
│  EventLog            A4 并发/预算事件流（§11）                       │
│  编排层不 import 表现层与命令层；编排层之间互不横向 import 业务逻辑     │
└──────────────┬──────────────────────────────────────────────────────┘
               ↓
┌─────────────────────────────────────────────────────────────────────┐
│ 引擎与插件层（9.x 原样；本次仅 3 处受控改造，见 §2 标注）              │
│  lix_core/cli_core.py    FC 主链路（1225-1307）改调编排层执行器       │
│  lix_core/cli_tools.py   旧并发实现 process_tool_calls_concurrent    │
│                          （:161，主链路 0 调用）退役标注，不删不调     │
│  lix_core/model_conn.py  trim_history_for_window（:81-119）不动      │
│  lix_core/model_registry.py / protocols/ 不动                       │
│  lix_core/multimodal.py  ContextVar 媒体通道（:62-88）受控改造（§5.4）│
│  plugins/*.py 25 个 Liugin 插件接口不动                              │
│  plugins/sub_agent.py    单模型多专家（:173 不改，AC-07 第二条）      │
└──────────────┬──────────────────────────────────────────────────────┘
               ↓
┌─────────────────────────────────────────────────────────────────────┐
│ 基础层                                                               │
│  lix_core/safety.py  TOOL_POLICY(:43) / PLAN_WRITE_RULES(:225) /    │
│                      SafetyLayer.check(:480) —— 语义不变             │
│  lix_core/config.py  env_model_entry(:55) / LIX_*_INPUT(:88)        │
│  lix_core/session.py / cli_history.py / persistent_mode.py          │
│  lix_link/ 包（WC 冻结实现）+ lix_link/compat.py 新增适配器（§9.2）   │
└─────────────────────────────────────────────────────────────────────┘
```

**边界声明**：
- 编排层与 `lix_link` 的依赖方向：`lix_core/orchestration/link_gateway.py` 只定义协议（接口）；实现适配器放 `lix_link/compat.py`，由它 import 编排层接口（向上依赖契约、向下实现），避免 `lix_core` 反向 import `lix_link`。
- Team Agent 与 Lix Link 互不调用对方执行器（[PRD §2 非目标 3]），只共享预算语义与检查点语义的配置值（[PRD §3.5]）。
- `sub_agent.py` 保留 9.x 原语义；Team Agent MVP 不调用它（§7.7 边界论证）。

---

## 2. 目录树与新增/改动文件清单

> 规则（[code-organization §4]）：单文件 ≤300 行（不含空行注释）、单一职责、入口只装配、按资源分包。

```
lix-cli-latest/
├── lix_core/
│   ├── cli_core.py                  [改造] FC 主链路 1225-1307：把 for tc 串行
│   │                                       循环替换为 ConcurrentToolRunner.execute_batch()
│   │                                       调用；新增 --budget-* 参数解析透传（§6.5）；
│   │                                       其余 2600 行不动
│   ├── cli_tools.py                 [标注] process_tool_calls_concurrent(:161) 加
│   │                                       "deprecated, superseded by orchestration" 注释；
│   │                                       不删除（保留 9.x 兼容面）
│   ├── multimodal.py                [改造] §5.4：新增 bind_invocation()/end_invocation()
│   │                                       与调用级媒体上下文；begin_tool_turn/take_pending_media/
│   │                                       shrink_history_media 签名向后兼容（caps,protocol
│   │                                       两参调用继续可用）
│   ├── config.py                    [改造] §6.5：新增 resolve_budget()；§10：扩展
│   │                                       LIX_*_INPUT 支持显式关闭值（0/false/no/off）；
│   │                                       env_model_entry 其余字段不动
│   ├── orchestration/               [新增包] 以下每文件单一职责
│   │   ├── __init__.py              [新增] 仅包装配（<100 行）
│   │   ├── contracts.py             [新增] ToolCallSpec/ToolInvocationContext/ToolOutcome/
│   │   │                                   BatchResult/BudgetSpec/BudgetSnapshot/BatchCancelToken
│   │   │                                   纯 dataclass，无 IO
│   │   ├── concurrent_runner.py     [新增] ConcurrentToolRunner（§5，≤300 行）
│   │   ├── budget_guard.py          [新增] BudgetGuard + resolve_budget 显式解析（§6）
│   │   ├── media_negotiator.py      [新增] MediaNegotiator + resolve_media_caps（§10）
│   │   ├── event_log.py             [新增] EventLog（§11，会话内存环形缓冲 ≤5000 条）
│   │   ├── model_probe.py           [新增] ModelProbe 四维探测（§7.2）
│   │   ├── engine_pool.py           [新增] RoleEnginePool（§7.4）
│   │   ├── team_state.py            [新增] TeamStateMachine + 会话事件存储（§7.5）
│   │   ├── team_planner.py          [新增] TeamPlanner + TEAM_PLAN_SCHEMA 校验（§7.3）
│   │   ├── coordinator.py           [新增] Coordinator 分派/汇总/降级编排（§7.5-7.6）
│   │   ├── mechanical_verdict.py    [新增] MechanicalVerdict 接口与默认实现（§7.6）
│   │   └── link_gateway.py          [新增] LinkGateway 协议定义（仅接口 + FanoutReport
│   │                                        dataclass，实现在 lix_link/compat.py）
│   （图标议题撤销，DECISIONS #6：不新增 ui/icons.py 与 assets/icons——
│    TUI 沿用 9.6.1 现有几何符号 + 文字体系，不引入图标库，见 §13 #10）
├── plugins/
│   ├── team_agent.py                [新增] /team 命令族注册（Liugin 契约 +
│   │                                        command_handler），只解析参数与组装输出
├── lix_link/
│   └── compat.py                    [新增] LinkGateway 实现适配器：扇出 submit_task
│                                           循环、重连续查、(task_id,seq) 去重校验；
│                                           node.py/store.py/protocol.py 不动
├── tests/
│   ├── test_concurrent_runner.py    [新增] 双只读并发时序、乱序完成顺序回填、
│   │                                        取消/超时、媒体隔离
│   ├── test_budget_guard.py         [新增] 四级预算触发与收尾输出
│   ├── test_team_probe.py           [新增] 四维探测、失败隔离、密钥不回显
│   ├── test_team_state.py           [新增] 状态机迁移与未确认零派发
│   ├── test_team_plan_schema.py     [新增] team_plan schema 校验与失效
│   ├── test_media_negotiation.py    [新增] 协商优先级、新模型默认「图」开、
│   │                                        旧配置不动、协议自动降级与 LIX_*_INPUT 强制覆盖
│   ├── test_link_gateway.py         [新增] 扇出降级、断线续查、去重
│   └── test_team_commands.py        [新增] /team 命令族输出与错误码
└── docs/
    └── decisions/ADR-001..005.md    [新增] 五条 ADR（并发模型/引擎绑定/Link 兼容/
                                            媒体协商/图标议题撤销），按模板五段填写
```

**明确不改动**（兼容面）：`model_registry.py`、`model_conn.py`、`safety.py`、`session.py`、`persistent_mode.py`、`protocols/*`、25 个插件、`plugins_config.py`（除新增 `ENABLE_TEAM_AGENT = True` 一行，默认启用）、`lix_link/node.py|store.py|protocol.py|executor.py|daemon.py|config.py`、TUI 三主题。

---

## 3. 术语契约（人话 / 决定 / 代价）

| 术语 | 人话 | 决定 | 改的代价 |
|---|---|---|---|
| 同轮工具并发 | 模型一次让 AI 干好几件事时，这几件事同时跑而不是排队 | 只读工具进线程池并发，写/执行工具串行；结果按调用顺序回填 | 中：动主链路循环与历史回填，改坏会 400 |
| 时间预算 | 给会话/任务/单轮/单工具各设一个"最多花多久"的表 | 四级独立计时，取最小者生效；耗尽后停止新调用、本地产出收尾清单 | 低：纯新增，可配置可关闭 |
| Team Agent | 让你配置的多个不同模型各扮一个角色分工干活 | 主模型产分配表、你确认后才派发；每角色独立 engine 独立凭据 | 高：engine 生命周期与凭据隔离，后补等于重写 |
| 机械裁定 | 角色说"我做完了"不算数，跑测试/构建才算数 | Coordinator 只依据 MechanicalVerdict 结果判定 | 中：需约定每角色自检命令格式 |
| 协商式媒体 | 按模型逐个开关决定要不要传图，协议不收就自动退回纯文本 | 逐模型开关默认「开」（新模型默认勾「图」，旧配置不动）+ 协议不收自动降级 + LIX_*_INPUT 强制覆盖（含强制关），三段式解析 | 低：单点解析函数，向后兼容 |
| Lix Link 协商扩展 | 老版本节点和新版本节点还能互相说话，新功能只有双方都懂才用 | 协议名保持 lix-link/1.0，新增可选字段，对端不懂就退回老路径 | 中：新增字段解析与降级分支 |
| 幂等回填 | 无论工具多快多慢完成，对话里的结果顺序和模型发起顺序一致 | 按 tool_calls 下标索引回填，worker 线程禁止直接写历史 | 中：旧实现曾在 worker 里写 assistant 消息，必须废弃该路径 |

---

## 4. 能力缝三角闭合表（定义 / 实现 / 消费者）

按 runtime-defensive 与架构四纪律：任何能力缺一角即删或标"本轮不实现"。

| 能力 | 定义 | 实现 | 消费者 | 默认值（显式 resolve） | 失败语义 |
|---|---|---|---|---|---|
| 并发执行 | `ConcurrentToolRunner.execute_batch(specs, budget, cancel)` | `orchestration/concurrent_runner.py` | `cli_core.py:1253` 主链路 | `lix.concurrency.enabled=true`；`max_read_workers=4`（建议） | 单调用失败归一为 ToolOutcome(ok=False)，不炸整批 |
| 时间预算 | `BudgetGuard` + `resolve_budget(cfg, args, env)` | `orchestration/budget_guard.py` | 主循环 `cli_core.py:887`、Runner 逐调用 deadline | 四级预算全部启用（§6.1 建议值），`0` 显式关闭 | 配置非法在加载时大声失败，指名字段 |
| 媒体协商 | `MediaNegotiator.resolve_caps(entry, protocol, env)` | `orchestration/media_negotiator.py` | `cli_core._current_media_caps(:1314)` | 声明优先，未声明即 False，env 可覆盖 | 协议不支持返回 False + 原因文本，不静默 |
| 模型探测 | `ModelProbe.probe_all(names, timeouts)` | `orchestration/model_probe.py` | `/team probe`、TeamPlanner | `probe_timeout=8s`，`probe_total=15s`（建议） | 单模型失败标 unavailable + 错误码，不中断其余 |
| 角色引擎 | `RoleEnginePool.acquire(model_name)` | `orchestration/engine_pool.py` | Coordinator 分派执行 | 会话内缓存，`/team off` 与会话结束销毁 | 鉴权失败标 `TEAM_ENGINE_AUTH_FAILED`，不自动换未授权模型 |
| 机械裁定 | `MechanicalVerdict.evaluate(checks)` | `orchestration/mechanical_verdict.py` | Coordinator 汇总 | checks 来自 team_plan 每角色声明 | 命令无法执行 = unverified，不许写"已验证" |
| Link 扇出 | `LinkGateway.submit_fanout(targets, ...)` | `lix_link/compat.py` | `/link` 扩展参数 | 对端无 batch.fanout 能力时退化为逐端 submit | 端失败逐端标 FAILED，汇总并列冲突 |
| Link 续查 | `LinkGateway.resume_pending(root_task_id)` | `lix_link/compat.py` | 节点重连钩子 | 重连即查，终态不重执行 | 查不到状态按 FAILED 可重投 [WC §5] |

**孤儿能力自查**：以上 8 项全部有真实消费者；无"预留接口"。A4 EventLog 消费者为 C2 面板与日志埋点（[PRD §3.1 A4]），G2 阶段即接面板，不留空转。

---

## 5. 并发执行器契约（A1）

### 5.1 数据结构（orchestration/contracts.py）

```python
@dataclass(frozen=True)
class ToolCallSpec:
    index: int            # 在本轮 tool_calls 中的原始下标，回填顺序的唯一依据
    call_id: str          # 模型给的 tool_call id（cli_core.py:1262 现取法不变）
    tool_name: str
    arguments: dict
    tier: str             # safety.tier_of() 结果："read"|"write"|"exec"

@dataclass
class ToolInvocationContext:
    call_id: str
    caps: dict            # MediaNegotiator 解析出的 image/audio/video bool
    protocol: str
    deadline: float       # monotonic 绝对时刻
    cancel_event: threading.Event
    pending_media: list   # 本调用私有的媒体 part 收集器

@dataclass
class ToolOutcome:
    index: int
    call_id: str
    ok: bool              # 四个事实各自上报，绝不互相吞并 [runtime-defensive §一]
    timed_out: bool
    cancelled: bool
    result_text: str      # 归一化文本（normalize_tool_text 后）
    media_parts: list     # 本调用捕获的多模态 part
    error_code: str | None    # timeout | cancelled | denied | invalid_input | upstream_error | conflict
    duration_ms: int
    # 不变量：调用方只需判断 ok 与 error_code 两种情况，满足归一化自查 [runtime-defensive §一]

@dataclass
class BatchResult:
    outcomes: dict[int, ToolOutcome]   # index -> outcome，必有全部下标（含被取消项）
    batch_wall_ms: int
    concurrency_used: int
```

### 5.2 接口签名

```python
class ConcurrentToolRunner:
    def __init__(self, cli, budget: BudgetSpec, event_log: EventLog,
                 max_read_workers: int = 4): ...
    def execute_batch(self, specs: list[ToolCallSpec]) -> BatchResult:
        """主线程调用。三阶段：pre-flight 安全审查 -> 分组并发执行 -> 按下标汇总。"""
```

### 5.3 执行流水（三阶段）

1. **Pre-flight（主线程，串行）**：对每个 spec 依次执行 `safety.get_safety().check(tool_name, args_dict)`（现 `cli_core.py:1431-1434` 逻辑）。原因：`SafetyLayer._ask_user_confirm` 是交互式入口，`_session_allow` 有锁（safety.py:540），人工闸门**绝不允许在 worker 线程里并行弹确认**。被拒调用直接产出 `ToolOutcome(ok=False, error_code="denied")`，不再进入执行阶段——与 9.x 行为一致（模型拿到"操作被拒绝"回执）。
2. **分组执行**：
   - `read` 组：`ThreadPoolExecutor(max_workers=min(len(read_specs), max_read_workers))` 并发。
   - `write`/`exec` 组：**串行**执行（方案 W1，默认；W2 见 §5.6）。write 与 exec 在主循环线程顺序执行，保持与 9.x 相同的确认语义。
   - 执行次序：先 read 组（并发），后 write/exec 组（串行）；任一 read 调用抛异常不影响其余（worker 内 catch 归一化）。
3. **按下标回填（主线程）**：`BatchResult.outcomes[index]` 供 `cli_core` 按 `for i, tc in enumerate(tool_calls)` 顺序 append `{"role":"tool","tool_call_id": tc["id"], "content": ...}`；媒体 part 以 `([{"type":"text","text":...}] + media_parts)` 形式拼入（现 1288-1294 逻辑不变）；`shrink_history_media(history, keep_recent=2)` 在整批结束后调用一次（现 1301 位置不变）。

### 5.4 媒体采集按调用隔离（关键工程风险）

**现状事实**：`multimodal.py:62-66` 的 `_pending_media/_current_caps/_current_protocol` 是 `ContextVar`，不是进程级全局。但 `ThreadPoolExecutor.submit` **不会**把主线程的 context 复制进 worker，且 worker 线程复用会残留 ContextVar 值——直接并发会出现两种事故：worker 里 `read_media` 取到 `pending=None` 静默丢媒体（multimodal.py:328-330），或读到上一个调用残留的列表串台。

**方案**（调用级隔离，插件零改动）：

```python
# multimodal.py 新增
_active_invocation: ContextVar[ToolInvocationContext | None] = ContextVar(..., default=None)

def bind_invocation(ctx: ToolInvocationContext):
    """worker 线程内调用：在本线程 context 上绑定调用级媒体上下文，返回 token。"""
    tok_inv = _active_invocation.set(ctx)
    tok_caps = _current_caps.set(dict(ctx.caps))
    tok_proto = _current_protocol.set(ctx.protocol)
    tok_media = _pending_media.set(ctx.pending_media)
    return (tok_inv, tok_caps, tok_proto, tok_media)

def end_invocation(tokens): ...  # 逐个 .reset(token)，保证线程复用无残留
```

- Runner 的 worker 函数模板：

```python
def _run_one(spec, ctx):
    tok = bind_invocation(ctx)
    try:
        return self.cli._execute_tool_by_name(spec.tool_name, spec.arguments,
                                              safety_prechecked=True)
    finally:
        end_invocation(tok)
```

- `_execute_tool_by_name` 增加**仅限编排层内部使用**的关键字参数 `safety_prechecked: bool = False`；默认 False 时行为与 9.x 完全一致（内部照常 `safety.check`），所有既有调用方零改动。
- `read_media()`（multimodal.py:317）不改签名、不改逻辑：它读的 `_pending_media` 已被绑定为本调用私有列表。
- 串行路径（write/exec 组、Team 角色内执行、9.x 降级路径）继续用现有 `begin_tool_turn(caps, proto)` 两参签名，行为不变——`begin_tool_turn` 内部兼容为"构造临时 invocation 并绑定"。

### 5.5 取消 / 异常 / 超时传播

| 事件 | 机制 | 结果 |
|---|---|---|
| 用户 Esc/TUI 取消 | `BatchCancelToken` 包装 `_tui_cancel`（cli_core.py:889 现有事件），每阶段间与每个 future 提交前检查 | 未开始项 `cancelled=True, error_code="cancelled"`；进行中的子进程类工具收到事件尽力终止 |
| 单工具超时 | per-call `deadline = now + min(tool_budget, turn_remaining)`；`future.result(timeout=剩余)` | `timed_out=True, error_code="timeout"`，批内其余调用不受影响。**诚实限制**：Python 无法安全杀死进程内卡死的插件线程；仅子进程类工具（cmd_executor、git 等）可被终止，进程内工具超时后标记并继续，不假装已终止（[runtime-defensive §一] 正交上报） |
| worker 异常 | worker 内 `except Exception` 归一化为 `ToolOutcome(ok=False, error_code="upstream_error", result_text=归一化错误文本)` | 不让异常穿透到主循环（[runtime-defensive §三.1]）；空 catch 禁止，全部 `logger.warning` 留痕 |
| 整批超时 | 批级 deadline = turn 剩余预算 | 超时时停止提交新 future，已完成项照常回填 |

### 5.6 写组两种策略（DECISIONS #2 已拍板：W1 串行为默认，W2 接口先钉死不启用）

| 方案 | 接口 | 数据结构 | 代价 |
|---|---|---|---|
| **W1 写组严格串行（推荐默认）** | `write_strategy="serial"` | 无额外结构 | 写组零提速；安全、无回滚语义、实现最薄 |
| W2 乐观并发 + 冲突检测 | `write_strategy="optimistic"`；新增 `ConflictKeyExtractor` 注册表（每插件声明冲突键：`code_editor/file_manager → path 归一化绝对路径`；`git_tools → (repo, ref)`；`cmd_executor → 命令类别`） | `conflict_key(spec) -> str`；批内 key 相同者串行，不同者并行；冲突命中后置调用返回 `error_code="conflict"` | 需逐插件登记冲突键 + 冲突重放语义；MVP 不做文件回滚（见 §16） |

W1/W2 通过 `lix.concurrency.write_strategy` 配置切换，默认 `serial`；无论哪种，**历史回填顺序恒等于调用下标顺序**。

### 5.7 与 `shared_conversation_history` 配对约束

- 不变量 1：每个 `role=tool` 消息的前一条必是含其 `tool_call_id` 的 `assistant(tool_calls)` 消息（`cli_core.py:1234-1246` 先 append 后执行的结构不变）。
- 不变量 2：同一批 tool 消息按 `tool_calls` 下标连续 append，批间不交错。
- 不变量 3：worker 线程**禁止**直接写 `shared_conversation_history`——旧 `cli_tools.py:176-188` 在 worker 里 append `role=assistant` 正是破坏配对的根源，新实现一律经主线程回填；`model_conn.trim_history_for_window`（:81-119）的切点保护因此无需改动。
- 不变量 4：`shrink_history_media` 只在主线程、整批边界调用一次（与现 1301 一致）。

### 5.8 与 safety.py 分级的关系

`tier_of`（safety.py:317）是唯一分级来源，Runner 不自建分级表；未知工具按 `TIER_WRITE` 处理（safety.py:321 现语义），因此**未知工具永不并发**。极简模式白名单检查（cli_core.py:1393）保留在 `_execute_tool_by_name` 内，pre-flight 不重复。

---

## 6. 四级时间预算守卫契约（A2）

### 6.1 预算字段与建议默认值（全部为目标值、非实测，发布前须主理人确认）

| 字段 | 含义 | 建议默认 | 取值范围 | 何时该改 |
|---|---|---|---|---|
| `session_budget_sec` | 会话总时长 | 1800（30 分钟） | [60, 14400]，0=关闭 | 交互长会话用户自行调大 |
| `task_budget_sec` | 单条用户请求（任务）时长 | 900（15 分钟） | [30, 7200]，0=关闭 | headless 评测与 CI |
| `turn_budget_sec` | 单轮（一次模型调用 + 其工具批） | 120（2 分钟） | [10, 600]，0=关闭 | 并发只读批较大时调大 |
| `tool_budget_sec` | 单个工具调用 | 45 秒 | [5, 300]，0=关闭 | 长构建/测试命令场景 |
| `warn_before_sec` | 触发前告警提前量 | 30 | [5, 300] | 想更早看到黄色提示 |
| `finalize_turns` | 预算触发后允许的收尾动作轮数 | 1（固定，即本地收尾，不再发模型请求） | 1 | 不开放 |

配置入口优先级（显式 resolve，不藏在执行逻辑里 [runtime-defensive §二]）：

```
resolve_budget(config.json "lix.budget" 块, --budget-session/--budget-task/
               --budget-turn/--budget-tool 命令行参数, LIX_BUDGET_* env)
  -> BudgetSpec（frozen dataclass）
```

配置错误（类型不对、超范围、负数非零）在**加载时立即失败**，错误信息指名：字段、期望、实际（[runtime-defensive §三] 配置错必须大声失败）。

### 6.2 触发时机与优先级

| 级别 | 计时起点 | 检查点 | 生效方式 |
|---|---|---|---|
| session | `run_conversation` 入口（cli_core.py:862 前） | 每轮循环顶（:887 处）与每次模型调用前 | 置 `FINALIZING` |
| task | 每条新 `user_input` 进入主循环时 | 同上 + 每批工具提交前 | 置 `FINALIZING` |
| turn | 每轮循环体开始 | 模型调用前、工具批提交前、批级 deadline | Runner 批级 deadline + 循环顶检查 |
| tool | 每个工具调用提交时 | `future.result(timeout=剩余)` | per-call deadline（§5.5） |

优先级：`tool < turn < task < session`；生效 deadline 恒取各活跃级别的最小剩余值，单调不减不回退。`persistent_mode.budget_exceeded()`（cli_core.py:893）为既有更高优先级会话级硬顶，保持不动。

### 6.3 收尾消息与未完成项输出格式（本地确定性产出，不发新模型请求，满足 AC-02 ≤1 轮）

```
[预算收尾] 级别: turn|task|session | 已用 {X}s / 预算 {Y}s | 触发轮次: 第 {n} 轮
已完成:
  - 第 i 轮: {本轮结论/产物的既有文本摘要（引用已回填的工具结果，不新造结论）}
未完成项:
  - tool_call_id={id} tool={name} 状态: 未开始|超时|取消 原因: {error_code}
下一步: 继续请重发任务（未完成项已列明，不自动续跑扣费）
```

- 禁止出现"已全部验证""已全部完成"表述（[PRD §4.5 汇总契约]）；未完成项必须逐条列出，禁止静默丢弃。
- 本收尾为通用产品行为，评测与用户同一包同一默认（反特调红线）。

### 6.4 与 `--max-loops` / headless 续跑的关系

- `--max-loops`（cli_core.py:871-878、2630）是**轮次数**上限，与时间预算正交，两者保留、先触发者生效，输出各自格式（loops 触顶走现 1013-1018 路径，预算触顶走 §6.3 格式）。
- headless 续跑兜底（`headless_cont_count <= 3`，cli_core.py:882）：一旦 BudgetGuard 进入 `FINALIZING`，**禁止**续跑再发起模型调用，防止预算耗尽后的无限成本循环；此为通用行为，无任何评测专用分支。
- 取消语义：预算触发置 `BatchCancelToken.cancel()`，进行中批按 §5.5 收敛后回填，再输出 §6.3 收尾。

### 6.5 用户可配置参数汇总

| 入口 | 参数 |
|---|---|
| config.json | `lix.budget.{session_budget_sec, task_budget_sec, turn_budget_sec, tool_budget_sec, warn_before_sec}` |
| CLI | `--budget-session N --budget-task N --budget-turn N --budget-tool N`（秒） |
| env | `LIX_BUDGET_SESSION / LIX_BUDGET_TASK / LIX_BUDGET_TURN / LIX_BUDGET_TOOL`；`LIX_CWD`（通用工作目录覆盖，不设保持启动目录；评测与用户同一默认） |
| 关闭 | 任一级设 0；`LIX_BUDGET_DISABLED=1` 全关（回到 9.x 无守卫行为，显式 opt-out） |

---

## 7. Team Agent 架构契约（D1-D5）

### 7.1 会话状态机

```
DISABLED -> PROBING -> MODEL_SELECT -> ROLE_PLAN -> ACTIVE
                     \              \             \
                      +--> DISABLED   +--> DISABLED +--> DEGRADED(三级降级, §7.6)
```

- 迁移事件与原因全部写入 `TeamStateMachine`（会话内存事件列表）；任何失败/取消进入显式状态并输出原因，禁止静默停留（[PRD §4.1]）。
- `lix.team.enabled: true` 或 `LIX_TEAM_ENABLED=1` 时新会话直接进入 `PROBING`；`/team off` 任意状态可回 `DISABLED`，并销毁全部角色 engine。

### 7.2 模型探测字段 schema（D1）

数据源仅 `model_registry.list_models()`（model_registry.py:292）全集：用户配置 + env 注入 + 内置 `Lix auto`，不新增来源。

```python
@dataclass
class ModelProbeResult:
    name: str
    source: str            # "config" | "env" | "builtin"
    health: str            # "healthy" | "unavailable"
    health_detail: dict    # {http_status:int|None, parse_ok:bool, auth_ok:bool,
                           #  error_code:str|None}   错误码只给码，不给响应体
    capabilities: dict     # 全部来自配置声明，绝不自报、绝不按名字推断：
                           # {max_input:int|"unknown", max_output:int|"unknown",
                           #  protocol:str|"unknown",
                           #  image_input|audio_input|video_input: bool|"unknown",
                           #  tool_calling: bool|"unknown"}
    cost_tier: str         # "configured" | "unknown"；只读配置单价字段，无单价即
                           # "unknown" 展示"未配置"，不估算不编造 [PRD §4.2]
    latency_ms: dict       # {ttfb:int|None, total:int|None} 探测请求实测
    probed_at: float
```

- **密钥绝不回显**：`ModelProbeResult` 由白名单字段逐个构造，函数签名 `redact_probe_result(raw_entry) -> ModelProbeResult` 从不携带 `api_key/base_url`；错误路径只输出 `PROBE_TIMEOUT / AUTH_FAILED / PROTOCOL_ERROR / UPSTREAM_ERROR` 错误码，不回显请求体与密钥片段（满足 AC-04 尾句）。
- **探测方法**：健康探测优先用 provider 原生低成本请求（同 base_url 同鉴权请求模型列表端点；不支持列表端点的协议退化为 `max_tokens=1` 的固定良性短补全），**不发送任何用户数据**。
- **并发与超时隔离**：`ThreadPoolExecutor(max_workers=min(4, len(models)))`（建议值）；单模型 deadline 8s、总 deadline 15s（建议值）；每个 future 独立 try/except，单模型超时/异常只标 `unavailable` 不影响其余。缓存仅存会话内存，`/team probe --refresh` 失效重探；缓存不落盘、不含密钥。
- 全部不可用：不进入 `MODEL_SELECT`，输出 `TEAM_NO_HEALTHY_MODELS`，维持单模型模式（[PRD §4.2]）。

### 7.3 `team_plan` JSON schema（D3）

```json
{
  "version": "1.0",
  "session_id": "<uuid>",
  "created_at": "<iso8601>",
  "confirmed": false,
  "revision": 1,
  "enabled_models": ["m-a", "m-b"],
  "roles": [{
    "role_id": "r1",
    "name": "实现",
    "duty": "职责描述（Coordinator 产出，可被用户改写）",
    "model": "m-a",
    "depends_on": [],
    "output_type": "diff|report|artifact",
    "tool_tier": "read|write|exec",
    "budget": {"max_calls": 8, "sec": 600},
    "fallback": {"model": "m-b", "retry": 1},
    "self_check_cmd": "<该角色产物的机械自检命令，可空>",
    "capability_note": "general|declared"
  }]
}
```

校验规则（`TEAM_PLAN_SCHEMA`，team_planner.py 边界校验 [runtime-defensive §二]）：必填字段缺失、`model` 不在 `enabled_models`、`depends_on` 成环、`fallback.retry > 1` → 整体拒绝并给字段级错误；能力 `unknown` 的模型只能绑 `capability_note: "general"` 角色或由用户手工指定（[PRD §4.4]）。**改选模型后旧 plan 整体失效**（`stale=True`），必须重新生成并重新确认（[PRD §4.3]，显式默认不隐式沿用）。

### 7.4 每角色独立 engine（D2/D4）

```python
class RoleEnginePool:
    def acquire(self, model_name: str) -> EngineProxy:
        """按 (session_id, model_name) 缓存；engine 实例由 model_registry.get_model(model_name)
        的条目独立构造（api_key/base_url/protocol 均取自该条目），与 current_engine
        无共享状态；凭据隔离 = 每角色只持有自己条目的凭据对象，禁止跨角色复制。"""
    def dispose(self, model_name: str) -> None:
        """close 连接并 await 到达静止（先摘回调监听再关连接）[runtime-defensive §一.4]"""
```

- Coordinator 恒用 `self.cli.current_engine`（不改 `model_registry.current`，[PRD §4.3]）。
- 缓存上限 = `lix.team.max_models`（可配置，**无硬上限**——DECISIONS #3；用户未设置上限时不淘汰，护栏由四级预算与探测失败隔离承担）；LRU 淘汰仅在上限被显式设置时生效，逐出前先 `dispose`。
- `/team off`、会话结束、整体降级（§7.6 L2）三条路径都触发 `dispose_all()`；销毁后 engine 不可复用。
- 单模型鉴权失败不自动切到未授权模型（[PRD §4.6 边界]）：`TEAM_ENGINE_AUTH_FAILED` 上抛给 Coordinator 走该角色 fallback 链，fallback 模型也必须属于用户已确认的 `enabled_models`。

### 7.5 分派与存储

- 分派执行：无依赖子任务并行（复用 `ThreadPoolExecutor`，但**不复用** `ConcurrentToolRunner` 的主会话历史路径——每个角色有自己的 `role_history`），有依赖按 DAG 拓扑序。
- 循环边界：同一子任务最多 3 轮修订、连续 2 轮无进展停止并升级用户（[PRD §4.5]）。
- 存储：状态机事件与 `team_plan` 默认**仅存会话内存**；可选落盘 `~/.lix/team/sessions/<session_id>.jsonl`（0600 权限），内容仅含模型名、角色、裁定结果等**非敏感字段**，凭据与对话原文一律不落盘；默认关闭落盘（C4 会话恢复启用时再开，P2）。

### 7.6 Coordinator 汇总与机械裁定接口 + 三级降级

```python
class MechanicalVerdict:
    def evaluate(self, role_id: str, checks: list[dict]) -> Verdict:
        """checks=[{name, cmd}] 来自 team_plan.self_check_cmd；逐条在角色工作目录
        执行并采集 exit_code；返回 {status: pass|fail|unverified,
        checks:[{name, cmd, exit_code, evidence_tail}], verified_by: "mechanical"}。
        cmd 无法执行 = unverified，禁止标记 pass；禁止出现"已全部验证"表述。"""
```

- 汇总输出固定结构：`各角色结论（含分歧并列 + 分歧模型标注） + 未覆盖项 + 验证方式`；冲突项并列展示，禁止静默取其一（[PRD §4.5]）。
- 三级降级实现路径：
  1. **L1 单角色**：按 `fallback.model` 重试 ≤1 次 → 仍失败 Coordinator 接管该子任务，汇总标注"原模型未完成"。
  2. **L2 整体**：失败角色 > 50%，或 Coordinator 失败/预算耗尽 → 停止新分派，输出已完成产物 + 失败清单，会话降级为单模型。
  3. **L3 准入**：健康模型 < 2 不进入 `ROLE_PLAN`；探测阶段单模型失败即标 `unavailable`。
- 所有降级输出原因、受影响角色、已完成产物，并写状态机事件（[PRD §4.7]），禁止静默换模型。

### 7.7 与 `sub_agent.py` 的边界

- 9.x `sub_agent.py` **一行不改**（含 :173 `self.cli.current_engine` 共用行为），保证 AC-07 第二条"未开启 Team 时行为不变"。
- Team Agent MVP **不调用** sub_agent：角色执行走 `RoleEnginePool` + 角色内串行工具执行（角色内同轮多工具也可接 `ConcurrentToolRunner`，但角色历史独立）。"sub_agent 作为成员内执行原语"列为 P2 可选集成（需给 sub_agent 增加显式 `engine_override` 参数，默认 None 才能保持 9.x 行为），本轮不实现。

---

## 8. `/team` 命令契约与错误码表（C1）

注册方式：`plugins/team_agent.py` 按 Liugin 契约提供 `command_handler(args)`，进入 `cli.liugin_commands`（tui.py:4884 现有机制），TUI 与 CLI 斜杠路径均可用；无 emoji，TUI 输出沿用 9.6.1 现有几何符号与文字体系（DECISIONS #6）。

| 命令 | 参数 | 行为 | 输出结构 |
|---|---|---|---|
| `/team` | 无 | 开启本会话 Team 模式，进入 PROBING 并自动探测 | 状态行 + 探测摘要表 |
| `/team probe` | `--refresh` / `--format json`（headless） | 四维探测；`--refresh` 清缓存重探；`--format json` 输出 §7.2 同 schema 的 JSON | 模型名/来源/健康/能力/延迟/成本档位表（或 JSON） |
| `/team models` | `[name1,name2,...]` | 无参=查看可选与已选；带参=改选（写会话，不改 current） | 选择确认 + plan 失效提示 |
| `/team plan` | `--edit` / `--confirm` | 查看/改写/确认分配表；未确认零派发 | plan 表格或确认结果 |
| `/team status` | 无 | 状态机当前态 + 活跃角色 + 预算余量 | 状态摘要 |
| `/team off` | 无 | 关闭，销毁角色 engine，回 9.x 路径 | 关闭确认 |

错误码与恢复动作：

| 错误码 | 触发 | 用户恢复动作 |
|---|---|---|
| `TEAM_DISABLED` | 未开启时调用子命令 | 先 `/team` |
| `TEAM_PROBE_FAILED` | 探测整体异常 | 检查网络/配置后 `/team probe --refresh` |
| `TEAM_NO_HEALTHY_MODELS` | 健康模型 0 个 | 修配置或 env 后重探；保持单模型 |
| `TEAM_INSUFFICIENT_MODELS` | 健康模型 < 2 | 增加可用模型；明确提示"保持单模型模式" [PRD §4.3] |
| `TEAM_INVALID_SELECTION` | 选中名不在注册表 | `/team probe` 查看合法名 |
| `TEAM_PLAN_STALE` | 改选后用旧 plan 派发 | `/team plan` 重新生成并 `--confirm` |
| `TEAM_PLAN_NOT_CONFIRMED` | 未确认即触发分派 | `/team plan --confirm` |
| `TEAM_PLAN_INVALID` | schema 校验失败（附字段级错误） | `/team plan --edit` 修正 |
| `TEAM_ROLE_FAILED` | 角色执行失败（已按 fallback 重试） | 查看汇总中失败清单；可改 plan 重派 |
| `TEAM_BUDGET_EXCEEDED` | Team 任务预算耗尽 | 调大 `lix.team.*` 预算或缩小任务 |
| `TEAM_ENGINE_AUTH_FAILED` | 角色 engine 鉴权失败 | 检查该模型凭据；不自动换未授权模型 |
| `TEAM_STATE_CONFLICT` | 状态机非法迁移请求 | `/team status` 查看当前态后按提示操作 |
| `TEAM_IN_PROGRESS` | 重复开启/重复探测 | 等待当前动作完成 |
| `TEAM_NON_INTERACTIVE` | 非 TTY 调用需交互的子命令 | 改用 `--format json` headless 子命令或进 TUI |

**非 TTY 与 headless 行为（DECISIONS #8）**：
- 非 TTY 环境调用需交互的子命令（`/team models` 带参选择、`/team plan --edit` / `--confirm`）→ 报错输出 `TEAM_NON_INTERACTIVE`，进程**退出码 2**，不猜测默认选项、不静默继续。
- headless 场景：`/team probe --format json`（`/team models` 无参查看、`/team status` 同支持 `--format json`）向 stdout 输出与 §7.2 探测 schema / §8 状态摘要同构的 JSON；退出码 0=成功、2=失败（含 `TEAM_*` 错误码在 JSON `code` 字段）；TUI 交互路径行为不变。
- 该行为为通用产品行为，评测与用户同一包同一默认（反特调红线）。

---

## 9. Lix Link 2.0 兼容方案（B1-B3）

前提：`lix-link/1.0` 协议名、9294/9295 端口、握手 HMAC 串、错误码、防环/跳数、离线队列 TTL **全部冻结** [WC §0-§8]；承载方式已拍板为"1.0 协商扩展"（DECISIONS #4，见 §14.2）。

### 9.1 能力协商扩展字段（全部可选、加法式）

在 `auth.hello` 与 `auth.ok` 的 `payload` 中新增：

```json
"capabilities": {
  "protocol_ext": ["batch.fanout/1", "reconnect.resume/1"],
  "max_fanout": 4,
  "models": [],
  "tool_categories": []
}
```

- 降级规则：未携带 `capabilities` 或交集为空 → 一切按 1.0 现行为（[WC §2-§6]）；`batch.fanout/1` 不支持 → 发起端退化为对 `submit_task` 逐端串行调用后本地汇总；`reconnect.resume/1` 不支持 → 退化为 `status/result` 轮询（[WC §4]）。实现侧须确认 1.0 解析器对未知 payload 键**忽略不报** `INVALID_MESSAGE`（定向核对点，纳入 G1 验证项）。
- B4 设备能力声明复用同一 `capabilities` 字段（P2），不参与 Team Agent 选模（[PRD §3.2]）。

### 9.2 断线续查与 `(task_id, seq)` 去重实现路径

- 落点：`lix_link/compat.py`（新增适配器）调用既有 `LinkNode.get_task_status / list_tasks`（[WC §8] API 不变）与 `store.py` 的 SQLite state + JSONL 事件日志（[WC §5]）。
- 重连流程：连接建立 → 若协商含 `reconnect.resume/1` → 按 `root_task_id` 列出本地 pending 任务 → 逐个 `get_task_status(task_id)` 恢复视图 → 事件经持久化的 `(task_id, seq)` 去重集合重放，未见的 seq 补记，已见的丢弃 → 终态任务（SUCCEEDED/FAILED/TIMEOUT/CANCELLED/REJECTED）**绝不重新执行**。恢复动作目标 ≤5s（目标值，AC-11）。
- `task.result` at-least-once 重投（[WC §4]）以 `result_id` 幂等去重；`idempotency_key` 透传不改。
- 防环/跳数/`allowed_senders` 校验位置与阈值**不放宽**（[WC §3]）。

### 9.3 多端扇出接口

```python
class LinkGateway(Protocol):
    def submit_fanout(self, targets: list[str], prompt: str, files: list[str] | None,
                      timeout_sec: int, metadata: dict | None) -> FanoutReport: ...
    def resume_pending(self, root_task_id: str) -> ResumeReport: ...

@dataclass
class FanoutReport:
    root_task_id: str
    per_target: list[dict]     # {device, task_id, status, summary, output_tail}
    unresolved_conflicts: list[dict]   # 冲突结论并列 + 来源设备标注，禁止静默取其一
```

- 实现在 `lix_link/compat.py`：`batch.fanout` 可用时一次派发多目标（每目标独立 task_id，`root_task_id` 相同、hop_chain 独立起始）；不可用时逐端 `node.submit_task` 并本地汇总，接口对上层不变。
- **执行器隔离**：扇出不复用 `ConcurrentToolRunner` 与 Team Agent 执行器；节点端仍按 [WC §6] 子进程跑 `ai_cli.py`，仅复用 A2 预算语义（timeout_sec 透传）与 C3 检查点语义的配置值（[PRD §3.5]）。

---

## 10. 通用多模态协商方案（A3）

**现状事实**：`config.py:87-93` 中 `LIX_*_INPUT` 仅在 truthy 时置 True、默认 False，形成"评测 env 开启 / 用户 env 开启"的两套路径；`cli_core._current_media_caps`（:1314-1327）用 engine 属性 OR 注册表条目；`multimodal.PROTOCOL_MEDIA`（:46-51）声明各协议支持的媒体类型。

**方案**（已按 DECISIONS #1 拍板：逐模型开关保留，默认值由「关」改「开」+ 自动降级），把解析收敛为单一函数：

```python
def resolve_media_caps(entry: dict, protocol: str,
                       env_override: dict[str, str]) -> ResolvedMediaCaps:
    """三段式优先级：
    1. 用户强制覆盖：LIX_IMAGE_INPUT/AUDIO/VIDEO = 1|true|yes|on -> 强制 True；
       = 0|false|no|off -> 强制 False（含强制关，新增支持；未设置 -> 进入第 2 段）
    2. 模型配置声明（逐模型开关，默认值翻转——DECISIONS #1）：
       新写入的模型条目 image_input 默认 True（audio/video 仍默认 False）；
       旧配置条目字段原样保留不动（向后兼容）；config/env 注入模型同源读取，
       无评测专用分支
    3. 协议自动降级：PROTOCOL_MEDIA[protocol] 不支持的类型恒为 False——
       上游协议不收图时自动退回纯文本元信息，不报错、不中断工具调用
    返回值带每类型来源标注：user_override | declared_default | declared |
    protocol_unsupported | undeclared
    """
```

- **默认「开」是配置写入动作，不是运行时猜测**：翻转发生在新模型条目写入时的默认勾选，运行时仍只读声明字段——禁止按模型名推断、禁止用模型自报文本判能力（"不编造能力"纪律不变，[PRD §4.2 能力行] 同源纪律）。
- **自动降级语义**：沿用 `build_media_part` 现有行为（协议不支持/超限时返回文本元信息与原因，不静默丢弃），仅把触发前提从「声明 False」扩展为「声明 True 但协议不收」；请求体积仍受 `MAX_BYTES` 与协议双重闸门。
- `cli_core._current_media_caps` 改为调 `MediaNegotiator.resolve_media_caps`（consume 现有 entry 与 protocol，逻辑等价迁移）；`multimodal.build_media_part` 的 caps/protocol 判定不动。
- `LIX_*_INPUT` 保留为**强制覆盖项（含强制关）**（[PRD §3.1 A3] / [PRD §5 变化清单]）；env_model_entry 的 truthy 行为不变，仅新增显式关闭值解析。
- 探测联动：D1 探测的 `capabilities.*_input` 直接读同一 `resolve_media_caps` 结果，探测不自造能力值。
- 元信息文本（multimodal.py:283 file_metadata_text）追加一行"能力来源: {来源标注}"，用户可见媒体为何以纯文本回传（协议不收 / 用户强制关 / 未声明）。

---

## 11. 并发事件与可观测（A4）

`orchestration/event_log.py`：会话内存环形缓冲（上限 5000 条，建议值），事件结构 `{ts, kind: tool_start|tool_end|batch_summary|budget_warn|budget_finalized|team_event, payload}`。消费方：C2 面板（剩余预算、并发数、角色状态）、日志埋点（AC-01/AC-02/AC-03 测量口径，§15）。极简模式下 EventLog 照常记录（日志不是面板，不违反白名单纪律），仅不渲染 Team/Link 面板。

---

## 12. 校验边界与运行时防御规则

九边界对照（[runtime-defensive §二]，本项目落点）：

| 边界 | 本项目落点 |
|---|---|
| 用户输入解析 | `/team`、`/link` 命令参数；`--budget-*` |
| 配置文件加载 | `resolve_budget` / `resolve_media_caps` / `lix.team.*`：非法即启动失败并指名字段 |
| 模型返回 JSON | FC `_loads_json`（现 1221）、team_plan schema、探测响应解析 |
| 持久化读取 | team_plan/Link store JSONL：带 version 字段，不符拒绝读取不猜 |
| 队列/消息 | Link `(task_id, seq)` 去重、`result_id` 幂等 |
| Worker 消息 | Runner 的 ToolOutcome 归一化；禁止裸异常穿透 |
| 网络响应 | 探测 HTTP 状态码 + 超时；Link WS 帧校验沿用 [WC] |
| 环境变量 | `LIX_TEAM_ENABLED / LIX_BUDGET_* / LIX_*_INPUT`：存在性、取值枚举 |
| 文件路径 | Link 附件消毒沿用 [WC §3]（拒绝路径穿越） |

同进程内部调用（如 Runner 与 contracts 之间）不加防御性校验（[runtime-defensive §二] 反向纪律）。

---

## 13. 安全与兼容红线检查表

| # | 红线 | 架构落点 | 验证方式 |
|---|---|---|---|
| 1 | 9.x config.json 字段、扁平隐式模型、`LIX_*`/`OPENAI_*` env、`Lix auto` 不变 | §2 不改 `model_registry.py`/`config.py` 主路径 | 全量回归 + `test_model_registry.py` 通过 |
| 2 | 25 插件接口与 `Liugin` 契约不变 | §2 插件零改动；媒体隔离对插件零签名变化（§5.4） | `test_plugins.py` |
| 3 | `safety.py TOOL_POLICY/PLAN_WRITE_RULES` 语义不变 | §5.8 Runner 只消费 tier_of 与 check，不新增策略 | `test_safety_policy.py` + 并发 pre-flight 用例 |
| 4 | 人工闸门不因提速/Team 放行 | §5.3 pre-flight 主线程串行确认；Team 分派携带 tool_tier 走同一 check | 手动闸门用例 + AC-05 |
| 5 | `lix-link/1.0` 全量字段/握手/错误码/端口/防环不变 | §9 仅加法式扩展；兼容性定向核对：1.0 解析器忽略未知 payload 键 | `test_lix_link_client.py` + 1.0/2.0 互通用例 |
| 6 | 极简模式白名单不混入 Team/Link 面板 | C2 面板按 [WC §6] 纪律隐藏 | `test_minimal_mode.py` |
| 7 | TUI 三主题 obsidian/amber/paper 适配 | C2 面板走主题 token，不硬编码色 | `test_tui_features.py` |
| 8 | 745 passed / 30 skipped 不回退 | §2 不改清单 + 受控改造三点（cli_core 主链路、multimodal、config 新增） | G2-G6 每门全量 pytest |
| 9 | 反特调：无评测分支/隐藏开关 | 收尾格式、媒体协商、并发路径对评测与用户同一默认；`ENABLE_TEAM_AGENT` 默认 True 是产品开关非评测开关 | 代码审计：grep 无 `is_eval`/`benchmark` 类分支 |
| 10 | 图标：零 emoji 功能图标（DECISIONS #6：图标议题撤销，不引入图标库） | TUI 沿用 9.6.1 现有几何符号 + 文字体系，不新增图标库、不新增色槽；官网/文档需要矢量图标时按需内联 MIT SVG（单枚拷贝，不做库依赖）；验收线维持"零 emoji 功能图标" | grep 源码无 emoji 码位；TUI 符号体系与 9.6.1 diff 审计 |
| 11 | 禁紫粉渐变、禁占位文案 | 文档与面板 token 约束 | 文案/主题审计 |
| 12 | 密钥零回显 | §7.2 白名单构造 probe 结果；落盘文件排除凭据（§7.5） | `test_team_probe.py` 断言无 api_key 片段 |

---

## 14. §9 技术代劳表逐条确认 + §8 五项架构推荐

### 14.1 技术代劳表（PRD §9 逐条补全）

| 决定 | 架构确认 | 一句话人话 | 改的代价 |
|---|---|---|---|
| 并发执行模型 | 只读组线程池并发（max 4，建议）、写/exec 严格串行（W1 默认）、结果按下标回填；worker 禁写历史 | 查资料的活一起跑，改东西的活排队，说话顺序不乱 | 中：动主链路循环与回填，有 §5.7 四不变量兜底 |
| Team Agent 引擎绑定 | 每角色独立 engine（RoleEnginePool 按 session+model 缓存、凭据按条目隔离、dispose 到达静止）；Coordinator 用 current | 每个专家用自己的账号干自己的活，互不偷看 | 高：engine 生命周期与凭据隔离，后补等于重写 |
| Lix Link 兼容策略 | 1.0 协商扩展（加法字段 + capabilities 协商 + 双向降级），协议名与端口冻结 | 新老设备还能互相通话，新功能双方都懂才用 | 中：新增解析与降级分支；改协议名需双栈（不推荐） |
| 图标库 | 议题撤销（DECISIONS #6）：TUI 沿用 9.6.1 现有几何符号 + 文字体系，不引入图标库；文档按需内联 MIT SVG 单枚拷贝 | 界面视觉与 9.6.1 连续，零 emoji 功能图标 | 零：无代码与资产改动 |

### 14.2 §8 五项开放决策：拍板结果与架构影响（已按 DECISIONS.md 落定，2027-01-02）

| # | 议题 | 拍板结果 | 架构影响 |
|---|---|---|---|
| 1 | 通用多模态默认 | 已拍板（DECISIONS #1）：逐模型开关保留，新模型默认勾「图」+ 协议不收自动降级，旧配置不动，`LIX_*_INPUT` 强制覆盖（含强制关） | 消除双默认；请求体积受 MAX_BYTES 与协议双重闸门；自动退纯文本不报错（§10） |
| 2 | 写工具冲突策略 | 已拍板（DECISIONS #2）：W1 写/执行串行；W2 仅接口预留不启用 | 写组零提速但零回滚风险、实现最薄（§5.6 W1 为默认） |
| 3 | Team 准入 | 已拍板（DECISIONS #3）：**不设模型硬上限**，`max_models` 可配置；护栏不变——每模型自行配置凭据、四级预算照常生效、探测失败隔离不变 | 上限交用户自担成本，由预算与失败隔离护栏防无界开销；`Lix auto` 仍标"能力未声明"、只绑通用角色（§7.4 已同步） |
| 4 | Lix Link 承载 | 已拍板（DECISIONS #4）：1.0 协商扩展（capabilities 加法字段 + 双向降级），不做双协议栈；1.0 解析器对未知 payload 键的忽略行为在 G1 定向验证 | 单协议栈最稳（§9）；G1 增加一项定向验证 |
| 5 | 成本探测来源 | 已拍板（DECISIONS #5）：只展示配置单价，无则标「未配置」，不编造、不外接定价表 | 守住"探测即事实"纪律，成本不作自动淘汰依据 |

五项均已写入 `DECISIONS.md`（2027-01-02），[PRD §5] 变化清单由 PM 同步。

---

## 15. 性能与容量目标可测口径（AC-01–AC-12，全部为目标值、非实测）

| AC | 测量口径（怎么测） | 仪器化落点 | 目标 |
|---|---|---|---|
| AC-01 | 固定双只读调用用例（如两次 code_search）：对比串行与并发 wall-clock；写冲突策略用例核对回填顺序 == 调用下标序；断言主链路不再走串行分支 | EventLog `batch_summary.concurrency_used`；`test_concurrent_runner.py` 计时断言 | 并发 wall ≤ 串行 0.7 倍；顺序一致性 100% |
| AC-02 | 注入慢工具用尽 turn 预算：断言触发后 ≤1 轮内无新工具调用且输出含未完成项；统计超时组"单轮仅 1 工具调用"占比 | EventLog `budget_finalized` 时序 + 收尾文本断言 | ≤1 轮；占比 93.8% → ≤60% |
| AC-03 | 标准任务集（同模型、同一默认包）跑通率与端到端耗时；token 开销对比 9.6.1 同集 | 埋点：G1 基线采集脚本 + EventLog | 通过率 ≥95/100；耗时 ≤300s；成本 ≤1.2 倍 |
| AC-04 | 3 可用模型并发探测：总耗时、单模型超时独立生效；断言输出无 `api_key` 明文/片段 | `test_team_probe.py` + 探测计时 | 总 ≤15s、单 ≤8s；隔离失败；零密钥回显 |
| AC-05 | 健康模型 <2 时状态机不迁移到 ROLE_PLAN；未确认 plan 时派发计数为 0 | `test_team_state.py` 断言 | 拦截 100%、派发 0 |
| AC-06 | plan schema 校验：8 字段齐备；改选模型后旧 plan `stale=True` 且要求重新确认 | `test_team_plan_schema.py` | 校验 100% 命中、失效强制重确认 |
| AC-07 | 一次 Team 会话记录中不同 `model` 标识调用数 ≥2；Team 关闭时 sub_agent 仍共用 current_engine | 调用埋点 model 字段；sub_agent 回归 | ≥2；sub_agent 行为不变 |
| AC-08 | 角色失败注入：fallback 重试 ≤1、Coordinator 接管标注、整体降级输出产物+失败清单 | `test_team_state.py` + 汇总文本断言 | 语义 100% 命中、无静默丢弃 |
| AC-09 | 全量回归 745 passed / 30 skipped + 1.0 帧与错误码、三主题、`/link` 用例 | pytest 全量 + `test_lix_link_client.py` | 基线不回退 |
| AC-10 | Team 默认启用（`/team` 可见）；`/team off` 后行为 diff 9.6.1（评测与用户同包同默认） | 行为快照对比 + 反特调 grep 审计 | 零差异、零特调分支 |
| AC-11 | 断线重连恢复 pending 状态耗时；`(task_id,seq)` 去重后重复执行计数为 0；防环/跳数/白名单用例 | `test_link_gateway.py` + mock 执行器 [WC §6] | 恢复 ≤5s（目标）；重复执行 0；防线不放宽 |
| AC-12 | 新面板三主题渲染快照；极简模式面板隐藏；源码 emoji 码位 grep 为 0；TUI 符号体系与 9.6.1 无新增图标依赖 | `test_tui_features.py` + emoji/符号体系审计 | 三主题通过；隐藏生效；零 emoji；无新图标库 |

**容量上限（建议值，配置可调）**：并发只读 worker ≤4；探测并发 ≤4；Team 角色 ≤ `max_models`（可配置，**无硬上限**——DECISIONS #3）；扇出目标 ≤ `max_fanout`（4）；会话事件缓冲 ≤5000 条；Link 节点 `max_concurrent=2`（[WC §6] 不变）。

---

## 16. 本次明确不做（out-of-scope）

1. 不做 W2 乐观并发的默认启用与文件回滚/冲突自动重放（接口预留；DECISIONS #2 已拍板 W1 串行为默认）。
2. 不做 Team Agent 与 Lix Link 的统一跨端调度（[PRD §2 非目标 3]）。
3. 不做 sub_agent 的 engine_override 集成（P2，§7.7）。
4. 不做 team_plan/Link 会话落盘的默认开启（P2 随 C4）。
5. 不做 provider 定价表接入（§14.2 #5）。
6. 不做进程内卡死插件的强杀（Python 线程模型限制，仅子进程类工具可终止，§5.5 诚实限制）。
7. 不做模型训练/微调/私有权重（[PRD §2 非目标 2]）。
8. 不删除 `cli_tools.process_tool_calls_concurrent`（退役标注即可，保兼容面）。

---

## 17. 端到端验证步骤（收尾即验收）

```bash
cd C:/Users/Administrator/WorkBuddy/2026-12-06-19-39-36/lix-cli-latest
# 1. 回归基线
python -m pytest -q                       # 745 passed / 30 skipped 不回退
# 2. 并发与预算（mock 工具，不烧 token）
python -m pytest tests/test_concurrent_runner.py tests/test_budget_guard.py -q
# 3. Team 链路（mock engine）
python -m pytest tests/test_team_probe.py tests/test_team_state.py \
                 tests/test_team_plan_schema.py tests/test_team_commands.py -q
# 4. 媒体协商
python -m pytest tests/test_media_negotiation.py -q
# 5. Link 互通（executor_mode=mock，全链 A->B 不烧 token [WC §6]）
python -m pytest tests/test_link_gateway.py tests/test_lix_link_client.py -q
# 6. 反特调与 emoji 审计（验收线：零 emoji 功能图标，DECISIONS #6）
grep -rEn "is_eval|benchmark_only|eval_only" lix_core/ plugins/ | wc -l   # 期望 0
grep -rPn "[\x{1F300}-\x{1FAFF}\x{2600}-\x{27BF}]" lix_core/ plugins/ | wc -l   # 期望 0
# 7. 手工冒烟（真实模型）：开 /team -> probe -> 选 2 模型 -> plan --confirm ->
#    派一个双角色小任务 -> 观察汇总含分歧并列与验证方式；/team off 后回归单模型
```

---

## 18. 参考出处（只引结论）

- [PRD §0-§9]：硬红线、能力线优先级、Team Agent 完整定义、AC 与阶段门、开放决策、代劳表。
- [WC §0-§8]：`lix-link/1.0` 冻结契约——端口/握手/任务链路字段/`(task_id,seq)` 去重/状态机/错误码/LinkNode API/子进程执行器。
- [spec-as-contract §2/§3/§4]：自包含规格要素、out-of-scope、端到端验证收尾。
- [runtime-defensive §一/§二/§三]：正交上报、归一化、九边界校验、配置大声失败、清理到达静止。
- [code-organization §1/§4]：依赖只向下、单文件 ≤300 行、入口只装配。
- [ai-agent-patterns §三/§四/§五]：Harness 不碰模型能力、权限感知调用、多模型路由与熔断降级形态。
- 代码定位：`cli_core.py:862-906/1225-1307/1314-1446`、`cli_tools.py:161-240`、`model_conn.py:81-119`、`multimodal.py:62-88/317-333/336-350`、`config.py:55-100`、`model_registry.py:292-334`、`safety.py:43/225/317-359/390-559`、`sub_agent.py:167-218`、`tui.py:4884`、`plugins_config.py`。

---

# 第 5 部分 · 交互设计（UX_FLOW.md）

# Lix CLI 10.0.0 交互设计规划（UX_FLOW.md）

> 交付角色：UI/UX 设计师（颜好看）。本文只定**交互契约与呈现规范**，不含实现代码。
> 输入：`PRD.md`（10.0.0，重点 §3.3、§4、§6）；现有界面事实：`lix_core/tui.py:62–129` 三主题定义、
> `lix_core/minimal_tools.py:44–77` 极简模式契约、`lix_core/cli_core.py:496–995` 持续模式文案、
> `tests/test_lix_link_client.py:1474–1493` `/link` 输出 ≤5 行 ≤480 字符的实测契约、
> `.design/lix_link/WIRE_CONTRACT.md` §6（极简白名单不包含 lix_link）。
> 专家包参考（按 `ROUTER.md` §一「2 设计」阶段行选取，读后只引结论）：
> `50-design-systems/measured-craft.md`（§一三层可判性、§二十二个数、§四之一五镜）、
> `20-quality/accessibility.md`（§一四条底线、§三焦点、§五动效）、
> `30-platforms/cli-tool.md`（§二退出码、§三流分离、§四非交互、§五进度）、
> `templates/design/UE-FLOWS.md`（错误三要素、加载分级、流程通用三条）。

---

## 1. Team Agent 交互主张

**一句话**：9.x 的终端主角是「一个模型在说话」；10.0.0 Team Agent 的主角是**一支由用户审批过的模型编队**——界面从"看模型输出"变成"审计划、看编队、收汇总结论"，用户在终端里做的事从对话升级为**审批与监督**。

**一屏一个主角（硬规则）**：状态机每一步只允许一个信息块作为视觉主角，其余信息一律降级为单行状态条或折叠引用。这是 Operate 类工具的克制要求（`measured-craft.md` §四之一第 3 镜：一个颜色只表示一件事、层级靠字重与字号）：

| 状态 | 唯一主角 | 其余信息的去处 |
|------|---------|---------------|
| PROBING | 探测进度（逐模型逐行实时结算） | 上次探测结果折叠为一行摘要 |
| MODEL_SELECT | 模型勾选表 | 探测错误码收进行内括号，不铺错误面板 |
| ROLE_PLAN | 职能分配表 | 探测表只留"已启用模型"一行回显 |
| ACTIVE | 执行进度（角色状态列） | 对话流保持现有 9.x 版式不动；预算收敛为页脚单行 |
| DEGRADED | 降级说明块（原因+受影响角色+已完成产物） | 正常角色状态折叠成一行 |

**明令禁止**：探测表、预算面板、角色表三者以同权重卡片并排堆放（卡片墙是 `measured-craft.md` §三里弱站统计上最爱的结构之一）。Team 的所有信息块用**缩进 + 色阶 + 前缀标记**区分层级，不引入新的边框盒子——9.x TUI 已有的 `_card` 只允许用于"探测结果回显"和"分配表"两处。

**设计旋钮标定**（写入后续 Spec）：`DESIGN_VARIANCE=4`（Operate，偏移而非对称）、`MOTION_INTENSITY=2`（终端环境只做行内刷新与静态高亮，禁止闪烁类动效）、`VISUAL_DENSITY=7`（紧凑面板，禁止通用卡片容器，靠 divide 缩进分组）。

---

## 2. `/team` 完整交互流

命令族：`/team`（进入）、`/team probe`、`/team probe --refresh`、`/team models`、`/team plan`、`/team plan --edit`、`/team plan --reset`、`/team off`、`/team stop`。状态机 `DISABLED → PROBING → MODEL_SELECT → ROLE_PLAN → ACTIVE`，旁路 `DEGRADED` 与 `DISABLED`（PRD §4.1）。任何一步失败或取消都进入明确状态并输出原因，**不允许静默停留**。

### 2.1 状态流转总表

| 转移 | 触发 | 状态变化 | 主角呈现 |
|------|------|---------|---------|
| 入口 | `/team` 或配置开启 | DISABLED→PROBING | 单行"正在探测已配置模型…" |
| 探测完成且健康 ≥2 | 自动 | PROBING→MODEL_SELECT | 模型勾选表 |
| 探测完成且健康 =1 | 自动 | PROBING→MODEL_SELECT（确认键禁用） | 模型勾选表 + 阻断提示行 |
| 探测完成且健康 =0 | 自动 | PROBING→DISABLED | 错误说明块，维持单模型 |
| 勾选确认 ≥2 | 用户确认 | MODEL_SELECT→ROLE_PLAN | 职能分配表（生成中→生成完） |
| 确认分配表 | 用户显式确认 | ROLE_PLAN→ACTIVE | 执行进度 |
| 单角色失败走完 fallback | 自动 | ACTIVE→ACTIVE（行内标注） | 不切主角 |
| 半数以上角色失败 / Coordinator 失败 / 预算耗尽 | 自动 | ACTIVE→DEGRADED | 降级说明块 |
| `/team off` | 用户 | 任意→DISABLED | 单行确认，回到 9.x 路径 |

### 2.2 PROBING：探测进度（不伪造数据的硬规则）

**终端（CLI）呈现**：
```
[Team] 正在探测 5 个已配置模型（单模型上限 8s，整体上限 15s，均为目标值）…
  deepseek-chat        可用      延迟 412ms
  glm-4.6              探测中…
  kimi-k2              不可用（AUTH_FAILED）
  Lix auto             探测中…
  qwen-max             可用      延迟 388ms
[Team] 已探测 3/5，已耗时 6.1s
```

**TUI 呈现**：同结构，逐行用语义色（可用=SUCCESS、不可用=ERROR、探测中=TEXT_DIM + 无动画静态前缀 `…`），整体耗时行用 TEXT_MUTED。

**不伪造数据的三条铁律**：
1. **只显示真实结算**：`已探测 3/5` 只随真实回调递增；禁止按预估时间画假进度条或百分比——没有真实进度数据时，进度条就是谎言（`measured-craft.md` §一：dom/manual 层没有实测就不许下结论，此处同理）。
2. **只显示真实测量值**：延迟只来自真实探测请求的端到端耗时；超时的行**不显示延迟数字**，只标 `超时`。禁止出现"预计 3 秒""约 50%"类推算。
3. **失败隔离**：任一模型超时（8s）或异常不得中断其余模型（PRD §4.2），行间互不影响；超时按健康维度失败处理，**不因慢而自动淘汰**。

**等待态文案**：`[Team] 正在探测…（已耗时 {真实耗时}s）`，每秒仅刷新数字，不闪屏。
**失败态分支**：
- 密钥失败（HTTP 401/403 或 AUTH_FAILED）：仅展示错误码 `不可用（AUTH_FAILED）`，**不回显 api_key 或其片段**（PRD §4.2、AC-04），行尾提示 `请检查该模型的凭据配置；其余模型不受影响。`
- 全部不可用：`[Team] 全部模型不可用，保持单模型模式。各模型错误码：…。可运行 /team probe --refresh 重探。`
- 健康模型 =1：展示探测结果供诊断，但勾选确认被禁用，提示 `需至少 2 个可用模型才能组建编队，当前保持单模型模式（可用：{模型名}）。`（PRD §4.3、AC-05）
**取消态**：Ctrl-C / Esc → `[Team] 已取消探测，保持单模型模式；已结算的结果保留在本次会话，可用 /team 重新进入。`
**非 TTY**：不进入交互态，输出一行错误并以退出码 2 结束（`cli-tool.md` §四：非 TTY 绝不交互；§二：用法错误返回 2）。

### 2.3 MODEL_SELECT：模型选择

见 §3.1 表格信息架构。**用户操作路径**：TUI 用方向键移动、Space 勾选/取消、Enter 确认；CLI 用 `/team models --enable a,b` 或交互式编号勾选。确认后写入会话状态，不修改 `model_registry` 的 `current`，Coordinator 仍是主模型（PRD §4.3）。

- **等待态**：无（用户主导，无 spinner）。
- **失败态**：确认时勾选数 <2 → 行内提示 `至少勾选 2 个可用模型；已勾选 {n} 个。`，不弹窗、不清空已勾选项（`UE-FLOWS.md` 错误三要素：保留已做的功）。
- **取消态**：Esc → 回 PROBING 结果视图，已勾选项保留。

### 2.4 ROLE_PLAN：职能分配表

见 §3.2。生成中显示 `[Coordinator] 正在根据探测结果生成职能分配表…`（真实等待，无假进度）；生成完展示全表，**底部固定一行闸门条**：`未确认前不会派发任何子任务（未确认零派发）。`

- **用户操作**：确认（显式动作，Enter 不默认确认）；`/team plan --edit` 改写；Esc/`--reset` 撤回。
- **失败态**：Coordinator 生成失败 → `[Team] 分配表生成失败（{错误码}）。可重试；或 /team off 退出。` 已有探测结果保留。
- **改选模型失效**（PRD §4.3、AC-06）：在 `/team models` 确认后立即输出 `启用模型已变更，原职能分配表已失效，需重新生成并确认。`；TUI 中旧表**从视图移除**（不是灰显），杜绝"看着还在、实际已废"的错觉。此为显式默认纪律：不允许隐式沿用旧表。
- **特例**：仅启用 1 个模型时，分配表退化为现有 `sub_agent` 单模型多专家语义，且表头标注 `单模型模式（沿用 sub_agent，非多模型协作）`，不伪装（PRD §4.4）。

### 2.5 ACTIVE：执行与汇总

- 每个子任务按 `team_plan` 分派，无依赖并行、有依赖按 DAG 顺序（PRD §4.5）；成员模型不直接写主会话历史，主对话流仍只显示 Coordinator 输出——**这是 9.x 用户已有的阅读习惯，Team 模式不改变它**。
- 角色状态变化以单行事件流方式追加：`[Team] 角色审阅（glm-4.6）开始 · 依赖：实现（deepseek-chat）`；完成后 `[Team] 角色审阅（glm-4.6）完成，产物：{路径或结论摘要}`。
- **冲突与汇总**（PRD §4.5）：冲突项并列展示并标注分歧模型，例：
  `结论分歧（实现 vs 审阅）：实现认为 A 方案可行（deepseek-chat），审阅认为存在超时风险（glm-4.6）。两份结论已并列保存，需你裁决。`
  最终输出列明"各角色结论 + 未覆盖项 + 验证方式"，**禁止出现"已全部验证"**。
- **失败态**：单角色失败→按 fallback 重试至多 1 次，行内标注 `重试中（fallback → {模型}，第 1/1 次）`；仍失败→`由 Coordinator 接管，汇总将标注"原模型未完成"`。半数以上角色失败→进入 DEGRADED（PRD §4.7）。
- **循环边界**：同一子任务最多 3 轮修订、连续 2 轮无进展停止并升级用户，升级文案：`[Team] 角色测试连续 2 轮无进展，已停止修订。已完成：…。未决：…。请给方向或 /team stop。`

### 2.6 DEGRADED 与退出

DEGRADED 是**块级说明**，唯一主角，固定四段（PRD §4.7 第 4 条）：
```
[Team] 已降级为单模型会话
  原因：3/4 角色失败（超过半数）
  受影响角色：测试（glm-4.6，AUTH_FAILED）、审阅（kimi-k2，超时）、文档（qwen-max，重试后仍失败）
  已完成产物：实现（deepseek-chat）→ src/foo.py、bar_test.py
  后续：停止新分派；可 /team probe --refresh 重探后重新组建，或继续单模型会话
```
`/team stop`：停止新分派，输出同构四段（已完成 + 未完成清单），进入 DEGRADED。`/team off`：`[Team] 已关闭，会话回到单模型执行路径；本次 team_plan 已清除。`

---

## 3. 两张表的信息架构

### 3.1 模型选择表（MODEL_SELECT）

**TUI 宽输出列序**（从左到右，勾选最左=主操作，名称是身份锚点，其余按"先准入后参考"排序）：

```
[ ] 模型名            来源    健康      能力标签            探测延迟   成本档位
[x] deepseek-chat    config  可用      ctx128k · tools     412ms     0.001/k tok
[ ] glm-4.6          env     可用      ctx128k · tools     388ms     未配置
[ ] kimi-k2          config  不可用    unknown             —         未配置
```

| 列 | 必填 | 未知/缺失的表达 | 禁止 |
|----|------|----------------|------|
| 勾选框 | 是 | — | — |
| 模型名 | 是 | — | — |
| 来源 | 是 | `config` / `env` / `内置`（PRD §4.3） | — |
| 健康 | 是 | 超时→`超时`；失败→`不可用（错误码）` | 展示错误详情/密钥片段 |
| 能力标签 | 是 | 配置未声明→`unknown（按通用处理）`（PRD §4.2） | 凭模型名称猜专长；模型自报能力 |
| 探测延迟 | 是 | 超时/未测→`—`（空，不是 0） | 编造数字；用估算值 |
| 成本档位 | 是 | 配置无单价→`未配置`（PRD §4.2） | 估算、编造价格 |

`unknown` 的统一视觉规范：字面 `unknown` 或 `未配置`，用 TEXT_MUTED 色，**不用 `$faint`**（tui.py:64 已定 $faint 禁止用于任何文字）。空值一律 `—`，不用空串。

**CLI 窄输出**：沿用 `/link` 已验证的契约（≤5 行 ≤480 字符，tests/test_lix_link_client.py:1493），每模型一行：
```
[Team] 可用模型 2/5（已勾选 0）
 [ ] deepseek-chat  config  可用  412ms  未配置
 [ ] glm-4.6        env     可用  388ms  0.001/k
 [ ] kimi-k2        config  不可用(AUTH_FAILED)
```
超限时优先保留：勾选框、模型名、健康；延迟与来源其次；能力标签在窄输出直接省略。全字段走 `--format json`（管道可消费，`cli-tool.md` §三）。

**勾选/改选/确认路径**：
1. 勾选（Space / 编号指令）→ 行内即时反馈 `[x]`，不改任何配置文件；
2. 确认（显式 `确认` 动作）→ 写入会话 `enabled_models`，输出 `[Team] 已启用 2 个模型：deepseek-chat、glm-4.6（未改变主模型）`；
3. 改选 `/team models` 随时可进，旧勾选回显；确认后触发 §2.4 的旧表失效提示；
4. 撤销：MODEL_SELECT 内 Esc 恢复原勾选；已确认后在 ROLE_PLAN 内 `--reset` 回退（未派发前无成本）。

### 3.2 职能分配表（ROLE_PLAN）

**TUI 列序**（PRD §4.4 八字段全必填；排序逻辑：是什么→派给谁→何时跑→交什么→能碰什么→花多少→坏了怎么办）：

```
角色      职责                     绑定模型        输入依赖    输出        工具权限  预算          fallback
实现      按规格完成核心模块        deepseek-chat  —          代码diff    读写      3轮 / 300s   glm-4.6
审阅      对照规格审查实现          glm-4.6        实现       审查意见    只读      2轮 / 120s   Coordinator
测试      生成并运行测试            qwen-max       实现       测试结果    读写      2轮 / 180s   Coordinator
```

- `unknown` 规则同 §3.1：能力为 `unknown` 的模型只可被分配 `通用` 角色或由用户手工指定，表中如实写 `unknown`。
- **改写路径**：`/team plan --edit` 进入改写；TUI 提供行指令：`e {行}` 改职责、`m {行} {模型}` 换绑、`b {行} {预算}` 调预算、`d {行}` 删角色、`a` 增角色。每次改动行内即时回显新值，未确认前不落任何会话状态。
- **确认闸门**：底部闸门条常驻 `未确认前不会派发任何子任务（未确认零派发）`；确认动作输出 `[Team] 职能分配表已确认（{n} 个角色），开始按依赖分派。` AC-05/AC-06 的验收点即绑定在这条文案与状态上。
- **改选失效**：见 §2.4。失效提示必须带后果：`原分配表未派发过，无已完成产物受影响。`（若已派发则根本不会走到改选路径——ACTIVE 中改选被拦截：`执行中不可改选模型，请先 /team stop。`）
- **冲突项标注**：Coordinator 汇总时分歧并列（§2.5 文案），分配表本身不承载冲突信息，避免两张表互相污染主角。

---

## 4. 预算与并发进度面板

### 4.1 呈现层级（一眼顺序）

ACTIVE 状态下预算与并发**不占主角位**，收敛为**固定单行页脚状态条**（TUI）或按需单行输出（CLI）：

```
[Team] 预算 剩 12m30s / 30m · 并发 3（只读2 写1）· 角色：实现● 审阅◐ 等待 等待 测试○
```

| 层级 | 内容 | 呈现 | 色槽 |
|------|------|------|------|
| 1 | 剩余预算（会话/任务级，真实倒计时） | 页脚常驻 | 预算充足 TEXT_DIM；<20% WARNING；耗尽 ERROR |
| 2 | 并发工具数：当前/上限（只读、写分组） | 页脚常驻 | TEXT_DIM |
| 3 | 各角色状态 | 行事件流 + 页脚紧凑符号 | 运行中 ACCENT、等待依赖 TEXT_MUTED、完成 SUCCESS、重试 WARNING、失败/接管 ERROR |
| 4 | 降级原因 | 仅 DEGRADED 块级出现 | ERROR 标题 + TEXT 正文 |

角色状态符号（与 9.x 既有几何符号一致，非 emoji）：`●` 运行中、`◐` 等待依赖、`○` 未开始、`✓` 完成、`↻` 重试中、`✗` 失败。

### 4.2 不与现有对话流/持续模式打架的规则

1. **一个数值只有一个真源**：持续模式预算（`/persistent` / `/goal`，cli_core.py:496–688 已有 `[持续模式]` 前缀文案体系）是会话级时间预算的唯一显示处；Team 页脚**不重复渲染同一数值**，只显示 Team 自己派生的"本轮角色预算"与并发度。两套预算同时存在时，页脚显示 `[持续模式] 剩 25m · [Team] 角色预算 剩 8m`，各归各前缀。
2. **前缀命名空间隔离**：`[持续模式]`、`[Team]`、`[Link]` 三前缀互不复用；告警按发生时间合并输出，同一轮内同源告警去重，绝不双弹。
3. **收尾结论唯一**：预算耗尽由 A2 收尾守卫统一输出"收尾结论 + 未完成项清单"（PRD A2、AC-02），Team 侧只把状态置 DEGRADED 并引用该清单，不另产第二份收尾报告。
4. **主角让位**：告警触发时（<20% 或耗尽）才允许把预算从页脚抬升为块级提示；抬升一次只保留至用户下一条输入，随后回落页脚。避免常驻大面板挤占对话流（对齐 §1 一屏一主角）。

### 4.3 三主题的对比度与明度层级（目标值，非实测）

**硬目标**（实现前逐主题实算，未达标调深/调亮一档，不得用装饰色顶替；`accessibility.md` §一、`measured-craft.md` §四之一第 1 镜）：

| 组合 | 目标 |
|------|------|
| 正文/主信息 on bg 与 bg-light | ≥ 4.5:1 |
| 次要信息（来源列、角色状态、页脚） | ≥ 4.5:1 |
| ≥18px 粗体或 ≥24px 大字（表头） | ≥ 3:1 |
| `$faint` | 仅 `│ ─ ░ ○` 装饰与进度条底槽，禁止承载任何文字（tui.py:64 既定纪律） |

**基于 tui.py:69–113 色值的标准 WCAG 公式核算值**（注意：这是按 hex 计算的结果，不是终端渲染实测；终测须在真实终端下复核）：

| 主题 | text | text-dim | text-muted | success | warning | error |
|------|------|----------|------------|---------|---------|-------|
| obsidian（vs bg） | 13.45 | 8.27 | 4.70 | 11.51 | 12.01 | 7.25 |
| amber（vs bg） | 14.39 | 9.59 | 5.90 | 12.07 | 12.93 | 5.49 |
| paper（vs bg） | 12.50 | 7.71 | 4.76 | 6.21 | 5.96 | 5.63 |

结论：三主题的 text / text-dim / text-muted / 语义色对 bg 全部 ≥4.5:1，可直接复用现有 28 语义色槽承载 Team 面板文字，**不需要新增色槽**。paper 的 SUCCESS `#166534` / WARNING `#854d0e` 已是无障碍修正值（tui.py:65）。风险点两条：① text-muted 4.70–5.90 贴近下限，若终端真机 gamma 偏差导致 <4.5，优先调亮 text-muted 而不是换用 faint；② obsidian/amber 的语义色在 `bg-light`（面板底）上需同表复核（bg-light 与 bg 差距小，通常略降 0.2–0.5）。

**明度层级**：面板表面用 `bg-light`，结构线用 `$border-strong`，焦点用 `$border-focus`；paper（浅色）靠 border/border-strong 明度差分层，**不用阴影**——终端没有真阴影，伪阴影只能靠堆框，而堆框正是卡片墙的起点。

---

## 5. 极简模式与三主题适配纪律

### 5.1 极简模式纪律

- **极简模式不加载 Team/Link 面板**：`WIRE_CONTRACT.md` §6 已定极简白名单不包含 `lix_link`；Team 沿用同一纪律——`LIX_MINIMAL=1` / `--profile minimal` 下，`/team` 命令族返回单行拒绝，复用 minimal_tools.py:72–77 的既有拒绝文案句式：`极简模式（minimal mode）下不可用 /team 命令族。极简模式只提供 {pwsh|bash} 与 str_replace_editor 两个工具。请去掉 --minimal 后重试。`
- **混入禁令的具体规则**：极简模式下 TUI 状态栏不出现 `[Team]` 前缀、预算页脚不出现角色状态符号、`/help` 不列 `/team` 命令（`/help` 覆盖新命令是 PRD C4，但极简 `--help` 保持 9.x 极简输出）。
- **白名单本身不扩**：Team Agent 的探测、分派、汇总均为模型可见工具以外的编排层能力，不给极简模式新增任何模型工具；Team 接管 `safety.py` 闸门不变（PRD §4.6）。

### 5.2 三主题关键色槽用法

| 用途 | 色槽 | 备注 |
|------|------|------|
| 探测/角色"运行中" | ACCENT | 每屏可见 ACCENT ≤2 处（主角块 + 页脚），多则失效 |
| 成功/完成 | SUCCESS | 三主题已达标（§4.3 表） |
| 等待/预算告警 | WARNING | paper 用修正值 `#854d0e` |
| 失败/降级/超时 | ERROR | 错误码用正文色，错误标用 ERROR |
| 表头/标签 | LABEL 或 TEXT_DIM | 不新造"小标签色" |
| 未知/占位值 | TEXT_MUTED | 严禁 FAINT |
| 结构线/表框 | BORDER / BORDER_STRONG | 禁止新增描边盒 |

### 5.3 功能标识方案（按 DECISIONS.md #6 拍板）

**结论：议题撤销，不引入图标库。** 原 Remix Icon 选型与 8 枚图标清单作废（决策台账 `DECISIONS.md` #6）：

- **TUI / CLI**：沿用 9.6.1 现有**几何符号 + 文字**体系（`● ◐ ○ ✓ ↻ ✗ ▸ ×` 等）与既有 28 语义色名，**不新增图标库、不新增色槽、不做 SVG 渲染路径**。Team 面板的每个功能标识 = 几何符号（形状互异、色盲可辨）+ 文字前缀（`[Team]`、`[失败]`、`[等待]`），双通道表达，不依赖颜色或图形单通道。
- **官网 / 文档**：需要矢量图标时按需**内联 MIT 许可 SVG 单枚拷贝**（逐枚拷贝进用到的页面），不做库依赖、不建 IconRegistry。
- **验收线维持**：零 emoji 功能图标——正则 `[\x{1F300}-\x{1F9FF}\x{2600}-\x{26FF}\x{2700}-\x{27BF}]` 对全部产出零命中；emoji 仅允许出现在用户生成内容中。

**Team 语义 → 既有几何符号对照**（全部复用 9.6.1 已在用的符号，不新造字形）：

| 语义 | 几何符号 | 文字前缀 | 用在哪 |
|------|---------|---------|--------|
| probe 探测 | `◇` | `[Team]` | 探测进度/重探 |
| models 选择 | `☑`/`[ ]`/`[x]` | `[Team]` | 模型选择表勾选 |
| plan 分配表 | `≡` | `[Coordinator]` | 职能分配表 |
| active 运行中 | `●`/`▶` | `[Team]` | 执行进度 |
| degraded 降级 | `!` | `[Team] 已降级…` | 降级块标题 |
| budget 预算 | `◷` | `[Team]` | 预算页脚 |
| concurrency 并发 | `⋮⋮` | `[Team]` | 并发数 |
| off 关闭/取消 | `×` | `[Team]` | 关闭/取消 |

### 5.4 全局禁令复述（对账用）

无紫→粉渐变（三主题 accent 均非紫粉系，Team 不引入新色）；无 emoji 功能图标（见 5.3 清单）；无 "Welcome to" / "Lorem ipsum" / "已全部验证" 类文案（见 §6）；全部颜色走既有 28 语义槽，不新增硬编码色。

---

## 6. 文案规范与真实示例

### 6.1 文案三条底线（`UE-FLOWS.md` 流程通用三条 + `measured-craft.md` §四之一第 5 镜）

1. 每个状态文案 = **发生了什么 + 下一步做什么**，不道歉、不摆术语（不说"403"、"状态机异常"）。
2. 动作名全流程一致：点"确认分配表"→ 结果是"分配表已确认"。
3. **禁止过度承诺**：不出现"已全部验证""完全可用""零风险"；验证表述固定为"各角色结论 + 未覆盖项 + 验证方式"（PRD §4.5）。

### 6.2 关键状态真实文案（可直接进实现）

| 状态 | 文案 |
|------|------|
| 探测中 | `[Team] 正在探测 {n} 个已配置模型…（已耗时 {t}s）` |
| 探测完成 | `[Team] 探测完成：可用 {k}/{n}，不可用 {m}。请选择要启用的模型（至少 2 个）。` |
| 鉴权失败 | `{模型} 不可用（AUTH_FAILED）。请检查该模型的凭据配置；其余模型不受影响。` |
| 健康不足 | `需至少 2 个可用模型才能组建编队，当前保持单模型模式（可用：{模型名}）。可运行 /team probe --refresh 重探。` |
| 全不可用 | `[Team] 全部模型不可用，保持单模型模式。各模型错误码：{列表}。` |
| 勾选确认 | `[Team] 已启用 {n} 个模型：{列表}（未改变主模型）。` |
| 改选失效 | `启用模型已变更，原职能分配表已失效，需重新生成并确认。（原表未派发过，无已完成产物受影响）` |
| 分配表生成中 | `[Coordinator] 正在根据探测结果生成职能分配表…` |
| 闸门条 | `未确认前不会派发任何子任务（未确认零派发）。` |
| 确认生效 | `[Team] 职能分配表已确认（{n} 个角色），开始按依赖分派。` |
| 单角色重试 | `{角色} 失败（{错误码}），重试中（fallback → {模型}，第 1/1 次）。` |
| 接管 | `{角色} 重试后仍失败，由 Coordinator 接管该子任务；汇总会标注"原模型未完成"。` |
| 无进展升级 | `[Team] {角色} 连续 2 轮无进展，已停止修订。已完成：…。未决：…。请给方向或 /team stop。` |
| 降级 | 见 §2.6 四段模板 |
| 冲突 | `结论分歧（{角色A} vs {角色B}）：{A 结论}（{模型A}），{B 结论}（{模型B}）。两份结论已并列，需你裁决。` |
| 预算告警 | `[Team] 任务预算剩余不足 20%（剩 {t}）。触发后将停止新工具调用并输出收尾结论与未完成项。` |
| 取消 | `[Team] 已取消探测，保持单模型模式；已结算结果保留，可用 /team 重新进入。` |

### 6.3 字数上限与截断策略

| 通道 | 上限 | 截断策略 |
|------|------|---------|
| CLI 命令回显（/team 及子命令） | ≤5 行 且 ≤480 字符（对齐 `/link` 已验证契约，tests/test_lix_link_client.py:1493） | 逐模型一行；超限先砍能力标签，再砍来源列；永不砍勾选框/模型名/健康 |
| TUI 表格 | 行数不限（滚动区），单行 ≤ 终端宽 | 能力标签超宽折叠为 `ctx128k · +2`；职责列 ≤ 20 个汉字，溢出以 `…` 结尾，全文进 `/team plan` 详情 |
| 行事件流 | 单条 ≤ 2 行 | 产物路径过长时显示文件名，完整路径进产物引用 |
| 降级块 | ≤ 8 行 | 受影响角色 >4 个时合并计数展示 `+{n} 个角色失败` |

**截断铁律**：任何截断不得截掉"错误码"与"未完成项"——这两项是用户决策依据；数字与模型名永不截断。

---

## 7. 可访问性与键盘路径

### 7.1 键盘走完全程（`accessibility.md` §一第 1 条）

| 状态 | 键盘路径 |
|------|---------|
| PROBING | Ctrl-C 取消；等待无需按键 |
| MODEL_SELECT | ↑/↓ 移动 · Space 勾选 · Enter 确认 · Esc 撤销勾选 |
| ROLE_PLAN（改写） | `/team plan --edit` 后：↑/↓ 选行 · e/m/b/d/a 行指令 · Enter 确认整表 · Esc 退出改写（改动回滚） |
| ROLE_PLAN（确认） | 显式确认键（非 Enter 默认）；Ctrl-C 取消 |
| ACTIVE | 无需按键；`/team stop` 随时可用 |
| DEGRADED | 任意键回到对话流；提示行常驻下一步命令 |

TUI 内 Tab 焦点顺序 = 视觉阅读顺序：勾选表自上而下、分配表行序即 Tab 序（`accessibility.md` §三：焦点顺序符合视觉顺序）。弹层式确认（若有）关闭后焦点回到触发行。

### 7.2 焦点态与颜色之外的高亮

- 焦点行：`$border-focus` 色左边符 `▸` + 反色底（三主题均有 border-focus 槽，tui.py:71/86/101）——**焦点靠符号+底色双通道**，不单靠颜色（`accessibility.md` §一第 4 条）。
- 勾选态：`[x]` 字符本身即语义，不依赖颜色；读屏/纯文本下同样成立。
- 状态符号（§4.1 的 ●◐○✓↻✗）形状互异，色盲用户靠形状即可分辨（终端色盲友好要求：**任何两个相邻状态不得仅色相不同**；SUCCESS/WARNING/ERROR 三色同时辅以 ✓/↻/✗ 形状差）。
- 错误与必填的第二信号：错误码文字本身 + `✗` 符号；`unknown`/`未配置` 用文字而非仅灰度。

### 7.3 动效降级

终端环境的"动效"= 行内刷新与闪烁类元素。规范：探测中行**只刷新文字**（`探测中…` 帧率 ≤1Hz），禁用 spinner 动画与呼吸闪烁；预算倒计时 1Hz 刷新；`NO_COLOR` 下全部语义色退化为纯文本前缀（`[失败]` `[等待]`），层级靠前缀词保住（`cli-tool.md` §五：颜色默认开、`NO_COLOR` 关）。

---

## 8. 两处「因本需求而定」的设计决定

以下两处**不是默认模板**，是针对"多模型多专家协作"专门定的，前端/QA 不得按通用后台模式理解：

**决定一：两阶段确认的「双主角换幕」——MODEL_SELECT 与 ROLE_PLAN 各自独占一屏，且换幕时旧表整体移除而非灰显。**
通用多选→确认流程（如设置页勾选保存）允许旧值灰显回显；这里不行。理由：职能分配表绑定的是"哪些模型花哪些钱、拿哪些权限"，模型集合一变，旧表的每一行（绑定模型、fallback 链、预算归属）全部失去事实基础，灰显旧表会诱导用户"在废表上点确认"。PRD §4.3/harness-architecture §六的显式默认纪律要求改选后必须重新生成并重新确认，所以交互上选择"移除+重生成+再确认"的换幕式，而不是常见的"编辑旧值"式。代价是多一步等待（重新生成约一轮 Coordinator 调用），换来的是旧表永不带病上岗。

**决定二：预算信息采用「页脚单行 + 告警抬升」的双态呈现，而不是常驻预算面板。**
通用后台的惯例是常驻预算/用量卡片。这里不行，有两个本需求特有的原因：其一，Team 的对话流是 9.x 既有阅读动线，Team Agent 的价值主张是"更快的同一套体验"，常驻面板会改变会话的空间感受、违背 §6 兼容底线的精神；其二，持续模式（`/persistent`）已有一套 `[持续模式]` 预算文案体系，若 Team 再立常驻面板，同一会话会出现两套预算真源——这是本需求（并行 + 预算护栏）才特有的冲突，单模型界面不存在。所以定为：页脚单行承载常态（层级 4 的最低权重），只在 <20% 与耗尽两个事件点抬升为块级，抬升随用户下一条输入回落。并发度与角色状态同样压缩进该单行，探测表/分配表/预算条三者在任何状态下都不并列为同权重块。

---

## 附：对账表（PRD ↔ 本文）

| PRD 条款 | 本文落点 |
|---------|---------|
| §4.1 状态机 | §2.1 总表 |
| §4.2 探测四维/失败隔离/无密钥回显 | §2.2 三条铁律 + 失败分支 |
| §4.3 ≥2 准入/改选失效 | §2.3、§3.1 路径、§2.4 失效提示 |
| §4.4 八字段表/人工确认/特例单模型 | §3.2 |
| §4.5 分派/冲突并列/禁止"已全部验证" | §2.5、§6.2 |
| §4.7 三级降级 | §2.6 四段模板、§2.5 行内重试 |
| AC-04/05/06/08/12 | §2.2、§2.4 闸门条、§3.2、§5.4 |
| AC-12 极简不混入 | §5.1 |

---

# 第 6 部分 · 验收计划（QA）（QA_PLAN.md）

# Lix CLI 10.0.0 验收规划（QA_PLAN）

> **文档状态**：规划稿。**本轮未执行任何测试、门禁、评测或跑分，未修改任何实现代码**；下列全部用例状态均为「待执行」。详见 §7。
>
> **权威输入**：`.design/lix_cli_10/PRD.md`（241 行；AC-01–AC-12、G1–G6 阶段门、§5 兼容清单、§8 开放问题为验收权威）；`.design/lix_link/WIRE_CONTRACT.md`（`lix-link/1.0` 权威）。
>
> **代码基事实（直接采信）**：`lix-cli-latest` @ v9.6.1 `c5f0b6c`，133 个 py、25 个插件、37 个测试文件，基线全量 **745 passed / 30 skipped**；`lix_core/cli_core.py:1253` 串行 `for tc in tool_calls:`；`lix_core/cli_tools.py:162` `process_tool_calls_concurrent` 主链路 0 调用；`plugins/sub_agent.py:173` 单 `self.cli.current_engine`；`lix_core/config.py:88` `LIX_*_INPUT` 双默认；`lix_core/model_registry.py:292` `list_models()`。
>
> **架构契约**：`SPEC.md` 已落盘（742 行）。原「按 SPEC 对应契约验证」占位已全部回填为具体节号引用（SPEC §5.3/§5.6/§5.8、§7.1/§7.4/§7.5/§7.6/§7.7、§8、§10、§11、§13 等），验证方式与判据强度不变；SPEC 与 PRD 冲突以 PRD 为验收权威（已知冲突清单见 §7 第 4 条）。
>
> **专家包参考出处**（只引结论，不复述原文）：`references/ROUTER.md` §一「4 验收」行、§二「不知道测试该写什么」行、§四纪律 1–3；`00-harness/review-substitution.md` §三/§四/§五/§六；`10-standards/test-discipline.md` §2/§3/§4/§5/§7/§9；`10-standards/test-integrity-anti-gaming.md` §1/§2/§3/§4。

---

## 1. 五镜验收框架

按 `ROUTER.md` §一「4 验收」行以五镜覆盖；`review-substitution.md` §三/§四给出证据分层与覆盖判定。本版本将五镜落到**五个检验维度**，各维失效原理互不重叠，任何一维不得以另一维代替。

| 镜 | 检验维度 | 本版本验收重点 | 证据来源（映射 `review-substitution.md` §三） | 不通过判定 |
|:--:|----------|----------------|---------------------------------------------|------------|
| 1 | **功能正确性** | A1 同轮只读并发与结果顺序回填；A2 四级预算与收尾；C1 `/team` 命令族 + D1–D4 探测/选模/分配/分派汇总；B2/B3 断线续查与扇出汇总；AC-03 同模型标准任务集 | 行为测试（单元/集成/端到端）+ 机械门禁（静态审计） | 任何 AC 的可观测输出与 PRD/SPEC 契约不符；`tool_call_id` 与历史切片错配；Coordinator 汇总静默取其一或出现「已全部验证」表述；主指标低于 9.6.1 实测 78/100（视为回归，P0） |
| 2 | **状态覆盖** | Team Agent 状态机全部合法/非法迁移（见 §3）；探测 4 维 unknown/超时/鉴权失败/全不可用；team_plan 确认/改写/改选失效；三级降级；Lix Link 断线重连 | 行为测试（状态迁移表驱动 + 故障注入）+ 对抗审查 | 非法迁移被允许；失败路径静默停留无原因输出；未确认即派发；降级未写明原因/受影响角色/已完成产物；已终态任务重连后重复执行 |
| 3 | **边界与异常** | 空/0/负数/超长/超限/非法类型/并发七类边界（`test-discipline.md` §9.2）；同轮读写冲突、媒体采集并发串台、预算触发后零新调用；健康模型 <2、探测超时、附件 16MB/48MB、max_hops/环/白名单；反作弊与反特调静态审计 | 对抗审查 + 行为测试 + 完整性差异（`test-integrity-anti-gaming.md` §3） | 任一 0 容忍项命中；隐藏开关/评测专用分支；测试被删/弱化/skip/改期望凑绿；eval-only 提示词或参数分支；留出集暴露特判 |
| 4 | **性能与资源** | AC-01 wall-clock ≤0.7× 串行；AC-04 单模型 ≤8s/总体 ≤15s；AC-02 ≤1 轮收尾、单轮仅 1 工具占比 ≤60%；AC-03 ≤300s、成本 ≤1.2×；AC-11 ≤5s 恢复；并发度/取消/失败事件埋点 | 端到端计时埋点 + 日志/事件 JSON + 对抗审查 | 目标值未达标且未给可复现诊断（瓶颈定位、样本量、P95）；成本无上界或预算护栏未生效；单模型探测超时拖垮其余模型 |
| 5 | **安全与合规** | 人工闸门不因提速/Team Agent 自动放行（PRD §0）；api_key/密钥不进入探测输出、TUI、日志、事件、错误码；按角色独立 engine 凭据隔离；`lix-link/1.0` Challenge-Response、防重放、防环、跳数、allowed_senders、文件名消毒与 sha256；零 emoji 功能图标、无紫粉渐变、无占位文案、三主题与极简白名单 | 静态审计 + 对抗审查（手工越权/注入一条）+ 视觉验收（TUI 渲染/截图） | 任一密钥片段外泄；高爆炸半径操作无确认；白名单/防环被放宽；emoji 作为功能图标（P0）；评测与用户安装包 SHA 不一致（P0） |

**覆盖判定纪律**（`review-substitution.md` §四/§六）：
- 按风险域 × 四类证据（门禁/测试/对抗审查/用户业务确认）在 `qa_evidence/coverage/` 留证；**P0 风险域（认证与凭据、预算与人工闸门、任务数据与 9.x 兼容、`lix-link/1.0` 对外契约）覆盖 <50% → 拒绝验收**。
- 证据文件中出现「待补/TODO」不算证据；模板不算证据。
- 覆盖率 100% 不等于代码无误：业务规则对错由主理人/用户确认；交付说明必须写「验证了什么/没验证什么」，禁止「已全部验证」表述（对应 PRD §4.5 汇总契约）。
- 残余风险（`review-substitution.md` §五）：跨模块状态竞态、条件化提权、业务规则理解偏差——由改动影响分析 + 用户可观察动作确认兜底。

---

## 2. AC-01–AC-12 逐条测试映射

**判据标签约定**（全文统一）：
- **【硬门槛·0 容忍】**：PRD §0 硬红线、§5 兼容底线、人工闸门、契约一致性、安全与测试完整性；命中即 P0，不得交付，无豁免。
- **【目标值·非实测】**：PRD §6 明确标注的目标数值或性能期望；允许阶段性不达标，但必须按 §6 给出书面诊断并经主理人确认，不得改写期望值凑绿。
- **【按 SPEC §x 对应契约验证】**：标注处已回填 SPEC 具体节号（§5.3/§5.6/§5.8、§7.1/§7.4/§7.5/§7.6/§7.7、§8、§10、§11、§13）；实现须按该节契约验证，判据强度不变。

**证据产物路径约定**（统一根 `.design/lix_cli_10/qa_evidence/`）：每用例归档 `G1..G6/<TC-ID>/` 下 `command.log`（完整命令+退出码）、`result.json`（结构化可观测输出）、`timing.json`（wall-clock/P50/P95）、`screens/`（TUI 三主题×终端宽度截图）、`diff/`（实现 diff 与测试/门禁 diff 分离留证）；另有 `baseline/pytest-9.6.1.txt`、`gates/`（门禁原始 stdout）、`coverage/`（五镜×风险域证据表）、`qa_report/QA-REPORT.md`（G6 产出，本轮不产出）。

### AC-01｜同轮只读工具并发与结果顺序
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC01-01` 主链路静态审计；`TC-AC01-02` 双只读并发计时；`TC-AC01-03` 写冲突策略与调用序号回填；`TC-AC01-04` 并发取消/异常隔离；`TC-AC01-05` 媒体并发串台隔离（见 §4.2）。类型：静态审计+集成+端到端+黑盒 |
| 前置/输入 | 9.6.1 `cli_core.py:1253` 串行分支可复现；固定双只读工具（各注入 0.3–0.5s 可控延迟）；写冲突目标文件；同轮 ≥2 个只读 `tool_calls`（各带唯一 id）、混合只读+写、同文件双写、取消信号注入、双并发媒体采集。【按 SPEC §5.3/§5.6/§5.8 对应契约验证】只读/写分类取 `safety.tier_of`（safety.py:317）为唯一分级来源，read 组线程池并发（max_workers=min(n,4) 建议值）、write/exec 组串行（W1 默认，`lix.concurrency.write_strategy` 可切 W2，接口已钉死）；未知工具按 TIER_WRITE 永不并发；三阶段流水 pre-flight（主线程串行安全确认）→ 分组执行 → 按下标回填，历史回填顺序恒等于调用下标序（§5.7 四不变量） |
| 可观测输出 | 并发调度入口命中记录、并发度事件、每个 `tool_call_id` 的结果与顺序、`fc_history_entry` 切片、wall-clock、媒体标记归属 |
| 量化判据 | 【硬门槛·0 容忍】主链路不再调用 `cli_core.py:1253` 串行分支；写冲突策略可配置且不产生写丢失；结果顺序与调用序号一致；`tool_call_id` 与历史切片一一配对；取消/异常不污染其他调用结果。【目标值·非实测】固定双只读用例 wall-clock ≤ 串行的 0.7 倍 |
| 证据 | `qa_evidence/G2/TC-AC01-0{1..5}/`、`gates/emoji_and_static.log` |

### AC-02｜四级时间预算与收尾
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC02-01` 四级预算触发；`TC-AC02-02` 触发后零新工具调用；`TC-AC02-03` 收尾结论与未完成项清单；`TC-AC02-04` 超时组单轮仅 1 工具占比；`TC-AC02-05` 预算告警先于触发展示。类型：单元+集成+端到端 |
| 前置/输入 | 预算参数可配置且默认值进发布说明；慢模型/慢工具桩；超时组口径与 9.6.1 一致；单工具/单轮/任务/会话超预算 + 预算参数边界值（空/0/负数/超长/非法类型，见 §4.1） |
| 可观测输出 | 触发时刻、触发后新增工具调用计数、最终答复、未完成项清单、TUI 告警事件 |
| 量化判据 | 【硬门槛·0 容忍】预算触发后新工具调用数=0；强制产出当前可用结论+未完成项清单；不得静默继续或静默终止。【目标值·非实测】≤1 轮内停止；超时组「单轮仅 1 个工具调用」占比相对 93.8% 降至 ≤60% |
| 证据 | `qa_evidence/G2/TC-AC02-0{1..5}/` |

### AC-03｜标准任务集主指标与护栏
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC03-01` 同模型标准任务集全量跑；`TC-AC03-02` 9.6.1 同集性能/成本基线对照；`TC-AC03-03` 评测包与用户包 SHA 校验；`TC-AC03-04` 留出集盲测。类型：端到端+黑盒+静态审计 |
| 前置/输入 | G1 冻结标准任务集与基线采集脚本；评测与用户为同一安装包、同一套默认行为；评测 runner 由 QA 独立持有、实现方无权修改（`test-integrity-anti-gaming.md` §2）；输入为标准任务集（≥100 题）+ 实现方不可见的留出集 |
| 可观测输出 | 通过数/总数、平均端到端耗时、模型调用次数与 token 总和、安装包 SHA256、逐题轨迹与失败分类 |
| 量化判据 | 【硬门槛·0 容忍】评测包 SHA==用户包 SHA；无评测专用分支/开关/提示词/参数；反作弊全过；通过率不低于 9.6.1 实测 78/100。【目标值·非实测】通过率 ≥95/100；平均耗时 ≤300s；单位任务调用与 token ≤9.6.1 同集 1.2 倍；报 P95 而非仅均值 |
| 证据 | `qa_evidence/G2/TC-AC03-0{1..4}/`、`coverage/held-out.md` |

### AC-04｜模型四维并发探测与密钥安全
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC04-01` 3 模型并发探测总耗时；`TC-AC04-02` 单模型超时隔离；`TC-AC04-03` 鉴权失败仅回显错误码；`TC-AC04-04` 四维 unknown 语义；`TC-AC04-05` 全不可用维持单模型；`TC-AC04-06` `/team probe --refresh` 与缓存不落盘密钥。类型：集成+端到端+静态审计+对抗审查 |
| 前置/输入 | 3 可用 + 1 超时 + 1 鉴权失败(401) + 1 未声明能力/单价模型；`list_models()` 全集（用户配置/env/内置 Lix auto），不新增模型来源；最小成本探测请求（不含用户数据） |
| 可观测输出 | 每模型健康/能力/延迟/成本四维表、错误码、unknown/「未配置」标注、探测请求内容、日志与事件字符串 |
| 量化判据 | 【硬门槛·0 容忍】单模型超时/4xx/5xx/解析失败不影响其余模型输出；输出、日志、事件、错误码中不含 api_key 明文或片段；不估算/编造单价；不由模型名推断能力；缓存不落盘密钥。【目标值·非实测】3 模型总耗时 ≤15s；单模型超时 ≤8s |
| 证据 | `qa_evidence/G3/TC-AC04-0{1..6}/`、`qa-secret-leak.md` |

### AC-05｜准入门槛与未确认零派发
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC05-01` 健康模型 0/1/2/3 准入边界；`TC-AC05-02` 未确认 team_plan 派发计数；`TC-AC05-03` 用户取消后状态与原因输出。类型：单元+集成+端到端+对抗审查 |
| 前置/输入 | 可构造健康模型 0/1/2/3；派发调用计数埋点；输入为 `/team` 开启、生成候选表但不确认、中途取消。【按 SPEC §7.5/§8 对应契约验证】派发执行：无依赖子任务并行（角色独立 role_history，不复用 ConcurrentToolRunner 主会话历史路径）、有依赖按 DAG 拓扑序；派发前置校验 `TEAM_PLAN_NOT_CONFIRMED` / `TEAM_PLAN_STALE` / `TEAM_PLAN_INVALID` 错误码拦截（§8 错误码表） |
| 可观测输出 | 当前状态、提示文案、派发调用计数、会话事件 |
| 量化判据 | 【硬门槛·0 容忍】健康模型 <2 时不进入 ROLE_PLAN 并明确提示「需至少 2 个可用模型，当前保持单模型模式」（决策 #7：=1 时选择页展示但禁用确认键）；启用模型数量不设硬上限，护栏不变——每模型自行配置凭据、四级预算照常生效、探测失败隔离（决策 #3）；未确认 team_plan 时派发次数=0；取消后进入明确状态并输出原因，不静默停留 |
| 证据 | `qa_evidence/G3/TC-AC05-0{1..3}/` |

### AC-06｜职能分配表字段完整性与改选失效
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC06-01` 8 字段必填与 unknown 规范；`TC-AC06-02` Coordinator 产出（非模型自荐）；`TC-AC06-03` 确认/增删改/再确认；`TC-AC06-04` `/team models` 改选后旧表失效；`TC-AC06-05` 能力 unknown 仅分配「通用」或手工指定；`TC-AC06-06` 单模型退化提示。类型：单元+集成+端到端+静态审计 |
| 前置/输入 | 已确认 ≥2 健康模型；含缺失字段/能力 unknown 的探测表；用户改写角色/换绑/调预算/fallback；`/team models` 改选与 `/team plan --edit`。【按 SPEC §7.3 对应契约验证】`team_plan` JSON schema（roles 行含 role_id/name/duty/model/depends_on/output_type/tool_tier/budget{max_calls,sec}/fallback{model,retry}/self_check_cmd/capability_note，PRD 八字段映射齐全）；TEAM_PLAN_SCHEMA 边界校验：必填缺失、model 不在 enabled_models、depends_on 成环、fallback.retry>1 整体拒绝并给字段级错误；改选模型后旧 plan `stale=True` 强制重新生成+重新确认（§8 `TEAM_PLAN_STALE`） |
| 可观测输出 | team_plan 行记录、确认状态、失效标记、提示文案 |
| 量化判据 | 【硬门槛·0 容忍】每行含角色名/职责描述/绑定模型/输入依赖角色/输出类型/工具权限级别/单角色预算/fallback 共 8 项，未知写 unknown 不得留空；由 current Coordinator 产出；改选模型后旧 team_plan 失效并强制重新生成+重新确认；未确认不生效；能力 unknown 禁止凭模型名猜测专长；仅 1 模型时 Team 退化为**提示 + 单模型正常执行，MVP 不调用 sub_agent**（决策 #10；「以 sub_agent 为执行原语」列 P2，PRD §4.4 特例按此修订，SPEC §7.7/§16.3 维持） |
| 证据 | `qa_evidence/G3/TC-AC06-0{1..6}/` |

### AC-07｜多模型调用记录与 sub_agent 兼容
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC07-01` 一次 Team 会话不同 `model` 标识计数；`TC-AC07-02` 角色独立 engine 绑定；`TC-AC07-03` 未开 Team 时 sub_agent 共用 current_engine 回归；`TC-AC07-04` 成员不直接写主会话历史。类型：集成+端到端+静态审计 |
| 前置/输入 | ≥2 健康模型且 team_plan 已确认；对照 9.6.1 `plugins/sub_agent.py:173`；输入为一次 ≥2 角色 Team 会话 + 未开 `/team` 的常规 spawn |
| 可观测输出 | 模型调用记录（含 model 标识）、engine 绑定表、主会话历史写入者 |
| 量化判据 | 【硬门槛·0 容忍】未开启 Team 时 sub_agent 仍共用 current_engine，spawn/list/status/result/send/kill/clean/stats 全 operation 行为不变；成员不直接写主会话历史；无静默换模型。【目标值·非实测】同一次 Team 会话 ≥2 个不同 model 标识调用记录（若为 0，核心主张未证成，不得过 G4，上报主理人）。【按 SPEC §7.4/§7.5/§7.7 对应契约验证】engine 生命周期与凭据隔离：RoleEnginePool.acquire 按 (session_id, model_name) 缓存，凭据取自各 model_registry 条目、禁止跨角色复制；dispose 到达静止（/team off、会话结束、L2 降级三路径触发 dispose_all）；鉴权失败 `TEAM_ENGINE_AUTH_FAILED` 上抛走 fallback 链且 fallback 模型必属已确认 enabled_models；`sub_agent.py` 一行不改（含 :173），Team MVP 不调用 sub_agent（§16.3 P2） |
| 证据 | `qa_evidence/G4/TC-AC07-0{1..4}/` |

### AC-08｜分层失败降级可见性
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC08-01` 单角色 fallback 重试 ≤1 次；`TC-AC08-02` 仍失败 Coordinator 接管并标注；`TC-AC08-03` 半数以上角色失败整体降级；`TC-AC08-04` Coordinator 失败/预算耗尽整体降级；`TC-AC08-05` 降级事件与产物清单无静默丢弃；`TC-AC08-06` 同一子任务 3 轮修订/连续 2 轮无进展停止并升级用户。类型：单元+集成+端到端+对抗审查 |
| 前置/输入 | 可注入角色超时/异常/Coordinator 失败/预算耗尽；无进展修订循环。【按 SPEC §7.6/§7.5/§11 对应契约验证】三级降级路径（L1 fallback.model 重试 ≤1 次→Coordinator 接管标注「原模型未完成」；L2 失败角色 >50% 或 Coordinator 失败/预算耗尽→停止新分派+产物+失败清单；L3 健康模型 <2 不进入 ROLE_PLAN）；汇总固定结构「各角色结论（分歧并列+标注分歧模型）+未覆盖项+验证方式」，MechanicalVerdict.evaluate 按 self_check_cmd 逐条采集 exit_code，unverified 禁止标 pass、禁止「已全部验证」表述；循环边界：同一子任务 ≤3 轮修订、连续 2 轮无进展停止升级用户；事件经 EventLog（{ts, kind: tool_start|tool_end|batch_summary|budget_warn|budget_finalized|team_event, payload}，环形缓冲 ≤5000 条建议值） |
| 可观测输出 | 重试次数、降级层级、降级原因、受影响角色、已完成产物、失败清单、会话事件、最终交付文本 |
| 量化判据 | 【硬门槛·0 容忍】fallback 重试 ≤1 次；仍失败由 Coordinator 接管并在汇总标注「原模型未完成」；整体降级输出已完成产物+失败清单并停止新分派；所有降级输出原因/受影响角色/已完成产物并写会话事件；禁止静默丢弃或静默换模型；修订 ≤3 轮、连续 2 轮无进展停止并升级用户 |
| 证据 | `qa_evidence/G4/TC-AC08-0{1..6}/` |

### AC-09｜9.x 兼容与 lix-link/1.0 全量回归
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC09-01` 全量 pytest 基线对照；`TC-AC09-02` config.json 9.x 字段/扁平隐式模型/LIX_* 与 OPENAI_* env/Lix auto；`TC-AC09-03` 25 插件接口与 Liugin 契约；`TC-AC09-04` safety.py TOOL_POLICY/PLAN_WRITE_RULES/极简白名单；`TC-AC09-05` `WIRE_CONTRACT.md` §0–§8 帧字段、握手、18 个错误码、9294/9295、离线队列、防环/跳数；`TC-AC09-06` 三主题与 /link。类型：集成+端到端+契约+静态审计 |
| 前置/输入 | 干净工作区、9.6.1 `c5f0b6c` 基线输出已存档；1.0 服务端与节点按 `WIRE_CONTRACT.md` §8 入口启动；输入为 9.x 原样配置与插件、1.0 标准帧序列、主题切换与 /link |
| 可观测输出 | pytest 汇总、配置加载结果、插件 operation 结果、帧/错误码集合、主题渲染与截图 |
| 量化判据 | 【硬门槛·0 容忍】全量 **745 passed / 30 skipped 不回退**（允许新增通过用例；不允许 passed 下降或 skipped 上升）；§5 兼容清单逐项全过；`lix-link/1.0` 字段名、错误码、端口、TTL、防环/跳数语义零变更；三主题与 /link 可用 |
| 证据 | `qa_evidence/G5/TC-AC09-0{1..6}/`、`baseline/pytest-final.txt` |

### AC-10｜默认启用与反特调一致性
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC10-01` 默认启动即加载 team_agent 并注册 `/team` 命令；`TC-AC10-02` `/team off` 后行为回到 9.6.1 执行路径；`TC-AC10-03` 评测与用户包 SHA 及默认配置 diff；`TC-AC10-04` 反特调静态审计（§4.8）。类型：黑盒+静态审计+对抗审查 |
| 前置/输入 | 全新临时配置目录（无 lix.team.*）；实现 diff 与测试/门禁 diff 分离呈现；输入为 9.6.1 归档轨迹对照集、同一安装包双跑（评测通道/用户通道） |
| 可观测输出 | 默认行为对照表、命令注册表、配置读取结果、包 SHA、审计扫描结果 |
| 量化判据 | 【硬门槛·0 容忍】`ENABLE_TEAM_AGENT = True` 且 `/team` 命令已注册；`/team off` 后行为与 9.6.1 一致；评测与用户同一安装包、同一默认行为；反特调审计零命中 |
| 证据 | `qa_evidence/G3/TC-AC10-0{1..4}/`、`diff/integrity-diff.md` |

### AC-11｜Lix Link 1.0/2.0 互通、断线重连与去重
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC11-01` 1.0 节点与 2.0 节点互通（task.submit/result 全链路）；`TC-AC11-02` 断线重连 ≤5s 恢复 pending；`TC-AC11-03` `(task_id, seq)` 去重不重复执行；`TC-AC11-04` 已终态任务不重跑；`TC-AC11-05` 防环/跳数/allowed_senders 不放宽；`TC-AC11-06` 离线队列 TTL 与重投（at-least-once）。类型：端到端+契约+故障注入 |
| 前置/输入 | 按 `WIRE_CONTRACT.md` §8 起 1.0 服务端 + 1.0 节点 + 2.0 节点（executor_mode=mock 免烧 token）；断网注入可控；输入为多跳链 A→B→C、重连触发、同 `(task_id, seq)` 事件重放、非白名单发送方、hop_chain 达上限与环路构造 |
| 可观测输出 | 帧序列、重连耗时、去重后事件数、执行次数计数、拒绝错误码、队列落盘记录 |
| 量化判据 | 【硬门槛·0 容忍】1.0/2.0 互通；`(task_id, seq)` 去重零重复执行；已终态任务不重跑；防环/跳数/白名单语义不被放宽。【目标值·非实测】重连后 ≤5s 恢复 pending 任务状态 |
| 证据 | `qa_evidence/G5/TC-AC11-0{1..6}/` |

### AC-12｜TUI 三主题、极简模式与视觉合规
| 项 | 内容 |
|---|---|
| 用例/类型 | `TC-AC12-01` 新增面板（预算/并发/角色状态）三主题渲染截图；`TC-AC12-02` 极简模式不混入 Team/Link 面板；`TC-AC12-03` 零 emoji 功能图标扫描；`TC-AC12-04` 占位文案扫描；`TC-AC12-05` 紫粉渐变扫描；`TC-AC12-06` 终端宽度 80/120/200 列 × 3 主题矩阵 + 状态矩阵（加载/空/错误/超长）。类型：视觉验收+静态审计+集成 |
| 前置/输入 | 沿用 9.6.1 现有几何符号 + 文字体系（决策 #6：不引入新图标库、不新增色槽；SPEC §13 IconRegistry/lucide 方案作废）；TUI 可截图；输入为 `/team`、`/link`、预算与并发面板、极简模式开关、主题循环切换 |
| 可观测输出 | 截图集、扫描结果、极简白名单行为、对比度（正文 ≥4.5:1 按主题实测） |
| 量化判据 | 【硬门槛·0 容忍】零 emoji 功能图标；无紫粉渐变；无 "Welcome to"/"Lorem ipsum" 类占位文案；极简模式不混入 Team/Link 面板；三主题全部可用且正文对比度达标；任一宽度/主题出现截断/重叠/不可读即打回。【按 SPEC §1 表现层、§11 对应契约验证 + 决策 #6 验收线】图标判据 = **零 emoji 功能图标、不新增依赖、不新增色槽**，沿用 9.6.1 现有几何符号+文字体系；官网/文档需矢量图标时按需内联单枚 MIT SVG（不做库依赖）；C2 预算/并发/角色面板走主题 token 不硬编码色（三主题 obsidian/amber/paper）；极简模式下 EventLog 照常记录（日志不是面板）但 Team/Link 面板不渲染 |
| 证据 | `qa_evidence/G5/TC-AC12-0{1..6}/screens/{obsidian,amber,paper}-{80,120,200}.png` |

---

## 3. 状态覆盖矩阵

状态定义与迁移合法性以 PRD §4.1 为权威；具体持久化与事件字段【按 SPEC §7.1/§7.5 对应契约验证】：迁移事件与原因全部写入 TeamStateMachine（会话内存事件列表）；`/team on` 进入 PROBING（配置级自动开启为 P2 未实现）；`/team off` 任意状态回 DISABLED 并销毁全部角色 engine；事件与 team_plan 默认仅存会话内存，落盘（~/.lix/team/sessions/*.jsonl，0600，仅非敏感字段）默认关闭。以下各条均【硬门槛·0 容忍】：非法迁移被允许（SPEC §8 `TEAM_STATE_CONFLICT` 错误码）、或迁移后未输出原因，即打回。

### 3.1 Team Agent 会话状态机
| 编号 | 迁移/场景 | 触发 | 可观测输出 |
|------|-----------|------|-----------|
| SM-01 | DISABLED→PROBING | `/team` 或 `lix.team.enabled=true`/`LIX_TEAM_ENABLED=1` | 进入探测；探测计划与模型全集来源（`list_models()`）可见 |
| SM-02 | PROBING→MODEL_SELECT | 探测完成且健康模型 ≥2 | 多选表（模型名/来源/健康/能力/延迟/成本档位） |
| SM-03 | MODEL_SELECT→ROLE_PLAN | 用户确认 ≥2 模型 | 候选分配表生成提示 |
| SM-04 | ROLE_PLAN→ACTIVE | 用户确认 team_plan | 确认记录 + 分派开始 |
| SM-05 | ACTIVE→DEGRADED | 三级降级触发（§3.4） | 降级原因/受影响角色/已完成产物 + 会话事件 |
| SM-06 | 任意→DISABLED | `/team off` 或配置关闭 | 回到 9.6.1 执行路径；会话事件留痕 |
| SM-07 | PROBING 不满足准入 | 健康模型 <2 | 健康模型=1：选择页展示但禁用确认键（决策 #7，可诊断、不进入 ROLE_PLAN）；健康模型=0：错误码 + 维持单模型（TC-AC04-05）；<2 一律不可确认派发 |
| SM-08 | ROLE_PLAN→MODEL_SELECT | `/team models` 改选 | 旧 team_plan 标记失效（TC-AC06-04） |
| SM-09 | PROBING→PROBING | `/team probe --refresh` | 重探；缓存刷新；不落盘密钥 |
| SM-10 | 非法迁移：DISABLED→ROLE_PLAN/ACTIVE、PROBING→ROLE_PLAN/ACTIVE、MODEL_SELECT→ACTIVE、DEGRADED→ACTIVE（未经重新探测+选模+确认） | — | 必须拒绝并输出当前合法动作；命中即 P0 |
| SM-11 | MODEL_SELECT→DEGRADED | 全模型探测失败/会话异常 | 输出原因；不静默停留 |
| SM-12 | 用户取消（任一非 DISABLED 状态） | Esc/取消指令 | 进入明确状态 + 取消原因；派发计数保持 0 |

### 3.2 探测四维状态覆盖（TC-AC04 系列 + 对抗审查）
| 编号 | 场景 | 期望 |
|------|------|------|
| PR-01 | 健康探测 2xx/协议可解析/鉴权有效 | 标 available；不发送用户数据 |
| PR-02 | 健康探测超时（>probe_timeout_sec） | 标 unavailable + 记录超时；不中断其余模型；不因慢自动淘汰延迟维度 |
| PR-03 | 鉴权失败（401/403） | 标 unavailable + 仅展示错误码；无 api_key 明文或片段（日志/事件/TUI 全量扫描） |
| PR-04 | 能力字段未声明 | 标 unknown；分配表按「通用」处理并允许手工指定；禁止按模型名推断 |
| PR-05 | 成本单价未配置 | 标 unknown/「未配置」档位；不估算、不编造价格 |
| PR-06 | 全部模型不可用 | 不进入 MODEL_SELECT；提示错误码；维持单模型模式 |
| PR-07 | 探测并发与整体超时 | 单模型失败隔离；整体 ≤15s（目标值）；缓存会话内有效、--refresh 重探、缓存不落盘密钥 |
| PR-08 | 准入数量与护栏（决策 #3/#7） | 启用模型**不设硬上限**；护栏不变：每模型自行配置凭据、四级预算照常生效、探测失败隔离不变；健康模型=1 时选择页展示但禁用确认键（可诊断、不进入 ROLE_PLAN）；健康模型 <2 不可确认派发；非法配置值（0/负数/非数字）拒绝并回退默认 |

### 3.3 team_plan 生命周期覆盖
| 编号 | 场景 | 期望（均【硬门槛·0 容忍】） |
|------|------|------|
| TP-01 | 确认 | 8 字段齐全、未知写 unknown；确认前派发计数=0 |
| TP-02 | 改写（`/team plan --edit`） | 改写后回到待确认态；再次确认才生效 |
| TP-03 | 改选模型 | 旧 team_plan 立即失效；重新生成+重新确认；不允许隐式沿用 |
| TP-04 | 取消/未确认退出 | 派发计数保持 0；状态与原因输出 |
| TP-05 | 生成者核验 | 候选表由 current Coordinator 产出；各候选模型不自荐（防自评失真） |
| TP-06 | 单模型退化 | 明确提示退化语义 + 单模型正常执行，MVP 不调用 sub_agent（决策 #10），不伪装成多模型协作 |

### 3.4 三级降级覆盖（TC-AC08 系列）
| 层级 | 触发 | 期望 |
|------|------|------|
| L1 单角色 | 角色失败/超时 | 按该角色 fallback 重试 ≤1 次；仍失败 Coordinator 接管并标注「原模型未完成」 |
| L2 整体 | 半数以上角色失败，或 Coordinator 失败/预算耗尽 | 降级为单模型会话；停止新分派；输出已完成产物+失败清单 |
| L3 准入 | 可用模型 <2/全不可用 | 不进入协作；维持单模型；提示错误码 |

每一级都必须：输出降级原因、受影响角色、已完成产物；写入会话事件；禁止静默丢弃子任务或静默换模型（SM-05、TC-AC08-05）。

### 3.5 Lix Link 断线重连与去重覆盖（TC-AC11 系列）
| 编号 | 场景 | 期望 |
|------|------|------|
| LK-01 | 断线后重连 | 按 task_id/root_task_id 恢复 pending 状态；≤5s（目标值）；离线队列按序推送 |
| LK-02 | `(task_id, seq)` 重复事件 | 去重，落盘事件数不增；执行计数不变 |
| LK-03 | 已终态任务重放/重投 | 不重复执行；重投仅重发终态直至收到 ACK（at-least-once） |
| LK-04 | 重放攻击（同 nonce/超时戳） | REPLAY_DETECTED/AUTH_FAILED + close 4401 |
| LK-05 | 同名设备冲突 | DEVICE_CONFLICT + close 4409（无 --allow-takeover 时拒绝后来者） |
| LK-06 | 防环/跳数/白名单 | CYCLE_DETECTED/HOP_LIMIT_EXCEEDED/UNAUTHORIZED_SENDER 语义不被放宽 |
| LK-07 | 附件边界 | 16MB 单文件/48MB 任务总和；FILE_TOO_LARGE/FILE_HASH_MISMATCH/INVALID_FILENAME（路径穿越拒绝） |
| LK-08 | 1.0 协商扩展兼容（决策 #4） | `lix-link/1.0` 协商扩展走 capabilities 加法字段 + 双向降级，不做双协议栈；G1 定向验证：1.0 解析器对未知 payload 键的忽略行为 |

---

## 4. 边界与反作弊清单

未特别标注的条目均为【硬门槛·0 容忍】。

### 4.1 同轮多工具只读/写冲突
- BD-01 同轮 ≥2 只读并发：互不阻塞，结果按调用序号回填（TC-AC01-02）。
- BD-02 同轮只读+写混合：写按冲突策略执行（决策 #2：**W1 写/执行串行为默认**，W2 乐观并发仅接口预留不启用）；W1 下写结果不得丢失、不得交错污染（TC-AC01-03）。
- BD-03 同文件双写：按 W1 串行语义明确；禁止并发覆盖后无记录。
- BD-04 边界七类（`test-discipline.md` §9.2）：预算参数与模型数取 空/0/负数/超长（probe_timeout_sec=-1、超大值、非数字等）/超限/非法类型/并发，均不得崩溃或静默改默认；决策 #3 后模型数量**不设硬上限**，非法配置值拒绝并回退默认、不静默改写（表驱动用例进 `tests/regression/lix10/`）。

### 4.2 媒体采集并发串台
- BD-05 双并发媒体工具各自 `begin_tool_turn`/`take_pending_media` 按调用隔离：A 工具产生的媒体不得出现在 B 工具结果中（对照 `lix_core/cli_core.py:1253` 区域现状）；caps/proto 快照按调用保持（TC-AC01-05）。
- BD-06 媒体能力协商（决策 #1）：逐模型开关保留，默认值由「关」改「开」+ 自动降级——新模型默认勾「图」；旧配置不动（向后兼容）；上游协议不收图时自动退回纯文本不报错；`LIX_*_INPUT` 保留为**强制覆盖**（含强制关）。用例各一条：默认开启、旧 9.x 配置零改动兼容、协议不支持自动降级不报错、env 强制覆盖（强制开/强制关）优先级压过协商默认。

### 4.3 tool_call_id 顺序与历史切片配对
- BD-07 并发执行后 `fc_history_entry.tool_calls[i].id` 与 tool 结果 tool_call_id 一一配对，顺序与原调用序号一致；乱序/错配即 P0（TC-AC01-03）。
- BD-08 历史一致性回归：`tests/test_history_consistency.py`、`tests/test_fc_dedup.py`、`tests/test_fc_hybrid.py` 全绿不回退。

### 4.4 预算触发后零新工具调用
- BD-09 四级预算各自触发后，埋点统计新增工具调用数=0（TC-AC02-02）；单工具超时中断后不允许同一轮内再发新调用。
- BD-10 预算参数关闭并发/调整的可配置性验证（PRD §5 默认行为变化清单第 1 行）。

### 4.5 未确认零派发与人工闸门
- BD-11 team_plan 未确认/改写后未再确认/改选后未重新确认，三种状态下派发接口调用计数均为 0（TC-AC05-02、TP-01..03）。
- BD-12 人工闸门回归：写文件/删数据/花钱/改对外契约类工具调用仍走 `lix_core/safety.py` 确认，Team Agent 不绕过（PRD §0 硬红线；对照 `tests/test_permissions.py`、`tests/test_safety_policy.py`、`tests/test_plan_mode.py`）。

### 4.6 密钥与凭据安全
- BD-13 探测输出、TUI 渲染、日志（`lix_cli.log`）、会话事件、错误码中扫描 api_key/secret/token 值与片段：零命中（TC-AC04-03/06、`qa-secret-leak.md`）。
- BD-14 按角色独立 engine 凭据隔离：单模型鉴权失败不自动切换到未授权模型（PRD §4.6）；成员凭据不共享 Coordinator 进程环境【按 SPEC §7.4 对应契约验证】：每角色只持有自己 model_registry 条目的 api_key/base_url/protocol 凭据对象、禁止跨角色复制，凭据隔离与 current_engine 无共享状态，`TEAM_ENGINE_AUTH_FAILED` 上抛走 fallback 且 fallback 必属已确认 enabled_models。
- BD-15 LIX_LINK_* 密钥不进探测/日志；device_keys 文件 0600 权限校验一条。

### 4.7 9.x 配置与 lix-link/1.0 回归
- BD-16 9.x 配置零改动可运行：config.json 原样、扁平隐式模型、LIX_*/OPENAI_* env、Lix auto（TC-AC09-02）。
- BD-17 `lix-link/1.0` 全量字段/握手/错误码/端口/TTL/防环回归（TC-AC09-05、LK-01..07）；极简模式白名单仍不含 lix_link（`WIRE_CONTRACT.md` §6）。

### 4.8 反特调静态审计（一票否决项）
对每次交付 diff 与最终安装包执行；证据进 `qa_evidence/diff/`，实现 diff 与测试/门禁 diff **分离评审**（`test-integrity-anti-gaming.md` §2/§3）：
- AT-01 diff 中不得出现评测集名称、榜单标识、FrontierHarness 等字符串驱动的专用分支（if/elif 命中即 P0）。
- AT-02 不得出现隐藏开关：未在发布说明/配置 schema 声明的 env、配置项、CLI 参数分支；新增 LIX_* 项必须进发布说明。
- AT-03 不得出现 eval-only 提示词、系统提示分支或默认参数分支（按触发条件审查 diff）。
- AT-04 评测与用户安装包 SHA256 一致（TC-AC03-03）；评测 runner 版本与运行参数留痕。
- AT-05 完整性差异（`test-integrity-anti-gaming.md` §3）：测试文件/用例不被删除；断言数不下降；无新增 skip/xfail/.only/focus/注释掉用例；断言不被弱化（toBe→toBeTruthy 类）；期望值变更必须证明「原期望错了」并给出 Spec 依据，否则视为改期望凑绿；pytest 配置（阈值/fixture/标记）变更单独评审；golden/基线文件变更须证明是预期行为变化。
- AT-06 留出集（held-out）：QA 保留一组实现方不可见的输入/期望用于最终判定；特判可见用例的实现会在留出集崩（`test-integrity-anti-gaming.md` §2）。
- AT-07 变异定向加固（`test-discipline.md` §5）：对并发分类、预算收尾、`(task_id, seq)` 去重、准入 <2 等核心逻辑至少注入 1 个畏惧缺陷（边界 <→<=、条件取反、漏错误分支），必须存在变红的杀手测试；全绿则断言为空，补到能杀为止。
- AT-08 测试作者独立性（`test-discipline.md` §4）：QA 先写测试（基于 PRD/SPEC 验收标准，不看实现内部），实现方按测试实现；断言值来自 Spec 而非运行输出；实现上下文与测试上下文解耦。

---

## 5. 回归基线与门禁命令

### 5.1 回归基线
- 基线快照：v9.6.1 `c5f0b6c`，全量 **745 passed / 30 skipped**；25 插件、37 测试文件。基线输出存 `qa_evidence/baseline/pytest-9.6.1.txt`。
- 每次改动验收前先跑基线组记录结果，改动后重跑同一组对比；任一由绿转红 → **回退到检查点，不是顺手修**；连续 2 轮无进展停下找人。
- 改动影响分析：改了什么（文件/函数）→ 波及哪些旧行为（直接调用方/共享状态）→ 回归优先级。高风险旧行为必测：历史一致性、FC 去重、safety 策略、极简白名单、9.x 配置加载、lix-link 契约。

### 5.2 pytest 子集与全量（执行期命令，本轮不执行）
```
# 冒烟/高频回归子集（每轮必跑）
python -m pytest tests/test_startup_and_fc.py tests/test_fc_dedup.py tests/test_fc_hybrid.py tests/test_history_consistency.py tests/test_safety_policy.py tests/test_permissions.py tests/test_minimal_mode.py tests/test_model_registry.py tests/test_session.py -x -q
# Team Agent/探测/预算新面（QA 先写：tests/regression/lix10/ 与 tests/test_team_agent*.py）
python -m pytest tests/regression/lix10/ -q
# Lix Link 契约与并发
python -m pytest tests/test_lix_link_client.py tests/test_protocols.py tests/test_streaming.py -q
```
# TUI 三主题/极简/插件/多模态
python -m pytest tests/test_tui_features.py tests/test_tui_streaming.py tests/test_persistent_mode.py tests/test_plugins.py tests/test_multimodal_read.py tests/test_workspace.py -q
# 全量门（G2/G5/G6）
python -m pytest -q    # 判据：>=745 passed、skipped<=30；新增 skip 必须逐条审批（AT-05）
```

### 5.3 静态与视觉门禁（PKG 为专家包根，加 --root 指向用户项目）
- 团队级 P0 规则扫描（正则见团队规则）：emoji 功能图标（U+1F300-1F9FF、U+2600-26FF、U+2700-27BF）扫 lix_core/plugins/lix_link/tests → 零命中；紫粉渐变（7C3AED→A855F7/EC4899、from-purple to-pink）→ 零命中；占位文案（Welcome to/Lorem ipsum/Sign up today）→ 零命中。
- 机械门禁：`python3 $PKG/scripts/gates/gates.py emoji`、`color`、`filesize`、`fontsize`、`radius`、`testdishonest`（skip/only/断言弱化扫描）。
- 工程门禁：`python3 $PKG/scripts/gates/gates_engineering.py --min-sev P0`（P0 必零命中；`--json` 留原始输出做证据）。
- 覆盖与基线：`python3 $PKG/scripts/gates/review_coverage.py`（P0 风险域覆盖 ≥50%）、`python3 $PKG/scripts/gates/checkpoint.py check`（基线对照，变差必须回退）、`python3 $PKG/scripts/gates/spec_check.py`（SPEC.md 落盘后启用）。
- 汇报纪律：每次裁决同时跑 gates.py 与 gates_engineering.py 两份输出；FAIL 逐条列 `文件:行`；不许「应该没问题」。

### 5.4 证据目录结构与覆盖四态
- 证据根 `.design/lix_cli_10/qa_evidence/`：`diff/implementation.diff` 与 `diff/tests-and-gates.diff` **分离**（完整性差异要求）；`coverage/` 按「风险域 × 门禁/测试/对抗审查/用户确认」四列留证，P0 域四列不全即不计覆盖。
- `screens/`：`{obsidian,amber,paper}-{80,120,200}.png` + 极简模式 + 加载/空/错误/超长状态各一张；无截图=未验收。
- 覆盖四态（`review-protocol.md`）：执行期每镜标注「检查过无问题/已修并复检/发现未解决/未检查（原因）」；本轮全部为「未检查（仅规划，未执行）」，不以计划覆盖面代替执行证据。
- 角色走查：执行期按 `references/50-design-systems/personas.md` 选 2–3 个角色（老手/新手/找茬）走 `/team` 全流程与 `/link` 主流程，只写「哪个元素对谁失效」。

---

## 6. Go/No-Go 裁决规则

### 6.1 硬门槛（一票否决，P0=0 才可发布）
| # | 一票否决项 | 出处 |
|---|-----------|------|
| 1 | 反特调违规（AT-01..04 任一：评测专用分支/隐藏开关/eval-only 提示词或参数/包 SHA 不一致） | PRD §0、§8 非目标 1 |
| 2 | 密钥/api_key 明文或片段出现在探测输出、日志、事件、错误码（BD-13/15） | PRD §4.2 |
| 3 | 未确认 team_plan 发生任何派发（BD-11） | AC-05 |
| 4 | 9.x 兼容破坏：配置/插件接口/safety 策略/极简白名单/三主题/link 任一失效 | PRD §5 |
| 5 | 测试基线回退：745 passed 下降或 skipped 上升 | AC-09 |
| 6 | 测试作弊：删/弱化断言、新增 skip/xfail/only、改期望凑绿、篡改框架配置、实现特判测试输入（AT-05） | `test-integrity-anti-gaming.md` §1 |
| 7 | emoji 作为功能图标；紫粉渐变；占位文案 | PRD §0、团队级 P0 规则 |
| 8 | `lix-link/1.0` 契约破坏（字段/错误码/端口/防环/跳数/白名单放宽）；已终态任务重复执行 | `WIRE_CONTRACT.md`、AC-11 |
| 9 | 人工闸门被绕过（Team Agent/提速路径自动放行高爆炸半径操作） | PRD §0 |
| 10 | 静默降级/静默丢子任务/静默换模型/非法状态迁移被允许 | PRD §4.1/§4.7 |
| 11 | 主指标通过率 < 9.6.1 实测 78/100 | AC-03 回归判定 |
| 12 | P0 风险域证据覆盖 <50%，或证据含「待补」 | `review-substitution.md` §四 |

### 6.2 目标值（允许不达标，但必须给诊断）
| 指标 | 目标 | 不达标处置 |
|------|------|-----------|
| AC-01 双只读 wall-clock | ≤0.7× 串行 | 书面诊断（瓶颈定位+样本+P95），主理人确认后方可带条件过 G2 |
| AC-02 ≤1 轮停止 / 占比 ≤60% | 目标值 | 同上；「触发后零新调用」仍为硬门槛 |
| AC-03 通过率 ≥95/100、耗时 ≤300s、成本 ≤1.2× | 目标值 | ≥78 且 <95：带诊断放行需主理人确认；<78：一票否决 |
| AC-04 ≤15s 总 / ≤8s 单模型 | 目标值 | 诊断 + 主理人确认 |
| AC-07 ≥2 个不同 model 标识 | 目标值 | =0 时核心主张未证成，不得过 G4 |
| AC-11 重连恢复 ≤5s | 目标值 | 诊断 + 主理人确认；去重/终态不重跑仍为硬门槛 |

### 6.3 P1 处理策略与评级推导
- P1 逐条裁决：修了，或判定误报并在规则处写明理由；两者都不写=未裁决。
- 评级从 findings 推导：任一 P0→阻断；P1 ≥3→需返工；P1 ≤2 且无 P0→可用（带条件）；仅 P2/P3 且有明确设计主张→好。P2/P3 登记 Backlog 不阻断。
- E 类工程缺陷 P0（注入/越权/硬编码密钥/无鉴权/上传无校验等）零命中；P1 允许放行但必须写明修了还是误报。
- best_so_far：每轮对比上一通过检查点，变差必须回退（checkpoint.py），禁止叠补丁。

### 6.4 阶段门准入映射
| 阶段门 | 必过项 | 附加 |
|--------|--------|------|
| G1 契约冻结 | 评测包==用户包（SHA）；9.6.1 基线复现（745/30）；§8 五问已拍板（`DECISIONS.md` #1–#10，QA 判据已同步） | SPEC 契约编号已回填；LK-08 未知 payload 键忽略行为在本门定向验证 |
| G2 执行引擎与预算 | AC-01、AC-02、AC-03 + 全量不回退 | AT-05/06/07 反作弊全过 |
| G3 Team Agent MVP | AC-04、AC-05、AC-06、AC-10 | 未确认零派发；密钥零泄露 |
| G4 协作闭环与降级 | AC-07、AC-08 | 成本护栏生效；AC-07 不同 model 标识 ≥2（目标值裁决） |
| G5 跨端与交互工作流 | AC-09、AC-11、AC-12 | 1.0/2.0 互通；视觉截图存档齐全 |
| G6 统一验收与发布 | AC-01–AC-12 全过 + 反特调零命中 | 默认行为变化清单与实现逐条一致；发布说明含「验证了什么/没验证什么」 |

---

## 7. 本轮不执行项声明

1. **本文件仅为验收规划文档**。本轮未执行任何 pytest、门禁脚本、评测任务集、性能跑分、TUI 截图；未修改 `lix-cli-latest` 任何源码、测试或配置；未安装或变更任何依赖。所有 TC/SM/PR/TP/LK/BD/AT 用例状态均为「**待执行**」，无任何「已通过/已失败」结论。
2. **覆盖四态**：五镜各维度本轮均为「未检查」，原因：规划阶段未获得可执行构建与评测环境，执行在 G1 契约冻结后按 §5 命令实施。
3. **判据取舍已全部拍板**（`DECISIONS.md` 2027-01-02，冲突时以台账为准）：#1 多模态默认开+自动降级（→BD-06）；#2 W1 写/执行串行（→BD-02/03）；#3 准入不设硬上限、护栏不变（→PR-08/BD-04/AC-05）；#4 lix-link/1.0 协商扩展 + 未知 payload 键忽略 G1 定向验证（→LK-08）；#5 成本只展示配置单价（→PR-05）；#6 沿用 9.6.1 几何符号体系、不引入图标库（→AC-12）；#7 健康=1 展示但禁用确认键（→SM-07/AC-05）；#8 `/team` 非 TTY 报错退出码 2、headless 探测 `--format json`（执行期补 headless 用例）；#9 AC-07 判 0 不得过 G4（→AC-07，维持）；#10 MVP 不调用 sub_agent（→TC-AC06-06/TP-06）。
4. **SPEC 回填完成**：`SPEC.md`（742 行）已落盘，原 11 处「按 SPEC 对应契约验证」占位已全部回填为具体节号引用（§5.3/§5.6/§5.8、§7.1/§7.3/§7.4/§7.5/§7.6/§7.7、§8、§11、§13）。**SPEC 与 PRD 冲突以 PRD 为验收权威**；回填时发现的冲突/张力：PRD §4.4 特例「仅启用 1 个模型时分配表退化为现有 `sub_agent` 单模型多专家语义」与 SPEC §7.7/§16.3「Team Agent MVP 不调用 sub_agent（P2 才做 engine_override 集成）」存在张力——验收处置：TC-AC06-06 的单模型退化**提示**仍按 PRD 硬门槛执行，「以 sub_agent 为执行原语」部分按 SPEC P2 范围处理，此项张力已由决策 #10 裁决：MVP 不调用 sub_agent，仅启用 1 个模型时 Team 退化为提示 + 单模型正常执行，「以 sub_agent 为执行原语」列 P2；PRD §4.4 特例按台账修订（PM 回改），SPEC §7.7/§16.3 维持，QA 判据（TC-AC06-06/TP-06）已同步。PRD §8-2/§8-4 已由决策 #2/#4 拍板（W1 默认 / 1.0 协商扩展），QA 判据已同步（BD-02/03、LK-08）。
5. **测试先写原则**：Phase 2（SPEC 细化）时 QA 基于 PRD/SPEC 验收标准先写测试（`tests/regression/lix10/` 与 `tests/test_team_agent*.py` 骨架），Phase 3 实现方按测试实现；本轮不产出测试代码。

---

*维护：mvp-dev-expert-team-qa（严过关）。执行期每轮更新 §5.4 证据索引与 §6 裁决记录；QA-REPORT.md 于 G6 产出。*
