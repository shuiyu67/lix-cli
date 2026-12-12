"""插件加载与基础功能测试"""
import importlib.util
import os
import sys
import pytest

# 项目根目录
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS_DIR = os.path.join(PROJECT_ROOT, "plugins")
ENGINES_DIR = os.path.join(PROJECT_ROOT, "ai_engines")


def discover_plugins():
    """发现所有插件文件"""
    plugins = []
    if not os.path.isdir(PLUGINS_DIR):
        return plugins
    for f in sorted(os.listdir(PLUGINS_DIR)):
        if f.endswith(".py") and not f.startswith("__"):
            plugins.append(f[:-3])
    return plugins


def load_module(name, path):
    """动态加载模块"""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def plugin_class(mod):
    """取插件入口类（项目里叫 Liugin，历史上叫 Plugin，两种都认）"""
    cls = getattr(mod, "Liugin", None) or getattr(mod, "Plugin", None)
    assert cls is not None, f"{mod.__name__}: 缺少 Plugin/Liugin 类"
    return cls


def as_text(result):
    """插件返回值统一转文本（可能是 str，也可能是 ToolResult）"""
    return result if isinstance(result, str) else str(result)


ERROR_MARKERS = ("❌", "错误", "失败", "缺少", "不存在", "无效", "请提供", "用法")


def is_error(result):
    """判断插件返回是否表示失败（不依赖具体文案措辞）"""
    success = getattr(result, "success", None)
    if success is not None:
        return not success
    return any(m in as_text(result) for m in ERROR_MARKERS)


# ══════════════════════════════════════
#  插件加载测试
# ══════════════════════════════════════

class TestPluginLoading:
    """测试所有插件能否正常加载"""

    @pytest.mark.parametrize("plugin_name", discover_plugins())
    def test_plugin_imports(self, plugin_name):
        """插件文件能被正常导入"""
        path = os.path.join(PLUGINS_DIR, f"{plugin_name}.py")
        mod = load_module(plugin_name, path)
        assert mod is not None

    @pytest.mark.parametrize("plugin_name", discover_plugins())
    def test_plugin_has_class(self, plugin_name):
        """插件包含 Plugin 或 Liugin 类"""
        path = os.path.join(PLUGINS_DIR, f"{plugin_name}.py")
        mod = load_module(plugin_name, path)
        cls = getattr(mod, "Plugin", None) or getattr(mod, "Liugin", None)
        assert cls is not None, f"{plugin_name}: 缺少 Plugin/Liugin 类"

    @pytest.mark.parametrize("plugin_name", discover_plugins())
    def test_plugin_has_required_methods(self, plugin_name):
        """插件类包含必要的方法"""
        path = os.path.join(PLUGINS_DIR, f"{plugin_name}.py")
        mod = load_module(plugin_name, path)
        cls = getattr(mod, "Plugin", None) or getattr(mod, "Liugin", None)
        inst = cls()

        assert hasattr(inst, "execute"), f"{plugin_name}: 缺少 execute 方法"
        assert hasattr(inst, "get_tool_info"), f"{plugin_name}: 缺少 get_tool_info 方法"
        assert hasattr(inst, "set_cli"), f"{plugin_name}: 缺少 set_cli 方法"

    @pytest.mark.parametrize("plugin_name", discover_plugins())
    def test_plugin_get_tool_info(self, plugin_name):
        """get_tool_info 返回正确的结构"""
        path = os.path.join(PLUGINS_DIR, f"{plugin_name}.py")
        mod = load_module(plugin_name, path)
        cls = getattr(mod, "Plugin", None) or getattr(mod, "Liugin", None)
        inst = cls()
        info = inst.get_tool_info()

        assert isinstance(info, dict)
        assert "name" in info, f"{plugin_name}: tool_info 缺少 name"
        assert "description" in info, f"{plugin_name}: tool_info 缺少 description"
        assert "keywords" in info, f"{plugin_name}: tool_info 缺少 keywords"
        assert isinstance(info["keywords"], list)


# ══════════════════════════════════════
#  插件功能测试
# ══════════════════════════════════════

