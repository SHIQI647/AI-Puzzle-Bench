"""单局、批量和 Web 共用的严格判题规则。"""
import ast
import operator
import re
from collections import Counter
from fractions import Fraction

from number_game import has_solution

OPS = {ast.Add: operator.add, ast.Sub: operator.sub,
       ast.Mult: operator.mul, ast.Div: operator.truediv}


def _math(text, numbers, target):
    if text == "无解":
        solved = has_solution(numbers, target)
        return True, not solved, "本题有解，不能回答无解" if solved else "无解"
    if not text or not re.fullmatch(r"[0-9 +*/()\t-]+", text):
        return False, None, "请只输出一行算式，不要等号、代码块或解释"
    if len(text) > 4096:
        return False, None, "算式过长"
    try:
        tree = ast.parse(text, mode="eval").body
        leaves = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and type(node.value) is int:
                leaves.append(node.value)
            elif type(node) not in OPS and not isinstance(node, ast.BinOp):
                return False, None, "只允许整数和二元四则运算"
    except (SyntaxError, ValueError, RecursionError):
        return False, None, "算式语法错误"
    if Counter(leaves) != Counter(numbers):
        return True, False, "给定的每个数字必须且只能使用一次"

    def value(node):
        if isinstance(node, ast.Constant):
            return Fraction(node.value)
        return OPS[type(node.op)](value(node.left), value(node.right))

    try:
        result = value(tree)
    except ZeroDivisionError:
        return True, False, "除以零"
    if result == Fraction(target):
        return True, True, result
    return True, False, f"计算结果为 {result}，不等于 {target}"


def extract_expression(text):
    """仅去掉首尾空白，保留原始符号和内部换行。"""
    return (text or "").strip()


def check_expression(expr, numbers, target):
    _, correct, info = _math(extract_expression(expr), numbers, target)
    return bool(correct), info


def grade_response(resp, numbers, target, budget):
    expr = extract_expression(resp.get("content"))
    fmt, correct, info = _math(expr, numbers, target)
    usage = resp.get("usage") or {}
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    # completion_tokens 通常已经包含思考消耗，不重复相加。
    output = max(usage.get("completion_tokens") or 0, reasoning or 0)
    limit = int(budget or 0)
    over = bool(limit and output > limit)
    truncated = resp.get("finish_reason") == "length"
    if truncated:
        status, info = "truncated", "输出已截断"
    elif over:
        status, info = "overrun", f"输出 {output} token，超过上限 {limit}"
    elif not fmt:
        status = "format"
    else:
        status = "ok" if correct else "wrong"
    return dict(status=status, ok=status == "ok", expr=expr, info=str(info),
                math_ok=correct, format_ok=fmt, truncated=truncated,
                budget_ok=None if not limit or (usage.get("completion_tokens") is None
                                                 and not over) else not over,
                budget_exceeded=over, answer_completion_tokens=output,
                overrun_tokens=output - limit if over else 0)
