# Lix CLI × FrontierHarness Eval v1.1 部署包

把 Lix CLI 作为自定义 harness 跑进 [FrontierHarness Eval v1.1](https://frontierharness.org/leaderboard/v1.1/)
（Harbor + Runta runtime，22 配置 × 5 模型 × 62 任务 × 4 次 = 27,280 trials）。

官方榜没有第三方提交流程，只能自测；结果与官方榜可比的条件：pin 数据集 `@v1.1.0`、
用五个 Baseten 模型之一、effort=max / 131072 输出 token、每 trial 新 runtime + 32GB 盘、每任务 4 次。

## 包内容

```
deploy/frontierharness/
├── adapters/command_agent.py    Harbor CommandAgent 原样副本（上游已有，此处留档）
├── lix-agent.json               Lix 的 agent 条目（install / run / env）
├── jobs/lix-cli-9.4.0.tar.gz    部署包（由 build_lix_package.py 生成）
├── build_lix_package.py         打 tarball
└── merge_into_suite.py          把 lix-agent.json 合并进上游 suite
```

`lix-agent.json` 的约定：

- `import_path`: `adapters.command_agent:CommandAgent`（上游 `adapters/command_agent.py`）。
- `env`: `LIX_MODEL={alias}`、`LIX_MAX_INPUT=1048576`、`LIX_MAX_OUTPUT=131072`。
  suite 的 `agent_defaults.env` 里已有 `OPENAI_API_KEY=${PROVIDER_STUB_KEY}` 和
  `OPENAI_BASE_URL=http://127.0.0.1:4011/v1`，由 Harbor 以 scoped env 注入到 agent 的
  exec 环境，Lix 的 `config.env_model_entry()` 会读 `LIX_MODEL` / `OPENAI_BASE_URL` /
  `OPENAI_API_KEY` 拼出模型条目，无需任何 config.json。
- `install`: root 执行。装 python3/pip（若无）、解包到 `/opt/lix`、`pip install --target
  /opt/lix/vendor -r requirements-core.txt`、写 `/usr/local/bin/lix` 包装脚本、最后自检
  `import lix_core` 与 `AICLI` 可导入（打印版本）。
- `run`: agent 用户执行。设置 `LIX_HEADLESS=1`、`LIX_DATA_DIR=$STATE/lix-data`、
  `LIX_CONFIG_FILE=$STATE/lix-config.json`、`LIX_LOG_FILE=$STATE/lix-data/lix_cli.log`
  （都在可写的 `/tmp/harness` 下，每个 trial 一份日志，不再共用 `/tmp/lix_cli.log`），然后
  `lix --safe off --quiet`。任务文本由 Harbor 写进 `$INSTRUCTION_FILE`，Lix 的
  `main()` 在没有 `--prompt` 时读它。
- 轮次：`process_conversation` 默认**不限**工具循环轮次（模型给最终回答即结束）；
  只有显式传 `--max-loops N` 才封顶。

## 本地准备（在 lix-cli 工程根）

```bash
python deploy/frontierharness/build_lix_package.py
# -> deploy/frontierharness/jobs/lix-cli-9.4.0.tar.gz
```

版本号取自 `lix_core/constants.py` 的 `VERSION`；升级版本后要同步改 `lix-agent.json`
里的 `version` 和 `uploads` 的源文件名。

## 远端准备（在跑评测的机器上）

```bash
git clone https://github.com/frontier-harness-eval/eval.git ~/frontier-harness-eval
cd ~/frontier-harness-eval

# 1. 部署包与 suite 合并
mkdir -p jobs
cp <lix-cli>/deploy/frontierharness/jobs/lix-cli-9.4.0.tar.gz jobs/
python3 <lix-cli>/deploy/frontierharness/merge_into_suite.py --repo ~/frontier-harness-eval
python3 <lix-cli>/deploy/frontierharness/merge_into_suite.py --repo ~/frontier-harness-eval --check

# 2. 安装 Harbor + Runta
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install "harbor[runta]"
npm install -g @runta/runta-cli     # 需要 Node；Runta CLI 没有 Windows 版，评测机必须 Linux/macOS
runta login
export RUNTA_CONFIG=~/.config/runta/config.toml

# 3. 依赖与密钥
uv sync --locked
export RUNTA_MODEL_PROVIDER=<runta-baseten-provider-id>
export PROVIDER_STUB_KEY=<any-non-secret-placeholder>

# 4. 冒烟（只跑 1 个模型 1 个任务 1 次，先 --dry-run 校验配置）
uv run python scripts/run_baseten_eval.py --model kimi-k3 --tasks '*/fix-git' --attempts 1 --dry-run
uv run python scripts/run_baseten_eval.py --model kimi-k3 --tasks '*/fix-git' --attempts 1
harbor view jobs

# 5. 正式跑（默认 5 个模型；每个模型 23 个 harness 含 Lix）
uv run python scripts/run_baseten_eval.py
```

## 注意

- **数据集版本必须写成 `ref` 而不是 `version`**：`uv.lock` 锁的 harbor 0.24.0 在
  `_get_package_task_configs` 里用 `self.name@(self.ref or 'latest')` 取版本，`version`
  字段被忽略，会静默回退到 `latest`——那是只有 20 个 task 的旧快照（`terminal-bench-science/*`），
  不是 v1.1.0 的 62 个。`merge_into_suite.py` 合并时会把 `datasets[].version` 自动改写成
  `ref`；改完 dry-run 应显示 62 任务（`--attempts 1` 时 21 harnesses × 62 = 1302 trial，
  不加 `--attempts` 时 21 × 62 × 4 = 5208）。

- `run` 脚本里 `lix --safe off` 是**必须的**：非交互（无 TTY）下 `safety.py` 对写/执行类
  工具 fail-closed（`_ask_user_confirm` 报「无 TTY」），评测任务要能改文件、跑命令，
  只能显式关掉确认（unrestricted）。Lix 的安全层在 headless 下只影响确认，不阻止
  任何工具调用；被拒时工具结果里会写明原因，模型能看到。
- 退出码：Lix `run_headless` 返回 0 / 1（API 失败、配置缺失、模型返回错误文案）/
  130（中断）。错误判定覆盖 openai_chat 内联文案与各协议适配器的 `describe_error`
  文案（`anthropic: 认证失败（401）`、`openai_responses: HTTP 500 — …` 等）。
  `CommandAgent._exec` 对非零返回会抛 `NonZeroAgentExitCodeError`，Harbor 记为
  agent 执行错误（infra 类，可重跑不计分），不是任务失败。工具自身失败（参数错、
  被安全层拒绝等）不算退出码失败，只记日志、回执给模型继续。
- `install` 阶段要联网装 pip 包（`apt-get` / `pip` / `get-pip.py`）。Runta runtime 一般
  有外网；如果环境无外网，需要把 `/opt/lix/vendor` 预打进去（见
  `pip install --target ... --platform manylinux2014_x86_64`）。
- `LIX_MAX_INPUT=1048576` 让 Lix 的上下文压缩阈值（0.9 × max_input）不触发；
  `LIX_MAX_OUTPUT=131072` 与 Runta 代理的下发上限一致（代理自己也会强制）。
- `--quiet` 关掉横幅，`LIX_HEADLESS=1` 关掉进程保护（单实例锁/看门狗/SIGTERM handler）、
  桌面通知、工具加载提示，保证 256 并发 trial 不互相踢、stdout 干净。
- 只测 Lix 一个 harness 时，可以临时把 `suites/baseten-eval.json` 的 `agents` 缩成只有
  lix 条目（备份后改），跑完恢复；不要提交到上游。
