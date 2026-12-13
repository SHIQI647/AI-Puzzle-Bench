import json
from collections import Counter, defaultdict
import re
import time
import requests

from llm_request import resolve_endpoint, retry_delay
VALID_STATUS = ("ok", "wrong", "truncated", "overrun", "format", "error", "aborted")


class StopRequested(Exception):
    """调用方要求立即中断（人工强制停止）。"""


class ParamUnsupported(RuntimeError):
    """请求里的关键参数被接口拒绝（严格模式下不再静默降级）。"""

    def __init__(self, param, message):
        super().__init__(message)
        self.param = param


def estimate_tokens(text):
    """粗略估算 token 数（流式过程中接口还没返回 usage 时用，界面上标 ≈）。

    英文/符号约 4 字符 1 token，中文约 1.5 字符 1 token。
    """
    text = text or ""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "㐀" <= ch <= "鿿")
    other = len(text) - cjk
    return max(1, int(round(other / 4.0 + cjk / 1.5)))


def _sleep_with_stop(seconds, should_stop=None):
    """可被人工中断的退避睡眠（100ms 粒度检查停止标记）。"""
    end = time.time() + max(0.0, float(seconds or 0))
    while True:
        if should_stop and should_stop():
            raise StopRequested()
        remain = end - time.time()
        if remain <= 0:
            return
        time.sleep(min(0.1, remain))

# 预算档位用 0 表示「不限 token」：请求里不传 max_tokens，由接口默认值决定；
# 此时不做「超预算」判负，但接口自身仍可能因默认上限返回 finish_reason=length。
UNLIMITED_BUDGET = 0
# ---------------------------------------------------------------- 调用

def _identify_bad_param(body):
    """从 400 响应体里猜出是哪个参数被拒。"""
    for key in ("reasoning_effort", "thinking", "temperature",
                "stream_options", "stream"):
        if key in body:
            return key
    return None


def _parse_response(resp, messages):
    """非流式响应 → 统一结构。"""
    try:
        data = resp.json()
    except ValueError as e:
        raise RuntimeError(f"响应不是合法 JSON：{e}") from e
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("响应缺少 choices")
    choice = choices[0] or {}
    msg = choice.get("message") or {}
    usage = data.get("usage") or {}
    return {
        "content": msg.get("content") or "",
        "reasoning": msg.get("reasoning_content") or msg.get("reasoning") or "",
        "usage": usage,
        "finish_reason": choice.get("finish_reason") or "",
    }


def _estimate_usage(messages, reasoning, content):
    """流式接口没返回 usage 时的兜底估算（结果里会标 estimated）。"""
    prompt = sum(estimate_tokens(m.get("content") or "") for m in messages) + 6 * len(messages)
    comp = estimate_tokens(reasoning) + estimate_tokens(content)
    reas = estimate_tokens(reasoning)
    return {
        "prompt_tokens": prompt, "completion_tokens": comp,
        "total_tokens": prompt + comp,
        "completion_tokens_details": {"reasoning_tokens": reas},
        "estimated": True,
    }


def _consume_stream(resp, messages, on_delta=None, should_stop=None,
                    on_stream_start=None, on_stream_end=None):
    """读取 SSE 流，边读边回调 delta；返回与非流式一致的响应结构。"""
    content, reasoning = [], []
    usage, finish = {}, ""
    if on_stream_start:
        try:
            on_stream_start(resp)
        except Exception:  # noqa: BLE001
            pass
    try:
        # 不交给 requests 猜编码（SSE 常常没有 charset，会被按 Latin-1 解成乱码）
        for raw in resp.iter_lines(decode_unicode=False):
            if should_stop and should_stop():
                raise StopRequested()
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace").strip()
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                data = json.loads(line)
            except ValueError:
                continue  # 心跳/注释/非 JSON 行
            u = data.get("usage")
            if u:
                usage = u
            choices = data.get("choices") or []
            if not choices:
                continue
            ch = choices[0] or {}
            delta = ch.get("delta") or {}
            rc = delta.get("reasoning_content") or delta.get("reasoning") or ""
            c = delta.get("content") or ""
            if rc:
                reasoning.append(rc)
            if c:
                content.append(c)
            fr = ch.get("finish_reason")
            if fr:
                finish = fr
            if on_delta and (rc or c):
                try:
                    on_delta(rc, c)
                except Exception:  # noqa: BLE001 展示失败不能影响取数
                    pass
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass
        if on_stream_end:
            try:
                on_stream_end(resp)
            except Exception:  # noqa: BLE001
                pass

    reasoning_text = "".join(reasoning)
    content_text = "".join(content)
    if not usage:
        usage = _estimate_usage(messages, reasoning_text, content_text)
    if not usage.get("total_tokens"):
        usage["total_tokens"] = ((usage.get("prompt_tokens") or 0)
                                 + (usage.get("completion_tokens") or 0))
    return {
        "content": content_text,
        "reasoning": reasoning_text,
        "usage": usage,
        "finish_reason": finish,
    }


