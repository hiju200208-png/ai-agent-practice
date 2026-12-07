import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from evaluate import evaluate, load_dataset, score
from dashboard import ApiError, api, select_evaluation


CITE = {"document_id": "LAB-FALL", "version": 1, "page": 1}
CASE = {
    "question_id": "Q1", "category": "fall", "question": "What is the fall lab code?",
    "expected_answer": "LAB-FALL-01", "answerable": True, "expected_evidence": [CITE],
}


def make_payload(**changes):
    return {"dataset_id": "course-fixture", "dataset_version": "1", "data_type": "synthetic",
            "questions": [CASE], **changes}


def good_result(**changes):
    return {"mode": "OFFLINE", "status": "success", "trace_id": "synthetic-test",
            "answer": "LAB-FALL-01", "abstained": False, "citations": [CITE], "hits": [CITE],
            "latency_ms": 11.5, "input_tokens": 0, "output_tokens": 0, **changes}


class EvaluateTests(unittest.TestCase):
    def dataset(self, payload):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "fixture.json"
            file.write_text(json.dumps(payload), encoding="utf-8")
            return load_dataset(file)

    def test_dataset_schema_rejects_invalid_payloads(self):
        variants = [
            make_payload(dataset_id=" "), make_payload(data_type="real"),
            make_payload(questions=[]), make_payload(questions=[CASE, CASE]),
            make_payload(questions=[{**CASE, "answerable": "true"}]),
            make_payload(questions=[{**CASE, "expected_evidence": [{**CITE, "page": True}]}]),
            make_payload(questions=[{**CASE, "expected_evidence": []}]),
            make_payload(questions=[{**CASE, "answerable": False}]),
        ]
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.dataset(value)

    def test_request_failure_keeps_following_question_and_denominator(self):
        dataset, digest = self.dataset(make_payload(questions=[CASE, {**CASE, "question_id": "Q2"}]))
        outcomes = iter([requests.Timeout("internal connection detail"), good_result()])

        def fake_post(question, profile):
            self.assertEqual(profile, "improved")
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        result = evaluate(dataset, digest, "improved", fake_post)
        self.assertEqual(result["dataset_sha256"], digest)
        self.assertEqual(result["metrics"]["answer_accuracy"], .5)
        self.assertEqual(result["metrics"]["failure_rate"], .5)
        self.assertEqual(result["items"][0]["error"], "timeout")
        self.assertTrue(result["items"][1]["correct"])
        self.assertNotIn("internal connection", json.dumps(result))

    def test_invalid_result_is_counted_and_next_rows_continue(self):
        dataset, digest = self.dataset(make_payload(questions=[
            {**CASE, "question_id": f"Q{i}"} for i in range(5)
        ]))
        response_503 = requests.Response()
        response_503.status_code = 503
        response_503._content = b'{"trace_id":"00000000000000000000000000000001"}'
        outcomes = iter([
            requests.HTTPError("secret", response=response_503),
            json.JSONDecodeError("bad JSON", "", 0),
            good_result(hits=[{**CITE, "page": "1"}]),
            good_result(status="failed", abstained=False),
            good_result()
        ])

        def fake_post(*_):
            value = next(outcomes)
            if isinstance(value, Exception):
                raise value
            return value

        result = evaluate(dataset, digest, "baseline", fake_post)
        self.assertEqual([item["error"] for item in result["items"]],
                         ["http_503", "json_error", "schema_error", "system_error", None])
        self.assertEqual(result["metrics"]["failure_rate"], .8)
        self.assertEqual(result["items"][0]["trace_id"], "00000000000000000000000000000001")

    def test_metrics_exclude_undefined_and_include_available_latency(self):
        result = score([
            {"answerable": True, "correct": True, "evidence_correct": True,
             "retrieval_evidence_covered": True, "abstention_correct": False,
             "false_answer": False, "error": None, "latency_ms": 100,
             "input_tokens": 2, "output_tokens": 1},
            {"answerable": True, "correct": False, "evidence_correct": False,
             "retrieval_evidence_covered": False, "abstention_correct": False,
             "false_answer": False, "error": "timeout", "latency_ms": 900,
             "input_tokens": None, "output_tokens": None},
        ])
        self.assertIsNone(result["abstention_accuracy"])
        self.assertEqual(result["p50_ms"], 500)
        self.assertEqual(result["p95_ms"], 900)
        self.assertEqual(result["token_usage"], {"input": 2, "output": 1, "reported_items": 1})
        self.assertIsNone(score([])["failure_rate"])


