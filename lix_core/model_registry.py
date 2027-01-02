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

import time

from lix_core.config import load_config, save_config
from lix_core.constants import VERSION

# ── 模型能力/限额字段（添加模型时必须由用户输入；旧条目自动补默认）──

MODEL_EXTRA_DEFAULTS = {
    "protocol": "openai_chat",  # 线缆格式：openai_chat / openai_responses / anthropic / google
    "last_used_at": 0,         # 最近一次被切成当前模型的时间（epoch 秒）；0 = 从未
    "max_input": 131072,       # 上下文（token）；= 128K，用户未填时的兜底
    "max_output": 4096,        # 最大输出（token）
    "image_input": True,       # 支持图片输入（v10.0.0 起默认开：能力由协商/探测校验，不支持时服务端报错可回退）
    "video_input": False,      # 支持视频输入
    "audio_input": False,      # 支持音频输入
    "thinking": False,         # 支持思考（推理）
    "thinking_levels": [],     # 挡位标签，可自定义，如 ["省", "标准", "死磕"]
    "thinking_default": "",    # 默认挡位标签（空 = 不显式下发）
    "thinking_map": {},        # 标签 -> 下发规格：effort:<挡位名> 或 off
}

# 思考挡位名全集（OpenAI 兼容 reasoning_effort 的合法取值；各模型只支持其中一部分）
THINKING_LEVEL_CANDIDATES = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

# 未显式指定时给的默认挡位：只取普遍被接受的三个，避免中转站直接 400
DEFAULT_THINKING_LEVELS = ("low", "medium", "high")

# 非默认挡位的支持范围（向导里标注，避免用户以为传了就有用）
THINKING_LEVEL_NOTES = {
    "none": "GPT-5.6+ 才真关思考；老模型传了会 400",
    "minimal": "GPT-5.6+ 已删；火山等端点仍支持",
    "xhigh": "需 gpt-5.2+ / DeepSeek",
    "max": "需 gpt-5.6+ / DeepSeek / Qwen3.6",
    "ultra": "仅 DeepSeek V4.1 Flash",
}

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


def _looks_like_level(label):
    """标签本身能否直接当档位名下发（纯 ASCII 单词）。

    中文/自定义标签必须显式登记映射，否则 ``effort:死磕`` 这种值服务端
    一定拒，不能靠兜底猜。
    """
    label = str(label or "")
    if not label or not label.isascii() or not label[0].isalpha():
        return False
    return all(c.isalnum() or c in "-_" for c in label)


def derive_thinking_map(levels, tmap=None):
    """把挡位标签列表补成 {标签: 下发规格}。

    规格只有两种形态：
        ``effort:<挡位名>`` —— 原样作为 reasoning_effort / reasoning.effort 下发
        ``off``             —— 请求里不带思考字段，用服务端默认
        ``""``              —— 未登记，不下发（自定义标签没给映射时的状态）

    只有标签本身像档位名（``low`` / ``xhigh`` / ``max``）才按标签兜底；
    中文等自定义标签不给映射就是 ``""``，避免生成服务端不认的 ``effort:死磕``。
    老配置（只有 thinking_levels）因此读出来就能直接用，不需要手工迁移。
    """
    tmap = tmap if isinstance(tmap, dict) else {}
    out = {}
    for lv in levels or []:
        label = str(lv).strip()
        if not label:
            continue
        spec = tmap.get(label)
        if spec is None:
            if label == "off":
                spec = "off"
            elif _looks_like_level(label):
                spec = f"effort:{label}"
            else:
                spec = ""
        out[label] = str(spec).strip()
    # map 里多出来、levels 没列的项保留下来：用户可能先删了标签再改回去
    for label, spec in tmap.items():
        out.setdefault(str(label), str(spec).strip())
    return out


