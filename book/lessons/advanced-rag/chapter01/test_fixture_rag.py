import unittest
from fixture_rag import run, evaluate

class FixtureTests(unittest.TestCase):
    def test_actual(self):
        self.assertEqual(run("안전대 실제 수량")["sources"][0]["id"], "FALL-01")
    def test_required(self):
        self.assertIn("10개", run("안전대 필요 수량")["answer"])
    def test_composite(self):
        self.assertEqual(len(run("안전대 실제 수량과 관리 절차")["sources"]), 2)
    def test_unknown(self):
        self.assertTrue(run("날씨")["abstained"])
    def test_ambiguous(self):
        self.assertTrue(run("안전대 수량")["abstained"])
    def test_budget(self):
        self.assertTrue(run("안전대 실제 수량과 관리 절차", 1)["abstained"])
    def test_evaluation(self):
        self.assertEqual(evaluate()["n"], 5)
        self.assertEqual(evaluate()["model_api_calls"], 0)
