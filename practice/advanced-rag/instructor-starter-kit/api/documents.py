"""Online small-PDF registration (Gate C / C-1 Mock, C-3 Supabase).

ONLINE_INGEST_MODE (default off):
  mock      POST /api/documents with the PDF as raw body (application/pdf); Mock storage / embedding / repository held
            in this process (nothing leaves the machine; a new process starts empty).
  supabase  The PDF never passes through this function (Vercel request bodies are limited to 4.5 MB):
              POST /api/documents/uploads                    {filename, size, document_key?} -> one upload ticket:
                   upload_id + upload_secret (returned once; only its SHA-256 is stored) + a signed upload URL for a
                   server-chosen object path '<run_id>/<upload_id>.pdf' in the private bucket. The ticket expires
                   after ONLINE_UPLOAD_TTL_S (default 600 s) even though Storage's own signed URL lives longer.
              PUT  <signed upload URL>                        browser -> Supabase Storage directly
              POST /api/documents/uploads/{upload_id}/complete  header X-Upload-Secret: claims the ticket atomically
                   (one of two concurrent completes wins), re-reads the object from Storage with a size cap,
                   re-checks size / PDF header / SHA-256, then runs the common engine with OpenAI embeddings and
                   the Supabase repository under a processing deadline.
            State lives in poc_uploads / poc_documents, so a restarted (or different) instance answers the same.
GET  /api/documents/{id}     processing status (same token); `interrupted` = PROCESSING past its deadline
GET  /api/documents/policy   the online limits in force (no token; no secrets)

Limits come from ProcessingLimits.from_env (ONLINE_MAX_PDF_BYTES, ONLINE_MAX_PAGES, ONLINE_TIME_BUDGET_S: project
policy 10 MB / 30 pages / 60 s, not platform limits). ONLINE_MAX_EMBEDDING_REQUESTS (default 20) caps embedding
requests per process instance (fail closed when invalid).

Request-level answers: 401 no token, 403 wrong token or disabled, 400 missing/invalid name or key, 413 over the
size limit (body: status LOCAL_REQUIRED), 415 not a PDF, 409 same bytes already registered (body: the existing
record), 503 mode not implemented or storage failure. A processed request answers 201 with the record status:
DONE | QUALITY_BLOCKED | LOCAL_REQUIRED | INVALID | FAILED, the gate results and the reason (no document text).
The processing runs on the same engine as the local CLI and batch (scripts/pdf_engine.py).
"""
from __future__ import annotations

import os
import secrets
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

_KIT = Path(__file__).resolve().parent.parent
if str(_KIT) not in sys.path:  # `scripts` lives next to `api` (local uvicorn, tests; Vercel: NOT_VERIFIED)
    sys.path.insert(0, str(_KIT))

from scripts.adapters import DuplicateContent, MockEmbedder, MockRepository, MockStorage  # noqa: E402
from scripts.pdf_engine import classify_error  # noqa: E402
from scripts.doc_service import check_material, process_document  # noqa: E402
from scripts.pdf_engine import (EMBEDDING_DIM, InvalidPdf, ProcessingLimits, check_pdf_bytes,  # noqa: E402
                                document_key_from_filename, normalize_document_key, sha256_hex)

router = APIRouter()
_state_lock = threading.Lock()
_state: dict = {}


def mode() -> str:
    return (os.getenv("ONLINE_INGEST_MODE") or "off").strip().lower()


def state() -> dict:
    """Process-local Mock adapters (a new process starts empty; durability is a C-2/C-3 question)."""
    with _state_lock:
        if not _state:
            root = Path(tempfile.mkdtemp(prefix="poc-online-mock-"))
            _state.update(storage=MockStorage(root / "storage"), repo=MockRepository(), embedder=MockEmbedder(EMBEDDING_DIM),
                          root=root)
        return _state


def reset_state() -> None:
    with _state_lock:
        _state.clear()


MODES = ("mock", "supabase")
BUCKET_DEFAULT = "poc-documents"


