import os
import sys
import time
import json
import subprocess
import traceback
from datetime import datetime

from .config import logger
from .sandbox import (
    _make_sandbox_worker, _sandbox_work_dir, _SAFE_WHITELIST,
    create_job_object, assign_process_to_job, close_job,
)


class CodeExecMixin:
    """代码沙箱执行相关方法（v3：Job Object 资源限制，无 AST 检查）"""

    def request_code_execution(self, liugin_name, code, timeout=None, variables=None, context=None):
        """插件代码执行请求接口"""
        if not self.code_execution_enabled:
            return {
                'success': False,
                'result': '代码执行功能已禁用',
                'stdout': '',
                'stderr': '',
                'execution_time': 0,
                'memory_usage': 0
            }

        exec_timeout = timeout if timeout is not None else self.code_execution_timeout

        execution_id = f"{liugin_name}_{int(time.time())}"
        execution_record = {
            'id': execution_id,
            'liugin_name': liugin_name,
            'code': code,
            'timestamp': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'context': context
        }

        try:
            result = self._execute_code_safely(code, exec_timeout, variables)

            execution_record.update({
                'success': result['success'],
                'execution_time': result['execution_time'],
                'memory_usage': result['memory_usage']
            })

            self.code_execution_history.append(execution_record)
            if len(self.code_execution_history) > 100:
                self.code_execution_history.pop(0)

            if result['success']:
                logger.info(f"代码执行成功 - 插件: {liugin_name}, 耗时: {result['execution_time']:.3f}s")
            else:
                logger.warning(f"代码执行失败 - 插件: {liugin_name}, 错误: {result['result']}")

            return result

        except Exception as e:
            error_msg = f"代码执行异常: {str(e)}"
            logger.error(f"{error_msg} - 插件: {liugin_name}")
            return {
                'success': False,
                'result': error_msg,
                'stdout': '',
                'stderr': error_msg,
                'execution_time': 0,
                'memory_usage': 0
            }

    def _execute_code_safely(self, code, timeout, variables=None):
        """在 Job Object 沙箱中执行代码（v3：无 AST 检查）"""
        vars_json = json.dumps(variables or {}, ensure_ascii=False, default=str)
        wl = getattr(self, 'code_execution_whitelist', None) or _SAFE_WHITELIST
        whitelist_json = json.dumps(wl)
        script = _make_sandbox_worker(code, vars_json, whitelist_json, _sandbox_work_dir)

        safe_env = {
            'PATH': '/usr/bin:/bin',
            'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
            'HOME': _sandbox_work_dir,
            'TMPDIR': _sandbox_work_dir, 'TEMP': _sandbox_work_dir, 'TMP': _sandbox_work_dir,
            'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
        }
        for key in ('TERM', 'COLUMNS', 'LINES', 'SHELL'):
            val = os.environ.get(key)
            if val:
                safe_env[key] = val

        # 创建 Job Object
        job = create_job_object()
        job_used = job is not None

        start_time = time.time()
        proc = None
        try:
            proc = subprocess.Popen(
                [sys.executable, '-c', script],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                cwd=_sandbox_work_dir, env=safe_env,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == 'win32' else 0,
            )

            # 关联子进程到 Job Object
            if job_used and proc.pid:
                try:
                    import ctypes
                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    kernel32.OpenProcess.restype = ctypes.c_void_p
                    kernel32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
                    # AssignProcessToJobObject 需要 PROCESS_SET_QUOTA|PROCESS_TERMINATE，
                    # 只给 QUERY_INFORMATION 会被拒（err=5 ACCESS_DENIED）
                    hProc = kernel32.OpenProcess(0x0100 | 0x0001 | 0x0400, False, proc.pid)
                    if hProc:
                        if not assign_process_to_job(job, hProc):
                            logger.warning("子进程关联 Job Object 失败，继续执行")
                        kernel32.CloseHandle(hProc)
                except Exception as e:
                    logger.warning(f"Job Object 关联失败: {e}")

            try:
                stdout_data, stderr_data = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                # 超时：杀进程，Job Object 的 KILL_ON_JOB_CLOSE 会兜底
                if proc.poll() is None:
                    proc.kill()
                try:
                    stdout_data, stderr_data = proc.communicate(timeout=5)
                except Exception:
                    stdout_data, stderr_data = b'', b''
                elapsed = time.time() - start_time
                return {
                    'success': False,
                    'result': f'代码执行超时（超过{timeout}秒）',
                    'stdout': stdout_data.decode('utf-8', errors='replace')[:1000000],
                    'stderr': stderr_data.decode('utf-8', errors='replace')[:1000000],
                    'execution_time': elapsed, 'memory_usage': 0
                }

            elapsed = time.time() - start_time
            stdout = stdout_data.decode('utf-8', errors='replace')[:1000000]
            stderr = stderr_data.decode('utf-8', errors='replace')[:1000000]

            try:
                data = json.loads(stdout)
                return {
                    'success': data.get('success', False),
                    'result': data.get('result', ''),
                    'stdout': data.get('stdout', ''),
                    'stderr': data.get('stderr', ''),
                    'execution_time': elapsed,
                    'memory_usage': 0
                }
            except json.JSONDecodeError:
                return {
                    'success': proc.returncode == 0,
                    'result': stdout[:2000] if stdout else 'no output',
                    'stdout': stdout, 'stderr': stderr,
                    'execution_time': elapsed, 'memory_usage': 0
                }

        except Exception as e:
            return {
                'success': False,
                'result': f'代码执行异常: {str(e)}',
                'stdout': '', 'stderr': traceback.format_exc(),
                'execution_time': time.time() - start_time, 'memory_usage': 0
            }
        finally:
            # 关闭 Job Object：KILL_ON_JOB_CLOSE 会杀掉所有关联进程
            if job_used:
                close_job(job)

    def get_code_execution_history(self, limit=10):
        """获取代码执行历史"""
        return self.code_execution_history[-limit:]

    def clear_code_execution_history(self):
        """清空代码执行历史"""
        self.code_execution_history = []
        logger.info("代码执行历史已清空")

    def set_code_execution_timeout(self, timeout):
        """设置代码执行超时时间"""
        if timeout > 0:
            self.code_execution_timeout = timeout
            logger.info(f"代码执行超时时间已设置为 {timeout} 秒")

    def set_code_execution_whitelist(self, modules):
        """设置允许导入的模块白名单"""
        self.code_execution_whitelist = modules
        logger.info(f"代码执行模块白名单已更新: {modules}")
