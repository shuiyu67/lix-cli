"""
前端测试验证插件 - 类似 iFlow CLI 的 frontend-tester
支持HTML/CSS/JS自动化测试和UI验证
"""

import os
from colorama import Fore, Style
from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """前端测试验证插件 - 自动化测试Web界面"""

    def __init__(self):
        super().__init__()
        self.name = "frontend_tester"
        self.description = "前端测试验证工具 - HTML 语法验证、CSS 兼容性检查、JS 语法检查、浏览器预览"
        self.tags = ["前端", "html", "css", "js", "测试", "验证", "预览", "frontend"]
        self.usage = """前端测试工具使用方法：

参数:
  operation  validate / test / check / preview / analyze
  target     目标文件或项目路径

示例:
  {"operation": "validate", "target": "index.html"}
  {"operation": "test", "target": "style.css"}
  {"operation": "check", "target": "app.js"}
  {"operation": "preview", "target": "index.html"}
  {"operation": "analyze", "target": "."}"""

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["validate", "test", "check", "preview", "analyze"],
                    "description": (
                        "validate=验证HTML / test=检查CSS / check=检查JS / "
                        "preview=浏览器预览 / analyze=分析整个项目"
                    )
                },
                "target": {
                    "type": "string",
                    "description": "目标文件路径（analyze 时为项目目录）"
                }
            },
            "required": ["operation", "target"]
        }

    _OP_ALIASES = {"lint": "check", "html": "validate", "css": "test", "js": "check"}

    def execute(self, **kwargs) -> SkillResult:
        try:
            operation = str(kwargs.get("operation", "") or "").strip().lower()
            operation = self._OP_ALIASES.get(operation, operation)
            if not operation:
                return SkillResult(success=False, error="缺少参数: operation")

            target = str(kwargs.get("target", "") or "").strip()
            if not target:
                return SkillResult(success=False, error="缺少参数: target（文件或项目路径）")

            handlers = {
                "validate": self._validate_html,
                "test": self._test_css,
                "check": self._check_js,
                "preview": self._preview_in_browser,
                "analyze": self._analyze_project,
            }

            handler = handlers.get(operation)
            if not handler:
                return SkillResult(
                    success=False,
                    error=f"不支持的操作 '{operation}'。支持: {', '.join(handlers.keys())}"
                )
            return self._wrap(handler(target))

        except Exception as e:
            return SkillResult(success=False, error=f"前端测试错误: {e}")

    def set_cli(self, cli):
        """设置CLI实例引用"""
        self.cli = cli
        # 注册插件命令
        self.cli.register_liugin_command('ftest', self.command_handler)
        self.cli.register_liugin_command('frontend', self.command_handler)

    def command_handler(self, args):
        return self._cmd(args, ["operation", "target"])

    def _validate_html(self, file_path):
        """验证HTML文件"""
        if not os.path.exists(file_path):
            return f" 文件不存在: {file_path}"

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()

            result = f"\n HTML验证结果: {file_path}\n"
            result += "=" * 60 + "\n\n"

            # 基本检查
            issues = []

            # 检查DOCTYPE
            if not content.strip().startswith('<!DOCTYPE'):
                issues.append({
                    "level": "warning",
                    "message": "缺少DOCTYPE声明，建议添加 <!DOCTYPE html>"
                })

            # 检查lang属性
            if '<html' in content and 'lang=' not in content:
                issues.append({
                    "level": "warning",
                    "message": "建议在<html>标签中添加lang属性，如 lang=\"zh-CN\""
                })

            # 检查meta标签
            if '<meta charset=' not in content:
                issues.append({
                    "level": "error",
                    "message": "缺少字符集meta标签，建议添加 <meta charset=\"UTF-8\">"
                })

            if '<meta name="viewport"' not in content:
                issues.append({
                    "level": "warning",
                    "message": "缺少viewport meta标签，建议添加以支持响应式设计"
                })

            # 检查title标签
            if '<title>' not in content:
                issues.append({
                    "level": "error",
                    "message": "缺少<title>标签"
                })

            # 统计元素
            div_count = content.count('<div')
            img_count = content.count('<img')
            img_alt_count = content.count('alt=')
            link_count = content.count('<link')
            script_count = content.count('<script')

            result += f" 文件统计:\n"
            result += f"   - div元素: {div_count}\n"
            result += f"   - img元素: {img_count}\n"
            result += f"   - img alt属性: {img_alt_count}\n"
            result += f"   - link标签: {link_count}\n"
            result += f"   - script标签: {script_count}\n\n"

            # 检查img alt属性
            if img_count > 0 and img_alt_count < img_count:
                issues.append({
                    "level": "warning",
                    "message": f"有 {img_count - img_alt_count} 个img元素缺少alt属性"
                })

            # 显示问题
            if issues:
                result += f"  发现 {len(issues)} 个问题:\n\n"
                for i, issue in enumerate(issues, 1):
                    level = issue['level']
                    if level == 'error':
                        icon = f"{Fore.RED}{Style.RESET_ALL}"
                    elif level == 'warning':
                        icon = f"{Fore.YELLOW}{Style.RESET_ALL}"
                    else:
                        icon = f"{Fore.GREEN}ℹ{Style.RESET_ALL}"
                    result += f"{icon} {i}. {issue['message']}\n"
            else:
                result += f"{Fore.GREEN} 未发现问题{Style.RESET_ALL}\n"

            result += "\n" + "=" * 60 + "\n"

            return result

        except UnicodeDecodeError:
            return " 文件编码问题，无法读取"
        except Exception as e:
            return f" 验证失败: {str(e)}"

    def _test_css(self, file_path):
        """测试CSS文件"""
        if not os.path.exists(file_path):
            return f" 文件不存在: {file_path}"

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()

            result = f"\n CSS测试结果: {file_path}\n"
            result += "=" * 60 + "\n\n"

            issues = []

            # 检查常见的CSS问题
            if content.count('{') != content.count('}'):
                issues.append({
                    "level": "error",
                    "message": "大括号不匹配"
                })

            # 检查颜色使用
            if '#000000' in content or '#ffffff' in content:
                issues.append({
                    "level": "info",
                    "message": "使用了纯黑或纯白，建议使用更柔和的颜色"
                })

            # 检查单位使用
            if content.count('px') > 10 and 'rem' not in content and 'em' not in content:
                issues.append({
                    "level": "warning",
                    "message": "大量使用px单位，建议考虑使用rem或em以支持更好的缩放"
                })

            # 统计
            rule_count = content.count('{')
            selector_count = len([line for line in content.split('\n') if '{' in line])

            result += f" 文件统计:\n"
            result += f"   - CSS规则: {rule_count}\n"
            result += f"   - 选择器: {selector_count}\n\n"

            # 显示问题
            if issues:
                result += f"  发现 {len(issues)} 个问题:\n\n"
                for i, issue in enumerate(issues, 1):
                    level = issue['level']
                    if level == 'error':
                        icon = f"{Fore.RED}{Style.RESET_ALL}"
                    elif level == 'warning':
                        icon = f"{Fore.YELLOW}{Style.RESET_ALL}"
                    else:
                        icon = f"{Fore.GREEN}ℹ{Style.RESET_ALL}"
                    result += f"{icon} {i}. {issue['message']}\n"
            else:
                result += f"{Fore.GREEN} 未发现问题{Style.RESET_ALL}\n"

            result += "\n" + "=" * 60 + "\n"

            return result

        except UnicodeDecodeError:
            return " 文件编码问题，无法读取"
        except Exception as e:
            return f" 测试失败: {str(e)}"

    def _check_js(self, file_path):
        """检查JS文件"""
        if not os.path.exists(file_path):
            return f" 文件不存在: {file_path}"

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()

            result = f"\n JavaScript检查结果: {file_path}\n"
            result += "=" * 60 + "\n\n"

            issues = []

            # 检查常见问题
            if 'var ' in content:
                issues.append({
                    "level": "warning",
                    "message": "使用了var声明，建议使用let或const"
                })

            if '==' in content and '!==' not in content:
                issues.append({
                    "level": "warning",
                    "message": "使用了==比较，建议使用===严格相等"
                })

            if content.count('console.log') > 5:
                issues.append({
                    "level": "info",
                    "message": f"有{content.count('console.log')}个console.log，生产环境建议移除"
                })

            if 'eval(' in content:
                issues.append({
                    "level": "error",
                    "message": "使用了eval()，存在安全风险"
                })

            # 统计
            line_count = len(content.split('\n'))
            function_count = content.count('function ')

            result += f" 文件统计:\n"
            result += f"   - 代码行数: {line_count}\n"
            result += f"   - 函数数量: {function_count}\n\n"

            # 显示问题
            if issues:
                result += f"  发现 {len(issues)} 个问题:\n\n"
                for i, issue in enumerate(issues, 1):
                    level = issue['level']
                    if level == 'error':
                        icon = f"{Fore.RED}{Style.RESET_ALL}"
                    elif level == 'warning':
                        icon = f"{Fore.YELLOW}{Style.RESET_ALL}"
                    else:
                        icon = f"{Fore.GREEN}ℹ{Style.RESET_ALL}"
                    result += f"{icon} {i}. {issue['message']}\n"
            else:
                result += f"{Fore.GREEN} 未发现问题{Style.RESET_ALL}\n"

            result += "\n" + "=" * 60 + "\n"

            return result

        except UnicodeDecodeError:
            return " 文件编码问题，无法读取"
        except Exception as e:
            return f" 检查失败: {str(e)}"

    def _preview_in_browser(self, file_path):
        """在浏览器中预览"""
        if not os.path.exists(file_path):
            return f" 文件不存在: {file_path}"

        try:
            # Windows系统
            os.startfile(file_path)
            return f" 已在默认浏览器中打开: {file_path}"
        except Exception as e:
            return f" 无法打开浏览器: {str(e)}"

    def _analyze_project(self, project_path):
        """分析整个前端项目"""
        if not os.path.exists(project_path):
            return f" 项目路径不存在: {project_path}"

        result = f"\n 前端项目分析: {project_path}\n"
        result += "=" * 60 + "\n\n"

        try:
            # 统计文件
            html_files = []
            css_files = []
            js_files = []

            for root, dirs, files in os.walk(project_path):
                for file in files:
                    if file.endswith('.html'):
                        html_files.append(os.path.join(root, file))
                    elif file.endswith('.css'):
                        css_files.append(os.path.join(root, file))
                    elif file.endswith('.js'):
                        js_files.append(os.path.join(root, file))

            result += f" 项目文件统计:\n"
            result += f"   - HTML文件: {len(html_files)}\n"
            result += f"   - CSS文件: {len(css_files)}\n"
            result += f"   - JavaScript文件: {len(js_files)}\n\n"

            # 建议检查
            result += f" 建议检查:\n"

            if html_files:
                result += f"   - HTML文件:\n"
                for html_file in html_files[:3]:  # 只显示前3个
                    result += f"     • {os.path.basename(html_file)}\n"
                if len(html_files) > 3:
                    result += f"     • ... 还有 {len(html_files) - 3} 个文件\n"

            if css_files:
                result += f"   - CSS文件:\n"
                for css_file in css_files[:3]:
                    result += f"     • {os.path.basename(css_file)}\n"
                if len(css_files) > 3:
                    result += f"     • ... 还有 {len(css_files) - 3} 个文件\n"

            if js_files:
                result += f"   - JavaScript文件:\n"
                for js_file in js_files[:3]:
                    result += f"     • {os.path.basename(js_file)}\n"
                if len(js_files) > 3:
                    result += f"     • ... 还有 {len(js_files) - 3} 个文件\n"

            result += f"\n{Fore.GREEN} 分析完成{Style.RESET_ALL}\n"
            result += "\n" + "=" * 60 + "\n"

            return result

        except Exception as e:
            return f" 分析失败: {str(e)}"


# 测试函数
def test_plugin():
    """测试插件功能"""
    plugin = Liugin()
    print("前端测试验证插件测试:")

    print("\n1. 创建测试HTML文件:")
    test_html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>测试页面</title>
</head>
<body>
    <h1>测试</h1>
</body>
</html>"""
    with open('test.html', 'w', encoding='utf-8') as f:
        f.write(test_html)

    print("\n2. 验证HTML:")
    print(plugin.handle("validate test.html"))

    print("\n3. 在浏览器中预览:")
    print(plugin.handle("preview test.html"))

    print("\n4. 分析项目:")
    print(plugin.handle("analyze ."))

    # 清理测试文件
    if os.path.exists('test.html'):
        os.remove('test.html')


if __name__ == "__main__":
    test_plugin()