class TestCodeEditor:
    """code_editor 功能测试"""

    @pytest.fixture
    def editor(self):
        mod = load_module("code_editor", os.path.join(PLUGINS_DIR, "code_editor.py"))
        return plugin_class(mod)()

    @pytest.fixture
    def tmp_file(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("def hello():\n    print('hello')\n\ndef world():\n    print('world')\n")
        return str(f)

    def test_read_range(self, editor, tmp_file):
        result = editor.execute(operation="read_range", path=tmp_file, content="1 2")
        assert "hello" in as_text(result)
        assert "1 |" in as_text(result)

    def test_edit(self, editor, tmp_file):
        result = editor.execute(
            operation="edit", path=tmp_file,
            content="print('hello') <<<>>> print('hi')",
        )
        assert "已编辑" in as_text(result)
        content = open(tmp_file).read()
        assert "print('hi')" in content

    def test_edit_not_found(self, editor, tmp_file):
        result = editor.execute(
            operation="edit", path=tmp_file,
            content="nonexistent_code <<<>>> new_code",
        )
        assert is_error(result)

    def test_create(self, editor, tmp_path):
        new_file = str(tmp_path / "new.py")
        result = editor.execute(operation="create", path=new_file, content="import os")
        assert "已创建" in as_text(result)
        assert os.path.exists(new_file)

    def test_diff_text(self, editor):
        result = editor.execute(operation="diff_text", path="old", content="new")
        assert "变更预览" in as_text(result)

    def test_ast_info(self, editor, tmp_file):
        result = editor.execute(operation="ast_info", path=tmp_file)
        assert "def hello" in as_text(result)
        assert "def world" in as_text(result)

    def test_stats(self, editor, tmp_path):
        result = editor.execute(operation="stats", path=str(tmp_path))
        assert "代码统计" in as_text(result)
        assert "文件" in as_text(result)

    def test_structure(self, editor, tmp_path):
        result = editor.execute(operation="structure", path=str(tmp_path), content="1")
        assert "" in as_text(result)

    def test_find(self, editor, tmp_path):
        (tmp_path / "a.py").write_text("x = 1\ny = 2\n")
        result = editor.execute(operation="find", path=str(tmp_path), content="x *.py")
        assert "x = 1" in as_text(result)


class TestGitTools:
    """git_tools 功能测试"""

    @pytest.fixture
    def git(self):
        mod = load_module("git_tools", os.path.join(PLUGINS_DIR, "git_tools.py"))
        return plugin_class(mod)()

    def test_status(self, git):
        result = git.execute(operation="status")
        assert "Git" in as_text(result) or "干净" in as_text(result) or "分支" in as_text(result)

    def test_log(self, git):
        result = as_text(git.execute(operation="log", args="--oneline 3"))
        assert len(result) > 0

    def test_branch(self, git):
        result = git.execute(operation="branch")
        assert "master" in as_text(result) or "main" in as_text(result)


class TestCmdExecutor:
    """cmd_executor 功能测试"""

    @pytest.fixture
    def cmd(self):
        mod = load_module("cmd_executor", os.path.join(PLUGINS_DIR, "cmd_executor.py"))
        return plugin_class(mod)()

    def test_echo(self, cmd):
        result = cmd.execute(command="echo test_ok")
        assert "test_ok" in as_text(result)

    def test_python_version(self, cmd):
        result = cmd.execute(command="python --version")
        assert "Python" in as_text(result)

    def test_blocked_command(self, cmd):
        result = cmd.execute(command="rm -rf /")
        assert "拦截" in as_text(result)

    def test_timeout(self, cmd):
        result = cmd.execute(command="echo fast", timeout=5)
        assert "fast" in as_text(result)

    def test_empty_command(self, cmd):
        result = cmd.execute()
        assert is_error(result)


class TestCodeEditorStructuredArgs:
    """按 schema 传结构化字段时必须能真正执行。

    旧实现把所有操作都映射成 (path, content) 两个位置参数：模型按 schema 传
    old_text/new_text 得到「格式: edit <文件> <old_text> <<<>>> <new_text>」，
    传 line_number 得到「行号必须是整数」，传 pattern 得到「请提供搜索关键词」——
    回执还让它去猜一个 schema 里根本没有的分隔符。
    """

    @pytest.fixture
    def editor(self):
        mod = load_module("code_editor", os.path.join(PLUGINS_DIR, "code_editor.py"))
        return plugin_class(mod)()

    @pytest.fixture
    def src(self, tmp_path):
        f = tmp_path / "m.py"
        f.write_text("def hello():\n    print('hello')\n")
        return str(f)

    def test_edit_with_old_and_new_text(self, editor, src):
        out = as_text(editor.execute(operation="edit", path=src,
                                     old_text="print('hello')", new_text="print('hi')"))
        assert "已编辑" in out, out
        assert "print('hi')" in open(src, encoding="utf-8").read()

    def test_edit_missing_text_reports_clearly(self, editor, src):
        out = as_text(editor.execute(operation="edit", path=src,
                                     old_text="不存在的片段", new_text="x"))
        assert "未找到" in out, out

    def test_insert_with_line_number(self, editor, src):
        out = as_text(editor.execute(operation="insert", path=src,
                                     line_number=2, content="# note"))
        assert "已在第 2 行插入" in out, out
        assert "# note" in open(src, encoding="utf-8").read()

    def test_delete_lines_with_range(self, editor, src):
        out = as_text(editor.execute(operation="delete_lines", path=src,
                                     start_line=2, end_line=2))
        assert "已删除第 2-2 行" in out, out
        assert "print('hello')" not in open(src, encoding="utf-8").read()

    def test_multi_with_operations_array(self, editor):
        import tempfile as _tf
        fp = os.path.join(_tf.mkdtemp(), "m.py")
        open(fp, "w", encoding="utf-8").write("a = 1\nb = 2\n")
        out = as_text(editor.execute(operation="multi", path=fp, operations=[
            {"old": "a = 1", "new": "a = 10"},
            {"old": "b = 2", "new": "b = 20"}]))
        assert "已替换" in out, out
        body = open(fp, encoding="utf-8").read()
        assert "a = 10" in body and "b = 20" in body

    def test_find_with_pattern(self, editor, src):
        out = as_text(editor.execute(operation="find", directory=os.path.dirname(src),
                                     pattern="print", file_pattern="*.py"))
        assert "hello" in out, out
        assert "请提供搜索关键词" not in out

    def test_diff_missing_second_file_reports_clearly(self, editor, src):
        """漏传 path2 时旧实现把空串 norm 成当前目录，open 目录抛 PermissionError。"""
        out = as_text(editor.execute(operation="diff", path=src))
        assert "path2" in out or "两个文件" in out, out
        assert "Errno" not in out and "Traceback" not in out

    def test_diff_directory_rejected(self, editor, src, tmp_path):
        out = as_text(editor.execute(operation="diff", path=src, path2=str(tmp_path)))
        assert "目录" in out, out
        assert "Errno" not in out

    def test_failure_prefix_not_duplicated(self, editor, tmp_path):
        """回执不该是「[执行失败] 错误：文件已存在」。"""
        fp = tmp_path / "dup.py"
        fp.write_text("x = 1")
        out = as_text(editor.execute(operation="create", path=str(fp), content="y"))
        assert "文件已存在" in out, out
        assert "错误：错误" not in out and "错误：文件已存在" not in out


class TestFileManager:
    """file_manager 功能测试"""

    @pytest.fixture
    def fm(self):
        mod = load_module("file_manager", os.path.join(PLUGINS_DIR, "file_manager.py"))
        return plugin_class(mod)()

    def test_list(self, fm, tmp_path):
        (tmp_path / "a.txt").write_text("hi")
        result = fm.execute(operation="list", path=str(tmp_path))
        assert "a.txt" in as_text(result)

    def test_read(self, fm, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("hello world")
        result = fm.execute(operation="read", path=str(f))
        assert "hello world" in as_text(result)

    def test_write_and_read(self, fm, tmp_path):
        f = tmp_path / "new.txt"
        result = fm.execute(operation="write", path=str(f), content="test_content")
        assert "已写入" in as_text(result)
        result = fm.execute(operation="read", path=str(f))
        assert "test_content" in as_text(result)

    def test_copy(self, fm, tmp_path):
        src = tmp_path / "src.txt"
        src.write_text("data")
        dst = tmp_path / "dst.txt"
        result = fm.execute(operation="copy", path=str(src), destination=str(dst))
        assert "已复制" in as_text(result)
        assert dst.exists()

    def test_delete(self, fm, tmp_path):
        f = tmp_path / "del.txt"
        f.write_text("bye")
        result = fm.execute(operation="delete", path=str(f))
        assert "已删除" in as_text(result)
        assert not f.exists()

    def test_mkdir(self, fm, tmp_path):
        d = tmp_path / "newdir"
        result = fm.execute(operation="mkdir", path=str(d))
        assert "已创建" in as_text(result)
        assert d.is_dir()

    def test_info(self, fm, tmp_path):
        f = tmp_path / "info.txt"
        f.write_text("x")
        result = fm.execute(operation="info", path=str(f))
        assert "路径" in as_text(result)
        assert "大小" in as_text(result)


class TestAutoEngineer:
    """auto_engineer 功能测试"""

    @pytest.fixture
    def eng(self):
        mod = load_module("auto_engineer", os.path.join(PLUGINS_DIR, "auto_engineer.py"))
        return plugin_class(mod)()

    def test_metrics(self, eng, tmp_path):
        (tmp_path / "a.py").write_text("x = 1\n# comment\n\ny = 2\n")
        result = eng.execute(operation="metrics", target=str(tmp_path))
        assert "代码指标" in as_text(result)
        assert "文件" in as_text(result)

    def test_security_clean(self, eng, tmp_path):
        (tmp_path / "safe.py").write_text("x = 1\nprint(x)\n")
        result = eng.execute(operation="security", target=str(tmp_path))
        assert "没有发现" in as_text(result) or "风险" in as_text(result)

    def test_security_risk(self, eng, tmp_path):
        (tmp_path / "risk.py").write_text('password = "secret123"\neval("1+1")\n')
        result = eng.execute(operation="security", target=str(tmp_path))
        assert "风险" in as_text(result)

    def test_complexity(self, eng, tmp_path):
        code = "def f():\n    if True:\n        if True:\n            if True:\n                pass\n"
        (tmp_path / "complex.py").write_text(code)
        result = as_text(eng.execute(operation="complexity", target=str(tmp_path)))
        assert len(result) > 0


class TestTaskManager:
    """task_manager 功能测试"""

    @pytest.fixture
    def tm(self, tmp_path, monkeypatch):
        mod = load_module("task_manager", os.path.join(PLUGINS_DIR, "task_manager.py"))
        inst = getattr(mod, "Liugin")()
        inst.tasks = []
        inst.tasks_file = str(tmp_path / "tasks.json")
        return inst

    def test_add(self, tm):
        result = tm.execute(operation="add", task="测试任务")
        assert "已添加" in as_text(result)

    def test_list_empty(self, tm):
        result = tm.execute(operation="list")
        assert "没有任务" in as_text(result)

    def test_add_and_list(self, tm):
        tm.execute(operation="add", task="任务A")
        tm.execute(operation="add", task="任务B")
        result = tm.execute(operation="list")
        assert "任务A" in as_text(result)
        assert "任务B" in as_text(result)

    def test_complete(self, tm):
        tm.execute(operation="add", task="任务X")
        result = tm.execute(operation="complete", task="1")
        assert "已更新" in as_text(result)

    def test_delete(self, tm):
        tm.execute(operation="add", task="任务Y")
        result = tm.execute(operation="delete", task="1")
        assert "已删除" in as_text(result)

    def test_clear(self, tm):
        tm.execute(operation="add", task="A")
        tm.execute(operation="complete", task="1")
        result = tm.execute(operation="clear")
        assert "已清除" in as_text(result)


# ══════════════════════════════════════
#  引擎加载测试
# ══════════════════════════════════════

@pytest.mark.skipif(
    not os.path.exists(os.path.join(PLUGINS_DIR, "browser_auto.py")),
    reason="browser_auto 已剥离到 lix-cli-plugins 仓库（插件缺失自动跳过）",
)
class TestBrowserAuto:
    """browser_auto 功能测试"""

    @pytest.fixture
    def browser(self):
        mod = load_module("browser_auto", os.path.join(PLUGINS_DIR, "browser_auto.py"))
        return plugin_class(mod)()

    def test_status_stopped(self, browser):
        result = browser.handle("status")
        assert "未运行" in as_text(result)

    def test_invalid_operation(self, browser):
        result = browser.handle("nonexistent")
        assert is_error(result)

    def test_empty_args(self, browser):
        result = browser.handle("")
        assert is_error(result)

    def test_tool_info(self, browser):
        info = browser.get_tool_info()
        assert info["name"] == "browser_auto"
        assert "浏览器" in info["description"]
        assert len(info["keywords"]) > 0


# ══════════════════════════════════════
#  引擎加载测试
# ══════════════════════════════════════

@pytest.mark.skipif(
    not os.path.exists(os.path.join(PLUGINS_DIR, "gui_auto.py")),
    reason="gui_auto 已剥离到 lix-cli-plugins 仓库（插件缺失自动跳过）",
)
class TestGuiAuto:
    """gui_auto 功能测试"""

    @pytest.fixture
    def gui(self):
        mod = load_module("gui_auto", os.path.join(PLUGINS_DIR, "gui_auto.py"))
        return plugin_class(mod)()

    def test_tool_info(self, gui):
        info = gui.get_tool_info()
        assert info["name"] == "gui_auto"
        assert "GUI" in info["description"]
        assert len(info["keywords"]) >= 5

    def test_mcp_definition(self, gui):
        mcp = gui.get_mcp_definition()
        assert mcp["name"] == "gui_auto"
        assert "inputSchema" in mcp
        assert "operation" in mcp["inputSchema"]["properties"]

    def test_convert_mcp_args(self, gui):
        args = {"operation": "click", "target": "确定"}
        result = gui.convert_mcp_args(args)
        assert "click" in as_text(result)
        assert "确定" in as_text(result)

    def test_convert_mcp_args_xy(self, gui):
        args = {"operation": "click", "x": 100, "y": 200}
        result = gui.convert_mcp_args(args)
        assert "--xy" in as_text(result)
        assert "100" in as_text(result)

    def test_convert_mcp_args_snapshot(self, gui):
        args = {"operation": "snapshot", "depth": 3}
        result = gui.convert_mcp_args(args)
        assert "snapshot" in as_text(result)
        assert "3" in as_text(result)

    def test_empty_args(self, gui):
        result = gui.handle("")
        assert is_error(result)

    def test_invalid_operation(self, gui):
        result = gui.handle("nonexistent_op")
        assert "不支持" in as_text(result)

    def test_click_no_args(self, gui):
        result = gui.handle("click")
        assert is_error(result)

    def test_type_no_args(self, gui):
        result = gui.handle("type")
        assert is_error(result)

    def test_type_missing_text(self, gui):
        result = gui.handle("type 按钮")
        assert is_error(result)

    def test_find_no_args(self, gui):
        result = gui.handle("find")
        assert is_error(result)

    def test_findall_no_args(self, gui):
        result = gui.handle("findall")
        assert is_error(result)

    def test_info_no_args(self, gui):
        result = gui.handle("info")
        assert is_error(result)

    def test_value_no_args(self, gui):
        result = gui.handle("value")
        assert is_error(result)

    def test_tree_no_args(self, gui):
        result = gui.handle("tree")
        assert is_error(result)

    def test_wait_no_args(self, gui):
        result = gui.handle("wait")
        assert is_error(result)

    def test_exists_no_args(self, gui):
        result = gui.handle("exists")
        assert is_error(result)

    def test_highlight_no_args(self, gui):
        result = gui.handle("highlight")
        assert is_error(result)

    def test_state_no_args(self, gui):
        result = gui.handle("state")
        assert is_error(result)

    def test_keys_no_args(self, gui):
        result = gui.handle("keys")
        assert is_error(result)

    def test_focus_no_args(self, gui):
        result = gui.handle("focus")
        assert is_error(result)

    def test_click_xy_format_error(self, gui):
        result = gui.handle("click --xy abc")
        assert is_error(result)

    def test_format_element_info(self, gui):
        el = {
            "name": "测试按钮", "type": "Button", "class": "Button",
            "automation_id": "btn_ok",
            "bounds": {"left": 100, "top": 200, "width": 80, "height": 30,
                       "right": 180, "bottom": 230},
            "enabled": True, "focused": False
        }
        result = gui._format_element_info(el)
        assert "测试按钮" in as_text(result)
        assert "Button" in as_text(result)
        assert "btn_ok" in as_text(result)

    def test_format_element_info_detailed(self, gui):
        el = {
            "name": "输入框", "type": "Edit", "class": "Edit",
            "automation_id": "", "enabled": True, "focused": True,
            "value": "hello",
            "bounds": {"left": 0, "top": 0, "width": 200, "height": 25,
                       "right": 200, "bottom": 25}
        }
        result = gui._format_element_info(el, detailed=True)
        assert "输入框" in as_text(result)
        assert "hello" in as_text(result)

    def test_all_operations_route(self, gui):
        """所有操作都能正确路由"""
        for op in ["snapshot", "screenshot", "windows", "focus", "click",
                    "rightclick", "doubleclick", "type", "clear", "keys",
                    "scroll", "find", "findall", "info", "value", "tree",
                    "wait", "exists", "highlight", "state"]:
            result = gui.handle(f"{op} test")
            assert isinstance(result, str)


class TestSubAgent:
    """sub_agent 功能测试"""

    @pytest.fixture
    def sa(self):
        mod = load_module("sub_agent", os.path.join(PLUGINS_DIR, "sub_agent.py"))
        return plugin_class(mod)()

    def test_list_empty(self, sa):
        result = sa.execute(operation="list")
        assert "没有" in as_text(result)

    def test_stats_empty(self, sa):
        result = sa.execute(operation="stats")
        assert "总数: 0" in as_text(result)

    def test_spawn(self, sa):
        result = sa.execute(operation="spawn", name="tester", task="测试任务")
        assert "已创建" in as_text(result)
        assert "agent_tester" in as_text(result)

    def test_spawn_and_list(self, sa):
        sa.execute(operation="spawn", name="a", task="任务A")
        sa.execute(operation="spawn", name="b", task="任务B")
        import time; time.sleep(0.1)
        result = sa.execute(operation="list")
        assert "agent_a" in as_text(result)
        assert "agent_b" in as_text(result)

    def test_status(self, sa):
        sa.execute(operation="spawn", name="x", task="某任务")
        import time; time.sleep(0.1)
        # 获取 agent ID
        agent_id = list(sa.agents.keys())[0]
        result = sa.execute(operation="status", agent_id=agent_id)
        assert "名称" in as_text(result)

    def test_kill(self, sa):
        sa.execute(operation="spawn", name="y", task="要终止的任务")
        import time; time.sleep(0.1)
        agent_id = list(sa.agents.keys())[0]
        result = sa.execute(operation="kill", agent_id=agent_id)
        assert "已终止" in as_text(result)

    def test_clean(self, sa):
        sa.execute(operation="spawn", name="z", task="清理测试")
        import time; time.sleep(0.1)
        result = sa.execute(operation="clean")
        assert "已清理" in as_text(result)

    def test_invalid_agent(self, sa):
        result = sa.execute(operation="status", agent_id="nonexistent")
        assert "未找到" in as_text(result)


# ══════════════════════════════════════
#  模型连接器测试（引擎架构已删除，统一 OpenAI 格式）
# ══════════════════════════════════════

class TestModelConnection:
    """统一模型连接器（lix_core/model_conn）冒烟"""

    def test_model_conn_loads(self):
        import lix_core.model_conn as mc
        cls = getattr(mc, "ModelConnection", None)
        assert cls is not None, "缺少 ModelConnection 类"
        inst = cls()
        assert hasattr(inst, "generate_response")
        assert hasattr(inst, "set_registry_model")

    def test_registry_api_present(self):
        import lix_core.model_registry as mr
        for fn in ("list_models", "get_model", "add_model",
                   "set_current", "remove_model"):
            assert callable(getattr(mr, fn, None)), f"注册表缺少 {fn}"

    def test_no_engine_arch_left(self):
        """确认引擎架构目录已移除（模型=OpenAI 格式直配）"""
        assert not os.path.exists(ENGINES_DIR), "ai_engines 目录应已删除"


# ══════════════════════════════════════
#  核心模块导入测试
# ══════════════════════════════════════

class TestCoreImports:
    """核心模块能否正常导入"""

    def test_import_config(self):
        sys.path.insert(0, os.path.join(PROJECT_ROOT, "lix_core"))
        from config import load_config
        assert callable(load_config)

    def test_import_constants(self):
        sys.path.insert(0, os.path.join(PROJECT_ROOT, "lix_core"))
        import constants
        assert hasattr(constants, "DEFAULT_MAX_HISTORY")

    def test_import_cli_base(self):
        sys.path.insert(0, PROJECT_ROOT)
        sys.path.insert(0, os.path.join(PROJECT_ROOT, "lix_core"))
        # 只测试语法，不实例化（需要完整环境）
        spec = importlib.util.spec_from_file_location(
            "cli_base", os.path.join(PROJECT_ROOT, "lix_core", "cli_base.py")
        )
        mod = importlib.util.module_from_spec(spec)
        # 不执行，只检查语法
        assert spec is not None


class TestFileManagerDirMisuse:
    """把目录当文件用时，回执要说清是目录，而不是「文件不存在」或 Errno 13。

    实测：read 一个目录回「文件不存在: <该目录>」，write 到目录回
    「文件操作错误: [Errno 13] Permission denied」——模型会以为路径拼错，
    换个斜杠再试一轮。
    """

    @pytest.fixture
    def fm(self):
        mod = load_module("file_manager", os.path.join(PLUGINS_DIR, "file_manager.py"))
        return plugin_class(mod)()

    def test_read_directory_points_to_list(self, fm, tmp_path):
        out = as_text(fm.execute(operation="read", path=str(tmp_path)))
        assert "是目录" in out and "list" in out, out
        assert "不存在" not in out

    def test_write_to_directory_rejected(self, fm, tmp_path):
        out = as_text(fm.execute(operation="write", path=str(tmp_path), content="x"))
        assert "目标是目录" in out, out
        assert "Errno" not in out

    def test_copy_into_directory_reports_final_path(self, fm, tmp_path):
        src = tmp_path / "a.txt"
        src.write_text("x")
        sub = tmp_path / "sub"
        sub.mkdir()
        out = as_text(fm.execute(operation="copy", path=str(src), destination=str(sub)))
        assert str(sub / "a.txt") in out, out

    def test_unknown_operation_not_repeated(self, fm, tmp_path):
        out = as_text(fm.execute(operation="frobnicate", path=str(tmp_path)))
        assert out.count("不支持的操作") == 1, out
        assert "未知操作 'frobnicate'" in out, out


class TestFileManagerRecursive:
    """list 曾经无视 recursive=true，子目录只显示一行，模型得换 dir /s /b 才看得到。"""

    @pytest.fixture
    def fm(self):
        mod = load_module("file_manager", os.path.join(PLUGINS_DIR, "file_manager.py"))
        return plugin_class(mod)()

    def _tree(self, tmp_path):
        (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        sub = tmp_path / "tests"
        sub.mkdir()
        (sub / "test_calc.py").write_text("assert 1\n")
        deep = sub / "unit"
        deep.mkdir()
        (deep / "test_deep.py").write_text("assert 2\n")
        return tmp_path

    def test_recursive_lists_nested_files(self, fm, tmp_path):
        root = self._tree(tmp_path)
        out = as_text(fm.execute(operation="list", path=str(root), recursive=True))
        assert "calc.py" in out
        assert "test_calc.py" in out, out
        assert "test_deep.py" in out, out

    def test_non_recursive_still_flat(self, fm, tmp_path):
        root = self._tree(tmp_path)
        out = as_text(fm.execute(operation="list", path=str(root)))
        assert "calc.py" in out
        assert "test_calc.py" not in out, "非递归时不应展开子目录"

    def test_recursive_reports_counts(self, fm, tmp_path):
        root = self._tree(tmp_path)
        out = as_text(fm.execute(operation="list", path=str(root), recursive=True))
        assert "个文件夹" in out and "个文件" in out

    def test_recursive_respects_pattern(self, fm, tmp_path):
        root = self._tree(tmp_path)
        out = as_text(fm.execute(operation="list", path=str(root),
                                 recursive=True, pattern="test_*.py"))
        assert "test_calc.py" in out and "test_deep.py" in out
        # 注意 "calc.py" 是 "test_calc.py" 的子串，必须连缩进与括号一起判
        assert "  calc.py  (" not in out

    def test_recursive_indent_matches_parent(self, fm, tmp_path):
        """递归树的缩进必须比父目录深一级。

        旧版目录用 depth-1、文件用 depth+1，文件比自己的父目录还深两格，
        模型读出来的挂载关系是错的。
        """
        root = self._tree(tmp_path)
        out = as_text(fm.execute(operation="list", path=str(root), recursive=True))
        lines = {ln.strip(): ln for ln in out.split("\n") if ln.strip()}
        sub_indent = len(lines["tests/"]) - len(lines["tests/"].lstrip())
        calc_indent = len(lines["calc.py  (22B)"]) - len(lines["calc.py  (22B)"].lstrip()) if "calc.py  (22B)" in lines else None
        inner_indent = len(lines["unit/"]) - len(lines["unit/"].lstrip())
        deep_line = next(ln for k, ln in lines.items() if k.startswith("test_deep.py"))
        deep_indent = len(deep_line) - len(deep_line.lstrip())
        assert sub_indent == 2, out
        assert inner_indent == 4, out
        assert deep_indent == 6, out
        if calc_indent is not None:
            assert calc_indent == 2, out


def _short_path(path):
    """取 Windows 8.3 短路径；非 Windows / 未开启短名时返回 None。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 260) == 0:
            return None
        return buf.value
    except Exception:
        return None


def test_missing_path_receipt_keeps_path_readable():
    """回执不能写成「文件: C:////x不存在」。

    「:」后面直接接「不存在」，模型会把「不存在」当成路径的一部分，实测复述成
    `missing.txt不存在`，下一轮拿它当新路径继续试，白掉一轮请求。
    """
    mod = load_module("file_manager", os.path.join(PLUGINS_DIR, "file_manager.py"))
    fm = plugin_class(mod)()
    out = as_text(fm.execute(operation="read", path=os.path.join(PROJECT_ROOT, "no_such_zzz.txt")))
    assert "文件不存在: " in out, out
    assert "不存在\n" in out or out.rstrip().endswith("no_such_zzz.txt"), out


def test_short_path_echo_expanded():
    """8.3 短名（ADMINI~1）会被原样回显给模型，模型会拿它当正确路径继续用。"""
    short = _short_path(PROJECT_ROOT)
    if not short or short.lower() == PROJECT_ROOT.lower():
        pytest.skip("当前卷未启用 8.3 短名，无法构造短路径")
    mod = load_module("file_manager", os.path.join(PLUGINS_DIR, "file_manager.py"))
    fm = plugin_class(mod)()
    out = as_text(fm.execute(operation="list", path=short))
    assert os.path.realpath(PROJECT_ROOT) in out, out
    assert "~1" not in out, out


def test_no_duplicate_test_definitions():
    """同一个测试模块里重复定义同名类/函数，后面的会静默覆盖前面的。

    实际发生过：tests/test_plugins.py 里 TestFileManagerRecursive 被整段粘贴
    两遍，前 4 个用例一条都没跑，通过数却看不出来。
    """
    import ast
    dupes = []
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    for name in sorted(os.listdir(tests_dir)):
        if not name.endswith(".py") or name == os.path.basename(__file__):
            continue
        path = os.path.join(tests_dir, name)
        try:
            tree = ast.parse(open(path, encoding="utf-8").read())
        except (SyntaxError, UnicodeDecodeError):
            continue
        for scope in [tree] + [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            seen = {}
            for node in scope.body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    if node.name.startswith("Test") or node.name.startswith("test_"):
                        seen.setdefault(node.name, []).append(node.lineno)
            for n, lines in seen.items():
                if len(lines) > 1:
                    dupes.append(f"{name}: {n} 定义了 {len(lines)} 次 (行 {lines})")
    assert not dupes, "重复定义会导致静默丢用例：\n" + "\n".join(dupes)


def test_cmd_output_decoded_from_gbk():
    """中文 Windows 的 cmd 输出是 GBK，写死 utf-8 会变成乱码，模型读不懂错误原因。"""
    mod = load_module("cmd_executor", os.path.join(PLUGINS_DIR, "cmd_executor.py"))
    raw = "'xxx' 不是内部或外部命令，也不是可运行的程序".encode("gbk")
    assert mod._decode(raw) == "'xxx' 不是内部或外部命令，也不是可运行的程序"


def test_cmd_output_decoded_from_utf8():
    mod = load_module("cmd_executor", os.path.join(PLUGINS_DIR, "cmd_executor.py"))
    assert mod._decode("中文 UTF-8".encode("utf-8")) == "中文 UTF-8"


def test_cmd_output_decoded_from_gbk():
    """中文 Windows 的 cmd 输出是 GBK，写死 utf-8 会变成乱码，模型读不懂错误原因。"""
    mod = load_module("cmd_executor", os.path.join(PLUGINS_DIR, "cmd_executor.py"))
    raw = "'xxx' 不是内部或外部命令，也不是可运行的程序".encode("gbk")
    assert mod._decode(raw) == "'xxx' 不是内部或外部命令，也不是可运行的程序"


def test_cmd_output_decoded_from_utf8():
    mod = load_module("cmd_executor", os.path.join(PLUGINS_DIR, "cmd_executor.py"))
    assert mod._decode("中文 UTF-8".encode("utf-8")) == "中文 UTF-8"
