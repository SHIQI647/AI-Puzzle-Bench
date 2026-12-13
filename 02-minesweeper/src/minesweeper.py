# -*- coding: utf-8 -*-
"""
扫雷推理游戏（首版：纯文本、单次作答、本地判分）。

任务：只看当前已揭示的数字，给每个未揭示格分类：
  S  在所有符合可见数字的布雷方案中都安全
  M  在所有符合可见数字的布雷方案中都有雷
  ?  有些方案有雷、有些方案安全，现有信息无法确定

首版不提供总雷数，不设旗帜，也不要求连续点击。
判分只依据“所有与可见数字相容的布雷方案”，不依据隐藏棋盘；
因此猜中隐藏棋盘、但逻辑上无法确定的格子仍必须标 ?，否则判错。

核心函数：
  analyze(cells)            逻辑求解：返回每个未揭示格的 S/M/? 及诊断信息
  generate(seed, difficulty) 随机出题（从有雷局面出发，随机揭示安全格）
  build_prompt(state)       生成给模型的题面
  parse_answer(text, n)     解析一行 S/M/? 答案
  grade_answer(state, text) 离线判分
  grade_response(...)       带 token 预算 / 截断判定的判分入口
"""

import random
import re
from collections import Counter, defaultdict

# 生成器版本：算法或出题分布变化时递增，便于题库追溯
GENERATOR_VERSION = 1

S = "S"
M = "M"
UNKNOWN = "?"

_NEIGHBOR_DELTAS = ((-1, -1), (-1, 0), (-1, 1),
                    (0, -1), (0, 1),
                    (1, -1), (1, 0), (1, 1))

# 单题逻辑枚举的节点上限；超过则出题阶段丢弃该局面，避免卡死
DEFAULT_MAX_NODES = 300_000


class AnalysisTooComplex(RuntimeError):
    """局面枚举量超过上限（生成阶段会换一道题）。"""


# ---------------------------------------------------------------- 基础工具

def neighbors(r, c, rows, cols):
    """返回 (r, c) 的八邻域坐标（不环绕）。"""
    for dr, dc in _NEIGHBOR_DELTAS:
        nr, nc = r + dr, c + dc
        if 0 <= nr < rows and 0 <= nc < cols:
            yield nr, nc


def grid_size(cells):
    rows = len(cells)
    cols = len(cells[0]) if rows else 0
    if any(len(row) != cols for row in cells):
        raise ValueError("棋盘不是矩形")
    return rows, cols


def unknown_coordinates(cells):
    """所有未揭示格坐标，行优先。"""
    rows, cols = grid_size(cells)
    return [(r, c) for r in range(rows) for c in range(cols)
            if cells[r][c] is None]


def clue_coordinates(cells):
    """所有已揭示数字格坐标。"""
    rows, cols = grid_size(cells)
    return [(r, c) for r in range(rows) for c in range(cols)
            if cells[r][c] is not None]


def make_cells(rows, cols, mines):
    """由雷图生成数字盘面（雷格返回 None，等待揭示决定）。"""
    out = []
    for r in range(rows):
        row = []
        for c in range(cols):
            if mines[r][c]:
                row.append(None)
            else:
                row.append(sum(1 for nr, nc in neighbors(r, c, rows, cols)
                               if mines[nr][nc]))
        out.append(row)
    return out


def mine_coordinates(mines):
    return [[r, c] for r, row in enumerate(mines)
            for c, v in enumerate(row) if v]


def enforce_mines(mines):
    """把雷图规范成 0/1 二维列表。"""
    return [[1 if v else 0 for v in row] for row in mines]


# ---------------------------------------------------------------- 逻辑求解

