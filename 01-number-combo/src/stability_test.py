# -*- coding: utf-8 -*-
"""
稳定性测试：同一模型 × 同一套题 × 独立重复 N 次。

每次重复都是独立请求、1 次尝试、不共享上下文，用来回答：
  1. 同一道题重复多次，正确性是否稳定（时对时错 = 不稳定）
  2. 都做对时，答案（算式）是否一致（不同解法 = 输出不确定）
  3. token 消耗是否稳定

用法：
  uv run python stability_test.py --model GLM-5.3 --preset quick8 --reps 5 --temperature 1.0
  uv run python stability_test.py --preset budget6 --reps 5 --temperature 0.2
结果写入 outputs/stability_reports/：明细 .jsonl + 汇总 .json。
"""

import argparse
import copy
import json
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from bench_core import load_presets, prepare_questions, solve_one
from call_log import CallLogger
from llm_request import (get_config, has_usable_key, load_env,
                         resolve_endpoint, temperature_capability)

BASE_DIR = Path(__file__).resolve().parent.parent


def norm_expr(expr):
    return re.sub(r"\s+", "", expr or "")


def parse_opts(args, temperature, on_call=None):
    return {
        "temperature": temperature,
        "thinking": None if args.thinking == "default" else args.thinking,
        "effort": None if args.effort == "default" else args.effort,
        "thinking_budget": args.thinking_budget,
        "attempts": 1,          # 稳定性测的是单次行为，不给重试
        "timeout": args.timeout,
        "on_call": on_call,
    }


def temp_label(t):
    """用于终端展示：None 表示不传 temperature，使用模型默认采样。"""
    return "模型默认" if t is None else str(t)


def budget_label(b):
    """用于终端展示：0 表示不限 token，请求不传 max_tokens。"""
    return "不限" if not b else str(b)


def temp_tag(t):
    """用于文件名。"""
    return "default" if t is None else str(t)