def call_model(cfg, model, messages, *, temperature=0.2, max_tokens=1024,
               timeout=600, thinking=None, reasoning_effort=None,
               thinking_budget=None, max_retries=4, stream=False,
               on_delta=None, should_stop=None, strict=False,
               on_stream_start=None, on_stream_end=None):
    """调用一次 chat/completions。

    max_tokens 传 0 或 None 时不发送该字段，交给接口默认上限（「不限」模式）。

    非严格模式（CLI 旧行为）：可选参数被 400 拒绝时逐项降级并记录。
    严格模式（Web 对比）：关键参数被拒直接抛 ParamUnsupported，不再静默降级——
    否则「关思考」失败的模型会带着默认思考混进排名。

    stream=True 时返回前会边读 SSE 边回调 on_delta(reasoning_delta, content_delta)，
    should_stop() 可在任意 chunk 边界立即中断（抛 StopRequested）。

    返回 dict：content / reasoning / usage / finish_reason / degraded。
    """
    cfg = resolve_endpoint(model, cfg)
    url = f"{cfg['base_url']}/chat/completions"
    headers = {"Authorization": f"Bearer {cfg['api_key']}",
               "Content-Type": "application/json"}

    extras = {}
    if thinking_budget:
        extras["thinking"] = {"type": "enabled", "budget_tokens": int(thinking_budget)}
    elif thinking in ("enabled", "disabled"):
        extras["thinking"] = {"type": thinking}
    if reasoning_effort:
        extras["reasoning_effort"] = reasoning_effort

    degraded = []
    use_stream = bool(stream)
    send_stream_options = use_stream

    while True:
        payload = {
            "model": model,
            "messages": messages,
        }
        # 0/None = 不限 token：不传 max_tokens，由接口默认值决定
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = temperature
        payload.update(extras)
        if use_stream:
            payload["stream"] = True
            if send_stream_options:
                payload["stream_options"] = {"include_usage": True}

        last_err = None
        drop = None

        for attempt in range(max_retries + 1):
            if should_stop and should_stop():
                raise StopRequested()
            try:
                resp = requests.post(url, headers=headers, json=payload,
                                     timeout=timeout, stream=use_stream)
            except requests.RequestException as e:
                if should_stop and should_stop():
                    raise StopRequested() from e
                last_err = f"{type(e).__name__}: {e}"
                if attempt < max_retries:
                    _sleep_with_stop(retry_delay(attempt + 1), should_stop)
                continue

            if resp.status_code == 200:
                try:
                    result = (_consume_stream(
                        resp, messages, on_delta=on_delta,
                        should_stop=should_stop,
                        on_stream_start=on_stream_start,
                        on_stream_end=on_stream_end)
                        if use_stream else _parse_response(resp, messages))
                except StopRequested:
                    raise
                except Exception as e:  # noqa: BLE001
                    # 强制中断会从另一线程 close() 流，底层可能抛 ConnectionError、
                    # AttributeError('NoneType' has no attribute 'read') 等任意异常
                    if should_stop and should_stop():
                        raise StopRequested() from e
                    if isinstance(e, RuntimeError):
                        raise
                    last_err = f"读取响应失败：{type(e).__name__}: {e}"
                    if attempt < max_retries:
                        _sleep_with_stop(retry_delay(attempt + 1), should_stop)
                    continue
                result["degraded"] = list(degraded)
                return result

            body = resp.text[:400].replace("\n", " ")

            if resp.status_code == 400:
                bad = _identify_bad_param(body)

                # 流式相关字段不支持时单独降级，不影响思考参数
                if bad == "stream_options" and send_stream_options:
                    drop = "stream_options"
                    break
                if bad == "stream" and use_stream:
                    drop = "stream"
                    break

                if strict and bad:
                    raise ParamUnsupported(
                        bad,
                        f"HTTP 400（关键参数 {bad} 被拒绝）：{body}")

                if extras:
                    if strict:
                        raise ParamUnsupported(
                            bad or "unknown",
                            f"HTTP 400（关键参数 {bad or '未知'} 被拒绝）：{body}")
                    # 依据报错内容优先摘掉真正被拒的参数
                    if bad == "reasoning_effort" and "reasoning_effort" in extras:
                        drop = "reasoning_effort"
                    elif bad == "thinking" and "thinking" in extras:
                        drop = ("thinking.budget_tokens"
                                if extras["thinking"].get("budget_tokens") else "thinking")
                    elif "reasoning_effort" in extras:
                        drop = "reasoning_effort"
                    elif extras.get("thinking", {}).get("budget_tokens"):
                        drop = "thinking.budget_tokens"
                    elif "thinking" in extras:
                        drop = "thinking"
                    else:
                        raise RuntimeError(f"HTTP 400：{body}")
                    break
                raise RuntimeError(f"HTTP 400：{body}")

            if resp.status_code in (401, 403, 404):
                raise RuntimeError(f"HTTP {resp.status_code}：{body}")

            # 5xx / 429 等：指数退避重试（429 优先遵守 Retry-After）
            hint = "（限流，稍后自动重试）" if resp.status_code == 429 else ""
            last_err = f"HTTP {resp.status_code}：{body}{hint}"
            if attempt < max_retries:
                _sleep_with_stop(retry_delay(attempt + 1, resp), should_stop)

        if drop:
            if drop == "reasoning_effort":
                extras.pop("reasoning_effort", None)
            elif drop == "thinking.budget_tokens":
                extras["thinking"].pop("budget_tokens", None)
            elif drop == "thinking":
                extras.pop("thinking", None)
            elif drop == "stream_options":
                send_stream_options = False
                continue  # 只是拿不到 usage，不算参数降级
            elif drop == "stream":
                use_stream = False
                send_stream_options = False
                degraded.append("stream")
                continue
            degraded.append(drop)
            continue

        raise RuntimeError(f"调用失败：{last_err or '未知错误'}")