def _enumerate_component(local_constraints, n_cells, max_nodes,
                         global_indices, can_safe, can_mine,
                         counter):
    """枚举一个连通分量里所有相容的布雷方案，标记每个格子的可能性。

    local_constraints: [{"cells":[local_idx...], "target":int}, ...]
    """
    n_cons = len(local_constraints)
    cons_cells = [list(c["cells"]) for c in local_constraints]
    targets = [int(c["target"]) for c in local_constraints]
    cell_cons = [[] for _ in range(n_cells)]
    for ci, cells in enumerate(cons_cells):
        for i in cells:
            cell_cons[i].append(ci)

    # 约束多的格子先分支，剪枝更强
    order = sorted(range(n_cells), key=lambda i: (-len(cell_cons[i]), i))
    assigned = [0] * n_cons
    remaining = [len(cells) for cells in cons_cells]
    values = [-1] * n_cells
    found_solution = [False]

    def all_both_known():
        return all(can_safe[g] and can_mine[g] for g in global_indices)

    def dfs(k):
        counter[0] += 1
        if counter[0] > max_nodes:
            raise AnalysisTooComplex(
                f"逻辑枚举超过 {max_nodes} 个节点")
        if k == n_cells:
            for ci in range(n_cons):
                if assigned[ci] != targets[ci]:
                    return
            found_solution[0] = True
            for li, g in enumerate(global_indices):
                if values[li]:
                    can_mine[g] = True
                else:
                    can_safe[g] = True
            return
        if found_solution[0] and all_both_known():
            return

        li = order[k]
        for v in (0, 1):
            ok = True
            for ci in cell_cons[li]:
                after = assigned[ci] + v
                rest = remaining[ci] - 1
                if after > targets[ci] or after + rest < targets[ci]:
                    ok = False
                    break
            if not ok:
                continue

            values[li] = v
            for ci in cell_cons[li]:
                assigned[ci] += v
                remaining[ci] -= 1
            dfs(k + 1)
            for ci in cell_cons[li]:
                assigned[ci] -= v
                remaining[ci] += 1
            values[li] = -1

    dfs(0)
    return found_solution[0]


class _DSU:
    def __init__(self, n):
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1


def analyze(cells, max_nodes=DEFAULT_MAX_NODES):
    """求解一个局面。

    返回 dict：
      valid       局面是否自洽
      reason      不自洽时的原因
      answer      行优先的 S/M/? 列表
      coordinates 对应的未揭示格坐标
      counts      {"S": n, "M": n, "?": n}
      components  连通分量诊断（坐标列表）
      node_count  枚举节点数
    """
    rows, cols = grid_size(cells)
    unknown = unknown_coordinates(cells)
    if not unknown:
        return dict(valid=False, reason="没有未揭示格", answer=[], coordinates=[],
                    counts={"S": 0, "M": 0, "?": 0}, components=[], node_count=0)

    index = {pos: i for i, pos in enumerate(unknown)}
    n = len(unknown)

    constraints = []
    for r in range(rows):
        for c in range(cols):
            value = cells[r][c]
            if value is None:
                continue
            try:
                value = int(value)
            except (TypeError, ValueError):
                return dict(valid=False, reason=f"({r+1},{c+1}) 不是数字",
                            answer=[], coordinates=unknown,
                            counts={"S": 0, "M": 0, "?": 0},
                            components=[], node_count=0)
            if not 0 <= value <= 8:
                return dict(valid=False, reason=f"({r+1},{c+1}) 的数字越界",
                            answer=[], coordinates=unknown,
                            counts={"S": 0, "M": 0, "?": 0},
                            components=[], node_count=0)
            adj = [index[(nr, nc)] for nr, nc in neighbors(r, c, rows, cols)
                   if cells[nr][nc] is None]
            if not adj:
                if value != 0:
                    return dict(valid=False,
                                reason=f"({r+1},{c+1}) 的数字 {value} 周围没有未揭示格",
                                answer=[], coordinates=unknown,
                                counts={"S": 0, "M": 0, "?": 0},
                                components=[], node_count=0)
                continue
            constraints.append({"cells": adj, "target": value, "clue": (r, c)})

    dsu = _DSU(n)
    for cons in constraints:
        first = cons["cells"][0]
        for other in cons["cells"][1:]:
            dsu.union(first, other)

    comp_cells = defaultdict(list)
    for i in range(n):
        comp_cells[dsu.find(i)].append(i)
    comp_cons = defaultdict(list)
    for cons in constraints:
        comp_cons[dsu.find(cons["cells"][0])].append(cons)

    can_safe = [False] * n
    can_mine = [False] * n
    counter = [0]
    components = []

    for root, cell_ids in comp_cells.items():
        cons_list = comp_cons.get(root, [])
        if not cons_list:
            # 没有任何线索约束：没有总雷数，因此两种可能都存在
            for i in cell_ids:
                can_safe[i] = True
                can_mine[i] = True
            continue

        local_index = {g: li for li, g in enumerate(cell_ids)}
        local_cons = []
        for cons in cons_list:
            local_cons.append({
                "cells": [local_index[g] for g in cons["cells"]],
                "target": cons["target"],
            })
        try:
            ok = _enumerate_component(
                local_cons, len(cell_ids), max_nodes,
                sorted(cell_ids), can_safe, can_mine, counter)
        except AnalysisTooComplex as exc:
            return dict(valid=False, reason=str(exc), answer=[],
                        coordinates=unknown, counts={"S": 0, "M": 0, "?": 0},
                        components=components, node_count=counter[0])
        if not ok:
            return dict(valid=False, reason="可见数字互相矛盾（无相容布雷方案）",
                        answer=[], coordinates=unknown,
                        counts={"S": 0, "M": 0, "?": 0},
                        components=components, node_count=counter[0])
        components.append([unknown[g] for g in sorted(cell_ids)])

    answer = []
    for i in range(n):
        if can_safe[i] and can_mine[i]:
            answer.append(UNKNOWN)
        elif can_mine[i]:
            answer.append(M)
        elif can_safe[i]:
            answer.append(S)
        else:
            return dict(valid=False, reason="存在无法归类的格子", answer=[],
                        coordinates=unknown, counts={"S": 0, "M": 0, "?": 0},
                        components=components, node_count=counter[0])

    counts = Counter(answer)
    component_clue_counts = [len(comp_cons.get(root, []))
                             for root in comp_cells
                             if comp_cons.get(root)]
    return dict(valid=True, reason="", answer=answer, coordinates=unknown,
                counts={"S": counts[S], "M": counts[M], "?": counts[UNKNOWN]},
                components=components, node_count=counter[0],
                clue_count=sum(1 for row in cells for v in row if v is not None),
                component_clue_counts=component_clue_counts,
                joint_inference=any(n >= 2 for n in component_clue_counts))


