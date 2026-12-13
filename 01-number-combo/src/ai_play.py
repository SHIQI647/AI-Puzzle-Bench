# -*- coding: utf-8 -*-
"""
让大模型玩 24 点游戏：
  1. 随机生成（或手动指定）一组数字
  2. 先用本地求解器判断是否有解
  3. 让模型给出算式，严格校验：必须用完所有数字、运算符合法、结果等于目标
  4. 多轮尝试，报告模型战绩

用法：
  python ai_play.py                    # 随机一局
  python ai_play.py 3 8 8 3            # 指定数字
  python ai_play.py --rounds 5         # 连玩 5 局看战绩
  python ai_play.py -n 5 -t 36         # 5 个数算 36
"""

import argparse
import random
import sys
from fractions import Fraction

from grading import check_expression, extract_expression, grade_response
from number_game import solve_all, has_solution, random_numbers
from llm_request import chat, chat_detail, effective_max_tokens


# 规则与例题（Web 界面也直接读取这些常量，避免提示词和页面说明不一致）
# 注意：这些例题刻意避开 data/ 与 archive/ 里的题库，避免泄题；改例题前请先核对。
RULES_SUMMARY = (
    "每个给定数字必须且只能使用一次；只允许 + - * / 和圆括号；"
    "允许中间分数或负数；结果必须精确等于目标；确认无解时只回复「无解」；"
    "每次请求会附带输出 token 上限（含思考过程），超出上限判负。"
)

EXAMPLES = [
    {"numbers": "2 5 7", "target": "24", "answer": "2*(5+7)",
     "note": "先加后乘"},
    {"numbers": "4 4 7", "target": "24", "answer": "4*7-4",
     "note": "先乘后减"},
    {"numbers": "3 4 4 8", "target": "24", "answer": "8*(3+4-4)",
     "note": "同一数字先加后减抵消"},
    {"numbers": "4 4 10 10", "target": "24", "answer": "(10*10-4)/4",
     "note": "括号改变运算顺序"},
    {"numbers": "3 3 7 7", "target": "24", "answer": "7*(3+3/7)",
     "note": "允许中间分数"},
    {"numbers": "1 3 4 6", "target": "24", "answer": "6/(1-3/4)",
     "note": "分母本身是分数"},
    {"numbers": "1 1 1 1", "target": "24", "answer": "无解",
     "note": "确认无解时只回复「无解」"},
]

ERROR_EXAMPLES = [
    {"wrong": "2*(5+7)=24", "reason": "不能带等号和结果"},
    {"wrong": "2*7", "reason": "数字 5 没用上"},
    {"wrong": "5*5-2+7", "reason": "数字 5 被用了两次，每个数字只能使用一次"},
    {"wrong": "2*5+7", "reason": "结果是 17，不等于 24"},
]

_EXAMPLES_TEXT = "".join(
    f"- 数字 {e['numbers']}，目标 {e['target']} → {e['answer']}（{e['note']}）\n"
    for e in EXAMPLES
)
_ERROR_TEXT = "".join(
    f"- {e['wrong']}（错误：{e['reason']}）\n" for e in ERROR_EXAMPLES
)

SYSTEM_PROMPT = (
    "你是24点游戏求解器。给定若干数字和一个目标值，请构造一个算式使其结果精确等于目标。\n"
    "规则（逐条理解）：\n"
    "1. 数字：给定的每个数字必须且只能使用一次；数字不可拆分、不可重复使用。\n"
    "2. 运算：只允许 + - * / 四种运算符和圆括号 ( )，以及必要的空格；"
    "仅使用二元运算，不得直接给数字加正负号。禁止使用 ^、√、!、%、÷、×、小数、数字拼接等其它写法。\n"
    "3. 中间值：允许使用中间分数或负数（如 3/7、1-3/4），只要最终结果精确等于目标。\n"
    "4. 精确：目标必须精确等于，不允许约等于、四舍五入或近似值。\n"
    "5. token 预算：用户消息会给出本次输出 token 上限（未设置时会明确说明）；"
    "思考内容和最终答复都计入该上限。"
    "请合理分配思考量，确保最终算式能在预算内完整输出；超出上限会被判为超预算失败。\n"
    "无解判断：\n"
    "- 如果认真尝试后确认这些数字无法通过上述运算得到目标，请只回复「无解」两个字；\n"
    "- 不要为了凑格式而编造算式，也不要用约等于冒充精确结果。\n"
    "参考例题（只用于理解规则，不要照抄；你只回答本题给出的数字）：\n"
    + _EXAMPLES_TEXT +
    "错误输出示例（不要这样写）：\n"
    + _ERROR_TEXT +
    "输出格式（严格遵守）：\n"
    "- 有解时：整个回复只能是一行算式本身，例如：2*(5+7)\n"
    "- 无解时：整个回复只能是「无解」两个字\n"
    "- 无论哪种情况，都禁止输出等号、结果、解释、思路、标注、单位或任何多余文字\n"
    "- 禁止使用 Markdown 代码块、列表、标题等格式\n"
    "- 算式中不要出现 = 号"
)


def build_prompt(numbers, target, max_tokens=None):
    nums = ", ".join(str(x) for x in numbers)
    if max_tokens:
        budget = (f"本次输出上限：{int(max_tokens)} token（含思考过程）。"
                  f"请控制思考长度，确保最终答案能在预算内完整输出；"
                  f"超出上限会被判为超预算失败。\n")
    else:
        budget = "本次未设置输出上限（由接口默认值决定）。\n"
    return (f"数字：{nums}\n目标：{target}\n"
            f"请给出一个算式，使结果精确等于 {target}。\n"
            f"{budget}"
            f"要求：每个给定数字各用一次，只允许 + - * / 和圆括号，"
            f"允许中间分数；有解时整个回复只输出一行算式本身，"
            f"不要输出等号、结果或解释；如果确认无解，只输出「无解」。")


