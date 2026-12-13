# -*- coding: utf-8 -*-
"""扫雷推理评测的静态 HTML 报告。"""

import html
import time
from collections import defaultdict
from pathlib import Path

import minesweeper as ms

STATUS_ZH = {
    "ok": "通过",
    "wrong": "答错",
    "format": "格式错误",
    "truncated": "截断",
    "overrun": "超预算",
    "error": "调用失败",
    "aborted": "中断",
}


def _e(value):
    return html.escape("" if value is None else str(value))


def _pct(value):
    return "-" if value is None else f"{100 * value:.0f}%"


def _status_badge(status):
    label = STATUS_ZH.get(status, status)
    return f'<span class="badge { _e(status) }">{_e(label)}</span>'


def _board_html(state):
    return f"<pre class=\"board\">{_e(ms.format_board(state))}</pre>"


def _labeled_board(state, parsed):
    """把模型的 S/M/? 分类画到盘面上，错误格标红。"""
    coords = [tuple(p) for p in ms.unknown_order(state)]
    expected = list(state["answer"])
    pos_index = {pos: i for i, pos in enumerate(coords)}
    pred = (dict(zip(coords, parsed)) if parsed is not None else {})
    cells = []
    for r in range(state["rows"]):
        row = []
        for c in range(state["cols"]):
            value = state["cells"][r][c]
            if value is not None:
                row.append(f"<td class=\"clue\">{_e(value)}</td>")
                continue
            if parsed is None:
                row.append("<td class=\"unknown-empty\">?</td>")
                continue
            i = pos_index[(r, c)]
            got, want = pred[(r, c)], expected[i]
            cls = "correct" if got == want else "wrong"
            row.append(f"<td class=\"{cls}\" title=\"应为 {_e(want)}\">"
                       f"{_e(got)}</td>")
        cells.append("<tr>" + "".join(row) + "</tr>")
    return ("<table class=\"board-table\"><tbody>"
            + "".join(cells) + "</tbody></table>")


def _clue_table(state):
    explain = ms.explain_state(state)
    rows = []
    for clue in explain["clues"]:
        r, c = clue["coord"]
        adj = " ".join(f"({nr+1},{nc+1})"
                       for nr, nc in clue["unknown_neighbors"]) or "无"
        rows.append(f"<tr><td>({r+1},{c+1})</td><td>{clue['number']}</td>"
                    f"<td>{_e(adj)}</td></tr>")
    return ("<details><summary>查看判分依据：每条可见数字约束了哪些问号格"
            "</summary><table><thead><tr><th>线索格</th><th>数字</th>"
            "<th>相邻问号格</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table></details>")


def _render_ranking(summary):
    parts = []
    for block in summary:
        label = "不限" if block.get("unlimited") else str(block.get("budget"))
        parts.append(f"<h3>max_tokens = {_e(label)}</h3>")
        if not block["rows"]:
            parts.append("<p class=\"muted\">没有可排名的模型。</p>")
        else:
            rows = []
            for row in block["rows"]:
                diffs = " ".join(
                    f"{_e(k)} {_pct(v['rate'])}"
                    for k, v in row.get("per_difficulty", {}).items())
                cats = row.get("categories", {}).get("by_true", {})
                cat_text = " ".join(
                    f"{_e(cat)} {cats[cat]['correct']}/{cats[cat]['total']}"
                    for cat in (ms.S, ms.M, ms.UNKNOWN) if cat in cats)
                fails = (f"答错{row.get('wrong', 0)} 格式{row.get('format', 0)} "
                         f"截断{row.get('truncated', 0)} "
                         f"超预算{row.get('overrun', 0)}")
                rows.append(
                    "<tr>"
                    f"<td class=\"num\">{row['rank']}</td>"
                    f"<td class=\"model\">{_e(row['model'])}</td>"
                    f"<td class=\"num\">{row['solved']}/{row['total']}</td>"
                    f"<td class=\"num\">{_pct(row['rate'])}</td>"
                    f"<td class=\"num\">{row['tokens']}</td>"
                    f"<td class=\"num\">{row['avg_tokens']:.0f}</td>"
                    f"<td class=\"num\">{row.get('errors', 0)}</td>"
                    f"<td class=\"small\">{_e(fails)}</td>"
                    f"<td class=\"small\">{diffs}</td>"
                    f"<td class=\"small\">{cat_text}</td>"
                    f"<td class=\"num\">{row.get('categories', {}).get('false_safe', 0)}</td>"
                    f"<td class=\"num\">{row.get('categories', {}).get('ambiguous_as_safe', 0)}</td>"
                    "</tr>")
            parts.append(
                "<table><thead><tr>"
                "<th>#</th><th>模型</th><th>整题通过</th><th>正确率</th>"
                "<th>总 token</th><th>平均 token</th><th>调用错误</th>"
                "<th>失败原因</th><th>按难度通过率</th><th>分类命中 S/M/?</th>"
                "<th>误判安全</th><th>不确定→S</th>"
                "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>")
        if block.get("unranked"):
            items = "".join(
                f"<li>{_e(r['model'])}：{_e(r.get('reason'))}</li>"
                for r in block["unranked"])
            parts.append(f"<p class=\"muted\">未排名：</p><ul>{items}</ul>")
    return "".join(parts)