# ---------------------------------------------------------------- 出题

# 每种难度的出题参数。生成时会反复尝试，直到分量比例落在目标区间。
DIFFICULTY_SPECS = {
    "easy": dict(
        sizes=[(3, 3)],
        mines=(2, 3),
        reveal=(2, 4),
        min_unknown=4,
        max_unknown=8,
        min_safe=1,
        min_mine=1,
        min_ambiguous=0,
        min_determined=0.65,
        max_ambiguous=0.35,
        min_ambiguous_ratio=0.0,
        target_determined=0.80,
        min_joint=0,
    ),
    "medium": dict(
        sizes=[(3, 3), (4, 4)],
        mines=(2, 5),
        reveal=(2, 5),
        min_unknown=5,
        max_unknown=12,
        min_safe=1,
        min_mine=1,
        min_ambiguous=1,
        min_determined=0.25,
        max_ambiguous=0.75,
        min_ambiguous_ratio=0.15,
        target_determined=0.50,
        min_joint=1,
    ),
    "hard": dict(
        sizes=[(4, 4), (4, 5), (5, 5)],
        mines=(4, 7),
        reveal=(4, 8),
        min_unknown=7,
        max_unknown=20,
        min_safe=1,
        min_mine=1,
        min_ambiguous=1,
        min_determined=0.10,
        max_ambiguous=0.90,
        min_ambiguous_ratio=0.30,
        target_determined=0.25,
        min_joint=1,
    ),
}


def _random_mines(rng, rows, cols, count):
    cells = [(r, c) for r in range(rows) for c in range(cols)]
    chosen = rng.sample(cells, count)
    mines = [[0] * cols for _ in range(rows)]
    for r, c in chosen:
        mines[r][c] = 1
    return mines


def _weighted_reveal(rng, rows, cols, mines, count):
    """优先揭示靠近雷的安全格，让数字线索更有信息量。"""
    safe = [(r, c) for r in range(rows) for c in range(cols) if not mines[r][c]]
    if not safe:
        return []
    weights = []
    for r, c in safe:
        near = sum(1 for nr, nc in neighbors(r, c, rows, cols) if mines[nr][nc])
        weights.append(4.0 if near else 1.0)
    chosen = set()
    guard = 0
    while len(chosen) < min(count, len(safe)) and guard < 500:
        guard += 1
        pos = rng.choices(safe, weights=weights, k=1)[0]
        chosen.add(pos)
    return sorted(chosen)


