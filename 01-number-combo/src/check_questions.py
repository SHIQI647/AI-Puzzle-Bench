# -*- coding: utf-8 -*-
"""
题库体检：用本地求解器穷举每一道题，确认有解、解数与备注是否一致。

用法：
  uv run python check_questions.py
输出：
  outputs/question_audit.json  逐题结果（解数、示例解、备注一致性）
"""

import json
import re
import sys
import time
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from grading import check_expression
from question_bank import question_key
from number_game import solve_all

BASE_DIR = Path(__file__).resolve().parent.parent
PRESETS_FILE = BASE_DIR / "data" / "probe_questions.json"
BANK_FILE = BASE_DIR / "data" / "question_bank.json"
OUT_FILE = BASE_DIR / "outputs" / "question_audit.json"

NOTE_COUNT = re.compile(r"仅\s*(\d+)\s*种解")


def load_all():
    """返回 {key: [{source, numbers, target, note}]}，相同题去重但保留来源。"""
    items = []
    presets = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    for key, p in presets.items():
        for q in p.get("questions", []):
            items.append({"source": f"preset:{key}", "numbers": q["numbers"],
                          "target": str(q["target"]), "note": q.get("note", "")})
    bank = json.loads(BANK_FILE.read_text(encoding="utf-8"))
    for q in bank.get("questions", []):
        items.append({"source": "question_bank.json", "numbers": q["numbers"],
                      "target": str(q["target"]), "note": q.get("note", "")})
    return items


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    items = load_all()

    # 按 (数字, 目标) 去重，合并来源
    grouped = {}
    for it in items:
        key = question_key(it)
        g = grouped.setdefault(key, {"numbers": it["numbers"],
                                     "target": it["target"],
                                     "sources": [], "notes": []})
        g["sources"].append(it["source"])
        if it["note"]:
            g["notes"].append(it["note"])

    records = []
    print(f"共 {len(items)} 条题记录，去重后 {len(grouped)} 道。\n")
    print(f"{'#':<3}{'数字 → 目标':<28}{'解数':<6}{'备注声称':<12}"
          f"{'一致':<6}{'耗时':<7}示例解")
    print("-" * 110)

    for i, (key, g) in enumerate(grouped.items(), 1):
        numbers = g["numbers"]
        target = Fraction(g["target"])
        t0 = time.time()
        solutions = solve_all(numbers, target)
        secs = time.time() - t0
        count = len(solutions)
        solvable = count > 0
        note = " / ".join(sorted(set(g["notes"])))
        claimed = None
        for n in g["notes"]:
            m = NOTE_COUNT.search(n)
            if m:
                claimed = int(m.group(1))
                break
        match = "—" if claimed is None else ("✅" if claimed == count else "❌")
        visible = list(dict.fromkeys(s.fmt() for s in solutions))
        for expr in visible:
            if not check_expression(expr, numbers, target)[0]:
                raise ValueError(f"第 {i} 题的输出未通过严格验算 {expr}")
        sample = "，".join(visible[:3])
        if len(visible) > 3:
            sample += f" …(+{len(visible) - 3})"

        nums = " ".join(map(str, numbers)) + " → " + g["target"]
        print(f"{i:<3}{nums:<28}{count:<6}{(claimed if claimed is not None else '—'):<12}"
              f"{match:<6}{secs:>5.2f}s  {sample}")

        records.append({
            "numbers": numbers,
            "target": g["target"],
            "sources": sorted(set(g["sources"])),
            "note": note,
            "claimed_solution_count": claimed,
            "solution_count": count,
            "display_count": len(visible),
            "count_matches_note": None if claimed is None else claimed == count,
            "solvable": solvable,
            "seconds": round(secs, 2),
            "solutions": visible,
            "sample_solutions": visible[:5],
        })

    unsolvable = [r for r in records if not r["solvable"]]
    mismatches = [r for r in records if r["count_matches_note"] is False]

    print("\n" + "=" * 110)
    print(f"有解题：{sum(1 for r in records if r['solvable'])}/{len(records)}")
    print(f"备注解数不一致：{len(mismatches)} 道")
    for r in mismatches:
        print(f"  {' '.join(map(str, r['numbers']))} → {r['target']}："
              f"备注 {r['claimed_solution_count']}，实际 {r['solution_count']}")
    if unsolvable:
        print("无解题：")
        for r in unsolvable:
            print(f"  {' '.join(map(str, r['numbers']))} → {r['target']}")

    OUT_FILE.write_text(json.dumps({
        "total_records": len(items),
        "unique_questions": len(records),
        "all_solvable": not unsolvable,
        "mismatch_count": len(mismatches),
        "questions": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n审计结果已写入：{OUT_FILE}")


if __name__ == "__main__":
    main()
