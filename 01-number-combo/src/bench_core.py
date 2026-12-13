# -*- coding: utf-8 -*-
"""
Token 预算快测 —— 核心逻辑（无 UI 依赖）。

职责：
  1. 提供预置题集 / 自定义题集解析
  2. 调用 OpenAI 兼容接口（支持 temperature / thinking / reasoning_effort /
     thinking.budget_tokens；可流式输出思考与正文，供 Web 控制台实时展示）
  3. 单题求解：多轮尝试、严格校验、失败分类（答错/截断/格式/调用失败/中断）
  4. 汇总：按 (token 预算, 模型) 分组，排名不含耗时

对比口径：把深度思考真正关掉时统一发 reasoning_effort=none。
模型若拒绝该参数、或返回了思考 token，就不参与对比（由 web_bench 的预检剔除）。

失败分类是本模块的重点：
  ok        校验通过
  wrong     算式合法但结果/数字使用错误
  truncated finish_reason=length，被 max_tokens 截断（不是能力问题）
  format    空算式 / 含非法字符，抽取不到合法算式
  error     网络、鉴权、超时等调用失败
  aborted   运行被人工强制中断，该组合不算完成
"""

import json
from collections import Counter, defaultdict
import re
import time
from fractions import Fraction
from pathlib import Path

import requests

from ai_play import SYSTEM_PROMPT, build_prompt
from grading import grade_response
from llm_request import resolve_endpoint, retry_delay
from number_game import has_solution
from question_bank import question_key

BASE_DIR = Path(__file__).resolve().parent.parent
QUESTIONS_FILE = BASE_DIR / "data" / "probe_questions.json"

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


# ---------------------------------------------------------------- 题集

def load_presets():
    """读取预置题集。返回 {key: {label, note, questions}}。"""
    data = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))
    return data


def parse_custom_questions(text):
    """解析自定义题目。

    支持两种格式：
      1) JSON 数组：[{"numbers":[3,8,8,3], "target":"24"}, ...]
      2) 每行一道：13 1 1 16 2 -> 24   /   3 8 8 3 = 24
    """
    text = (text or "").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("自定义 JSON 必须是题目数组")
        out = []
        for i, q in enumerate(data, 1):
            if "numbers" not in q or "target" not in q:
                raise ValueError(f"第 {i} 题缺少 numbers 或 target")
            nums = [int(x) for x in q["numbers"]]
            out.append({"numbers": nums, "target": str(q["target"]),
                        "note": str(q.get("note", "自定义"))})
        return out

    out = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([\d\s,]+?)\s*(?:->|=>|=|目标[:：]?)\s*([\d/\-]+)\s*$", line)
        if not m:
            raise ValueError(f"第 {lineno} 行格式不对：{raw!r}（示例：13 1 1 16 2 -> 24）")
        numbers = [int(x) for x in re.split(r"[\s,]+", m.group(1).strip()) if x]
        out.append({"numbers": numbers, "target": m.group(2), "note": "自定义"})
    return out


def prepare_questions(preset_key, custom_text, presets=None):
    """合并同一组数字和目标的重复题，逐题验证有解。"""
    presets = presets or load_presets()
    if preset_key == "custom":
        questions = parse_custom_questions(custom_text)
    else:
        if preset_key not in presets:
            raise ValueError(f"未知题集：{preset_key}")
        questions = presets[preset_key]["questions"]
    if not questions:
        raise ValueError("题集为空")
    unique = {}
    for i, q in enumerate(questions, 1):
        try:
            key = question_key(q)
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"第 {i} 题目标值无效") from exc
        if key in unique:
            continue
        unique[key] = q
        if not has_solution(q["numbers"], Fraction(str(q["target"]))):
            raise ValueError(f"第 {i} 题（{' '.join(map(str, q['numbers']))} → "
                             f"{q['target']}）本地求解器判定无解，请换一道")
    return list(unique.values())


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


# ---------------------------------------------------------------- 单题

def _emit_call(callback, record):
    """调用日志回调：日志失败不能影响测试主流程。"""
    if not callback:
        return
    try:
        callback(record)
    except Exception:  # noqa: BLE001
        pass


