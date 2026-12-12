"""OpenAI 格式模型注册表。

把「多个 OpenAI 格式模型」从 config.json 的单槽位升级为可管理的列表，
支持在线增删、切换、持久化，免去每次手改配置文件。

配置结构（api.engines.openai）:
    {
      "models": [
        {"name": "讯飞xop", "base_url": "...", "api_key": "...", "model": "xophunyuan7bmt"},
        {"name": "gpt4o",   "base_url": "https://api.openai.com/v1", "api_key": "...", "model": "gpt-4o"}
      ],
      "current": "讯飞xop"
    }

向后兼容：若没有 models 列表，把扁平的 api_key/base_url/model 当作单条隐式模型，
其 name 取 model 值（空则 "default"）。
"""

from lix_core.config import load_config, save_config

# ── 模型能力/限额字段（添加模型时必须由用户输入；旧条目自动补默认）──

MODEL_EXTRA_DEFAULTS = {
    "max_input": 131072,       # 上下文（token）；= 128K，用户未填时的兜底
    "max_output": 4096,        # 最大输出（token）
    "image_input": False,      # 支持图片输入
    "video_input": False,      # 支持视频输入
    "audio_input": False,      # 支持音频输入
    "thinking": False,         # 支持思考（推理）
    "thinking_levels": [],     # 支持的挡位，如 ["low", "medium", "high"]
    "thinking_default": "",    # 默认挡位（空 = 不显式下发）
}

# 业界常见的思考挡位枚举（档位名各家长得差不多，这里给候选，允许自定义）
THINKING_LEVEL_CANDIDATES = ("minimal", "low", "medium", "high")

# ── 上下文单位（用户输入按 K，存储按 token）──

CONTEXT_K = 1024
DEFAULT_CONTEXT_K = 128     # 不填时的默认上下文：128K = 131072 token


def parse_context_k(raw, default_k=DEFAULT_CONTEXT_K):
    """把用户输入的上下文（单位 K）解析成 token 数。

    接受 ``128``、``128K``、``128k``、``0.5``；空值返回 ``default_k * 1024``；
    非法或非正数返回 None，由调用方报错。
    """
    text = str(raw if raw is not None else "").strip().lower().replace(" ", "")
    if not text:
        return int(default_k * CONTEXT_K)
    if text.endswith("k"):
        text = text[:-1]
    try:
        value = float(text)
    except ValueError:
        return None
    if value <= 0:
        return None
    return int(round(value * CONTEXT_K))


def format_context_k(tokens):
    """token 数 → 便于阅读的 K 表示（131072 → ``128K``，0 → ``-``）。"""
    try:
        n = int(tokens or 0)
    except (TypeError, ValueError):
        return "-"
    if n <= 0:
        return "-"
    return f"{n / CONTEXT_K:.0f}K" if n >= CONTEXT_K else str(n)


def with_defaults(m):
    """补齐新字段（不动已有值）"""
    out = dict(m)
    for k, v in MODEL_EXTRA_DEFAULTS.items():
        out.setdefault(k, v)
    return out


def migrate_legacy():
    """把旧『引擎架构』时代的配置迁移成扁平 OpenAI 格式模型条目（幂等）。

    覆盖两种旧形：
      1) cfg["models"] = {name: {engine, fields, default}}（已删的 model_config 形态）
      2) api.engines.<engine> 扁平单槽（含 ollama 的旧地址/max_token_k）
    ollama 条目统一改走 /v1 兼容口。迁移完成后旧数据移除。
    """
    cfg = _load()
    changed = False

    # ── 1) model_config 形态：cfg["models"] 是 dict ──
    old_models = cfg.get("models")
    if isinstance(old_models, dict) and old_models:
        block = _openai_block(cfg)
        items = block.get("models") or []
        names = {m.get("name") for m in items}
        for name, info in old_models.items():
            if not isinstance(info, dict) or name in names:
                continue
            fields = dict(info.get("fields") or {})
            engine = info.get("engine", "")
            entry = {
                "name": name,
                "base_url": fields.get("base_url", ""),
                "api_key": fields.get("api_key", ""),
                "model": fields.get("model", ""),
            }
            if engine == "ollama":
                base = (entry["base_url"] or "http://localhost:11434").rstrip("/")
                if not base.endswith("/v1"):
                    base += "/v1"
                entry["base_url"] = base
                try:
                    entry["max_input"] = int(float(fields.get("max_token_k", 32)) * 1024)
                except (TypeError, ValueError):
                    pass
            if entry["model"]:
                items.append(with_defaults(entry))
                names.add(name)
                if info.get("default") and not block.get("current"):
                    block["current"] = name
                changed = True
        block["models"] = items
        if items and not block.get("current"):
            block["current"] = items[0]["name"]
        cfg.pop("models", None)
        changed = True

    # ── 2) api.engines.<engine> 扁平单槽（openai/ollama 之外的引擎不管）──
    engines = ((cfg.get("api") or {}).get("engines") or {})
    for eng_name in ("openai", "ollama"):
        ecfg = engines.get(eng_name) or {}
        if not isinstance(ecfg, dict) or not ecfg.get("model"):
            continue
        if ecfg.get("models"):
            continue        # 已是注册表形态
        block = _openai_block(cfg)
        items = block.get("models") or []
        if any(m.get("model") == ecfg.get("model") and m.get("base_url") for m in items):
            continue
        base = ecfg.get("base_url", "")
        if eng_name == "ollama":
            base = (base or "http://localhost:11434").rstrip("/")
            if not base.endswith("/v1"):
                base += "/v1"
        entry = {
            "name": f"{eng_name}-{ecfg.get('model')}".replace(":", "-"),
            "base_url": base,
            "api_key": ecfg.get("api_key", ""),
            "model": ecfg.get("model", ""),
        }
        if eng_name == "ollama":
            try:
                entry["max_input"] = int(float(ecfg.get("max_token_k", 32)) * 1024)
            except (TypeError, ValueError):
                pass
        items.append(with_defaults(entry))
        block["models"] = items
        if not block.get("current"):
            block["current"] = entry["name"]
        changed = True

    if changed:
        _persist(cfg)
    return changed

