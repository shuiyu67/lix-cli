"""
任务管理插件 - 提供任务追踪和进度管理功能
"""

import json
import os
from datetime import datetime
from colorama import Fore, Style
from skills.base import LiuginSkill, SkillResult


class Liugin(LiuginSkill):
    """任务管理插件 - 类似 iFlow CLI 的 todo 功能"""

    def __init__(self):
        super().__init__()
        self.name = "task_manager"
        self.description = "任务管理工具，支持添加、完成、删除任务"
        self.tags = ["任务", "todo", "待办", "task", "进度", "管理"]
        self.usage = """task_manager 用法：
{"operation": "add", "task": "创建登录页面"}
{"operation": "list"}
{"operation": "complete", "task": "1"}
{"operation": "in_progress", "task": "2"}
{"operation": "delete", "task": "3"}
{"operation": "clear"}"""
        self.tasks_file = "tasks.json"
        self.tasks = []
        self._load_tasks()

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["add", "list", "complete", "in_progress", "delete", "clear"],
                    "description": (
                        "add=添加任务 / list=列出全部 / complete=标记完成 / "
                        "in_progress=标记进行中 / delete=删除 / clear=清除已完成"
                    )
                },
                "task": {
                    "type": "string",
                    "description": "任务内容（add 用）或任务 ID（complete/in_progress/delete 用）"
                }
            },
            "required": ["operation"]
        }

    _OP_ALIASES = {"done": "complete", "del": "delete", "remove": "delete"}

    def execute(self, **kwargs) -> SkillResult:
        try:
            operation = str(kwargs.get("operation", "") or "").strip().lower()
            operation = self._OP_ALIASES.get(operation, operation)
            if not operation:
                return SkillResult(success=False, error="缺少参数: operation")

            task = str(kwargs.get("task", "") or "").strip()

            if operation == "add":
                if not task:
                    return SkillResult(success=False, error="add 需要 task 参数（任务描述）")
                return self._wrap(self._add_task(task))

            if operation == "list":
                return self._wrap(self._list_tasks())

            if operation == "complete":
                if not task:
                    return SkillResult(success=False, error="complete 需要 task 参数（任务 ID）")
                return self._wrap(self._update_task_status(task, "completed"))

            if operation == "in_progress":
                if not task:
                    return SkillResult(success=False, error="in_progress 需要 task 参数（任务 ID）")
                return self._wrap(self._update_task_status(task, "in_progress"))

            if operation == "delete":
                if not task:
                    return SkillResult(success=False, error="delete 需要 task 参数（任务 ID）")
                return self._wrap(self._delete_task(task))

            if operation == "clear":
                return self._wrap(self._clear_completed())

            return SkillResult(success=False, error=f"不支持的操作 '{operation}'")

        except Exception as e:
            return SkillResult(success=False, error=f"任务管理错误: {e}")

    def set_cli(self, cli):
        """设置CLI实例引用"""
        self.cli = cli
        # 注册插件命令
        self.cli.register_liugin_command('task', self.command_handler)
        self.cli.register_liugin_command('todo', self.command_handler)

    def command_handler(self, args):
        return self._cmd(args, ["operation", "task"])

    def _load_tasks(self):
        """从文件加载任务"""
        try:
            if os.path.exists(self.tasks_file):
                with open(self.tasks_file, 'r', encoding='utf-8') as f:
                    self.tasks = json.load(f)
        except Exception as e:
            self.tasks = []

    def _save_tasks(self):
        """保存任务到文件"""
        try:
            with open(self.tasks_file, 'w', encoding='utf-8') as f:
                json.dump(self.tasks, f, ensure_ascii=False, indent=2)
        except Exception as e:
            return f"保存任务失败: {e}"
        return None

    def _add_task(self, description):
        """添加新任务"""
        # 使用最大ID+1的方式分配ID，避免删除后ID重复
        existing_ids = [int(t.get("id", 0)) for t in self.tasks if t.get("id", "").isdigit()]
        task_id = str(max(existing_ids, default=0) + 1)
        new_task = {
            "id": task_id,
            "task": description,
            "status": "pending",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "priority": "medium"
        }
        self.tasks.append(new_task)
        error = self._save_tasks()
        if error:
            return error
        return f" 已添加任务 #{task_id}: {description}"

    def _list_tasks(self):
        """列出所有任务"""
        if not self.tasks:
            return " 当前没有任务"

        result = f"\n 任务列表 (共 {len(self.tasks)} 个任务)\n"
        result += "=" * 50 + "\n"

        pending_count = 0
        in_progress_count = 0
        completed_count = 0

        for task in self.tasks:
            status = task.get('status', 'pending')
            task_id = task.get('id', '?')
            description = task.get('task', '')
            created_at = task.get('created_at', '')

            # 统计
            if status == 'pending':
                pending_count += 1
                status_icon = ""
                status_color = Fore.YELLOW
            elif status == 'in_progress':
                in_progress_count += 1
                status_icon = ""
                status_color = Fore.CYAN
            elif status == 'completed':
                completed_count += 1
                status_icon = ""
                status_color = Fore.GREEN
            else:
                status_icon = ""
                status_color = Fore.RED

            result += f"{status_icon} [{task_id}] {status_color}{status}{Style.RESET_ALL} - {description}\n"
            result += f"    创建时间: {created_at}\n\n"

        result += "=" * 50 + "\n"
        result += f" 统计: {Fore.YELLOW}待处理 {pending_count}{Style.RESET_ALL} | {Fore.CYAN}进行中 {in_progress_count}{Style.RESET_ALL} | {Fore.GREEN}已完成 {completed_count}{Style.RESET_ALL}\n"

        return result

    def _update_task_status(self, task_id, new_status):
        """更新任务状态"""
        for task in self.tasks:
            if task.get('id') == task_id:
                old_status = task.get('status')
                task['status'] = new_status
                if new_status == 'completed':
                    task['completed_at'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                error = self._save_tasks()
                if error:
                    return error
                return f" 任务 #{task_id} 状态已更新: {old_status} → {new_status}"

        return f" 未找到任务ID: {task_id}"

    def _delete_task(self, task_id):
        """删除任务"""
        for i, task in enumerate(self.tasks):
            if task.get('id') == task_id:
                deleted_task = self.tasks.pop(i)
                error = self._save_tasks()
                if error:
                    return error
                return f" 已删除任务 #{task_id}: {deleted_task.get('task', '')}"

        return f" 未找到任务ID: {task_id}"

    def _clear_completed(self):
        """清除所有已完成的任务"""
        completed_count = len([t for t in self.tasks if t.get('status') == 'completed'])
        if completed_count == 0:
            return " 没有已完成的任务需要清除"

        self.tasks = [t for t in self.tasks if t.get('status') != 'completed']
        error = self._save_tasks()
        if error:
            return error
        return f" 已清除 {completed_count} 个已完成的任务"


# 测试函数
def test_plugin():
    """测试插件功能"""
    plugin = Liugin()
    print("任务管理插件测试:")

    print("\n1. 添加任务:")
    print(plugin.handle("add 创建登录页面"))
    print(plugin.handle("add 实现用户认证"))
    print(plugin.handle("add 添加数据库连接"))

    print("\n2. 列出任务:")
    print(plugin.handle("list"))

    print("\n3. 标记任务为进行中:")
    print(plugin.handle("in_progress 1"))

    print("\n4. 完成任务:")
    print(plugin.handle("complete 1"))

    print("\n5. 再次列出任务:")
    print(plugin.handle("list"))

    print("\n6. 清除已完成任务:")
    print(plugin.handle("clear"))

    print("\n7. 最终任务列表:")
    print(plugin.handle("list"))


if __name__ == "__main__":
    test_plugin()