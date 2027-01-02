"""持续模式（Persistent Mode，Codex Persistent 风格 harness 通用实现）测试。"""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lix_core import persistent_mode as pm
from lix_core.cli_core import AICLI, _parse_cli_args
from lix_core.minimal_tools import SHELL_TOOL_NAME, EDITOR_TOOL_NAME


@pytest.fixture(autouse=True)
def _clean_persistent_env(monkeypatch, tmp_path):
    for k in ("LIX_PERSISTENT", "LIX_PROFILE", "LIX_GOAL", "LIX_PERSISTENT_BUDGET",
              "LIX_PERSISTENT_MAX_TOKENS", "LIX_SYSTEM_PROMPT", "LIX_MINIMAL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LIX_PERSISTENT_STATE", str(tmp_path / "pstate.json"))
    monkeypatch.setattr(sys, "argv", ["ai_cli.py"])
    yield


def _text_resp(text, total_tokens=None):
    r = {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}
    if total_tokens is not None:
        r["usage"] = {"prompt_tokens": int(total_tokens * 0.6),
                      "completion_tokens": total_tokens - int(total_tokens * 0.6),
                      "total_tokens": total_tokens}
    return r


def _fc_resp(calls):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": cid, "type": "function",
                        "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}}
                       for cid, n, a in calls],
    }, "finish_reason": "tool_calls"}]}


def _make_light_cli(tmp_path):
    """构造绕过重型插件初始化的 AICLI 轻量实例，跑真 process_conversation 逻辑。"""
    cli = AICLI.__new__(AICLI)
    cli.shared_conversation_history = []
    cli.headless = True
    cli.plan_mode = False
    cli.max_loops = None
    cli._tui_cancel = None
    cli.tui_output_callback = None
    cli.tui_stage_callback = None
    cli.memory_manager = None
    cli.current_engine = None
    cli._outs = []
    cli._recorded = []

    class _FakeLm:
        tools = [{"name": "cmd_executor"}, {"name": EDITOR_TOOL_NAME}]
        def get_tool_by_name(self, name):
            return None

    cli.liugin_manager = _FakeLm()
    cli._output = lambda msg: cli._outs.append(str(msg))
    cli._record = lambda content, is_continue=False: (
        cli._recorded.append(str(content)),
        cli.shared_conversation_history.append({"role": "assistant", "content": content}),
    )
    cli._set_shared_conversation_history = lambda: None
    cli.get_liugin_usage_prompts = lambda: ""
    cli._process_code_blocks = lambda s: s
    cli._maybe_warn_truncated = lambda: None
    cli._headless_error_text = lambda s: ""  # 测试假模型输出不含 API 错误
    cli.liugin_commands = {}
    return cli


# ── 1. 时长与预算解析 ──

@pytest.mark.parametrize("text,expected", [
    ("30m", 1800), ("1.5h", 5400), ("90s", 90), ("45分钟", 2700), ("2小时", 7200),
    ("半小时", 1800), ("半个小时", 1800), ("一小时", 3600), ("2小时30分钟", 9000), ("1h30m", 5400),
])
def test_parse_duration_valid(text, expected):
    assert pm.parse_duration(text) == float(expected)


@pytest.mark.parametrize("bad", ["", None, "abc", "30", "2h 后开会", "版本1.5h"])
def test_parse_duration_invalid(bad):
    # 注意："2h 后开会" 前面能匹配到 2h 但尾巴有非连接词 → None
    assert pm.parse_duration(bad) is None


def test_parse_budget_spec_extracts_goal_and_tokens():
    b, tok, rest = pm.parse_budget_spec("2h 修复登录流程并跑通测试")
    assert b == 7200 and tok == 0 and rest == "修复登录流程并跑通测试"
    b, tok, rest = pm.parse_budget_spec("30m token=50w 迁移数据库")
    assert b == 1800 and tok == 500000 and rest == "迁移数据库"
    b, tok, rest = pm.parse_budget_spec("token=20w 只做目标")
    assert b is None and tok == 200000 and rest == "只做目标"
    # 目标正文里非开头的「300秒超时」不应被当成预算
    b, tok, rest = pm.parse_budget_spec("修复接口在300秒内超时的问题")
    assert b is None and "300" in rest


