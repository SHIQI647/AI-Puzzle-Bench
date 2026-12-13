# -*- coding: utf-8 -*-
"""
测试报告生成：把批量测试结果渲染为 HTML 和 PDF 两个文件。

输出目录为 outputs/reports/，文件名形如 report_20260919_153000.html / .pdf。
PDF 使用 reportlab 的内置中日韩字体 STSong-Light，无需额外字体文件。
"""

import html as html_mod
from datetime import datetime
from pathlib import Path

from batch_test import summarize

REPORT_DIR = Path(__file__).resolve().parent.parent / "outputs" / "reports"


def _esc(text):
    return html_mod.escape(str(text))


def make_report(results, meta=None):
    """生成 HTML 和 PDF 报告。返回 (html_path, pdf_path)。"""
    REPORT_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    html_path = REPORT_DIR / f"report_{stamp}.html"
    pdf_path = REPORT_DIR / f"report_{stamp}.pdf"

    meta = meta or {}
    rows = summarize(results)

    html_path.write_text(_render_html(results, rows, meta), encoding="utf-8")
    _render_pdf(results, rows, meta, pdf_path)
    return html_path, pdf_path


# ---------------------------------------------------------------- HTML

def _render_html(results, rows, meta):
    models = list(dict.fromkeys(r["model"] for r in rows_records(rows)))
    # 题目按题号聚合：{q_index: {"numbers","target","results": {model: r}}}
    by_q = {}
    for r in results:
        q = by_q.setdefault(r["q_index"], {"numbers": r["numbers"],
                                           "target": r["target"], "results": {}})
        q["results"][r["model"]] = r

    # 汇总表（不含耗时：受网络传输延迟影响，无参考意义）
    summary_rows = "\n".join(
        f"<tr><td>{s['rank'] or '—'}</td>"
        f"<td class='m'>{_esc(s['model'])}<small>全部 {s['all_solved']} / {s['completed']}</small></td>"
        f"<td>{s['solved']} / {s['total']}</td>"
        f"<td class='{'good' if s['rate'] >= 0.8 else 'mid' if s['rate'] >= 0.5 else 'bad'}'>"
        f"{format(s['rate'], '.0%') if s['total'] else '未排名'}</td>"
        f"<td>{s['avg_attempts']:.1f}</td>"
        f"<td>{s['all_tokens']:,}</td>"
        f"<td>{s.get('avg_tokens', s['tokens'] / s['total'] if s['total'] else 0):,.0f}</td>"
        f"<td>{s.get('prompt_tokens', 0):,} / {s.get('completion_tokens', 0):,}</td>"
        f"<td>{'⚠ ' + str(s['errors']) if s.get('errors') else '—'}</td></tr>"
        for rank, s in enumerate(rows, 1))

    # 明细表：每题一行，每模型一列
    head_cells = "".join(f"<th>{_esc(m)}</th>" for m in models)
    detail_rows = []
    for qi, q in sorted(by_q.items()):
        solvable_tag = "" if q["results"] and any(
            r["solvable"] for r in q["results"].values()) else \
            "<span class='unsolvable'>（无解）</span>"
        cells = [f"<td class='q'>{qi}. {' '.join(map(str, q['numbers']))}"
                 f" → <b>{_esc(q['target'])}</b>{solvable_tag}</td>"]
        for m in models:
            r = q["results"].get(m)
            if r is None:
                cells.append("<td>—</td>")
            elif r["error"]:
                cells.append(f"<td class='bad' title='{_esc(r['error'])}'>"
                             f"⚠ {_esc(r['error'][:40])}</td>")
            elif r["ok"]:
                cells.append(f"<td class='good'>✅ {_esc(r['expr'])}"
                             f"<small>（{r['attempts']}次"
                             f" · {r['tokens']:,} tok）</small></td>")
            elif r.get("status") == "truncated":
                cells.append("<td class='bad'>输出截断</td>")
            elif r.get("status") == "format":
                cells.append("<td class='bad'>格式错误</td>")
            elif r.get("budget_exceeded"):
                cells.append(f"<td class='bad'>⚠ 超预算：{_esc(r['expr'] or '—')}"
                             f"<small>（该次输出 {r.get('answer_completion_tokens', 0):,} tok"
                             f"，超过单次上限）</small></td>")
            else:
                cells.append(f"<td class='bad'>❌ {r['attempts']}次未答出"
                             f"<small> · {r['tokens']:,} tok</small></td>")
        detail_rows.append("<tr>" + "".join(cells) + "</tr>")

    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta_bits = " · ".join(_esc(f"{k}: {v}") for k, v in meta.items())
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>24点模型批量测试报告 · {generated}</title>
<style>
  body {{ font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
         margin: 24px auto; max-width: 1100px; color: #222; background: #fafbfd; }}
  h1 {{ font-size: 22px; }} h2 {{ font-size: 17px; margin-top: 28px; }}
  .meta {{ color: #777; font-size: 13px; margin-bottom: 18px; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff;
           font-size: 13px; box-shadow: 0 1px 3px rgba(0,0,0,.06); }}
  th, td {{ border: 1px solid #e3e7ee; padding: 6px 10px; text-align: left;
            vertical-align: top; }}
  th {{ background: #eef2fb; }}
  td.m {{ font-weight: bold; }}
  td.q {{ white-space: nowrap; }}
  .good {{ color: #1a7f37; }} .mid {{ color: #b58a00; }} .bad {{ color: #c0392b; }}
  .unsolvable {{ color: #999; font-size: 11px; }}
  small {{ color: #888; display: block; }}
</style>
</head>
<body>
<h1>24点模型批量测试报告</h1>
<div class="meta">生成时间 {generated}{' · ' + meta_bits if meta_bits else ''}</div>

<h2>模型战绩汇总（按共同题排名，正确率相同并列，总 Token 含全部调用）</h2>
<table>
<tr><th>排名</th><th>模型</th><th>做出 / 共同题</th><th>正确率</th><th>平均尝试次数</th>
    <th>总 Token</th><th>平均 Token/题</th><th>输入/输出 Token</th>
    <th>调用错误</th></tr>
{summary_rows}
</table>

<h2>逐题明细</h2>
<table>
<tr><th>题目</th>{head_cells}</tr>
{chr(10).join(detail_rows)}
</table>
</body>
</html>
"""


def rows_records(rows):
    """summarize 结果本身就是 list[dict]，这里只为按出现顺序取模型名。"""
    return rows


# ---------------------------------------------------------------- PDF

def _render_pdf(results, rows, meta, path):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                    TableStyle)

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    title_style = ParagraphStyle("title", fontName="STSong-Light", fontSize=16,
                                 leading=22, spaceAfter=4)
    meta_style = ParagraphStyle("meta", fontName="STSong-Light", fontSize=9,
                                leading=13, textColor=colors.grey)
    cell_style = ParagraphStyle("cell", fontName="STSong-Light", fontSize=8,
                                leading=11)
    head_style = ParagraphStyle("head", fontName="STSong-Light", fontSize=8.5,
                                leading=12)

    def P(text, style=cell_style):
        return Paragraph(_esc(text), style)

    doc = SimpleDocTemplate(str(path), pagesize=landscape(A4),
                            leftMargin=28, rightMargin=28,
                            topMargin=28, bottomMargin=28,
                            title="24点模型批量测试报告")

    story = [Paragraph("24点模型批量测试报告", title_style)]
    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta_bits = " · ".join(f"{k}: {v}" for k, v in meta.items())
    story.append(Paragraph(f"生成时间 {generated} · {meta_bits}", meta_style))
    story.append(Spacer(1, 10))

    # 汇总表
    story.append(Paragraph("模型战绩汇总（按共同题排名，正确率相同并列，总 Token 含全部调用）", title_style))
    summary_data = [[P(c, head_style) for c in
                     ("排名", "模型", "做出/共同题", "正确率", "平均尝试",
                      "总Token", "平均Token/题", "输入/输出Token", "错误")]]
    for rank, s in enumerate(rows, 1):
        avg_tokens = s.get("avg_tokens", s["tokens"] / s["total"] if s["total"] else 0)
        summary_data.append([
            P(s["rank"] or "—"), P(f"{s['model']}（全部 {s['all_solved']}/{s['completed']}）"), P(f"{s['solved']} / {s['total']}"),
            P(f"{s['rate']:.0%}" if s['total'] else "未排名"), P(f"{s['avg_attempts']:.1f}"),
            P(f"{s['all_tokens']:,}"),
            P(f"{avg_tokens:,.0f}"),
            P(f"{s.get('prompt_tokens', 0):,} / {s.get('completion_tokens', 0):,}"),
            P(s.get("errors") or "—")])
    story.append(Table(summary_data,
                       colWidths=[32, 165, 62, 52, 58, 75, 78, 118, 38],
                       style=TableStyle([
                           ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9d2e0")),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2fb")),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)])))
    story.append(Spacer(1, 16))

    # 明细表：每题一行，每模型一列
    models = list(dict.fromkeys(r["model"] for r in results))
    story.append(Paragraph("逐题明细", title_style))
    detail_data = [[P("题目", head_style)] + [P(m, head_style) for m in models]]
    by_q = {}
    for r in results:
        q = by_q.setdefault(r["q_index"], {"numbers": r["numbers"],
                                           "target": r["target"], "results": {}})
        q["results"][r["model"]] = r
    for qi, q in sorted(by_q.items()):
        row = [P(f"{qi}. {' '.join(map(str, q['numbers']))} → {q['target']}")]
        for m in models:
            r = q["results"].get(m)
            if r is None:
                row.append(P("—"))
            elif r["error"]:
                row.append(P(f"⚠ {r['error'][:60]}"))
            elif r["ok"]:
                row.append(P(f"✅ {r['expr']}"
                             f"（{r['attempts']}次/{r['tokens']:,}tok）"))
            else:
                label = {"truncated": "截断", "overrun": "超预算", "format": "格式错误"}.get(r.get("status"), "未答出")
                row.append(P(f"{r['attempts']}次 · {label}"
                             f"（{r['tokens']:,}tok）"))
        detail_data.append(row)

    q_width, rest = 120, 700
    model_width = rest / max(len(models), 1)
    story.append(Table(detail_data, colWidths=[q_width] + [model_width] * len(models),
                       style=TableStyle([
                           ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9d2e0")),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2fb")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)])))

    doc.build(story)


if __name__ == "__main__":
    # 自测：伪造一批结果生成报告，检查文件可正常产出
    fake = []
    for qi, (nums, tgt) in enumerate([([3, 8, 8, 3], "24"), ([1, 5, 5, 5], "24")], 1):
        for m in ["ModelA", "ModelB"]:
            fake.append({"model": m, "q_index": qi, "numbers": nums, "target": tgt,
                         "solvable": True, "ok": m == "ModelA" or qi == 2,
                         "expr": "8/(3-8/3)" if m == "ModelA" else None,
                         "attempts": 1 if m == "ModelA" else 3,
                         "error": None if m != "ModelB" or qi != 1 else "HTTP 429: 限流",
                         "seconds": 2.5, "tokens": 1500})
    h, p = make_report(fake, {"测试": "dry-run"})
    print("HTML:", h)
    print("PDF:", p, "存在:", p.exists(), "大小:", p.stat().st_size)
