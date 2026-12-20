"""安全代码沙箱 v3（Job Object 资源限制 + 子进程隔离 + 白名单导入）

v3 变更（相对 v2）：
- 删除 AST 静态检查层（v2 的 _SandboxASTChecker、_BLOCKED_* 常量）
- 删除 POSIX resource 模块（Windows 上无效，_HAS_RESOURCE 恒 False）
- 新增 Windows Job Object 资源限制：内存 256MB、CPU 30s、进程数 10、KILL_ON_JOB_CLOSE
- 保留白名单导入、网络阻断、子进程隔离、环境剥离

安全模型：不依赖静态语法分析，改为 OS 级资源限制 + 能力白名单。
代码能做的受限于：白名单模块、Job Object 资源上限、网络阻断。
"""
import json
import textwrap as _textwrap
import tempfile as _tempfile
import ctypes

# ── Job Object 常量（Win32 SDK JOBOBJECT_BASIC_LIMIT_INFORMATION::LimitFlags 位定义）──
# 取值与 winnt.h 一致，勿改：
_JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002      # 每进程用户态时间上限，配合 PerProcessUserTimeLimit
_JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004          # 整作业用户态时间上限，配合 PerJobUserTimeLimit
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008    # 同名进程数上限，配合 ActiveProcessLimit
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100    # 每进程内存上限，配合 ProcessMemoryLimit
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200        # 整作业内存上限，配合 JobMemoryLimit
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000 # 关闭最后一个句柄时终止作业内所有进程

_JOB_EXTENDED_LIMIT = 9  # JobObjectExtendedLimitInformation

_JOB_MEMORY_LIMIT = 256 * 1024 * 1024
_JOB_PROCESS_MEMORY_LIMIT = 256 * 1024 * 1024
_JOB_CPU_TIME_LIMIT_100NS = 30 * 10_000_000  # 30s in 100ns units
_JOB_ACTIVE_PROCESS_LIMIT = 10

# ── Job Object 结构体 ──
class _LARGE_INTEGER(ctypes.Union):
    _fields_ = [("QuadPart", ctypes.c_longlong),
                ("LowPart", ctypes.c_ulong),
                ("HighPart", ctypes.c_long)]

class _JOBOBJECT_BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", _LARGE_INTEGER),
        ("PerJobUserTimeLimit", _LARGE_INTEGER),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_void_p),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]

class _JOBOBJECT_IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]

class _JOBOBJECT_EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT),
        ("IoInfo", _JOBOBJECT_IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]

# ── Job Object API ──
_kernel32 = None
_HAS_JOB_OBJECT = False

def _init_job_api():
    global _kernel32, _HAS_JOB_OBJECT
    if _kernel32 is not None:
        return
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        _kernel32.SetInformationJobObject.restype = ctypes.c_long
        _kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        _kernel32.AssignProcessToJobObject.restype = ctypes.c_long
        _kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        _kernel32.TerminateJobObject.restype = ctypes.c_long
        _kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        _HAS_JOB_OBJECT = True
    except Exception:
        _HAS_JOB_OBJECT = False


def create_job_object():
    """创建 Job Object 并设置资源限制。返回句柄，失败返回 None。"""
    _init_job_api()
    if not _HAS_JOB_OBJECT:
        return None
    try:
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        ext = _JOBOBJECT_EXTENDED_LIMIT()
        ext.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE |
            _JOB_OBJECT_LIMIT_ACTIVE_PROCESS |
            _JOB_OBJECT_LIMIT_JOB_TIME |
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY |
            _JOB_OBJECT_LIMIT_JOB_MEMORY
        )
        ext.BasicLimitInformation.ActiveProcessLimit = _JOB_ACTIVE_PROCESS_LIMIT
        ext.BasicLimitInformation.PerJobUserTimeLimit.QuadPart = _JOB_CPU_TIME_LIMIT_100NS
        ext.ProcessMemoryLimit = _JOB_PROCESS_MEMORY_LIMIT
        ext.JobMemoryLimit = _JOB_MEMORY_LIMIT
        hr = _kernel32.SetInformationJobObject(
            job, _JOB_EXTENDED_LIMIT, ctypes.byref(ext), ctypes.sizeof(ext))
        if hr < 0:  # S_FALSE(1) 不算错误，只有负值（错误码）才算失败
            _kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def assign_process_to_job(job, proc_handle):
    """将子进程关联到 Job Object。返回是否成功。"""
    _init_job_api()
    if not _HAS_JOB_OBJECT or not job or not proc_handle:
        return False
    hr = _kernel32.AssignProcessToJobObject(
        ctypes.c_void_p(job), ctypes.c_void_p(proc_handle))
    # AssignProcessToJobObject 返回 BOOL：非零成功，0 失败
    return bool(hr)


