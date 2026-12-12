"""
Agent Skills 协议基类
支持两种格式:
1. 标准开源格式: SKILL.md (YAML frontmatter + Markdown)
2. Python 类格式: Skill 子类 (用于需要代码执行的技能)
"""

import os
import threading
import importlib
import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Any, Union


class ParameterType(Enum):
    """参数类型枚举 - 映射到 JSON Schema"""
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    ARRAY = "array"
    OBJECT = "object"


@dataclass
class SkillParameter:
    """技能参数定义"""
    name: str
    param_type: ParameterType
    description: str
    required: bool = True
    default: Any = None
    enum: Optional[List[Any]] = None
    
    def to_json_schema(self) -> Dict[str, Any]:
        """转换为 JSON Schema 格式"""
        schema = {
            "type": self.param_type.value,
            "description": self.description
        }
        if self.enum:
            schema["enum"] = self.enum
        return schema


@dataclass
class SkillResult:
    """技能执行结果"""
    success: bool
    data: Any = None
    message: str = ""
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    # 与 lix_core.tool_result.ErrorCode 对齐（不 import，避免 skills 反向依赖）：
    # 0=成功 1xx=参数类 2xx=资源类 3xx=执行类。上层按它决定回执措辞，
    # 丢了就会被一律当成"执行失败"，参数错误也就没法提示模型改格式。
    error_code: int = 0
    
    def __str__(self) -> str:
        if self.success:
            return self.message or str(self.data)
        return f"Error: {self.error}"
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "data": self.data,
            "message": self.message,
            "error": self.error,
            "metadata": self.metadata
        }


class Skill(ABC):
    """技能基类 - 用于 Python 实现的技能"""
    
    def __init__(self):
        self.name: str = ""
        self.description: str = ""
        self.version: str = "1.0.0"
        self.author: str = ""
        self.tags: List[str] = []
        self._cli = None
    
    @property
    @abstractmethod
    def parameters(self) -> List[SkillParameter]:
        pass
    
    @abstractmethod
    def execute(self, **kwargs) -> SkillResult:
        pass
    
    def set_cli(self, cli) -> None:
        self._cli = cli
    
    def get_tool_definition(self) -> Dict[str, Any]:
        """获取 OpenAI 格式的工具定义"""
        properties = {}
        required = []
        for param in self.parameters:
            properties[param.name] = param.to_json_schema()
            if param.required:
                required.append(param.name)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required
                }
            }
        }
    
    def get_anthropic_tool_definition(self) -> Dict[str, Any]:
        """获取 Anthropic 格式的工具定义"""
        properties = {}
        required = []
        for param in self.parameters:
            properties[param.name] = param.to_json_schema()
            if param.required:
                required.append(param.name)
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": required
            }
        }
    
    def run(self, **kwargs) -> SkillResult:
        """执行技能（带参数验证）"""
        error = self._validate_parameters(**kwargs)
        if error:
            return SkillResult(success=False, error=error)
        return self.execute(**kwargs)
    
    def _validate_parameters(self, **kwargs) -> Optional[str]:
        """验证参数"""
        for param in self.parameters:
            if param.required and param.name not in kwargs:
                return f"缺少必需参数: {param.name}"
        return None