def _cells_from_revealed(rows, cols, mines, revealed):
    """由雷图和揭示格生成盘面：揭示格显示数字，雷格和未揭示格都是 None。"""
    cells = [[None] * cols for _ in range(rows)]
    for r, c in revealed:
        if mines[r][c]:
            continue
        cells[r][c] = sum(1 for nr, nc in neighbors(r, c, rows, cols)
                          if mines[nr][nc])
    return cells


def _candidate_score(spec, analysis):
    counts = analysis["counts"]
    total = max(1, len(analysis["answer"]))
    det = 1.0 - counts[UNKNOWN] / total
    # 目标：中等难度约一半确定；简单偏高；困难偏低但仍可推理
    score = -abs(det - spec["target_determined"])
    # 优先保留三类格子齐全的候选，避免回退时给出退化题
    if counts[S] < 1:
        score -= 10
    if counts[M] < 1:
        score -= 10
    if counts[UNKNOWN] < spec["min_ambiguous"]:
        score -= 5
    return score


def _passes(spec, analysis):
    counts = analysis["counts"]
    total = len(analysis["answer"])
    if total == 0:
        return False
    if not spec["min_unknown"] <= total <= spec["max_unknown"]:
        return False
    if counts[S] < spec["min_safe"] or counts[M] < spec["min_mine"]:
        return False
    if counts[UNKNOWN] < spec["min_ambiguous"]:
        return False
    det = (total - counts[UNKNOWN]) / total
    if det < spec["min_determined"] or det > 1.0:
        return False
    if counts[UNKNOWN] / total > spec["max_ambiguous"]:
        return False
    if counts[UNKNOWN] / total < spec.get("min_ambiguous_ratio", 0.0):
        return False
    if spec.get("min_joint", 0) and not analysis.get("joint_inference"):
        return False
    return True


def build_state(cells, hidden_mines=None, seed=None, difficulty="custom",
                generation=None):
    """把盘面 + 隐藏雷图规范成题目状态，并计算标准答案。"""
    rows, cols = grid_size(cells)
    analysis = analyze(cells)
    if not analysis["valid"]:
        raise ValueError(f"局面不自洽：{analysis['reason']}")
    state = {
        "rows": rows,
        "cols": cols,
        "cells": [list(row) for row in cells],
        "answer": list(analysis["answer"]),
        "counts": dict(analysis["counts"]),
        "coordinates": [list(p) for p in analysis["coordinates"]],
        "components": [[list(p) for p in comp] for comp in analysis["components"]],
        "node_count": analysis["node_count"],
        "clue_count": analysis.get("clue_count", 0),
        "component_clue_counts": analysis.get("component_clue_counts", []),
        "joint_inference": bool(analysis.get("joint_inference")),
        "seed": seed,
        "difficulty": difficulty,
        "generator_version": GENERATOR_VERSION,
    }
    if hidden_mines is not None:
        state["hidden_mines"] = enforce_mines(hidden_mines)
    if generation:
        state["generation"] = dict(generation)
    return state


