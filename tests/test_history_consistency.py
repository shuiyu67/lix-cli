"""历史记录写入一致性回归。

旧实现两处问题：
1. `_generate_response_with_animation` 无条件把「原始响应」append 进历史，
   而 FC 响应是一段 {"_fc": true, ...} 的 JSON —— 于是同一轮出现两条 assistant
   （原始 JSON + 规范化的 tool_calls），历史条目翻倍、token 近翻倍。
2. 历史里留着 `{"_fc": true, ...}` 会让模型模仿「输出 JSON 就当执行」。

本测试断言：一轮 = 一条 assistant；历史里不存在 `_fc` 原始 JSON。
"""
import json
import os
import sys
import tempfile

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class _FakeEngine:
    """首轮 FC 建文件，次轮收尾。"""

    def __init__(self):
        self.calls = 0
        self.fp = ""

    @property
    def name(self):
        return "fake"

    def _fc_supported(self):
        return True

    def generate_response(self, user_input, tool_results=None, system_prompt=None, tools=None):
        self.calls += 1
        if self.calls == 1:
            return json.dumps({
                "_fc": True,
                "tool_calls": [{
                    "id": "c1",
                    "name": "code_editor",
                    "tool": "code_editor",
                    "arguments": {"operation": "create", "path": self.fp, "content": "print(1)"},
                }],
            }, ensure_ascii=False)
        return "已完成。"


def _run(capture_cli_branch: bool):
    """capture_cli_branch=True 走非 TUI 分支（旧实现重复写历史的路径）。"""
    from lix_core.cli_core import AICLI
    from lix_core.safety import MODE_UNRESTRICTED, get_safety

    get_safety().set_mode(MODE_UNRESTRICTED)
    cli = AICLI()
    engine = _FakeEngine()
    engine.fp = os.path.join(tempfile.mkdtemp(prefix="hist_"), "demo.py")
    cli.current_engine = engine
    cli.tui_output_callback = None if capture_cli_branch else (lambda *a, **k: None)
    cli.process_conversation("帮我创建一个 python 文件")
    return engine, cli.shared_conversation_history


@pytest.mark.parametrize("cli_branch", [True, False])
def test_one_assistant_entry_per_round(cli_branch, monkeypatch):
    if cli_branch:
        # 非 TTY 时不打印等待提示，避免污染测试输出
        monkeypatch.setattr(sys.stdout, "isatty", lambda: False, raising=False)
    engine, history = _run(cli_branch)
    assistants = [m for m in history if m.get("role") == "assistant"]
    assert engine.calls == 2
    assert len(assistants) == engine.calls, (
        f"一轮应只有一条 assistant，实际 {len(assistants)} 条: "
        f"{[str(m.get('content'))[:40] for m in assistants]}"
    )


@pytest.mark.parametrize("cli_branch", [True, False])
def test_history_has_no_raw_fc_json(cli_branch, monkeypatch):
    if cli_branch:
        monkeypatch.setattr(sys.stdout, "isatty", lambda: False, raising=False)
    _, history = _run(cli_branch)
    for msg in history:
        content = msg.get("content")
        if isinstance(content, str):
            assert "_fc" not in content, f"历史里残留原始 _fc JSON: {content[:120]}"


def test_fc_assistant_entry_keeps_structured_tool_calls():
    _, history = _run(False)
    fc_entries = [m for m in history
                  if m.get("role") == "assistant" and m.get("tool_calls")]
    assert len(fc_entries) == 1
    call = fc_entries[0]["tool_calls"][0]
    assert call["function"]["name"] == "code_editor"
    # arguments 必须是 JSON 字符串（OpenAI 协议要求），不是 dict
    assert isinstance(call["function"]["arguments"], str)
    assert json.loads(call["function"]["arguments"])["operation"] == "create"


def test_tool_message_follows_fc_entry():
    _, history = _run(False)
    roles = [m.get("role") for m in history]
    fc_idx = next(i for i, m in enumerate(history)
                  if m.get("role") == "assistant" and m.get("tool_calls"))
    assert roles[fc_idx + 1] == "tool"
    assert history[fc_idx + 1]["tool_call_id"] == "c1"


# ── 请求体里 user 不该出现两次 ──

def test_user_message_not_duplicated_in_request():
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection("t", {"base_url": "http://x", "model": "m", "api_key": "k"})
    history = [{"role": "user", "content": "建一个文件"}]
    conn.shared_conversation_history = history
    msgs = conn._build_messages_with_history("sys", "建一个文件")
    users = [m for m in msgs if m["role"] == "user"]
    assert len(users) == 1, [m["content"] for m in users]


def test_tool_result_round_does_not_echo_into_user():
    """工具结果只能有一条投递路径。

    旧行为：tool 消息写一次、返回的 "工具执行结果:..." 又被追加成 user，模型读两遍。
    实测第 4 轮读文件回执：tool 148 字 + user 172 字，冗余 86%。
    现约定：历史末条已是 tool 时，回声不再追加成 user；结果仍由 tool 消息承载。
    """
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection("t", {"base_url": "http://x", "model": "m", "api_key": "k"})
    conn.shared_conversation_history = [
        {"role": "user", "content": "建一个文件"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "file_manager", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "已写入"},
    ]
    msgs = conn._build_messages_with_history("sys", "工具执行结果:\n[file_manager]: 已写入")
    # 结果仍然可见（在 tool 消息里），且没有第二条用户消息
    assert msgs[-1]["role"] == "tool"
    assert msgs[-1]["content"] == "已写入"
    echoes = [m for m in msgs if m["role"] == "user" and m["content"].startswith("工具执行结果")]
    assert not echoes, echoes


