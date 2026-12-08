"""
测试：FC 工具收集与去重。

不依赖真实插件/引擎加载，用构造的 fake 数据验证：
- mcp_to_openai_tools 按 name 去重（消除 cache + builtin 叠加重复）

注：原先这里还有一组 prune_tools 的裁剪测试。动态裁剪已整体移除
（没命中关键词就把工具删掉，会让模型看不到工具、退化成纯文字回复），
因此对应断言一并删除。
"""

from xcli_core.fc_tools import mcp_to_openai_tools


def _mcp(name, desc="d"):
    """MCP 格式（get_mcp_tools 返回的就是这种）"""
    return {
        "name": name,
        "description": desc,
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    }


class _FakePM:
    """最小 plugin_manager：get_mcp_tools 返回预置列表。"""

    def __init__(self, tools):
        self._tools = tools

    def get_mcp_tools(self):
        return self._tools


def test_mcp_to_openai_tools_dedup():
    # 模拟真实场景：cache 里已有 memory/scheduler，_get_builtin_tools 又追加一遍
    pm = _FakePM([
        _mcp("a"), _mcp("a"),                     # 同名重复
        _mcp("b"),
        _mcp("memory"), _mcp("scheduler"),        # cache 已有
    ])
    out = mcp_to_openai_tools(pm)
    names = [t["function"]["name"] for t in out]
    assert names.count("a") == 1, "同名工具应去重为 1"
    assert names.count("memory") == 1, "builtin 与 cache 重复应去重"
    assert names.count("scheduler") == 1
    assert "b" in names


def test_mcp_to_openai_tools_returns_all_without_pruning():
    """全量下发：任何输入下工具集合都不应被裁剪（此前的 prune_tools 已移除）。"""
    pm = _FakePM([_mcp("ai_search"), _mcp("network_tools"), _mcp("code_editor")])
    out = mcp_to_openai_tools(pm)
    names = {t["function"]["name"] for t in out}
    assert {"ai_search", "network_tools", "code_editor"} <= names