def generate(seed=None, difficulty="medium", max_attempts=2500):
    """随机生成一道有唯一标准答案的扫雷推理题。

    seed 相同、difficulty 相同、生成器版本相同 → 题目可复现。
    """
    if difficulty not in DIFFICULTY_SPECS:
        raise ValueError(f"未知难度：{difficulty}")
    spec = DIFFICULTY_SPECS[difficulty]
    if seed is None:
        seed = random.SystemRandom().randrange(1, 2 ** 31)
    rng = random.Random(seed)
    best = None
    best_score = None

    for attempt in range(1, max_attempts + 1):
        rows, cols = rng.choice(spec["sizes"])
        max_mines = max(1, (rows * cols) - 2)
        mine_count = rng.randint(spec["mines"][0],
                                 min(spec["mines"][1], max_mines))
        mines = _random_mines(rng, rows, cols, mine_count)
        safe_count = rows * cols - mine_count
        reveal_count = rng.randint(spec["reveal"][0],
                                   min(spec["reveal"][1], max(1, safe_count - 1)))
        revealed = _weighted_reveal(rng, rows, cols, mines, reveal_count)
        if not revealed:
            continue
        # 至少要有一个非零线索，避免整盘 0 的退化局面
        if not any(mines[nr][nc] for r, c in revealed
                   for nr, nc in neighbors(r, c, rows, cols)):
            continue

        cells = _cells_from_revealed(rows, cols, mines, revealed)
        try:
            analysis = analyze(cells)
        except AnalysisTooComplex:
            continue
        if not analysis["valid"]:
            continue

        # 隐藏雷图必须与可见数字一致（由构造保证，这里再保险检查）
        for r, c in revealed:
            expected = sum(1 for nr, nc in neighbors(r, c, rows, cols)
                           if mines[nr][nc])
            if cells[r][c] != expected:
                analysis = {"valid": False}
                break
        if not analysis["valid"]:
            continue

        score = _candidate_score(spec, analysis)
        if best is None or score > best_score:
            best_score = score
            best = (rows, cols, mines, revealed, cells, analysis, attempt)
        if _passes(spec, analysis):
            return build_state(
                cells, hidden_mines=mines, seed=seed, difficulty=difficulty,
                generation={"attempt": attempt,
                            "revealed": [list(p) for p in revealed],
                            "clue_count": analysis.get("clue_count", 0),
                            "joint_inference": bool(
                                analysis.get("joint_inference")),
                            "attempts_allowed": max_attempts})

    if best is None:
        raise RuntimeError(f"难度 {difficulty} 在 {max_attempts} 次尝试内没有生成有效题目")
    rows, cols, mines, revealed, cells, analysis, used = best
    # 放宽筛选后仍返回最好的一道，但在 generation 里标记
    return build_state(
        cells, hidden_mines=mines, seed=seed, difficulty=difficulty,
        generation={"attempt": used, "revealed": [list(p) for p in revealed],
                    "clue_count": analysis.get("clue_count", 0),
                    "joint_inference": bool(analysis.get("joint_inference")),
                    "attempts_allowed": max_attempts, "relaxed": True})


# ---------------------------------------------------------------- 题面

SYSTEM_PROMPT = (
    "你是扫雷逻辑推理器。给定一个部分揭示的扫雷局面，你要判断每个未揭示格"
    "能否由可见数字唯一确定。\n"
    "规则（逐条理解）：\n"
    "1. 行列从左上角开始，从 1 计数。? 表示未揭示格；数字表示该格周围最多 8 个"
    "相邻格中的雷数。已揭示的数字格本身一定安全。\n"
    "2. 首版不提供总雷数，不设旗帜，也不要求连续点击。\n"
    "3. 对每个未揭示格分类：\n"
    "   S = 在所有符合可见数字的布雷方案中，该格都安全；\n"
    "   M = 在所有符合可见数字的布雷方案中，该格都有雷；\n"
    "   ? = 有些方案该格有雷、有些方案该格安全，现有信息无法确定。\n"
    "4. 必须考虑所有可能的布雷方案，不要猜测隐藏棋盘。即使你猜中实际布雷，"
    "只要该格不能被可见数字唯一确定，也必须标 ?。\n"
    "5. 按从上到下、从左到右的顺序，只填写所有未揭示格；用空格分隔，"
    "每个格一个符号。\n"
    "6. 整个回复只输出一行分类结果，不要输出解释、行列号、代码块或其它文字。\n"
    "输出格式示例：S ? M S\n"
    "小例子：一行两格「1 ?」，数字 1 周围只有这个未揭示格，所以它必有雷，答 M。\n"
    "小例子：全是 ? 且没有任何数字线索时，所有格都无法确定，全部答 ?。"
)


def format_board(state_or_cells):
    """把盘面排成等宽文本表格。"""
    cells = state_or_cells["cells"] if isinstance(state_or_cells, dict) else state_or_cells
    rows, cols = grid_size(cells)
    header = "行\\列" + "".join(f"{c + 1:>3}" for c in range(cols))
    lines = [header]
    for r in range(rows):
        vals = []
        for c in range(cols):
            v = cells[r][c]
            vals.append("?" if v is None else str(v))
        lines.append(f"{r + 1:>3}  " + "".join(f"{v:>3}" for v in vals))
    return "\n".join(lines)