def _authorize(authorization: str) -> None:
    if mode() == "off":
        raise HTTPException(403, "Online registration disabled (ONLINE_INGEST_MODE=off)")
    if mode() not in MODES:
        raise HTTPException(503, "Unknown ONLINE_INGEST_MODE (use off, mock or supabase)")
    token = os.getenv("POC_TOKEN", "")
    if not authorization:
        raise HTTPException(401, "Authorization required", headers={"WWW-Authenticate": "Bearer"})
    if not token or not secrets.compare_digest(authorization, "Bearer " + token):
        raise HTTPException(403, "Unauthorized")


def _public(record: dict) -> dict:
    return {k: record.get(k) for k in ("doc_id", "document_key", "version", "sha256", "filename", "size", "state",
                                       "outcome", "reason", "retryable", "chunks", "message", "created_utc",
                                       "updated_utc")}


@router.get("/api/documents/policy")
def policy():
    lim = ProcessingLimits.from_env()
    return {"mode": mode(), "upload": "signed-url" if mode() == "supabase" else "request-body",
            "max_bytes": lim.max_bytes, "max_pages": lim.max_pages, "time_budget_s": lim.time_budget_s,
            "pdfs_per_request": 1, "ocr": "LOCAL_REQUIRED",
            "note": "project policy values, configurable per deployment; not platform limits"}


@router.post("/api/documents", status_code=201)
async def register(request: Request, authorization: str = Header(default=""), x_filename: str = Header(default=""),
                   x_document_key: str = Header(default=""), x_material: str = Header(default=""),
                   x_notice: str = Header(default="")):
    _authorize(authorization)
    material, notice = _classification(x_material or None, unquote(x_notice) if x_notice else None)
    if mode() == "supabase":
        raise HTTPException(400, "In supabase mode the PDF is uploaded to Storage: use POST /api/documents/uploads")
    lim = ProcessingLimits.from_env()
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/pdf":
        raise HTTPException(415, "Content-Type must be application/pdf (one PDF per request)")
    name = Path(unquote(x_filename).replace("\\", "/")).name.strip()
    if not name or len(name) > 200:
        raise HTTPException(400, "X-Filename header (URL-encoded file name, max 200 characters) is required")
    try:
        doc_key = normalize_document_key(unquote(x_document_key)) if x_document_key else document_key_from_filename(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    too_large = {"status": "LOCAL_REQUIRED", "reason": "FILE_TOO_LARGE", "max_bytes": lim.max_bytes,
                 "message": "over the online size limit: process this PDF locally (scripts/batch_ingest.py)"}
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > lim.max_bytes:
        return JSONResponse(too_large, status_code=413)  # refused before reading the body
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > lim.max_bytes:
            return JSONResponse(too_large, status_code=413)
    data = bytes(body)
    try:
        check_pdf_bytes(data, lim.max_bytes)
    except InvalidPdf as exc:
        raise HTTPException(415 if "header" in str(exc) else 400, f"invalid PDF: {exc}") from None
    st = state()
    sha = sha256_hex(data)
    existing = st["repo"].find_sha(sha)
    if existing and not (existing["state"] == "FAILED" and existing.get("retryable")):
        return JSONResponse({"status": "DUPLICATE", "reason": "SAME_SHA_ALREADY_REGISTERED",
                             "existing": _public(existing)}, status_code=409)
    try:
        key = st["storage"].put(data, sha)
    except Exception as exc:  # noqa: BLE001 - mock storage failure; nothing registered
        raise HTTPException(503, f"storage unavailable ({type(exc).__name__}); nothing registered") from None
    try:
        res = await run_in_threadpool(process_document, st["storage"].path(key), sha256=sha, repo=st["repo"],
                                      embedder=st["embedder"], document_key=doc_key, filename=name,
                                      origin="online-mock", dim=EMBEDDING_DIM, limits=lim, material=material, notice=notice)
    except DuplicateContent as dup:  # lost a concurrent race for the same bytes
        return JSONResponse({"status": "DUPLICATE", "reason": "SAME_SHA_ALREADY_REGISTERED",
                             "existing": _public(dup.existing)}, status_code=409)
    return {"mode": "MOCK", "adapters": {"storage": "MOCK", "embedding": "MOCK", "repository": "MOCK"},
            "document_id": res["document_id"], "document_key": res["document_key"], "version": res["version"],
            "registration": res["registration"], "sha256": sha, "status": res["status"], "reason": res["reason"],
            "retryable": res["retryable"], "chunks": res["chunks"], "superseded": res["superseded"],
            "embedding_requests": res["embedding_calls"], "store_writes": res["store_writes"],
            "material": material or "unclassified", "notice": notice,
            "gate": {k: res["prepared"][k] for k in ("status", "chunk_status", "parser", "parser_version",
                                                     "selection_reason", "page_count", "pages", "attempts",
                                                     "layout_notes", "seconds")},
            "message": res["message"]}


@router.get("/api/documents/{doc_id}")
def status(doc_id: str, authorization: str = Header(default="")):
    _authorize(authorization)
    if mode() == "supabase":
        return _saas_status(doc_id)
    rec = state()["repo"].get(doc_id)
    if rec is None:
        raise HTTPException(404, "unknown document id")
    versions = state()["repo"].versions(rec["document_key"])
    return {**_public(rec), "versions": [{"doc_id": v["doc_id"], "version": v["version"], "state": v["state"]}
                                         for v in versions]}


# ---------------------------------------------------------------------------------------------------------------
# ONLINE_INGEST_MODE=supabase (Gate C / C-3)
# ---------------------------------------------------------------------------------------------------------------
_saas_lock = threading.Lock()
_saas: dict = {}


def _int_env(name: str, default: int) -> int:
    try:
        v = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return 0  # fail closed
    return max(v, 0)


def saas() -> dict:
    """Per-instance helpers only (counters, budget); every record is in Supabase, nothing else is kept here."""
    from scripts.saas_adapters import OpCounter, RequestBudget
    with _saas_lock:
        if not _saas:
            missing = [k for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "OPENAI_API_KEY") if not os.getenv(k)]
            if missing:
                raise HTTPException(503, "Online registration is not configured on this deployment")
            _saas.update(counter=OpCounter(), budget=RequestBudget({"embedding": _int_env("ONLINE_MAX_EMBEDDING_REQUESTS", 20)}),
                         run_id=os.getenv("ONLINE_RUN_ID", "online").strip() or "online",
                         bucket=os.getenv("ONLINE_STORAGE_BUCKET", BUCKET_DEFAULT).strip() or BUCKET_DEFAULT)
        return _saas