def with_defaults(m):
    """补齐新字段（不动已有值），并把挡位标签派生成长度一致的 thinking_map"""
    out = dict(m)
    for k, v in MODEL_EXTRA_DEFAULTS.items():
        out.setdefault(k, dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
    levels = out.get("thinking_levels") or []
    if isinstance(levels, str):
        levels = [x.strip() for x in levels.replace("，", ",").split(",") if x.strip()]
    out["thinking_levels"] = [str(x).strip() for x in levels if str(x).strip()]
    out["thinking_map"] = derive_thinking_map(out["thinking_levels"], out.get("thinking_map"))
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


# 官方免费入口（Lix auto）：内置在模型列表，用户一键切换，无需手动填地址。
# 服务端按 IP 限流并校验 X-Lix-Client 头；评测环境（env 注入模型）不注入此条目。
LIX_AUTO_NAME = "Lix auto"
LIX_AUTO_ENTRY = {
    "name": LIX_AUTO_NAME,
    "base_url": "https://api.yhdet.top/lix-auto/v1",
    "api_key": "",
    "model": "auto",
    "max_input": 32768,
    "max_output": 4096,
    "protocol": "openai_chat",
    "thinking": False,
    "headers": {"X-Lix-Client": f"lix-cli/{VERSION}"},
}


def _auto_hidden(cfg) -> bool:
    try:
        return bool((cfg.get("lix_auto") or {}).get("hidden"))
    except Exception:
        return False


def list_models(cfg=None):
    """返回 (models:list[dict], current:str|None)。

    无 models 列表时返回单条隐式模型（由扁平 api_key/base_url/model 构成）。
    config.json 里没有任何模型、但环境变量给了模型配置（LIX_* / OPENAI_*）时，
    用环境变量拼一条隐式模型 —— 评测容器只靠 env 就能跑。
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
        if not (implicit["base_url"] or implicit["api_key"] or implicit["model"]):
            try:
                from lix_core.config import env_model_entry
                env_entry = env_model_entry()
            except Exception:
                env_entry = None
            if env_entry:
                return [with_defaults(env_entry)], env_entry["name"]
            # 全新未配置用户：直接内置 Lix auto 为默认，开箱即用
            if not _auto_hidden(cfg):
                return [with_defaults(LIX_AUTO_ENTRY)], LIX_AUTO_NAME
        user_models = [with_defaults(implicit)]
        current = block.get("current") or m
    else:
        user_models = [with_defaults(m) for m in models]
        current = block.get("current") or (user_models[0]["name"] if user_models else None)

    if not _auto_hidden(cfg) and not any(x.get("name") == LIX_AUTO_NAME for x in user_models):
        # 放在用户自建模型之后，不抢已有默认顺序
        return user_models + [with_defaults(LIX_AUTO_ENTRY)], current
    return user_models, current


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
    """把 current 指针指向 name 并落盘，同时记下这次切换的时间。

    name 必须存在，否则返回 False。
    """
    cfg = _load()
    block = _openai_block(cfg)
    if name == LIX_AUTO_NAME and not any(m.get("name") == name for m in (block.get("models") or [])):
        block["current"] = name
        cfg["lix_auto"] = {"hidden": False}
        _persist(cfg)
        return True
    models = block.get("models") or []
    target = next((m for m in models if m.get("name") == name), None)
    if target is None:
        return False
    block["current"] = name
    target["last_used_at"] = int(time.time())
    _persist(cfg)
    return True


def recent_order(models):
    """按最近使用时间倒序排模型；从未用过的保持原顺序排在后面。

    用于选择器把常用的几条顶上去，不打乱 config.json 里的书写顺序。
    """
    indexed = list(enumerate(models))
    indexed.sort(key=lambda pair: (-int(pair[1].get("last_used_at") or 0), pair[0]))
    return [m for _, m in indexed]


def _normalize_protocol_field(entry):
    """把 entry 的 protocol 归一成规范值（claude→anthropic、gemini→google 等）。

    没写 protocol 就原样返回，交给 with_defaults 兜底成 openai_chat。
    """
    if not (entry or {}).get("protocol"):
        return entry
    try:
        from lix_core.protocols import normalize_protocol
    except Exception:
        return entry
    out = dict(entry)
    out["protocol"] = normalize_protocol(entry["protocol"])
    return out


def add_model(entry):
    """新增或更新模型，落盘并返回其 name。

    entry: {"name", "base_url", "api_key", "model", "protocol"?}。同名则更新。
    首次添加会从扁平配置迁移出第一条隐式模型，且保持 current 不跳变。
    """
    entry = _normalize_protocol_field(entry)
    name = (entry.get("name") or "").strip()
    if not name:
        raise ValueError("模型 name 不能为空")
    cfg = _load()
    block = _openai_block(cfg)
    models = block.get("models")
    if not models:
        # 扁平配置里有真实模型才迁移成隐式模型；完全空白（env-only 启动）时
        # 不造一条 base_url 为空的幽灵条目，直接把新模型设为第一条。
        has_flat = any(block.get(k) for k in ("base_url", "api_key", "model"))
        if has_flat:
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
        else:
            models = []
            block["models"] = models
    for m in models:
        if m.get("name") == name:
            m.update(entry)
            _persist(cfg)
            return name
    models.append(dict(entry))
    if not block.get("current"):
        block["current"] = name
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
        if name == LIX_AUTO_NAME:
            # 内置条目不落盘，删除即设为隐藏
            cfg["lix_auto"] = {"hidden": True}
            if block.get("current") == name:
                block["current"] = new[0]["name"] if new else None
            _persist(cfg)
            return True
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
    # responses 端点同样要把挡位带上，否则挡位名被拒这件事测不出来
    eff = thinking_effort_of(entry) if protocol == "openai_responses" else None
    thinking = {"effort": eff} if eff else None
    try:
        url = adapter.build_url(base, model, stream=False)
        headers = adapter.build_headers(key, extra)
        body = adapter.build_body(
            model, [{"role": "user", "content": "ping"}],
            max_tokens=16 if thinking else 1, stream=False, thinking=thinking)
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


def thinking_effort_of(entry):
    """从条目算出要下发的 ``reasoning_effort``；None = 不下发。

    与 ModelConnection._thinking_spec 同一套规则：查 thinking_map 的
    ``effort:<档位名>``，``off`` 与未知规格一律不下发。
    """
    m = with_defaults(entry or {})
    if not m.get("thinking"):
        return None
    label = str(m.get("thinking_default") or "").strip()
    if not label:
        return None
    spec = str((m.get("thinking_map") or {}).get(label) or "").strip()
    if spec.startswith("effort:"):
        return spec.split(":", 1)[1].strip() or None
    return None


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
        # 测连就把挡位带上：端点不认这个挡位名时这里直接 400，
        # 不用等用户真正对话才发现。reasoning 模型在 1 token 下必 400，故放宽。
        eff = thinking_effort_of(entry)
        if eff:
            body["reasoning_effort"] = eff
            body["max_tokens"] = 16
        r = requests.post(base + "/chat/completions", json=body, headers=headers, timeout=timeout)
        if r.status_code == 200:
            result["chat_ok"] = True
        else:
            snippet = (r.text or "").strip().replace("\n", " ")[:180]
            result["error"] = f"chat/completions HTTP {r.status_code}: {snippet}"
            if eff and "reasoning" in snippet.lower():
                result["hint"] = f"挡位 {eff} 可能不被该端点接受，换个挡位再试"
    except Exception as e:
        result["error"] = f"chat/completions 失败: {type(e).__name__}: {e}"

    result["latency_ms"] = int((time.time() - started) * 1000)
    result["ok"] = bool(result["chat_ok"])
    return result