# ── 2. 状态与工具契约 ──

def test_goal_state_save_load_and_budget(monkeypatch, tmp_path):
    st = pm.PersistentGoal()
    st.enable(goal="修好测试", budget_seconds=600, max_tokens=1000)
    assert st.is_running()
    assert 590 < st.remaining_seconds() <= 600
    assert st.budget_exceeded() is None

    st2 = pm.PersistentGoal()
    assert st2.load()
    assert st2.goal == "修好测试" and st2.max_tokens == 1000 and st2.budget_seconds == 600

    st.record_usage(total_tokens=1200)
    assert st.budget_exceeded() == "tokens"
    assert st.stop_reason == "budget_tokens" and not st.active

    st.enable(goal="时间测试", budget_seconds=1, max_tokens=0)
    st.deadline_ts = time.time() - 1
    assert st.budget_exceeded() == "time"
    assert st.stop_reason == "budget_time" and not st.active


def test_goal_tool_complete_requires_evidence_and_block_rest():
    st = pm.PersistentGoal()
    st.enable(goal="g", budget_seconds=3600)

    r = pm.build_goal_tool_result(st, {"action": "complete", "summary": "没证据先交卷"})
    assert "未标记完成" in r and not st.completed

    r = pm.build_goal_tool_result(st, {"action": "complete", "evidence": "pytest 12 passed", "summary": "修好"})
    assert "已标记为完成" in r and st.completed and not st.active
    assert st.stop_reason == "completed"

    st.enable(goal="g2", budget_seconds=3600)
    r = pm.build_goal_tool_result(st, {"action": "rest", "seconds": 2})
    assert "Resting" in r and st.pending_rest == pm.MIN_REST_SECONDS  # 小于 5s 钳到 5s
    r = pm.build_goal_tool_result(st, {"action": "block", "reason": "需要生产数据库密码"})
    assert "暂停" in r and st.paused and "数据库密码" in st.block_reason and st.pending_rest == 0


def test_prompts_contain_codex_anchor_and_deadline():
    st = pm.PersistentGoal()
    st.enable(goal="迁移到 TS 且 npm test 通过", budget_seconds=3600)
    block = pm.build_persistent_system_block(st)
    assert "You are now in persistent mode for this session." in block
    assert "迁移到 TS 且 npm test 通过" in block and "UTC" in block
    assert "goal" in block and "complete" in block and "evidence" in block
    assert "安全" in block and "权限" in block
    cont = pm.continuation_prompt(st)
    assert "自动续跑 #1" in cont and st.continuations == 1


# ── 3. 轻量主循环集成（真 process_conversation）──

def _drive_script(cli, responses, prompt="完成任务"):
    it = iter(responses)
    cli._generate_response_with_animation = lambda *a, **kw: next(it)
    cli.process_conversation(prompt)


def test_loop_continues_past_premature_stop_and_stops_on_complete_tag(tmp_path):
    cli = _make_light_cli(tmp_path)
    p = cli._get_persistent()
    p.enable(goal="把事做完并验证", budget_seconds=600)

    _drive_script(cli, [
        "我先说个思路，差不多了。",                       # 提前交卷：普通循环这里直接退出
        "已经继续推进了一步，但还没验证完。",              # 继续触发持续续跑
        "全部做完并跑过验证了。\n<goal_complete>",        # 无 FC 时显式完成标记
        "不应再被请求到",
    ])
    assert len(cli._recorded) == 3
    assert "<goal_complete>" not in cli._recorded[-1]
    assert p.completed and p.continuations >= 1
    # 历史里存在 harness 注入的续跑 user 消息
    users = [m["content"] for m in cli.shared_conversation_history if m.get("role") == "user"]
    assert any("持续模式自动续跑" in u for u in users)


