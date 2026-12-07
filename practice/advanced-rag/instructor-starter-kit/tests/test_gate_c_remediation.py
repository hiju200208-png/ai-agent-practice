"""Gate C / C-4 remediation (IMP-47, IMP-48, IMP-49): hybrid data mode, notice separation, material metadata,
candidate expansion and final evidence selection. Offline: real SDK clients over httpx.MockTransport, no network.

The documents and questions here are independent of the C-4 evaluation set (no evaluation document, page or
question is referenced), so the rules are checked for generality, not fitted to that set.
"""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import api.index as poc
from scripts import evidence as ev
from scripts.adapters import MockEmbedder, MockRepository
from scripts.doc_service import process_document
from tests import pdf_fixtures as fx
from tests.offline_helpers import TOKEN, Upstream, offline, upstream  # noqa: F401 (fixtures)

NOTICE = "연습용 가상 문서 실제 규정 아님"
A, B, C, LEG = "a" * 64, "b" * 64, "c" * 64, "d" * 64


@pytest.fixture(autouse=True)
def clean_mode(monkeypatch):
    for k in ("RAG_DATA_MODE", "ONLINE_INGEST_MODE", "RETRIEVAL_RPC"):
        monkeypatch.delenv(k, raising=False)


def row(qi, rank, doc, page, content, material="synthetic", notice=NOTICE, sim=0.5):
    sha = {"doc-a": A, "doc-b": B, "doc-c": C, None: LEG}[doc]
    return {"query_index": qi, "rank": rank, "id": f"{sha}:{page}:0", "source": f"{doc}.pdf", "page": page,
            "content": content, "similarity": sim, "document_id": f"{doc}@v1" if doc else None,
            "document_key": doc, "version": 1 if doc else None,
            "material": material if doc else None, "notice": notice if doc else None}


# ---------------- question parts (composite questions) ----------------
@pytest.mark.parametrize("q, n", [
    ("사다리 작업 높이는 몇 미터까지이고, 안전모 턱끈은 어떻게 조이나요?", 2),
    ("용접 작업 전 소화기는 어디에 두며, 불티 비산 방지포는 몇 장 깔아야 하나요?", 2),
    ("굴착면 기울기는 얼마인가요? 흙막이 점검은 언제 하나요?", 2),
    ("분전반 잠금 장치는 누가 해제하나요 그리고 해제 기록은 어디에 남기나요?", 2),
])
def test_r01_composite_questions_split(q, n):
    parts = ev.question_parts(q)
    assert len(parts) == n and all(len(p) >= 6 for p in parts)


@pytest.mark.parametrize("q", [
    "안전대 고리는 어디에 걸어야 하나요?",
    "보호구를 착용하고 작업해야 하는 구역은 어디인가요?",       # "하고" without a comma joint: one question
    "A, B, C 등급 중 어느 등급의 장갑을 쓰나요?",               # comma list, not a clause joint
    "점검하고, 끝?",                                             # fragment too short to be a question
    "오늘 날씨는?",
])
def test_r02_single_questions_not_split(q):
    assert ev.question_parts(q) == []


def test_r03_parts_capped():
    q = "첫째 설비 점검은 몇 개이고, 둘째 설비 점검은 무엇이며, 셋째 설비 점검은 어디인가요?"
    assert len(ev.question_parts(q)) == ev.MAX_PARTS


# ---------------- notice separation ----------------
def test_r04_strip_notice_whitespace_insensitive_and_source_unchanged():
    content = f"{NOTICE}\n발판 폭은 40센티미터 이상이다"
    assert ev.strip_notice(content, NOTICE) == "발판 폭은 40센티미터 이상이다"
    spaced = ev.strip_notice(content.replace(" ", "  "), NOTICE)
    assert "연습용" not in spaced and "40센티미터" in spaced
    assert ev.strip_notice(content, None) == content and ev.strip_notice("본문", "") == "본문"


def test_r05_notice_only_chunk_is_not_evidence():
    rows = [row(0, 1, "doc-a", 1, NOTICE), row(0, 2, "doc-b", 1, f"{NOTICE}\n난간 높이는 120센티미터이다")]
    picked = ev.select_evidence(rows, n_queries=1)
    assert [p["id"] for p in picked] == [f"{B}:1:0"] and NOTICE not in picked[0]["content"]
    assert picked[0]["material"] == "synthetic" and picked[0]["notice"] == NOTICE


# ---------------- final selection ----------------
def test_r06_single_question_keeps_rank_order_and_k():
    rows = [row(0, i, "doc-a" if i % 2 else "doc-b", i, f"사실 {i}") for i in range(1, 9)]
    picked = ev.select_evidence(rows, n_queries=1)
    assert [p["rank"] for p in picked] == [1, 2, 3, 4] and len(picked) == ev.FINAL_K


