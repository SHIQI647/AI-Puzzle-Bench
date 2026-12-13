# -*- coding: utf-8 -*-
"""
扫雷推理题库：生成并冻结题集。

题集：
  demo      规则演示，1 题（使用评测大纲里的示例，不计分）
  quick     快速摸底，默认 5 题
  standard  标准对比，默认 20 题

每道题保存题号、生成种子、完整盘面、标准答案和生成版本，
正式评测后可以按相同种子复现。

用法：
  uv run python src/minesweeper_bank.py            # 查看/生成默认题库
  uv run python src/minesweeper_bank.py --force    # 覆盖已有题库
  uv run python src/minesweeper_bank.py --quick 5 --standard 20
"""

import argparse
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path

import minesweeper as ms

BASE_DIR = Path(__file__).resolve().parent.parent
BANK_PATH = BASE_DIR / "data" / "minesweeper_questions.json"

BANK_VERSION = 1
SEED_BASE = 20261213

# 评测大纲里的示例：2 行 3 列；隐藏雷在 (1,1)，答案是 ? ? S S。
DEMO_CELLS = [
    [None, None, None],
    [1, 1, None],
]
DEMO_MINES = [
    [1, 0, 0],
    [0, 0, 0],
]


def demo_question():
    state = ms.build_state(
        DEMO_CELLS, hidden_mines=DEMO_MINES, seed=None, difficulty="demo",
        generation={"source": "outline_example"})
    return {
        "qid": "minesweeper-demo-01",
        "game": "minesweeper",
        "difficulty": "demo",
        "seed": None,
        "note": "规则演示：左下与中下的 1 已经满足，第三列两格必安全；"
                "前两格无法区分谁是雷。",
        "state": state,
    }


def _visible_key(state):
    """同一盘面（可见数字和未揭示格）视为同一道题，与隐藏雷无关。"""
    return (state["rows"], state["cols"],
            tuple(tuple(-1 if v is None else int(v) for v in row)
                  for row in state["cells"]))


def _strict_valid(state, difficulty):
    """题库只收符合难度分布、且 S/M/? 三类都合理的题。"""
    counts = state.get("counts") or {}
    if state.get("generation", {}).get("relaxed"):
        return False
    if counts.get(ms.S, 0) < 1 or counts.get(ms.M, 0) < 1:
        return False
    spec = ms.DIFFICULTY_SPECS[difficulty]
    if counts.get(ms.UNKNOWN, 0) < spec["min_ambiguous"]:
        return False
    total = sum(counts.values())
    if not spec["min_unknown"] <= total <= spec["max_unknown"]:
        return False
    det = (total - counts.get(ms.UNKNOWN, 0)) / total
    if not spec["min_determined"] <= det <= 1.0:
        return False
    if counts.get(ms.UNKNOWN, 0) / total > spec["max_ambiguous"]:
        return False
    if counts.get(ms.UNKNOWN, 0) / total < spec.get("min_ambiguous_ratio", 0.0):
        return False
    if spec.get("min_joint", 0) and not state.get("joint_inference"):
        return False
    return True


def validate_question(question):
    """重新求解，确认标准答案与盘面一致。"""
    state = question["state"]
    analysis = ms.analyze(state["cells"])
    if not analysis["valid"]:
        raise ValueError(f"{question['qid']} 不自洽：{analysis['reason']}")
    if analysis["answer"] != state["answer"]:
        raise ValueError(f"{question['qid']} 标准答案与重新求解结果不一致")
    if len(state["answer"]) != len(analysis["coordinates"]):
        raise ValueError(f"{question['qid']} 标准答案长度与问号格数量不一致")
    if any(v not in (ms.S, ms.M, ms.UNKNOWN) for v in state["answer"]):
        raise ValueError(f"{question['qid']} 标准答案含非法分类")
    if [list(p) for p in analysis["coordinates"]] != state["coordinates"]:
        raise ValueError(f"{question['qid']} 未揭示格顺序不一致")
    if state.get("hidden_mines"):
        rows, cols = state["rows"], state["cols"]
        for r in range(rows):
            for c in range(cols):
                if state["cells"][r][c] is not None:
                    expected = sum(1 for nr, nc in ms.neighbors(r, c, rows, cols)
                                   if state["hidden_mines"][nr][nc])
                    if state["cells"][r][c] != expected:
                        raise ValueError(
                            f"{question['qid']} 隐藏雷图与 ({r+1},{c+1}) 的数字矛盾")
    return True


def _difficulty_plan(count, kind):
    """按比例安排难度，尽量均衡。"""
    if kind == "quick":
        base = ["easy", "medium", "hard"]
        return [base[i % len(base)] for i in range(count)]
    # standard：25% 简单、40% 中等、35% 困难
    easy = round(count * 0.25)
    hard = round(count * 0.35)
    medium = count - easy - hard
    return (["easy"] * easy + ["medium"] * medium + ["hard"] * hard)


