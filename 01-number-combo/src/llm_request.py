# -*- coding: utf-8 -*-
"""
LLM 请求模块：调用大模型（OpenAI 兼容接口）进行对话。

配置来源（优先级：环境变量 > .env 文件 > 默认值）：
  ARK_API_KEY    API 密钥（必填）
  LLM_BASE_URL   接口地址，默认火山方舟 https://ark.cn-beijing.volces.com/api/v3
  LLM_MODEL      模型 ID 或推理接入点 ep-xxxx

按模型独立接入（可选，优先级高于上面的全局值）：
  data/model_endpoints.local.json 保存 {model: {base_url, api_key}}，
  可通过 Web 控制台「接入设置」维护；未配置的模型自动回退全局配置。

.env 文件放在项目根目录（本脚本的上两级），格式为 KEY=VALUE（# 开头为注释）。
"""

import json
import os
import random
import sys
import threading
import time
from pathlib import Path

import requests

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
ENDPOINTS_FILE = (Path(__file__).resolve().parent.parent
                  / "data" / "model_endpoints.local.json")
MAX_RETRY_DELAY = 30  # 单次退避上限（秒）
_ENDPOINTS_LOCK = threading.RLock()


def unique_models(models):
    """保持原有顺序和 ID 写法，标准版与同权重经济版不重复参测。"""
    ids = {}
    for model in models:
        name = str(model).strip()
        if name:
            ids.setdefault(name.casefold(), name)
    if "deepseek-v4.1-flash" in ids:
        ids.pop("deepseek-v4.1-flash-economy", None)
    return list(ids.values())


def load_env(path=ENV_FILE):
    """解析 .env 文件，写入 os.environ（不覆盖已存在的环境变量）。"""
    if not path.exists():
        return {}
    loaded = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded


# ---------------------------------------------------------------- 按模型独立接入
# data/model_endpoints.local.json（已 gitignore）保存每个模型自己的 base_url / api_key。
# 未配置的模型自动回退到 .env 的全局 LLM_BASE_URL / ARK_API_KEY。

def load_model_endpoints():
    """返回 {model: {base_url?, api_key?, updated_at?}}；文件缺失/损坏时返回空。"""
    with _ENDPOINTS_LOCK:
        if not ENDPOINTS_FILE.exists():
            return {}
        try:
            data = json.loads(ENDPOINTS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        models = data.get("models") if isinstance(data, dict) else None
        return dict(models) if isinstance(models, dict) else {}


def _write_model_endpoints(models):
    ENDPOINTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ENDPOINTS_FILE.with_name(ENDPOINTS_FILE.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "models": models},
                              ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, ENDPOINTS_FILE)


def get_model_endpoint(model):
    return dict(load_model_endpoints().get(str(model or "").strip()) or {})