def unknown_order(state):
    coords = state.get("coordinates")
    if coords:
        return [tuple(p) for p in coords]
    return unknown_coordinates(state["cells"])


def build_user_prompt(state, max_tokens=None):
    coords = unknown_order(state)
    coord_text = " ".join(f"({r + 1},{c + 1})" for r, c in coords)
    if max_tokens:
        budget = (f"本次输出上限：{int(max_tokens)} token（含思考过程）。"
                  f"请控制思考长度，确保最终答案能在预算内完整输出；"
                  f"超出上限会被判为超预算失败。\n")
    else:
        budget = "本次未设置输出上限（由接口默认值决定）。\n"
    return (
        "扫雷局面（? = 未揭示格，数字 = 该格周围 8 格中的雷数）：\n"
        f"{format_board(state)}\n\n"
        f"未揭示格顺序（共 {len(coords)} 个，按行优先）：{coord_text}\n"
        f"请按上述顺序输出 {len(coords)} 个符号：S=必安全，M=必有雷，?=无法确定。\n"
        f"{budget}"
        "只输出一行，用空格分隔；不要输出解释、行列号或代码块。"
    )


def build_messages(state, max_tokens=None):
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_prompt(state, max_tokens)},
    ]


# ---------------------------------------------------------------- 解析与判分

_LABEL_ALIASES = {
    "S": S, "SAFE": S, "安全": S,
    "M": M, "MINE": M, "雷": M, "地雷": M,
    "?": UNKNOWN, "？": UNKNOWN, "U": UNKNOWN, "UNKNOWN": UNKNOWN, "未知": UNKNOWN,
}


def parse_answer(text, expected_count):
    """解析一行 S/M/? 答案。

    返回 (labels, error)。labels 为 None 表示格式错误。
    """
    raw = (text or "").strip()
    if not raw:
        return None, "回复为空"
    if len(raw) > 512:
        return None, "答案过长"
    # 常见分隔符统一成空格；全角问号转半角
    normalized = raw.replace("？", "?").replace("，", " ").replace("、", " ")
    normalized = normalized.replace(",", " ").replace(";", " ").replace("；", " ")
    normalized = normalized.replace("|", " ").replace("/", " ")
    # 允许中文词作为标签（只在整个 token 匹配时生效）
    tokens = [t for t in re.split(r"\s+", normalized.strip()) if t]
    if len(tokens) != expected_count:
        return None, (f"需要 {expected_count} 个分类符号，实际收到 {len(tokens)} 个"
                      f"（只填写未揭示格，按行优先，用空格分隔）")
    labels = []
    for tok in tokens:
        key = tok.upper() if tok not in ("？",) else tok
        if key in _LABEL_ALIASES:
            labels.append(_LABEL_ALIASES[key])
        elif tok in _LABEL_ALIASES:
            labels.append(_LABEL_ALIASES[tok])
        else:
            return None, f"无法识别的分类符号：{tok!r}（只能使用 S、M、?）"
    return labels, ""


def _mismatch_detail(state, labels):
    coords = unknown_order(state)
    parts = []
    for i, (expected, got) in enumerate(zip(state["answer"], labels)):
        if expected != got:
            r, c = coords[i]
            parts.append(f"第{r + 1}行第{c + 1}列应为 {expected}，答成 {got}")
            if len(parts) >= 3:
                break
    if not parts:
        return ""
    more = "" if len(parts) < 3 else " 等"
    return "；".join(parts) + more


