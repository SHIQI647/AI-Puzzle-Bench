"""Offline regression tests for solver, grading, ranking and report replay."""
import itertools
import json
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import ai_play
import batch_test
import bench_core
import history
import question_bank
import report
import web_bench
from grading import check_expression, grade_response
from number_game import has_solution, solve_all

Q = dict(numbers=[2, 5, 7], target="24")


def response(text="2*(5+7)", count=64, finish="stop"):
    return dict(content=text, finish_reason=finish,
                usage=dict(completion_tokens=count, prompt_tokens=10, total_tokens=count+10))


def item(model, i, status="ok", budget=64):
    return dict(Q, model=model, q_index=i, status=status, budget=budget,
                attempts=1, tokens=70, completion_tokens=60, ok=status == "ok",
                seconds=1, error="failed" if status == "error" else None,
                expr="2*(5+7)", solvable=True)


class Grading(unittest.TestCase):
    def test_exact_and_invalid(self):
        for expr, nums, target, expected in [
            ("8/(3-8/3)", [3, 8, 8, 3], 24, True),
            ("1/2", [1, 2], "1/2", True),
            ("(2-5)*7", [2, 5, 7], -21, True),
            ("无解", [1]*6, 24, True),
            ("无解", [3, 3, 8, 8], 24, False),
            ("无解。", [1]*4, 24, False),
            ("2**3*3", [2, 3, 3], 24, False),
            ("49//2", [49, 2], 24, False),
            ("8*3", [3, 8, 8, 3], 24, False),
            ("2/(7-7)", [2, 7, 7], 24, False),
        ]:
            with self.subTest(expr=expr):
                self.assertEqual(check_expression(expr, nums, target)[0], expected)

    def test_three_entry_points(self):
        for reply, status in [
            (response(), "ok"), (response("-2*(5+7)"), "format"),
            (response("2*(5+7)=25"), "format"), (response("2*(5+7)\n说明"), "format"),
            (response("2*(5-7)"), "wrong"), (response(count=65), "overrun"),
            (response(finish="length"), "truncated"),
        ]:
            with self.subTest(status=status), patch.object(ai_play, "chat_detail", return_value=reply), \
                    patch.object(ai_play, "effective_max_tokens", return_value=64), \
                    patch.object(bench_core, "call_model", return_value=reply):
                single = ai_play.play_round(**Q, max_attempts=1, say=lambda *_: None)
                batch = batch_test.run_one(Q, "M", 1)
                web = bench_core.solve_one({}, "M", 64, 1, Q, {})
                self.assertEqual(single[0], status == "ok")
                for row in (batch, web):
                    self.assertEqual(row["status"], status)
                    self.assertEqual(row["ok"], status == "ok")
                    self.assertEqual(row["format_ok"], status != "format")

    def test_budget(self):
        resp = response(count=10)
        resp["usage"]["completion_tokens_details"] = {"reasoning_tokens": 65}
        g = grade_response(resp, **Q, budget=64)
        self.assertTrue(g["math_ok"] and g["format_ok"])
        self.assertFalse(g["budget_ok"])
        self.assertEqual(g["overrun_tokens"], 1)
        self.assertTrue(grade_response(resp, **Q, budget=0)["ok"])
        self.assertEqual(grade_response(response(finish="length"), **Q, budget=0)["status"], "truncated")

    def test_attempts_not_aggregated(self):
        with patch.object(bench_core, "call_model", side_effect=[response("2+5+7"), response()]):
            result = bench_core.solve_one({}, "M", 64, 1, Q, {"attempts": 2})
        self.assertTrue(result["ok"])
        self.assertEqual(result["completion_tokens"], 128)
        self.assertEqual(result["answer_completion_tokens"], 64)


