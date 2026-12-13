# -*- coding: utf-8 -*-
"""
数字组合游戏（类似24点）求解器

功能：
  输入任意个数字（可指定，默认4个，在指定范围内随机生成，默认1-12），
  通过加减乘除（每种运算可指定是否启用，默认全部启用），
  列出所有能得到目标数字（可指定，默认24）的算式组合。

用法：
  python number_game.py                    # 交互模式
  python number_game.py -n 4 -r 1-12 -t 24
  python number_game.py 3 8 8 3            # 直接给定数字，算24
  python number_game.py -n 5 -t 36 --max-show 20
"""

import argparse
import random
import sys
from fractions import Fraction
from functools import lru_cache
from itertools import combinations

# ---------------------------------------------------------------
# 核心求解（表达式树 + 规范化去重）
# ---------------------------------------------------------------

class Node:
    __slots__ = ("op", "left", "right", "value", "prec", "text")

    def __init__(self, value=None, op=None, left=None, right=None):
        self.value = value
        self.op = op
        self.left = left
        self.right = right
        if op is None:
            self.prec = 2
            self.text = (str(value.numerator) if value.denominator == 1
                         else f"{value.numerator}/{value.denominator}")
        else:
            self.prec = 0 if op in "+-" else 1

    def fmt(self, parent_prec=0, is_right=False, parent_op=None):
        if self.op is None:
            return self.text
        s = (f"{self.left.fmt(self.prec)}{self.op}"
             f"{self.right.fmt(self.prec, True, self.op)}")
        needs_parens = self.prec < parent_prec
        if not needs_parens and self.prec == parent_prec and is_right:
            # 减法右侧的 +/−、除法右侧的 */÷ 必须加括号，否则结合顺序变了
            if parent_op == "-" and self.op in "+-":
                needs_parens = True
            elif parent_op == "/" and self.op in "*/":
                needs_parens = True
        return f"({s})" if needs_parens else s

    def _flatten_chain(self):
        """摊平同运算符的连续链：(a+b)+c -> [a, b, c]。
        返回的总是链中的操作数节点（不含自身），对 - / 等其他运算返回 [self]。"""
        if self.op not in "+*":
            return [self]
        parts = []
        parts += self.left._flatten_chain() if self.left.op == self.op else [self.left]
        parts += self.right._flatten_chain() if self.right.op == self.op else [self.right]
        return parts

    def norm_key(self):
        """规范化键：+/* 交换律+结合律合并（链摊平后排序）；减法/除法不合并。"""
        if self.op is None:
            return ("num", str(self.value))
        if self.op in "+*":
            parts = sorted(p.norm_key() for p in self._flatten_chain())
            return (self.op, tuple(parts))
        return (self.op, self.left.norm_key(), self.right.norm_key())


def solve_all(numbers, target, ops="+-*/", progress=None, max_solutions=0, *, distinct_text=False):
    """
    返回所有能得到 target 的算式（已按规范化键去重）。
    numbers: list of int/Fraction
    target: int/Fraction
    ops: 允许的运算符子串，如 '+-*/'
    progress: 可选回调 progress(explored_count)，每探索约 2 万个节点调用一次
    max_solutions: 最多找多少个解，达到后立即停止搜索（0=不限制，穷举到底）
    distinct_text: 界面和导出按可见文本额外去重，默认保留内部树计数
    返回: list[Node]（保序，先找到的先列出）
    """
    target = Fraction(target)
    results = []
    seen = set()
    displayed = set()
    ticks = 0
    limit = max_solutions if max_solutions and max_solutions > 0 else None

    class _Enough(Exception):
        pass

    def search(items):
        # items: list of (Node, Fraction)
        nonlocal ticks
        if limit is not None and len(results) >= limit:
            raise _Enough
        if len(items) == 1:
            node, val = items[0]
            if val == target:
                key = node.norm_key()
                if key not in seen:
                    seen.add(key)
                    if distinct_text:
                        text = node.fmt()
                        if text in displayed:
                            return
                        displayed.add(text)
                    results.append(node)
            return
        n = len(items)
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                # 对于交换律运算只取 i<j，避免重复
                (na, va), (nb, vb) = items[i], items[j]
                rest = [items[k] for k in range(n) if k != i and k != j]
                candidates = []
                if "+" in ops and i < j:
                    candidates.append((Node(op="+", left=na, right=nb), va + vb))
                if "*" in ops and i < j:
                    candidates.append((Node(op="*", left=na, right=nb), va * vb))
                if "-" in ops:
                    candidates.append((Node(op="-", left=na, right=nb), va - vb))
                if "/" in ops and vb != 0:
                    candidates.append((Node(op="/", left=na, right=nb), va / vb))
                for node, val in candidates:
                    ticks += 1
                    if progress and ticks % 20000 == 0:
                        progress(ticks)
                    search(rest + [(node, val)])

    start = [(Node(value=Fraction(x)), Fraction(x)) for x in numbers]
    try:
        search(start)
    except _Enough:
        pass  # 达到解法上限，提前结束
    return results


