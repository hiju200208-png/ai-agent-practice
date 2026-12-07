"""Gate C / C-1: common engine, local batch and online registration on Synthetic PDFs with Mock adapters.

No network: every test runs with sockets blocked (OpenAI, Supabase, Storage and Vercel are never reached).
A PASS here is a Mock/local result; real Supabase / Storage / Vercel behaviour is NOT_VERIFIED until C-2/C-3.
"""
import json
import socket
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.documents as documents
import scripts.batch_ingest as batch
import scripts.pdf_parsers as pdf_parsers
from api.index import app
from scripts.adapters import DuplicateContent, MockEmbedder, MockRepository
from scripts.doc_service import process_document
from scripts.pdf_engine import (LOCAL_REQUIRED, READY, ProcessingLimits, document_key_from_filename,
                                normalize_document_key, prepare, sha256_hex)
from scripts.pdf_parsers import ParseResult
from tests import pdf_fixtures as fx
from tests.test_pdf_quality import KO_PAGES, KOREA1_PAGES

TOKEN = "unit-" + "token"
AUTH = {"Authorization": "Bearer " + TOKEN}
OTHER_PAGES = [["보호구 착용 상태 점검", "작업 전 추락 방지 조치 확인", "안전대 고리 정상 상태"]]


LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any non-loopback connection fails the test (the Windows asyncio loop uses a loopback socket pair)."""
    real_connect = socket.socket.connect

    def connect(self, address):
        if isinstance(address, tuple) and address[0] not in LOOPBACK:
            raise AssertionError(f"network access attempted: {address[0]}")
        return real_connect(self, address)

    def create_connection(address, *a, **k):
        raise AssertionError(f"network access attempted: {address[0]}")
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", create_connection)


@pytest.fixture
def pdfs(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    (d / "manual_v1.pdf").write_bytes(fx.korean_tounicode_pdf(KO_PAGES))
    (d / "checklist.pdf").write_bytes(fx.korean_tounicode_pdf(OTHER_PAGES))
    (d / "legacy_cid.pdf").write_bytes(fx.korea1_without_tounicode_pdf(KOREA1_PAGES))  # needs the pypdfium2 fallback
    return d


def run_batch(*argv):
    return batch.main([str(a) for a in argv])


def manifest(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def by_file(m, name):
    return next(d for d in m["documents"].values() if any(Path(f).name == name for f in d["files"]))


# ---------- common engine ----------

def test_c01_document_key_vs_file_identity():
    assert document_key_from_filename("Manual_v2.pdf") == document_key_from_filename("manual v3.PDF") == "manual"
    assert document_key_from_filename("안전대 점검표 rev1.1.pdf") == "안전대-점검표"
    assert document_key_from_filename("report (2).pdf") == "report"
    assert normalize_document_key(" Safety_Manual ") == "safety-manual"
    with pytest.raises(ValueError):
        normalize_document_key("../x")


def test_c02_limits_are_configurable_policy(monkeypatch):
    assert ProcessingLimits.from_env({}) == ProcessingLimits(10 * 1024 * 1024, 30, 60.0)
    env = {"ONLINE_MAX_PDF_BYTES": "2048", "ONLINE_MAX_PAGES": "5", "ONLINE_TIME_BUDGET_S": "12.5"}
    assert ProcessingLimits.from_env(env) == ProcessingLimits(2048, 5, 12.5)
    assert ProcessingLimits.from_env({"ONLINE_MAX_PAGES": "x", "ONLINE_MAX_PDF_BYTES": "-1"}).max_pages == 30
    assert ProcessingLimits.from_env({"ONLINE_MAX_PDF_BYTES": str(10**12)}).max_bytes == 50 * 1024 * 1024


def test_c03_same_engine_same_result_local_and_online(pdfs):
    pdf = pdfs / "manual_v1.pdf"
    local = prepare(pdf)
    online = prepare(pdf, limits=ProcessingLimits())
    assert local.outcome == online.outcome == READY
    assert [(r["id"], r["content"]) for r in local.rows] == [(r["id"], r["content"]) for r in online.rows]
    assert local.rows[0]["id"].startswith(sha256_hex(pdf.read_bytes()) + ":1:")


# ---------- local batch ----------

def test_b01_single_pdf_dry_run(pdfs, tmp_path):
    out = tmp_path / "m.json"
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out) == 0
    m = manifest(out)
    d = by_file(m, "manual_v1.pdf")
    assert d["status"] == "DRY_RUN_OK" and d["chunks"] == 2 and d["document_key"] == "manual"
    text = out.read_text(encoding="utf-8")
    assert "죔줄" not in text and "안전대 착용" not in text  # no document text in the manifest


def test_b02_batch_mock_load_with_fallback_and_consistency(pdfs, tmp_path):
    out, store = tmp_path / "m.json", tmp_path / "store.json"
    assert run_batch(pdfs, "--manifest", out, "--mode", "mock", "--mock-store", store) == 0
    m = manifest(out)
    assert m["summary"] == {"DONE": 3}
    assert by_file(m, "legacy_cid.pdf")["gate"]["parser"] == "pypdfium2"  # AUTO fallback reused
    assert m["mock_repository_consistency"]["ok"] and m["mock_repository_consistency"]["active"] == 3
    assert m["runs"][-1]["embedding_requests"] == 3


def test_b03_duplicate_bytes_in_one_batch(pdfs, tmp_path):
    (pdfs / "copy_of_manual.pdf").write_bytes((pdfs / "manual_v1.pdf").read_bytes())
    out = tmp_path / "m.json"
    assert run_batch(pdfs, "--manifest", out, "--mode", "mock", "--mock-store", tmp_path / "s.json") == 0
    m = manifest(out)
    d = by_file(m, "manual_v1.pdf")
    assert len(m["documents"]) == 3 and len(d["files"]) == 2 and len(d["duplicates_in_batch"]) == 1


def test_b04_new_version_supersedes_old(pdfs, tmp_path):
    store = tmp_path / "s.json"
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", tmp_path / "m1.json", "--mode", "mock",
                     "--mock-store", store) == 0
    v2 = pdfs / "manual_v2.pdf"
    v2.write_bytes(fx.korean_tounicode_pdf(KO_PAGES + OTHER_PAGES))
    assert run_batch(v2, "--manifest", tmp_path / "m2.json", "--mode", "mock", "--mock-store", store) == 0
    d = by_file(manifest(tmp_path / "m2.json"), "manual_v2.pdf")
    assert d["registration"] == "NEW_VERSION" and d["version"] == 2 and d["superseded"] == ["manual@v1"]
    repo = MockRepository(store)
    assert [v["state"] for v in repo.versions("manual")] == ["SUPERSEDED", "ACTIVE"]
    assert all(c.startswith(sha256_hex(v2.read_bytes())) for c in repo.searchable_chunk_ids())
    assert repo.consistency()["ok"]


def test_b05_resume_never_reprocesses_done(pdfs, tmp_path):
    out, store = tmp_path / "m.json", tmp_path / "s.json"
    assert run_batch(pdfs, "--manifest", out, "--mode", "mock", "--mock-store", store) == 0
    assert run_batch(pdfs, "--manifest", out, "--mode", "mock", "--mock-store", store) == 0
    m = manifest(out)
    assert m["runs"][-1]["processed"] == 0 and m["runs"][-1]["embedding_requests"] == 0
    assert {d["skip_reason"] for d in m["documents"].values()} == {"SKIPPED_ALREADY_DONE"}


def test_b06_interrupted_document_is_processed_again(pdfs, tmp_path):
    out = tmp_path / "m.json"
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out) == 0
    m = manifest(out)
    sha = next(iter(m["documents"]))
    m["documents"][sha]["status"] = "RUNNING"  # as left by a process killed mid-document
    out.write_text(json.dumps(m), encoding="utf-8")
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out) == 0
    d = manifest(out)["documents"][sha]
    assert d["status"] == "DRY_RUN_OK" and d["resumed_after_interrupt"] is True and d["attempt"] == 2


def test_b07_invalid_and_corrupt_files_do_not_stop_the_batch(pdfs, tmp_path):
    (pdfs / "broken.pdf").write_bytes(b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n")  # truncated
    notpdf = tmp_path / "notes.pdf"
    notpdf.write_bytes(b"just text")
    out = tmp_path / "m.json"
    assert run_batch(pdfs, notpdf, "--manifest", out) == 1
    m = manifest(out)
    assert by_file(m, "notes.pdf")["status"] == "INVALID" and by_file(m, "notes.pdf")["reason"] == "NOT_PDF"
    assert by_file(m, "broken.pdf")["status"] == "QUALITY_BLOCKED"
    assert by_file(m, "manual_v1.pdf")["status"] == "DRY_RUN_OK"


def test_b08_ocr_document_is_blocked_locally(tmp_path):
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(fx.image_only_pdf(2))
    out = tmp_path / "m.json"
    assert run_batch(scan, "--manifest", out) == 1
    d = by_file(manifest(out), "scan.pdf")
    assert d["status"] == "QUALITY_BLOCKED" and d["reason"] == "OCR_REQUIRED"


def test_b09_embedding_failure_is_retryable_only_on_request(pdfs, tmp_path, monkeypatch):
    out, store = tmp_path / "m.json", tmp_path / "s.json"
    monkeypatch.setattr(batch, "MockEmbedder", lambda dim: MockEmbedder(dim, fail_after=0))
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out, "--mode", "mock", "--mock-store", store) == 1
    d = by_file(manifest(out), "manual_v1.pdf")
    assert d["status"] == "FAILED" and d["reason"] == "EMBEDDING_FAILED" and d["retryable"] and d["store_writes"] == 0
    monkeypatch.setattr(batch, "MockEmbedder", lambda dim: MockEmbedder(dim))
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out, "--mode", "mock", "--mock-store", store) == 1
    assert by_file(manifest(out), "manual_v1.pdf")["skip_reason"] == "SKIPPED_FAILED_USE_RETRY_FAILED"
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out, "--mode", "mock", "--mock-store", store,
                     "--retry-failed") == 0
    d = by_file(manifest(out), "manual_v1.pdf")
    assert d["status"] == "DONE" and d["registration"] == "RETRY" and d["attempt"] == 2


def test_b10_repository_failure_is_not_retried_and_state_unknown(pdfs):
    repo = MockRepository(fail_store_after=0)
    pdf = pdfs / "manual_v1.pdf"
    sha = sha256_hex(pdf.read_bytes())
    res = process_document(pdf, sha256=sha, repo=repo, embedder=MockEmbedder(), document_key="manual",
                           filename=pdf.name, origin="test", dim=1536)
    assert (res["status"], res["reason"], res["retryable"]) == ("FAILED", "REPOSITORY_FAILED_STATE_UNKNOWN", False)
    assert res["store_writes"] == 1 and repo.store_requests == 1  # sent once, never resent
    with pytest.raises(DuplicateContent):  # not silently retried by a second registration
        process_document(pdf, sha256=sha, repo=repo, embedder=MockEmbedder(), document_key="manual",
                         filename=pdf.name, origin="test", dim=1536)


def test_b11_invalid_vectors_are_never_stored(pdfs):
    repo = MockRepository()
    pdf = pdfs / "manual_v1.pdf"
    res = process_document(pdf, sha256=sha256_hex(pdf.read_bytes()), repo=repo, embedder=MockEmbedder(bad_vectors=True),
                           document_key="manual", filename=pdf.name, origin="test", dim=1536)
    assert res["status"] == "FAILED" and res["error"]["kind"] == "INVALID_EMBEDDING" and repo.chunks == {}


def test_b12_manifest_config_and_output_guards(pdfs, tmp_path):
    out = tmp_path / "m.json"
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out) == 0
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", out, "--allow-warn") == 2  # other configuration
    with pytest.raises(SystemExit) as e:
        run_batch(pdfs / "manual_v1.pdf", "--manifest", pdfs / "manual_v1.pdf")  # would replace an input
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        run_batch(pdfs, "--manifest", out, "--mode", "mock")  # mock needs --mock-store


def test_b13_request_cap_stops_before_the_next_document(pdfs, tmp_path):
    out = tmp_path / "m.json"
    assert run_batch(pdfs, "--manifest", out, "--mode", "mock", "--mock-store", tmp_path / "s.json",
                     "--max-embedding-requests", "2") == 1
    m = manifest(out)
    assert m["runs"][-1]["stopped"] == "STOPPED_REQUEST_CAP" and m["runs"][-1]["embedding_requests"] == 2
    assert m["summary"] == {"DONE": 2, "PENDING": 1}


# ---------- online (Mock) ----------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ONLINE_INGEST_MODE", "mock")
    monkeypatch.setenv("POC_TOKEN", TOKEN)
    for k in ("ONLINE_MAX_PDF_BYTES", "ONLINE_MAX_PAGES", "ONLINE_TIME_BUDGET_S"):
        monkeypatch.delenv(k, raising=False)
    documents.reset_state()
    yield TestClient(app)
    documents.reset_state()


def post(client, data, name="manual_v1.pdf", headers=None, ctype="application/pdf"):
    h = {**AUTH, "Content-Type": ctype, "X-Filename": name, **(headers or {})}
    return client.post("/api/documents", content=data, headers=h)


def test_o01_policy_and_defaults(client):
    p = client.get("/api/documents/policy").json()
    assert (p["max_bytes"], p["max_pages"], p["time_budget_s"], p["pdfs_per_request"]) == (10485760, 30, 60.0, 1)


def test_o02_disabled_by_default_and_no_real_mode(client, monkeypatch):
    monkeypatch.delenv("ONLINE_INGEST_MODE")
    assert post(client, fx.korean_tounicode_pdf(KO_PAGES)).status_code == 403
    monkeypatch.setenv("ONLINE_INGEST_MODE", "bogus")  # unknown modes fail closed
    assert post(client, fx.korean_tounicode_pdf(KO_PAGES)).status_code == 503
    # Gate C / C-3 (PM-approved): supabase mode exists, but never takes the PDF in the request body
    monkeypatch.setenv("ONLINE_INGEST_MODE", "supabase")
    assert post(client, fx.korean_tounicode_pdf(KO_PAGES)).status_code == 400


def test_o03_authorization(client):
    pdf = fx.korean_tounicode_pdf(KO_PAGES)
    assert client.post("/api/documents", content=pdf, headers={"Content-Type": "application/pdf",
                                                                "X-Filename": "a.pdf"}).status_code == 401
    assert post(client, pdf, headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.get("/api/documents/x@v1").status_code == 401


def test_o04_register_and_query_status(client):
    r = post(client, fx.korean_tounicode_pdf(KO_PAGES), name="%EC%95%88%EC%A0%84%EB%8C%80_v1.pdf")
    body = r.json()
    assert r.status_code == 201 and body["status"] == "DONE" and body["chunks"] == 2
    assert body["document_key"] == "안전대" and body["registration"] == "NEW_DOCUMENT"
    assert body["gate"]["status"] == "PASS" and body["embedding_requests"] == 1 and body["mode"] == "MOCK"
    s = client.get(f"/api/documents/{body['document_id']}", headers=AUTH).json()
    assert s["state"] == "ACTIVE" and s["versions"] == [{"doc_id": "안전대@v1", "version": 1, "state": "ACTIVE"}]
    assert client.get("/api/documents/none@v9", headers=AUTH).status_code == 404


def test_o05_request_validation(client):
    pdf = fx.korean_tounicode_pdf(KO_PAGES)
    assert post(client, b"hello", name="a.pdf").status_code == 415
    assert post(client, pdf, ctype="application/octet-stream").status_code == 415
    assert post(client, b"", name="a.pdf").status_code == 400
    assert post(client, pdf, name="").status_code == 400
    assert post(client, pdf, headers={"X-Document-Key": "../x"}).status_code == 400


def test_o06_size_limit_returns_local_required(client, monkeypatch):
    monkeypatch.setenv("ONLINE_MAX_PDF_BYTES", "1000")
    r = post(client, fx.korean_tounicode_pdf(KO_PAGES))
    assert r.status_code == 413 and r.json()["status"] == LOCAL_REQUIRED and r.json()["reason"] == "FILE_TOO_LARGE"
    assert documents.state()["repo"].documents == {}  # nothing registered or stored


def test_o07_page_limit_returns_local_required(client, monkeypatch):
    monkeypatch.setenv("ONLINE_MAX_PAGES", "1")
    body = post(client, fx.korean_tounicode_pdf(KO_PAGES)).json()  # 2 pages
    assert (body["status"], body["reason"], body["chunks"], body["embedding_requests"]) == \
        (LOCAL_REQUIRED, "PAGE_LIMIT_EXCEEDED", 0, 0)


def test_o08_ocr_document_returns_local_required(client):
    body = post(client, fx.image_only_pdf(1), name="scan.pdf").json()
    assert (body["status"], body["reason"], body["embedding_requests"]) == (LOCAL_REQUIRED, "OCR_REQUIRED", 0)


def test_o09_fallback_parser_missing_online_returns_local_required(client, monkeypatch):
    monkeypatch.setitem(pdf_parsers.PARSERS, "pypdfium2",
                        lambda path: ParseResult("pypdfium2", "not-installed", [], 0.0, error="ImportError"))
    body = post(client, fx.korea1_without_tounicode_pdf(KOREA1_PAGES), name="legacy.pdf").json()
    assert (body["status"], body["reason"]) == (LOCAL_REQUIRED, "QUALITY_FAIL_FALLBACK_UNAVAILABLE")


def test_o10_time_budget_returns_local_required(client, monkeypatch):
    monkeypatch.setenv("ONLINE_TIME_BUDGET_S", "0.000000001")
    body = post(client, fx.korean_tounicode_pdf(KO_PAGES)).json()
    assert (body["status"], body["reason"], body["embedding_requests"]) == (LOCAL_REQUIRED, "TIME_BUDGET_EXCEEDED", 0)


def test_c04_time_budget_is_checked_between_stages(pdfs):
    ticks = iter([0.0, 0.0, 61.0, 61.0, 61.0])  # parsing "took" 61 s
    rep = prepare(pdfs / "manual_v1.pdf", limits=ProcessingLimits(), clock=lambda: next(ticks))
    assert (rep.outcome, rep.reason, rep.rows) == (LOCAL_REQUIRED, "TIME_BUDGET_EXCEEDED", [])
    assert prepare(pdfs / "manual_v1.pdf", clock=lambda: 1e9).outcome == READY  # no limits: no budget (local)


def test_o11_quality_fail_is_blocked(client, monkeypatch):
    monkeypatch.setitem(pdf_parsers.PARSERS, "pypdf",
                        lambda path: ParseResult("pypdf", "t", [pdf_parsers.PageText(1, "ਉ੹؀ ଱ਊ द ઱ਃ " * 20, False)], 0.0))
    monkeypatch.setitem(pdf_parsers.PARSERS, "pypdfium2",
                        lambda path: ParseResult("pypdfium2", "t", [pdf_parsers.PageText(1, "ਉ੹؀ ଱ਊ द ઱ਃ " * 20, False)], 0.0))
    body = post(client, fx.korean_tounicode_pdf(KO_PAGES)).json()
    assert body["status"] == "QUALITY_BLOCKED" and body["reason"] == "QUALITY_FAIL" and body["embedding_requests"] == 0


def test_o12_embedding_failure_then_retry(client):
    st = documents.state()
    st["embedder"] = MockEmbedder(fail_after=0)
    pdf = fx.korean_tounicode_pdf(KO_PAGES)
    first = post(client, pdf).json()
    assert (first["status"], first["reason"], first["retryable"]) == ("FAILED", "EMBEDDING_FAILED", True)
    st["embedder"] = MockEmbedder()
    again = post(client, pdf)
    assert again.status_code == 201 and again.json()["status"] == "DONE" and again.json()["registration"] == "RETRY"


def test_o13_repository_failure_is_final(client):
    documents.state()["repo"].fail_store_after = 0
    pdf = fx.korean_tounicode_pdf(KO_PAGES)
    body = post(client, pdf).json()
    assert (body["status"], body["reason"], body["retryable"]) == ("FAILED", "REPOSITORY_FAILED_STATE_UNKNOWN", False)
    assert post(client, pdf).status_code == 409


def test_o14_concurrent_duplicates_exactly_one_wins(client):
    pdf = fx.korean_tounicode_pdf(KO_PAGES)
    codes, start = [], threading.Barrier(6)

    def go():
        start.wait()
        try:
            codes.append(post(client, pdf).status_code)
        except Exception as exc:  # recorded, so a crashed request fails the assertion below
            codes.append(type(exc).__name__)
    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [201] + [409] * 5
    assert len(documents.state()["repo"].documents) == 1


def test_o15_versions_by_document_key(client):
    a = post(client, fx.korean_tounicode_pdf(KO_PAGES), name="a.pdf", headers={"X-Document-Key": "safety-manual"}).json()
    b = post(client, fx.korean_tounicode_pdf(OTHER_PAGES), name="b.pdf", headers={"X-Document-Key": "safety-manual"}).json()
    assert (a["version"], b["version"], b["registration"], b["superseded"]) == (1, 2, "NEW_VERSION", ["safety-manual@v1"])
    assert documents.state()["repo"].consistency()["ok"]


def test_o16_storage_failure(client):
    documents.state()["storage"].fail = True
    assert post(client, fx.korean_tounicode_pdf(KO_PAGES)).status_code == 503
    assert documents.state()["repo"].documents == {}


def test_o17_local_batch_and_online_store_identical_chunks(client, pdfs, tmp_path):
    store = tmp_path / "s.json"
    assert run_batch(pdfs / "manual_v1.pdf", "--manifest", tmp_path / "m.json", "--mode", "mock",
                     "--mock-store", store) == 0
    assert post(client, (pdfs / "manual_v1.pdf").read_bytes()).json()["status"] == "DONE"
    local = MockRepository(store).chunks
    online = documents.state()["repo"].chunks
    assert {k: v["content_sha256"] for k, v in local.items()} == {k: v["content_sha256"] for k, v in online.items()}


def test_o18_query_api_unchanged_when_registration_enabled(client):
    r = client.post("/api/query", json={"question": "법령"})
    assert r.status_code == 200 and r.json()["mode"] == "MOCK" and r.json()["route"] == "regulation"