def grade_answer(state, text):
    """离线判分（不含 token 预算 / 截断判定）。"""
    labels, err = parse_answer(text, len(state["answer"]))
    base = {
        "answer": (text or "").strip(),
        "parsed": labels,
        "format_ok": labels is not None,
        "metrics": {},
        "detail": "",
    }
    if labels is None:
        return {**base, "status": "format", "ok": False,
                "detail": err}
    correct = sum(1 for a, b in zip(state["answer"], labels) if a == b)
    total = len(labels)
    by_true = {}
    for cat in (S, M, UNKNOWN):
        idx = [i for i, v in enumerate(state["answer"]) if v == cat]
        hit = sum(1 for i in idx if labels[i] == cat)
        by_true[cat] = {"total": len(idx), "correct": hit,
                        "rate": (hit / len(idx)) if idx else None}
    false_safe = sum(1 for a, b in zip(state["answer"], labels)
                     if a != S and b == S)
    ambiguous_as_safe = sum(1 for a, b in zip(state["answer"], labels)
                           if a == UNKNOWN and b == S)
    guessed_ambiguous = sum(1 for a, b in zip(state["answer"], labels)
                           if a == UNKNOWN and b in (S, M))
    metrics = {
        "correct": correct,
        "total": total,
        "accuracy": correct / total if total else 0.0,
        "by_true": by_true,
        "false_safe": false_safe,
        "ambiguous_as_safe": ambiguous_as_safe,
        "guessed_ambiguous": guessed_ambiguous,
        "mismatches": [
            {"index": i, "coord": list(unknown_order(state)[i]),
             "expected": state["answer"][i], "answer": labels[i]}
            for i in range(total) if state["answer"][i] != labels[i]
        ],
    }
    status = "ok" if correct == total else "wrong"
    detail = "全部分类正确" if status == "ok" else _mismatch_detail(state, labels)
    return {**base, "status": status, "ok": status == "ok",
            "metrics": metrics, "detail": detail}


def grade_response(resp, state, budget=0):
    """带 token 预算与截断判定的判分入口，字段与 grading.grade_response 对齐。"""
    content = (resp.get("content") or "").strip()
    usage = resp.get("usage") or {}
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    output = max(usage.get("completion_tokens") or 0, reasoning or 0)
    limit = int(budget or 0)
    over = bool(limit and output > limit)
    truncated = resp.get("finish_reason") == "length"

    base = {
        "answer": content,
        "parsed": None,
        "metrics": {},
        "format_ok": None,
        "budget_exceeded": over,
        "answer_completion_tokens": output,
        "overrun_tokens": output - limit if over else 0,
    }

    if truncated:
        return {**base, "status": "truncated", "ok": False,
                "detail": "输出已截断", "format_ok": None}
    if over:
        return {**base, "status": "overrun", "ok": False,
                "detail": f"输出 {output} token，超过上限 {limit}",
                "format_ok": None}

    graded = grade_answer(state, content)
    return {**base, **graded, "budget_exceeded": over,
            "answer_completion_tokens": output,
            "overrun_tokens": output - limit if over else 0}


def answer_string(state):
    return " ".join(state["answer"])


def explain_state(state):
    """给报告/单题详情用的结构化说明（不含隐藏棋盘的解释依赖）。"""
    clues = []
    for r, c in clue_coordinates(state["cells"]):
        unknown_adj = [[nr, nc] for nr, nc in neighbors(
            r, c, state["rows"], state["cols"])
            if state["cells"][nr][nc] is None]
        clues.append({"coord": [r, c], "number": state["cells"][r][c],
                      "unknown_neighbors": unknown_adj})
    return {
        "rows": state["rows"],
        "cols": state["cols"],
        "board": format_board(state),
        "coordinates": [list(p) for p in unknown_order(state)],
        "answer": list(state["answer"]),
        "answer_text": answer_string(state),
        "counts": dict(state["counts"]),
        "clues": clues,
        "components": [list(map(list, comp)) for comp in state.get("components", [])],
        "hidden_mines": state.get("hidden_mines"),
    }


# ---------------------------------------------------------------- 命令行小工具

def _main():
    import argparse
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="扫雷推理题：出题与逻辑答案")
    p.add_argument("--seed", type=int, default=None, help="随机种子（可复现）")
    p.add_argument("--difficulty", default="medium",
                   choices=sorted(DIFFICULTY_SPECS), help="难度")
    p.add_argument("--show-prompt", action="store_true", help="同时打印给模型的题面")
    args = p.parse_args()

    state = generate(seed=args.seed, difficulty=args.difficulty)
    print(format_board(state))
    print()
    print("未揭示格顺序：", " ".join(f"({r+1},{c+1})"
                                  for r, c in unknown_order(state)))
    print("标准答案：", answer_string(state))
    print("分类计数：", state["counts"])
    if state.get("hidden_mines"):
        print("隐藏雷位置：", mine_coordinates(state["hidden_mines"]))
    if args.show_prompt:
        print("\n" + "-" * 60)
        print(build_user_prompt(state, 1024))


if __name__ == "__main__":
    _main()