def reset_saas() -> None:
    with _saas_lock:
        _saas.clear()


def _repo(**kw):
    from scripts.saas_adapters import SupabaseRepository
    s = saas()
    return SupabaseRepository(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"], run_id=s["run_id"],
                              counter=s["counter"], **kw)


def _storage():
    from scripts.saas_adapters import SupabaseStorage
    s = saas()
    return SupabaseStorage(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"], s["bucket"],
                           counter=s["counter"])


def _unavailable(exc: Exception, what: str):
    k = classify_error(exc)
    return HTTPException(503, f"{what} unavailable ({k['kind']})")


def _classification(material, notice):
    """IMP-52: optional material classification for online registration. Unclassified (None) stays unclassified and
    is never presented as a real standard by the agent."""
    if material is not None and not isinstance(material, str) or notice is not None and not isinstance(notice, str):
        raise HTTPException(400, "material/notice must be strings")
    material = (material or "").strip().lower() or None
    notice = (notice or "").strip() or None
    try:
        check_material(material, notice)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return material, notice


def _hash(secret: str) -> str:
    import hashlib
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _uuid(value: str) -> str:
    import uuid
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(404, "unknown upload id") from None


@router.post("/api/documents/uploads", status_code=201)
async def create_upload(request: Request, authorization: str = Header(default="")):
    _authorize(authorization)
    if mode() != "supabase":
        raise HTTPException(400, "Signed uploads exist only in ONLINE_INGEST_MODE=supabase")
    import uuid
    from datetime import datetime, timedelta, timezone
    lim = ProcessingLimits.from_env()
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "JSON body {filename, size, document_key?} required") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    name = Path(str(body.get("filename") or "").replace("\\", "/")).name.strip()
    size = body.get("size")
    if not name or len(name) > 200 or not name.lower().endswith(".pdf"):
        raise HTTPException(400, "filename: a .pdf file name of 1-200 characters")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise HTTPException(400, "size: the file size in bytes")
    if size > lim.max_bytes:
        return JSONResponse({"status": "LOCAL_REQUIRED", "reason": "FILE_TOO_LARGE", "max_bytes": lim.max_bytes,
                             "message": "over the online size limit: process this PDF locally (scripts/batch_ingest.py)"},
                            status_code=413)
    try:
        doc_key = normalize_document_key(str(body["document_key"])) if body.get("document_key") else document_key_from_filename(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    material, notice = _classification(body.get("material"), body.get("notice"))
    s = saas()
    upload_id, secret = str(uuid.uuid4()), secrets.token_urlsafe(32)
    path = f"{s['run_id']}/{upload_id}.pdf"  # chosen by the server: no client-controlled path segment
    ttl = _int_env("ONLINE_UPLOAD_TTL_S", 600) or 600
    expires = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    try:
        signed = await run_in_threadpool(_storage().signed_upload, path)
        row = {"upload_id": upload_id, "secret_sha256": _hash(secret), "bucket": s["bucket"], "object_path": path,
               "filename": name, "document_key": doc_key, "declared_bytes": size, "run_id": s["run_id"],
               "expires_at": expires.isoformat()}
        if material:
            row["material"] = material            # migration 004 columns; omitted when unclassified
        if notice:
            row["notice"] = notice
        await run_in_threadpool(_repo().create_upload, row)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc, "Storage/DB") from None
    return {"upload_id": upload_id, "upload_secret": secret, "upload_url": signed["url"], "method": "PUT",
            "content_type": "application/pdf", "expires_at": expires.isoformat(), "max_bytes": lim.max_bytes,
            "document_key": doc_key, "material": material or "unclassified"}