def set_model_endpoint(model, base_url=None, api_key=None, clear=False):
    """新增/更新/清除某个模型的独立接入配置。

    base_url / api_key 为 None 表示“保持不变”；传空字符串表示清除该项。
    clear=True 表示清空该模型的全部独立配置（回退全局）。
    """
    model = str(model or "").strip()
    if not model:
        raise ValueError("model 不能为空")
    with _ENDPOINTS_LOCK:
        models = load_model_endpoints()
        if clear:
            models.pop(model, None)
            _write_model_endpoints(models)
            return {}

        entry = dict(models.get(model) or {})
        if base_url is not None:
            url = str(base_url).strip().rstrip("/")
            if url:
                entry["base_url"] = url
            else:
                entry.pop("base_url", None)
        if api_key is not None:
            key = str(api_key).strip()
            if key:
                entry["api_key"] = key
            else:
                entry.pop("api_key", None)

        if entry.get("base_url") or entry.get("api_key"):
            entry["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            models[model] = entry
        else:
            models.pop(model, None)
        _write_model_endpoints(models)
        return dict(entry)


def has_usable_key(key):
    k = str(key or "").strip()
    return bool(k) and k != "your-api-key-here"


def mask_api_key(key):
    """只给前端看脱敏后的 Key，绝不返回原文。"""
    key = str(key or "")
    if not key:
        return ""
    if len(key) <= 10:
        return "已配置（隐藏）"
    return "…" + key[-4:]


def resolve_endpoint(model, cfg=None):
    """把某个模型的独立 base_url / api_key 叠加到全局配置上。"""
    effective_model = str(model or "").strip()
    if cfg is None:
        cfg = get_config(model=effective_model or None, require_key=False)
    else:
        cfg = dict(cfg)
    per = get_model_endpoint(effective_model) if effective_model else {}
    if per.get("base_url"):
        cfg["base_url"] = str(per["base_url"]).rstrip("/")
    if per.get("api_key"):
        cfg["api_key"] = per["api_key"]
    if effective_model:
        cfg["model"] = effective_model
    return cfg


def describe_model_endpoint(model, cfg=None):
    """给后台列表用的脱敏描述。"""
    if cfg is None:
        cfg = get_config(model=model or None, require_key=False)
    per = get_model_endpoint(model)
    return {
        "model": model,
        "base_url": per.get("base_url", ""),
        "effective_base_url": per.get("base_url") or cfg.get("base_url", ""),
        "has_key": bool(per.get("api_key")),
        "key_hint": mask_api_key(per.get("api_key")),
        "custom": bool(per.get("base_url") or per.get("api_key")),
        "updated_at": per.get("updated_at", ""),
    }


def effective_max_tokens(model=None, max_tokens=None):
    """本次请求实际采用的输出上限：显式传入优先，否则取 .env 的 LLM_MAX_TOKENS。"""
    if max_tokens is not None:
        try:
            return int(max_tokens)
        except (TypeError, ValueError):
            return max_tokens
    try:
        cfg = get_config(model=model, require_key=False)
    except SystemExit:
        return None
    return cfg.get("max_tokens")


def retry_delay(attempt, response=None):
    """收到 429/5xx/网络错误后的等待秒数（attempt 从 1 开始）。

    优先使用服务端 Retry-After；否则 1s、2s、4s、8s… 指数退避并加随机抖动。
    上限 MAX_RETRY_DELAY。
    """
    if response is not None:
        raw = (response.headers or {}).get("Retry-After")
        if raw:
            try:
                return min(MAX_RETRY_DELAY, max(0.0, float(raw)))
            except (TypeError, ValueError):
                pass
    delay = min(MAX_RETRY_DELAY, 2 ** (attempt - 1))
    return delay + random.uniform(0, 0.5)


def load_caps():
    """读取 .env 里的 LLM_MODEL_CAPS_JSON，失败时返回空 dict。"""
    env = load_env()
    raw = (env.get("LLM_MODEL_CAPS_JSON")
           or os.environ.get("LLM_MODEL_CAPS_JSON") or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def temperature_capability(model):
    """返回模型的温度能力：{known, adjustable, locked_to}。

    known=False 表示没有探测数据，调用方应按“未知”放行，不要据此拦截。
    adjustable=False 且 locked_to 不为空：只能使用锁定值，其它值会 400。
    """
    cap = load_caps().get(model) or {}
    if not cap or cap.get("temperature") is not False:
        return {"known": bool(cap), "adjustable": True, "locked_to": None}
    locked = cap.get("temperature_locked_to")
    try:
        locked = None if locked is None else float(locked)
    except (TypeError, ValueError):
        locked = None
    return {"known": True, "adjustable": False, "locked_to": locked}


def model_caps(model):
    """返回某个模型在 .env 里的完整能力探测记录；无记录返回空 dict。"""
    return dict(load_caps().get(str(model or "").strip()) or {})


def param_supported(model, name):
    """查询探测记录中的单项能力。

    name 常用值：thinking_on / thinking_off / thinking_budget / reasoning_effort /
    temperature。
    known=False 表示没有探测数据——调用方应按“未知”处理（可放行，再用运行时预检兜底）。
    """
    cap = model_caps(model)
    if not cap:
        return {"known": False, "supported": None}
    if cap.get("available") is False:
        return {"known": True, "supported": False}
    return {"known": name in cap, "supported": cap.get(name) is not False}


def get_config(model=None, require_key=True):
    """读取全局 API 配置（.env + 环境变量）。

    model 参数只用于确定默认模型/错误提示；按模型的 base_url / api_key 覆盖
    由 resolve_endpoint() 在真正发请求的层级完成。
    require_key=False 时不强制要求全局 Key（允许完全依赖每模型独立 Key）。
    """
    load_env()
    api_key = os.environ.get("ARK_API_KEY", "").strip()
    base_url = os.environ.get("LLM_BASE_URL",
                              "https://ark.cn-beijing.volces.com/api/v3").strip().rstrip("/")
    resolved_model = str(model or os.environ.get("LLM_MODEL", "")).strip()
    # 深度思考开关：enabled / disabled / 空（不传，用模型默认）
    thinking = os.environ.get("LLM_THINKING", "").strip().lower() or None
    raw_max = os.environ.get("LLM_MAX_TOKENS", "").strip()
    max_tokens = int(raw_max) if raw_max.isdigit() else None
    if require_key and not has_usable_key(api_key):
        sys.exit("❌ 未配置 API Key：请编辑 .env 填写 ARK_API_KEY，"
                 "或在 Web「接入设置」里给模型单独填 Key。")
    if not resolved_model:
        sys.exit("❌ 未配置模型：请编辑 .env 文件填写 LLM_MODEL。")
    return {"api_key": api_key, "base_url": base_url, "model": resolved_model,
            "thinking": thinking, "max_tokens": max_tokens}


def chat_detail(messages, temperature=0.3, timeout=180, max_retries=4, thinking=None,
                max_tokens=None, model=None):
    """
    同 chat，但返回完整信息 dict：
      content       模型回复文本
      reasoning     深度思考过程（未开启思考或模型不支持时为空字符串）
      usage         token 用量 {"prompt_tokens", "completion_tokens", "total_tokens",
                            "completion_tokens_details": {"reasoning_tokens": ...}, ...}
      finish_reason 结束原因："stop" 正常 / "length" 被 max_tokens 截断
    max_tokens: 限制本次输出的 token 总量（含思考内容）；None=用 .env 的 LLM_MAX_TOKENS
    model:      本次使用的模型 ID；None=用 .env 的 LLM_MODEL
    """
    cfg = get_config(model, require_key=False)
    effective_model = model or cfg["model"]
    cfg = resolve_endpoint(effective_model, cfg)
    if not has_usable_key(cfg.get("api_key")):
        sys.exit(f"❌ 模型 {effective_model} 没有可用 API Key："
                 f"请配置全局 ARK_API_KEY，或在 Web「接入设置」里给该模型单独填 Key。")
    if thinking is None:
        thinking = cfg["thinking"]
    if max_tokens is None:
        max_tokens = cfg["max_tokens"]
    url = f"{cfg['base_url']}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": effective_model,
        "messages": messages,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if thinking:
        payload["thinking"] = {"type": thinking}
    if max_tokens:
        payload["max_tokens"] = int(max_tokens)

    last_err = None
    for attempt in range(1, max_retries + 2):
        resp = None
        param_fix = False
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            choice = data["choices"][0]
            message = choice["message"]
            return {
                "content": message.get("content") or "",
                "reasoning": message.get("reasoning_content") or "",
                "usage": data.get("usage") or {},
                "finish_reason": choice.get("finish_reason") or "",
            }
        except requests.HTTPError as e:
            resp = e.response
            status = resp.status_code if resp is not None else "?"
            body = resp.text[:300] if resp is not None else ""
            last_err = f"HTTP {status}: {body}"
            if status in (401, 403, 404):
                break  # 鉴权/模型名错误，重试无意义
            if status == 400:
                if "thinking" in body and "thinking" in payload:
                    # 该模型不支持 thinking 参数（如 DeepSeek/GLM/Kimi 系）：去掉后重试
                    payload.pop("thinking")
                    thinking = None
                    param_fix = True
                    print("  [警告] 该模型不支持 thinking 参数，已去掉该参数重试")
                else:
                    break
            elif status == 429:
                last_err += "（限流，稍后自动重试）"
        except (requests.RequestException, KeyError, ValueError) as e:
            last_err = str(e)
            resp = None
        if attempt <= max_retries:
            wait = 0 if param_fix else retry_delay(attempt, resp)
            print(f"  [警告] 请求失败（第 {attempt} 次，{max_retries + 1} 次内重试）"
                  f"{'，' + str(round(wait, 1)) + 's 后重试' if wait else ''}: {last_err}")
            if wait:
                time.sleep(wait)

    raise RuntimeError(f"调用模型失败: {last_err}")


def chat(messages, temperature=0.3, timeout=180, max_retries=4, thinking=None,
         max_tokens=None, model=None):
    """调用模型，只返回回复文本；需要思考过程/token 用量时用 chat_detail。"""
    return chat_detail(messages, temperature=temperature, timeout=timeout,
                       max_retries=max_retries, thinking=thinking,
                       max_tokens=max_tokens, model=model)["content"]


if __name__ == "__main__":
    # 简单自测：python llm_request.py "你好"
    prompt = sys.argv[1] if len(sys.argv) > 1 else "你好，请用一句话介绍你自己"
    print("模型回复:", chat([{"role": "user", "content": prompt}]))