def close_job(job):
    """关闭 Job Object。KILL_ON_JOB_CLOSE 会杀掉所有关联进程。"""
    _init_job_api()
    if job:
        _kernel32.CloseHandle(ctypes.c_void_p(job))


# ── 白名单 ──
_SAFE_WHITELIST = [
    'json', 'math', 'datetime', 'random', 'collections',
    'itertools', 'functools', 'operator', 'typing', 're',
    'string', 'textwrap', 'copy', 'decimal', 'fractions',
    'statistics', 'bisect', 'heapq', 'array', 'struct',
    'hashlib', 'hmac', 'secrets', 'base64', 'binascii',
    'uuid', 'pathlib', 'enum', 'dataclasses', 'contextlib',
]


# ── 沙箱工作脚本生成 ──
def _make_sandbox_worker(code, variables_json, whitelist_json, work_dir):
    """生成子进程隔离脚本（v3：无 AST 检查，仅白名单 + 网络阻断 + 受限 builtins）"""
    return _textwrap.dedent(f'''\
import sys, os, json, io, traceback
from contextlib import redirect_stdout, redirect_stderr
os.chdir({work_dir!r})

class _FakeSocket:
    def __getattr__(self, name):
        raise OSError("network access blocked by sandbox")
class _FakeSocketModule:
    AF_INET = 0; SOCK_STREAM = 0
    def __getattr__(self, name):
        raise OSError("network access blocked by sandbox")
    def socket(self, *a, **kw):
        raise OSError("network access blocked by sandbox")
import types
_fake = _FakeSocketModule()
sys.modules['socket'] = _fake
sys.modules['_socket'] = _fake

WHITELIST = json.loads({whitelist_json!r})
safe_modules = {{}}
for m in WHITELIST:
    try: safe_modules[m] = __import__(m)
    except ImportError: pass

_real_import = __import__
def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = name.split('.')[0]
    if root not in WHITELIST:
        raise ImportError('module ' + root + ' blocked by sandbox whitelist')
    return _real_import(name, globals, locals, fromlist, level)

safe_builtins = {{
    'print': print, 'len': len, 'str': str, 'int': int,
    'float': float, 'list': list, 'dict': dict, 'tuple': tuple,
    'set': set, 'frozenset': frozenset, 'range': range,
    'enumerate': enumerate, 'zip': zip, 'sorted': sorted,
    'reversed': reversed, 'sum': sum, 'max': max, 'min': min,
    'abs': abs, 'round': round, 'pow': pow, 'divmod': divmod,
    'type': type, 'isinstance': isinstance, 'issubclass': issubclass,
    'hasattr': hasattr, 'callable': callable, 'id': id,
    'chr': chr, 'ord': ord, 'hex': hex, 'oct': oct, 'bin': bin,
    'bool': bool, 'bytes': bytes, 'bytearray': bytearray,
    'map': map, 'filter': filter, 'any': any, 'all': all,
    'True': True, 'False': False, 'None': None,
    '__import__': _safe_import,
}}
user_vars = json.loads({variables_json!r})
exec_vars = {{}}
exec_vars.update(safe_builtins)
exec_vars.update(safe_modules)
exec_vars.update(user_vars)
exec_vars['__builtins__'] = safe_builtins

stdout_buf = io.StringIO()
stderr_buf = io.StringIO()
result_data = {{"success": True, "result": "", "stdout": "", "stderr": "", "error": ""}}
try:
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        exec({code!r}, exec_vars)
    val = exec_vars.get('result', None)
    result_data["result"] = str(val) if val is not None else "executed ok"
except Exception as e:
    result_data["success"] = False
    result_data["error"] = str(e)
    result_data["stderr"] = traceback.format_exc()
result_data["stdout"] = stdout_buf.getvalue()
result_data["stderr"] = stderr_buf.getvalue() or result_data.get("stderr", "")
max_out = 500000
if len(result_data["stdout"]) > max_out:
    result_data["stdout"] = result_data["stdout"][:max_out] + "\\n... (truncated)"
if len(result_data["stderr"]) > max_out:
    result_data["stderr"] = result_data["stderr"][:max_out] + "\\n... (truncated)"
sys.stdout.write(json.dumps(result_data, ensure_ascii=False))
''')


_sandbox_work_dir = _tempfile.mkdtemp(prefix='lix_sandbox_')
