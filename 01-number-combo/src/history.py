"""从 Web 快测的本地明细重算可比成绩，不改写旧报告。"""
import json
from bench_core import summarize

FIELDS = ("model", "budget", "q_index", "numbers", "target", "status", "tokens",
          "completion_tokens", "usage_estimated", "attempts", "expr", "param_unsupported")
SETTINGS = ("preset", "temperature", "thinking", "effort", "thinking_budget",
            "attempts", "grading_version")


def _read_rows(path):
    rows = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            obj = json.loads(line)
            r = {k: obj[k] for k in FIELDS if k in obj}
            r["budget"] = int(r["budget"])
            r["expr"] = str(r.get("expr") or "")[:160]
            rows.append(r)
    return rows


def _curve_points(rows, models, source, points):
    """每个档位优先使用当前批次，其次使用最近一次相同配置的完整同题样本。"""
    by_pair = {}
    blocked = {r["model"] for r in rows if r.get("param_unsupported")}
    for r in rows:
        if r["model"] in blocked or r["model"] not in models or r["status"] in ("error", "aborted"):
            continue
        pair = r["model"], r["budget"]
        by_pair.setdefault(pair, {}).setdefault(r["q_index"], r)
    for (model, budget), attempts in by_pair.items():
        signature = models[model]
        if not signature or not all(
                i in attempts and (attempts[i]["numbers"], attempts[i]["target"]) == q
                for i, q in signature.items()):
            continue
        n = len(signature)
        solved = sum(attempts[i]["status"] == "ok" for i in signature)
        points[model].setdefault(budget, dict(budget=budget, solved=solved, total=n,
                                              source=source, rate=solved / n))


def history_data(directory, run=None):
    catalog = {}
    for path in sorted(directory.glob("run_*.summary.json"), reverse=True):
        stem = path.name.removesuffix(".summary.json")
        detail = directory / (stem + ".jsonl")
        try:
            if not detail.is_file() or not detail.stat().st_size:
                continue
            doc = json.loads(path.read_text(encoding="utf-8"))
            cfg = doc["config"]
            meta = dict(id=stem, status=doc["status"], models=len(cfg["models"]),
                        budgets=cfg["budgets"], **{k: cfg.get(k) for k in SETTINGS})
            catalog[stem] = (meta, detail, doc.get("system_prompt"))
        except (ValueError, KeyError, TypeError, OSError):
            continue
    if not run:
        return {"runs": [entry[0] for entry in catalog.values()]}
    meta, path, prompt = catalog[run]
    rows = _read_rows(path)
    blocks = summarize(rows)
    # 曲线只取本次各档位的共同题，排除模型和档位间题量差异。
    reference = {}
    for block in blocks:
        for r in block["rows"]:
            reference.setdefault(r["model"], []).append(set(block["common_questions"]))
    signatures = {}
    for model, groups in reference.items():
        indices = set.intersection(*groups)
        signatures[model] = {r["q_index"]: (r["numbers"], r["target"]) for r in rows
                             if r["model"] == model and r["q_index"] in indices}
    points = {m: {} for m in signatures}
    _curve_points(rows, signatures, run, points)
    for name, (other, path, other_prompt) in catalog.items():
        if name == run or prompt != other_prompt or any(
                other[k] != meta[k] for k in SETTINGS):
            continue
        try:
            _curve_points(_read_rows(path), signatures, name, points)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return dict(meta=meta, results=rows, summary=blocks,
                curves={k: list(v.values()) for k, v in points.items()})