def solve_one(cfg, model, budget, q_index, question, opts):
    """跑一个 (模型, 预算档, 题目) 组合，永远返回 dict，不抛异常。

    opts 中与实时/中断相关的键：
      stream            True 时用 SSE 流式请求（能看到思考过程，也能立即中断）
      on_live           流式进度回调（Web 控制台用于实时展示思考与 token 估算）
      should_stop()     返回 True 时立即抛 StopRequested，进行中的请求会被断开
      on_stream_start/on_stream_end  拿到/释放底层 response，供强制中断关闭连接
      strict            True 时关键参数被 400 拒绝直接抛 ParamUnsupported
      force_off         True 时要求响应里不能有任何思考 token（否则整条记录排除）
    """
    numbers = list(question["numbers"])
    target = str(question["target"])
    max_attempts = int(opts.get("attempts", 1))
    raw_temp = opts.get("temperature", 0.2)
    temperature = None if raw_temp is None else float(raw_temp)
    thinking = opts.get("thinking")
    effort = opts.get("effort")
    thinking_budget = opts.get("thinking_budget")
    timeout = int(opts.get("timeout", 600))
    on_call = opts.get("on_call")
    stream = bool(opts.get("stream"))
    on_live = opts.get("on_live")
    should_stop = opts.get("should_stop")
    strict = bool(opts.get("strict"))
    force_off = bool(opts.get("force_off"))
    on_stream_start = opts.get("on_stream_start")
    on_stream_end = opts.get("on_stream_end")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_prompt(numbers, target, budget)},
    ]

    t0 = time.time()
    prompt_tokens = completion_tokens = reasoning_tokens = total_tokens = 0
    requests_made = 0
    degraded = set()
    last_finish = ""
    last_expr = ""
    last_info = ""
    last_reply = ""
    error = None
    status = "wrong"
    param_unsupported = None
    usage_estimated = False
    grade = {}

    # ---- 流式实时状态（只用于界面展示，不参与判定）----
    live_reasoning, live_content = [], []
    live = {"attempt": 0, "started": 0.0, "last_emit": 0.0}

    def emit_live(phase=None, force=False):
        if not on_live:
            return
        now = time.time()
        if not force and now - live["last_emit"] < 0.25:
            return
        live["last_emit"] = now
        reasoning_text = "".join(live_reasoning)
        content_text = "".join(live_content)
        if phase is None:
            phase = ("answering" if content_text else
                     "thinking" if reasoning_text else "waiting")
        try:
            on_live({
                "q_index": q_index, "model": model, "budget": int(budget),
                "numbers": numbers, "target": target,
                "attempt": live["attempt"], "phase": phase,
                "reasoning_chars": len(reasoning_text),
                "content_chars": len(content_text),
                "reasoning": reasoning_text[-1600:],
                "content": content_text[-800:],
                "est_output_tokens": (estimate_tokens(reasoning_text)
                                      + estimate_tokens(content_text)),
                "elapsed": round(now - live["started"], 1),
                "updated": now,
            })
        except Exception:  # noqa: BLE001
            pass

    def on_delta(reasoning_delta, content_delta):
        if reasoning_delta:
            live_reasoning.append(reasoning_delta)
        if content_delta:
            live_content.append(content_delta)
        emit_live()

    for attempt in range(1, max_attempts + 1):
        if should_stop and should_stop():
            status, error = "aborted", "已手动中断"
            break

        messages_snapshot = [dict(m) for m in messages]
        call_started = time.time()
        live_reasoning.clear()
        live_content.clear()
        live["attempt"] = attempt
        live["started"] = call_started
        live["last_emit"] = 0.0
        emit_live("waiting", force=True)

        request_info = {
            "temperature": temperature,
            "max_tokens": int(budget) if budget else None,
            "thinking": thinking, "reasoning_effort": effort,
            "thinking_budget": thinking_budget, "timeout": timeout,
            "stream": stream,
        }

        try:
            resp = call_model(
                cfg, model, messages,
                temperature=temperature, max_tokens=budget, timeout=timeout,
                thinking=thinking, reasoning_effort=effort,
                thinking_budget=thinking_budget,
                stream=stream, on_delta=on_delta if stream else None,
                should_stop=should_stop, strict=strict,
                on_stream_start=on_stream_start, on_stream_end=on_stream_end,
            )
        except StopRequested:
            _emit_call(on_call, {
                "type": "call", "attempt": attempt, "model": model,
                "budget": int(budget), "unlimited": not bool(budget),
                "q_index": q_index, "numbers": numbers, "target": target,
                "request": request_info, "messages": messages_snapshot,
                "response": {
                    "content": "".join(live_content),
                    "reasoning": "".join(live_reasoning),
                    "usage": {}, "finish_reason": "", "degraded": [],
                    "aborted": True,
                },
                "parsed_expr": None, "check": None,
                "elapsed": round(time.time() - call_started, 2),
                "error": "已手动中断",
            })
            status, error = "aborted", "已手动中断"
            break
        except ParamUnsupported as e:
            _emit_call(on_call, {
                "type": "call", "attempt": attempt, "model": model,
                "budget": int(budget), "unlimited": not bool(budget),
                "q_index": q_index, "numbers": numbers, "target": target,
                "request": request_info, "messages": messages_snapshot,
                "response": None, "parsed_expr": None, "check": None,
                "elapsed": round(time.time() - call_started, 2),
                "error": str(e),
            })
            status, error = "error", str(e)
            param_unsupported = e.param or "unknown"
            break
        except Exception as e:  # noqa: BLE001 调用失败不中断整批
            _emit_call(on_call, {
                "type": "call", "attempt": attempt, "model": model,
                "budget": int(budget), "unlimited": not bool(budget),
                "q_index": q_index, "numbers": numbers, "target": target,
                "request": request_info, "messages": messages_snapshot,
                "response": None, "parsed_expr": None, "check": None,
                "elapsed": round(time.time() - call_started, 2),
                "error": str(e),
            })
            status, error = "error", str(e)
            break

        requests_made += 1
        usage = resp.get("usage") or {}
        prompt_tokens += usage.get("prompt_tokens") or 0
        completion_tokens += usage.get("completion_tokens") or 0
        attempt_reasoning = ((usage.get("completion_tokens_details") or {})
                             .get("reasoning_tokens") or 0)
        reasoning_tokens += attempt_reasoning
        total_tokens += usage.get("total_tokens") or 0
        if usage.get("estimated"):
            usage_estimated = True
        grade = grade_response(resp, numbers, target, budget)
        last_finish = resp.get("finish_reason") or ""
        degraded.update(resp.get("degraded") or [])

        content = resp.get("content") or ""
        last_reply = content[:160]
        expr = last_expr = grade["expr"]
        last_info = info = grade["info"]

        emit_live("done", force=True)

        _emit_call(on_call, {
            "type": "call", "attempt": attempt, "model": model,
            "budget": int(budget), "unlimited": not bool(budget),
            "q_index": q_index, "numbers": numbers, "target": target,
            "request": request_info,
            "messages": messages_snapshot,
            "response": {
                "content": content,
                "reasoning": resp.get("reasoning") or "",
                "usage": usage,
                "finish_reason": last_finish,
                "degraded": resp.get("degraded") or [],
            },
            "parsed_expr": expr,
            "check": grade,
            "elapsed": round(time.time() - call_started, 2),
            "error": None,
        })

        # 关思考档的硬校验：接口说「关掉了」但实际仍吐思考 token → 该模型不参与对比
        if force_off and attempt_reasoning > 0:
            status = "error"
            param_unsupported = "reasoning_effort"
            error = (f"reasoning_effort=none 仍返回思考 token"
                     f"（{attempt_reasoning}），无法与其他模型同等关闭深度思考")
            break

        status = grade["status"]
        if status not in ("wrong", "format"):
            break

        # 把错误反馈给模型，再试一次（与 ai_play 的机制一致）
        messages.append({"role": "assistant", "content": expr or content})
        if expr == "无解":
            feedback = ("本题实际有解，请再认真尝试构造一个算式；"
                        "如果确实无解仍然只回复「无解」。")
        else:
            feedback = f"这个算式不对: {info}。请换一个不同的算式。"
        messages.append({"role": "user",
                         "content": feedback +
                                    "记住：有解时整个回复只输出一行算式本身，"
                                    "无解时只输出「无解」，不要输出等号、结果或解释。"})

    if status in ("error", "aborted"):
        grade = {}
    answer_output = grade.get("answer_completion_tokens", 0)
    budget_exceeded = grade.get("budget_exceeded", False)
    if total_tokens == 0:
        total_tokens = prompt_tokens + completion_tokens

    return {
        "q_index": q_index,
        "numbers": numbers,
        "target": target,
        "note": question.get("note", ""),
        "model": model,
        "budget": int(budget),
        "unlimited": not bool(budget),
        "ok": status == "ok",
        "status": status,
        "expr": last_expr,
        **{k: grade.get(k) for k in ("math_ok", "format_ok", "budget_ok", "truncated")},
        "attempts": requests_made,
        "requests": requests_made,
        "tokens": total_tokens,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "answer_completion_tokens": answer_output,
        "budget_exceeded": budget_exceeded,
        "overrun_tokens": max(0, answer_output - int(budget)) if budget_exceeded else 0,
        "finish_reason": last_finish,
        "error": error,
        "detail": last_info,
        "reply_preview": last_reply if status in ("format", "wrong") else "",
        "degraded": sorted(degraded),
        "usage_estimated": usage_estimated,
        "param_unsupported": param_unsupported,
        "seconds": round(time.time() - t0, 1),
        "solvable": True,
    }


