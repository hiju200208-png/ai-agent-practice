"""Gate C / C-2+C-3 code paths without any external service.

  S01-S06  real adapters against a local httpx MockTransport (no socket): request counting, caps refused before
           sending, deadline, error texts never echoed, repository mapping (DUPLICATE / LEGACY_PROTECTED), PATCH only
           while PROCESSING, activation needs the expected count
  D01-D03  doc_service: deadline -> LOCAL_REQUIRED before any embedding; activation failure keeps the previous
           ACTIVE version; activation refuses a partial version
  U01-U12  ONLINE_INGEST_MODE=supabase API flow with in-memory fakes (ticket, secret, expiry, size/format/SHA
           re-check, duplicate + object removal, concurrent completes, LOCAL_REQUIRED, restart = state from repository)
  L01-L03  batch_ingest --mode live argument safety and the cost stop line
The real Supabase / Storage / OpenAI / Vercel behaviour is verified separately (reports/GATE_C_FINAL_REPORT.md).
"""
from __future__ import annotations

import json
import socket
import threading
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from scripts import adapters, doc_service, saas_adapters
from scripts.adapters import DuplicateContent, MockEmbedder, MockRepository
from scripts.pdf_engine import EMBEDDING_DIM
from tests import pdf_fixtures as fx
from tests.test_pdf_quality import KO_PAGES

SECRET_TEXT = "secret-echo-" + "x" * 8  # an error body must never be echoed


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    real = socket.socket.connect

    def guard(self, addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise OSError("network disabled in tests")
        return real(self, addr)
    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("network disabled")))


def transport(handler):
    def make(timeout):
        return httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout)
    return make


# ---------------------------------------------------------------- S: adapters
def test_s01_embedder_counts_and_budget_refuses_before_sending(monkeypatch):
    sent = []

    def handler(req):
        sent.append(req.url.path)
        n = len(json.loads(req.content)["input"])
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [0.1] * 4} for i in range(n)],
                                         "usage": {"total_tokens": 7}})
    monkeypatch.setattr(saas_adapters, "_client", transport(handler))
    counter = saas_adapters.OpCounter()
    e = saas_adapters.OpenAIEmbedder("k", counter=counter, budget=saas_adapters.RequestBudget({"embedding": 1}))
    assert len(e.embed_documents(["a", "b"])) == 2
    with pytest.raises(saas_adapters.BudgetExceeded):
        e.embed_documents(["c"])
    assert sent == ["/v1/embeddings"] and counter.snapshot() == {"embedding": 1} and e.usage_tokens == 7


def test_s02_embedder_deadline_and_error_without_body(monkeypatch):
    monkeypatch.setattr(saas_adapters, "_client", transport(lambda r: httpx.Response(429, json={"error": {"message": SECRET_TEXT}})))
    now = [100.0]
    e = saas_adapters.OpenAIEmbedder("k", counter=saas_adapters.OpCounter(), deadline=101.0, clock=lambda: now[0])
    with pytest.raises(TimeoutError):  # < 2 s left: nothing sent
        e.embed_documents(["a"])
    assert e.requests == 0
    e.deadline = 200.0
    with pytest.raises(saas_adapters.HttpError) as info:
        e.embed_documents(["a"])
    assert SECRET_TEXT not in str(info.value) and info.value.status_code == 429


def repo_with(handler):
    counter = saas_adapters.OpCounter()
    return saas_adapters.SupabaseRepository("https://db.test", "k", run_id="t1", counter=counter), counter


