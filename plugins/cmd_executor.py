"""
命令执行器插件 - 跨平台 Shell 命令执行

协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
"""
import os
import subprocess
import platform
import sys

# 添加项目根目录到 path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from xcli_core.tool_result import ToolResult, ErrorCode
from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """Shell 命令执行器 - 跨平台命令行工具"""

    # 危险命令黑名单
    BLOCKED = {
        'rm -rf /', 'rm -rf ~', 'mkfs', 'dd if=', 'wipefs', 'shred',
        ':(){ :|:& };:', 'chmod -R 777 /', 'mv / ', 'wget http',
    }

    def __init__(self):
        super().__init__()
        self.name = "cmd_executor"
        self.description = "Shell 命令执行器 - 跨平台执行系统命令，支持超时控制"
        self.tags = ["命令", "执行", "shell", "cmd", "终端", "命令行", "subprocess"]
        self.usage = """Shell 命令执行器

参数:
  command  要执行的命令（原样传给 shell）
  timeout  超时秒数，默认 30

示例:
  {"command": "ls -la"}
  {"command": "git status"}
  {"command": "make build", "timeout": 60}

注意:
  - 跨平台兼容 (Linux/macOS/Windows)
  - 输出限制 5000 字符
  - 某些危险命令会被拦截
"""

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "要执行的完整 shell 命令，原样传给 shell（支持管道、重定向、&&）"
                },
                "timeout": {
                    "type": "integer",
                    "description": "超时秒数，默认 30",
                    "default": 30
                }
            },
            "required": ["command"]
        }

    def execute(self, **kwargs) -> SkillResult:
        command = kwargs.get("command", "") or ""
        command = command.strip()

        if not command:
            return SkillResult(success=False, error="缺少参数: command")

        raw_timeout = kwargs.get("timeout", 30)
        try:
            timeout = int(raw_timeout) if raw_timeout not in (None, "") else 30
        except (TypeError, ValueError):
            timeout = 30

        for blocked in self.BLOCKED:
            if blocked in command:
                return SkillResult(
                    success=False,
                    error=f"安全拦截: 检测到危险命令模式 '{blocked}'"
                )

        return self._execute(command, timeout)

    def _execute(self, command: str, timeout: int) -> SkillResult:
        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding='utf-8',
                errors='replace'
            )

            stdout = result.stdout.strip()
            stderr = result.stderr.strip()
            rc = result.returncode

            output = ""
            if stdout:
                output += stdout + "\n"
            if stderr:
                output += f"[stderr]\n{stderr}\n"
            if rc != 0:
                output += f"[exit code: {rc}]\n"

            if not output:
                output = f"命令执行完成，无输出 (超时: {timeout}s)"

            if len(output) > 5000:
                output = output[:5000] + f"\n... (截断，超时: {timeout}s)"

            if rc != 0:
                return SkillResult(success=False, error=output.strip())
            return SkillResult(success=True, message=output.strip())

        except subprocess.TimeoutExpired:
            return SkillResult(success=False, error=f"命令超时 ({timeout}s)")
        except Exception as e:
            return SkillResult(success=False, error=str(e))
