# -*- coding: utf-8 -*-
"""
Token 预算快测 · Web 控制台

启动：
  uv run python web_bench.py
  uv run python web_bench.py --port 8766 --no-open

访问：http://127.0.0.1:8766

设计：
  - 后端只用 Python 标准库（http.server + threading），不引入新依赖
  - 单进程单批次运行；前端每 600ms 轮询 /api/status 增量拉取事件
  - 按轮调度：一轮 = 一道题，轮内所有模型/预算档并发跑完，再进入下一题
  - 每个结果立即追加写入 outputs/web_reports/*.jsonl，进程被杀也不丢已完成数据
"""

import argparse
import json
import os
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ai_play import (ERROR_EXAMPLES, EXAMPLES, RULES_SUMMARY,
                     SYSTEM_PROMPT)
from bench_core import (PREFLIGHT_PROMPT, UNLIMITED_BUDGET, StopRequested,
                        load_presets, prepare_questions, probe_thinking_off,
                        solve_one, summarize, totals)
from call_log import CallLogger
from llm_request import unique_models
from llm_request import (describe_model_endpoint, get_config, has_usable_key,
                         load_env, model_caps, resolve_endpoint,
                         set_model_endpoint, temperature_capability)

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"
REPORT_DIR = BASE_DIR / "outputs" / "web_reports"

RUN_LOCK = threading.Lock()
CURRENT = {"run": None}