def test_plain_user_input_after_tool_still_appended():
    """防止修过头：历史末条是 tool，但本轮输入不是工具回声（用户真说话）时，必须照常追加。"""
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection("t", {"base_url": "http://x", "model": "m", "api_key": "k"})
    conn.shared_conversation_history = [
        {"role": "user", "content": "建一个文件"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "file_manager", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "已写入"},
    ]
    msgs = conn._build_messages_with_history("sys", "顺便再看下 x.py 第 3 行")
    assert msgs[-1]["role"] == "user"
    assert "顺便再看下" in msgs[-1]["content"]


# ── 窗口裁剪必须保持协议合法（裸切片会切出孤儿 tool）──

def _protocol_errors(msgs):
    """按 OpenAI 的规则校验：tool 消息必须有前置 assistant.tool_calls 认领。"""
    errs = []
    pending = set()
    for i, m in enumerate(msgs):
        if m["role"] == "assistant" and m.get("tool_calls"):
            pending = {tc["id"] for tc in m["tool_calls"]}
        elif m["role"] == "tool":
            cid = m.get("tool_call_id")
            if cid not in pending:
                errs.append(f"[{i}] 孤儿 tool (id={cid})")
            else:
                pending.discard(cid)
    if len(msgs) > 1 and msgs[0]["role"] == "system" and msgs[1]["role"] == "tool":
        errs.append("[1] system 之后直接就是 tool")
    return errs


def _long_history(rounds=4):
    """每轮 user → assistant(tool_calls) → tool，共 3*rounds 条。"""
    h = []
    for r in range(rounds):
        h.append({"role": "user", "content": f"任务{r}"})
        h.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{r}", "type": "function",
             "function": {"name": "file_manager", "arguments": "{}"}}]})
        h.append({"role": "tool", "tool_call_id": f"c{r}", "content": f"结果{r}"})
    return h


def test_trim_keeps_pairing_when_cut_lands_on_tool():
    from lix_core.model_conn import trim_history_for_window

    h = _long_history(4)                       # 12 条
    w = trim_history_for_window(h, 10)         # 切点落在第 2 轮结尾的 tool 上
    assert len(w) >= 10
    assert w[0]["role"] != "tool", [m["role"] for m in w]
    assert _protocol_errors(w) == []


def test_trim_drops_orphan_tool_without_pairing():
    from lix_core.model_conn import trim_history_for_window

    h = [{"role": "tool", "tool_call_id": "dead", "content": "x"}] * 3 + \
        [{"role": "user", "content": "任务"}]
    w = trim_history_for_window(h, 2)
    assert all(m["role"] != "tool" for m in w), w


def test_trim_preserves_first_user_task():
    from lix_core.model_conn import trim_history_for_window

    # 构造一个除首条外没有 user 的历史：切点怎么落，窗口里都不会自带 user
    h = [{"role": "user", "content": "原始任务再也不能丢"}]
    for r in range(5):
        h.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{r}", "type": "function",
             "function": {"name": "file_manager", "arguments": "{}"}}]})
        h.append({"role": "tool", "tool_call_id": f"c{r}", "content": f"结果{r}"})
    w = trim_history_for_window(h, 4)
    assert _protocol_errors(w) == [], [m["role"] for m in w]
    assert any(m.get("content") == "原始任务再也不能丢" for m in w), \
        "窗口里没有 user 任务时，模型已经不知道自己被要求做什么"


def test_trim_keeps_parallel_tool_calls_answered():
    """一条 assistant 带两个 tool_calls 时，切点落在两条回执中间也不能只留一条。

    OpenAI 要求每个 tool_call 都有对应 tool 消息，缺一条直接 400。旧逻辑只按
    「退到配对起点」找 assistant，不考虑这一组回执有多条。
    """
    from lix_core.model_conn import trim_history_for_window

    h = [{"role": "user", "content": "原始任务"}]
    for r in range(4):
        h.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": f"a{r}", "type": "function",
             "function": {"name": "f", "arguments": "{}"}},
            {"id": f"b{r}", "type": "function",
             "function": {"name": "f", "arguments": "{}"}}]})
        h.append({"role": "tool", "tool_call_id": f"a{r}", "content": "ra"})
        h.append({"role": "tool", "tool_call_id": f"b{r}", "content": "rb"})

    for w in (5, 6, 7, 8, 9, 10):
        t = trim_history_for_window(h, w)
        for i, m in enumerate(t):
            if m.get("role") != "assistant" or not m.get("tool_calls"):
                continue
            ids = [tc["id"] for tc in m["tool_calls"]]
            got = [x.get("tool_call_id") for x in t[i + 1:i + 1 + len(ids)]
                   if x.get("role") == "tool"]
            assert ids == got, f"窗口 {w}: {ids} 只收到 {got}"


def test_trim_noop_when_limit_is_large():
    from lix_core.model_conn import trim_history_for_window

    h = _long_history(3)
    assert trim_history_for_window(h, 999999) == h
    assert trim_history_for_window(h, 0) == h


def test_request_body_stays_valid_under_small_window():
    """端到端：max_history 调小后，真正发出去的 body 仍然通过协议校验。"""
    from lix_core.model_conn import ModelConnection

    conn = ModelConnection("t", {"base_url": "http://x", "model": "m", "api_key": "k"})
    conn.max_history = 10
    conn.shared_conversation_history = _long_history(5)
    msgs = conn._build_messages_with_history("sys", "")
    assert _protocol_errors(msgs) == []
    assert any(m["role"] == "user" for m in msgs)