def test_s03_register_maps_duplicate_and_legacy(monkeypatch):
    answers = iter([{"registration": "DUPLICATE", "document": {"doc_id": "a@v1", "state": "ACTIVE", "chunk_count": 2}},
                    {"registration": "LEGACY_PROTECTED", "document": None},
                    {"registration": "NEW_VERSION", "document": {"doc_id": "a@v2", "version": 2, "state": "PROCESSING"}}])
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path, json.loads(req.content)))
        return httpx.Response(200, json=next(answers))
    monkeypatch.setattr(saas_adapters, "_client", transport(handler))
    repo, counter = repo_with(handler)
    kw = dict(sha256="a" * 64, document_key="a", filename="a.pdf", size=10, origin="local-batch")
    with pytest.raises(DuplicateContent) as dup:
        repo.register(**kw)
    assert dup.value.existing["doc_id"] == "a@v1" and dup.value.existing["chunks"] == 2
    with pytest.raises(saas_adapters.LegacyProtected):
        repo.register(**kw)
    rec, reg = repo.register(**kw)
    assert reg == "NEW_VERSION" and rec["doc_id"] == "a@v2"
    assert seen[0][1] == "/rest/v1/rpc/poc_register_document" and seen[0][2]["p_run_id"] == "t1"
    assert seen[0][2]["p_origin"] == "local" and counter.snapshot() == {"db_rpc": 3}


def test_s04_update_only_while_processing_and_never_sets_active(monkeypatch):
    seen = []

    def handler(req):
        seen.append((req.method, dict(req.url.params), json.loads(req.content)))
        return httpx.Response(200, json=[{"doc_id": "a@v1", "state": "FAILED"}])
    monkeypatch.setattr(saas_adapters, "_client", transport(handler))
    repo, _ = repo_with(handler)
    repo.update("a@v1", state="ACTIVE", message="m", chunks=3, outcome="DONE")
    repo.update("a@v1", state="FAILED", reason="EMBEDDING_FAILED", retryable=True)
    (m1, p1, b1), (_, _, b2) = seen
    assert m1 == "PATCH" and p1 == {"doc_id": "eq.a@v1", "state": "eq.PROCESSING"}
    assert "state" not in b1 and "chunk_count" not in b1 and "outcome" not in b1
    assert b2["state"] == "FAILED" and b2["deadline_at"] is None


def test_s05_activate_requires_expected_count_and_store_uses_rpc(monkeypatch):
    seen = []

    def handler(req):
        seen.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"superseded": ["a@v1"]} if "activate" in req.url.path else 2)
    monkeypatch.setattr(saas_adapters, "_client", transport(handler))
    repo, counter = repo_with(handler)
    with pytest.raises(adapters.AdapterError):
        repo.activate("a@v2")
    repo.upsert_chunks("a@v2", [{"id": "s:1:0", "source": "a.pdf", "page": 1, "content": "c", "embedding": [0.0]}])
    assert repo.activate("a@v2", expected_chunks=1, parser="pypdf") == ["a@v1"]
    assert [p for p, _ in seen] == ["/rest/v1/rpc/poc_store_chunks", "/rest/v1/rpc/poc_activate_document"]
    assert seen[1][1]["p_expected_chunks"] == 1 and counter.snapshot() == {"db_write": 2}


def test_s06_storage_download_cap_and_signed_url(monkeypatch):
    def handler(req):
        if "/upload/sign/" in req.url.path:
            return httpx.Response(200, json={"url": "/object/upload/sign/b/run/x.pdf?token=tok"})
        return httpx.Response(200, content=b"%PDF-" + b"0" * 100)
    monkeypatch.setattr(saas_adapters, "_client", transport(handler))
    monkeypatch.setattr(httpx, "HTTPTransport", lambda retries=0: httpx.MockTransport(handler))
    st = saas_adapters.SupabaseStorage("https://db.test", "k", "b", counter=saas_adapters.OpCounter())
    s = st.signed_upload("run/x.pdf")
    assert s["url"] == "https://db.test/storage/v1/object/upload/sign/b/run/x.pdf?token=tok" and s["token"] == "tok"
    with pytest.raises(ValueError):
        st.download("run/x.pdf", max_bytes=50)
    assert len(st.download("run/x.pdf", max_bytes=500)) == 105