def _matrix(summary, results):
    """逐题 × 模型矩阵（每个预算档一张）。"""
    by_key = {(r["qid"], r["model"], int(r["budget"])): r for r in results}
    parts = []
    for block in summary:
        budget = int(block["budget"])
        models = [row["model"] for row in block["rows"]]
        if not models:
            continue
        qids = block.get("common_questions") or []
        if not qids:
            continue
        head = "".join(f"<th>{_e(m)}</th>" for m in models)
        rows = []
        for qid in qids:
            cells = []
            for model in models:
                r = by_key.get((qid, model, budget))
                if not r:
                    cells.append("<td class=\"muted\">-</td>")
                    continue
                title = (r.get("detail") or "")[:300]
                cells.append(
                    f"<td class=\"cell {_e(r['status'])}\" title=\"{_e(title)}\">"
                    f"{_e(STATUS_ZH.get(r['status'], r['status']))}"
                    f"<span class=\"tok\">{r.get('tokens', 0)}t</span></td>")
            rows.append(f"<tr><th class=\"qid\">{_e(qid)}</th>"
                        + "".join(cells) + "</tr>")
        label = "不限" if block.get("unlimited") else budget
        parts.append(
            f"<h3>逐题矩阵 · max_tokens = {_e(label)}</h3>"
            f"<div class=\"matrix-wrap\"><table class=\"matrix\"><thead><tr>"
            f"<th>题目</th>{head}</tr></thead><tbody>"
            + "".join(rows) + "</tbody></table></div>")
    return "".join(parts)