def test_loop_plan_mode_disables_persistent(tmp_path):
    cli = _make_light_cli(tmp_path)
    cli.plan_mode = True
    p = cli._get_persistent()
    p.enable(goal="只规划", budget_seconds=600)
    assert cli._persistent_system_block() == ""
    assert cli._ensure_persistent_for_turn("只做计划") is None
    _drive_script(cli, ["## 实施计划\n1. 改 A", "不应出现"])
    assert len(cli._recorded) == 1 and not p.completed


def test_goal_fc_tool_execution_and_rest_wakeup(tmp_path):
    cli = _make_light_cli(tmp_path)
    cli.enable_persistent(goal="测试 goal 工具", budget_seconds=600)
    assert cli._execute_tool_by_name("goal", {"action": "complete", "evidence": ""}).startswith("[未标记完成]")
    r = cli._execute_tool_by_name("goal", {"action": "rest", "seconds": 10})
    assert "Resting" in r
    p = cli._get_persistent()
    p.pending_rest = 0.6  # 单测里直接缩短睡眠，验证 _run_persistent_rest 真实等待与唤醒提示
    stages = []
    cli.tui_stage_callback = lambda s: stages.append(s)
    slept = cli._run_persistent_rest(p)
    assert slept >= 0.5 and p.pending_rest == 0
    assert any("Resting" in (s or "") for s in stages)
    block = cli._persistent_system_block()
    assert "Resting 结束" in block
    # 提示只消费一次，不无限残留
    assert "Resting 结束" not in cli._persistent_system_block()


def test_fc_schema_includes_goal_only_when_persistent(tmp_path, monkeypatch):
    cli = _make_light_cli(tmp_path)
    class _Eng:
        def _fc_supported(self):
            return True
    cli.current_engine = _Eng()

    import lix_core.fc_tools as fct
    base = [{"type": "function", "function": {"name": "real_tool", "description": "d", "parameters": {}}}]
    monkeypatch.setattr(fct, "mcp_to_openai_tools", lambda pmgr: list(base))

    names = [t["function"]["name"] for t in cli._build_fc_tools("hi")]
    assert names == ["real_tool"]

    cli.enable_persistent(goal="带目标", budget_seconds=600)
    names = [t["function"]["name"] for t in cli._build_fc_tools("hi")]
    assert names == ["real_tool", "goal"]
    cli.handle_persistent_slash("off")
    names = [t["function"]["name"] for t in cli._build_fc_tools("hi")]
    assert names == ["real_tool"]


def test_persistent_command_budget_prompt_and_toggle(tmp_path, monkeypatch, capsys):
    cli = _make_light_cli(tmp_path)
    # 非交互 stdin 不弹 input，直接用默认 2h
    b, tok = cli.prompt_budget_input()
    assert b == 7200 and tok == 0

    cli.handle_persistent_slash("30m")
    assert cli._get_persistent().active and cli._get_persistent().budget_seconds == 1800
    cli.handle_persistent_slash("")  # 无参 toggle 关闭
    assert not cli._get_persistent().active
    cli.handle_persistent_slash("off")

    # 交互态 input 分支：monkeypatch isatty=True 与内置 input
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "45m token=100w")
    b, tok = cli.prompt_budget_input()
    assert b == 2700 and tok == 1000000


def test_cli_args_persistent_flags():
    opts = _parse_cli_args(["--persistent", "--goal", "修完 bug", "--persistent-budget", "1.5h",
                            "--persistent-max-tokens", "500000", "-p", "任务"])
    assert opts.persistent and opts.goal == "修完 bug"
    assert opts.persistent_budget == "1.5h" and opts.persistent_max_tokens == 500000


