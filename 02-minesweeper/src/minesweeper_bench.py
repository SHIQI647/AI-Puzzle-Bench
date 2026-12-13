# -*- coding: utf-8 -*-
"""
扫雷推理 · 模型命令行评测。

每题只请求一次、不给反馈、本地逻辑判分，与评测大纲的“首次整题通过率”口径一致。
结果写入 outputs/minesweeper_reports/：
  run_*.jsonl          逐题结果（每行一条，边跑边写）
  run_*.summary.json   配置 + 排名 + 汇总
  report_*.html        可读报告（含逐题盘面、标准答案和各模型作答）
  run_*.calls.jsonl    每次模型调用的完整请求/回复日志

用法：
  uv run python src/minesweeper_bench.py --preset quick
  uv run python src/minesweeper_bench.py --preset standard --models m1,m2 \
      --budgets 1024,2048 --workers 4
  uv run python src/minesweeper_bench.py --preset demo --dry-run
"""

import argparse
import json
import os
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import bench_core
import minesweeper as ms
import minesweeper_bank as bank
from bench_core import (ParamUnsupported, StopRequested, call_model,
                        probe_thinking_off)
from call_log import CallLogger
from llm_request import (get_config, has_usable_key, load_env, model_caps,
                         resolve_endpoint, temperature_capability,
                         unique_models)

BASE_DIR = Path(__file__).resolve().parent.parent
REPORT_DIR = BASE_DIR / "outputs" / "minesweeper_reports"

FAIL_STATUSES = ("wrong", "truncated", "overrun", "format", "error", "aborted")


# ---------------------------------------------------------------- 配置

def models_from_env():
    load_env()
    raw = os.environ.get("LLM_MODELS", "").strip()
    if raw:
        return unique_models(raw.split(","))
    one = os.environ.get("LLM_MODEL", "").strip()
    return [one] if one else []


def _parse_budgets(raw):
    parts = [p for p in str(raw or "").replace("，", ",").split(",") if p.strip()]
    if not parts:
        raise ValueError("至少填一个 max_tokens 预算（0 表示不限）")
    out = []
    for p in parts:
        s = p.strip().lower()
        if s in ("0", "不限", "无限", "unlimited", "none", "∞"):
            out.append(0)
        else:
            n = int(s)
            if not 64 <= n <= 16384:
                raise ValueError(f"max_tokens 必须在 64~16384 之间：{p}")
            out.append(n)
    return sorted(set(out))


def gate_models(models, temperature, thinking, effort):
    """能力闸门：不能按指定温度/思考参数调用的模型不参与对比。"""
    kept, excluded = [], []
    for m in models:
        reason = None
        cap = temperature_capability(m)
        locked = cap.get("locked_to")
        if not cap["adjustable"] and not (
                locked is not None and abs(locked - temperature) < 1e-9):
            reason = (f"温度锁定为 {locked}" if locked is not None
                      else "不支持 temperature 参数")
        else:
            caps = model_caps(m)
            if thinking == "disabled" and caps.get("reasoning_effort") is False:
                reason = "接口不支持 reasoning_effort，无法关闭深度思考"
            elif thinking == "enabled" and caps.get("thinking_on") is False:
                reason = "接口不支持开启深度思考（thinking.type=enabled）"
            elif effort and effort != "none" and caps.get("reasoning_effort") is False:
                reason = f"接口不支持 reasoning_effort={effort}"
        if reason:
            excluded.append({"model": m, "reason": reason})
        else:
            kept.append(m)
    return kept, excluded


def preflight_models(cfg, models, temperature, timeout, workers=4):
    """深度思考=关：逐模型预检 reasoning_effort=none 是否真的关闭思考。"""
    results = {}

    def one(model):
        try:
            return model, probe_thinking_off(
                cfg, model, temperature=temperature, timeout=timeout,
                max_retries=2)
        except Exception as e:  # noqa: BLE001
            return model, {"ok": False, "status": "error",
                           "reason": f"预检异常：{e}"}

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(models)))) as pool:
        futures = [pool.submit(one, m) for m in models]
        for f in as_completed(futures):
            model, res = f.result()
            results[model] = res
    return results