class DashboardTests(unittest.TestCase):
    def test_selection_keeps_dataset_and_run_together(self):
        runs = [
            {"id": 3, "dataset_sha": "b", "result": {"profile": "improved"}},
            {"id": 2, "dataset_sha": "a", "result": {"profile": "improved"}},
            {"id": 1, "dataset_sha": "a", "result": {"profile": "baseline"}},
        ]
        rows, selected = select_evaluation(runs, "a", 1)
        self.assertEqual([row["id"] for row in rows], [1, 2])
        self.assertEqual(selected["id"], 1)
        self.assertEqual(select_evaluation(runs, "a", 3)[1]["id"], 2)

    def test_dashboard_api_error_is_bounded_and_sanitized(self):
        with patch("dashboard.session.request", side_effect=requests.Timeout("private URL")):
            with self.assertRaises(ApiError) as caught:
                api("GET", "/documents")
        self.assertNotIn("private URL", str(caught.exception))
        self.assertIn("/documents", str(caught.exception))


    def test_dataops_failure_does_not_block_evaluation_tab(self):
        from streamlit.testing.v1 import AppTest

        rows = [(4, "beta", "2", "BETA-ONLY"), (3, "alpha", "1", "ALPHA-RECENT"),
                (2, "alpha", "1", "ALPHA-OLD")]
        runs = [{"id": id_, "dataset_sha": sha, "result": {
            "dataset_id": "lab", "dataset_version": version, "metrics": {},
            "items": [{"question_id": question}],
        }} for id_, sha, version, question in rows]

        def fake_request(_method, url, **kwargs):
            response = requests.Response()
            response.status_code = 503 if url.endswith("/documents") else 200
            payload = runs if url.endswith("/evaluations") else []
            response._content = json.dumps(payload).encode()
            return response

        with patch("requests.Session.request", side_effect=fake_request):
            ui = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "dashboard.py"),
                                  default_timeout=60)  # first run in a new venv imports Streamlit cold
            ui.run()
            self.assertFalse(ui.exception)
            self.assertIn("HTTP 503", ui.error[0].value)
            self.assertTrue(any("선택 평가 실행 #4" in heading.value for heading in ui.subheader))
            ui.selectbox[2].select("alpha").run()
            self.assertTrue(any("선택 평가 실행 #3" in heading.value for heading in ui.subheader))
            ui.selectbox[3].select(2).run()
            self.assertTrue(any("선택 평가 실행 #2" in heading.value for heading in ui.subheader))
            self.assertIn("ALPHA-OLD", ui.json[-1].value)
            self.assertNotIn("BETA-ONLY", ui.json[-1].value)



if __name__ == "__main__":
    unittest.main()


class EvaluateSaveTests(unittest.TestCase):
    def test_save_keeps_result_without_provider_gate(self):
        # Regression (LIVE run 1): storing a run must not depend on LAB_MODE approvals.
        import io
        import contextlib
        import evaluate
        from unittest.mock import patch
        result = {"profile": "improved", "metrics": {}, "items": []}
        out = io.StringIO()
        with patch.dict("os.environ", {"LAB_MODE": "LIVE", "ENABLE_PAID_CALLS": "0", "DATABASE_URL": ""}),                 patch("psycopg.connect", side_effect=__import__("psycopg").OperationalError("down")),                 contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = evaluate.save("a" * 64, result)
        self.assertEqual(code, 1)
        self.assertIn('"run_id": null', out.getvalue())
        saved = sorted(Path(evaluate.__file__).with_name("data").joinpath("results").glob("evaluation-aaaaaaaaaaaa-improved-*.json"))
        self.assertTrue(saved)
        for path in saved:
            path.unlink()