@pytest.mark.skipif(sys.platform != "win32", reason="WMI 查询仅存在于 Windows platform 实现")
def test_env_context_text_never_calls_wmi_on_windows(monkeypatch):
    import platform
    from lix_core import cli_core as cc
    monkeypatch.setattr(cc, "_ENV_OS_CACHE", None)

    def _boom(*a, **kw):
        raise RuntimeError("不应触发 platform.uname/system/release（会走 WMI）")

    monkeypatch.setattr(platform, "uname", _boom)
    monkeypatch.setattr(platform, "system", _boom)
    txt = cc._env_context_text()
    assert "操作系统: Windows" in txt and "工作目录" in txt


# ── 4. 真子进程 headless 端到端（起本地假 OpenAI FC 服务）──

def _run_fake_server(script, default_tokens=None):
    bodies = []
    idx = [0]

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            bodies.append(json.loads(raw.decode("utf-8")))
            i = min(idx[0], len(script) - 1)
            idx[0] += 1
            payload = script[i] if isinstance(script[i], dict) else script[i]()
            if default_tokens is not None and "usage" not in payload:
                payload = dict(payload)
                payload["usage"] = {"prompt_tokens": int(default_tokens * 0.6),
                                    "completion_tokens": default_tokens - int(default_tokens * 0.6),
                                    "total_tokens": default_tokens}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, bodies


def _sub_env(tmp_path, port):
    env = os.environ.copy()
    env.update({
        "LIX_BASE_URL": f"http://127.0.0.1:{port}/v1",
        "LIX_API_KEY": "sk-test-persistent",
        "LIX_MODEL": "fake-persistent-model",
        "LIX_CONFIG_FILE": str(tmp_path / "config.json"),
        "LIX_DATA_DIR": str(tmp_path / "data"),
        "LIX_PERSISTENT_STATE": str(tmp_path / "pstate.json"),
        "LIX_HEADLESS": "1",
    })
    for k in ("LIX_MINIMAL", "LIX_PROFILE", "LIX_PERSISTENT", "LIX_GOAL",
              "LIX_PERSISTENT_BUDGET", "LIX_PERSISTENT_MAX_TOKENS"):
        env.pop(k, None)
    return env


def test_e2e_persistent_minimal_combo_full_loop(tmp_path):
    work = tmp_path / "ws"
    work.mkdir()
    target = str(work / "made_by_persistent.txt")
    read_cmd = f'(Get-Content "{target}" -Raw)' if os.name == "nt" else f'cat "{target}"'

    script = [
        # 1. 提前交卷（普通模式在这里就退出了）
        _text_resp("我觉得差不多可以了，先汇报进度。"),
        # 2. 被续跑后真正写文件
        _fc_resp([("c1", EDITOR_TOOL_NAME, {"command": "create", "path": target, "file_text": "PERSISTENT_OK\n"})]),
        # 3. 试图不带证据调 complete → 被拒绝
        _fc_resp([("c2", "goal", {"action": "complete", "summary": "直接交卷"})]),
        # 4. 真实运行读取验证
        _fc_resp([("c3", SHELL_TOOL_NAME, {"command": read_cmd})]),
        # 5. 带真实验证证据 complete
        _fc_resp([("c4", "goal", {"action": "complete", "evidence": f"读取 {target} 返回 PERSISTENT_OK", "summary": "已创建并验证文件"})]),
        # 6. 最终交付总结（不再调用工具 → 正常收尾）
        _text_resp("FINAL_PERSISTENT_DONE 已创建并验证文件。"),
    ]
    srv, bodies = _run_fake_server(script)
    port = srv.server_address[1]
    env = _sub_env(tmp_path, port)
    try:
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "ai_cli.py"),
             "--minimal", "--persistent", "--persistent-budget", "30m",
             "--safe", "off", "-p", "创建文件并验证后结束"],
            cwd=str(work), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
    finally:
        srv.shutdown()
        srv.server_close()

    assert p.returncode == 0, f"stdout={p.stdout[-2000:]}\nstderr={p.stderr[-2000:]}"
    assert len(bodies) == 6, f"预期 6 次模型请求，实际 {len(bodies)}"
    assert os.path.isfile(target) and open(target, encoding="utf-8").read() == "PERSISTENT_OK\n"
    assert "FINAL_PERSISTENT_DONE" in p.stdout

    # 极简 + 持续叠加：未完成阶段恰好下发 2 个极简工具 + 1 个 goal 控制工具；提示词一句话 + 持续契约。
    # 最后一次请求发生在 goal complete 之后（目标已达成，只写总结），不再下发 goal 属预期行为。
    expected_tools = sorted([SHELL_TOOL_NAME, EDITOR_TOOL_NAME, "goal"])
    for b in bodies[:-1]:
        tnames = sorted(t["function"]["name"] for t in (b.get("tools") or []))
        assert tnames == expected_tools, f"工具集不对: {tnames}"
        sys_txt = "\n".join(str(m["content"]) for m in b["messages"] if m.get("role") == "system")
        assert "You are a helpful software engineer assistant." in sys_txt
        assert "You are now in persistent mode for this session." in sys_txt

    # 第二次请求里应包含续跑 user 消息；后续请求应看到 evidence 拒绝回执
    all_msgs_txt = "\n".join(str(m.get("content")) for m in bodies[2]["messages"])
    assert "持续模式自动续跑" in all_msgs_txt
    all_msgs_txt5 = "\n".join(str(m.get("content")) for m in bodies[4]["messages"])
    assert "未标记完成" in all_msgs_txt5

    saved = json.loads(open(str(tmp_path / "pstate.json"), encoding="utf-8").read())
    assert saved["completed"] is True and saved["stop_reason"] == "completed"