# ---------------------------------------------------------------- D: doc_service
def pdf(tmp_path, pages=KO_PAGES, name="manual_v1.pdf"):
    p = tmp_path / name
    p.write_bytes(fx.korean_tounicode_pdf(pages))
    return p


def run(path, repo, embedder=None, **kw):
    import hashlib
    return doc_service.process_document(path, sha256=hashlib.sha256(path.read_bytes()).hexdigest(), repo=repo,
                                        embedder=embedder or MockEmbedder(EMBEDDING_DIM), document_key="manual",
                                        filename=path.name, origin="online", dim=EMBEDDING_DIM, **kw)


def test_d01_deadline_local_required_before_embedding(tmp_path):
    repo, emb = MockRepository(), MockEmbedder(EMBEDDING_DIM)
    clock = iter([100.0, 100.0, 100.0]).__next__
    res = run(pdf(tmp_path), repo, emb, deadline=105.0, clock=clock)
    assert res["status"] == "LOCAL_REQUIRED" and res["reason"] == "TIME_BUDGET_EXCEEDED"
    assert emb.requests == 0 and repo.chunks == {}


def test_d02_activation_failure_keeps_previous_version(tmp_path):
    repo = MockRepository()
    assert run(pdf(tmp_path), repo)["status"] == "DONE"
    orig = repo.activate
    repo.activate = lambda doc_id, **kw: (_ for _ in ()).throw(ConnectionError("lost"))
    res = run(pdf(tmp_path, KO_PAGES + [["보호구 착용 상태 점검", "작업 전 추락 방지 조치 확인"]], "manual_v2.pdf"), repo)
    repo.activate = orig
    assert res["status"] == "FAILED" and res["reason"] == "ACTIVATION_FAILED" and not res["retryable"]
    assert repo.get("manual@v1")["state"] == "ACTIVE" and repo.get("manual@v2")["state"] == "FAILED"
    assert all(c["doc_id"] == "manual@v1" for c in (repo.chunks[i] for i in repo.searchable_chunk_ids()))


def test_d03_mock_activation_refuses_partial_version(tmp_path):
    repo = MockRepository()
    rec, _ = repo.register(sha256="a" * 64, document_key="k", filename="k.pdf", size=1, origin="t")
    repo.upsert_chunks(rec["doc_id"], [{"id": "a" * 64 + ":1:0", "page": 1, "content": "x", "embedding": [0.0]}])
    with pytest.raises(adapters.AdapterError):
        repo.activate(rec["doc_id"], expected_chunks=2)
    assert repo.get(rec["doc_id"])["state"] == "PROCESSING"


# ---------------------------------------------------------------- U: online supabase mode (fakes)
class FakeRepo(MockRepository):
    """MockRepository + upload tickets + legacy SHAs, shared by every 'instance' (like the real database)."""

    def __init__(self):
        super().__init__()
        self.uploads, self.legacy = {}, set()

    def register(self, **kw):
        if kw["sha256"] in self.legacy:
            raise saas_adapters.LegacyProtected(kw["sha256"])
        return super().register(**kw)

    def create_upload(self, row):
        with self._lock:
            self.uploads[row["upload_id"]] = {**row, "state": "ISSUED", "result": None, "doc_id": None}
            return dict(self.uploads[row["upload_id"]])

    def get_upload(self, upload_id):
        with self._lock:
            u = self.uploads.get(upload_id)
            return dict(u) if u else None

    def claim_upload(self, upload_id, from_state="ISSUED"):
        with self._lock:
            u = self.uploads.get(upload_id)
            if not u or u["state"] != from_state:
                return None
            u["state"] = "CLAIMED"
            return dict(u)

    def finish_upload(self, upload_id, state, result, doc_id=None):
        with self._lock:
            self.uploads[upload_id].update(state=state, result=result, doc_id=doc_id)


