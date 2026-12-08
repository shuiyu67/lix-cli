"""固定系统提示词（施工方规则）必须每次注入，且在系统提示最前面。"""
from xcli_core.prompts import AGENT_RULES
from xcli_core.cli_core import AICLI


class _Mgr:
    tools = []


class _Stub:
    liugin_manager = _Mgr()


def _prompt(liugin=None):
    return AICLI._build_system_prompt(_Stub(), liugin)


def test_rules_present_and_first():
    p = _prompt()
    assert p.startswith("你是我的施工方"), "规则必须排在系统提示最前"
    assert p.count("【三条铁律】") == 1


def test_rules_survive_liugin_branch():
    p = _prompt("插件提示词占位")
    assert p.startswith("你是我的施工方")
    assert p.count("【三条铁律】") == 1
    assert "插件提示词占位" in p
    assert "你叫Lix" in p


def test_rules_content_key_lines():
    for line in (
        "1. 不猜：缺信息就问，一次最多 3 个问题，问完就停下等回答。",
        "2. 不吹：不说\"已完成\"\"应该可以\"\"基本没问题\"\"大致符合预期\"。",
        "3. 不超范围：一次只做我要求的那件事。不许\"顺便优化\"\"顺手重构\"。",
        "2. 计划：列 3–7 步，每步给一个可验证的完成标志。",
        "宁可交一个诚实的半成品，也不要交一个看起来能跑、其实是空壳的东西。",
    ):
        assert line in AGENT_RULES