# ---------------------------------------------------------------- 单题

def _call_log_record(run_id, attempt, model, budget, question, request_info,
                     messages, resp, grade, error, elapsed):
    return {
        "run_id": run_id, "type": "call", "attempt": attempt, "model": model,
        "budget": int(budget), "unlimited": not bool(budget),
        "qid": question["qid"], "game": "minesweeper",
        "difficulty": question.get("difficulty"),
        "request": request_info,
        "messages": messages,
        "response": None if resp is None else {
            "content": resp.get("content") or "",
            "reasoning": resp.get("reasoning") or "",
            "usage": resp.get("usage") or {},
            "finish_reason": resp.get("finish_reason") or "",
            "degraded": resp.get("degraded") or [],
        },
        "parsed_answer": None if grade is None else grade.get("parsed"),
        "check": grade,
        "elapsed": round(elapsed, 2),
        "error": error,
    }


def run_one(cfg, model, budget, question, opts):
    """跑一个 (模型, 预算档, 题目) 组合，永远返回 dict。"""
    state = question["state"]
    max_tokens = int(budget) if budget else None
    messages = ms.build_messages(state, max_tokens)
    request_info = {
        "temperature": opts.get("temperature"),
        "max_tokens": max_tokens,
        "thinking": opts.get("thinking"),
        "reasoning_effort": opts.get("effort"),
        "timeout": opts.get("timeout"),
    }
    on_call = opts.get("on_call")
    should_stop = opts.get("should_stop")
    started = time.time()
    resp = None
    grade = None
    error = None
    status = "error"
    param_unsupported = None

    try:
        resp = call_model(
            cfg, model, messages,
            temperature=opts.get("temperature"), max_tokens=budget,
            timeout=opts.get("timeout"), thinking=opts.get("thinking"),
            reasoning_effort=opts.get("effort"),
            max_retries=4, strict=True, stream=False,
            should_stop=should_stop)
        grade = ms.grade_response(resp, state, budget)
        status = grade["status"]
    except ParamUnsupported as e:
        error = str(e)
        status = "error"
        param_unsupported = e.param or "unknown"
    except StopRequested:
        error = "已手动中断"
        status = "aborted"
    except Exception as e:  # noqa: BLE001
        error = str(e)
        status = "error"

    elapsed = time.time() - started
    if on_call:
        on_call(_call_log_record(
            opts.get("run_id"), 1, model, budget, question, request_info,
            messages, resp, grade, error, elapsed))

    usage = (resp or {}).get("usage") or {}
    reasoning_tokens = int((usage.get("completion_tokens_details") or {})
                           .get("reasoning_tokens") or 0)
    total_tokens = usage.get("total_tokens") or 0
    prompt_tokens = usage.get("prompt_tokens") or 0
    completion_tokens = usage.get("completion_tokens") or 0
    if not total_tokens and (prompt_tokens or completion_tokens):
        total_tokens = prompt_tokens + completion_tokens

    grade = grade or {}
    return {
        "qid": question["qid"],
        "game": "minesweeper",
        "difficulty": question.get("difficulty"),
        "seed": question.get("seed"),
        "note": question.get("note", ""),
        "model": model,
        "budget": int(budget),
        "unlimited": not bool(budget),
        "ok": status == "ok",
        "status": status,
        "answer": (resp or {}).get("content", "").strip(),
        "parsed": grade.get("parsed"),
        "detail": grade.get("detail", error or ""),
        "metrics": grade.get("metrics") or {},
        "format_ok": grade.get("format_ok"),
        "budget_exceeded": grade.get("budget_exceeded", False),
        "answer_completion_tokens": grade.get("answer_completion_tokens", 0),
        "attempts": 0 if status in ("error", "aborted") else 1,
        "requests": 0 if status in ("error", "aborted") else 1,
        "tokens": total_tokens,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "finish_reason": (resp or {}).get("finish_reason", ""),
        "degraded": (resp or {}).get("degraded") or [],
        "usage_estimated": bool(usage.get("estimated")),
        "error": error,
        "param_unsupported": param_unsupported,
        "seconds": round(elapsed, 2),
        "answer_key": ms.answer_string(state),
        "counts": dict(state.get("counts") or {}),
        "state": {
            "rows": state["rows"],
            "cols": state["cols"],
            "cells": state["cells"],
            "answer": state["answer"],
            "coordinates": state["coordinates"],
            "counts": state["counts"],
        },
    }


