import unittest
from lesson22_lab import run, tool_demo, invalid_demo, evaluate, compare, TOOLS

class Lesson22Tests(unittest.TestCase):
    def test_tools(self):
        self.assertEqual(set(TOOLS),{"keyword_search","hybrid_search"})
    def test_message(self):
        r=tool_demo("keyword_search","안전대 실제 수량")
        self.assertEqual(r["request"][0]["id"],r["response"]["tool_call_id"])
    def test_invalid(self):
        self.assertEqual([x["error"] for x in invalid_demo()],["UNKNOWN_TOOL","INVALID_ARGS","INVALID_ARGS","INVALID_ARGS"])
    def test_actual(self):
        r=run("안전대 실제 수량")
        self.assertEqual(r["status"],"COMPLETED")
        self.assertIn("8개",r["answer"])
    def test_required(self):
        self.assertIn("10개",run("안전대 필요 수량")["answer"])
    def test_composite(self):
        r=run("안전대 실제 수량과 관리 절차")
        self.assertEqual(r["calls"],2)
        self.assertEqual({x["document_id"] for x in r["sources"]},{"FALL-01","MGMT-01"})
    def test_budget(self):
        r=run("안전대 실제 수량과 관리 절차",1)
        self.assertEqual(r["calls"],1)
        self.assertEqual(r["reason"],"BUDGET_EXHAUSTED")
        self.assertTrue(r["abstained"])
    def test_unknown(self):
        for q in ("날씨","안전대 수량","안전대 실제 수량이 아닌 필요 수량 10개"):
            r=run(q);self.assertTrue(r["abstained"]);self.assertEqual(r["calls"],0)
    def test_transient(self):
        r=run("안전대 실제 수량",fault="transient")
        self.assertEqual(r["calls"],2)
        self.assertEqual(r["status"],"COMPLETED")
    def test_permanent(self):
        r=run("안전대 실제 수량",fault="permanent")
        self.assertEqual(r["calls"],1)
        self.assertEqual(r["reason"],"TOOL_ERROR")
        self.assertEqual(r["sources"],[])
    def test_citation(self):
        r=run("안전대 실제 수량",fault="citation")
        self.assertEqual(r["reason"],"EVIDENCE_MISMATCH")
        self.assertEqual(r["sources"],[])
    def test_dedup(self):
        r=run("안전대 실제 수량과 관리 절차")
        self.assertEqual(len(r["hits"]),len({h["chunk_id"] for h in r["hits"]}))
        self.assertEqual(len(r["used"]),len(set(r["used"])))
    def test_paraphrase(self):
        r=run("안전대 보유 수량")
        self.assertEqual(r["question"],"안전대 보유 수량")
        self.assertIn("8개",r["answer"])
    def test_input(self):
        with self.assertRaises(ValueError): run(" ")
        with self.assertRaises(ValueError): run("x",3)
    def test_compare(self):
        self.assertEqual(compare("안전대 실제 수량")["prior"]["search_node_visits"],1)
    def test_evaluation(self):
        r=evaluate()
        self.assertEqual(len(r["rows"]),5)
        self.assertTrue(all(x["answer_correct"] and x["evidence_ids_correct"] and x["abstention_correct"] for x in r["rows"]))
        self.assertEqual(r["model_api_calls"],0)

    def test_tool_call_provenance(self):
        r=run("안전대 실제 수량과 관리 절차")
        self.assertEqual(len(r["evidence_trace"]),r["calls"])
        self.assertEqual([x["call_id"] for x in r["evidence_trace"]],[x["call_id"] for x in r["trace"]])
        for item in r["evidence_trace"]:
            for src in item["sources"]:
                self.assertTrue(all(k in src for k in ("document_id","source","page","version","chunk_id")))
        self.assertTrue(any(item["sources"] for item in r["evidence_trace"]))

    def test_error_has_no_fabricated_provenance(self):
        r=run("안전대 실제 수량",fault="permanent")
        self.assertEqual(r["sources"],[])
        self.assertEqual(r["evidence_trace"][0]["sources"],[])
        self.assertEqual(r["evidence_trace"][0]["call_id"],"call-1")

    def test_rejected_citation_retains_search_audit_only(self):
        r=run("안전대 실제 수량",fault="citation")
        self.assertEqual(r["sources"],[])
        self.assertEqual(r["reason"],"EVIDENCE_MISMATCH")
        self.assertTrue(r["evidence_trace"][0]["sources"])
