import requests
import time
import socket
from urllib.parse import urlparse
from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """网络工具插件"""
    
    def __init__(self):
        super().__init__()
        self.name = "network_tools"
        self.description = "网络工具，用于测试连通性、获取网页内容、解析IP等"
        self.tags = ["网络", "ping", "http", "url", "网页", "ip", "连通性", "请求"]
        self.usage = """network_tools 用法：
{"operation": "ping", "target": "www.baidu.com"}
{"operation": "get", "target": "https://www.example.com"}
{"operation": "status", "target": "https://www.example.com"}
{"operation": "headers", "target": "https://www.example.com"}
{"operation": "ip", "target": "www.example.com"}"""
        self.timeout = 10

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["ping", "get", "status", "headers", "ip", "website"],
                    "description": (
                        "ping=测试连通性和延迟 / get=获取网页内容 / status=检查HTTP状态码 / "
                        "headers=获取响应头 / ip=解析域名IP / website=获取网页内容（同 get）"
                    )
                },
                "target": {
                    "type": "string",
                    "description": "目标网址、域名或 IP"
                }
            },
            "required": ["operation", "target"]
        }

    _OP_ALIASES = {"website": "get", "fetch": "get", "curl": "get", "resolve": "ip"}

    def execute(self, **kwargs) -> SkillResult:
        try:
            operation = str(kwargs.get("operation", "") or "").strip().lower()
            operation = self._OP_ALIASES.get(operation, operation)
            if not operation:
                return SkillResult(success=False, error="缺少参数: operation")

            target = str(kwargs.get("target", "") or "").strip()
            if not target:
                return SkillResult(success=False, error="缺少参数: target（网址、域名或 IP）")

            handlers = {
                "ping": self._ping,
                "get": self._get_content,
                "status": self._check_status,
                "headers": self._get_headers,
                "ip": self._get_ip,
            }

            handler = handlers.get(operation)
            if not handler:
                return SkillResult(
                    success=False,
                    error=f"不支持的操作 '{operation}'。支持: {', '.join(handlers.keys())}"
                )
            return self._wrap(handler(target))

        except Exception as e:
            return SkillResult(success=False, error=f"网络工具操作错误: {e}")
    
    def set_cli(self, cli):
        """设置CLI实例引用"""
        self.cli = cli
        # 注册插件命令
        self.cli.register_liugin_command('net', self.command_handler)
        self.cli.register_liugin_command('ping', self.ping_command_handler)
        self.cli.register_liugin_command('website', self.website_command_handler)
    
    def command_handler(self, args):
        """处理 /net 命令"""
        return self._cmd(args, ["operation", "target"])

    def ping_command_handler(self, args):
        """处理 /ping 命令"""
        return self._cmd(f"ping {args}", ["operation", "target"])

    def website_command_handler(self, args):
        """处理 /website 命令"""
        return self._cmd(f"status {args}", ["operation", "target"])
    
    def _ping(self, target):
        """测试网站连通性和延迟"""
        try:
            # 确保URL格式正确
            if not target.startswith(('http://', 'https://')):
                test_url = 'http://' + target
            else:
                test_url = target
            
            # 添加协议如果缺失
            if not test_url.startswith(('http://', 'https://')):
                test_url = 'http://' + test_url
            
            start_time = time.time()
            response = requests.get(test_url, timeout=self.timeout)
            end_time = time.time()
            
            response_time = (end_time - start_time) * 1000  # 转换为毫秒
            
            result = f".ping 测试结果:\n"
            result += f"目标: {target}\n"
            result += f"HTTP状态码: {response.status_code}\n"
            result += f"响应时间: {response_time:.2f} ms\n"
            result += f"连接状态: {'成功' if response.status_code < 400 else '失败'}\n"
            
            if response.status_code >= 400:
                result += f"错误信息: {response.reason if hasattr(response, 'reason') else '请求失败'}\n"
            
            return result
            
        except requests.exceptions.Timeout:
            return f".ping 测试结果:\n目标: {target}\n错误: 请求超时 (>{self.timeout}秒)\n连接状态: 失败"
        except requests.exceptions.ConnectionError:
            return f".ping 测试结果:\n目标: {target}\n错误: 连接失败 (无法连接到服务器)\n连接状态: 失败"
        except requests.exceptions.RequestException as e:
            return f".ping 测试结果:\n目标: {target}\n错误: {str(e)}\n连接状态: 失败"
        except Exception as e:
            return f".ping 测试结果:\n目标: {target}\n错误: {str(e)}\n连接状态: 失败"
    
    def _get_content(self, url):
        """获取网页内容"""
        try:
            # 确保URL格式正确
            if not url.startswith(('http://', 'https://')):
                url = 'https://' + url
            
            response = requests.get(url, timeout=self.timeout)
            
            if response.status_code == 200:
                content = response.text
                # 限制内容长度以避免过长输出
                if len(content) > 2000:
                    content = content[:2000] + f"\n... (内容已截断，完整内容共{len(content)}字符)"
                
                result = f"网页内容 (来自 {url}):\n"
                result += content
                return result
            else:
                return f"获取网页内容失败，状态码: {response.status_code}, 原因: {response.reason if hasattr(response, 'reason') else ''}"
                
        except requests.exceptions.Timeout:
            return f"获取网页内容超时 (>{self.timeout}秒)"
        except requests.exceptions.ConnectionError:
            return f"无法连接到 {url}，请检查URL是否正确"
        except requests.exceptions.RequestException as e:
            return f"请求失败: {str(e)}"
        except Exception as e:
            return f"获取网页内容时发生错误: {str(e)}"
    
    def _check_status(self, url):
        """检查网站状态码"""
        try:
            # 确保URL格式正确
            if not url.startswith(('http://', 'https://')):
                url = 'https://' + url
            
            response = requests.get(url, timeout=self.timeout)
            
            result = f"网站状态 (来自 {url}):\n"
            result += f"HTTP状态码: {response.status_code}\n"
            result += f"状态描述: {response.reason if hasattr(response, 'reason') else 'Unknown'}\n"
            result += f"响应时间: {response.elapsed.total_seconds():.2f} 秒\n"
            result += f"内容长度: {len(response.content)} 字节\n"
            result += f"服务器: {response.headers.get('Server', '未知')}\n"
            result += f"内容类型: {response.headers.get('Content-Type', '未知')}\n"
            
            return result
            
        except requests.exceptions.Timeout:
            return f"检查网站状态超时 (>{self.timeout}秒)"
        except requests.exceptions.ConnectionError:
            return f"无法连接到 {url}，请检查URL是否正确"
        except requests.exceptions.RequestException as e:
            return f"请求失败: {str(e)}"
        except Exception as e:
            return f"检查网站状态时发生错误: {str(e)}"
    
    def _get_headers(self, url):
        """获取网站响应头"""
        try:
            # 确保URL格式正确
            if not url.startswith(('http://', 'https://')):
                url = 'https://' + url
            
            response = requests.get(url, timeout=self.timeout)
            
            headers = dict(response.headers)
            
            result = f"响应头 (来自 {url}):\n"
            for key, value in headers.items():
                result += f"{key}: {value}\n"
            
            return result
            
        except requests.exceptions.Timeout:
            return f"获取响应头超时 (>{self.timeout}秒)"
        except requests.exceptions.ConnectionError:
            return f"无法连接到 {url}，请检查URL是否正确"
        except requests.exceptions.RequestException as e:
            return f"请求失败: {str(e)}"
        except Exception as e:
            return f"获取响应头时发生错误: {str(e)}"
    
    def _get_ip(self, domain):
        """获取域名对应的IP地址"""
        try:
            # 如果域名包含协议，去掉协议部分
            if domain.startswith(('http://', 'https://')):
                parsed = urlparse(domain)
                domain = parsed.netloc
            
            ip_address = socket.gethostbyname(domain)
            
            result = f"域名解析结果:\n"
            result += f"域名: {domain}\n"
            result += f"IP地址: {ip_address}\n"
            
            return result
            
        except socket.gaierror:
            return f"无法解析域名: {domain}，请检查域名是否正确"
        except Exception as e:
            return f"域名解析失败: {str(e)}"