def _question_details(questions, results):
    by_qid = defaultdict(list)
    for r in results:
        by_qid[r["qid"]].append(r)
    parts = []
    for i, q in enumerate(questions, 1):
        state = q["state"]
        intro = (f"<div class=\"q-head\"><h3>{i}. {_e(q['qid'])}"
                 f" <span class=\"muted\">{_e(q.get('difficulty'))} · "
                 f"{state['rows']}×{state['cols']} · "
                 f"S{state['counts'][ms.S]}/M{state['counts'][ms.M]}"
                 f"/?{state['counts'][ms.UNKNOWN]}</span></h3>"
                 f"<p class=\"muted\">{_e(q.get('note', ''))}</p></div>")
        expected = (f"<p><b>标准答案：</b><code>{_e(ms.answer_string(state))}</code>"
                    f"　<b>问号格顺序：</b><code>"
                    f"{_e(' '.join(f'({r+1},{c+1})' for r, c in ms.unknown_order(state)))}"
                    f"</code></p>")
        rows = []
        minis = []
        for r in sorted(by_qid.get(q["qid"], []),
                        key=lambda x: (x["model"], x["budget"])):
            metrics = r.get("metrics") or {}
            cat = metrics.get("by_true") or {}
            cat_text = " ".join(
                f"{c} {cat[c]['correct']}/{cat[c]['total']}"
                for c in (ms.S, ms.M, ms.UNKNOWN) if c in cat)
            rows.append(
                "<tr>"
                f"<td>{_e(r['model'])}</td>"
                f"<td class=\"num\">{_e('不限' if r.get('unlimited') else r['budget'])}</td>"
                f"<td>{_status_badge(r['status'])}</td>"
                f"<td><code>{_e(r.get('answer') or '(空)')}</code></td>"
                f"<td>{_e(r.get('detail') or '')}</td>"
                f"<td class=\"small\">{_e(cat_text)}</td>"
                f"<td class=\"num\">{metrics.get('false_safe', '-')}</td>"
                f"<td class=\"num\">{r.get('tokens', 0)}</td>"
                "</tr>")
            if r.get("parsed") is not None:
                minis.append(
                    "<div class=\"mini\">"
                    f"<div class=\"mini-head\">{_e(r['model'])} "
                    f"<span class=\"muted\">max_tokens="
                    f"{_e('不限' if r.get('unlimited') else r['budget'])}</span> "
                    f"{_status_badge(r['status'])}</div>"
                    + _labeled_board(state, r["parsed"]) + "</div>")
        mini_block = ("<h4>各模型分类盘面</h4><div class=\"mini-boards\">"
                      + "".join(minis) + "</div>") if minis else ""
        parts.append(
            "<section class=\"question\">"
            + intro
            + f"<div class=\"q-body\">{_board_html(state)}"
              f"<div>{expected}</div></div>"
            + _clue_table(state)
            + "<table><thead><tr><th>模型</th><th>预算</th><th>状态</th>"
              "<th>回答</th><th>判分说明</th><th>分类命中</th>"
              "<th>误判安全</th><th>token</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table>"
            + mini_block + "</section>")
    return "".join(parts)


def write_html_report(out_dir, run_id, config, summary, totals_, results,
                      questions):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"report_{time.strftime('%Y%m%d_%H%M%S')}_{run_id}.html"
    generated = time.strftime("%Y-%m-%d %H:%M:%S")
    status_counts = "　".join(
        f"{STATUS_ZH.get(k, k)} {totals_.get(k, 0)}"
        for k in ("solved", "wrong", "truncated", "overrun", "format",
                  "errors", "aborted"))
    config_rows = "".join(
        f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>"
        for k, v in config.items() if k not in ("system_prompt",))

    body = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>扫雷推理评测 · {_e(run_id)}</title>
<style>
:root {{ --ink:#1c2330; --muted:#667085; --line:#d8dee8; --bg:#f4f6fa;
        --ok:#137a4b; --bad:#b42318; --warn:#a15c00; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:28px; background:var(--bg); color:var(--ink);
        font:14px/1.55 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }}
main {{ max-width:1400px; margin:0 auto; background:#fff; padding:28px 32px;
        border:1px solid var(--line); border-radius:10px; }}
h1 {{ margin:0 0 6px; font-size:24px; }}
h2 {{ margin:30px 0 10px; font-size:19px; border-bottom:2px solid var(--ink);
      padding-bottom:6px; }}
h3 {{ margin:18px 0 8px; font-size:16px; }}
p {{ margin:6px 0; }}
.muted {{ color:var(--muted); }}
.small {{ font-size:12px; }}
table {{ width:100%; border-collapse:collapse; margin:8px 0 16px; }}
th,td {{ border:1px solid var(--line); padding:6px 8px; text-align:left;
         vertical-align:top; }}
