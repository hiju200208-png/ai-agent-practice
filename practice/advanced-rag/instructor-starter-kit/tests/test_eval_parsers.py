"""Parser comparison harness (STEP 07). OFFLINE only; LIVE is exercised with a fake embedder."""
import json
import socket

import pytest

import scripts.eval_parsers as ev
from scripts.pdf_parsers import PARSERS
from tests import pdf_fixtures as fx
from tests.test_ingest_pipeline import BROKEN, fake_parser
from tests.test_pdf_quality import KOREA1_PAGES

PAGES = ["보호구 착용 상태 점검. 높이 작업 비상 조치 확인 사항 정리.",
         "추락 방지 작업 주요 조치와 작업 전 교육 내용 정리.",
         "안전대 착용 전 점검사항: 죔줄 고리 벨트 상태 확인."]
QUESTIONS = [{"question": "안전대 착용 전 점검사항은 무엇인가요?", "gold_pages": [3]}]


def test_retrieval_metrics():
    assert ev.retrieval_metrics([3, 1, 2], {3}, 4) == {"gold_rank": 1, "hit@1": 1.0, "hit@3": 1.0, "mrr": 1.0, "recall@4": 1.0}
    m = ev.retrieval_metrics([1, 2, 3], {3}, 2)
    assert (m["gold_rank"], m["hit@1"], m["hit@3"], round(m["mrr"], 4), m["recall@2"]) == (3, 0.0, 1.0, 0.3333, 0.0)
    assert ev.retrieval_metrics([1, 2], {3}, 4)["gold_rank"] is None
    assert ev.retrieval_metrics([1, 3, 2], {2, 3}, 2)["recall@2"] == 0.5
    assert ev.cosine([1, 0], [0, 1]) == 0 and ev.cosine([0, 0], [1, 1]) == 0


def test_offline_comparison_is_controlled_and_makes_no_external_call(tmp_path, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("network access in OFFLINE evaluation")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(fx.latin_pdf([["synthetic"]]))
    parsers = {"pypdf": fake_parser("pypdf", [BROKEN] * 3), "pypdfium2": fake_parser("pypdfium2", PAGES)}
    embed = ev.CountingEmbedder(ev.offline_embed, external=False)
    r = ev.evaluate(pdf, QUESTIONS, embed, top_k=4, parsers=parsers)
    assert r["mode"] == "OFFLINE" and r["external_api_calls_total"] == 0
    assert r["chunking"] == {"size": 1000, "step": 800, "overlap": 200} and r["top_k"] == 4
    res = r["results"]
    assert res["pypdf"]["gate_status"] == "FAIL" and res["pypdf"]["page_success_rate"] == 0.0
    assert res["pypdfium2"]["gate_status"] == "PASS" and res["pypdfium2"]["page_success_rate"] == 1.0
    assert res["auto"]["parser"] == "pypdfium2"
    assert res["pypdfium2"]["questions"][0]["gold_rank"] == 1 and res["pypdfium2"]["summary"]["mrr"] == 1.0
    assert res["pypdfium2"]["chunks"] == res["pypdf"]["chunks"] == 3
    assert all(v["embedding_api_calls"] == 0 for v in res.values())
    assert "안전대" not in json.dumps(r, ensure_ascii=False)  # metrics only, no document text


def test_all_fail_auto_reports_no_admitted_text(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(fx.latin_pdf([["x"]]))
    parsers = {"pypdf": fake_parser("pypdf", [BROKEN]), "pypdfium2": fake_parser("pypdfium2", [""])}
    r = ev.evaluate(pdf, QUESTIONS, ev.CountingEmbedder(ev.offline_embed, False), strategies=("auto",), parsers=parsers)
    assert r["results"]["auto"]["chunks"] == 0 and r["results"]["auto"]["gate_status"] == "FAIL"


def test_live_requires_explicit_approval(tmp_path):
    q = tmp_path / "q.json"
    q.write_text(json.dumps(QUESTIONS, ensure_ascii=False), encoding="utf-8")
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(fx.latin_pdf([["x"]]))
    called = []
    with pytest.raises(SystemExit) as e:
        ev.main([str(pdf), "--questions", str(q), "--mode", "live"], live_factory=lambda: called.append(1))
    assert e.value.code == 2 and called == []


def test_live_path_counts_api_calls_with_fake_embedder(tmp_path):
    q = tmp_path / "q.json"
    q.write_text(json.dumps(QUESTIONS, ensure_ascii=False), encoding="utf-8")
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(fx.korean_tounicode_pdf([["안전대 착용 전 점검사항 확인 작업"]]))
    out = tmp_path / "r.json"
    # B03-23D: this one-line page is a LOW_TEXT WARN; LIVE now requires the explicit quality approval
    # (--allow-warn), exactly like ingest.py. Expected values below are unchanged.
    assert ev.main([str(pdf), "--questions", str(q), "--mode", "live", "--approve-live-api-cost", "--allow-warn",
                    "--strategies", "pypdf", "--out", str(out)], live_factory=lambda: ev.offline_embed) == 0
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["mode"] == "LIVE" and r["external_api_calls_total"] == 2   # questions batch + chunks batch
    assert r["results"]["pypdf"]["embedding_api_calls"] == 1
