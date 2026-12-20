# Operit2 手机端插件：Lix CLI Bridge (`lix_bridge`)

把手机上的 Operit2 连到电脑上的 Lix CLI：手机发一句话，电脑上的 AI 干活，回答与工具调用状态流式回传；也能把手机里的文件发给电脑让 AI 处理。

- 形态：**单文件脚本包**（Operit2 ToolPkg API `2.0.1`）
- 成品：`dist/lix_bridge.js`（直接 `package import` 这个文件即可）
- 电脑端要求：Lix CLI ≥ v9.3.0，执行 `/remote bridge <token>` 启动 Lix Bridge

## 一、电脑端准备

```bash
# 1) 启动 Lix CLI（TUI 或命令行模式均可）
python ai_cli.py

# 2) 启动 Lix Bridge（token 至少 8 个字符，自己定一个）
/remote bridge my-secret-token

# 3) 查看本机 IP（手机要填这个）
/remote ip
```

启动成功会打印：

```
==================================================
[Lix Bridge] Operit2 手机端服务已启动
==================================================
本机IP: 192.168.1.10
端口: 9080
Token: **************** (15 位)
==================================================
```

- 端口默认 `9080`，可用 `/remote bridge 9081 my-secret-token` 指定
- `/remote status` 查看是否在线、已连接手机数、是否正在处理消息
- `/remote stop` 同时停掉旧版 Clawli 服务与 Lix Bridge
- 旧版 `/remote start <端口> <密码>` 照常可用，两者互不干扰

## 二、手机端安装

1. 把 `dist/lix_bridge.js` 传到手机（微信/网盘/数据线都行）
2. 打开 Operit2 → 插件/脚本包 → 导入（`package import`）这个 JS 文件
3. 在包的环境配置里填三项（也可以每次调用时传参）：

| 环境变量 | 说明 | 示例 |
|----------|------|------|
| `LIX_BRIDGE_HOST` | 电脑 IP（局域网） | `192.168.1.10` |
| `LIX_BRIDGE_PORT` | 端口，默认 9080 | `9080` |
| `LIX_BRIDGE_TOKEN` | 与 `/remote bridge` 相同的 token | `my-secret-token` |

4. 启用包。手机与电脑要在**同一个局域网**，电脑防火墙放行 9080（Windows 首次启动会弹放行提示，勾选「专用网络」）。

## 三、提供的工具

| 工具 | 作用 | 必填参数 |
|------|------|----------|
| `send_message` | 给电脑上的 AI 发消息，返回完整回答；过程中流式推送正文增量、思考、工具调用状态 | `message` |
| `send_file` | 把手机上的一个文件发给电脑让 AI 处理（≤ 约 2MB） | `path` |
| `check_status` | 检查 Bridge 是否在线、是否忙、Lix CLI 版本 | 无 |
| `usage_guide` | 使用说明（`advice: true`，纯提示工具） | 无 |

所有工具都接受可选的 `host` / `port` / `token` 参数，优先于环境变量；`send_message` / `send_file` 还可传 `timeout_seconds`（默认 300，上限 3600）。

返回结构统一为：

```json
{
  "success": true,
  "message": "电脑端已完成回复",
  "data": {
    "reply": "完整回答正文",
    "tool_calls": [
      { "tool": "run_cmd", "status": "calling", "args": "{\"command\":\"ls\"}", "result": "" },
      { "tool": "run_cmd", "status": "success", "args": "{\"command\":\"ls\"}", "result": "a.txt" }
    ],
    "notice": "回答被截断时才有"
  }
}
```

过程中的中间进度通过 `sendIntermediateResult` 推送，`type` 取值：`delta`（正文增量）、`thinking`（思考增量）、`tool`（工具调用）、`notice`（提示）。

### 怎么用（在 Operit2 对话里）

- 「用 lix_bridge 的 send_message 问问电脑：帮我把 xxx 项目的测试跑一遍」
- 「把手机里的 `/sdcard/Download/report.pdf` 用 lix_bridge 的 send_file 发给电脑，让它总结一下」
- 「用 lix_bridge 的 check_status 看看电脑在不在线」

## 四、协议（PC ↔ 手机）

WebSocket `ws://<pc-ip>:<port>/`，所有帧都是 UTF-8 JSON：