# ---------------------------------------------------------------- 汇总

def _merge_category_metrics(items):
    out = {cat: {"total": 0, "correct": 0} for cat in (ms.S, ms.M, ms.UNKNOWN)}
    false_safe = ambiguous_as_safe = guessed = 0
    for r in items:
        m = r.get("metrics") or {}
        for cat, v in (m.get("by_true") or {}).items():
            out.setdefault(cat, {"total": 0, "correct": 0})
            out[cat]["total"] += v.get("total", 0)
            out[cat]["correct"] += v.get("correct", 0)
        false_safe += m.get("false_safe", 0)
        ambiguous_as_safe += m.get("ambiguous_as_safe", 0)
        guessed += m.get("guessed_ambiguous", 0)
    for v in out.values():
        v["rate"] = (v["correct"] / v["total"]) if v["total"] else None
    return {"by_true": out, "false_safe": false_safe,
            "ambiguous_as_safe": ambiguous_as_safe, "guessed_ambiguous": guessed}


def _difficulty_breakdown(items):
    out = {}
    for diff in ("easy", "medium", "hard", "demo"):
        group = [r for r in items if r.get("difficulty") == diff]
        if not group:
            continue
        solved = sum(r.get("status") == "ok" for r in group)
        out[diff] = {"total": len(group), "solved": solved,
                     "rate": solved / len(group)}
    return out


def summarize(results, blocked=()):
    """按预算档汇总；只比较共同作答题；排名不含耗时。"""
    groups = defaultdict(lambda: defaultdict(list))
    excluded = set(blocked)
    for r in results:
        groups[int(r.get("budget", 0))][r["model"]].append(r)
        if r.get("param_unsupported"):
            excluded.add(r["model"])

    output = []
    for budget, models in sorted(groups.items()):
        answers = {}
        unranked = []
        stats = {}
        for model, records in models.items():
            done = {}
            states = Counter(r["status"] for r in records)
            for r in records:
                if r["status"] not in ("error", "aborted"):
                    done.setdefault(r["qid"], r)
            stats[model] = dict(
                model=model, completed=len(done),
                all_solved=sum(r["status"] == "ok" for r in done.values()),
                all_tokens=sum(r.get("tokens", 0) for r in records),
                errors=states["error"], aborted=states["aborted"])
            if model in excluded or not done:
                reason = "参数不兼容" if model in excluded else "没有有效作答"
                unranked.append(dict(stats[model], reason=reason))
            else:
                answers[model] = done

        common = (sorted(set.intersection(*(set(d) for d in answers.values())))
                  if answers else [])
        rows = []
        for model, done in answers.items():
            if not common:
                unranked.append(dict(stats[model], reason="暂无共同题目"))
                continue
            items = [done[qid] for qid in common]
            n = len(items)
            counts = Counter(r["status"] for r in items)
            sums = {k: sum(r.get(k, 0) or 0 for r in items)
                    for k in ("tokens", "prompt_tokens", "completion_tokens",
                              "reasoning_tokens", "attempts", "requests")}
            solved = counts["ok"]
            rows.append(dict(
                stats[model], **sums, budget=budget, unlimited=budget == 0,
                total=n, solved=solved, rate=solved / n if n else 0,
                avg_attempts=sums["attempts"] / n if n else 0,
                avg_tokens=sums["tokens"] / n if n else 0,
                avg_completion=sums["completion_tokens"] / n if n else 0,
                avg_reasoning=sums["reasoning_tokens"] / n if n else 0,
                wrong=counts["wrong"], truncated=counts["truncated"],
                overrun=counts["overrun"], format=counts["format"],
                per_difficulty=_difficulty_breakdown(items),
                categories=_merge_category_metrics(items),
            ))
        rows.sort(key=lambda x: (-x["rate"], x["avg_attempts"], x["tokens"],
                                 x["model"]))
        for i, row in enumerate(rows):
            row["rank"] = (rows[i - 1]["rank"]
                           if i and rows[i - 1]["solved"] == row["solved"]
                           else i + 1)
        output.append(dict(budget=budget, unlimited=budget == 0, rows=rows,
                           common_questions=common, unranked=unranked))
    return output


