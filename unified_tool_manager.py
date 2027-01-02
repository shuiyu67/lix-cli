"""
统一工具管理器 - 协调 Liugin、Skill 和 MCP 三套协议
自动判断并路由到正确的处理器
"""

import os
import json
import logging
import threading
from typing import Dict, List, Any, Optional
from colorama import Fore, Style
from lix_core.tool_result import ToolResult, ErrorCode
from lix_core.verbose import vprint

try:
    from mcp_client import McpClientManager
except Exception:
    McpClientManager = None

try:
    from lsp_client import LspManager
except Exception:
    LspManager = None

logger = logging.getLogger(__name__)


# 这些字段允许空字符串。别把 path / command 加进来 —— 空路径会退化成「当前目录」。
EMPTY_OK_FIELDS = frozenset({"content"})

class UnifiedToolManager:
    """
    统一工具管理器

    协调三种协议:
    1. Liugin 协议 (plugins/) - Lix自有协议
    2. Skill 协议 (skills/) - Agent Skills 开源协议
    3. MCP 协议 - Model Context Protocol (Anthropic/OpenAI 标准)

    路由策略:
    - 优先使用 Skill 协议（如果存在同名技能）
    - 回退到 Liugin 协议
    - 支持强制指定协议
    - MCP 格式调用统一入口
    """

    def __init__(self, cli_instance=None):
        self.cli = cli_instance
        self._lock = threading.RLock()

        # 两个独立的加载器
        self._liugin_manager = None
        self._skill_loader = None

        # 统一的工具注册表
        self._tools: Dict[str, Dict[str, Any]] = {}

        # 协议映射: tool_name -> protocol_type
        self._protocol_map: Dict[str, str] = {}

        # MCP 工具定义缓存
        self._mcp_tools_cache: Optional[List[Dict]] = None

        # 外部 MCP client 管理器（懒加载）
        self._mcp_client_manager = None

        # 外部 LSP client 管理器（懒加载）
        self._lsp_manager = None

    def initialize(self, plugins_dir: str = "plugins", skills_dir: str = "skills") -> None:
        """初始化并加载所有工具"""
        from lix_core.minimal_tools import is_minimal_enabled, register_minimal_tools, \
            SHELL_TOOL_NAME, EDITOR_TOOL_NAME
        if is_minimal_enabled():
            self._plugins_dir = plugins_dir
            self._skills_dir = skills_dir
            register_minimal_tools(self)
            try:
                from lix_core.config import headless_requested as _hr
                _q = _hr()
            except Exception:
                _q = False
            if not _q:
                print(f"{Fore.GREEN}已启用极简模式{Style.RESET_ALL}：仅加载 2 个工具 "
                      f"{Fore.CYAN}{SHELL_TOOL_NAME}, {EDITOR_TOOL_NAME}{Style.RESET_ALL}"
                      f"{Fore.BLACK}{Style.BRIGHT}（无插件/Skills/MCP/记忆注入）{Style.RESET_ALL}")
            return
        self._plugins_dir = plugins_dir
        self._skills_dir = skills_dir
        self._load_plugins(plugins_dir)
        self._load_skills(skills_dir)
        self._build_mcp_cache()
        self._load_mcp_servers()
        self._load_lsp_servers()

        n_liugin = sum(1 for p in self._protocol_map.values() if p == 'liugin')
        n_skill = sum(1 for p in self._protocol_map.values() if p == 'skill')
        try:
            from lix_core.config import headless_requested as _headless
            _quiet = _headless()
        except Exception:
            _quiet = False
        if not _quiet:
            print(f"{Fore.GREEN}已加载 {len(self._tools)} 个工具{Style.RESET_ALL}"
                  f"{Fore.BLACK}{Style.BRIGHT} (Liugin {n_liugin} · Skill {n_skill}"
                  f"，--verbose 看明细){Style.RESET_ALL}")

    def shutdown(self) -> None:
        """关闭管理器，清理所有插件实例"""
        with self._lock:
            for name, tool in self._tools.items():
                instance = tool.get('instance')
                if instance and hasattr(instance, 'cleanup'):
                    try:
                        instance.cleanup()
                    except Exception:
                        pass
            self._tools.clear()
            self._protocol_map.clear()
            self._mcp_tools_cache = None

    def _load_plugins(self, plugins_dir: str) -> None:
        """加载插件（统一 Skill 协议，参数全程 dict）"""
        import importlib.util

        if not os.path.exists(plugins_dir):
            return

        try:
            from skills.base import Skill
        except ImportError as e:
            print(f"{Fore.RED}无法导入 Skill 基类，插件未加载: {e}{Style.RESET_ALL}")
            return

        enabled_plugins = self._get_enabled_plugins(plugins_dir)

        for filename in os.listdir(plugins_dir):
            if not filename.endswith('.py') or filename == '__init__.py':
                continue

            plugin_name = filename[:-3]

            if enabled_plugins is not None and plugin_name.lower() not in enabled_plugins:
                continue

            plugin_path = os.path.join(plugins_dir, filename)

            try:
                spec = importlib.util.spec_from_file_location(plugin_name, plugin_path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                plugin_class = None
                if hasattr(module, 'Liugin'):
                    plugin_class = module.Liugin
                elif hasattr(module, 'Plugin'):
                    plugin_class = module.Plugin

                if not plugin_class:
                    continue

                if not issubclass(plugin_class, Skill):
                    # 命令型插件：仅通过 set_cli 注册斜杠命令，不作为模型工具暴露。
                    # 与 LiuginManager 分支保持一致（后者本就支持非 Skill 的 set_cli 插件）。
                    if hasattr(plugin_class, 'command_handler') and hasattr(plugin_class, 'set_cli'):
                        plugin_instance = plugin_class()
                        if self.cli:
                            plugin_instance.set_cli(self.cli)
                        vprint(f"{Fore.GREEN}已加载插件 (command): {plugin_name}{Style.RESET_ALL}")
                        continue
                    print(f"{Fore.RED}插件 '{plugin_name}' 未继承 Skill 基类，已跳过"
                          f"{Style.RESET_ALL}")
                    continue

                plugin_instance = plugin_class()

                if hasattr(plugin_instance, 'set_cli') and self.cli:
                    plugin_instance.set_cli(self.cli)

                tool_name = plugin_instance.name or plugin_name
                tool_def = plugin_instance.get_tool_definition()

                self._tools[tool_name] = {
                    'name': tool_name,
                    'description': plugin_instance.description,
                    'keywords': list(getattr(plugin_instance, 'tags', []) or []),
                    'usage': getattr(plugin_instance, 'usage', ''),
                    'handler': self._create_skill_handler(plugin_instance),
                    'protocol': 'skill',
                    'format': 'python',
                    'instance': plugin_instance,
                    'tool_definition': tool_def,
                    'anthropic_definition': plugin_instance.get_anthropic_tool_definition(),
                    'mcp_definition': plugin_instance.get_mcp_definition(),
                }
                self._protocol_map[tool_name] = 'skill'

                vprint(f"{Fore.GREEN}已加载插件 (skill): {tool_name}{Style.RESET_ALL}")

            except Exception as e:
                print(f"{Fore.RED}加载插件 '{plugin_name}' 失败: {e}{Style.RESET_ALL}")

    def _load_skills(self, skills_dir: str) -> None:
        """加载 Skill 协议工具 (支持 Markdown 和 Python 两种格式)"""
        if not os.path.exists(skills_dir):
            print(f"{Fore.YELLOW}Skills 目录不存在: {skills_dir}{Style.RESET_ALL}")
            return

        try:
            from skills.base import SkillLoader, MarkdownSkill

            self._skill_loader = SkillLoader(skills_dir)

            discovered = self._skill_loader.discover_skills(skills_dir)
            vprint(f"{Fore.CYAN}发现 {len(discovered)} 个技能: {[s['name'] for s in discovered]}{Style.RESET_ALL}")

            self._skill_loader.load_all_skills(skills_dir)

            loaded_count = len(self._skill_loader.skills)
            if loaded_count == 0:
                print(f"{Fore.YELLOW}未加载任何 Skill 技能{Style.RESET_ALL}")
                return

            for skill_name, skill in self._skill_loader.skills.items():
                if hasattr(skill, 'set_cli') and self.cli:
                    skill.set_cli(self.cli)

                tool_def = skill.get_tool_definition()
                func_def = tool_def.get('function', {})

                if skill_name in self._tools:
                    old_protocol = self._protocol_map[skill_name]
                    print(f"{Fore.YELLOW}工具 '{skill_name}' 已存在({old_protocol})，使用 Skill 协议覆盖{Style.RESET_ALL}")

                is_markdown = isinstance(skill, MarkdownSkill)
                skill_format = "markdown" if is_markdown else "python"

                self._tools[skill_name] = {
                    'name': skill_name,
                    'description': func_def.get('description', ''),
                    'keywords': getattr(skill, 'tags', []),
                    'usage': getattr(skill, 'instructions', '')[:500] if is_markdown else getattr(skill, 'usage', ''),
                    'handler': self._create_skill_handler(skill),
                    'protocol': 'skill',
                    'format': skill_format,
                    'instance': skill,
                    'tool_definition': tool_def,
                    'anthropic_definition': skill.get_anthropic_tool_definition(),
                    'mcp_definition': tool_def
                }
                self._protocol_map[skill_name] = 'skill'

                vprint(f"{Fore.GREEN}已加载 Skill ({skill_format}): {skill_name}{Style.RESET_ALL}")

        except ImportError as e:
            print(f"{Fore.YELLOW}Skill 协议模块未找到: {e}{Style.RESET_ALL}")
        except Exception as e:
            print(f"{Fore.RED}加载 Skills 失败: {e}{Style.RESET_ALL}")

    def _create_skill_handler(self, skill) -> callable:
        """为 Skill 创建 handler。

        handler 只接受结构化参数（dict 或 kwargs）。传字符串会明确报错，
        不再做「字符串 → kwargs」的猜测解析 —— 那条路径会丢字段
        （content 里的换行、引号装不进空格分隔的字符串）。
        """
        from skills.base import MarkdownSkill

        skill_name = getattr(skill, 'name', '?')

        def handler(arg=None, **kwargs):
            call_kwargs: Dict[str, Any] = {}

            if isinstance(arg, dict):
                call_kwargs.update(arg)
            elif isinstance(arg, str) and arg.strip():
                hint = self.schema_hint(skill_name)
                msg = f"工具 {skill_name} 只接受结构化参数(dict)，收到字符串: {arg[:80]!r}"
                if hint:
                    msg += f"\n{hint}"
                return ToolResult.fail(msg, ErrorCode.INVALID_ARGS, tool_name=skill_name)
            call_kwargs.update(kwargs)

            if isinstance(skill, MarkdownSkill):
                return ToolResult.ok(f"[Skill: {skill.name}]\n{skill.instructions}",
                                     tool_name=skill_name)

            if hasattr(skill, 'run'):
                result = skill.run(**call_kwargs)
                if result.success:
                    return ToolResult.ok(result.message or str(result.data),
                                         tool_name=skill_name)
                # 透传插件自己的错误码：1xx 是参数类，上层据此附 schema 提示；
                # 一律塞 EXEC_FAILED 会让"操作不支持"也变成"执行失败"，模型改不动格式。
                code = int(getattr(result, "error_code", 0) or 0) or ErrorCode.EXEC_FAILED
                return ToolResult.fail(str(result.error), code, tool_name=skill_name)

            return ToolResult.fail(f"未知的技能类型: {type(skill)}",
                                   ErrorCode.NOT_IMPLEMENTED, tool_name=skill_name)

        return handler

    def _get_enabled_plugins(self, plugins_dir: str) -> Optional[List[str]]:
        """获取启用的插件列表"""
        enabled_env = os.environ.get("LIX_ENABLED_PLUGINS")
        if enabled_env is not None:
            if enabled_env == "":
                return []
            return [p.lower() for p in enabled_env.split(",")]

        config_file = os.path.join(os.path.dirname(plugins_dir), "plugins_config.py")
        if os.path.exists(config_file):
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    content = f.read()

                if "# 不启用任何插件" in content:
                    return []

                enabled = []
                for line in content.split('\n'):
                    if line.startswith('ENABLE_') and '= True' in line:
                        name = line.split('=')[0].replace('ENABLE_', '').strip().lower()
                        enabled.append(name)
                return enabled
            except Exception:
                pass

        return None

    def _build_mcp_cache(self) -> None:
        """构建 MCP 工具定义缓存（线程安全）"""
        with self._lock:
            self._mcp_tools_cache = []
            for tool in self._tools.values():
                mcp_def = tool.get('mcp_definition')
                if mcp_def:
                    normalized = self._normalize_mcp_definition(mcp_def)
                    self._mcp_tools_cache.append(normalized)
                else:
                    self._mcp_tools_cache.append(self._generate_mcp_definition(tool))

    def _normalize_mcp_definition(self, mcp_def: Dict[str, Any]) -> Dict[str, Any]:
        """标准化 MCP 工具定义"""
        if 'name' in mcp_def and ('inputSchema' in mcp_def or 'description' in mcp_def):
            return mcp_def

        if mcp_def.get('type') == 'function' and 'function' in mcp_def:
            func = mcp_def['function']
            return {
                "name": func.get('name', ''),
                "description": func.get('description', ''),
                "inputSchema": func.get('parameters', {"type": "object", "properties": {}})
            }

        return mcp_def

    def _generate_mcp_definition(self, tool: Dict[str, Any]) -> Dict[str, Any]:
        """为 Plugin 生成符合 MCP 标准的工具定义"""
        return {
            "name": tool['name'],
            "description": tool.get('description', ''),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "args": {
                        "type": "string",
                        "description": f"命令参数。用法:\\n{tool.get('usage', '')[:1000]}"
                    }
                },
                "required": ["args"]
            }
        }

    # ==================== 外部 MCP 客户端桥接 ====================

    def _load_mcp_servers(self) -> None:
        """连接 config.json 中声明的外部 MCP server，将其工具桥接进统一注册表。

        外部工具以 ``{server}__{tool}`` 命名注册，schema（inputSchema）保真，
        模型可像调用本地工具一样调用外部 MCP 工具。
        """
        if McpClientManager is None:
            return
        try:
            from config import load_config
        except ImportError:
            try:
                from lix_core.config import load_config
            except ImportError:
                return

        try:
            cfg = load_config()
            servers = cfg.get("mcpServers") or {}
        except Exception:
            return

        if not servers:
            return

        if self._mcp_client_manager is None:
            self._mcp_client_manager = McpClientManager()

        # unified_tool_manager.py 位于项目根，故 dirname(__file__) 即项目根
        project_dir = os.path.dirname(os.path.abspath(__file__))

        try:
            self._mcp_client_manager.connect_all(servers, cwd=project_dir)
        except Exception as e:
            print(f"{Fore.YELLOW}加载外部 MCP server 失败: {e}{Style.RESET_ALL}")
            return

        added = 0
        for server_name, tool_def in self._mcp_client_manager.get_all_tools():
            remote_name = tool_def.get("name")
            if not remote_name:
                continue
            local_name = f"{server_name}__{remote_name}"
            mcp_def = {
                "name": local_name,
                "description": tool_def.get("description", ""),
                "inputSchema": tool_def.get("inputSchema", {"type": "object", "properties": {}}),
            }
            handler = self._make_external_handler(server_name, remote_name)
            # instance 存 manager，shutdown 时统一 cleanup（McpClientManager.cleanup 幂等）
            self.register_tool(
                local_name, handler,
                description=mcp_def["description"],
                protocol="mcp",
                mcp_definition=mcp_def,
                instance=self._mcp_client_manager,
            )
            added += 1

        if added:
            n_servers = len(self._mcp_client_manager.get_servers())
            print(f"{Fore.GREEN}已桥接 {added} 个外部 MCP 工具{Style.RESET_ALL}"
                  f"{Fore.BLACK}{Style.BRIGHT} (来自 {n_servers} 个 server){Style.RESET_ALL}")

    def _make_external_handler(self, server_name: str, remote_name: str):
        """为某个外部 MCP 工具生成 handler：解析参数 → call_tool → ToolResult"""
        def handler(args):
            try:
                if isinstance(args, dict):
                    arguments = args
                elif isinstance(args, str) and args.strip().startswith("{"):
                    arguments = json.loads(args)
                else:
                    arguments = {"args": args}
            except (json.JSONDecodeError, TypeError):
                arguments = {"args": args}

            try:
                result_text = self._mcp_client_manager.call_tool(server_name, remote_name, arguments)
                return ToolResult.ok(result_text, tool_name=f"{server_name}__{remote_name}")
            except Exception as e:
                return ToolResult.fail(str(e), ErrorCode.EXEC_FAILED,
                                       tool_name=f"{server_name}__{remote_name}")
        return handler

    # ==================== LSP 协议支持 ====================
    def _load_lsp_servers(self) -> None:
        """加载外部语言服务器（LSP），把真实诊断/智能感知桥接为统一工具。

        配置：config.json 顶层 lspServers = {语言或扩展名: {command, args, env, disabled}}
        单个 server 失败不影响其他 server 与主程序。
        """
        if LspManager is None:
            return
        try:
            from config import load_config
        except ImportError:
            try:
                from lix_core.config import load_config
            except ImportError:
                return

        try:
            cfg = load_config()
            servers = cfg.get("lspServers") or {}
        except Exception:
            return
        if not servers or not isinstance(servers, dict):
            return

        # unified_tool_manager.py 位于项目根，故 dirname(__file__) 即项目根
        project_dir = os.path.dirname(os.path.abspath(__file__))
        norm = project_dir.replace("\\", "/")
        if norm.startswith("/"):
            norm = norm.lstrip("/")
        root_uri = "file:///" + norm

        try:
            manager = LspManager()
            manager.connect_all(servers, cwd=project_dir, root_uri=root_uri)
        except Exception as e:
            print(f"{Fore.YELLOW}加载外部 LSP server 失败: {e}{Style.RESET_ALL}")
            return

        if not manager.get_servers():
            # 没有成功连接的 server（多半是没装），不注册工具
            return

        self._lsp_manager = manager

        # 注册 5 个统一的 LSP 工具（模型可按需调用；由 manager 按扩展名路由）
        lsp_tools = [
            ("lsp__diagnostics", "获取文件的真实语言诊断（错误/警告/提示），来自配置的语言服务器",
             {"file": {"type": "string", "description": "文件路径"}},
             "diagnostics"),
            ("lsp__hover", "获取指定位置的符号悬停信息（类型/文档）",
             {"file": {"type": "string", "description": "文件路径"},
              "line": {"type": "integer", "description": "行号（0 基）"},
              "character": {"type": "integer", "description": "列号（0 基）"}},
             "hover"),
            ("lsp__definition", "跳转到符号的定义位置",
             {"file": {"type": "string", "description": "文件路径"},
              "line": {"type": "integer", "description": "行号（0 基）"},
              "character": {"type": "integer", "description": "列号（0 基）"}},
             "definition"),
            ("lsp__references", "查找符号的所有引用位置",
             {"file": {"type": "string", "description": "文件路径"},
              "line": {"type": "integer", "description": "行号（0 基）"},
              "character": {"type": "integer", "description": "列号（0 基）"}},
             "references"),
            ("lsp__completion", "获取指定位置的代码补全项",
             {"file": {"type": "string", "description": "文件路径"},
              "line": {"type": "integer", "description": "行号（0 基）"},
              "character": {"type": "integer", "description": "列号（0 基）"}},
             "completion"),
        ]
        for tool_name, desc, props, method in lsp_tools:
            mcp_def = {
                "name": tool_name,
                "description": desc,
                "inputSchema": {
                    "type": "object",
                    "properties": props,
                    "required": list(props.keys()),
                },
            }
            handler = self._make_lsp_handler(method)
            self.register_tool(
                tool_name, handler,
                description=desc,
                protocol="lsp",
                mcp_definition=mcp_def,
                instance=self._lsp_manager,
            )

        n_servers = len(manager.get_servers())
        print(f"{Fore.GREEN}已桥接 LSP 智能感知{Style.RESET_ALL}"
              f"{Fore.BLACK}{Style.BRIGHT} (来自 {n_servers} 个语言服务器){Style.RESET_ALL}")

    def _make_lsp_handler(self, method: str):
        """为某个 LSP 能力生成 handler：解析参数 → 调用 manager → ToolResult"""
        def handler(args):
            try:
                if isinstance(args, dict):
                    params = args
                elif isinstance(args, str) and args.strip().startswith("{"):
                    params = json.loads(args)
                else:
                    params = {"args": args}
            except (json.JSONDecodeError, TypeError):
                params = {"args": args}

            file_path = params.get("file") or params.get("path") or ""
            line = int(params.get("line", 0) or 0)
            character = int(params.get("character", 0) or 0)
            if not file_path:
                return ToolResult.fail("缺少 file 参数", ErrorCode.INVALID_PARAM,
                                       tool_name=f"lsp__{method}")

            try:
                if method == "diagnostics":
                    result_text = self._lsp_manager.diagnostics(file_path)
                elif method == "hover":
                    result_text = self._lsp_manager.hover(file_path, line, character)
                elif method == "definition":
                    result_text = self._lsp_manager.definition(file_path, line, character)
                elif method == "references":
                    result_text = self._lsp_manager.references(file_path, line, character)
                elif method == "completion":
                    result_text = self._lsp_manager.completion(file_path, line, character)
                else:
                    return ToolResult.fail(f"未知 LSP 方法: {method}", ErrorCode.NOT_IMPLEMENTED,
                                           tool_name=f"lsp__{method}")
                return ToolResult.ok(result_text, tool_name=f"lsp__{method}")
            except Exception as e:
                return ToolResult.fail(str(e), ErrorCode.EXEC_FAILED,
                                       tool_name=f"lsp__{method}")
        return handler

    def get_lsp_context(self) -> str:
        """返回 LSP 诊断汇总（供系统提示自动注入模型上下文）"""
        if self._lsp_manager is None:
            return ""
        try:
            return self._lsp_manager.get_context()
        except Exception:
            return ""

    # ==================== 公共 API ====================

    @property
    def tools(self) -> List[Dict[str, Any]]:
        """获取所有工具列表（兼容 LiuginManager 接口）"""
        return list(self._tools.values())

    def get_tool(self, name: str) -> Optional[Dict[str, Any]]:
        """获取指定工具"""
        return self._tools.get(name)

    def get_protocol(self, name: str) -> Optional[str]:
        """获取工具使用的协议"""
        return self._protocol_map.get(name)

    # 参数类错误的识别前缀：命中就把 schema 一起回给模型，让它自己改对
    _ARG_ERROR_MARKERS = ("缺少", "需要", "参数", "格式", "不支持的操作", "无效")

    def schema_hint(self, tool_name: str) -> str:
        """把工具的入参 schema 压成一行可读提示，用于错误回执。

        模型调错格式时，光说"参数不对"它改不动；带上字段名、类型、
        枚举和必填标记，它下一轮就能自己修正。
        """
        tool = self._tools.get(tool_name)
        if not tool:
            return ""
        schema = (tool.get('mcp_definition') or {}).get('inputSchema') or {}
        props = schema.get('properties') or {}
        if not props:
            return ""
        required = set(schema.get('required') or [])

        segs = []
        for pname, spec in props.items():
            if not isinstance(spec, dict):
                spec = {}
            ptype = spec.get('type', 'string')
            seg = f"{pname}({ptype}"
            enum = spec.get('enum')
            if enum:
                seg += "，可选: " + "/".join(str(e) for e in enum)
            desc = (spec.get('description') or '').strip().replace("\n", " ")
            if desc:
                seg += "，" + desc[:50]
            seg += ")"
            if pname in required:
                seg += "[必填]"
            segs.append(seg)

        return f"{tool_name} 的正确参数: " + ", ".join(segs)

    # 这些工具的输出由外部程序产生，"无效/格式/参数"是对方的报错，不是调用方写错了。
    _ARG_ERROR_EXEMPT = frozenset({"cmd_executor", "network_tools", "browser_auto"})

    def _arg_error_receipt(self, tool_name: str, message: str, error_code=None) -> str:
        """参数类错误补上 schema + 重试指引；其它错误原样返回。

        弱模型拿到"参数不对"容易转去问用户，所以这里明确要求它按格式重试，
        而不是把错误当成人话去讨论。

        判据是错误码（1xx = 参数类），不是文本关键词。旧版靠关键词命中，
        而 cmd_executor 跑 `dir /b` 时输出「无效开关 - "/"」，命令自己报错
        却被判成"你参数写错了，按格式重新调用" —— 模型会反复重调同一条命令。
        """
        hint = self.schema_hint(tool_name)
        if not hint:
            return message

        if error_code is not None:
            try:
                is_arg_error = 100 <= int(error_code) < 200
            except (TypeError, ValueError):
                is_arg_error = False
            if not is_arg_error:
                return message
        else:
            # 老插件不带错误码：只对非输出型工具退回关键词判断
            if tool_name in self._ARG_ERROR_EXEMPT:
                return message
            if not any(m in message for m in self._ARG_ERROR_MARKERS):
                return message

        return (f"{message}\n{hint}\n"
                f"→ 这是参数格式问题，请立刻按上面的参数格式重新调用 {tool_name}，"
                f"不要改成文字回复或反问用户。")

    # 操作级必填补充：schema 只写「operation 必填」，具体操作要哪些字段
    # 只有工具自己知道。这里覆盖已知写工具的高频操作，让"缺 content"能被
    # 直接说成缺 content，而不是被安全层拒掉或抛成运行期异常。
    _OP_REQUIRED = {
        "file_manager": {
            "write": ["path", "content"], "append": ["path", "content"],
            "copy": ["path", "destination"], "move": ["path", "destination"],
            "delete": ["path"], "read": ["path"], "info": ["path"],
            "mkdir": ["path"], "search": ["pattern"],
        },
        "code_editor": {
            "create": ["path", "content"], "write": ["path", "content"],
            "edit": ["path", "old_text", "new_text"],
            "insert": ["path", "content", "line_number"],
            "delete_lines": ["path", "start_line"], "multi": ["operations"],
            "read_range": ["path"], "find": ["pattern"], "regex": ["pattern"],
        },
    }

    def validate_args(self, tool_name: str, args: dict) -> str:
        """按 inputSchema + 操作级必填预校验参数，返回错误回执（空串表示通过）。

        必须在安全检查之前调用：缺参数是格式问题，不该被报成"操作被拒绝"。
        错误文案里带上完整 schema，模型下一轮能自己改对，而不是反问用户。
        """
        tool = self._tools.get(tool_name)
        if not tool or not isinstance(args, dict):
            return ""
        schema = (tool.get('mcp_definition') or {}).get('inputSchema') or {}
        props = schema.get('properties') or {}
        if not props:
            return ""

        handler = tool.get('instance') or tool.get('handler')
        aliases = getattr(handler, '_OP_ALIASES', None) or {}
        raw_op = args.get('operation')
        if not isinstance(raw_op, str) or not raw_op.strip():
            raw_op = args.get('action')
        op = raw_op.strip().lower() if isinstance(raw_op, str) else ""
        op = aliases.get(op, op)

        # 1) schema 级必填
        required = [r for r in (schema.get('required') or []) if r in props]
        # 空字符串是合法取值：写一个空文件（__init__.py、.gitkeep）就是 content=""，
        # 实测被当成「缺少必填参数」拒掉，模型只能改写成空行绕过 —— 产物就不是空文件了。
        # 只对明确可以为空的字段放行；path/command 这类留空照样算缺失。
        missing = [r for r in required
                   if r not in args or args.get(r) is None
                   or (args.get(r) == "" and r not in EMPTY_OK_FIELDS)]
        # 2) 操作级必填（仅对已知写工具）
        for field in self._OP_REQUIRED.get(tool_name, {}).get(op, []):
            if (field in props and field not in missing
                    and (args.get(field) is None
                         or (args.get(field) == "" and field not in EMPTY_OK_FIELDS))):
                missing.append(field)
        if missing:
            hint = self.schema_hint(tool_name)
            return (f"{tool_name} 缺少必填参数: {', '.join(missing)}\n{hint}\n"
                    f"→ 这是参数缺失，请按上面的格式补齐后重新调用 {tool_name}，"
                    f"不要改成文字回复或反问用户。")

        # 3) 枚举校验（operation 先过别名，别名命中也算合法）
        bad = []
        for pname, spec in props.items():
            if pname not in args or not isinstance(spec, dict):
                continue
            val = args.get(pname)
            enum = spec.get('enum')
            if not enum or val in (None, ""):
                continue
            v = str(val).strip().lower()
            if v in enum or aliases.get(v) in enum:
                continue
            if any(str(e).lower() == v for e in enum):
                continue
            bad.append(f"{pname}={val!r} 不在可选值 {enum}")
        if bad:
            hint = self.schema_hint(tool_name)
            return (f"{tool_name} 参数取值非法: {'; '.join(bad)}\n{hint}\n"
                    f"→ 请改用上面的可选值重新调用 {tool_name}。")
        return ""

    def execute(self, tool_name: str, args=None, **kwargs) -> ToolResult:
        """执行工具调用，返回 ToolResult。

        参数统一为结构化 dict：``args`` 传 dict，或用 kwargs 展开。
        字符串入口已废弃，传字符串会明确报错，并把正确 schema 一起返回，
        让模型下一轮自己改正。
        """
        with self._lock:
            tool = self._tools.get(tool_name)

        if not tool:
            return ToolResult.fail(f"未找到工具: {tool_name}", ErrorCode.NOT_FOUND, tool_name=tool_name)

        if isinstance(args, dict):
            call_kwargs = {**args, **kwargs}
        elif isinstance(args, str) and args.strip():
            hint = self.schema_hint(tool_name)
            msg = f"工具 {tool_name} 只接受结构化参数(dict)，收到字符串: {args[:80]!r}"
            if hint:
                msg += f"\n{hint}"
            return ToolResult.fail(msg, ErrorCode.INVALID_ARGS, tool_name=tool_name)
        else:
            call_kwargs = dict(kwargs)

        try:
            result = tool['handler'](call_kwargs)
            if isinstance(result, ToolResult):
                result.tool_name = tool_name
                if not result.success:
                    result.error_message = self._arg_error_receipt(
                        tool_name, result.error_message, getattr(result, "error_code", None))
                return result
            return ToolResult.ok(result if result is not None else "执行完成", tool_name=tool_name)

        except Exception as e:
            logger.exception(f"工具 {tool_name} 执行异常")
            return ToolResult.fail(str(e), ErrorCode.INTERNAL_ERROR, tool_name=tool_name)

    # ==================== MCP 协议支持 ====================

    def get_mcp_tools(self) -> List[Dict[str, Any]]:
        """获取 MCP 格式的工具定义列表"""
        with self._lock:
            if self._mcp_tools_cache is None:
                self._build_mcp_cache()
            return self._mcp_tools_cache.copy()

    def mcp_call(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """MCP 格式的工具调用入口。arguments 原样透传给 Skill。"""
        tool = self._tools.get(tool_name)

        if not tool:
            return ToolResult.fail(f"未找到工具: {tool_name}", ErrorCode.NOT_FOUND, tool_name=tool_name).to_mcp()

        try:
            result = tool['handler'](arguments or {})
            if isinstance(result, ToolResult):
                result.tool_name = tool_name
                if not result.success:
                    result.error_message = self._arg_error_receipt(
                        tool_name, result.error_message, getattr(result, "error_code", None))
                return result.to_mcp()
            return ToolResult.ok(result or "执行完成", tool_name=tool_name).to_mcp()

        except Exception as e:
            logger.exception(f"MCP 调用 {tool_name} 异常")
            return ToolResult.fail(str(e), ErrorCode.INTERNAL_ERROR, tool_name=tool_name).to_mcp()

    def _mcp_success(self, text: str) -> Dict[str, Any]:
        """MCP 成功响应（兼容旧接口，推荐用 ToolResult.ok().to_mcp()）"""
        return ToolResult.ok(text).to_mcp()

    def _mcp_error(self, error_msg: str) -> Dict[str, Any]:
        """MCP 错误响应（兼容旧接口，推荐用 ToolResult.fail().to_mcp()）"""
        return ToolResult.fail(error_msg).to_mcp()

    # ==================== 兼容性 API ====================

    def get_openai_tools(self) -> List[Dict[str, Any]]:
        """获取 OpenAI Function Calling 格式的工具定义"""
        tools = []
        for mcp_def in self.get_mcp_tools():
            tools.append({
                "type": "function",
                "function": {
                    "name": mcp_def.get("name", ""),
                    "description": mcp_def.get("description", ""),
                    "parameters": mcp_def.get("inputSchema", {"type": "object", "properties": {}})
                }
            })
        return tools

    def get_anthropic_tools(self) -> List[Dict[str, Any]]:
        """获取 Anthropic Tool Use 格式的工具定义"""
        tools = []
        for mcp_def in self.get_mcp_tools():
            tools.append({
                "name": mcp_def.get("name", ""),
                "description": mcp_def.get("description", ""),
                "input_schema": mcp_def.get("inputSchema", {"type": "object", "properties": {}})
            })
        return tools

    def search_tools(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """搜索工具：支持多词、自然语言与下划线/连字符混合查询，附带完整 input_schema。"""
        import re as _re
        q = (query or "").strip()
        if not q:
            return []
        query_lower = q.lower()
        tokens = self._expand_query_tokens(query_lower)

        matches = []
        for tool in self._tools.values():
            score = self._score_tokens(tool, tokens, query_lower)
            if score > 0:
                mcp_def = tool.get('mcp_definition') or {}
                input_schema = (mcp_def.get('inputSchema')
                                or (tool.get('tool_definition') or {}).get('function', {}).get('parameters')
                                or {})
                matches.append({
                    'name': tool['name'],
                    'description': tool['description'],
                    'usage': tool.get('usage', ''),
                    'keywords': list(tool.get('keywords', [])),
                    'protocol': tool.get('protocol', 'skill'),
                    'instance': tool.get('instance'),
                    'input_schema': input_schema,
                    'score': score
                })

        matches.sort(key=lambda x: x['score'], reverse=True)
        return matches[:limit]

    @staticmethod
    def _expand_query_tokens(query_lower: str):
        import re as _re
        raw = _re.findall(r'[a-z0-9]+|[\u4e00-\u9fff]+', query_lower)
        tokens = []
        for t in raw:
            if t not in tokens:
                tokens.append(t)
            # 连续中文长段补充 2 字滑窗子词，解决「文件读取」不在整句描述中的漏召回
            if len(t) >= 3 and all('\u4e00' <= ch <= '\u9fff' for ch in t):
                for i in range(len(t) - 1):
                    sub = t[i:i + 2]
                    if sub not in tokens:
                        tokens.append(sub)
        return tokens

    @staticmethod
    def _score_tokens(tool: Dict, tokens: list, full_q: str) -> int:
        name = tool.get('name', '').lower()
        name_norm = name.replace('-', '').replace('_', '')
        desc = (tool.get('description') or '').lower()
        kws = [str(kw).lower() for kw in tool.get('keywords', [])]
        score = 0

        q_norm = full_q.replace('-', '').replace('_', '').replace(' ', '')
        if full_q == name or q_norm == name_norm:
            return 1000
        if full_q and (full_q in name or q_norm in name_norm):
            score += 80

        for tok in tokens:
            tok_norm = tok.replace('_', '')
            best = 0
            if tok == name or (len(tok_norm) >= 2 and tok_norm in name_norm):
                best = 50 if len(tok) >= 2 else 15
            for kw in kws:
                if tok in kw or (len(tok_norm) >= 2 and tok_norm in kw):
                    best = max(best, 30)
            if tok in desc:
                best = max(best, 18)
            score += best
        return score

    def _score_tool_match(self, tool: Dict, query_lower: str, query_normalized: str) -> int:
        """兼容旧调用入口的打分函数"""
        return self._score_tokens(tool, self._expand_query_tokens(query_lower), query_lower)

    def register_tool(self, name: str, handler: callable, description: str = "",
                      protocol: str = "custom", mcp_definition: Dict = None, **kwargs) -> None:
        """动态注册工具"""
        with self._lock:
            self._tools[name] = {
                'name': name,
                'description': description,
                'handler': handler,
                'protocol': protocol,
                'mcp_definition': mcp_definition,
                **kwargs
            }
            self._protocol_map[name] = protocol

            if self._mcp_tools_cache is not None:
                if mcp_definition:
                    self._mcp_tools_cache.append(mcp_definition)
                else:
                    self._mcp_tools_cache.append(self._generate_mcp_definition(self._tools[name]))

    def unregister_tool(self, name: str) -> bool:
        """注销工具"""
        with self._lock:
            if name in self._tools:
                instance = self._tools[name].get('instance')
                if instance and hasattr(instance, 'cleanup'):
                    try:
                        instance.cleanup()
                    except Exception:
                        pass
                del self._tools[name]
                del self._protocol_map[name]
                self._build_mcp_cache()
                return True
            return False

    def get_all_tools_info(self) -> List[Dict[str, Any]]:
        """获取所有工具的简要信息，用于系统提示词"""
        result = []
        for tool in self._tools.values():
            result.append({
                'name': tool['name'],
                'description': tool.get('description', ''),
                'keywords': tool.get('keywords', []),
                'protocol': tool.get('protocol', ''),
            })
        return result

    def get_tool_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        """根据名称获取工具（兼容 LiuginManager 接口）"""
        return self._tools.get(name)

    def get_skills_system_prompt(self) -> str:
        """获取所有技能的系统提示词"""
        skill_prompts = []

        for name, tool in self._tools.items():
            if tool['protocol'] == 'skill':
                instance = tool.get('instance')
                if instance:
                    instructions = getattr(instance, 'instructions', '')
                    scripts_dir = getattr(instance, 'scripts_dir', '')

                    prompt_parts = [f"## 技能: {name}"]
                    prompt_parts.append(f"描述: {tool['description']}")

                    if instructions:
                        prompt_parts.append(f"\n{instructions}")

                    if scripts_dir:
                        prompt_parts.append(f"\n脚本目录: {scripts_dir}")

                    skill_prompts.append('\n'.join(prompt_parts))

        if skill_prompts:
            header = "# 已加载的 Agent Skills\n以下技能可用于执行特定任务，调用方式与工具相同：\n"
            return header + '\n\n---\n\n'.join(skill_prompts)

        return ""

    def get_tools_prompt(self) -> str:
        """获取工具使用提示词（兼容旧接口）"""
        prompts = []

        plugin_tools = [t for t in self._tools.values() if t['protocol'] == 'liugin']
        if plugin_tools:
            prompts.append("## Liugin 工具")
            for tool in plugin_tools:
                usage = tool.get('usage', '')
                if usage:
                    prompts.append(f"### {tool['name']}\n{usage}\n")

        skills_prompt = self.get_skills_system_prompt()
        if skills_prompt:
            prompts.append(skills_prompt)

        return '\n\n'.join(prompts)

    # ==================== MCP Server 模式支持 ====================

    def get_mcp_server_info(self) -> Dict[str, Any]:
        """获取 MCP Server 信息"""
        return {
            "name": "lix-tool-server",
            "version": "1.0.0",
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {"listChanged": True}}
        }

    def handle_mcp_request(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """处理 MCP 协议请求"""
        method = request.get('method', '')
        params = request.get('params', {})
        req_id = request.get('id')

        result = None
        error = None

        try:
            if method == 'tools/list':
                result = {"tools": self.get_mcp_tools()}

            elif method == 'tools/call':
                tool_name = params.get('name')
                arguments = params.get('arguments', {})
                if not tool_name:
                    error = {"code": -32602, "message": "Missing tool name"}
                else:
                    result = self.mcp_call(tool_name, arguments)

            elif method == 'initialize':
                result = self.get_mcp_server_info()

            elif method == 'ping':
                result = {}

            else:
                error = {"code": -32601, "message": f"Method not found: {method}"}

        except Exception as e:
            error = {"code": -32603, "message": str(e)}

        response = {"jsonrpc": "2.0", "id": req_id}
        if error:
            response["error"] = error
        else:
            response["result"] = result

        return response
