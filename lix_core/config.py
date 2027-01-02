import os
import re
import sys
import json
import logging
import tempfile
from colorama import Fore, Style

# 配置文件路径（LIX_CONFIG_FILE 可指向别处：容器 / 评测环境把配置写到 /tmp 下）
CONFIG_FILE = os.environ.get("LIX_CONFIG_FILE") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json")


def headless_requested() -> bool:
    """是否以 headless（一次性非交互）方式运行。

    判定依据：LIX_HEADLESS=1，或命令行带 --prompt / -p / --prompt-file，
    或环境里有 Harbor 注入的 INSTRUCTION_FILE。config 在 import 期就要决定
    日志写哪、cli_base 要决定是否启用进程保护，所以这里直接看 sys.argv / 环境变量。
    """
    if str(os.environ.get("LIX_HEADLESS", "")).strip().lower() in ("1", "true", "yes", "on"):
        return True
    argv = sys.argv[1:]
    if any(a in ("--prompt", "-p", "--prompt-file", "--headless") for a in argv):
        return True
    return bool(os.environ.get("INSTRUCTION_FILE"))


def data_dir() -> str:
    """运行时数据根目录（chat_history / memory / MEMORY.md / agents 等）。

    LIX_DATA_DIR 可指向别处；默认仍是工程根目录（与旧版一致）。
    工程目录只读（容器 / 只读挂载）时退回系统临时目录，避免启动即崩。
    """
    root = os.environ.get("LIX_DATA_DIR") or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))
    try:
        if os.access(root, os.W_OK) or not os.path.exists(root):
            os.makedirs(root, exist_ok=True)
            return root
    except OSError:
        pass
    fallback = os.path.join(tempfile.gettempdir(), "lix-data")
    try:
        os.makedirs(fallback, exist_ok=True)
    except OSError:
        pass
    return fallback


def apply_workdir():
    """按通用配置 LIX_CWD 切换进程工作目录（评测与用户同一默认）。

    不设置时保持启动目录不变，与 9.x 行为完全一致；设置且目录存在时，
    file_manager / cmd_executor / office_tools 等所有工具均以该目录为相对路径基准。
    """
    target = (os.environ.get("LIX_CWD") or "").strip()
    if not target:
        return None
    try:
        if os.path.isdir(target):
            os.chdir(os.path.realpath(target))
            return os.getcwd()
        logging.getLogger(__name__).warning("LIX_CWD 目录不存在，忽略: %s", target)
    except OSError as e:
        logging.getLogger(__name__).warning("切换 LIX_CWD 失败: %s", e)
    return None


def _env(name, default=""):
    return (os.environ.get(name) or "").strip() or default


def env_model_entry():
    """从环境变量拼出一条模型条目；没给任何模型相关变量时返回 None。

    Harbor / FrontierHarness Eval 这类评测环境用 ``OPENAI_API_KEY`` +
    ``OPENAI_BASE_URL`` 指向 runtime 内的 LiteLLM 代理（127.0.0.1:4011），
    不写 config.json。支持（优先级从高到低）：
      LIX_BASE_URL > OPENAI_BASE_URL > LIX_API_BASE
      LIX_MODEL > OPENAI_MODEL
      LIX_API_KEY > OPENAI_API_KEY
      LIX_MAX_INPUT / LIX_MAX_OUTPUT / LIX_THINKING_EFFORT
      LIX_PROTOCOL（默认 openai_chat）
    只给了 model 没给 base_url 时仍返回条目（由调用方报错提示 base_url 缺失）。
    """
    api_key = _env("LIX_API_KEY") or _env("OPENAI_API_KEY")
    base_url = _env("LIX_BASE_URL") or _env("OPENAI_BASE_URL") or _env("LIX_API_BASE")
    model = _env("LIX_MODEL") or _env("OPENAI_MODEL")
    if not (api_key or base_url or model):
        return None
    entry = {
        "name": _env("LIX_MODEL_NAME") or model or "env",
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "protocol": _env("LIX_PROTOCOL") or "openai_chat",
    }
    for env_key, field in (("LIX_MAX_INPUT", "max_input"), ("LIX_MAX_OUTPUT", "max_output")):
        raw = _env(env_key)
        if raw:
            try:
                entry[field] = int(raw)
            except ValueError:
                pass
    # v10.0.0 A3：LIX_*_INPUT 为强制覆盖项，显式 0/false/no/off 可强制关；
    # 未设置时不写 entry，由模型声明与协议协商决定（默认 image 开）
    for env_key, field in (("LIX_IMAGE_INPUT", "image_input"),
                           ("LIX_AUDIO_INPUT", "audio_input"),
                           ("LIX_VIDEO_INPUT", "video_input")):
        raw = _env(env_key).lower()
        if raw in ("1", "true", "yes", "on"):
            entry[field] = True
        elif raw in ("0", "false", "no", "off"):
            entry[field] = False
    effort = _env("LIX_THINKING_EFFORT")
    if effort:
        entry["thinking"] = True
        entry["thinking_levels"] = [effort]
        entry["thinking_default"] = effort
        entry["thinking_map"] = {effort: f"effort:{effort}"}
    return entry