def totals(results):
    return {
        "requests": sum(r.get("requests", 0) for r in results),
        "tokens": sum(r.get("tokens", 0) for r in results),
        "solved": sum(1 for r in results if r.get("status") == "ok"),
        "total": sum(1 for r in results if r.get("status") != "aborted"),
        "wrong": sum(1 for r in results if r.get("status") == "wrong"),
        "truncated": sum(1 for r in results if r.get("status") == "truncated"),
        "overrun": sum(1 for r in results if r.get("status") == "overrun"),
        "format": sum(1 for r in results if r.get("status") == "format"),
        "errors": sum(1 for r in results if r.get("status") == "error"),
        "aborted": sum(1 for r in results if r.get("status") == "aborted"),
    }


def _pct(v):
    return "-" if v is None else f"{100 * v:.0f}%"


def print_summary(summary, totals_=None):
    for block in summary:
        label = "不限" if block["unlimited"] else str(block["budget"])
        print(f"\n=== max_tokens = {label} ===")
        if not block["rows"]:
            print("没有可排名的模型。")
        else:
            print(f"{'#':>2} {'模型':<28} {'通过':>7} {'正确率':>6} "
                  f"{'总token':>8} {'平均token':>9} {'错误':>4}")
            for row in block["rows"]:
                print(f"{row['rank']:>2} {row['model']:<28} "
                      f"{row['solved']:>3}/{row['total']:<3} "
                      f"{_pct(row['rate']):>6} {row['tokens']:>8} "
                      f"{row['avg_tokens']:>9.0f} {row['errors']:>4}")
                diffs = " ".join(f"{k}:{_pct(v['rate'])}"
                                 for k, v in row["per_difficulty"].items())
                cats = row.get("categories", {}).get("by_true", {})
                cat_text = " ".join(
                    f"{cat}{cats[cat]['correct']}/{cats[cat]['total']}"
                    for cat in (ms.S, ms.M, ms.UNKNOWN) if cat in cats)
                print(f"   {diffs}  |  {cat_text}  "
                      f"误判安全 {row['categories'].get('false_safe', 0)}")
        if block["unranked"]:
            print("未排名：")
            for row in block["unranked"]:
                print(f"  - {row['model']}：{row.get('reason')}")
    if totals_:
        print(f"\n总计：{totals_['solved']}/{totals_['total']} 通过，"
              f"{totals_['tokens']} token，错误 {totals_['errors']}，"
              f"截断 {totals_['truncated']}，超预算 {totals_['overrun']}，"
              f"格式错误 {totals_['format']}，答错 {totals_['wrong']}")


# ---------------------------------------------------------------- 运行

def _public_config(c):
    return {k: v for k, v in c.items() if k not in ("questions", "models")} | {
        "models": c["models"], "question_count": len(c["questions"]),
        "qids": [q["qid"] for q in c["questions"]],
    }