def play_round(numbers, target, max_attempts=3, say=print, thinking=None, on_meta=None,
               max_tokens=None, model=None, timeout=180, max_retries=2,
               on_call=None):
    """进行一局。返回 (成功与否, 算式, 尝试次数)。
    say: 输出回调，UI 可传入界面写入函数；thinking: 深度思考开关，透传给 chat。
    on_meta(attempt, resp): 每次请求后回调响应详情（思考过程/token/结束原因，UI 展示用）。
    on_call(record): 每次模型调用后回调，用于追加调用日志。
    max_tokens: 限制单次输出 token 总量（含思考内容）。model: 本次使用的模型 ID。
    timeout: 单次 HTTP 请求读超时（秒），慢思考模型解难题时需调大。
    max_retries: 单次请求的网络重试次数。"""
    solvable = has_solution(numbers, target)
    say(f"数字: {numbers}  目标: {target}  "
        f"（本地求解器判定: {'有解' if solvable else '无解'}）")
    say("-" * 56)

    prompt_budget = effective_max_tokens(model, max_tokens)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_prompt(numbers, target, prompt_budget)},
    ]
    expr = None
    for attempt in range(1, max_attempts + 1):
        messages_snapshot = [dict(m) for m in messages]
        try:
            resp = chat_detail(messages, temperature=0.4, thinking=thinking,
                               max_tokens=max_tokens, model=model,
                               timeout=timeout, max_retries=max_retries)
        except Exception as e:
            if on_call:
                try:
                    on_call({
                        "type": "call", "attempt": attempt, "model": model,
                        "numbers": list(numbers), "target": str(target),
                        "request": {
                            "temperature": 0.4,
                            "max_tokens": int(prompt_budget) if prompt_budget else None,
                            "thinking": thinking, "timeout": timeout,
                            "max_retries": max_retries,
                        },
                        "messages": messages_snapshot,
                        "response": None, "error": str(e),
                    })
                except Exception:  # noqa: BLE001 日志失败不影响主流程
                    pass
            raise

        grade = grade_response(resp, numbers, target, prompt_budget)
        resp = {**resp, "check": grade, "effective_budget": prompt_budget}
        if on_call:
            try:
                on_call({
                    "check": grade, "parsed_expr": grade["expr"],
                    "type": "call", "attempt": attempt, "model": model,
                    "numbers": list(numbers), "target": str(target),
                    "request": {
                        "temperature": 0.4,
                        "max_tokens": int(prompt_budget) if prompt_budget else None,
                        "thinking": thinking, "timeout": timeout,
                        "max_retries": max_retries,
                    },
                    "messages": messages_snapshot,
                    "response": {
                        "content": resp.get("content") or "",
                        "reasoning": resp.get("reasoning") or "",
                        "usage": resp.get("usage") or {},
                        "finish_reason": resp.get("finish_reason") or "",
                    },
                    "error": None,
                })
            except Exception:  # noqa: BLE001
                pass

        if on_meta:
            on_meta(attempt, resp)
        reply = resp["content"]
        expr, ok, info = grade["expr"], grade["ok"], grade["info"]
        if ok:
            say(f"  第{attempt}次尝试: {expr}  ✅ = {info}")
            return True, expr, attempt
        say(f"  第{attempt}次尝试: {expr}  ❌ {info}")
        if grade["status"] in ("overrun", "truncated"):
            return False, expr, attempt
        # 把错误反馈给模型再试
        messages.append({"role": "assistant", "content": expr or reply})
        if expr == "无解":
            feedback = ("本题实际有解，请再认真尝试构造一个算式；"
                        "如果确实无解仍然只回复「无解」。")
        else:
            feedback = f"这个算式不对: {info}。请换一个不同的算式。"
        messages.append({"role": "user",
                         "content": feedback +
                                    "记住：有解时整个回复只输出一行算式本身，"
                                    "无解时只输出「无解」，不要输出等号、结果或解释。"})
    return False, expr, max_attempts


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="让大模型玩24点游戏",
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("numbers", nargs="*", type=int, help="直接给定的数字；不给则随机生成")
    p.add_argument("-n", "--count", type=int, default=4, help="随机生成的数字个数")
    p.add_argument("-r", "--range", dest="rng", default="1-12", help="随机数字范围")
    p.add_argument("-t", "--target", default="24", help="目标数字")
    p.add_argument("--rounds", type=int, default=1, help="连续玩几局")
    p.add_argument("--max-attempts", type=int, default=3, help="每局最多尝试次数")
    p.add_argument("--seed", type=int, default=None, help="随机种子（可复现）")
    args = p.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    lo, hi = map(int, args.rng.split("-"))
    wins = 0
    solvable_rounds = 0

    for rd in range(1, args.rounds + 1):
        numbers = args.numbers if args.numbers else random_numbers(args.count, lo, hi)
        if args.rounds > 1:
            print(f"\n{'='*56}\n第 {rd}/{args.rounds} 局")
        try:
            ok, expr, _ = play_round(numbers, args.target, args.max_attempts)
        except RuntimeError as e:
            print(f"❌ {e}")
            return
        if has_solution(numbers, args.target):
            solvable_rounds += 1
            wins += ok
        if args.numbers:
            break  # 指定数字时只玩一局

    if args.rounds > 1:
        print(f"\n{'='*56}")
        print(f"战绩: 有解局面 {wins}/{solvable_rounds} 做出"
              f"（无解局面不计入，模型若声称做出会判失败）")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
