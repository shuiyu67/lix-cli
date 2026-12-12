"""固定系统提示词（施工方规则）必须每次注入，且在系统提示最前面。"""
from lix_core.prompts import AGENT_RULES
from lix_core.cli_core import AICLI


class _Mgr:
    tools = []


def _prompt(liugin=None):
    # 不走 __init__（避免加载引擎/插件），但保留 AICLI 的全部方法，
    # 这样 _build_env_context 等实例方法测的是真实现，不是替身。
    obj = object.__new__(AICLI)
    obj.liugin_manager = _Mgr()
    obj.cleanup_resources = lambda: None   # 半构造对象不跑资源清理，避免 __del__ 噪声
    return AICLI._build_system_prompt(obj, liugin)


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


# ── 运行环境注入（旧提示词里没有 cwd / 日期 / OS，模型只能猜路径）──

def test_env_context_present():
    import datetime
    import os
    p = _prompt()
    assert "# 运行环境" in p
    assert os.getcwd() in p
    assert datetime.date.today().isoformat() in p
    assert "操作系统:" in p
    assert "安全模式:" in p


def test_no_nyan_persona():
    p = _prompt()
    assert "nyan" not in p.lower(), "nyan 与「一次只做一步」的施工方规则互相打架，已移除"


def test_tool_loop_mechanism_stated():
    p = _prompt()
    assert "工具调用在同一轮内自动循环" in p


# ── 工具段：不与 tools schema 重复曝光，不留空标题 ──

def _tool(name, desc="d", protocol="skill", instructions=""):
    """真实 liugin_manager.tools 里放的是 dict，不是对象。"""
    t = {"name": name, "description": desc, "protocol": protocol}
    if instructions:
        t["instance"] = type("I", (), {"instructions": instructions})()
    return t


def _usage_prompts(tools):
    class _M:
        pass

    m = _M()
    m.tools = tools
    obj = object.__new__(AICLI)
    obj.liugin_manager = m
    obj.is_clawli_mode = False
    obj.cleanup_resources = lambda: None
    return AICLI.get_liugin_usage_prompts(obj)


def test_tool_descriptions_not_duplicated():
    """24 条描述在 tools schema 里已经有一份，system 里再复述一遍等于白烧 token。"""
    p = _usage_prompts([_tool("alpha", "甲描述"), _tool("beta", "乙描述")])
    assert "甲描述" not in p and "乙描述" not in p, p
    assert "### alpha" not in p
    # 名字必须还在，模型需要一张地图
    assert "alpha" in p and "beta" in p


def test_no_dangling_tool_list_heading():
    """旧版挂着「可用的工具列表：」但下面直接空行（plugins 分支不走），模型会去找不存在的表。"""
    p = _usage_prompts([_tool("alpha")])
    assert "可用的工具列表" not in p
    lines = p.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().endswith("：") or ln.strip().endswith(":"):
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            assert nxt, f"标题 {ln!r} 下面是空的"


def test_skill_with_instructions_still_surfaces():
    """防止修过头：真带独有指令的技能必须照旧展开。"""
    p = _usage_prompts([_tool("demo", "d", instructions="先跑 X 再跑 Y")])
    assert "### demo" in p
    assert "先跑 X 再跑 Y" in p