def _select_questions(preset, games=None, limit=None):
    data = bank.load_bank()
    if preset not in data["presets"]:
        raise ValueError(f"未知题集：{preset}（可选："
                         f"{', '.join(data['presets'])}）")
    questions = data["presets"][preset]["questions"]
    if limit:
        questions = questions[:int(limit)]
    if not questions:
        raise ValueError("题集为空")
    return questions


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(
        description="扫雷推理模型评测（单次作答、本地逻辑判分）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--models", default="", help="模型列表，逗号分隔；默认读 .env")
    p.add_argument("--preset", default="quick",
                   choices=["demo", "quick", "standard"], help="题集")
    p.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    p.add_argument("--budgets", default="1024",
                   help="max_tokens 档位，逗号分隔；0=不限")
    p.add_argument("--temperature", type=float, default=0.2)
    p.add_argument("--thinking", default="default",
                   choices=["default", "enabled", "disabled"])
    p.add_argument("--effort", default="default",
                   choices=["default", "low", "medium", "high"])
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--out-dir", default=str(REPORT_DIR))
    p.add_argument("--dry-run", action="store_true",
                   help="只打印题面和标准答案，不调用模型")
    args = p.parse_args()

    try:
        questions = _select_questions(args.preset, limit=args.limit)
        budgets = _parse_budgets(args.budgets)
    except (ValueError, FileNotFoundError) as e:
        raise SystemExit(f"❌ {e}")

    if args.dry_run:
        for i, q in enumerate(questions, 1):
            print(f"\n{'=' * 60}\n[{i}/{len(questions)}] {q['qid']} "
                  f"({q['difficulty']})")
            print(ms.format_board(q["state"]))
            print("标准答案：", ms.answer_string(q["state"]))
            print("-" * 60)
            print(ms.build_user_prompt(q["state"], budgets[0] or None))
        return

    load_env()
    models = unique_models(
        [m.strip() for m in (args.models or "").split(",") if m.strip()]
        or models_from_env())
    if not models:
        raise SystemExit("❌ 没有模型：请在 .env 配置 LLM_MODELS，或用 --models 指定")

    try:
        cfg = get_config(require_key=False)
    except SystemExit as e:
        raise SystemExit(str(e))

    missing = [m for m in models
               if not has_usable_key(resolve_endpoint(m, cfg).get("api_key"))]
    if missing:
        raise SystemExit("❌ 以下模型没有可用 API Key：" + ", ".join(missing))

    # 口径：深度思考=关 时统一 reasoning_effort=none
    force_off = args.thinking == "disabled"
    thinking = None if args.thinking == "default" else args.thinking
    effort = None if args.effort == "default" else args.effort
    if force_off:
        thinking = None
        effort = "none"

    models, excluded = gate_models(
        models, args.temperature, "disabled" if force_off else args.thinking,
        effort)
    if excluded:
        print("不参与本次对比的模型：")
        for e in excluded:
            print(f"  - {e['model']}：{e['reason']}")
    if not models:
        raise SystemExit("❌ 所选模型都无法使用本次的温度/思考设置")

    if force_off:
        print(f"深度思考=关：预检 {len(models)} 个模型的 reasoning_effort=none ...")
        pre = preflight_models(cfg, models, args.temperature,
                               max(20, min(120, args.timeout)),
                               workers=min(4, len(models)))
        keep = []
        for m in models:
            res = pre.get(m) or {}
            if res.get("ok"):
                print(f"  ✓ {m}")
                keep.append(m)
            else:
                print(f"  ✗ {m}：{res.get('reason')}")
                excluded.append({"model": m, "reason": res.get("reason")})
        models = keep
        if not models:
            raise SystemExit("❌ 没有模型通过关思考预检")

    tasks = len(models) * len(budgets) * len(questions)
    print(f"开始：{len(models)} 模型 × {len(budgets)} 预算档 × "
          f"{len(questions)} 题 = {tasks} 次请求")
    print(f"题集：{args.preset}；温度 {args.temperature}；"
          f"thinking={args.thinking}；effort={args.effort}")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_id = uuid.uuid4().hex[:8]
    prefix = out_dir / f"run_{stamp}_{run_id}"
    result_path = prefix.with_suffix(".jsonl")
    calls_path = out_dir / f"run_{stamp}_{run_id}.calls.jsonl"
    calls_log = CallLogger(calls_path)
    result_fh = result_path.open("a", encoding="utf-8")
    lock = threading.Lock()
    blocked = {}
    results = []
    done_count = 0
    started = time.time()

    opts = {
        "temperature": args.temperature,
        "thinking": thinking,
        "effort": effort,
        "timeout": args.timeout,
        "run_id": run_id,
        "on_call": calls_log.write,
    }

    def run_task(model, budget, question):
        nonlocal done_count
        with lock:
            if model in blocked:
                done_count += 1
                return None
        result = run_one(cfg, model, budget, question, opts)
        with lock:
            results.append(result)
            done_count += 1
            if result.get("param_unsupported"):
                blocked[model] = (result.get("error") or
                                  f"不支持参数 {result['param_unsupported']}")[:160]
                print(f"\n⚠ {model} 参数被拒绝，停止该模型的剩余请求："
                      f"{blocked[model]}")
            result_fh.write(json.dumps(result, ensure_ascii=False) + "\n")
            result_fh.flush()
            mark = "✓" if result["status"] == "ok" else "✗"
            print(f"[{done_count}/{tasks}] {mark} {model} "
                  f"max_tokens={budget or '不限'} {question['qid']} "
                  f"{result['status']} {result['tokens']}t")
        return result

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = []
            for question in questions:
                for budget in budgets:
                    for model in models:
                        futures.append(pool.submit(run_task, model, budget,
                                                   question))
            for f in as_completed(futures):
                try:
                    f.result()
                except Exception as e:  # noqa: BLE001
                    print(f"任务异常：{e}")
    except KeyboardInterrupt:
        print("\n已中断，正在写入已完成的结果 ...")
    finally:
        result_fh.close()
        calls_log.close()

    summary = summarize(results, blocked)
    totals_ = totals(results)
    bank_data = bank.load_bank()
    config = {
        "run_id": run_id,
        "preset": args.preset,
        "models": models,
        "excluded_models": excluded,
        "budgets": budgets,
        "temperature": args.temperature,
        "thinking": args.thinking,
        "effort": args.effort,
        "force_off": force_off,
        "workers": args.workers,
        "timeout": args.timeout,
        "system_prompt": ms.SYSTEM_PROMPT,
        "question_count": len(questions),
        "qids": [q["qid"] for q in questions],
        "generator_version": bank_data.get("generator_version"),
        "bank_version": bank_data.get("version"),
    }
    summary_path = prefix.with_name(prefix.name + ".summary.json")
    summary_path.write_text(json.dumps({
        "run_id": run_id, "config": config, "summary": summary,
        "totals": totals_, "status": "finished",
        "result_file": str(result_path), "calls_file": str(calls_path),
        "elapsed": round(time.time() - started, 1),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # 延迟导入，避免只看摘要时也加载报告模块
    try:
        from minesweeper_report import write_html_report
        html_path = write_html_report(
            out_dir, run_id, config, summary, totals_, results, questions)
        print(f"\nHTML 报告：{html_path}")
    except Exception as e:  # noqa: BLE001
        print(f"\n⚠ HTML 报告生成失败：{e}")

    print_summary(summary, totals_)
    print(f"\n逐题结果：{result_path}")
    print(f"调用日志：{calls_path}")
    print(f"汇总：{summary_path}")


if __name__ == "__main__":
    main()