thead th {{ background:#eef2f7; position:sticky; top:0; }}
td.num,th.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
td.model {{ font-weight:600; }}
pre.board {{ display:inline-block; margin:0 18px 0 0; padding:12px 16px;
             background:#0f1720; color:#d7e3ee; border-radius:8px;
             font:13px/1.35 Consolas,monospace; white-space:pre; }}
code {{ background:#eef2f7; padding:1px 5px; border-radius:4px;
        font-family:Consolas,monospace; }}
.badge {{ display:inline-block; padding:1px 7px; border-radius:20px;
          font-size:12px; color:#fff; background:#667085; white-space:nowrap; }}
.badge.ok {{ background:var(--ok); }} .badge.wrong {{ background:var(--bad); }}
.badge.format,.badge.truncated,.badge.overrun {{ background:var(--warn); }}
.badge.error,.badge.aborted {{ background:#475467; }}
.matrix-wrap {{ overflow:auto; }}
table.matrix td.cell {{ font-size:12px; }}
table.matrix td.cell.ok {{ background:#e7f6ee; }}
table.matrix td.cell.wrong {{ background:#fde8e6; }}
table.matrix td.cell.format,table.matrix td.cell.truncated,
table.matrix td.cell.overrun {{ background:#fff4e0; }}
table.matrix td.cell.error,table.matrix td.cell.aborted {{ background:#eef0f3; }}
.tok {{ display:block; color:var(--muted); font-size:11px; }}
.question {{ border:1px solid var(--line); border-radius:8px; padding:14px 16px;
             margin:18px 0; }}
.q-head h3 {{ margin:0 0 2px; }}
.q-body {{ display:flex; flex-wrap:wrap; gap:16px; align-items:flex-start; }}
.board-table {{ border-collapse:collapse; margin:8px 0; }}
.board-table td {{ width:30px; height:30px; text-align:center; vertical-align:middle;
                   border:1px solid #cbd5e1; font:600 13px Consolas,monospace;
                   background:#fff; }}
.board-table td.clue {{ background:#e8edf4; color:#334155; }}
.board-table td.correct {{ background:#e7f6ee; color:#137a4b; }}
.board-table td.wrong {{ background:#fde8e6; color:#b42318; }}
.board-table td.unknown-empty {{ color:#94a3b8; }}
.mini-boards {{ display:flex; flex-wrap:wrap; gap:14px; margin:10px 0; }}
.mini {{ border:1px solid var(--line); border-radius:8px; padding:10px 12px; }}
.mini-head {{ margin-bottom:6px; font-size:12px; white-space:nowrap; }}
h4 {{ margin:16px 0 4px; font-size:14px; }}
.kpi {{ display:flex; gap:12px; flex-wrap:wrap; margin:12px 0 18px; }}
.kpi div {{ background:#eef2f7; border-radius:8px; padding:10px 16px; }}
.kpi b {{ display:block; font-size:20px; }}
</style></head><body><main>
<h1>扫雷推理 · 模型评测报告</h1>
<p class="muted">run <code>{_e(run_id)}</code> · 生成于 {_e(generated)} ·
题集 {_e(config.get('preset'))} · {len(questions)} 题 · 每题单次作答</p>
<div class="kpi">
  <div><b>{totals_.get('solved', 0)}/{totals_.get('total', 0)}</b>整题通过</div>
  <div><b>{totals_.get('tokens', 0)}</b>总 token</div>
  <div><b>{totals_.get('errors', 0)}</b>调用错误</div>
  <div><b>{_e(config.get('question_count'))}</b>题量</div>
</div>
<p class="muted">{_e(status_counts)}</p>

<h2>配置</h2>
<table><tbody>{config_rows}</tbody></table>

<h2>排名</h2>
<p class="muted">主指标为首次整题通过率；正确率相同按平均尝试次数、总 token 排序。
每题只答一次，不提供反馈。截断、超预算、格式错误、答错都计为失败；接口异常单列。</p>
{_render_ranking(summary)}

<h2>逐题矩阵</h2>
{_matrix(summary, results)}

<h2>逐题明细</h2>
{_question_details(questions, results)}

<h2>系统提示词</h2>
<pre style="white-space:pre-wrap;background:#f8fafc;padding:14px;
border:1px solid var(--line);border-radius:8px">{_e(config.get('system_prompt', ''))}</pre>
</main></body></html>"""
    path.write_text(body, encoding="utf-8")
    return path