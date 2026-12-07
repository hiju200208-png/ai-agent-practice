import unittest
from lesson19_lab import *

class Lesson19Tests(unittest.TestCase):
    def test_bm25(self):
        self.assertEqual(bm25("안전대 실제 수량",corpus())[0]["document_id"],"FALL-01")
    def test_rrf(self):
        d=corpus()[0]
        self.assertEqual(len(rrf([[d],[d]])),1)
        self.assertAlmostEqual(rrf([[d],[d]])[0]["score"],2/61)
    def test_filter(self):
        self.assertEqual(filter_demo()["eligible"],[{"id":"FALL-01","version":"v2","active":True,"domain":"fall"}])
    def test_rewrite(self):
        self.assertEqual(rewrite("안전대 보유 수량"),"안전대 실제 수량")
    def test_preservation(self):
        q="안전대 실제 수량이 아닌 필요 수량 10개"
        self.assertEqual(rewrite(q),q)
    def test_rerank(self):
        docs=corpus()
        self.assertEqual(rerank("안전대 필요 수량",docs)[0]["document_id"],"FALL-02")
    def test_baseline(self):
        q="안전대 실제 수량"
        self.assertEqual(ask(q,"baseline"),L18.CHAIN.invoke({"question":q,"k":3}))
    def test_unknown(self):
        self.assertTrue(ask("날씨")["abstained"])
    def test_ambiguous(self):
        self.assertTrue(ask("안전대 수량")["abstained"])
    def test_unsupported(self):
        self.assertTrue(ask("안전대 실제 수량이 아닌 필요 수량 10개")["abstained"])
    def test_composite(self):
        self.assertTrue(ask("안전대 실제 수량과 관리 절차",k=1)["abstained"])
        self.assertEqual(len(ask("안전대 실제 수량과 관리 절차",k=3)["sources"]),2)
    def test_paraphrase(self):
        r=ask("안전대 보유 수량")
        self.assertEqual(r["question"],"안전대 보유 수량")
        self.assertIn("8개",r["answer"])
    def test_eval(self):
        r=evaluate()
        self.assertEqual(set(r["profiles"]),set(PROFILES))
        for p in r["profiles"].values():
            self.assertEqual(len(p["rows"]),5)
            self.assertEqual(p["metrics"]["hit_at_k"]["n"],3)
            self.assertEqual(p["metrics"]["abstention_correct"]["n"],5)
    def test_tune(self):
        self.assertEqual(tune("안전대 실제 수량")["local_searches"],1)