# ---------------------------------------------------------------- 汇总

def summarize(results, blocked=()):
    """逐预算只比较共同作答题，保留全量消耗和未上榜原因。"""
    groups = defaultdict(lambda: defaultdict(list))
    excluded = set(blocked)
    for r in results:
        groups[int(r.get("budget", 0))][r["model"]].append(r)
        if r.get("param_unsupported"):
            excluded.add(r["model"])

    output = []
    for budget, models in sorted(groups.items()):
        # 旧报告可能含重复任务。主榜只采纳同一题号的首个有效回答。
        answers = {}
        unranked = []
        stats = {}
        for model, records in models.items():
            done = {}
            states = Counter(r["status"] for r in records)
            for i, r in enumerate(records, 1):
                if r["status"] not in ("error", "aborted"):
                    done.setdefault(r.get("q_index") or i, r)
            stats[model] = dict(model=model, completed=len(done),
                                all_solved=sum(r["status"] == "ok" for r in done.values()),
                                all_tokens=sum(r.get("tokens", 0) for r in records),
                                errors=states["error"], aborted=states["aborted"])
            if model in excluded or not done:
                reason = "参数不兼容" if model in excluded else "没有有效作答"
                unranked.append(dict(stats[model], reason=reason))
            else:
                answers[model] = done
        common = sorted(set.intersection(*(set(d) for d in answers.values()))) if answers else []
        rows = []
        for model, done in answers.items():
            if not common:
                unranked.append(dict(stats[model], reason="暂无共同题目"))
                continue
            items = [done[i] for i in common]
            n = len(items)
            counts = Counter(r["status"] for r in items)
            sums = {k: sum(r.get(k, 0) for r in items) for k in
                    ("tokens", "completion_tokens", "reasoning_tokens", "prompt_tokens",
                     "attempts", "requests", "seconds")}
            solved, comp = counts["ok"], sums["completion_tokens"]
            rows.append(dict(stats[model], **sums, budget=budget, unlimited=budget == 0,
                             total=n, solved=solved, rate=solved / n, attempt_samples=n,
                             avg_attempts=sums["attempts"] / n, avg_tokens=sums["tokens"] / n,
                             avg_seconds=sums["seconds"] / n,
                             efficiency=1000 * solved / comp if comp else 0,
                             avg_output_per_solve=comp / solved if solved else 0,
                             **{s: counts[s] for s in ("wrong", "truncated", "format", "overrun")}))
        rows.sort(key=lambda x: (-x["rate"], x["avg_attempts"], x["tokens"], x["model"]))
        for i, row in enumerate(rows):
            row["rank"] = (rows[i-1]["rank"] if i and rows[i-1]["solved"] == row["solved"]
                           else i + 1)
        output.append(dict(budget=budget, unlimited=budget == 0, rows=rows,
                           common_questions=common, unranked=unranked))
    return output


def totals(results):
    """全局计数，供 UI 顶栏显示。"""
    return {
        "requests": sum(r.get("requests", 0) for r in results),
        "tokens": sum(r.get("tokens", 0) for r in results),
        "solved": sum(1 for r in results if r.get("ok")),
        # 中断组合不算完成，不进入「正确 / 完成」的分母
        "total": sum(1 for r in results if r.get("status") != "aborted"),
        "truncated": sum(1 for r in results if r.get("status") == "truncated"),
        "overrun": sum(1 for r in results if r.get("status") == "overrun"),
        "format": sum(1 for r in results if r.get("status") == "format"),
        "errors": sum(1 for r in results if r.get("status") == "error"),
        "aborted": sum(1 for r in results if r.get("status") == "aborted"),
    }
