# -*- coding: utf-8 -*-
"""
批量测试：把题库中的所有题目发给一个或多个大模型，统计战绩。

支持两种执行方式：
  - 非并行（顺序）：一道一道来，结果稳定、日志直观
  - 并行：线程池同时测多个 (模型, 题目) 组合，速度快

结果为 list[dict]，字段：
  model       模型 ID
  q_index     题号（从 1 开始）
  numbers     数字列表
  target      目标值（字符串）
  solvable    本地求解器判定是否有解
  ok          是否答对
  expr        答对时的算式
  attempts    尝试次数
  error       调用失败原因（网络/鉴权等），成功时为 None
  seconds     该组合耗时（秒）
  tokens      该组合累计消耗 total_tokens
  prompt_tokens      该组合累计输入 token
  completion_tokens  该组合累计输出 token
"""

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from fractions import Fraction
from pathlib import Path

from call_log import CallLogger
from number_game import has_solution
from ai_play import play_round
from llm_request import unique_models
from llm_request import get_config, has_usable_key, resolve_endpoint


def run_one(question, model, max_attempts=3, thinking=None, max_tokens=None,
            timeout=180, max_retries=2, on_call=None, q_index=None):
    """跑单个 (题目, 模型) 组合，返回结果 dict（不抛异常，失败记入 error）。
    timeout/max_retries 透传给底层 HTTP 请求（慢模型解难题时调大 timeout）。
    on_call(record): 每次模型调用后回调，用于追加调用日志。"""
    numbers, target = question["numbers"], question["target"]
    solvable = has_solution(numbers, Fraction(target))
    t0 = time.time()
    tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    grade = {}
    limit = max_tokens

    def on_meta(_attempt, resp):
        nonlocal tokens, prompt_tokens, completion_tokens, grade, limit
        usage = resp.get("usage") or {}
        tokens += usage.get("total_tokens") or ((usage.get("prompt_tokens") or 0)
                                                + (usage.get("completion_tokens") or 0))
        prompt_tokens += usage.get("prompt_tokens", 0) or 0
        completion_tokens += usage.get("completion_tokens", 0) or 0
        grade = resp["check"]
        limit = resp["effective_budget"]
        if on_call:
            on_call({
                "check": grade, "parsed_expr": grade["expr"],
                "type": "call", "model": model, "q_index": q_index,
                "numbers": numbers, "target": target, "attempt": _attempt,
                "request": {
                    "temperature": 0.4,          # play_round 固定温度
                    "max_tokens": int(limit) if limit else None,
                    "thinking": thinking, "timeout": timeout,
                    "max_retries": max_retries,
                },
                "response": {
                    "content": resp.get("content") or "",
                    "reasoning": resp.get("reasoning") or "",
                    "usage": usage,
                    "finish_reason": resp.get("finish_reason") or "",
                },
                "error": None,
            })

    try:
        ok, expr, attempts = play_round(
            numbers, target, max_attempts=max_attempts,
            say=lambda *a, **k: None,  # 批量测试不打印逐次过程
            thinking=thinking, max_tokens=max_tokens, model=model,
            on_meta=on_meta, timeout=timeout, max_retries=max_retries)
        error = None
    except Exception as e:  # 网络/鉴权等调用失败不影响其它组合
        ok, expr, attempts, error = False, None, 0, str(e)
        if on_call:
            on_call({
                "type": "call", "model": model, "q_index": q_index,
                "numbers": numbers, "target": target, "attempt": None,
                "request": {
                    "temperature": 0.4,
                    "max_tokens": int(limit) if limit else None,
                    "thinking": thinking, "timeout": timeout,
                    "max_retries": max_retries,
                },
                "response": None, "error": str(e),
            })

    if error:
        grade = {}
    return {
        "model": model, "numbers": numbers, "target": target, "solvable": solvable,
        "ok": ok, "expr": expr, "attempts": attempts, "error": error,
        "seconds": round(time.time() - t0, 1), "tokens": tokens,
        "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
        "budget": int(limit or 0), "status": grade.get("status", "error"),
        "answer_completion_tokens": grade.get("answer_completion_tokens", 0),
        "budget_exceeded": grade.get("budget_exceeded", False),
        "overrun_tokens": grade.get("overrun_tokens", 0),
        "detail": grade.get("info", ""),
        **{k: grade.get(k) for k in ("math_ok", "format_ok", "budget_ok", "truncated")},
    }


def run_batch(questions, models, parallel=True, max_workers=4, max_attempts=3,
              thinking=None, max_tokens=None, progress=None, on_call=None):
    """跑完整题库 × 全部模型。
    progress(done, total, result): 每完成一个组合回调一次（可能来自工作线程）。
    on_call(record): 每次模型调用后回调，用于追加调用日志。
    返回按 (模型, 题号) 排序的结果列表。"""
    models = unique_models(models)
    cfg = get_config(require_key=False)
    missing = [m for m in models
               if not has_usable_key(resolve_endpoint(m, cfg).get("api_key"))]
    if missing:
        raise ValueError("以下模型没有可用 API Key：" + ", ".join(missing)
                         + "；请配置全局 Key，或在 Web「接入设置」里单独配置")

    own_log = None
    if on_call is None:
        # 没有外部日志回调时，run_batch 自己落一份调用日志（GUI / 脚本都适用）
        log_dir = Path(__file__).resolve().parent.parent / "outputs" / "logs"
        stamp = time.strftime("%Y%m%d_%H%M%S")
        own_log = CallLogger(log_dir / f"calls_{stamp}.jsonl")
        on_call = own_log.write

    try:
        tasks = [(m, i, q) for m in models for i, q in enumerate(questions, 1)]
        total = len(tasks)
        done = 0
        results = []

        if parallel and len(tasks) > 1:
            workers = min(max_workers, len(tasks))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(run_one, q, m, max_attempts, thinking, max_tokens,
                                       on_call=on_call, q_index=i): (m, i)
                           for m, i, q in tasks}
                for fut in as_completed(futures):
                    r = fut.result()  # run_one 不抛异常
                    r["q_index"] = futures[fut][1]
                    done += 1
                    results.append(r)
                    if progress:
                        progress(done, total, r)
        else:
            for m, i, q in tasks:
                r = run_one(q, m, max_attempts, thinking, max_tokens,
                            on_call=on_call, q_index=i)
                r["q_index"] = i
                done += 1
                results.append(r)
                if progress:
                    progress(done, total, r)

        # 按 (题号, 模型) 排序，报告里同一题的结果排在一起
        order = {m: k for k, m in enumerate(models)}
        results.sort(key=lambda r: (r["q_index"], order.get(r["model"], 0)))
        return results
    finally:
        if own_log:
            own_log.close()


def summarize(results):
    """同一批次只有一个预算，按 Web 的共同题规则统计，兼容旧明细。"""
    from bench_core import summarize as common_summary
    from collections import Counter
    series = []
    sequence = Counter()
    for r in results:
        m = r["model"]
        sequence[m] += 1
        status = r.get("status") or ("error" if r.get("error") else
                                     "ok" if r["ok"] else "wrong")
        series.append(dict(r, budget=0, q_index=r.get("q_index") or sequence[m], status=status))
    if not series:
        return []
    block = common_summary(series)[0]
    rows = block["rows"]
    for entry in block["unranked"]:
        rows.append(dict(entry, rank=None, total=0, solved=0, rate=0, avg_attempts=0,
                         avg_seconds=0, avg_tokens=0, tokens=0, prompt_tokens=0,
                         completion_tokens=0))
    return rows
