import unittest
from lesson21_lab import *

class Lesson21Tests(unittest.TestCase):
    def test_route(self):
        r=run("안전대 실제 수량")
        self.assertEqual(r["status"],"COMPLETED")
        self.assertEqual([x["node"] for x in r["trace"]],["route","retrieve","generate","validate"])
    def test_abstain_path(self):
        r=run("날씨")
        self.assertEqual([x["node"] for x in r["trace"]],["route","abstain"])
        self.assertTrue(r["abstained"])
    def test_fault(self):
        r=run("안전대 실제 수량",fault="retrieve")
        self.assertEqual(r["status"],"ERROR")
        self.assertEqual([x["node"] for x in r["trace"]],["route","retrieve"])
    def test_generation_fault(self):
        r=run("안전대 실제 수량",fault="generate")
        self.assertEqual(r["status"],"ERROR")
        self.assertNotIn("validate",[x["node"] for x in r["trace"]])
    def test_citation_fault(self):
        self.assertEqual(run("안전대 실제 수량",fault="citation")["error_code"],"EVIDENCE_MISMATCH")
    def test_command(self):
        self.assertEqual(command_demo()["value"],"routed->finished")
    def test_checkpoint(self):
        r=checkpoint_demo()
        self.assertEqual(r["A"]["history"],["안전대 실제 수량"])
        self.assertEqual(r["B"]["history"],["안전대 필요 수량"])
        self.assertGreater(r["A"]["history_count"],0)
    def test_isolation(self):
        self.assertEqual(isolation_demo()["cross_access"],"BLOCKED")
    def test_restart(self):
        self.assertEqual(restart_demo()["fresh"]["history"],[])
    def test_memory(self):
        r=memory_demo()
        self.assertEqual(len(r["snapshot"]["history"]),3)
        self.assertEqual(len(r["snapshot"]["context_preview"]),2)
        self.assertEqual(r["last"]["sources"],[])
        self.assertEqual(r["last"]["hits"],[])
        self.assertEqual(len(r["last"]["trace"]),2)
    def test_approval_wait(self):
        lab=ApprovalLab()
        r=lab.start("A","T")
        self.assertTrue(r["pending"])
        self.assertTrue(r["interrupt"])
        self.assertEqual(r["published"],0)
    def test_approve(self):
        r=approval_demo("approve")
        self.assertEqual(r["after"]["status"],"APPROVED")
        self.assertEqual(r["after"]["published"],1)
    def test_reject(self):
        r=approval_demo("reject")
        self.assertEqual(r["after"]["status"],"REJECTED")
        self.assertEqual(r["after"]["published"],0)
    def test_invalid(self):
        self.assertEqual(approval_demo("invalid")["after"]["status"],"INVALID_INPUT_BLOCKED")
    def test_wrong_owner(self):
        lab=ApprovalLab();lab.start("A","T")
        with self.assertRaises(PermissionError): lab.resume("B","T",True)
    def test_duplicate_resume(self):
        lab=ApprovalLab();lab.start("A","T");lab.resume("A","T",True)
        with self.assertRaises(ValueError): lab.resume("A","T",True)
    def test_evaluate(self):
        r=evaluate()
        self.assertEqual(len(r["rows"]),5)
        self.assertTrue(all(x["answer_correct"] and x["evidence_ids_correct"] and x["abstention_correct"] for x in r["rows"]))
        self.assertEqual(r["model_api_calls"],0)
    def test_stream(self):
        r=list(GRAPH.stream(L20.initial("날씨"),stream_mode="updates"))
        self.assertEqual([next(iter(e)) for e in r],["route","abstain"])

    def test_provenance_survives_next_turn(self):
        lab=SessionLab()
        lab.open("A","source-thread")
        first=lab.ask("A","source-thread","안전대 실제 수량")
        expected=[dict(x) for x in first["sources"]]
        self.assertTrue(expected)
        second=lab.ask("A","source-thread","날씨")
        self.assertEqual(second["sources"],[])
        snapshot=lab.snapshot("A","source-thread")
        self.assertEqual(snapshot["source_history"][0]["question"],"안전대 실제 수량")
        self.assertEqual(snapshot["source_history"][0]["sources"],expected)
        self.assertEqual(snapshot["sources"],[])
        self.assertTrue(all(all(k in item for k in ("document_id","source","page","version","chunk_id")) for item in expected))

    def test_provenance_isolation_and_memory_only_restart(self):
        lab=SessionLab()
        lab.open("A","a")
        lab.open("B","b")
        lab.ask("A","a","안전대 실제 수량")
        lab.ask("A","a","날씨")
        lab.ask("B","b","안전대 필요 수량")
        self.assertEqual(lab.snapshot("B","b")["source_history"],[])
        with self.assertRaises(PermissionError):
            lab.snapshot("B","a")
        fresh=SessionLab()
        fresh.open("A","a")
        self.assertEqual(fresh.snapshot("A","a")["source_history"],[])
