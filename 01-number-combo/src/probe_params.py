# -*- coding: utf-8 -*-
"""
参数能力探测：逐个模型、逐个请求参数发一次极小请求，记录接口是否接受。

目的：回答「.env 里的模型能不能自由调 thinking / 思考强度 / temperature，
还有哪些参数可用」。200 只代表接口接受，不代表参数真正生效；
thinking 类参数额外通过 reasoning_content / reasoning_tokens 判断是否生效。

用法：
  uv run python probe_params.py
  uv run python probe_params.py --workers 3 --timeout 120
结果：outputs/params_probe.jsonl（每行一条，边跑边落盘）
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

from llm_request import unique_models
from llm_request import get_config, resolve_endpoint

OUT = Path(__file__).resolve().parent.parent / "outputs" / "params_probe.jsonl"

# (键, 说明, 附加 payload)
VARIANTS = [
    ("baseline", "无额外参数", {}),
    ("temperature", "temperature=0.8", {"temperature": 0.8}),
    ("thinking_on", "thinking.type=enabled", {"thinking": {"type": "enabled"}}),
    ("thinking_off", "thinking.type=disabled", {"thinking": {"type": "disabled"}}),
    ("thinking_budget", "thinking.type=enabled + budget_tokens=512",
     {"thinking": {"type": "enabled", "budget_tokens": 512}}),
    ("reasoning_effort", "reasoning_effort=high", {"reasoning_effort": "high"}),
    ("top_p", "top_p=0.9", {"top_p": 0.9}),
    ("stop", 'stop=["END"]', {"stop": ["END"]}),
    ("seed", "seed=42", {"seed": 42}),
    ("presence_penalty", "presence_penalty=0.1", {"presence_penalty": 0.1}),
    ("frequency_penalty", "frequency_penalty=0.1", {"frequency_penalty": 0.1}),
    ("response_format", 'response_format={"type":"json_object"}',
     {"response_format": {"type": "json_object"}}),
    ("logprobs", "logprobs=true, top_logprobs=3",
     {"logprobs": True, "top_logprobs": 3}),
]


def probe_one(model, key, desc, extra, cfg, timeout):
    cfg = resolve_endpoint(model, cfg)
    url = f"{cfg['base_url']}/chat/completions"
    headers = {"Authorization": f"Bearer {cfg['api_key']}",
               "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "1+1=? 只回答数字"}],
        "max_tokens": 64,
    }
    payload.update(extra)
    t0 = time.time()
    status, detail, reasoning_tokens, has_reasoning = None, "", 0, False
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        status = resp.status_code
        if status == 200:
            data = resp.json()
            msg = data["choices"][0].get("message", {})
            has_reasoning = bool(msg.get("reasoning_content"))
            usage = data.get("usage") or {}
            reasoning_tokens = (usage.get("completion_tokens_details") or {}) \
                .get("reasoning_tokens", 0) or 0
            detail = "ok"
        else:
            body = resp.text[:240].replace("\n", " ")
            detail = body
    except Exception as e:  # noqa: BLE001
        detail = f"EXC {type(e).__name__}: {e}"
    return {
        "model": model, "param": key, "desc": desc,
        "status": status, "detail": detail,
        "reasoning_content": has_reasoning,
        "reasoning_tokens": reasoning_tokens,
        "seconds": round(time.time() - t0, 1),
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser()
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--models", default="", help="逗号分隔；默认读 .env 的 LLM_MODELS")
    args = p.parse_args()

    cfg = get_config(require_key=False)
    raw = args.models.strip() or __import__("os").environ.get("LLM_MODELS", "")
    models = [m.strip() for m in raw.split(",") if m.strip()]
    models = unique_models(models)
    if not models:
        sys.exit("没有模型：请在 .env 设置 LLM_MODELS")

    tasks = [(m, k, d, e) for m in models for (k, d, e) in VARIANTS]
    print(f"模型 {len(models)} 个 × 参数 {len(VARIANTS)} 个 = {len(tasks)} 请求\n")

    OUT.write_text("", encoding="utf-8")
    done, total = 0, len(tasks)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(probe_one, m, k, d, e, cfg, args.timeout):
                (m, k) for m, k, d, e in tasks}
        for fut in as_completed(futs):
            r = fut.result()
            done += 1
            # 边跑边落盘，进程被杀也不丢已完成的结果
            with OUT.open("a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            mark = "✅" if r["status"] == 200 else f"❌ {r['status']}"
            if r["status"] != 200:
                mark += f"  {r['detail'][:80]}"
            print(f"[{done}/{total}] {r['model']:<26} {r['param']:<18} {mark}")

    # 汇总矩阵
    recs = {}
    for line in OUT.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        recs[(r["model"], r["param"])] = r
    print("\n" + "=" * 78)
    print("参数接受矩阵（✅=200；❌=拒绝；R=返回了思考内容）")
    print("=" * 78)
    cols = [k for k, _, _ in VARIANTS]
    print(f"{'model':<26}" + "".join(f"{c[:9]:<11}" for c in cols))
    for m in models:
        cells = []
        for c in cols:
            r = recs.get((m, c))
            if not r:
                cells.append("—")
            elif r["status"] != 200:
                cells.append("❌")
            elif r["reasoning_content"] or r["reasoning_tokens"]:
                cells.append("✅R")
            else:
                cells.append("✅")
        print(f"{m:<26}" + "".join(f"{x:<11}" for x in cells))
    print(f"\n结果已写入 {OUT}")


if __name__ == "__main__":
    main()
