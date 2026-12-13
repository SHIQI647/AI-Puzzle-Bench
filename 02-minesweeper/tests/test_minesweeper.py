# -*- coding: utf-8 -*-
"""扫雷推理引擎、题库和判分的离线测试。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import minesweeper as ms
import minesweeper_bank as bank
import minesweeper_web as web


DEMO_CELLS = [[None, None, None], [1, 1, None]]
DEMO_MINES = [[1, 0, 0], [0, 0, 0]]


def demo_state():
    return ms.build_state(DEMO_CELLS, hidden_mines=DEMO_MINES,
                          difficulty="demo")


class Analysis(unittest.TestCase):
    def test_outline_demo(self):
        state = demo_state()
        self.assertEqual(ms.answer_string(state), "? ? S S")
        self.assertEqual(state["counts"], {"S": 2, "M": 0, "?": 2})
        self.assertEqual([tuple(p) for p in state["coordinates"]],
                         [(0, 0), (0, 1), (0, 2), (1, 2)])

    def test_simple_constraints(self):
        # 1 周围只有这个问号：必为雷
        a = ms.analyze([[1, None]])
        self.assertEqual(a["answer"], ["M"])
        # 没有任何数字线索：全部无法确定
        a = ms.analyze([[None, None]])
        self.assertEqual(a["answer"], ["?", "?"])
        # 一个 1 约束三个问号：三个都无法确定
        a = ms.analyze([[1, None], [None, None]])
        self.assertEqual(a["answer"], ["?", "?", "?"])
        # 0 强制安全，另一个 1 又要求它是雷：矛盾
        a = ms.analyze([[0, None, 1]])
        self.assertFalse(a["valid"])

    def test_hidden_board_does_not_change_answer(self):
        # 同一个盘面，隐藏雷换一种合法摆法，标准答案必须一致
        cells = [[1, None], [None, None]]
        a = ms.analyze(cells)
        self.assertEqual(a["answer"], ["?", "?", "?"])

    def test_order_is_row_major(self):
        a = ms.analyze([[1, 1, None], [None, None, None]])
        self.assertEqual(a["coordinates"], [(0, 2), (1, 0), (1, 1), (1, 2)])


class ParsingAndGrading(unittest.TestCase):
    def setUp(self):
        self.state = demo_state()

    def test_correct(self):
        for text in ("? ? S S", "?,?,S,S", "? ? s s", "？ ？ S S",
                     "未知 未知 安全 安全", "  ? ? S S  \n"):
            with self.subTest(text=text):
                g = ms.grade_answer(self.state, text)
                self.assertEqual(g["status"], "ok", g["detail"])
                self.assertEqual(g["metrics"]["correct"], 4)

    def test_wrong_and_metrics(self):
        # 把两个不确定格猜成安全：即使隐藏棋盘恰好安全，也必须判错
        g = ms.grade_answer(self.state, "S S S S")
        self.assertEqual(g["status"], "wrong")
        self.assertEqual(g["metrics"]["false_safe"], 2)
        self.assertEqual(g["metrics"]["ambiguous_as_safe"], 2)
        self.assertEqual(g["metrics"]["by_true"][ms.UNKNOWN],
                         {"total": 2, "correct": 0, "rate": 0.0})

    def test_guessing_hidden_board_is_still_wrong(self):
        # 大纲验收点：隐藏雷在 (1,1)，但前两格无法区分谁是雷；
        # 即使模型猜中隐藏棋盘答 M，也必须因为该格应标 ? 而判错。
        g = ms.grade_answer(self.state, "M ? S S")
        self.assertEqual(g["status"], "wrong")
        self.assertEqual(g["metrics"]["mismatches"][0],
                         {"index": 0, "coord": [0, 0],
                          "expected": "?", "answer": "M"})

    def test_format(self):
        for text in ("", "? ? S", "? ? S S 说明", "S X S S",
                     "```\n? ? S S\n```"):
            with self.subTest(text=text):
                g = ms.grade_answer(self.state, text)
                self.assertEqual(g["status"], "format", g)
                self.assertFalse(g["ok"])

    def test_budget_and_truncation(self):
        resp = dict(content="? ? S S", finish_reason="stop",
                    usage=dict(completion_tokens=10, prompt_tokens=5,
                               total_tokens=15))
        self.assertEqual(ms.grade_response(resp, self.state, 100)["status"], "ok")
        resp["usage"]["completion_tokens"] = 101
        self.assertEqual(ms.grade_response(resp, self.state, 100)["status"],
                         "overrun")
        resp["usage"]["completion_tokens"] = 10
        resp["finish_reason"] = "length"
        self.assertEqual(ms.grade_response(resp, self.state, 100)["status"],
                         "truncated")


class Generation(unittest.TestCase):
    def test_deterministic(self):
        a = ms.generate(seed=12345, difficulty="medium")
        b = ms.generate(seed=12345, difficulty="medium")
        self.assertEqual(a["cells"], b["cells"])
        self.assertEqual(a["answer"], b["answer"])
        self.assertEqual(a["hidden_mines"], b["hidden_mines"])

    def test_difficulty_categories(self):
        for difficulty in ("easy", "medium", "hard"):
            spec = ms.DIFFICULTY_SPECS[difficulty]
            for seed in range(1, 16):
                with self.subTest(difficulty=difficulty, seed=seed):
                    s = ms.generate(seed=seed, difficulty=difficulty)
                    self.assertNotIn("relaxed", s.get("generation", {}))
                    self.assertGreaterEqual(s["counts"][ms.S], spec["min_safe"])
                    self.assertGreaterEqual(s["counts"][ms.M], spec["min_mine"])
                    self.assertGreaterEqual(s["counts"][ms.UNKNOWN],
                                            spec["min_ambiguous"])
                    self.assertEqual(len(s["answer"]),
                                     len(ms.unknown_coordinates(s["cells"])))
                    self.assertEqual(s["answer"], ms.analyze(s["cells"])["answer"])

    def test_hidden_mines_consistent(self):
        for difficulty in ("easy", "medium", "hard"):
            for seed in range(1, 6):
                s = ms.generate(seed=seed, difficulty=difficulty)
                rows, cols = s["rows"], s["cols"]
                for r in range(rows):
                    for c in range(cols):
                        if s["cells"][r][c] is not None:
                            expected = sum(
                                1 for nr, nc in ms.neighbors(r, c, rows, cols)
                                if s["hidden_mines"][nr][nc])
                            self.assertEqual(s["cells"][r][c], expected)
                # M 格在实际雷图中一定是雷，S 格一定安全
                for (r, c), label in zip(ms.unknown_order(s), s["answer"]):
                    if label == ms.M:
                        self.assertEqual(s["hidden_mines"][r][c], 1)
                    elif label == ms.S:
                        self.assertEqual(s["hidden_mines"][r][c], 0)

    def test_prompt_does_not_leak_answer(self):
        s = ms.generate(seed=7, difficulty="medium")
        prompt = ms.build_user_prompt(s, 1024)
        self.assertNotIn("hidden_mines", prompt)
        self.assertNotIn("隐藏雷", prompt)
        self.assertNotIn("标准答案", prompt)
        self.assertIn(ms.format_board(s), prompt)
        self.assertIn(f"共 {len(s['answer'])} 个", prompt)


class QuestionBank(unittest.TestCase):
    def test_demo_question(self):
        q = bank.demo_question()
        self.assertEqual(q["qid"], "minesweeper-demo-01")
        self.assertEqual(ms.answer_string(q["state"]), "? ? S S")
        self.assertTrue(bank.validate_question(q))

    def test_build_small_bank(self):
        data = bank.build_bank(quick_count=3, standard_count=4, seed_base=99)
        self.assertEqual(len(data["presets"]["demo"]["questions"]), 1)
        self.assertEqual(len(data["presets"]["quick"]["questions"]), 3)
        self.assertEqual(len(data["presets"]["standard"]["questions"]), 4)
        seen = set()
        for preset in ("quick", "standard"):
            for q in data["presets"][preset]["questions"]:
                self.assertTrue(bank.validate_question(q))
                key = bank._visible_key(q["state"])
                self.assertNotIn(key, seen)
                seen.add(key)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bank.json"
            bank.save_bank(data, path)
            loaded = bank.load_bank(path)
            self.assertEqual(json.dumps(loaded, ensure_ascii=False),
                             json.dumps(data, ensure_ascii=False))

    def test_default_bank_if_present(self):
        if not bank.BANK_PATH.exists():
            self.skipTest("默认题库尚未生成")
        data = bank.load_bank()
        expected = {"demo": 1, "quick": 5, "standard": 20}
        for preset, count in expected.items():
            self.assertEqual(len(data["presets"][preset]["questions"]), count)
            for q in data["presets"][preset]["questions"]:
                self.assertTrue(bank.validate_question(q))


class WebConfigAndHistory(unittest.TestCase):
    def test_normalize_demo(self):
        cfg = web.normalize_config({
            "models": ["FakeModel"], "preset": "demo", "budgets": "512",
            "temperature": 0.2, "workers": 2, "timeout": 60,
        })
        self.assertEqual(cfg["tasks"], 1)
        self.assertEqual(len(cfg["questions"]), 1)
        self.assertEqual(cfg["models"], ["FakeModel"])

    def test_history_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            result = {"qid": "q1", "model": "Fake", "budget": 512,
                      "status": "ok", "tokens": 12}
            (folder / "run_x.jsonl").write_text(
                json.dumps(result, ensure_ascii=False) + "\n", encoding="utf8")
            summary = {
                "run_id": "abc123",
                "config": {"preset": "demo", "models": ["Fake"],
                           "question_count": 1},
                "summary": [], "totals": {"solved": 1, "total": 1},
                "status": "finished",
                "result_file": str(folder / "run_x.jsonl"),
            }
            (folder / "run_x.summary.json").write_text(
                json.dumps(summary, ensure_ascii=False), encoding="utf8")
            with patch.object(web, "REPORT_DIR", folder):
                runs = web.list_history()
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["run_id"], "abc123")
                detail = web.load_history("abc123")
                self.assertEqual(len(detail["results"]), 1)
                self.assertEqual(detail["results"][0]["qid"], "q1")


if __name__ == "__main__":
    unittest.main()