class ActiveCalls:
    """正在进行的流式 HTTP 响应集合；强制中断时逐个关闭连接。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._items = {}

    def add(self, resp):
        with self._lock:
            self._items[id(resp)] = resp

    def remove(self, resp):
        with self._lock:
            self._items.pop(id(resp), None)

    def close_all(self):
        with self._lock:
            items = list(self._items.values())
            self._items.clear()
        for r in items:
            try:
                r.close()
            except Exception:  # noqa: BLE001
                pass
        return len(items)

    def count(self):
        with self._lock:
            return len(self._items)


# ---------------------------------------------------------------- 配置

def models_from_env():
    load_env()
    raw = os.environ.get("LLM_MODELS", "").strip()
    if raw:
        return unique_models(raw.split(","))
    one = os.environ.get("LLM_MODEL", "").strip()
    return [one] if one else []


def public_config():
    presets = load_presets()
    models = models_from_env()
    return {
        "models": models,
        "system_prompt": SYSTEM_PROMPT,
        "rules_summary": RULES_SUMMARY,
        "examples": EXAMPLES,
        "error_examples": ERROR_EXAMPLES,
        "temperature_caps": {m: temperature_capability(m) for m in models},
        "presets": [
            {"key": k, "label": v.get("label", k), "note": v.get("note", ""),
             "count": len(v.get("questions", []))}
            for k, v in presets.items()
        ],
        "defaults": {
            "preset": "warmup4",
            "presets_version": 2,
            "budgets": "1024",
            "temperature": 0.2,
            "thinking": "default",
            "effort": "default",
            "thinking_budget": "",
            "attempts": 1,
            "timeout": 600,
            "workers": 4,
        },
        "limits": {
            # 0 是特殊档位：不限 token（请求不传 max_tokens）
            "budgets": [0, 16384],
            "unlimited_budget": UNLIMITED_BUDGET,
            "attempts": [1, 5],
            "workers": [1, 20],
            "timeout": [10, 1800],
            "max_tasks": 1200,
        },
    }


def _as_int(value, name, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是整数")
    if not lo <= n <= hi:
        raise ValueError(f"{name} 必须在 {lo}~{hi} 之间")
    return n


_UNLIMITED_ALIASES = {"0", "不限", "无限", "unlimited", "none", "∞", "inf", "infinity"}


def _parse_budget(p):
    s = str(p).strip().lower()
    if s in _UNLIMITED_ALIASES:
        return UNLIMITED_BUDGET
    return _as_int(p, "max_tokens", 64, 16384)


def _parse_budgets(raw):
    if isinstance(raw, list):
        parts = raw
    else:
        parts = [p for p in str(raw or "").replace("，", ",").split(",") if p.strip()]
    if not parts:
        raise ValueError("至少填一个 max_tokens 预算（填 0 或「不限」表示不限 token）")
    budgets = sorted({_parse_budget(p) for p in parts})
    if len(budgets) > 4:
        raise ValueError("最多 4 个预算档位")
    return budgets


def normalize_config(payload):
    models = payload.get("models") or []
    if not isinstance(models, list):
        raise ValueError("models 必须是数组")
    models = unique_models(models)
    if not models:
        raise ValueError("至少选择一个模型")
    if len(models) > 20:
        raise ValueError("最多选择 20 个模型")

    preset = str(payload.get("preset") or "quick8")
    questions = prepare_questions(preset, payload.get("custom") or "")

    budgets = _parse_budgets(payload.get("budgets", "1024"))
    temperature = float(payload.get("temperature", 0.2))
    if not 0 <= temperature <= 2:
        raise ValueError("temperature 必须在 0~2 之间")

    thinking = str(payload.get("thinking") or "default")
    if thinking not in ("default", "enabled", "disabled"):
        raise ValueError("thinking 取值非法")
    effort = str(payload.get("effort") or "default")
    if effort not in ("default", "low", "medium", "high"):
        raise ValueError("effort 取值非法")

    raw_tb = payload.get("thinking_budget")
    thinking_budget = None
    if raw_tb not in (None, "", "0", 0):
        thinking_budget = _as_int(raw_tb, "思考预算", 64, 8192)
        if thinking == "disabled":
            raise ValueError("思考预算与「关闭深度思考」冲突")

    # 对比口径：深度思考=关 时统一发 reasoning_effort=none。
    # 模型若拒绝该参数、或关掉后仍在输出思考，开跑前预检会把它剔除。
    force_off = thinking == "disabled"
    if force_off:
        thinking = None
        effort = "none"
    else:
        thinking = None if thinking == "default" else thinking
        effort = None if effort == "default" else effort

    # 能力闸门：不能按本次设置调温 / 调思考参数的模型不参与对比
    # （否则等于拿默认采样、默认思考去比别人的指定设置）。
    kept, excluded = [], []
    for m in models:
        reason = None
        cap = temperature_capability(m)
        locked = cap["locked_to"]
        if not cap["adjustable"] and not (
                locked is not None and abs(locked - temperature) < 1e-9):
            reason = (f"温度锁定为 {locked}" if locked is not None
                      else "不支持 temperature 参数")
        else:
            caps = model_caps(m)
            if force_off and caps.get("reasoning_effort") is False:
                reason = "接口不支持 reasoning_effort，无法关闭深度思考"
            elif thinking == "enabled" and caps.get("thinking_on") is False:
                reason = "接口不支持开启深度思考（thinking.type=enabled）"
            elif thinking == "enabled" and thinking_budget \
                    and caps.get("thinking_budget") is False:
                reason = "接口不支持思考预算（thinking.budget_tokens）"
            elif not force_off and effort and caps.get("reasoning_effort") is False:
                reason = f"接口不支持 reasoning_effort={effort}"
        if reason:
            excluded.append({"model": m, "reason": reason})
        else:
            kept.append(m)
    if not kept:
        detail = "；".join(f"{e['model']}：{e['reason']}" for e in excluded)
        raise ValueError(
            f"所选模型都无法使用本次的温度 {temperature} / 思考设置"
            f"（{detail}），请调整参数或换模型")
    models = kept

    attempts = _as_int(payload.get("attempts", 1), "尝试次数", 1, 5)
    timeout = _as_int(payload.get("timeout", 600), "超时", 10, 1800)
    workers = _as_int(payload.get("workers", 4), "并发线程", 1, 20)

    tasks = len(models) * len(budgets) * len(questions)
    if tasks > 1200:
        raise ValueError(f"请求组合过多（{tasks} 个），请减少模型/预算档位/题目")

    return {
        "models": models,
        "excluded_models": excluded,
        "preset": preset,
        "questions": questions,
        "budgets": budgets,
        "temperature": temperature,
        "thinking": thinking,
        "effort": effort,
        "force_off": force_off,
        "thinking_budget": thinking_budget,
        "attempts": attempts,
        "timeout": timeout,
        "workers": workers,
        "tasks": tasks,
    }


# ---------------------------------------------------------------- 运行

def _log(run, msg, level="info"):
    run["events"].append({"type": "log", "level": level,
                          "msg": msg, "ts": time.time()})


def _block_model(run, model, reason):
    """运行中发现关键参数不支持：把该模型从剩余对比里剔除。

    调用方必须持有 run["lock"]。已被剔除的模型返回 False。
    """
    if model in run["blocked"]:
        return False
    run["blocked"][model] = reason
    run["events"].append({"type": "excluded", "model": model,
                          "reason": reason, "stage": "runtime",
                          "ts": time.time()})
    return True


def _run_task(run, cfg, opts, task):
    budget, model, q_index, question = task
    if run["stop"].is_set():
        return
    with run["lock"]:
        if model in run["blocked"]:
            run["done"] += 1  # 已剔除模型的剩余组合直接跳过，进度照常前进
            return

    key = f"{q_index}|{model}|{int(budget)}"
    try:
        result = solve_one(cfg, model, budget, q_index, question, opts)
    except Exception as e:  # noqa: BLE001 兜底：单个组合失败不影响整批
        result = {
            "q_index": q_index, "numbers": question["numbers"],
            "target": str(question["target"]), "note": question.get("note", ""),
            "model": model, "budget": budget,
            "unlimited": not bool(budget), "ok": False, "status": "error",
            "expr": "", "attempts": 0, "requests": 0, "tokens": 0,
            "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
            "finish_reason": "", "error": str(e), "detail": "", "degraded": [],
            "seconds": 0, "solvable": True,
        }

    with run["lock"]:
        run["live"].pop(key, None)
        run["results"].append(result)
        run["done"] += 1
        run["events"].append({"type": "result", "result": result,
                             "ts": time.time()})

        # 参数降级只提醒一次（每个模型一组）
        if result.get("degraded"):
            dkey = (model, tuple(result["degraded"]))
            if dkey not in run["degraded_seen"]:
                run["degraded_seen"].add(dkey)
                _log(run,
                     f"{model} 不支持参数 {', '.join(result['degraded'])}，"
                     f"已自动降级（结果仍有效，但该维度可能有偏差）",
                     "warn")

        # 严格模式下关键参数被拒：该模型后续组合不再尝试
        if result.get("param_unsupported"):
            _block_model(run, model,
                         (result.get("error") or
                          f"不支持参数 {result['param_unsupported']}")[:160])

        line = json.dumps(result, ensure_ascii=False)
        run["jsonl"].write(line + "\n")
        run["jsonl"].flush()


def _preflight_thinking_off(run, cfg):
    """开跑前预检：逐模型确认 reasoning_effort=none 能否真正关闭深度思考。"""
    c = run["config"]
    models = list(c["models"])
    if not models:
        return
    timeout = max(20, min(120, int(c.get("timeout", 600))))
    with run["lock"]:
        _log(run, f"深度思考=关：预检 {len(models)} 个模型的 reasoning_effort=none"
                  f"（探测题：{PREFLIGHT_PROMPT}）")
        run["events"].append({"type": "preflight_start", "models": models,
                              "ts": time.time()})

    def one(model):
        if run["stop"].is_set():
            return model, {"ok": False, "status": "aborted",
                           "reasoning_tokens": 0, "reason": "预检被手动中断"}
        try:
            return model, probe_thinking_off(
                cfg, model, temperature=c["temperature"], timeout=timeout,
                should_stop=run["stop"].is_set,
                on_stream_start=run["active"].add,
                on_stream_end=run["active"].remove)
        except StopRequested:
            return model, {"ok": False, "status": "aborted",
                           "reasoning_tokens": 0, "reason": "预检被手动中断"}
        except Exception as e:  # noqa: BLE001
            return model, {"ok": False, "status": "error", "reasoning_tokens": 0,
                           "reason": f"预检异常：{e}"}

    results = {}
    with ThreadPoolExecutor(max_workers=max(1, min(6, len(models)))) as pool:
        futures = [pool.submit(one, m) for m in models]
        for f in as_completed(futures):
            model, res = f.result()
            results[model] = res
            with run["lock"]:
                run["calls_log"].write({
                    "run_id": run["id"], "type": "preflight", "model": model,
                    "request": {"reasoning_effort": "none",
                                "temperature": c["temperature"],
                                "max_tokens": 64, "prompt": PREFLIGHT_PROMPT},
                    "response": res,
                })
                if res.get("ok"):
                    _log(run, f"预检通过：{model}（reasoning_effort=none 已关闭思考）")
                    run["events"].append({"type": "preflight", "model": model,
                                          "ok": True, "reason": res.get("reason"),
                                          "ts": time.time()})
                else:
                    run["events"].append({
                        "type": "excluded", "model": model,
                        "reason": res.get("reason") or "预检未通过",
                        "stage": "preflight", "ts": time.time()})

    # 用户手动中断导致没跑完的预检不算「能力不合格」，不写进剔除名单
    excluded = [(m, results.get(m, {}).get("reason") or "预检未通过")
                for m in models
                if not results.get(m, {}).get("ok")
                and not (run["stop"].is_set()
                         and results.get(m, {}).get("status") == "aborted")]
    with run["lock"]:
        if excluded:
            drop = {m for m, _ in excluded}
            c["models"] = [m for m in c["models"] if m not in drop]
            c["excluded_models"] = list(c.get("excluded_models") or []) + [
                {"model": m, "reason": r} for m, r in excluded]
        run["total"] = len(c["models"]) * len(c["budgets"]) * len(c["questions"])
        if excluded:
            _log(run, f"预检剔除 {len(excluded)} 个模型，"
                      f"剩余 {len(c['models'])} 个参与对比")
            run["events"].append({
                "type": "preflight_done", "excluded": [
                    {"model": m, "reason": r} for m, r in excluded],
                "kept": list(c["models"]), "ts": time.time()})
        elif len(c["models"]) != len(models):
            run["events"].append({"type": "preflight_done", "excluded": [],
                                  "kept": list(c["models"]), "ts": time.time()})


def _runner(run, cfg):
    c = run["config"]

    # 深度思考=关：先逐模型预检 reasoning_effort=none，关不掉的直接剔除
    if c.get("force_off"):
        _preflight_thinking_off(run, cfg)

    if c.get("excluded_models"):
        detail = "；".join(f"{e['model']}（{e['reason']}）"
                           for e in c["excluded_models"])
        _log(run, f"不参与本次对比的模型：{detail}")

    rounds_total = len(c["questions"])
    # 预检后没有模型参与（或预检期间被中断）就不再空跑轮次
    questions = c["questions"] if c["models"] and not run["stop"].is_set() else []

    def on_live(rec):
        key = f"{rec['q_index']}|{rec['model']}|{rec['budget']}"
        with run["lock"]:
            run["live"][key] = {**rec, "key": key}

    opts = {
        "temperature": c["temperature"],
        "thinking": c["thinking"],
        "effort": c["effort"],
        "thinking_budget": c["thinking_budget"],
        "attempts": c["attempts"],
        "timeout": c["timeout"],
        # 流式请求：实时展示思考/token，也让「强制中断」能立刻断开连接
        "stream": True,
        "strict": True,
        "force_off": bool(c.get("force_off")),
        "should_stop": run["stop"].is_set,
        "on_live": on_live,
        "on_stream_start": run["active"].add,
        "on_stream_end": run["active"].remove,
        # 每次模型调用立刻追加到 run_*.calls.jsonl
        "on_call": lambda rec: run["calls_log"].write(
            {"run_id": run["id"], **rec}),
    }
    budget_note = "（含不限档）" if UNLIMITED_BUDGET in c["budgets"] else ""
    think_note = ("，深度思考=关（reasoning_effort=none）"
                  if c.get("force_off") else "")
    if c["models"]:
        _log(run, f"开始：{len(c['models'])} 模型 × {len(c['budgets'])} 预算档"
                  f"{budget_note} × {rounds_total} 题，共 {rounds_total} 轮"
                  f"（每轮所有模型跑完再进入下一题），并发 {c['workers']}"
                  f"{think_note}")
    else:
        _log(run, "没有任何模型通过能力预检，本次不产生对比结果", "error")

    error = None
    # 一轮的任务量 = 预算档 × 模型；并发不超过它，避免空转
    round_size = max(1, len(c["budgets"]) * len(c["models"]))
    workers = max(1, min(c["workers"], round_size))

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for qi, question in enumerate(questions, 1):
                if run["stop"].is_set():
                    break
                rq = {"numbers": list(question["numbers"]),
                      "target": str(question["target"]),
                      "note": question.get("note", "")}
                with run["lock"]:
                    run["round"] = qi
                    run["round_question"] = rq
                    _log(run, f"第 {qi}/{rounds_total} 轮开始："
                              f"{' '.join(map(str, rq['numbers']))} → {rq['target']}")
                    run["events"].append({
                        "type": "round_start", "round": qi,
                        "rounds_total": rounds_total, "q_index": qi,
                        **rq, "ts": time.time()})

                tasks = [(budget, model, qi, question)
                         for budget in c["budgets"] for model in c["models"]]
                futures = [pool.submit(_run_task, run, cfg, opts, t)
                           for t in tasks]
                for f in as_completed(futures):
                    try:
                        f.result()
                    except Exception as e:  # noqa: BLE001
                        with run["lock"]:
                            _log(run, f"第 {qi} 轮有任务异常：{e}", "warn")

                if run["stop"].is_set():
                    break

                with run["lock"]:
                    interim = summarize(run["results"], run["blocked"])
                    run["summary"] = interim
                    run["events"].append({
                        "type": "round", "round": qi,
                        "rounds_total": rounds_total, "q_index": qi,
                        **rq, "summary": interim,
                        "totals": totals(run["results"]),
                        "done": run["done"], "total": run["total"],
                        "elapsed": round(time.time() - run["started"], 1),
                        "ts": time.time()})
                    _log(run, f"第 {qi}/{rounds_total} 轮完成，排名已更新")
    except Exception as e:  # noqa: BLE001
        error = e
        with run["lock"]:
            _log(run, f"运行异常：{e}", "error")

    with run["lock"]:
        if run["stop"].is_set() or error is not None:
            run["status"] = "stopped"
        else:
            run["status"] = "finished"
            if run["done"] >= run["total"]:
                run["round"] = rounds_total
        run["finished"] = time.time()
        run["summary"] = summarize(run["results"], run["blocked"])

        summary_path = run["path"].with_suffix(".summary.json")
        summary_path.write_text(json.dumps({
            "run_id": run["id"], "config": _public_run_config(run["config"]),
            "system_prompt": SYSTEM_PROMPT,
            "rules_summary": RULES_SUMMARY,
            "examples": EXAMPLES,
            "round": run.get("round", 0), "rounds_total": rounds_total,
            "summary": run["summary"], "totals": totals(run["results"]),
            "status": run["status"],
            "result_file": str(run["path"]),
            "calls_file": str(run["calls_path"]),
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        status_zh = {"finished": "已完成", "stopped": "已停止"}.get(
            run["status"], run["status"])
        _log(run, f"结束：{run['done']}/{run['total']}，{status_zh}")
        run["events"].append({"type": "finish", "status": run["status"],
                             "ts": time.time()})
        run["jsonl"].close()
        run["calls_log"].close()


def _public_run_config(c):
    return {k: v for k, v in c.items() if k != "questions"} | {
        "grading_version": 2,
        "question_count": len(c["questions"])
    }


def start_run(payload):
    try:
        cfg = get_config(require_key=False)
    except SystemExit as e:
        return None, str(e), []

    try:
        config = normalize_config(payload)
    except ValueError as e:
        return None, str(e), []
    except Exception as e:  # noqa: BLE001
        return None, f"配置解析失败：{e}", []

    # 每个模型必须有可用 Key：来自 .env 全局，或来自「接入设置」的独立配置
    missing = [m for m in config["models"]
               if not has_usable_key(resolve_endpoint(m, cfg).get("api_key"))]
    if missing:
        return None, ("以下模型没有可用 API Key："
                      + ", ".join(missing)
                      + "；请配置全局 Key，或在「接入设置」里单独配置"), []

    with RUN_LOCK:
        cur = CURRENT["run"]
        if cur and cur["status"] in ("running", "stopping"):
            return None, "已有测试在运行，请先停止或等待结束", []

        REPORT_DIR.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        run_id = uuid.uuid4().hex[:8]
        path = REPORT_DIR / f"run_{stamp}_{run_id}.jsonl"
        calls_path = REPORT_DIR / f"run_{stamp}_{run_id}.calls.jsonl"

        run = {
            "id": run_id,
            "status": "running",
            "config": config,
            "results": [],
            "done": 0,
            "total": config["tasks"],
            "events": [],
            "started": time.time(),
            "finished": None,
            "stop": threading.Event(),
            "lock": threading.Lock(),
            "degraded_seen": set(),
            "path": path,
            "jsonl": path.open("a", encoding="utf-8"),
            "calls_path": calls_path,
            "calls_log": CallLogger(calls_path),
            "summary": [],
            "round": 0,
            "rounds_total": len(config["questions"]),
            "round_question": None,
            # 实时视图：每个进行中的 (题, 模型, 预算) 一条流式快照
            "live": {},
            "active": ActiveCalls(),
            "blocked": {},
        }
        CURRENT["run"] = run

    threading.Thread(target=_runner, args=(run, cfg), daemon=True).start()
    return run_id, None, config.get("excluded_models", [])


def stop_run(run_id=None):
    """人工强制中断：标记停止 + 立即关闭所有在途 HTTP 流。"""
    with RUN_LOCK:
        run = CURRENT["run"]
        if not run:
            return False, "没有正在运行的测试"
        if run_id and run["id"] != run_id:
            return False, "run_id 不匹配"
        if run["status"] not in ("running", "stopping"):
            return False, "测试已结束"
        run["stop"].set()
        run["status"] = "stopping"
    closed = run["active"].close_all()
    with run["lock"]:
        run["events"].append({"type": "stop", "closed": closed,
                              "ts": time.time()})
    return True, None


# ---------------------------------------------------------------- HTTP

def _serve_file(handler, path, content_type):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        handler.send_error(404)
        return
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def _send_json(handler, obj, status=200):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def _read_json(handler):
    n = int(handler.headers.get("Content-Length") or 0)
    if not n:
        return {}
    return json.loads(handler.rfile.read(n).decode("utf-8"))


def _same_origin(handler):
    """拒绝浏览器跨站 POST（保护本地 Key 配置接口；curl/本机脚本无 Origin 时放行）。"""
    origin = handler.headers.get("Origin")
    if not origin:
        return True
    host = handler.headers.get("Host")
    if not host:
        return False
    origin = origin.rstrip("/")
    return origin in (f"http://{host}", f"https://{host}")


class Handler(BaseHTTPRequestHandler):
    server_version = "TokenProbe/1.0"

    def log_message(self, fmt, *args):  # 静默：只保留自己的打印
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return _serve_file(self, WEB_DIR / "index.html", "text/html; charset=utf-8")
        if path == "/static/style.css":
            return _serve_file(self, WEB_DIR / "style.css", "text/css; charset=utf-8")
        if path == "/static/app.js":
            return _serve_file(self, WEB_DIR / "app.js", "application/javascript; charset=utf-8")
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if path == "/static/history.js":
            return _serve_file(self, WEB_DIR / "history.js", "text/javascript; charset=utf-8")
        if path == "/api/history":
            from history import history_data
            try:
                data = history_data(REPORT_DIR, (qs.get("run") or [None])[0])
            except (ValueError, TypeError, KeyError, OSError):
                return _send_json(self, {"error": "该批次缺少可读的测试明细"}, 404)
            return _send_json(self, data)

        if path == "/api/config":
            return _send_json(self, public_config())

        if path == "/api/model_configs":
            try:
                cfg = get_config(require_key=False)
            except SystemExit as e:
                return _send_json(self, {"error": str(e)}, 400)
            models = models_from_env()
            return _send_json(self, {
                "models": models,
                "default_base_url": cfg["base_url"],
                "default_has_key": has_usable_key(cfg["api_key"]),
                "items": {m: describe_model_endpoint(m, cfg) for m in models},
            })

        if path == "/api/status":
            run_id = (qs.get("run_id") or [None])[0]
            since = int((qs.get("since") or ["0"])[0])
            with RUN_LOCK:
                run = CURRENT["run"]
            if not run:
                return _send_json(self, {"status": "idle", "events": [], "next": 0})
            if run_id and run["id"] != run_id:
                return _send_json(self, {"status": "idle", "events": [], "next": 0})

            with run["lock"]:
                events = run["events"][max(0, since):]
                next_i = len(run["events"])
                # 按轮展示：排名只用上一个「已完成轮次」的快照，不掺入本轮半成品
                summary = run["summary"]
                body = {
                    "run_id": run["id"],
                    "status": run["status"],
                    "done": run["done"],
                    "total": run["total"],
                    "events": events,
                    "next": next_i,
                    "summary": summary,
                    "totals": totals(run["results"]),
                    "config": _public_run_config(run["config"]),
                    "round": run.get("round", 0),
                    "rounds_total": run.get("rounds_total",
                                            len(run["config"]["questions"])),
                    "round_question": run.get("round_question"),
                    "live": list(run["live"].values()),
                    "active_calls": run["active"].count(),
                    "blocked": [{"model": m, "reason": r}
                                for m, r in run["blocked"].items()],
                    "started": run["started"],
                    "finished": run["finished"],
                    "elapsed": round((run["finished"] or time.time()) - run["started"], 1),
                }
            return _send_json(self, body)

        if path == "/api/export":
            run_id = (qs.get("run_id") or [None])[0]
            with RUN_LOCK:
                run = CURRENT["run"]
            if not run or (run_id and run["id"] != run_id):
                return _send_json(self, {"error": "没有可导出的运行"}, 404)
            with run["lock"]:
                return _send_json(self, {
                    "run_id": run["id"],
                    "config": _public_run_config(run["config"]),
                    "system_prompt": SYSTEM_PROMPT,
                    "rules_summary": RULES_SUMMARY,
                    "examples": EXAMPLES,
                    "round": run.get("round", 0),
                    "rounds_total": run.get("rounds_total",
                                            len(run["config"]["questions"])),
                    "status": run["status"],
                    "results": run["results"],
                    "summary": run["summary"] if run["finished"]
                    else summarize(run["results"], run["blocked"]),
                    "totals": totals(run["results"]),
                    "result_file": str(run["path"]),
                    "calls_file": str(run["calls_path"]),
                })

        if path == "/api/questions":
            key = (qs.get("preset") or ["quick8"])[0]
            presets = load_presets()
            if key == "custom":
                return _send_json(self, {"questions": []})
            if key not in presets:
                return _send_json(self, {"error": "未知题集"}, 404)
            return _send_json(self, presets[key])

        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/start":
            try:
                payload = _read_json(self)
            except Exception as e:  # noqa: BLE001
                return _send_json(self, {"error": f"请求体不是合法 JSON：{e}"}, 400)
            run_id, err, excluded = start_run(payload)
            if err:
                return _send_json(self, {"error": err}, 400)
            return _send_json(self, {"run_id": run_id,
                                     "excluded_models": excluded})

        if parsed.path in ("/api/model_configs", "/api/model_configs/clear"):
            if not _same_origin(self):
                return _send_json(self, {"error": "拒绝跨站请求"}, 403)
            try:
                payload = _read_json(self)
            except Exception as e:  # noqa: BLE001
                return _send_json(self, {"error": f"请求体不是合法 JSON：{e}"}, 400)

            model = str(payload.get("model") or "").strip()
            if not model:
                return _send_json(self, {"error": "model 不能为空"}, 400)
            if parsed.path.endswith("/clear"):
                try:
                    set_model_endpoint(model, clear=True)
                except OSError as e:
                    return _send_json(self, {"error": f"保存失败：{e}"}, 500)
                return _send_json(self, {"ok": True, "model": model,
                                         "cleared": True})

            if model not in models_from_env():
                return _send_json(self, {"error": f"未知模型：{model}"}, 400)
            base_url = payload.get("base_url") if "base_url" in payload else None
            api_key = payload.get("api_key") if "api_key" in payload else None
            if base_url is not None:
                base_url = str(base_url).strip()
                if base_url and not base_url.startswith(("http://", "https://")):
                    return _send_json(self, {"error": "Base URL 必须以 http:// 或 https:// 开头"}, 400)
            try:
                set_model_endpoint(model, base_url=base_url, api_key=api_key)
                cfg = get_config(require_key=False)
            except OSError as e:
                return _send_json(self, {"error": f"保存失败：{e}"}, 500)
            return _send_json(self, {"ok": True,
                                     "item": describe_model_endpoint(model, cfg)})

        if parsed.path == "/api/stop":
            try:
                payload = _read_json(self)
            except Exception:
                payload = {}
            ok, err = stop_run(payload.get("run_id"))
            if not ok:
                return _send_json(self, {"error": err}, 400)
            return _send_json(self, {"ok": True})

        self.send_error(404)


def main():
    p = argparse.ArgumentParser(description="Token 预算快测 Web 控制台")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    args = p.parse_args()

    if not (WEB_DIR / "index.html").exists():
        raise SystemExit(f"缺少前端文件：{WEB_DIR / 'index.html'}")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}"
    print(f"Token 预算快测已启动：{url}")
    print("按 Ctrl+C 停止。")
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