# ---------------------------------------------------------------- 深度思考预检

PREFLIGHT_PROMPT = "3 3 8 8 -> 24，只输出一行算式。"
PREFLIGHT_MAX_TOKENS = 64


def probe_thinking_off(cfg, model, *, temperature=0.2, timeout=90,
                       should_stop=None, on_stream_start=None,
                       on_stream_end=None):
    """预检「reasoning_effort=none 能否真正关闭深度思考」。

    返回 {ok, reason, status, reasoning_tokens, detail}：
      ok=True   接口接受且没有返回任何思考内容
      ok=False  参数被拒 / 仍有思考 token / 调用失败，该模型不应参与对比
    """
    messages = [{"role": "user", "content": PREFLIGHT_PROMPT}]
    try:
        resp = call_model(
            cfg, model, messages, temperature=temperature,
            max_tokens=PREFLIGHT_MAX_TOKENS, timeout=timeout,
            reasoning_effort="none", max_retries=2, strict=True,
            should_stop=should_stop, stream=True,
            on_stream_start=on_stream_start, on_stream_end=on_stream_end)
    except StopRequested:
        raise
    except ParamUnsupported as e:
        param_note = (f"（参数 {e.param}）" if e.param and e.param != "unknown" else "")
        return {"ok": False, "status": "unsupported", "reasoning_tokens": 0,
                "reason": f"接口拒绝 reasoning_effort=none{param_note}，"
                          f"无法关闭深度思考",
                "detail": str(e)[:300]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": "error", "reasoning_tokens": 0,
                "reason": f"预检调用失败：{str(e)[:120]}",
                "detail": str(e)[:300]}

    usage = resp.get("usage") or {}
    reasoning_tokens = int((usage.get("completion_tokens_details") or {})
                           .get("reasoning_tokens") or 0)
    reasoning_text = (resp.get("reasoning") or "").strip()
    if reasoning_tokens > 0 or len(reasoning_text) > 8:
        return {"ok": False, "status": "thinking_on",
                "reasoning_tokens": reasoning_tokens,
                "reason": (f"reasoning_effort=none 仍返回思考内容"
                           f"（思考 {reasoning_tokens or '?'} token），"
                           f"无法保证与其他模型同等关闭深度思考"),
                "detail": reasoning_text[:120]}
    return {"ok": True, "status": "ok", "reasoning_tokens": reasoning_tokens,
            "reason": "reasoning_effort=none 已关闭思考",
            "detail": (resp.get("content") or "")[:120]}
