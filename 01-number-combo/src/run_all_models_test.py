# -*- coding: utf-8 -*-
"""
一键全模型批量测试：题库全部题目 × .env 中 LLM_MODELS 的全部模型，
跑完后在 outputs/reports/ 目录生成 HTML + PDF 报告（含 token 使用与正确率）。

用法（在项目根目录执行）：
  python src/run_all_models_test.py                # 默认每题最多尝试 3 次，并行 6 线程
  python src/run_all_models_test.py --attempts 2   # 自定义尝试次数
  python src/run_all_models_test.py --workers 4    # 自定义并行数
  python src/run_all_models_test.py --sequential   # 顺序执行（不并行）
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from call_log import CallLogger
from llm_request import unique_models
from llm_request import load_env
from question_bank import load_bank, question_text
from batch_test import run_batch, summarize
from report import make_report


def load_models():
    """读取 .env 的 LLM_MODELS（逗号/分号分隔）作为参测模型列表。"""
    loaded = load_env()
    raw = (loaded.get("LLM_MODELS") or os.environ.get("LLM_MODELS") or "").strip()
    models = [m.strip() for m in re.split(r"[,，;；]", raw) if m.strip()]
    if not models:
        sys.exit("❌ .env 未配置 LLM_MODELS 模型列表")
    return unique_models(models)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="全模型 24 点批量测试")
    p.add_argument("--attempts", type=int, default=3, help="每题最多尝试次数")
    p.add_argument("--workers", type=int, default=6, help="并行线程数")
    p.add_argument("--sequential", action="store_true", help="顺序执行（不并行）")
    args = p.parse_args()

    models = load_models()
    questions = load_bank()
    if not questions:
        sys.exit("❌ 题库为空（question_bank.json）")

    print(f"模型 {len(models)} 个: {', '.join(models)}")
    print(f"题目 {len(questions)} 道:")
    for i, q in enumerate(questions, 1):
        print(f"  {i}. {question_text(q)}  [{len(q['numbers'])}个数]")
    total = len(models) * len(questions)
    print(f"共 {total} 个 (模型, 题目) 组合，每题最多尝试 {args.attempts} 次")
    print("=" * 60)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    log_dir = Path(__file__).resolve().parent.parent / "outputs" / "logs"
    calls_path = log_dir / f"calls_{stamp}.jsonl"
    results_path = log_dir / f"results_{stamp}.jsonl"
    run_tag = f"batch_{stamp}"
    calls_log = CallLogger(calls_path)
    results_log = CallLogger(results_path)

    def log_call(rec):
        calls_log.write({"run_id": run_tag, **rec})

    def progress(done, tot, r):
        mark = "✅" if r["ok"] else ("⚠" if r["error"] else "❌")
        extra = f"  错误: {r['error'][:60]}" if r["error"] else ""
        print(f"[{done}/{tot}] {mark} {r['model']} · 第{r['q_index']}题 "
              f"{' '.join(map(str, r['numbers']))} → {r['target']} "
              f"({r['attempts']}次/{r['tokens']}tok){extra}",
              flush=True)
        # 每完成一个组合立刻落盘，进程被杀也不丢已完成结果
        results_log.write({"run_id": run_tag, "type": "result", **r})

    try:
        results = run_batch(questions, models,
                            parallel=not args.sequential and total > 1,
                            max_workers=args.workers, max_attempts=args.attempts,
                            progress=progress, on_call=log_call)
    except ValueError as e:
        sys.exit(f"❌ {e}")

    meta = {
        "题目数": len(questions), "模型数": len(models),
        "每题尝试次数": args.attempts,
        "模式": "顺序" if args.sequential else f"并行×{args.workers}",
    }
    html_path, pdf_path = make_report(results, meta=meta)

    # 原始结果持久化为 JSON（与报告同名），便于事后单题重测后重生成报告
    json_path = html_path.with_suffix(".json")
    json_path.write_text(json.dumps({"meta": meta, "results": results},
                                    ensure_ascii=False, indent=1),
                         encoding="utf-8")

    print("=" * 60)
    print(f"{'排名':<4}{'模型':<26}{'正确率':>8}{'做出':>8}{'平均尝试':>10}{'总Token':>10}")
    for rank, s in enumerate(summarize(results), 1):
        print(f"{s['rank'] or '—':<5}{s['model']:<26}{s['rate']:>8.0%}"
              f"{s['solved']:>4}/{s['total']:<3}{s['avg_attempts']:>9.1f}"
              f"{s['all_tokens']:>10,}")
    print("=" * 60)
    print(f"📄 HTML 报告: {html_path}")
    print(f"📄 PDF  报告: {pdf_path}")
    print(f"📄 原始结果: {json_path}")
    print(f"📄 调用日志: {calls_path}")
    print(f"📄 结果明细: {results_path}")
    calls_log.close()
    results_log.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