def test_r07_composite_round_robin_beats_dominant_distractor():
    # The whole question's list is dominated by a distractor document (doc-c); each part's best chunk must still be
    # among the final 4: candidate expansion (per-part lists) is separate from final selection.
    rows = [row(0, i, "doc-c", i, f"방해 문서 {i}") for i in range(1, 9)]
    rows += [row(1, 1, "doc-a", 2, "첫째 사실"), row(1, 2, "doc-c", 1, "방해 문서 1")]
    rows += [row(2, 1, "doc-c", 2, "방해 문서 2"), row(2, 2, "doc-b", 2, "둘째 사실")]
    picked = ev.select_evidence(rows, n_queries=3)
    ids = [p["id"] for p in picked]
    assert len(ids) == 4 and f"{A}:2:0" in ids and f"{B}:2:0" in ids


def test_r08_duplicate_text_and_ids_removed():
    rows = [row(0, 1, "doc-a", 1, f"{NOTICE}\n같은 문장"), row(0, 2, "doc-b", 1, "같은 문장"),
            row(0, 3, "doc-a", 1, "같은 문장"), row(0, 4, "doc-c", 1, "다른 문장")]
    assert [p["id"] for p in ev.select_evidence(rows, n_queries=1)] == [f"{A}:1:0", f"{C}:1:0"]


def test_r09_materials_one_per_document_legacy_unlisted():
    rows = [row(0, 1, "doc-a", 1, "가"), row(0, 2, "doc-a", 2, "나"), row(0, 3, None, 1, "실제 문서 근거"),
            row(0, 4, "doc-b", 1, "다", material="real", notice=None)]
    m = ev.materials(ev.select_evidence(rows, n_queries=1))
    assert m == [{"document_id": "doc-a@v1", "material": "synthetic", "notice": NOTICE},
                 {"document_id": "doc-b@v1", "material": "real", "notice": None}]


# ---------------- data mode / IMP-47 ----------------
def test_r10_data_mode_rules(monkeypatch):
    assert poc.data_mode() == "legacy"
    monkeypatch.setenv("ONLINE_INGEST_MODE", "supabase")
    assert poc.data_mode() == "hybrid"
    monkeypatch.setenv("RAG_DATA_MODE", "legacy")
    with pytest.raises(ValueError):
        poc.data_mode()
    monkeypatch.delenv("ONLINE_INGEST_MODE")
    monkeypatch.setenv("RAG_DATA_MODE", "bogus")
    with pytest.raises(ValueError):
        poc.data_mode()
    monkeypatch.setenv("RAG_DATA_MODE", "hybrid")
    assert poc.hybrid_rpc() == "poc_match_active_chunks_multi"
    monkeypatch.setenv("RETRIEVAL_RPC", "poc_match_chunks")
    with pytest.raises(ValueError):
        poc.hybrid_rpc()


class HybridUpstream(Upstream):
    def __init__(self, rows):
        super().__init__()
        self.rows, self.multi_req = rows, []

    def handler(self, request):
        if request.url.host == "db.test" and request.url.path.endswith("/rpc/poc_match_active_chunks_multi"):
            self.multi_req.append(request)
            return httpx.Response(200, json=self.rows)
        return super().handler(request)


@pytest.fixture
def hybrid(upstream, monkeypatch):
    rows = [row(0, 1, "doc-a", 1, f"{NOTICE}\n발판 폭은 40센티미터 이상이다"), row(0, 2, None, 3, "실제 문서 근거"),
            row(1, 1, "doc-a", 1, f"{NOTICE}\n발판 폭은 40센티미터 이상이다"), row(2, 1, "doc-b", 2, "난간 높이는 120센티미터이다")]
    up = HybridUpstream(rows)
    monkeypatch.setattr(poc, "_transport", lambda: httpx.MockTransport(up.handler))
    monkeypatch.setenv("RAG_DATA_MODE", "hybrid")
    return up


def live(q):
    return TestClient(poc.app).post("/api/query", json={"question": q, "live": True},
                                    headers={"Authorization": "Bearer " + TOKEN})


@pytest.mark.parametrize("env", [{"RAG_DATA_MODE": "hybrid", "RETRIEVAL_RPC": "poc_match_chunks"},
                                 {"ONLINE_INGEST_MODE": "supabase", "RETRIEVAL_RPC": "poc_match_chunks"},
                                 {"ONLINE_INGEST_MODE": "supabase", "RAG_DATA_MODE": "legacy"},
                                 {"RAG_DATA_MODE": "bogus"}])