# 测试可临时覆盖配置路径
_CONFIG_PATH = None


def _set_config_path(path):
    """仅供测试：指向临时 config.json"""
    global _CONFIG_PATH
    _CONFIG_PATH = path


def _load():
    if _CONFIG_PATH:
        try:
            with open(_CONFIG_PATH, 'r', encoding='utf-8') as f:
                return __import__('json').load(f)
        except (FileNotFoundError, __import__('json').JSONDecodeError):
            return {"api": {"engines": {}}, "system": {}}
    return load_config()


def _persist(cfg):
    if _CONFIG_PATH:
        with open(_CONFIG_PATH, 'w', encoding='utf-8') as f:
            __import__('json').dump(cfg, f, ensure_ascii=False, indent=2)
        return
    save_config(cfg)


def _openai_block(cfg):
    return cfg.setdefault("api", {}).setdefault("engines", {}).setdefault("openai", {})


def list_models(cfg=None):
    """返回 (models:list[dict], current:str|None)。

    无 models 列表时返回单条隐式模型（由扁平 api_key/base_url/model 构成）。
    """
    cfg = cfg or _load()
    block = _openai_block(cfg)
    models = block.get("models")
    if not models:
        m = block.get("model") or "default"
        implicit = {
            "name": m,
            "base_url": block.get("base_url", ""),
            "api_key": block.get("api_key", ""),
            "model": block.get("model", ""),
        }
        return [with_defaults(implicit)], (block.get("current") or m)
    current = block.get("current") or (models[0]["name"] if models else None)
    return [with_defaults(m) for m in models], current


def get_model(name=None, cfg=None):
    """取某模型配置；name=None 取 current。找不到返回 None。"""
    models, current = list_models(cfg)
    target = name or current
    if not target:
        return None
    for m in models:
        if m.get("name") == target:
            return with_defaults(m)
    return None


def set_current(name):
    """把 current 指针指向 name 并落盘。name 必须存在，否则返回 False。"""
    cfg = _load()
    block = _openai_block(cfg)
    models = block.get("models") or []
    if not any(m.get("name") == name for m in models):
        return False
    block["current"] = name
    _persist(cfg)
    return True


def add_model(entry):
    """新增或更新模型，落盘并返回其 name。

    entry: {"name", "base_url", "api_key", "model"}。同名则更新。
    首次添加会从扁平配置迁移出第一条隐式模型，且保持 current 不跳变。
    """
    name = (entry.get("name") or "").strip()
    if not name:
        raise ValueError("模型 name 不能为空")
    cfg = _load()
    block = _openai_block(cfg)
    models = block.get("models")
    if not models:
        old_name = block.get("model") or "default"
        models = [{
            "name": old_name,
            "base_url": block.get("base_url", ""),
            "api_key": block.get("api_key", ""),
            "model": block.get("model", ""),
        }]
        block["models"] = models
        if not block.get("current"):
            block["current"] = old_name
    for m in models:
        if m.get("name") == name:
            m.update(entry)
            _persist(cfg)
            return name
    models.append(dict(entry))
    _persist(cfg)
    return name


def remove_model(name):
    """删除模型，返回是否成功（找不到返回 False）。
    若删除的是 current，则 current 回退到列表第一个。
    """
    cfg = _load()
    block = _openai_block(cfg)
    models = block.get("models") or []
    new = [m for m in models if m.get("name") != name]
    if len(new) == len(models):
        return False
    block["models"] = new
    if block.get("current") == name:
        block["current"] = new[0]["name"] if new else None
    _persist(cfg)
    return True


# ── 连通性测试（添加模型流程的「测试链接」步骤）──

