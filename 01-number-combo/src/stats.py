# -*- coding: utf-8 -*-
"""
全量组合统计：范围内取 N 个数字（可重复）的所有组合中，
能通过加减乘除算出目标数字的比例。

两种统计口径：
  1. 去重组合（多重集）：{1,1,2,3} 和 {1,2,3,1} 算同一种
     总数 = C(n+r-1, r)，如 1-12 取4个 = C(15,4) = 1365
  2. 有序组合（对应 n^r 种，如 12^4 = 20736）：
     每种去重组合按其排列数加权（{1,1,2,3} 有 4!/2! = 12 种排列）

用法：
  python stats.py                     # 默认：4个数, 1-12, 目标24
  python stats.py -n 4 -r 1-13 -t 24
  python stats.py --list-fail         # 额外列出所有无解组合
"""

import argparse
import itertools
import sys
from fractions import Fraction

from number_game import solve_all


def solvable(numbers, target, ops="+-*/"):
    """该组合是否至少有一种算式能得到目标"""
    return len(solve_all(numbers, target, ops)) > 0


def perm_count(numbers):
    """多重集的不同排列数：r! / (各重复元素阶乘之积)"""
    from math import factorial
    from collections import Counter
    r = len(numbers)
    total = factorial(r)
    for c in Counter(numbers).values():
        total //= factorial(c)
    return total


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="24点类游戏全量组合可解性统计",
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("-n", "--count", type=int, default=4, help="每组的数字个数")
    p.add_argument("-r", "--range", dest="rng", default="1-12", help="数字范围")
    p.add_argument("-t", "--target", default="24", help="目标数字")
    p.add_argument("-o", "--ops", default="+-*/", help="允许的运算符")
    p.add_argument("--list-fail", action="store_true", help="列出所有无解的组合")
    p.add_argument("--list-fail-file", metavar="FILE", help="无解组合写入文件")
    args = p.parse_args()

    lo, hi = map(int, args.rng.split("-"))
    values = range(lo, hi + 1)
    target = Fraction(args.target)

    # 总的去重组合数 = C(hi-lo+1 + n-1, n)，即 combinations_with_replacement
    combos = list(itertools.combinations_with_replacement(values, args.count))
    total_sets = len(combos)
    total_ordered = (hi - lo + 1) ** args.count

    print(f"范围: {lo}-{hi}  数字个数: {args.count}  目标: {target}")
    print(f"去重组合总数: {total_sets}   有序组合总数: {total_ordered}")
    print("-" * 56)

    ok_sets = 0
    ordered_ok = 0
    fail_sets = []
    max_solutions = 0
    max_solutions_combo = None

    for idx, combo in enumerate(combos, 1):
        nsol = len(solve_all(combo, target, args.ops))
        if nsol > 0:
            ok_sets += 1
            ordered_ok += perm_count(combo)
            if nsol > max_solutions:
                max_solutions = nsol
                max_solutions_combo = combo
        else:
            fail_sets.append(combo)
        if idx % 200 == 0:
            print(f"  ...进度 {idx}/{total_sets}")

    pct_sets = ok_sets / total_sets * 100
    pct_ordered = ordered_ok / total_ordered * 100

    print()
    print("=" * 56)
    print(f"可解组合（去重口径）: {ok_sets} / {total_sets}  = {pct_sets:.2f}%")
    print(f"可解组合（有序口径）: {ordered_ok} / {total_ordered}  = {pct_ordered:.2f}%")
    print(f"无解组合: {len(fail_sets)} 种")
    print(f"解最多的组合: {max_solutions_combo} （{max_solutions} 种解法）")
    print("=" * 56)

    if args.list_fail or args.list_fail_file:
        if args.list_fail:
            print(f"\n无解的 {len(fail_sets)} 种组合:")
            for i, c in enumerate(fail_sets, 1):
                print(f"  {i:4d}. {list(c)}")
        if args.list_fail_file:
            with open(args.list_fail_file, "w", encoding="utf-8") as f:
                f.write(f"范围 {lo}-{hi}，取 {args.count} 个数，目标 {target}，"
                        f"运算符 {args.ops}\n无解组合共 {len(fail_sets)} 种:\n")
                for i, c in enumerate(fail_sets, 1):
                    f.write(f"{i}. {list(c)}\n")
            print(f"\n📄 无解组合清单已写入: {args.list_fail_file}")


if __name__ == "__main__":
    main()