| 方向 | 帧 | 说明 |
|------|----|------|
| 手机 → PC | `{"type":"auth","token":"..."}` | 连接后 10 秒内必须发 |
| PC → 手机 | `{"type":"auth_ok","version":"...","busy":false}` 或 `{"type":"auth_failed","message":"token 错误"}` | 失败即断开 |
| 手机 → PC | `{"id":"r1","type":"message","content":"...","files":[{"filename":"a.txt","data":"<base64>","text":"说明"}]}` | 发一条消息 |
| PC → 手机 | `{"type":"ack","id":"r1"}` | 已接收 |
| PC → 手机 | `{"type":"delta","id":"r1","delta":"..."}` | 正文增量 |
| PC → 手机 | `{"type":"thinking","id":"r1","delta":"..."}` | 思考增量 |
| PC → 手机 | `{"type":"tool","id":"r1","tool":"...","args":"...","status":"calling\|success\|error","result":"..."}` | 工具调用事件 |
| PC → 手机 | `{"type":"notice","id":"r1","level":"warn","message":"..."}` | 提示（截断、文件保存失败等） |
| PC → 手机 | `{"type":"done","id":"r1","content":"完整回答"}` | 本轮结束 |
| PC → 手机 | `{"type":"error","id":"r1","message":"..."}` | 出错或忙 |
| 手机 → PC | `{"type":"cancel","id":"r1"}` | 取消当前消息（轮间生效） |
| 手机 → PC | `{"type":"status"}` → `{"type":"status_result","busy":false,"clients":1,"version":"..."}` | 查询状态 |
| 手机 → PC | `{"type":"ping"}` → `{"type":"pong"}` | 心跳 |

约束：

- 同一时刻只处理**一条**消息；PC 忙时新消息直接回 `error`（「PC 端正在处理上一条消息…」），不排队
- `done` 帧是在忙锁释放之后才发的，收到 `done` 立刻发下一条不会撞忙
- 单帧上限 64MB；手机端单次上传 base64 上限约 3MB（对应约 2MB 文件）
- 上传文件落到 PC 的 `clawli_files/` 目录（与旧通道同目录，文件名带时间戳+随机前缀防重名/防穿越）；≤64KB 的文本文件会内联进 prompt，图片只给路径，其余二进制只给路径+大小

## 五、安全

- 用 token（≥ 8 字符）认证，不是明文密码；`/remote status` 只显示已连接数，不显示 token
- 仅监听局域网；不要把这个端口映射到公网
- 每次 `send_message` 都会带一行 `[此消息由 Operit2 手机端通过 Lix Bridge 发送]`，电脑端 AI 能区分来源
- 手机端插件里 token 存在环境变量配置里；不想写死也可以每次调用传参

## 六、开发与构建

```bash
cd integrations/operit2_lix_bridge
python scripts/fetch_types.py   # 拉取官方类型声明到 types/v201/（不入库）
npm install                     # 安装 typescript
npm run build                   # 编译 src/lix_bridge.ts → dist/lix_bridge.js
```

目录：

```
integrations/operit2_lix_bridge/
├── src/lix_bridge.ts          # 唯一源码（含 METADATA + 4 个导出函数）
├── dist/lix_bridge.js         # 编译产物 = 要导入 Operit2 的单文件脚本包
├── scripts/fetch_types.py     # 拉取官方 v2.0.1 类型声明
├── test/e2e_node.mjs          # Node 里 mock Operit2 宿主，跑真实协议
├── test/run_e2e.py            # 起真实 Python BridgeServer + 跑 e2e_node.mjs
├── package.json / tsconfig.json
```

联调（在工程根）：

```bash
python integrations/operit2_lix_bridge/test/run_e2e.py
python -m pytest tests/test_bridge_server.py -q
```

## 七、发布到 Operit 市场

成品只有 `dist/lix_bridge.js` 一个文件。市场提交走 `OperitScriptMarket` 仓库的 issue 模板，在正文里带一段元数据块（`<!-- operit-market-json: {...} -->`），关键字段：

| 字段 | 值 |
|------|-----|
| `type` | `"script"` |
| `name` | `"lix_bridge"` |
| `version` | 插件版本，如 `"1.0.0"` |
| `downloadUrl` | 指向 `dist/lix_bridge.js` 的直链（本仓库 Release 资产或 raw 链接） |
| `sha256` | 该文件 SHA-256（市场会比对，改文件必须同步改） |
| `apiVersion` | `"2.0.1"` |
| `category` | `"Development"` |

计算校验值：

```bash
sha256sum integrations/operit2_lix_bridge/dist/lix_bridge.js
```

更新时改 `version`、重新算 `sha256`、提新 issue。

## 八、已知限制

- 手机和电脑必须在同一局域网（没有走公网中继；旧通道的 `/remote proxy` 不适用于本协议）
- 单条消息串行处理，不支持多轮并发
- 取消是「轮间生效」：正在生成的那一段会先收完，不会立刻掐断
- 文件上传单次约 2MB 上限（受 Operit2 单帧 4MiB 发送上限约束）
- 依赖 Operit2 的 `Tools.Net.webSocket`（API 2.0.0 起提供），旧版 Operit 1.x 不支持
