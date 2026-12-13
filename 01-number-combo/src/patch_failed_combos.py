# -*- coding: utf-8 -*-
"""
修补测试结果：只重测某次报告中因网络错误（error 非空）失败的 (模型, 题目) 组合，
用更大的超时重跑后修补结果，重新生成 HTML + PDF + JSON 报告。

用法（在项目根目录执行）：
  python src/patch_failed_combos.py                               # 自动取 outputs/reports/ 最新的 .json
  python src/patch_failed_combos.py outputs/reports/report_xxx.json  # 指定结果文件
  python src/patch_failed_combos.py --timeout 600                 # 单请求读超时（秒）
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from batch_test import run_one, summarize
from call_log import CallLogger
from report import make_report, REPORT_DIR


def latest_json():
    files = sorted(REPORT_DIR.glob("report_*.json"))
    if not files:
        sys.exit("❌ outputs/reports/ 下没有结果 JSON，请先跑 run_all_models_test.py")
    return files[-1]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="重测网络失败组合并修补报告")
    p.add_argument("source", nargs="?", help="结果 JSON 路径（默认取最新）")
    p.add_argument("--timeout", type=int, default=600, help="单次请求读超时（秒）")
    p.add_argument("--workers", type=int, default=6, help="并行线程数")
    p.add_argument("--attempts", type=int, default=3, help="每题最多尝试次数")
    args = p.parse_args()

    src = Path(args.source) if args.source else latest_json()
    data = json.loads(src.read_text(encoding="utf-8"))
    results, meta = data["results"], data["meta"]

    bad = [i for i, r in enumerate(results) if r["error"]]
    if not bad:
        print("✅ 没有网络失败的组合，无需修补")
        return
    print(f"来源: {src.name}")
    print(f"待重测 {len(bad)} 个组合（单请求超时 {args.timeout}s，不做网络重试）:")
    for i in bad:
        r = results[i]
        print(f"  {r['model']} · 第{r['q_index']}题 "
              f"{' '.join(map(str, r['numbers']))} -> {r['target']}")
    print("=" * 60)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    log_dir = Path(__file__).resolve().parent.parent / "outputs" / "logs"
    calls_path = log_dir / f"patch_calls_{stamp}.jsonl"
    calls_log = CallLogger(calls_path)
    run_tag = f"patch_{stamp}"

    def log_call(rec):
        calls_log.write({"run_id": run_tag, **rec})

    done = 0

    def retest(i):
        r = results[i]
        new = run_one({"numbers": r["numbers"], "target": r["target"]}, r["model"],
                      max_attempts=args.attempts, timeout=args.timeout, max_retries=0,
                      on_call=log_call, q_index=r["q_index"])
        new["q_index"] = r["q_index"]
        return i, new

    with ThreadPoolExecutor(max_workers=min(args.workers, len(bad))) as pool:
        futures = [pool.submit(retest, i) for i in bad]
        for fut in as_completed(futures):
            i, new = fut.result()
            results[i] = new
            done += 1
            mark = "✅" if new["ok"] else ("⚠" if new["error"] else "❌")
            err = f"  错误: {new['error'][:60]}" if new["error"] else ""
            print(f"[{done}/{len(bad)}] {mark} {new['model']} · 第{new['q_index']}题 "
                  f"({new['attempts']}次/{new['tokens']}tok){err}",
                  flush=True)

    meta["修补"] = f"重测{len(bad)}个网络失败组合(单请求超时{args.timeout}s)"
    html_path, pdf_path = make_report(results, meta=meta)
    json_path = html_path.with_suffix(".json")
    json_path.write_text(json.dumps({"meta": meta, "results": results},
                                    ensure_ascii=False, indent=1), encoding="utf-8")

    print("=" * 60)
    for rank, s in enumerate(summarize(results), 1):
        print(f"{s['rank'] or '—':<3}{s['model']:<26}{s['rate']:>6.0%} {s['solved']}/{s['total']:<4}"
              f"尝试{s['avg_attempts']:>4.1f} {s['all_tokens']:>9,}tok 错误{s['errors']}")
    print("=" * 60)
    print(f"📄 HTML 报告: {html_path}")
    print(f"📄 PDF  报告: {pdf_path}")
    print(f"📄 原始结果: {json_path}")
    print(f"📄 调用日志: {calls_path}")
    calls_log.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