class Game(unittest.TestCase):
    def test_search(self):
        for nums in itertools.combinations_with_replacement(range(1, 5), 3):
            for ops in ("+-*/", "-/", "*", "+"):
                self.assertEqual(has_solution(nums, 6, ops),
                                 bool(solve_all(nums, 6, ops, max_solutions=1)))
        self.assertTrue(has_solution([0, 2, 4], "1/2"))
        self.assertFalse(has_solution([1]*6, 24))

    def test_distinct(self):
        trees = solve_all([9, 8, 3], 24)
        distinct = solve_all([9, 8, 3], 24, distinct_text=True)
        self.assertGreater(len(trees), len(distinct))
        self.assertEqual([n.fmt() for n in distinct], list(dict.fromkeys(n.fmt() for n in trees)))

    def test_presets(self):
        for name, data in bench_core.load_presets().items():
            self.assertEqual(len(bench_core.prepare_questions(name, "")), len(data["questions"]))
        qs = bench_core.prepare_questions("standard20", "")
        self.assertEqual([sum(q["note"].startswith(s) for q in qs)
                          for s in ("简单", "中等", "困难", "极难")], [3, 7, 7, 3])
        examples = {(tuple(sorted(map(int, e["numbers"].split()))), Fraction(e["target"]))
                    for e in ai_play.EXAMPLES}
        self.assertFalse(examples.intersection(map(question_bank.question_key, qs)))

    def test_unique_models(self):
        from llm_request import unique_models
        standard = "deepseek-v4.1-flash"
        economy = standard + "-economy"
        self.assertEqual(unique_models([economy, " GLM-5.4 ", "glm-5.4", standard,
                                        "deepseek-v4-flash", "minimax-m4"]),
                         ["GLM-5.4", standard, "deepseek-v4-flash", "minimax-m4"])
        self.assertEqual(unique_models([economy]), [economy])

    def test_duplicates(self):
        self.assertFalse(question_bank.add_question([Q], "7 5 2", "48/2", "other")[0])
        with patch.object(web_bench, "model_caps", return_value={}), \
                patch.object(web_bench, "temperature_capability", return_value=dict(adjustable=True, locked_to=None)):
            cfg = web_bench.normalize_config(dict(preset="custom", custom="2 5 7 = 24\n5 7 2 = 48/2",
                                                   models=["A", "A"], budgets="64,64"))
        self.assertEqual(cfg["tasks"], 1)


class Ranking(unittest.TestCase):
    def test_partial_and_ties(self):
        rows = [item("A", 1), item("A", 2, "aborted"), item("B", 1),
                item("B", 2, "wrong"), item("C", 1, "error"), item("D", 3, budget=128)]
        first, second = bench_core.summarize(rows)
        self.assertEqual(first["common_questions"], [1])
        self.assertEqual(second["common_questions"], [3])
        self.assertEqual([r["rank"] for r in first["rows"]], [1, 1])
        self.assertEqual(first["unranked"][0]["model"], "C")
        self.assertEqual(first["rows"][1]["all_tokens"], 140)
        self.assertEqual(first["rows"][1]["tokens"], 70)
        self.assertEqual(first["rows"][1]["completed"], 2)
        self.assertEqual(batch_test.summarize(rows[:-1])[0]["total"], 1)

    def test_incompatible_and_no_common(self):
        r = [item("A", 1), item("B", 2)]
        self.assertFalse(bench_core.summarize(r)[0]["rows"])
        r.append(dict(item("B", 1, "error"), param_unsupported="temperature"))
        self.assertEqual(bench_core.summarize(r)[0]["rows"][0]["model"], "A")

    def test_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, b, temperature in [("run_1", 64, 0.2), ("run_2", 128, 0.2), ("run_3", 256, 1)]:
                cfg = dict(models=["A"], budgets=[b], preset="test", temperature=temperature)
                (folder / (name+".summary.json")).write_text(json.dumps(dict(
                    config=cfg, status="finished")), encoding="utf8")
                (folder / (name+".jsonl")).write_text(json.dumps(item("A", 1, budget=b)), encoding="utf8")
            d = history.history_data(folder, "run_2")
            self.assertEqual({p["budget"] for p in d["curves"]["A"]}, {64, 128})

    def test_reports(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(report, "REPORT_DIR", Path(tmp)):
            html, pdf = report.make_report([item("A", 1), item("B", 1, "error")])
            self.assertIn("未排名", html.read_text(encoding="utf8"))
            self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