class LiuginSkill(Skill):
    """插件迁移基类：参数用 JSON Schema 声明，执行入口统一是 execute(**kwargs)。

    子类只需要做三件事：
      1. ``__init__`` 里设 ``name`` / ``description`` / ``tags``
      2. 覆盖 ``input_schema`` property，返回 JSON Schema（type=object）
      3. 实现 ``execute(**kwargs)``

    不再提供 ``handle(str)``，也不再提供 ``convert_mcp_args``。
    参数从模型到执行层全程是 dict，不存在"压成字符串再解析"的环节。

    与 ``Skill`` 的区别仅在于参数声明方式：``Skill`` 用 ``SkillParameter``
    列表，这里直接用原始 JSON Schema，迁移时可以把旧 ``get_mcp_definition()``
    里的 ``inputSchema`` 整段搬过来。
    """

    # 子类可覆盖
    tags: List[str] = []
    usage: str = ""

    @property
    def cli(self):
        """插件习惯用 self.cli，基类内部存 _cli，这里做统一。"""
        return getattr(self, '_cli', None)

    @cli.setter
    def cli(self, value):
        self._cli = value

    @property
    def input_schema(self) -> Dict[str, Any]:
        """子类覆盖：返回 JSON Schema（type=object）。"""
        return {"type": "object", "properties": {}, "required": []}

    # ── 声明式执行 ──
    # 子类覆盖这两个方法即可，不需要自己写 execute：
    #   _rules()    -> {operation: [(dict字段, 标志位或None[, 必填位置]), ...]}
    #   _handlers() -> {operation: 绑定了 self 的处理函数}
    # execute 负责：取 operation → 按规则拼参数列表 → 按位置展开调 handler → 归一结果。
    # 注意：handler 收到的是**按 rules 声明顺序展开的位置参数**，不是列表。
    _OP_ALIASES: Dict[str, str] = {}

    def _rules(self) -> Dict[str, List[tuple]]:
        return {}

    def _handlers(self) -> Dict[str, Any]:
        return {}

    def execute(self, **kwargs) -> SkillResult:
        operation = str(kwargs.get("operation", "") or "").strip().lower()
        operation = self._OP_ALIASES.get(operation, operation)

        if not operation:
            return SkillResult(success=False, error="缺少参数: operation")

        rules = self._rules()
        handlers = self._handlers()

        if operation not in rules or operation not in handlers:
            supported = ", ".join(rules.keys()) or "（无）"
            # 前缀已经会加上「不支持的操作」，这里不再重复同一句话
            return SkillResult(success=False, error=f"未知操作 '{operation}'。支持: {supported}")

        parts = self._build_parts(kwargs, rules[operation])
        return self._wrap(handlers[operation](*parts))

    @property
    def parameters(self) -> List[SkillParameter]:
        """从 input_schema 反推 SkillParameter 列表（满足基类抽象 + 参数校验）。"""
        schema = self.input_schema or {}
        props = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        out: List[SkillParameter] = []
        for pname, spec in props.items():
            if not isinstance(spec, dict):
                continue
            try:
                ptype = ParameterType(spec.get("type", "string"))
            except ValueError:
                ptype = ParameterType.STRING
            out.append(SkillParameter(
                name=pname,
                param_type=ptype,
                description=spec.get("description", ""),
                required=pname in required,
                default=spec.get("default"),
                enum=spec.get("enum"),
            ))
        return out

    def get_tool_definition(self) -> Dict[str, Any]:
        """OpenAI FC 格式。直接用 input_schema，不经过 SkillParameter 的裁剪。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            }
        }

    def get_anthropic_tool_definition(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema or {"type": "object", "properties": {}},
        }

    def get_tool_info(self) -> Dict[str, Any]:
        """兼容旧的工具信息接口。"""
        return {
            "name": self.name,
            "description": self.description,
            "keywords": list(self.tags or []),
            "usage": self.usage,
        }

    def get_mcp_definition(self) -> Dict[str, Any]:
        """兼容旧的 MCP 定义接口（供统一管理器构建缓存）。"""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema or {"type": "object", "properties": {}},
        }

    def run(self, **kwargs) -> SkillResult:
        """执行入口。**kwargs 原样进入 execute，不做任何字符串转换。

        有些插件的 execute 仍返回 ToolResult，这里统一归一成 SkillResult，
        否则调用方取 ``result.error`` 会炸（ToolResult 的字段叫 error_message）。
        """
        error = self._validate_parameters(**kwargs)
        if error:
            return SkillResult(success=False, error=error, error_code=100)
        return self._wrap(self.execute(**kwargs))

    def _cmd(self, args: str, fields: List[str]) -> str:
        """斜杠命令入口：把 ``/tool add 30m 开会`` 这类手打字符串按字段切开。

        只用于 CLI 斜杠命令，不参与 FC 路径。最后一个字段吃掉剩余全部内容。
        """
        text = (args or "").strip()
        if not text:
            return self.usage

        parts = text.split(maxsplit=max(0, len(fields) - 1))
        kwargs: Dict[str, Any] = {}
        for i, field in enumerate(fields):
            if i < len(parts):
                kwargs[field] = parts[i]

        result = self.execute(**kwargs)
        return result.message if result.success else f"错误: {result.error}"

    @staticmethod
    def _wrap(result) -> SkillResult:
        """把插件内部的 ToolResult / str 归一成 SkillResult。"""
        if isinstance(result, SkillResult):
            return result
        # ToolResult（duck typing，避免 skills 包反向依赖 lix_core）
        if hasattr(result, 'success') and hasattr(result, 'error_message'):
            if result.success:
                return SkillResult(success=True, message=str(getattr(result, 'data', '') or ''))
            return SkillResult(success=False,
                               error=result.error_message or str(getattr(result, 'data', '') or '执行失败'),
                               error_code=int(getattr(result, 'error_code', 0) or 0))
        return SkillResult(success=True, message=str(result if result is not None else "执行完成"))

    @staticmethod
    def _build_parts(arguments: Dict[str, Any], order: List[tuple]) -> List[str]:
        """按 (字段名, 标志位[, 必填位置]) 声明顺序把 dict 拼成参数列表。

        ``order`` 形如 ``[("path", None), ("content", "-c")]``。
        第三项为 True 时表示该位置**总是**占位：值缺失就传空串，
        用于 ``fn(path, rest)`` 这种固定两个位置参数的处理器。

        返回列表而不是字符串：内容里的空格、换行、引号都原样保留一个元素，
        不会像 ``" ".join()`` 那样被后续 split 破坏。
        """
        parts: List[str] = []
        for entry in order:
            key, flag = entry[0], entry[1]
            always = len(entry) > 2 and bool(entry[2])
            value = arguments.get(key)
            if value is None or value == "" or value is False:
                if always:
                    parts.append("")
                continue
            if isinstance(value, bool):
                if flag:
                    parts.append(flag)
                elif always:
                    parts.append("")
                continue
            if flag:
                parts.extend([flag, str(value)])
            else:
                parts.append(str(value))
        return parts


@dataclass
class MarkdownSkill:
    """Markdown 格式的技能 (标准 Agent Skills 格式)"""
    name: str
    description: str
    version: str = "1.0.0"
    author: str = ""
    license: str = "MIT"
    tools: List[str] = field(default_factory=list)
    instructions: str = ""
    file_path: str = ""
    scripts_dir: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)  # 从 frontmatter 解析
    
    def get_tool_definition(self) -> Dict[str, Any]:
        """获取 OpenAI 格式的工具定义 - 从元数据动态生成"""
        properties = {}
        required = []
        
        if self.parameters:
            # 从 frontmatter 中的 parameters 生成
            for name, schema in self.parameters.items():
                if isinstance(schema, dict):
                    properties[name] = schema
                    if schema.get("required", False):
                        required.append(name)
        else:
            # Markdown 技能没有可执行代码，执行时只把 instructions 原文返回。
            # 这里不声明任何参数：以前声明 operation + args 会让模型以为
            # 传字符串就能驱动它，实际参数被完全忽略。
            properties = {}
            required = []
        
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required
                }
            }
        }
    
    def get_anthropic_tool_definition(self) -> Dict[str, Any]:
        """获取 Anthropic 格式的工具定义"""
        tool_def = self.get_tool_definition()
        func = tool_def.get("function", {})
        return {
            "name": func.get("name", self.name),
            "description": func.get("description", self.description),
            "input_schema": func.get("parameters", {"type": "object", "properties": {}})
        }


class SkillLoader:
    """技能加载器 - 支持标准 SKILL.md 和 Python 类两种格式"""
    
    def __init__(self, skills_dir: str = None):
        self.skills_dir = skills_dir
        self._skills: Dict[str, Union[Skill, MarkdownSkill]] = {}
        self._lock = threading.RLock()
    
    @property
    def skills(self) -> Dict[str, Union[Skill, MarkdownSkill]]:
        return self._skills.copy()
    
    def discover_skills(self, skills_dir: str = None) -> List[Dict[str, str]]:
        """发现所有技能"""
        search_dir = skills_dir or self.skills_dir
        if not search_dir or not os.path.isdir(search_dir):
            return []
        
        discovered = []
        for item in os.listdir(search_dir):
            item_path = os.path.join(search_dir, item)
            
            # 跳过特殊文件
            if item in ('__init__.py', 'base.py') or item.startswith('_') or item.startswith('.'):
                continue
            
            # SKILL.md 格式 (目录)
            skill_md = os.path.join(item_path, "SKILL.md")
            if os.path.isdir(item_path) and os.path.isfile(skill_md):
                discovered.append({"name": item, "type": "markdown", "path": skill_md})
            
            # Python 单文件格式
            elif item.endswith('.py') and os.path.isfile(item_path):
                discovered.append({"name": item[:-3], "type": "python", "path": item_path})
        
        return discovered
    
    def parse_skill_md(self, file_path: str) -> Optional[MarkdownSkill]:
        """解析 SKILL.md 文件"""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # 解析 YAML frontmatter
            if not content.startswith('---'):
                return None
            
            end_idx = content.find('---', 3)
            if end_idx == -1:
                return None
            
            frontmatter = content[3:end_idx].strip()
            instructions = content[end_idx + 3:].strip()
            
            # 解析 YAML (简化版)
            metadata = {}
            current_list = None
            current_key = None
            
            for line in frontmatter.split('\n'):
                stripped = line.strip()
                if not stripped:
                    continue
                
                # 列表项
                if stripped.startswith('- '):
                    if current_key and current_key not in metadata:
                        metadata[current_key] = []
                    if current_key and isinstance(metadata.get(current_key), list):
                        metadata[current_key].append(stripped[2:])
                    continue
                
                # 键值对
                if ':' in line:
                    current_key = None
                    colon_idx = line.index(':')
                    key = line[:colon_idx].strip()
                    value = line[colon_idx + 1:].strip()
                    
                    if value:
                        # 处理列表格式 [a, b, c]
                        if value.startswith('[') and value.endswith(']'):
                            value = [v.strip() for v in value[1:-1].split(',') if v.strip()]
                        metadata[key] = value
                    else:
                        current_key = key
                        current_list = []
            
            skill_dir = os.path.dirname(file_path)
            scripts_dir = os.path.join(skill_dir, "scripts")
            
            # 解析参数定义 (从 frontmatter 中的 parameters 字段)
            parameters = {}
            if "parameters" in metadata and isinstance(metadata["parameters"], dict):
                parameters = metadata["parameters"]
            elif "params" in metadata and isinstance(metadata["params"], dict):
                parameters = metadata["params"]
            
            return MarkdownSkill(
                name=metadata.get('name', os.path.basename(skill_dir)),
                description=metadata.get('description', ''),
                version=metadata.get('version', '1.0.0'),
                author=metadata.get('author', ''),
                license=metadata.get('license', 'MIT'),
                tools=metadata.get('tools', []) if isinstance(metadata.get('tools'), list) else [],
                instructions=instructions,
                file_path=file_path,
                scripts_dir=scripts_dir if os.path.isdir(scripts_dir) else ""
            )
            
        except Exception as e:
            print(f"解析 SKILL.md 失败 ({file_path}): {e}")
            return None
    
    def load_skill(self, skill_info: Dict[str, str]) -> Optional[Union[Skill, MarkdownSkill]]:
        """加载单个技能"""
        skill_type = skill_info.get('type')
        skill_path = skill_info.get('path')
        skill_name = skill_info.get('name')
        
        if skill_type == "markdown":
            skill = self.parse_skill_md(skill_path)
            if skill:
                self._skills[skill.name] = skill
                return skill
        
        elif skill_type == "python":
            try:
                # 动态导入 Python 模块
                spec = importlib.util.spec_from_file_location(skill_name, skill_path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                
                # 查找 Skill 子类
                for name, obj in inspect.getmembers(module, inspect.isclass):
                    if issubclass(obj, Skill) and obj is not Skill:
                        skill = obj()
                        self._skills[skill.name] = skill
                        return skill
                        
            except Exception as e:
                print(f"加载 Python 技能 '{skill_name}' 失败: {e}")
        
        return None
    
    def load_all_skills(self, skills_dir: str = None) -> Dict[str, Union[Skill, MarkdownSkill]]:
        """加载所有技能"""
        discovered = self.discover_skills(skills_dir)
        
        for skill_info in discovered:
            self.load_skill(skill_info)
        
        return self.skills
    
    def get_skill(self, name: str) -> Optional[Union[Skill, MarkdownSkill]]:
        """获取已加载的技能"""
        return self._skills.get(name)
    
    def get_all_tool_definitions(self, format: str = "openai") -> List[Dict]:
        """获取所有技能的工具定义"""
        definitions = []
        for skill in self._skills.values():
            if format == "anthropic":
                definitions.append(skill.get_anthropic_tool_definition())
            else:
                definitions.append(skill.get_tool_definition())
        return definitions
    
    def get_skill(self, name: str) -> Optional[Union[Skill, MarkdownSkill]]:
        """获取已加载的技能"""
        return self._skills.get(name)
    
    def get_all_tool_definitions(self, format: str = "openai") -> List[Dict]:
        """获取所有技能的工具定义"""
        definitions = []
        for skill in self._skills.values():
            if format == "anthropic":
                definitions.append(skill.get_anthropic_tool_definition())
            else:
                definitions.append(skill.get_tool_definition())
        return definitions