def test_e2e_persistent_token_budget_hard_cap(tmp_path):
    srv, bodies = _run_fake_server(
        [_text_resp("阶段性进展：还在处理中，未完成，继续干。")], default_tokens=100,
    )
    port = srv.server_address[1]
    env = _sub_env(tmp_path, port)
    start = time.time()
    try:
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "ai_cli.py"),
             "--persistent", "--persistent-max-tokens", "250", "--safe", "off", "-p", "长跑任务"],
            cwd=str(tmp_path), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    finally:
        srv.shutdown()
        srv.server_close()

    assert p.returncode == 0, f"stdout={p.stdout[-1500:]}\nstderr={p.stderr[-1500:]}"
    # 每次 100 tokens：第 3 次后累计 300 >= 250 触发硬顶；即使脚本回放最后一项也不会继续
    assert len(bodies) == 3, f"token 硬顶未生效，请求了 {len(bodies)} 次"
    assert time.time() - start < 40
    saved = json.loads(open(str(tmp_path / "pstate.json"), encoding="utf-8").read())
    assert saved["stop_reason"] == "budget_tokens" and saved["used_tokens"] >= 250


def test_e2e_persistent_env_flag_defaults_2h_and_tag_stop(tmp_path):
    script = [
        _text_resp("只完成了一半，继续。"),
        _text_resp("PERSISTENT_ENV_OK 已全部完成并通过检查。\n<goal_complete>"),
    ]
    srv, bodies = _run_fake_server(script)
    port = srv.server_address[1]
    env = _sub_env(tmp_path, port)
    env["LIX_PERSISTENT"] = "1"  # 不加 CLI 参数，模拟评测 harness 直接注环境变量
    try:
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "ai_cli.py"), "--safe", "off", "-p", "跑一个长任务"],
            cwd=str(tmp_path), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    finally:
        srv.shutdown()
        srv.server_close()

    assert p.returncode == 0, f"stdout={p.stdout[-1500:]}\nstderr={p.stderr[-1500:]}"
    assert len(bodies) == 2, f"第一次普通停顿未触发续跑或 tag 收尾失效，共 {len(bodies)} 次"
    assert "PERSISTENT_ENV_OK" in p.stdout and "<goal_complete>" not in p.stdout
    saved = json.loads(open(str(tmp_path / "pstate.json"), encoding="utf-8").read())
    assert saved["budget_seconds"] == 7200 and saved["completed"] is True