class FakeStorage:
    def __init__(self):
        self.objects, self.removed, self.lock = {}, [], threading.Lock()

    def signed_upload(self, path):
        return {"url": f"https://storage.test/sign/{path}?token=t", "token": "t"}

    def download(self, path, max_bytes):
        if path not in self.objects:
            raise saas_adapters.HttpError("storage_read", 400)
        data = self.objects[path]
        if len(data) > max_bytes:
            raise ValueError("too large")
        return data

    def remove(self, paths):
        with self.lock:
            self.removed += paths
            return sum(self.objects.pop(p, None) is not None for p in paths)


@pytest.fixture
def online(monkeypatch):
    from fastapi.testclient import TestClient
    from api import documents
    from api.index import app
    repo, storage = FakeRepo(), FakeStorage()
    monkeypatch.setenv("ONLINE_INGEST_MODE", "supabase")
    monkeypatch.setenv("POC_TOKEN", "t-" + uuid.uuid4().hex)
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(k, "placeholder-" + k.lower())
    monkeypatch.setenv("ONLINE_RUN_ID", "test-run")
    documents.reset_saas()
    monkeypatch.setattr(documents, "_repo", lambda **kw: repo)
    monkeypatch.setattr(documents, "_storage", lambda: storage)
    monkeypatch.setattr(saas_adapters, "OpenAIEmbedder", lambda *a, **k: MockEmbedder(EMBEDDING_DIM))
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer " + __import__("os").environ["POC_TOKEN"]
    yield c, repo, storage, documents
    documents.reset_saas()


def upload(c, storage, data, name="manual_v1.pdf", size=None):
    t = c.post("/api/documents/uploads", json={"filename": name, "size": len(data) if size is None else size})
    assert t.status_code == 201, t.text
    body = t.json()
    storage.objects[f"test-run/{body['upload_id']}.pdf"] = data
    return body


def complete(c, ticket, secret=None):
    return c.post(f"/api/documents/uploads/{ticket['upload_id']}/complete",
                  headers={"X-Upload-Secret": ticket["upload_secret"] if secret is None else secret})


def test_u01_signed_flow_done_and_status_from_repository(online):
    c, repo, storage, documents = online
    t = upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES))
    assert t["upload_url"].startswith("https://storage.test/sign/test-run/") and t["method"] == "PUT"
    stored = repo.uploads[t["upload_id"]]
    assert stored["secret_sha256"] != t["upload_secret"] and t["upload_secret"] not in json.dumps(stored)
    r = complete(c, t)
    assert r.status_code == 201 and r.json()["status"] == "DONE" and r.json()["mode"] == "SUPABASE"
    documents.reset_saas()  # "restart": nothing kept in the process
    s = c.get(f"/api/documents/{r.json()['document_id']}")
    assert s.status_code == 200 and s.json()["state"] == "ACTIVE"
    assert repo.uploads[t["upload_id"]]["state"] == "COMPLETED"


def test_u02_raw_body_refused_and_policy(online):
    c, *_ = online
    assert c.get("/api/documents/policy").json()["upload"] == "signed-url"
    assert c.post("/api/documents", content=b"%PDF-1.7", headers={"Content-Type": "application/pdf",
                                                                  "X-Filename": "a.pdf"}).status_code == 400


def test_u03_auth_and_wrong_secret_look_the_same(online):
    c, repo, storage, _ = online
    t = upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES))
    assert c.post("/api/documents/uploads", json={"filename": "a.pdf", "size": 1},
                  headers={"Authorization": ""}).status_code == 401
    assert complete(c, t, secret="wrong").status_code == 404
    assert c.post(f"/api/documents/uploads/{uuid.uuid4()}/complete", headers={"X-Upload-Secret": "x"}).status_code == 404
    assert c.post("/api/documents/uploads/..%2F..%2Fetc/complete", headers={"X-Upload-Secret": "x"}).status_code == 404
    assert repo.uploads[t["upload_id"]]["state"] == "ISSUED"