# <input> 特殊语法：配置模型时可用它交互式询问用户并获取输入
#   <input>            → 用默认提示询问
#   <input:提示语>      → 用自定义提示语询问
_INPUT_PATTERN = re.compile(r"<input(?::([^>]*))?>")


def resolve_input_value(value, field_name="", default_prompt=None):
    """解析配置值中的 <input> 特殊语法，交互式询问用户并返回其输入。

    用法（写在 config.json 的字段值里）:
        "model": "<input>"                  → 启动时提示"请输入model: "
        "model": "<input:请输入模型名>"      → 启动时提示自定义文案
        也可以夹在字符串中间: "prefix<input>suffix"

    不含 <input> 的值原样返回；用户直接回车/中断时返回空串，由调用方兜底。
    """
    if not isinstance(value, str) or "<input" not in value:
        return value

    def _ask(match):
        label = (match.group(1) or "").strip()
        prompt = label or default_prompt or (f"请输入{field_name}" if field_name else "请输入")
        prompt = prompt.rstrip()
        if prompt and not prompt.endswith((":", "：", "?", "？", "!", "！", " ")):
            prompt += ": "
        try:
            answer = input(f"{Fore.CYAN}{prompt}{Style.RESET_ALL}").strip()
            return answer
        except (EOFError, KeyboardInterrupt):
            return ""

    return _INPUT_PATTERN.sub(_ask, value)


def load_config():
    """加载配置文件"""
    path = os.environ.get("LIX_CONFIG_FILE") or CONFIG_FILE
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {"api": {"engines": {}}, "system": {}, "plugins": {}}
    except json.JSONDecodeError:
        return {"api": {"engines": {}}, "system": {}, "plugins": {}}


def save_config(config):
    """保存配置文件"""
    path = os.environ.get("LIX_CONFIG_FILE") or CONFIG_FILE
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"保存配置失败: {e}")


def get_system_config(key, default=None):
    """获取系统配置"""
    config = load_config()
    return config.get("system", {}).get(key, default)


def set_system_config(key, value):
    """设置系统配置"""
    config = load_config()
    if "system" not in config:
        config["system"] = {}
    config["system"][key] = value
    save_config(config)


# 配置日志：文件留全量 INFO，控制台默认只报 WARNING 以上（--verbose 时放开到 INFO）
try:
    from .verbose import is_verbose as _is_verbose
except ImportError:  # 被当作顶层模块单独导入时
    try:
        from verbose import is_verbose as _is_verbose
    except ImportError:
        def _is_verbose():
            return False

_LOG_FORMAT = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'


def log_file_path() -> str:
    """日志文件路径：LIX_LOG_FILE 优先，否则 data_dir()/lix_cli.log。

    交互与 headless 用同一路径（TUI 的 /log 命令也读它）。headless 落在
    LIX_DATA_DIR 下，每个 trial 各写各的，不再挤在共享的 /tmp/lix_cli.log 里。
    """
    env_path = (os.environ.get("LIX_LOG_FILE") or "").strip()
    if env_path:
        return env_path
    try:
        base = data_dir()
    except Exception:
        base = tempfile.gettempdir()
    return os.path.join(base, "lix_cli.log")


def _setup_logging():
    """把文件 handler 显式挂到 root logger 上。

    不用 logging.basicConfig：root 已有 handler 时（pytest / 宿主先配了 logging）
    basicConfig 是 no-op，文件 handler 会静默挂不上，日志文件一直是空的。
    """
    global _log_path, _file_handler, _console_handler
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # 模块重载 / 重复调用：先摘掉本模块上次挂的 handler，避免同一条日志写多份
    for h in list(root.handlers):
        if getattr(h, "_lix_managed", False):
            root.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass

    formatter = logging.Formatter(_LOG_FORMAT)

    file_handler = None
    log_path = log_file_path()
    try:
        parent = os.path.dirname(os.path.abspath(log_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding='utf-8')
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        file_handler._lix_managed = True
    except Exception:
        # 只读目录 / 容器里没有写权限：退回只上控制台，不阻塞导入
        file_handler = None

    # 控制台 handler：root 上没有别家的 handler（正常 CLI 启动）才加，
    # 避免在 pytest / 宿主应用里抢输出。
    # headless（评测 / 管道）不加：错误只由 run_headless 打印一次到 stderr，
    # 全量日志走文件（LIX_DATA_DIR/lix_cli.log），stderr 不被日志行淹没。
    console_handler = None
    if (not headless_requested()
            and not any(not getattr(h, "_lix_managed", False) for h in root.handlers)):
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO if _is_verbose() else logging.WARNING)
        console_handler.setFormatter(formatter)
        console_handler._lix_managed = True

    for h in (file_handler, console_handler):
        if h is not None:
            root.addHandler(h)
    _log_path, _file_handler, _console_handler = log_path, file_handler, console_handler
    return log_path, file_handler, console_handler


_setup_logging()

# 第三方库的心跳日志（httpx 每发一次请求就打一行）不上屏也不进日志文件
for _noisy in ('httpx', 'httpcore', 'urllib3', 'requests', 'openai', 'PIL',
               'markdown_it', 'websockets', 'websocket', 'comtypes', 'textual'):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

logger = logging.getLogger(__name__)