def _test_by_protocol(entry, protocol, timeout=12):
    """非 OpenAI Chat 格式的连通性探测。

    这些端点没有统一的 /models 列表口，所以只发一次 max_tokens=1 的最小请求，
    返回 200 且能被适配器解析即视为连通。
    """
    import time
    result = {
        "ok": False, "latency_ms": 0, "models_ok": False, "chat_ok": False,
        "model_count": 0, "model_found": None, "models": [], "error": "", "hint": "",
    }
    started = time.time()
    try:
        import requests
        from lix_core.protocols import get_adapter
    except Exception as e:
        result["error"] = f"缺少依赖: {e}"
        return result

    base = (entry.get("base_url") or "").strip().rstrip("/")
    key = (entry.get("api_key") or "").strip()
    model = (entry.get("model") or "").strip()
    extra = entry.get("headers") if isinstance(entry.get("headers"), dict) else None
    if not model:
        result["error"] = "model 为空，无法验证"
        return result

    adapter = get_adapter(protocol)
    result["hint"] = f"{protocol} 格式：直接发最小请求探测（该格式无 /models 口）"
    try:
        url = adapter.build_url(base, model, stream=False)
        headers = adapter.build_headers(key, extra)
        body = adapter.build_body(
            model, [{"role": "user", "content": "ping"}],
            max_tokens=1, stream=False)
        r = requests.post(url, json=body, headers=headers, timeout=timeout)
        result["latency_ms"] = int((time.time() - started) * 1000)
        if r.status_code == 200:
            result["chat_ok"] = True
            result["ok"] = True
            try:
                adapter.parse_response(r.json())
            except Exception:
                pass
        else:
            result["error"] = adapter.describe_error(r.status_code, r.text)
    except Exception as e:
        result["latency_ms"] = int((time.time() - started) * 1000)
        result["error"] = f"{protocol} 探测失败: {type(e).__name__}: {e}"
    return result


def test_model_connection(entry, timeout=12):
    """按 OpenAI 兼容协议实测一个模型条目，返回结构化结果。

    顺序：
      1) GET  {base_url}/models      —— 验证地址与鉴权，顺便拿可模型数
      2) POST {base_url}/chat/completions（max_tokens=1）—— 验证该模型真能出字

    只有第 2 步成功才算连通（ok=True）：有些网关 /models 可口但模型名写错。

    返回:
      {ok, latency_ms, models_ok, chat_ok, model_count, model_found,
       models(list), error(str), hint(str)}
    """
    import time
    result = {
        "ok": False, "latency_ms": 0, "models_ok": False, "chat_ok": False,
        "model_count": 0, "model_found": None, "models": [], "error": "", "hint": "",
    }
    base = (entry.get("base_url") or "").strip().rstrip("/")
    key = (entry.get("api_key") or "").strip()
    model = (entry.get("model") or "").strip()
    if not base:
        result["error"] = "base_url 为空"
        return result
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")].rstrip("/")

    # 非 OpenAI Chat 格式没有 /models 这种统一探测口，直接用适配器发一次最小请求
    try:
        from lix_core.protocols import normalize_protocol
        _proto = normalize_protocol(entry.get("protocol"))
    except Exception:
        _proto = "openai_chat"
    if _proto != "openai_chat":
        return _test_by_protocol(entry, _proto, timeout)

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    try:
        import requests
    except Exception as e:                       # requests 缺失时降级提示
        result["error"] = f"缺少 requests 依赖: {e}"
        return result

    started = time.time()

    # 1) /models
    try:
        r = requests.get(base + "/models", headers=headers, timeout=timeout)
        if r.status_code == 200:
            data = r.json() if r.content else {}
            items = data.get("data") if isinstance(data, dict) else None
            if isinstance(items, list):
                ids = [str(m.get("id", "")) for m in items if isinstance(m, dict) and m.get("id")]
                result["models_ok"] = True
                result["models"] = ids
                result["model_count"] = len(ids)
                if model:
                    result["model_found"] = model in ids
            else:
                result["hint"] = "/models 返回格式不是标准 OpenAI 列表"
        elif r.status_code in (401, 403):
            result["hint"] = f"/models 鉴权失败（HTTP {r.status_code}），检查 api_key"
        else:
            result["hint"] = f"/models 返回 HTTP {r.status_code}"
    except Exception as e:
        result["hint"] = f"/models 不可达（{type(e).__name__}）"

    # 2) 真实出字测试
    if not model:
        result["error"] = "model 为空，无法验证"
        result["latency_ms"] = int((time.time() - started) * 1000)
        return result
    try:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
            "stream": False,
        }
        r = requests.post(base + "/chat/completions", json=body, headers=headers, timeout=timeout)
        if r.status_code == 200:
            result["chat_ok"] = True
        else:
            snippet = (r.text or "").strip().replace("\n", " ")[:180]
            result["error"] = f"chat/completions HTTP {r.status_code}: {snippet}"
    except Exception as e:
        result["error"] = f"chat/completions 失败: {type(e).__name__}: {e}"

    result["latency_ms"] = int((time.time() - started) * 1000)
    result["ok"] = bool(result["chat_ok"])
    return result