def test_u04_path_is_server_chosen(online):
    c, repo, storage, _ = online
    t = c.post("/api/documents/uploads", json={"filename": "../../evil/../x.pdf", "size": 10}).json()
    assert repo.uploads[t["upload_id"]]["object_path"] == f"test-run/{t['upload_id']}.pdf"
    assert repo.uploads[t["upload_id"]]["filename"] == "x.pdf"
    assert c.post("/api/documents/uploads", json={"filename": "x.exe", "size": 10}).status_code == 400


def test_u05_size_limit_and_mismatch(online, monkeypatch):
    c, repo, storage, _ = online
    big = c.post("/api/documents/uploads", json={"filename": "a.pdf", "size": 10 * 1024 * 1024 + 1})
    assert big.status_code == 413 and big.json()["status"] == "LOCAL_REQUIRED"
    t = upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES), size=10)
    r = complete(c, t)
    assert r.status_code == 400 and r.json()["reason"] == "SIZE_MISMATCH" and r.json()["object_removed"] == 1
    monkeypatch.setenv("ONLINE_MAX_PDF_BYTES", "1000")
    t2 = c.post("/api/documents/uploads", json={"filename": "b.pdf", "size": 900}).json()
    storage.objects[f"test-run/{t2['upload_id']}.pdf"] = b"%PDF-" + b"0" * 2000  # client lied about the size
    r2 = complete(c, t2)
    assert r2.status_code == 413 and r2.json()["status"] == "LOCAL_REQUIRED"


def test_u06_not_pdf_and_not_uploaded(online):
    c, repo, storage, _ = online
    t = upload(c, storage, b"plain text, not a pdf")
    r = complete(c, t)
    assert r.status_code == 415 and r.json()["status"] == "INVALID"
    t2 = c.post("/api/documents/uploads", json={"filename": "a.pdf", "size": 10}).json()
    assert complete(c, t2).status_code == 409  # nothing uploaded yet
    assert repo.uploads[t2["upload_id"]]["state"] == "ISSUED"  # still usable


def test_u07_expired_ticket(online):
    c, repo, storage, _ = online
    t = upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES))
    repo.uploads[t["upload_id"]]["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    r = complete(c, t)
    assert r.status_code == 410 and r.json()["status"] == "UPLOAD_EXPIRED" and r.json()["object_removed"] == 1
    assert complete(c, t).status_code == 409  # used tickets never come back


def test_u08_duplicate_removes_new_object(online):
    c, repo, storage, _ = online
    data = fx.korean_tounicode_pdf(KO_PAGES)
    assert complete(c, upload(c, storage, data)).json()["status"] == "DONE"
    t2 = upload(c, storage, data, name="copy.pdf")
    r = complete(c, t2)
    assert r.status_code == 409 and r.json()["status"] == "DUPLICATE" and r.json()["object_removed"] == 1


def test_u09_legacy_protected(online):
    import hashlib
    c, repo, storage, _ = online
    data = fx.korean_tounicode_pdf(KO_PAGES)
    repo.legacy.add(hashlib.sha256(data).hexdigest())
    r = complete(c, upload(c, storage, data))
    assert r.status_code == 409 and r.json()["reason"] == "LEGACY_PROTECTED" and repo.documents == {}


def test_u10_concurrent_completes_one_winner(online):
    c, repo, storage, _ = online
    t = upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES))
    codes = []

    def go():
        codes.append(complete(c, t).status_code)
    threads = [threading.Thread(target=go) for _ in range(5)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert sorted(codes) == [201, 409, 409, 409, 409] and len(repo.documents) == 1


def test_u11_ocr_local_required_and_new_version(online):
    c, repo, storage, _ = online
    r = complete(c, upload(c, storage, fx.image_only_pdf(1), name="scan.pdf"))
    assert r.status_code == 201 and r.json()["status"] == "LOCAL_REQUIRED" and r.json()["embedding_requests"] == 0
    assert complete(c, upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES))).json()["status"] == "DONE"
    v2 = complete(c, upload(c, storage, fx.korean_tounicode_pdf(KO_PAGES + [["보호구 착용 상태 점검", "작업 전 추락 방지 조치 확인", "안전대 고리 정상 상태"]]),
                            name="manual_v2.pdf")).json()
    assert v2["version"] == 2 and v2["superseded"] == ["manual@v1"]