@router.post("/api/documents/uploads/{upload_id}/complete", status_code=201)
async def complete_upload(upload_id: str, authorization: str = Header(default=""),
                          x_upload_secret: str = Header(default="")):
    _authorize(authorization)
    if mode() != "supabase":
        raise HTTPException(400, "Signed uploads exist only in ONLINE_INGEST_MODE=supabase")
    import time
    from datetime import datetime, timezone
    from scripts.pdf_engine import EMBEDDING_DIM as DIM
    from scripts.saas_adapters import OpenAIEmbedder
    t0 = time.monotonic()
    upload_id = _uuid(upload_id)
    repo, storage, lim, s = _repo(), _storage(), ProcessingLimits.from_env(), saas()
    try:
        ticket = await run_in_threadpool(repo.get_upload, upload_id)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc, "DB") from None
    if ticket is None or not x_upload_secret or not secrets.compare_digest(_hash(x_upload_secret), ticket["secret_sha256"]):
        raise HTTPException(404, "unknown upload id")  # same answer for a wrong secret: no ticket probing
    if ticket["state"] != "ISSUED":
        return JSONResponse({"status": "UPLOAD_ALREADY_USED", "upload_state": ticket["state"], "result": ticket["result"],
                             "document_id": ticket["doc_id"]}, status_code=409)

    def reject(state_, result, code, payload, remove=True):
        repo.finish_upload(upload_id, state_, result)
        removed = None
        if remove:
            try:
                removed = storage.remove([ticket["object_path"]])
            except Exception:  # noqa: BLE001 - recorded, not fatal
                removed = "FAILED"
        return JSONResponse({**payload, "upload_state": state_, "object_removed": removed}, status_code=code)

    if datetime.fromisoformat(ticket["expires_at"].replace("Z", "+00:00")) < datetime.now(timezone.utc):
        if await run_in_threadpool(repo.claim_upload, upload_id) is None:
            raise HTTPException(409, "upload ticket is being used by another request")
        return await run_in_threadpool(reject, "EXPIRED", "UPLOAD_EXPIRED", 410,
                                       {"status": "UPLOAD_EXPIRED", "reason": "UPLOAD_TICKET_EXPIRED"})
    if await run_in_threadpool(repo.claim_upload, upload_id) is None:
        raise HTTPException(409, "upload ticket is being used by another request")
    try:
        data = await run_in_threadpool(storage.download, ticket["object_path"], lim.max_bytes)
    except ValueError:
        return await run_in_threadpool(reject, "REJECTED", "FILE_TOO_LARGE", 413,
                                       {"status": "LOCAL_REQUIRED", "reason": "FILE_TOO_LARGE", "max_bytes": lim.max_bytes})
    except Exception as exc:  # noqa: BLE001 - object missing (never uploaded) or Storage unreachable
        k = classify_error(exc)
        if k.get("status_code") in (400, 404):
            repo.finish_upload(upload_id, "ISSUED", None)  # nothing uploaded yet: the ticket stays usable
            raise HTTPException(409, "the PDF has not been uploaded to the signed URL yet") from None
        raise _unavailable(exc, "Storage") from None
    if len(data) != ticket["declared_bytes"]:
        return await run_in_threadpool(reject, "REJECTED", "SIZE_MISMATCH", 400,
                                       {"status": "INVALID", "reason": "SIZE_MISMATCH"})
    try:
        check_pdf_bytes(data, lim.max_bytes)
    except InvalidPdf as exc:
        return await run_in_threadpool(reject, "REJECTED", "NOT_PDF", 415 if "header" in str(exc) else 400,
                                       {"status": "INVALID", "reason": "NOT_PDF" if "header" in str(exc) else "INVALID_PDF"})
    sha = sha256_hex(data)
    repo_doc = _repo(deadline_s=int(lim.time_budget_s) + 30, storage_bucket=ticket["bucket"],
                     storage_path=ticket["object_path"])
    deadline = t0 + lim.time_budget_s
    embedder = OpenAIEmbedder(os.environ["OPENAI_API_KEY"], counter=s["counter"], budget=s["budget"], timeout_s=20.0,
                              deadline=deadline)
    tmp = Path(tempfile.mkdtemp(prefix="poc-online-")) / "upload.pdf"  # /tmp on Vercel; removed below
    tmp.write_bytes(data)
    try:
        res = await run_in_threadpool(process_document, tmp, sha256=sha, repo=repo_doc, embedder=embedder,
                                      document_key=ticket["document_key"], filename=ticket["filename"],
                                      origin="online", dim=DIM, limits=lim, deadline=deadline,
                                      material=ticket.get("material"), notice=ticket.get("notice"))
    except DuplicateContent as dup:
        ex = dup.existing or {}
        reason = ex.get("reason") if ex.get("state") == "LEGACY" else "SAME_SHA_ALREADY_REGISTERED"
        return await run_in_threadpool(reject, "REJECTED", "DUPLICATE", 409,
                                       {"status": "DUPLICATE", "reason": reason,
                                        "existing": {k: ex.get(k) for k in ("doc_id", "document_key", "version", "state")}})
    except Exception as exc:  # noqa: BLE001
        repo.finish_upload(upload_id, "REJECTED", "REPOSITORY_ERROR")
        raise _unavailable(exc, "Processing") from None
    finally:
        tmp.unlink(missing_ok=True)
        tmp.parent.rmdir()
    await run_in_threadpool(repo.finish_upload, upload_id, "COMPLETED", res["status"], res["document_id"])
    return {"mode": "SUPABASE", "adapters": {"storage": "SUPABASE", "embedding": "OPENAI", "repository": "SUPABASE"},
            "document_id": res["document_id"], "document_key": res["document_key"], "version": res["version"],
            "registration": res["registration"], "sha256": sha, "status": res["status"], "reason": res["reason"],
            "retryable": res["retryable"], "chunks": res["chunks"], "superseded": res["superseded"],
            "embedding_requests": res["embedding_calls"], "store_writes": res["store_writes"], "error": res["error"],
            "material": ticket.get("material") or "unclassified",
            "seconds": round(time.monotonic() - t0, 2),
            "gate": {k: res["prepared"][k] for k in ("status", "chunk_status", "parser", "parser_version",
                                                     "selection_reason", "page_count", "pages", "attempts",
                                                     "layout_notes", "seconds")},
            "message": res["message"]}


def _saas_status(doc_id: str):
    try:
        repo = _repo()
        rec = repo.get(doc_id)
        if rec is None:
            raise HTTPException(404, "unknown document id")
        versions = repo.versions(rec["document_key"])
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc, "DB") from None
    pub = {k: rec.get(k) for k in ("doc_id", "document_key", "version", "sha256", "filename", "size", "state", "reason",
                                   "retryable", "chunks", "message", "parser", "parser_version", "origin", "created_at",
                                   "updated_at", "processed_at", "interrupted")}
    return {**pub, "versions": [{"doc_id": v["doc_id"], "version": v["version"], "state": v["state"]} for v in versions]}