def parse_temps(raw):
    parts = [p.strip() for p in str(raw).replace("，", ",").split(",") if p.strip()]
    temps = []
    for p in parts:
        try:
            t = float(p)
        except ValueError:
            raise SystemExit(f"温度格式不对：{p}")
        if not 0 <= t <= 2:
            raise SystemExit(f"温度必须在 0~2 之间：{p}")
        temps.append(t)
    if not temps:
        raise SystemExit("至少给一个温度")
    return list(dict.fromkeys(temps))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="同一模型重复测同一套题的稳定性")
    p.add_argument("--model", default="", help="默认取 .env 的 LLM_MODEL")
    p.add_argument("--preset", default="quick8",
                   help="quick8 / budget6 / full10 / easy4 / custom")
    p.add_argument("--custom", default="", help="preset=custom 时的题目文本")
    p.add_argument("--reps", type=int, default=5, help="重复次数")
    p.add_argument("--temperature", default="1.0",
                   help="温度，可逗号分隔多个，如 0.2,0.7,1.0")
    p.add_argument("--budget", type=int, default=1024,
                   help="max_tokens；0=不限（请求不传 max_tokens）")
    p.add_argument("--thinking", default="default",
                   choices=["default", "enabled", "disabled"])
    p.add_argument("--effort", default="default",
                   choices=["default", "low", "medium", "high"])
    p.add_argument("--thinking-budget", type=int, default=None)
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--out-dir", default="outputs/stability_reports")
    args = p.parse_args()

    if args.reps < 2:
        raise SystemExit("--reps 至少为 2，否则无法判断稳定性")

    load_env()
    model = args.model.strip() or os.environ.get("LLM_MODEL", "").strip()
    if not model:
        raise SystemExit("没有模型：请传 --model 或在 .env 设置 LLM_MODEL")

    cfg = get_config(require_key=False)
    if not has_usable_key(resolve_endpoint(model, cfg).get("api_key")):
        raise SystemExit(f"❌ 模型 {model} 没有可用 API Key：请配置全局 ARK_API_KEY，"
                         f"或在 Web「接入设置」里给该模型单独填 Key。")
    questions = prepare_questions(args.preset, args.custom)
    temps = parse_temps(args.temperature)

    # 温度能力闸门：不可调温的模型不做温度对比，避免用 400 失败刷出无意义结果。
    cap = temperature_capability(model)
    if not cap["adjustable"]:
        locked = cap["locked_to"]
        if locked is None:
            if len(temps) > 1:
                raise SystemExit(
                    f"❌ {model} 不支持 temperature 参数，无法做温度对比；"
                    f"请只测一个温度，或换支持调温的模型。"
                )
            print(f"⚠ {model} 不支持 temperature 参数，本次不传该参数（使用模型默认采样）。")
            temps = [None]
        else:
            if len(temps) > 1:
                print(f"⚠ {model} 温度不可调（锁定 {locked}），已跳过温度对比，仅用 T={locked}。")
            elif any(abs(t - locked) > 1e-9 for t in temps):
                print(f"⚠ {model} 温度锁定 {locked}，已将 T={temps[0]} 调整为 T={locked}。")
            temps = [locked]

    total = len(questions) * args.reps * len(temps)

    out_dir = BASE_DIR / args.out_dir
    out_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    safe_model = re.sub(r"[^0-9A-Za-z._-]+", "_", model)
    detail_path = out_dir / f"stability_{safe_model}_sweep_{stamp}.jsonl"
    calls_path = detail_path.with_suffix(".calls.jsonl")
    calls_log = CallLogger(calls_path)
    run_tag = f"stability_{safe_model}_{stamp}"

    def log_call(rec):
        calls_log.write({"run_id": run_tag, **rec})

    print(f"模型：{model}")
    print(f"题集：{args.preset}（{len(questions)} 题）")
    print(f"重复：{args.reps} 次 × {len(temps)} 个温度 × 每题 1 次尝试，"
          f"共 {total} 个样本")
    print(f"温度：{', '.join(temp_label(t) for t in temps)}")
    print(f"参数：max_tokens={budget_label(args.budget)}，thinking={args.thinking}，"
          f"effort={args.effort}，并发 {args.workers}")
    print(f"明细：{detail_path}")
    print(f"调用日志：{calls_path}\n")

    results = []
    lock = __import__("threading").Lock()
    t0 = time.time()

    tasks = [(temp, rep, i, q)
             for temp in temps
             for rep in range(1, args.reps + 1)
             for i, q in enumerate(questions, 1)]

    def run_task(task):
        temp, rep, qi, q = task
        r = solve_one(cfg, model, args.budget, qi, q,
                      parse_opts(args, temp, on_call=log_call))
        r["rep"] = rep
        r["temperature"] = temp
        with lock:
            with detail_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            results.append(r)
            mark = {"ok": "对", "wrong": "错", "truncated": "截断",
                    "overrun": "超预算", "format": "格式", "error": "失败"}[r["status"]]
            print(f"[{len(results):>3}/{total}] T={temp_label(temp)} 第 {rep} 次 "
                  f"第 {qi} 题 {mark:<4} {r.get('expr') or '—'}  ({r['tokens']} token)")
        return r

    with ThreadPoolExecutor(max_workers=min(args.workers, total)) as pool:
        futs = [pool.submit(run_task, t) for t in tasks]
        for f in as_completed(futs):
            f.result()

    elapsed = round(time.time() - t0, 1)
    reports = []
    summary_paths = []

    for temp in temps:
        sub = [r for r in results if r["temperature"] == temp]
        sub_args = copy.copy(args)
        sub_args.temperature = temp
        report = build_report(model, sub_args, questions, sub, elapsed)
        report["detail_file"] = str(detail_path)
        report["calls_file"] = str(calls_path)
        report["temperature"] = temp
        path = out_dir / f"stability_{safe_model}_T{temp_tag(temp)}_{stamp}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        summary_paths.append(path)
        reports.append((temp, report))
        print_report(report)

    if len(reports) > 1:
        print_temperature_comparison(reports)
        comp = {
            "model": model,
            "config": {
                "preset": args.preset,
                "question_count": len(questions),
                "reps": args.reps,
                "max_tokens": args.budget,
                "thinking": args.thinking,
                "effort": args.effort,
                "thinking_budget": args.thinking_budget,
                "attempts_per_sample": 1,
                "temperatures": temps,
            },
            "by_temperature": [
                {
                    "temperature": temp,
                    "overall": rep["overall"],
                    "kinds": rep["kinds"],
                    "reps": rep["reps"],
                }
                for temp, rep in reports
            ],
            "questions": [
                {
                    "q_index": q["q_index"],
                    "numbers": q["numbers"],
                    "target": q["target"],
                    "by_temperature": {
                        str(temp): {
                            "ok": rep["questions"][q["q_index"] - 1]["ok"],
                            "samples": rep["questions"][q["q_index"] - 1]["samples"],
                            "kind": rep["questions"][q["q_index"] - 1]["kind"],
                        }
                        for temp, rep in reports
                    },
                }
                for q in reports[0][1]["questions"]
            ],
        }
        comp_path = out_dir / f"temperature_comparison_{safe_model}_{stamp}.json"
        comp_path.write_text(json.dumps(comp, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        print(f"\n温度对比已写入：{comp_path}")

    print("\n汇总文件：")
    for p in summary_paths:
        print(f"  {p}")
    print(f"\n调用日志：{calls_path}")
    calls_log.close()


def build_report(model, args, questions, results, elapsed):
    by_q = defaultdict(list)
    by_rep = defaultdict(list)
    for r in results:
        by_q[r["q_index"]].append(r)
        by_rep[r["rep"]].append(r)

    q_rows = []
    for qi, q in enumerate(questions, 1):
        items = sorted(by_q.get(qi, []), key=lambda x: x["rep"])
        n = len(items)
        ok = sum(1 for x in items if x["ok"])
        exprs = sorted({norm_expr(x["expr"]) for x in items if x["ok"]})
        statuses = Counter(x["status"] for x in items)
        comp = [x["completion_tokens"] for x in items]
        reasoning = [x["reasoning_tokens"] for x in items]

        trunc = statuses.get("truncated", 0)
        overrun = statuses.get("overrun", 0)
        budget_hit = trunc + overrun
        fmt = statuses.get("format", 0)
        errs = statuses.get("error", 0)
        if n == 0:
            kind = "无样本"
        elif ok == n and len(exprs) <= 1:
            kind = "完全稳定"
        elif ok == n:
            kind = "能力稳定，答案变化"
        elif budget_hit == n:
            kind = "预算不足，全部截断/超预算"
        elif budget_hit > 0 and ok > 0:
            kind = "预算边缘，截断/超预算干扰"
        elif ok == 0 and errs == n:
            kind = "稳定失败，调用异常"
        elif ok == 0 and fmt == n:
            kind = "稳定失败，格式违约"
        elif ok == 0:
            kind = "稳定失败"
        else:
            kind = "不稳定，时对时错"

        q_rows.append({
            "q_index": qi,
            "numbers": q["numbers"],
            "target": str(q["target"]),
            "note": q.get("note", ""),
            "samples": n,
            "ok": ok,
            "pass_rate": ok / n if n else 0,
            "kind": kind,
            "expressions": exprs,
            "expression_count": len(exprs),
            "statuses": dict(statuses),
            "completion_tokens": {
                "mean": round(statistics.mean(comp), 1) if comp else 0,
                "min": min(comp) if comp else 0,
                "max": max(comp) if comp else 0,
                "std": round(statistics.pstdev(comp), 1) if len(comp) > 1 else 0,
            },
            "reasoning_tokens_mean": round(statistics.mean(reasoning), 1)
            if reasoning else 0,
            "exprs_by_rep": {str(x["rep"]): (x["expr"] or "") for x in items},
            "statuses_by_rep": {str(x["rep"]): x["status"] for x in items},
        })

    rep_rows = []
    for rep in sorted(by_rep):
        items = by_rep[rep]
        solved = sum(1 for x in items if x["ok"])
        rep_rows.append({
            "rep": rep,
            "solved": solved,
            "total": len(items),
            "rate": solved / len(items) if items else 0,
            "tokens": sum(x["tokens"] for x in items),
            "completion_tokens": sum(x["completion_tokens"] for x in items),
            "reasoning_tokens": sum(x["reasoning_tokens"] for x in items),
        })

    samples = len(results)
    total_ok = sum(1 for x in results if x["ok"])
    overall_rate = total_ok / samples if samples else 0
    rep_rates = [x["rate"] for x in rep_rows]
    comp = [x["completion_tokens"] for x in results]
    reasoning = [x["reasoning_tokens"] for x in results]
    statuses = Counter(x["status"] for x in results)
    all_correct_q = sum(1 for row in q_rows if row["ok"] == row["samples"])
    any_pass_q = sum(1 for row in q_rows if row["ok"] > 0)
    kinds = Counter(row["kind"] for row in q_rows)

    return {
        "model": model,
        "config": {
            "preset": args.preset,
            "question_count": len(questions),
            "reps": args.reps,
            "temperature": args.temperature,
            "max_tokens": args.budget,
            "thinking": args.thinking,
            "effort": args.effort,
            "thinking_budget": args.thinking_budget,
            "attempts_per_sample": 1,
            "timeout": args.timeout,
            "workers": args.workers,
        },
        "overall": {
            "samples": samples,
            "solved": total_ok,
            "pass_rate": overall_rate,
            "questions_all_reps_correct": all_correct_q,
            "questions_any_rep_correct": any_pass_q,
            "question_count": len(questions),
            "rep_rate_min": min(rep_rates) if rep_rates else 0,
            "rep_rate_max": max(rep_rates) if rep_rates else 0,
            "rep_rate_mean": round(statistics.mean(rep_rates), 4) if rep_rates else 0,
            "rep_rate_std": round(statistics.pstdev(rep_rates), 4)
            if len(rep_rates) > 1 else 0,
            "statuses": dict(statuses),
            "completion_tokens": {
                "mean": round(statistics.mean(comp), 1) if comp else 0,
                "min": min(comp) if comp else 0,
                "max": max(comp) if comp else 0,
                "std": round(statistics.pstdev(comp), 1) if len(comp) > 1 else 0,
            },
            "reasoning_tokens_mean": round(statistics.mean(reasoning), 1)
            if reasoning else 0,
            "total_tokens": sum(x["tokens"] for x in results),
            "elapsed_seconds": elapsed,
        },
        "kinds": dict(kinds),
        "questions": q_rows,
        "reps": rep_rows,
    }


def print_report(rep):
    o = rep["overall"]
    print("\n" + "=" * 78)
    print("稳定性报告")
    print("=" * 78)
    print(f"模型 {rep['model']}")
    c = rep["config"]
    print(f"{c['question_count']} 题 × {c['reps']} 次 = {o['samples']} 样本，"
          f"T={temp_label(c['temperature'])}，max_tokens={budget_label(c['max_tokens'])}，"
          f"thinking={c['thinking']}")
    print(f"总通过：{o['solved']}/{o['samples']}（{o['pass_rate']:.1%}）")
    print(f"每次重复正确数：" + "，".join(
        f"{r['rep']}次 {r['solved']}/{r['total']}" for r in rep["reps"]))
    print(f"重复间波动：最低 {o['rep_rate_min']:.0%}，最高 {o['rep_rate_max']:.0%}，"
          f"标准差 {o['rep_rate_std']:.3f}")

    print("\n逐题：")
    print(f"{'题':<3}{'数字 → 目标':<24}{'通过':<9}{'类型':<20}{'答案数':<7}"
          f"{'输出 token 均值/范围'}")
    for q in rep["questions"]:
        nums = " ".join(map(str, q["numbers"])) + " → " + q["target"]
        t = q["completion_tokens"]
        print(f"{q['q_index']:<3}{nums:<24}{q['ok']}/{q['samples']:<5}"
              f"{q['kind']:<20}{q['expression_count']:<7}"
              f"{t['mean']}/{t['min']}~{t['max']}")

    print("\n稳定性归类：")
    for k, v in rep["kinds"].items():
        print(f"  {k}: {v} 题")
    print(f"\n完全稳定题目：{o['questions_all_reps_correct']}/{o['question_count']}；"
          f"至少有一次做对：{o['questions_any_rep_correct']}/{o['question_count']}")
    print(f"状态分布：{o['statuses']}")
    print(f"输出 token：均值 {o['completion_tokens']['mean']}，"
          f"范围 {o['completion_tokens']['min']}~{o['completion_tokens']['max']}，"
          f"标准差 {o['completion_tokens']['std']}")
    print(f"思考 token 均值：{o['reasoning_tokens_mean']}；"
          f"总 token：{o['total_tokens']:,}；耗时：{o['elapsed_seconds']} 秒")


def print_temperature_comparison(reports):
    print("\n" + "=" * 78)
    print("温度对比")
    print("=" * 78)
    for temp, rep in reports:
        o = rep["overall"]
        k = rep["kinds"]
        stable = k.get("完全稳定", 0) + k.get("能力稳定，答案变化", 0)
        mixed = sum(v for kk, v in k.items()
                    if kk.startswith("不稳定") or kk.startswith("预算边缘"))
        fail = sum(v for kk, v in k.items()
                   if kk.startswith("稳定失败") or kk.startswith("预算不足"))
        print(f"T={temp:<4} 通过 {o['solved']}/{o['samples']} "
              f"({o['pass_rate']:.1%})  "
              f"重复 {o['rep_rate_min']:.0%}~{o['rep_rate_max']:.0%} "
              f"(σ{o['rep_rate_std']:.3f})  "
              f"截断 {o['statuses'].get('truncated', 0)}  "
              f"超预算 {o['statuses'].get('overrun', 0)}  "
              f"完全稳定 {stable}/{o['question_count']}  "
              f"时对时错 {mixed}  稳定失败 {fail}")

    print("\n逐题通过次数（通过/样本）")
    header = "题  数字 → 目标".ljust(30)
    for temp, _ in reports:
        header += f"T={temp}".ljust(10)
    print(header)
    for q in reports[0][1]["questions"]:
        line = f"{q['q_index']}. " + " ".join(map(str, q["numbers"])) \
            + " → " + q["target"]
        line = line.ljust(30)
        for _, rep in reports:
            row = rep["questions"][q["q_index"] - 1]
            line += f"{row['ok']}/{row['samples']}".ljust(10)
        print(line)


if __name__ == "__main__":
    main()