def test_u12_not_configured_is_503(monkeypatch):
    from fastapi.testclient import TestClient
    from api import documents
    from api.index import app
    monkeypatch.setenv("ONLINE_INGEST_MODE", "supabase")
    monkeypatch.setenv("POC_TOKEN", "tok-" + uuid.uuid4().hex)
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    documents.reset_saas()
    r = TestClient(app).post("/api/documents/uploads", json={"filename": "a.pdf", "size": 10},
                             headers={"Authorization": "Bearer " + __import__("os").environ["POC_TOKEN"]})
    assert r.status_code == 503 and "OPENAI" not in r.text
    documents.reset_saas()


# ---------------------------------------------------------------- L: batch live mode
def test_l01_live_refuses_without_approval_run_id_or_cap(tmp_path, capsys):
    from scripts import batch_ingest
    p = pdf(tmp_path)
    base = [str(p), "--manifest", str(tmp_path / "m.json"), "--mode", "live"]
    for extra in ([], ["--approved"], ["--approved", "--run-id", "bad id!"], ["--approved", "--run-id", "r1"]):
        with pytest.raises(SystemExit) as e:
            batch_ingest.main(base + extra)
        assert e.value.code == 2
    assert not (tmp_path / "m.json").exists()


def test_l02_live_missing_credentials_refused(tmp_path, monkeypatch):
    from scripts import batch_ingest
    for k in ("OPENAI_API_KEY", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(k, raising=False)
    code = batch_ingest.main([str(pdf(tmp_path)), "--manifest", str(tmp_path / "m.json"), "--mode", "live", "--approved",
                              "--run-id", "r1", "--max-embedding-requests", "1"])
    assert code == 2


def test_l03_live_cost_line_and_legacy_reason(tmp_path, monkeypatch):
    from scripts import batch_ingest
    repo = FakeRepo()
    emb = MockEmbedder(EMBEDDING_DIM)
    monkeypatch.setattr(batch_ingest, "live_adapters", lambda a: (repo, emb, saas_adapters.OpCounter()))
    p1 = pdf(tmp_path, name="a.pdf")
    import hashlib
    repo.legacy.add(hashlib.sha256(p1.read_bytes()).hexdigest())
    p2 = pdf(tmp_path, KO_PAGES + [["보호구 착용 상태 점검", "작업 전 추락 방지 조치 확인", "안전대 고리 정상 상태"]], name="b.pdf")
    args = ["--mode", "live", "--approved", "--run-id", "r1", "--max-embedding-requests", "5"]
    code1 = batch_ingest.main([str(p1), "--manifest", str(tmp_path / "m1.json"), *args])
    code2 = batch_ingest.main([str(p2), "--manifest", str(tmp_path / "m2.json"), *args, "--max-cost-usd", "0.0000001"])
    d1 = next(iter(json.loads((tmp_path / "m1.json").read_text(encoding="utf-8"))["documents"].values()))
    d2 = next(iter(json.loads((tmp_path / "m2.json").read_text(encoding="utf-8"))["documents"].values()))
    assert (d1["status"], d1["reason"], code1) == ("DUPLICATE_CONTENT", "LEGACY_PROTECTED", 0)
    assert (d2["status"], d2["reason"], code2) == ("PENDING", "STOPPED_COST_LINE", 1)
    assert emb.requests == 0 and repo.documents == {}