def test_r11_misconfigured_mode_fails_closed_before_any_provider_call(upstream, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    r = live("발판 폭은 얼마인가요?")
    assert r.status_code == 503
    assert not upstream.emb_req and not upstream.chat_req and not upstream.rpc_req and not upstream.other


def test_r12_hybrid_one_embedding_one_rpc_one_llm_and_parts_batched(hybrid):
    r = live("발판 폭은 몇 센티미터이고, 난간 높이는 얼마인가요?")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(hybrid.emb_req) == 1 and len(hybrid.multi_req) == 1 and len(hybrid.chat_req) == 1 and not hybrid.rpc_req
    assert len(json.loads(hybrid.emb_req[0].content)["input"]) == 3          # question + 2 parts, one request
    args = json.loads(hybrid.multi_req[0].content)
    assert len(args["query_embeddings"]) == 3 and args["match_count"] == ev.CANDIDATES and args["include_legacy"] is True
    assert body["usage"]["http_requests"] == {"embedding": 1, "db": 1, "llm": 1}
    assert body["usage"]["embedding_calls"] == 1 and body["usage"]["llm_calls"] == 1
    assert [s["id"] for s in body["sources"]] == [f"{A}:1:0", f"{B}:2:0", f"{LEG}:3:0"]


def test_r13_hybrid_prompt_separates_notice_and_material_mixed_with_real(hybrid):
    body = live("발판 폭은 몇 센티미터이고, 난간 높이는 얼마인가요?").json()
    sent = json.loads(hybrid.chat_req[0].content)["messages"]
    system, human = sent[0]["content"], json.loads(sent[1]["content"])
    assert "합성" in system and "보류" in system and "notice" in system and "실제 법령" in system
    assert all(NOTICE not in e["content"] for e in human["evidence"])
    mats = {e["id"]: e["material"] for e in human["evidence"]}
    assert mats == {f"{A}:1:0": "synthetic", f"{B}:2:0": "synthetic", f"{LEG}:3:0": "unclassified"}
    assert human["source_materials"][0] == {"document_id": "doc-a@v1", "material": "synthetic", "notice": NOTICE}
    # the user is told what the answer rests on; the legacy (real) document is not labelled synthetic
    assert {m["document_id"] for m in body["materials"]} == {"doc-a@v1", "doc-b@v1"}
    assert {s["id"]: s.get("material") for s in body["sources"]}[f"{LEG}:3:0"] is None


def test_r14_legacy_mode_prompt_and_rpc_unchanged(upstream):
    r = live("안전대 점검")
    assert r.status_code == 200 and "materials" not in r.json()
    sent = json.loads(upstream.chat_req[0].content)["messages"]
    assert sent[0]["content"] == poc.LEGACY_SYSTEM
    assert set(json.loads(sent[1]["content"])) == {"role", "question", "evidence"}
    assert len(upstream.rpc_req) == 1 and json.loads(upstream.rpc_req[0].content)["match_count"] == 4


def test_r15_hybrid_mock_query_unchanged(monkeypatch):
    monkeypatch.setenv("RAG_DATA_MODE", "hybrid")
    r = TestClient(poc.app).post("/api/query", json={"question": "안전대 점검"})
    assert r.status_code == 200 and r.json()["mode"] == "MOCK" and r.json()["sources"] == []


# ---------------- material metadata at registration ----------------
def test_r16_material_metadata_stored_and_validated(tmp_path):
    p = tmp_path / "m.pdf"
    p.write_bytes(fx.korean_tounicode_pdf([[NOTICE, "발판 폭은 40센티미터 이상이다", "작업 전 추락 방지 조치 확인",
                                            "보호구 착용 상태 점검 항목 확인"]]))
    import hashlib
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    repo = MockRepository(tmp_path / "store.json")
    res = process_document(p, sha256=sha, repo=repo, embedder=MockEmbedder(1536), document_key="m", filename="m.pdf",
                           origin="local-batch", dim=1536, material="synthetic", notice=NOTICE)
    assert res["status"] == "DONE"
    rec = repo.documents[res["document_id"]]
    assert rec["material"] == "synthetic" and rec["notice"] == NOTICE
    for bad in ({"material": "fake"}, {"notice": ""}, {"notice": "x" * 501}):
        with pytest.raises(ValueError):
            process_document(p, sha256=sha, repo=repo, embedder=MockEmbedder(1536), document_key="m", filename="m.pdf",
                             origin="local-batch", dim=1536, **bad)


def test_r17_batch_cli_notice_validated(tmp_path):
    from scripts import batch_ingest
    p = tmp_path / "x.pdf"
    p.write_bytes(fx.korean_tounicode_pdf([["발판 폭은 40센티미터 이상이다"]]))
    with pytest.raises(SystemExit) as e:
        batch_ingest.main([str(p), "--manifest", str(tmp_path / "m.json"), "--notice", "  "])
    assert e.value.code == 2


def test_r18_migration_003_is_additive():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "supabase/migrations/003_gate_c_material_metadata.sql").read_text(encoding="utf-8")
    body = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--")).lower()
    assert "poc_match_chunks(" not in body and "alter table public.poc_chunks" not in body
    assert "delete " not in body and "truncate" not in body and "drop " not in body
    assert "grant execute on function public.poc_match_active_chunks_multi(jsonb, integer, boolean) to service_role" in body
    assert "from public, anon, authenticated" in body
    assert "c.is_active is true and d.state = 'active'" in body