def build_questions(count, kind, seed_base=SEED_BASE, max_seed_tries=80,
                    seen=None):
    """生成一组不重复的题；同一 seed_base/kind/count 结果可复现。

    seen 可传入跨题集共享的盘面集合，避免 quick 与 standard 出现同一道题。
    """
    plan = _difficulty_plan(count, kind)
    questions = []
    seen = seen if seen is not None else set()
    for i, difficulty in enumerate(plan, 1):
        question = None
        for attempt in range(max_seed_tries):
            # 每个题位使用独立、确定的种子
            seed = seed_base + i * 10007 + attempt * 7919
            state = ms.generate(seed=seed, difficulty=difficulty)
            if not _strict_valid(state, difficulty):
                continue
            key = _visible_key(state)
            if key in seen:
                continue
            q = {
                "qid": f"minesweeper-{kind}-{i:02d}",
                "game": "minesweeper",
                "difficulty": difficulty,
                "seed": seed,
                "note": (f"{difficulty} · {state['rows']}×{state['cols']} · "
                         f"S{state['counts'][ms.S]}/M{state['counts'][ms.M]}"
                         f"/?{state['counts'][ms.UNKNOWN]}"),
                "state": state,
            }
            validate_question(q)
            question = q
            seen.add(key)
            break
        if question is None:
            raise RuntimeError(
                f"第 {i} 题（{difficulty}）在 {max_seed_tries} 个种子内没有生成合格题目")
        questions.append(question)
    return questions


def build_bank(quick_count=5, standard_count=20, seed_base=SEED_BASE):
    seen = set()
    quick = build_questions(quick_count, "quick", seed_base=seed_base + 1,
                            seen=seen)
    standard = build_questions(standard_count, "standard",
                              seed_base=seed_base + 2, seen=seen)
    return {
        "version": BANK_VERSION,
        "game": "minesweeper",
        "generator_version": ms.GENERATOR_VERSION,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seed_base": seed_base,
        "presets": {
            "demo": {
                "label": "规则演示 · 1 题",
                "note": "用评测大纲里的示例解释玩法和输出格式，不计入正式题库。",
                "questions": [demo_question()],
            },
            "quick": {
                "label": f"快速摸底 · {quick_count} 题",
                "note": "简单/中等/困难混合，用来观察难度和主要错误。",
                "questions": quick,
            },
            "standard": {
                "label": f"标准对比 · {standard_count} 题",
                "note": "按难度分布生成并冻结，正式评测使用。",
                "questions": standard,
            },
        },
    }


def save_bank(bank, path=BANK_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(bank, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    tmp.replace(path)
    return path


def load_bank(path=BANK_PATH):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"缺少扫雷题库 {path}；请先运行 uv run python src/minesweeper_bank.py")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("game") != "minesweeper":
        raise ValueError(f"{path} 不是扫雷题库")
    return data


def bank_summary(bank):
    rows = []
    for key, preset in bank.get("presets", {}).items():
        qs = preset.get("questions") or []
        diffs = Counter(q.get("difficulty", "?") for q in qs)
        cats = Counter()
        for q in qs:
            for cat, n in (q.get("state", {}).get("counts") or {}).items():
                cats[cat] += n
        rows.append({
            "preset": key,
            "label": preset.get("label", key),
            "count": len(qs),
            "difficulties": dict(diffs),
            "categories": dict(cats),
        })
    return rows


def _print_summary(bank):
    print(f"扫雷题库：{BANK_PATH}")
    print(f"版本 {bank.get('version')}，生成器 {bank.get('generator_version')}，"
          f"生成时间 {bank.get('generated_at')}")
    for row in bank_summary(bank):
        diffs = " ".join(f"{k}:{v}" for k, v in sorted(row["difficulties"].items()))
        cats = " ".join(f"{k}{v}" for k, v in sorted(row["categories"].items()))
        print(f"- {row['preset']:<9} {row['count']:>3} 题  [{diffs}]  {cats}")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="生成扫雷推理题库")
    p.add_argument("--quick", type=int, default=5, help="快速摸底题数")
    p.add_argument("--standard", type=int, default=20, help="标准对比题数")
    p.add_argument("--seed-base", type=int, default=SEED_BASE, help="种子基数")
    p.add_argument("--out", default=str(BANK_PATH), help="输出路径")
    p.add_argument("--force", action="store_true", help="覆盖已有题库")
    args = p.parse_args()

    out = Path(args.out)
    if out.exists() and not args.force:
        try:
            bank = load_bank(out)
            print("题库已存在（加 --force 可重新生成）：")
            _print_summary(bank)
            return
        except (ValueError, OSError):
            print("已有文件无法读取，将重新生成。")

    t0 = time.time()
    bank = build_bank(quick_count=args.quick,
                      standard_count=args.standard,
                      seed_base=args.seed_base)
    save_bank(bank, out)
    _print_summary(bank)
    print(f"已写入 {out}（{time.time() - t0:.1f}s）")


if __name__ == "__main__":
    main()