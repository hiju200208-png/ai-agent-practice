import unittest
from lesson20_lab import run, compare, evaluate, demo_graph, GRAPH, initial

class Lesson20Tests(unittest.TestCase):
    def test_reducer(self):
        self.assertEqual(demo_graph().invoke({"events":[]}),{"value":"B","events":["A","B"]})
    def test_normal(self):
        r=run("안전대 실제 수량")
        self.assertEqual(r["status"],"COMPLETED")
        self.assertIn("8개",r["answer"])
        self.assertEqual(r["sources"][0]["document_id"],"FALL-01")
    def test_trace(self):
        self.assertEqual([x["node"] for x in run("안전대 실제 수량")["trace"]],["retrieve","generate","validate"])
    def test_composite(self):
        self.assertEqual(len(run("안전대 실제 수량과 관리 절차")["sources"]),2)
        self.assertTrue(run("안전대 실제 수량과 관리 절차",1)["abstained"])
    def test_unknown(self):
        for q in ("날씨","안전대 수량","안전대 실제 수량이 아닌 필요 수량 10개"):
            self.assertEqual(run(q)["status"],"ABSTAINED")
    def test_retrieve_fault(self):
        r=run("안전대 실제 수량",fault="retrieve")
        self.assertEqual(r["status"],"ERROR")
        self.assertEqual(r["sources"],[])
        self.assertEqual([x["status"] for x in r["trace"]],["ERROR","SKIPPED","SKIPPED"])
    def test_generate_fault(self):
        r=run("안전대 실제 수량",fault="generate")
        self.assertEqual(r["status"],"ERROR")
        self.assertTrue(r["abstained"])
    def test_citation_fault(self):
        r=run("안전대 실제 수량",fault="citation")
        self.assertEqual(r["error_code"],"EVIDENCE_MISMATCH")
        self.assertEqual(r["sources"],[])
        self.assertTrue(r["abstained"])
    def test_invalid(self):
        with self.assertRaises(ValueError): run(" ")
    def test_isolation(self):
        self.assertEqual(len(run("날씨")["trace"]),3)
        self.assertEqual(len(run("안전대 실제 수량")["trace"]),3)
    def test_compare(self):
        self.assertTrue(compare("안전대 실제 수량")["equal"])
    def test_evaluate(self):
        r=evaluate()
        self.assertEqual(len(r["rows"]),5)
        self.assertTrue(all(x["equivalent"] for x in r["rows"]))
        self.assertEqual(r["model_api_calls"],0)
    def test_stream(self):
        events=list(GRAPH.stream(initial("안전대 실제 수량"),stream_mode="updates"))
        self.assertEqual([next(iter(x)) for x in events],["retrieve","generate","validate"])
    def test_diagram(self):
        self.assertIn("retrieve",GRAPH.get_graph().draw_mermaid())
