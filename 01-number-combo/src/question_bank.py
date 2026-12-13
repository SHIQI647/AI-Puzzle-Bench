# -*- coding: utf-8 -*-
"""
题库管理：24 点题目集合的增删、导入导出与持久化。

题库文件为 data/question_bank.json，格式：
{
  "questions": [
    {"numbers": [3, 8, 8, 3], "target": "24", "note": "经典难题(可选)"},
    ...
  ]
}
target 用字符串存储，兼容分数目标（如 "1/2"）。
"""

import json
from pathlib import Path
from fractions import Fraction

from number_game import has_solution, random_numbers

BANK_FILE = Path(__file__).resolve().parent.parent / "data" / "question_bank.json"


def question_key(q):
    return tuple(sorted(q["numbers"])), Fraction(str(q["target"]))


def load_bank(path=BANK_FILE):
    """读取题库，返回题目 list（文件不存在或损坏时返回空列表）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        questions = data.get("questions", [])
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        return []
    return [q for q in (normalize_question(x) for x in questions) if q]


def save_bank(questions, path=BANK_FILE):
    Path(path).write_text(
        json.dumps({"questions": questions}, ensure_ascii=False, indent=2),
        encoding="utf-8")


def normalize_question(raw):
    """校验并规范化一道题：返回 {"numbers", "target", "note"}；非法时返回 None。"""
    if not isinstance(raw, dict):
        return None
    try:
        numbers = [int(x) for x in raw["numbers"]]
        target = str(raw["target"]).strip()
        Fraction(target)  # 目标必须可解析为分数
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    if not numbers:
        return None
    return {"numbers": numbers, "target": target,
            "note": str(raw.get("note", "") or "")}


def add_question(questions, raw_numbers, raw_target, note=""):
    """添加一道题。返回 (成功与否, 提示信息)。numbers 可接受 '3 8 8 3' 或 '3,8,8,3'。"""
    if isinstance(raw_numbers, str):
        parts = raw_numbers.replace("，", ",").replace(",", " ").split()
    else:
        parts = raw_numbers
    try:
        numbers = [int(x) for x in parts]
    except (TypeError, ValueError):
        return False, "数字格式无效（示例：3 8 8 3）"
    if len(numbers) < 2:
        return False, "至少需要 2 个数字"
    try:
        Fraction(str(raw_target).strip())
    except Exception:
        return False, f"目标值无效：{raw_target!r}"
    q = {"numbers": numbers, "target": str(raw_target).strip(), "note": note}
    if any(question_key(q) == question_key(old) for old in questions):
        return False, "该题已存在于题库中"
    questions.append(q)
    return True, f"已添加：{question_text(q)}"


def remove_question(questions, index):
    if 0 <= index < len(questions):
        removed = questions.pop(index)
        return True, f"已删除：{question_text(removed)}"
    return False, "索引无效"


def question_text(q):
    """题目的一行展示文本。"""
    nums = " ".join(str(x) for x in q["numbers"])
    note = f"  （{q['note']}）" if q.get("note") else ""
    return f"{nums} → {q['target']}{note}"


def random_questions(count, n_numbers, rng, target, existing=()):
    """随机生成 count 道有解的题（拒绝采样），追加返回新题列表。"""
    lo, hi = map(int, rng.split("-"))
    seen = {question_key(q) for q in existing}
    made = []
    for _ in range(count):
        for _attempt in range(300):
            numbers = random_numbers(n_numbers, lo, hi)
            key = tuple(sorted(numbers)), Fraction(target)
            if key not in seen and has_solution(numbers, key[1]):
                seen.add(key)
                made.append({"numbers": numbers, "target": str(target), "note": ""})
                break
        else:
            break  # 该范围内很难找到有解组合时尽早放弃
    return made


def export_bank(questions, path):
    """导出题库为 JSON 文件（与题库文件同格式，可直接再导入）。"""
    Path(path).write_text(
        json.dumps({"questions": questions}, ensure_ascii=False, indent=2),
        encoding="utf-8")


def import_bank(path, questions):
    """从 JSON 文件导入题目，逐题校验，去重。返回 (新增数量, 总数量, 错误提示)。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    raw_list = data.get("questions", data) if isinstance(data, dict) else data
    seen = {question_key(q) for q in questions}
    added, skipped = 0, 0
    for raw in raw_list:
        q = normalize_question(raw)
        if q is None or question_key(q) in seen:
            skipped += 1
            continue
        seen.add(question_key(q))
        questions.append(q)
        added += 1
    return added, len(questions), (f"{skipped} 题无效或重复被跳过" if skipped else "")
