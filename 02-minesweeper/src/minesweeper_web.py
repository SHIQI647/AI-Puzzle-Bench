# -*- coding: utf-8 -*-
"""
扫雷推理 · 模型评测 Web 控制台。

启动：
  uv run python src/minesweeper_web.py
  uv run python src/minesweeper_web.py --port 8767 --no-open

访问：http://127.0.0.1:8767

设计：
  - 只用 Python 标准库（http.server + threading）
  - 按轮调度：一轮 = 一道扫雷题；轮内所有模型×预算档并发跑完，再进入下一题
  - 每题单次请求、本地逻辑判分；结果边跑边写入
    outputs/minesweeper_reports/run_*.jsonl
  - 前端每 700ms 轮询 /api/status 增量拉取事件
"""

import argparse
import json
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import minesweeper as ms
import minesweeper_bank as bank
import minesweeper_bench as mb
from call_log import CallLogger
from llm_request import (get_config, has_usable_key, resolve_endpoint)

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"
REPORT_DIR = BASE_DIR / "outputs" / "minesweeper_reports"

RUN_LOCK = threading.Lock()
CURRENT = {"run": None}


# ---------------------------------------------------------------- 配置

def public_config():
    data = bank.load_bank()
    presets = []
    for key, item in data["presets"].items():
        presets.append({
            "key": key,
            "label": item.get("label", key),
            "note": item.get("note", ""),
            "count": len(item.get("questions") or []),
        })
    return {
        "models": mb.models_from_env(),
        "presets": presets,
        "system_prompt": ms.SYSTEM_PROMPT,
        "defaults": {
            "preset": "quick",
            "budgets": "1024",
            "temperature": 0.2,
            "thinking": "default",
            "effort": "default",
            "workers": 4,
            "timeout": 600,
        },
        "limits": {
            "models": 20,
            "budgets": 4,
            "workers": 20,
            "timeout": [10, 1800],
            "tasks": 1200,
        },
        "bank": {
            "version": data.get("version"),
            "generator_version": data.get("generator_version"),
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


def normalize_config(payload):
    models = payload.get("models") or []
    if not isinstance(models, list):
        raise ValueError("models 必须是数组")
    models = mb.unique_models(models)
    if not models:
        raise ValueError("至少选择一个模型")
    if len(models) > 20:
        raise ValueError("最多选择 20 个模型")

    preset = str(payload.get("preset") or "quick")
    data = bank.load_bank()
    if preset not in data["presets"]:
        raise ValueError(f"未知题集：{preset}")
    questions = list(data["presets"][preset]["questions"])
    limit = payload.get("limit")
    if limit not in (None, "", 0, "0"):
        limit = _as_int(limit, "题目数量", 1, len(questions))
        questions = questions[:limit]
    if not questions:
        raise ValueError("题集为空")

    budgets = mb._parse_budgets(payload.get("budgets", "1024"))
    if len(budgets) > 4:
        raise ValueError("最多 4 个预算档位")
    temperature = float(payload.get("temperature", 0.2))
    if not 0 <= temperature <= 2:
        raise ValueError("temperature 必须在 0~2 之间")

    thinking = str(payload.get("thinking") or "default")
    if thinking not in ("default", "enabled", "disabled"):
        raise ValueError("thinking 取值非法")
    effort = str(payload.get("effort") or "default")
    if effort not in ("default", "low", "medium", "high"):
        raise ValueError("effort 取值非法")

    force_off = thinking == "disabled"
    if force_off:
        thinking = None
        effort = "none"
    else:
        thinking = None if thinking == "default" else thinking
        effort = None if effort == "default" else effort

    kept, excluded = mb.gate_models(
        models, temperature, "disabled" if force_off else (thinking or "default"),
        effort)
    if not kept:
        detail = "；".join(f"{e['model']}：{e['reason']}" for e in excluded)
        raise ValueError(f"所选模型都无法使用本次参数（{detail}）")
    models = kept

    workers = _as_int(payload.get("workers", 4), "并发线程", 1, 20)
    timeout = _as_int(payload.get("timeout", 600), "超时", 10, 1800)
    tasks = len(models) * len(budgets) * len(questions)
    if tasks > 1200:
        raise ValueError(f"请求组合过多（{tasks} 个），请减少模型/预算/题目")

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
        "workers": workers,
        "timeout": timeout,
        "tasks": tasks,
    }


def _public_run_config(c):
    return {k: v for k, v in c.items() if k != "questions"} | {
        "question_count": len(c["questions"]),
        "qids": [q["qid"] for q in c["questions"]],
    }


# ---------------------------------------------------------------- 运行

def _log(run, msg, level="info"):
    run["events"].append({"type": "log", "level": level,
                          "msg": msg, "ts": time.time()})


def _run_task(run, cfg, opts, task):
    budget, model, q_index, question = task
    if run["stop"].is_set():
        return
    with run["lock"]:
        if model in run["blocked"]:
            run["done"] += 1
            return

    try:
        result = mb.run_one(cfg, model, budget, question, opts)
    except Exception as e:  # noqa: BLE001
        result = {
            "qid": question["qid"], "game": "minesweeper",
            "difficulty": question.get("difficulty"), "seed": question.get("seed"),
            "note": question.get("note", ""), "model": model,
            "budget": int(budget), "unlimited": not bool(budget),
            "ok": False, "status": "error", "answer": "", "parsed": None,
            "detail": str(e), "metrics": {}, "format_ok": None,
            "attempts": 0, "requests": 0, "tokens": 0, "prompt_tokens": 0,
            "completion_tokens": 0, "reasoning_tokens": 0,
            "finish_reason": "", "error": str(e), "degraded": [],
            "seconds": 0, "answer_key": ms.answer_string(question["state"]),
            "counts": question["state"]["counts"], "state": {
                "rows": question["state"]["rows"],
                "cols": question["state"]["cols"],
                "cells": question["state"]["cells"],
                "answer": question["state"]["answer"],
                "coordinates": question["state"]["coordinates"],
                "counts": question["state"]["counts"],
            },
        }

    with run["lock"]:
        run["results"].append(result)
        run["done"] += 1
        run["events"].append({"type": "result", "result": result,
                              "ts": time.time()})
        if result.get("param_unsupported") and model not in run["blocked"]:
            run["blocked"][model] = (result.get("error") or
                                     f"不支持参数 {result['param_unsupported']}")[:200]
            run["events"].append({"type": "excluded", "model": model,
                                  "reason": run["blocked"][model],
                                  "stage": "runtime", "ts": time.time()})
        run["jsonl"].write(json.dumps(result, ensure_ascii=False) + "\n")
        run["jsonl"].flush()


def _preflight(run, cfg):
    c = run["config"]
    models = list(c["models"])
    if not models:
        return
    with run["lock"]:
        _log(run, f"深度思考=关：预检 {len(models)} 个模型的 reasoning_effort=none")
        run["events"].append({"type": "preflight_start", "models": models,
                              "ts": time.time()})
    results = mb.preflight_models(
        cfg, models, c["temperature"],
        max(20, min(120, c["timeout"])), workers=min(4, len(models)))
    excluded = []
    with run["lock"]:
        for m in models:
            res = results.get(m) or {}
            if not res.get("ok"):
                excluded.append({"model": m, "reason": res.get("reason") or "预检未通过"})
        if excluded:
            drop = {e["model"] for e in excluded}
            c["models"] = [m for m in c["models"] if m not in drop]
            c["excluded_models"] = list(c.get("excluded_models") or []) + excluded
        run["total"] = len(c["models"]) * len(c["budgets"]) * len(c["questions"])
        run["events"].append({"type": "preflight_done", "excluded": excluded,
                              "kept": list(c["models"]), "ts": time.time()})
        if excluded:
            _log(run, f"预检剔除 {len(excluded)} 个模型，"
                      f"剩余 {len(c['models'])} 个参与对比")


def _runner(run, cfg):
    c = run["config"]
    rounds_total = len(c["questions"])
    error = None
    try:
        if c.get("force_off"):
            _preflight(run, cfg)

        questions = (c["questions"]
                     if c["models"] and not run["stop"].is_set() else [])
        if c["models"]:
            _log(run, f"开始：{len(c['models'])} 模型 × {len(c['budgets'])} 预算档"
                      f" × {rounds_total} 题，共 {rounds_total} 轮，"
                      f"并发 {c['workers']}")
        else:
            _log(run, "没有任何模型通过能力预检，本次不产生对比结果", "error")

        opts = {
            "temperature": c["temperature"],
            "thinking": c["thinking"],
            "effort": c["effort"],
            "timeout": c["timeout"],
            "run_id": run["id"],
            "should_stop": run["stop"].is_set,
            "on_call": lambda rec: run["calls_log"].write(
                {"run_id": run["id"], **rec}),
        }
        round_size = max(1, len(c["budgets"]) * len(c["models"]))
        workers = max(1, min(c["workers"], round_size))

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for qi, question in enumerate(questions, 1):
                if run["stop"].is_set():
                    break
                rq = {
                    "qid": question["qid"],
                    "difficulty": question.get("difficulty"),
                    "rows": question["state"]["rows"],
                    "cols": question["state"]["cols"],
                    "counts": question["state"]["counts"],
                    "note": question.get("note", ""),
                }
                with run["lock"]:
                    run["round"] = qi
                    run["round_question"] = rq
                    run["events"].append({"type": "round_start", "round": qi,
                                          "rounds_total": rounds_total,
                                          "q_index": qi, **rq,
                                          "ts": time.time()})
                    _log(run, f"第 {qi}/{rounds_total} 轮开始：{rq['qid']} "
                              f"({rq['difficulty']} {rq['rows']}×{rq['cols']})")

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
                    interim = mb.summarize(run["results"], run["blocked"])
                    run["summary"] = interim
                    run["events"].append({
                        "type": "round", "round": qi,
                        "rounds_total": rounds_total, "q_index": qi, **rq,
                        "summary": interim,
                        "totals": mb.totals(run["results"]),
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
        run["summary"] = mb.summarize(run["results"], run["blocked"])
        summary_path = run["path"].with_suffix(".summary.json")
        summary_path.write_text(json.dumps({
            "run_id": run["id"],
            "config": _public_run_config(c),
            "system_prompt": ms.SYSTEM_PROMPT,
            "summary": run["summary"],
            "totals": mb.totals(run["results"]),
            "status": run["status"],
            "round": run.get("round", 0),
            "rounds_total": rounds_total,
            "result_file": str(run["path"]),
            "calls_file": str(run["calls_path"]),
            "elapsed": round((run["finished"] or time.time()) - run["started"], 1),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        status_zh = {"finished": "已完成", "stopped": "已停止"}.get(
            run["status"], run["status"])
        _log(run, f"结束：{run['done']}/{run['total']}，{status_zh}")
        run["events"].append({"type": "finish", "status": run["status"],
                              "ts": time.time()})
        run["jsonl"].close()
        run["calls_log"].close()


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

    missing = [m for m in config["models"]
               if not has_usable_key(resolve_endpoint(m, cfg).get("api_key"))]
    if missing:
        return None, ("以下模型没有可用 API Key：" + ", ".join(missing)
                      + "；请配置全局 Key，或在 24 点控制台「接入设置」里单独配置"), []

    with RUN_LOCK:
        cur = CURRENT["run"]
        if cur and cur["status"] in ("running", "stopping"):
            return None, "已有测试在运行，请先停止或等待结束", []

        REPORT_DIR.mkdir(parents=True, exist_ok=True)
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
            "path": path,
            "jsonl": path.open("a", encoding="utf-8"),
            "calls_path": calls_path,
            "calls_log": CallLogger(calls_path),
            "summary": [],
            "round": 0,
            "rounds_total": len(config["questions"]),
            "round_question": None,
            "blocked": {},
        }
        CURRENT["run"] = run

    threading.Thread(target=_runner, args=(run, cfg), daemon=True).start()
    return run_id, None, config.get("excluded_models", [])


def stop_run(run_id=None):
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
    with run["lock"]:
        run["events"].append({"type": "stop", "ts": time.time()})
    return True, None


# ---------------------------------------------------------------- 历史

def list_history():
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(REPORT_DIR.glob("*.summary.json"),
                    key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cfg = data.get("config") or {}
        items.append({
            "run_id": data.get("run_id") or p.name,
            "file": p.name,
            "preset": cfg.get("preset"),
            "models": cfg.get("models") or [],
            "question_count": cfg.get("question_count"),
            "status": data.get("status"),
            "totals": data.get("totals") or {},
            "elapsed": data.get("elapsed"),
            "mtime": p.stat().st_mtime,
        })
    return items


def load_history(run_id):
    for p in REPORT_DIR.glob("*.summary.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("run_id") != run_id:
            continue
        results = []
        result_file = data.get("result_file")
        if result_file and Path(result_file).exists():
            with Path(result_file).open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        results.append(json.loads(line))
                    except ValueError:
                        continue
        return {"run_id": run_id, "summary_file": str(p),
                "config": data.get("config"), "summary": data.get("summary"),
                "totals": data.get("totals"), "status": data.get("status"),
                "system_prompt": data.get("system_prompt"),
                "results": results}
    raise FileNotFoundError(f"找不到批次 {run_id}")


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
    origin = handler.headers.get("Origin")
    if not origin:
        return True
    host = handler.headers.get("Host")
    return bool(host) and origin.rstrip("/") in (f"http://{host}",
                                                 f"https://{host}")


class Handler(BaseHTTPRequestHandler):
    server_version = "MinesweeperBench/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return _serve_file(self, WEB_DIR / "minesweeper.html",
                               "text/html; charset=utf-8")
        if path == "/static/minesweeper.css":
            return _serve_file(self, WEB_DIR / "minesweeper.css",
                               "text/css; charset=utf-8")
        if path == "/static/minesweeper.js":
            return _serve_file(self, WEB_DIR / "minesweeper.js",
                               "application/javascript; charset=utf-8")
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if path == "/api/config":
            try:
                return _send_json(self, public_config())
            except FileNotFoundError as e:
                return _send_json(self, {"error": str(e)}, 500)

        if path == "/api/questions":
            key = (qs.get("preset") or ["quick"])[0]
            data = bank.load_bank()
            if key not in data["presets"]:
                return _send_json(self, {"error": "未知题集"}, 404)
            return _send_json(self, data["presets"][key])

        if path == "/api/status":
            run_id = (qs.get("run_id") or [None])[0]
            since = int((qs.get("since") or ["0"])[0])
            with RUN_LOCK:
                run = CURRENT["run"]
            if not run or (run_id and run["id"] != run_id):
                return _send_json(self, {"status": "idle", "events": [],
                                         "next": 0})
            with run["lock"]:
                events = run["events"][max(0, since):]
                body = {
                    "run_id": run["id"], "status": run["status"],
                    "done": run["done"], "total": run["total"],
                    "events": events, "next": len(run["events"]),
                    "summary": run["summary"],
                    "totals": mb.totals(run["results"]),
                    "config": _public_run_config(run["config"]),
                    "round": run.get("round", 0),
                    "rounds_total": run.get("rounds_total",
                                            len(run["config"]["questions"])),
                    "round_question": run.get("round_question"),
                    "blocked": [{"model": m, "reason": r}
                                for m, r in run["blocked"].items()],
                    "started": run["started"], "finished": run["finished"],
                    "elapsed": round((run["finished"] or time.time())
                                     - run["started"], 1),
                }
            return _send_json(self, body)

        if path == "/api/history":
            run_id = (qs.get("run_id") or [None])[0]
            try:
                return _send_json(self, load_history(run_id) if run_id
                                  else {"runs": list_history()})
            except FileNotFoundError as e:
                return _send_json(self, {"error": str(e)}, 404)

        if path == "/api/export":
            run_id = (qs.get("run_id") or [None])[0]
            with RUN_LOCK:
                run = CURRENT["run"]
            if run and (not run_id or run["id"] == run_id):
                with run["lock"]:
                    return _send_json(self, {
                        "run_id": run["id"],
                        "config": _public_run_config(run["config"]),
                        "system_prompt": ms.SYSTEM_PROMPT,
                        "summary": run["summary"],
                        "totals": mb.totals(run["results"]),
                        "status": run["status"],
                        "results": run["results"],
                    })
            if not run_id:
                return _send_json(self, {"error": "没有可导出的运行"}, 404)
            try:
                return _send_json(self, load_history(run_id))
            except FileNotFoundError as e:
                return _send_json(self, {"error": str(e)}, 404)

        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/start":
            if not _same_origin(self):
                return _send_json(self, {"error": "拒绝跨站请求"}, 403)
            try:
                payload = _read_json(self)
            except Exception as e:  # noqa: BLE001
                return _send_json(self, {"error": f"请求体不是合法 JSON：{e}"}, 400)
            run_id, err, excluded = start_run(payload)
            if err:
                return _send_json(self, {"error": err}, 400)
            return _send_json(self, {"run_id": run_id,
                                     "excluded_models": excluded})
        if parsed.path == "/api/stop":
            if not _same_origin(self):
                return _send_json(self, {"error": "拒绝跨站请求"}, 403)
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
    p = argparse.ArgumentParser(description="扫雷推理评测 Web 控制台")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8767)
    p.add_argument("--no-open", action="store_true")
    args = p.parse_args()

    if not (WEB_DIR / "minesweeper.html").exists():
        raise SystemExit(f"缺少前端文件：{WEB_DIR / 'minesweeper.html'}")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}"
    print(f"扫雷推理评测已启动：{url}")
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