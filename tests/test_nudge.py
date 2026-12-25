"""「模型只说但不做」：检测 + 追问一次 + 追问后真的执行工具。"""
import json

import pytest

from lix_core import cli_core


class _Mgr:
    # 必须覆盖用例里出现的所有工具名，否则「工具名命中」这一条会假通过
    tools = [{"name": "code_editor", "description": "编辑"},
             {"name": "cmd_executor", "description": "执行命令"}]


class _Stub:
    """只拷 loop 相关方法，避免实例化整个 AICLI（要加载插件）。"""

    liugin_manager = _Mgr()
    tui_output_callback = None
    _tui_cancel = None
    memory_manager = None
    current_engine = None

    def __init__(self, script):
        self.script = list(script)
        self.shared_conversation_history = []
        self.outputs = []
        self.executed = []
        self.model = "stub"

    # ── 被替换的重活 ──
    def get_liugin_usage_prompts(self):
        return ""

    def _generate_response_with_animation(self, current_input, liugin_prompts=None):
        return self.script.pop(0) if self.script else "（无更多脚本）"

    def _handle_fc_response(self, resp, user_input):
        return None

    def _fc_supported(self):
        return True

    def _execute_single_tool(self, tool_data):
        # 生产实现里这个方法会递归调用 process_conversation 把结果喂回模型
        # （cli_tools.py:273）。测试里只记录，避免递归掩盖断言。
        self.executed.append((tool_data.get("tool"), tool_data.get("args")))
        return True

    def _record(self, content, is_continue=False):
        self.shared_conversation_history.append({"role": "assistant", "content": content})

    def _record_only(self, content):
        self.shared_conversation_history.append({"role": "assistant", "content": content})

    def _display_response(self, content, is_continue=False):
        pass

    def _output(self, message):
        self.outputs.append(str(message))

    def _extract_task_summary(self, user_input):
        return ""


for _name in ("process_conversation", "_parse_mixed_response", "_extract_last_action_json",
              "_loads_json", "_should_nudge", "_nudge_prompt", "_dispatch_round",
              "_dispatch_dict_primary", "_dispatch_dict_fallback", "_process_code_blocks",
              "process_thinking_response", "_process_content_with_thinking"):
    setattr(_Stub, _name, getattr(cli_core.AICLI, _name))
# staticmethod 不能直接 setattr 到类上（会变成普通函数把 self 当 text），要包一层
setattr(_Stub, "_headless_error_text", staticmethod(cli_core.AICLI._headless_error_text))
_Stub._NUDGE_VERBS = cli_core.AICLI._NUDGE_VERBS
_Stub._DONE_WORDS = cli_core.AICLI._DONE_WORDS
_Stub._PLAN_MARKERS = cli_core.AICLI._PLAN_MARKERS
_Stub._DONE_PATTERN = cli_core.AICLI._DONE_PATTERN


def _no_notify(*a, **k):
    return None


@pytest.fixture(autouse=True)
def _patch_notify(monkeypatch):
    monkeypatch.setattr(cli_core, "notify_task_complete", _no_notify, raising=False)


def test_nudge_detection():
    s = _Stub([])
    assert s._should_nudge("我将调用 code_editor 查看文件结构。") is True
    assert s._should_nudge("需要我调用 code_editor 修改吗？") is False
    assert s._should_nudge("已完成，code_editor 执行结果如下。") is False
    assert s._should_nudge("今天天气不错。") is False


def test_nudge_then_tool_really_runs():
    """第一轮只说计划 → 追问 → 第二轮真调用工具 → 第三轮给结论"""
    plan = "我先用 code_editor 看一下项目结构，然后再改。"
    action = json.dumps({"action": "use_tool", "tool": "code_editor",
                         "args": "structure ."}, ensure_ascii=False)
    final = "结构已经看过了，结论是……"
    s = _Stub([plan, action, final])

    s.process_conversation("看下项目结构")

    assert s.executed == [("code_editor", "structure .")], "追问后必须真的执行工具"
    assert any("只描述了计划" in o for o in s.outputs), "应输出一次追问提示"
    # 追问只发一次：第二轮已经是工具调用，不应再催
    assert sum(1 for o in s.outputs if "只描述了计划" in o) == 1


def test_no_nudge_for_plain_answer():
    s = _Stub(["今天天气不错，我在。"])
    s.process_conversation("你好")
    assert s.executed == []
    assert not any("只描述了计划" in o for o in s.outputs)


def test_no_nudge_for_delivery_summary_with_tool_names():
    """实测误判：完成总结里提到工具名 + 「执行」二字，被当成只说不做。"""
    s = _Stub([])
    summary = (
        "全部完成，逐项核对：calc.py 与 tests/test_calc.py 已写入；"
        "cmd_executor 运行输出 all tests passed；读不存在的文件时回执带 [执行失败]。"
    )
    assert s._should_nudge(summary) is False


def test_no_nudge_when_done_signal_present():
    s = _Stub([])
    for text in (
        "已完成，接下来我建议用 code_editor 看一下。",
        "我先用 code_editor 跑了一遍，测试通过了。",
        "结果如下：用 cmd_executor 执行，输出为 hello。",
    ):
        assert s._should_nudge(text) is False, text


def test_nudge_still_fires_for_real_plan():
    """修过头防线：真的只有计划、什么都没做时必须催。"""
    s = _Stub([])
    for text in (
        "我将调用 code_editor 查看文件结构。",
        "我先用 code_editor 看一下项目结构，然后再改。",
        "接下来用 cmd_executor 跑一下测试。",
    ):
        assert s._should_nudge(text) is True, text
    