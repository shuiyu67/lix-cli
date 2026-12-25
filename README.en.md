<h1 align="center">Lix CLI</h1>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <img src="assets/brand/logo-light.svg" width="240" alt="Lix CLI logo">
  </picture>
</p>
<p align="center">
  <strong>AI Programming Assistant — Code Editing · Git · Browser Automation · Multi-Agent</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-9.4.0-blue" alt="version">
  <img src="https://img.shields.io/badge/python-3.10+-green" alt="python">
  <img src="https://img.shields.io/badge/license-MIT-orange" alt="license">
  <img src="https://img.shields.io/badge/tests-627%20passed-brightgreen" alt="tests">
</p>

---

##  Features

-  **Dual AI Engines** — Ollama local + OpenAI compatible (DeepSeek, Grok, SiliconFlow, etc.)
-  **Code Editing & Search** — Precise replace, batch edit, symbol extraction, regex search
-  **Git Integration** — Full Git operations + workflow automation
-  **Browser Automation** — Playwright-driven, navigate/interact/screenshot/JS execution
-  **Sub-Agent System** — Multi-agent parallel collaboration with task delegation
-  **Unified Safety** — AI risk analysis + 3-mode switching (Normal/Manual/Unrestricted)
-  **15 Plugins, 141 Operations** — Code, Git, browser, engineering, file management, etc.
-  **113 Automated Tests** — pytest coverage for all plugins and core modules

##  Quick Start

```bash
git clone https://gitee.com/shuiyu1123/lix-cli.git
cd lix-cli
pip install -r requirements.txt
python ai_cli.py
```

### Headless mode (evaluation / containers / CI)

For non-interactive runs there is a one-shot entry that never reads stdin and never enters the TUI loop:

```bash
export LIX_BASE_URL=http://127.0.0.1:4011/v1   # or OPENAI_BASE_URL
export LIX_API_KEY=sk-...                      # or OPENAI_API_KEY
export LIX_MODEL=kimi-k3                       # or OPENAI_MODEL
python ai_cli.py --prompt "fix the failing test" --safe off --quiet
```

- `--prompt/-p` or `--prompt-file`, or the `INSTRUCTION_FILE` env var (Harbor's convention)
- `--safe off|normal|manual` — `normal` (default) asks before writes/commands and fails closed without a TTY; pass `--safe off` to let tools run unattended
- `--model` overrides the model, `--max-loops N` optionally caps the tool-call loop (unlimited by default; `<= 0` means unlimited), `--quiet` hides the banner
- Exit code: 0 = success, 1 = API/config failure (401/404/429/5xx, connection error, missing base_url, protocol adapter errors, ESC cancel), 130 = interrupted
- Log file: `LIX_DATA_DIR/lix_cli.log` (override with `LIX_LOG_FILE`); in headless mode logs stay off stderr and only the error itself is printed
- Extra env: `LIX_DATA_DIR`, `LIX_CONFIG_FILE`, `LIX_LOG_FILE`, `LIX_MAX_INPUT`, `LIX_MAX_OUTPUT`, `LIX_THINKING_EFFORT`, `LIX_PROTOCOL`
- Minimal dependency set for Linux/containers: `pip install -r requirements-core.txt`

##  AI Engines

| Engine | Type | Description |
|--------|------|-------------|
| `ollama` | Local | Ollama local models, no API key needed |
| `openai` | Cloud/Local | OpenAI compatible: DeepSeek, Grok, SiliconFlow, local vLLM |

##  Plugins (15)

### Core Productivity

| Plugin | Ops | Description |
|--------|-----|-------------|
| `code_editor` | 23 | Code editing + search. replace/batch/find/regex/symbols/imports/callers/todo |
| `git_tools` | 20 | Git. status/diff/log/commit/branch + smart-commit/changelog/contributors |
| `cmd_executor` | 1 | Shell commands. Cross-platform, timeout, danger blocking |
| `file_manager` | 11 | File system. list/read/write/copy/move/delete/search/info/mkdir |
| `auto_engineer` | 16 | Engineering. lint/format/test/build/deps + complexity/security/metrics |
| `task_manager` | 7 | Task tracking. add/list/complete/delete/clear with JSON persistence |

### Advanced

| Plugin | Ops | Description |
|--------|-----|-------------|
| `sub_agent` | 8 | Sub-Agent system. spawn/list/status/result/send/kill, parallel collaboration |
| `browser_auto` | 31 | Browser automation. navigate/click/fill/screenshot/JS/PDF/cookies |
| `tool_search` | — | Tool discovery. Search available plugins by keyword |

### Utilities

| Plugin | Description |
|--------|-------------|
| `network_tools` | ping/get/status/headers/ip |
| `ai_search` | AI search via jina.ai + web content extraction |
| `frontend_tester` | HTML/CSS/JS syntax check, responsive validation |
| `speech_recognition` | Voice recording + speech-to-text |
| `audio_player` | Audio playback |
| `send_image` | Send images to phone (Clawli mode) |

##  Remote Bridge (Operit2 on phone)

Connect Operit2 on your phone to Lix CLI on the PC over LAN WebSocket:

```bash
/remote bridge my-secret-token   # start Lix Bridge (default port 9080, token >= 8 chars)
/remote status                    # show bridge + legacy Clawli status
/remote stop                      # stop both
/remote ip                        # show LAN IP
```

Install `integrations/operit2_lix_bridge/dist/lix_bridge.js` (single-file script
package, Operit2 ToolPkg API 2.0.1) in Operit2, then set `LIX_BRIDGE_HOST`,
`LIX_BRIDGE_PORT`, `LIX_BRIDGE_TOKEN` in its env config. Tools:
`send_message` (streams answer deltas + tool-call status), `send_file`,
`check_status`, `usage_guide`. See
[integrations/operit2_lix_bridge/README.md](integrations/operit2_lix_bridge/README.md).

The legacy Clawli channel (`/remote start`) keeps working alongside it.

##  Safety

Three modes (`/safe` to switch):

| Mode | Icon | Behavior |
|------|------|----------|
| **Normal** (default) |  | AI analyzes risk, confirms only when risk detected |
| **Manual** |  | All commands require user confirmation |
| **Unrestricted** |  | Execute directly, no checking |

##  Testing

```bash
python -m pytest tests/ -v   # 113 tests
```

##  License

[MIT License](LICENSE)
