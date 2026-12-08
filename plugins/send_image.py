"""
发送图片插件 - Clawli 模式下向手机端发送图片
支持独立进程服务器模式

协议：Skill（参数全程 dict，执行入口 execute(**kwargs)）
"""
import os
import json

from skills.base import LiuginSkill, SkillResult


def get_clawli_server():
    """获取 Clawli 服务器实例（优先使用独立进程服务器）"""
    try:
        import clawli_server
        if clawli_server.is_running():
            return clawli_server
    except ImportError:
        pass

    # 回退到旧的 WebSocket 服务器
    try:
        from websocket_server import websocket_server
        return websocket_server
    except ImportError:
        return None


class Liugin(LiuginSkill):
    """发送图片插件 - 在 Clawli 模式下发送图片到手机端"""

    def __init__(self):
        super().__init__()
        self.name = "send_image"
        self.description = "在 Clawli 模式下发送图片到手机端，支持 JPG、PNG、GIF、BMP、WEBP 格式"
        self.tags = ["图片", "发送", "手机", "clawli", "image", "send"]
        self.usage = 'send_image {"image_path": "图片路径", "caption": "说明文字"}'

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "image_path": {
                    "type": "string",
                    "description": "图片文件的绝对路径"
                },
                "caption": {
                    "type": "string",
                    "description": "图片说明文字（可选）"
                }
            },
            "required": ["image_path"]
        }

    def execute(self, **kwargs) -> SkillResult:
        image_path = kwargs.get("image_path", "") or ""
        caption = kwargs.get("caption", "") or ""

        if not image_path:
            return SkillResult(success=False, error="请提供图片路径")

        if not os.path.isfile(image_path):
            return SkillResult(success=False, error=f"图片文件不存在: {image_path}")

        ext = image_path.lower().split('.')[-1] if '.' in image_path else ''
        supported_formats = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp']
        if ext not in supported_formats:
            return SkillResult(
                success=False,
                error=f"不支持的图片格式: {ext}，支持: {', '.join(supported_formats)}"
            )

        server = get_clawli_server()
        if not server:
            return SkillResult(success=False, error="Clawli 服务器未初始化")

        # 优先独立进程服务器
        try:
            import clawli_server
            if clawli_server.is_running():
                success, msg = clawli_server.send_image(image_path, caption)
                if success:
                    return SkillResult(success=True, message=self._sent_message(image_path))
                return SkillResult(success=False, error=str(msg))
        except ImportError:
            pass

        # 回退到旧的 WebSocket 服务器
        if hasattr(server, 'running') and not server.running:
            return SkillResult(success=False, error="Clawli 模式未启动，请先使用 /remote start 启动远程服务")

        if hasattr(server, 'clients') and not server.clients:
            return SkillResult(success=False, error="没有连接的手机端，请确保手机已连接")

        if hasattr(server, 'send_image_to_clients'):
            if server.send_image_to_clients(image_path, caption):
                return SkillResult(success=True, message=self._sent_message(image_path))

        return SkillResult(success=False, error="发送图片失败")

    @staticmethod
    def _sent_message(image_path: str) -> str:
        file_size = os.path.getsize(image_path)
        if file_size < 1024 * 1024:
            size_str = f"{file_size/1024:.1f}KB"
        else:
            size_str = f"{file_size/1024/1024:.2f}MB"
        return f"图片已发送到手机端: {os.path.basename(image_path)} ({size_str})"


# 工具定义（保留给旧调用方读取，实际以 get_tool_definition() 为准）
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "send_image",
            "description": "在 Clawli 模式下发送图片到手机端。支持 JPG、PNG、GIF、BMP、WEBP 格式。",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_path": {
                        "type": "string",
                        "description": "图片文件的绝对路径"
                    },
                    "caption": {
                        "type": "string",
                        "description": "图片说明文字（可选）"
                    }
                },
                "required": ["image_path"]
            }
        }
    }
]


def get_tools():
    """返回工具定义列表"""
    return TOOLS