def has_solution(numbers, target, ops="+-*/"):
    """对子问题的数值多重集记忆化。缓存仅在本次求解中有效。"""
    target = Fraction(target)

    @lru_cache(maxsize=65536)
    def search(items):
        if len(items) <= 1:
            return bool(items) and items[0] == target
        pairs = set()
        for i, j in combinations(range(len(items)), 2):
            x, y = items[i], items[j]
            if (x, y) in pairs:
                continue
            pairs.add((x, y))
            rest = items[:i] + items[i+1:j] + items[j+1:]
            values = []
            if "+" in ops:
                values.append(x + y)
            if "*" in ops:
                values.append(x * y)
            if "-" in ops:
                values.extend((x - y, y - x))
            if "/" in ops:
                if y:
                    values.append(x / y)
                if x:
                    values.append(y / x)
            for value in dict.fromkeys(values):
                if search(tuple(sorted((*rest, value)))):
                    return True
        return False

    try:
        return search(tuple(sorted(map(Fraction, numbers))))
    finally:
        search.cache_clear()


# ---------------------------------------------------------------
# 随机生成与主程序
# ---------------------------------------------------------------

def random_numbers(count, lo, hi, unique=False):
    if unique:
        return random.sample(range(lo, hi + 1), count)
    return [random.randint(lo, hi) for _ in range(count)]


def parse_args():
    p = argparse.ArgumentParser(
        description="数字组合游戏求解器（类似24点）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("numbers", nargs="*",
                   help="直接给定的数字；不给则随机生成")
    p.add_argument("-n", "--count", type=int, default=4,
                   help="随机生成的数字个数")
    p.add_argument("-r", "--range", dest="rng", default="1-12",
                   help="随机数字的范围，如 1-12")
    p.add_argument("-t", "--target", default="24",
                   help="目标数字")
    p.add_argument("-o", "--ops", default="+-*/",
                   help="允许的运算符，子集如 '+-'")
    p.add_argument("--max-show", type=int, default=0,
                   help="最多显示多少个解，0=全部")
    p.add_argument("--output", metavar="FILE",
                   help="将全部解写入指定文本文件（不受 max-show 限制）")
    p.add_argument("--unique", action="store_true",
                   help="随机生成的数字互不重复")
    p.add_argument("--seed", type=int, default=None,
                   help="随机种子（可复现）")
    return p.parse_args()


def interactive():
    print("=" * 56)
    print("      数字组合游戏求解器（类似24点）")
    print("  通过 加减乘除 组合若干数字，得到目标数字")
    print("=" * 56)

    def ask(prompt, default):
        s = input(f"{prompt} (直接回车={default}): ").strip()
        return s if s else default

    nums_input = ask("请输入数字（空格分隔，如 3 8 8 3）", "随机生成")
    if nums_input == "随机生成":
        n = int(ask("生成几个数字", "4"))
        rng = ask("数字范围", "1-12")
        lo, hi = map(int, rng.split("-"))
        numbers = random_numbers(n, lo, hi)
        print(f"→ 随机生成数字: {numbers}")
    else:
        numbers = [int(x) for x in nums_input.split()]

    target = Fraction(ask("目标数字", "24"))
    return numbers, target


def main():
    # Windows 控制台默认 GBK，重配置为 UTF-8 以支持中文与特殊字符输出
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    if args.numbers:
        numbers = [int(x) for x in args.numbers]
    else:
        lo, hi = map(int, args.rng.split("-"))
        numbers = random_numbers(args.count, lo, hi, args.unique)
        print(f"随机生成数字: {numbers}")

    target = Fraction(args.target)

    print(f"数字: {numbers}")
    print(f"目标: {target}")
    print("-" * 56)

    solutions = solve_all(numbers, target, args.ops, distinct_text=True)

    if not solutions:
        print("❌ 无解：无法通过加减乘除得到目标数字。")
        return

    print(f"✅ 共找到 {len(solutions)} 条不同的显示算式:\n")
    limit = args.max_show if args.max_show > 0 else len(solutions)
    for i, node in enumerate(solutions[:limit], 1):
        print(f"  {i:4d}. {node.fmt()} = {target}")
    if len(solutions) > limit:
        print(f"  ...（其余 {len(solutions) - limit} 个解省略，可加 --max-show 0 全部显示）")

    # 全量导出到文件
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(f"数字: {numbers}\n")
            f.write(f"目标: {target}\n")
            f.write(f"允许运算符: {args.ops}\n")
            f.write(f"共 {len(solutions)} 条不同的显示算式\n")
            f.write("-" * 40 + "\n")
            for i, node in enumerate(solutions, 1):
                f.write(f"{i}. {node.fmt()} = {target}\n")
        print(f"\n📄 全部解已写入: {args.output}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
