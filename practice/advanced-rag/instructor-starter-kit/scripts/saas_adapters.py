"""Real adapters for Gate C / C-2+C-3: OpenAI embeddings, Supabase documents/chunks (PostgREST + RPC) and Supabase
Storage, with the same interface as scripts/adapters.py (Mock), so batch, online and tests share one service layer.

Every HTTP request is sent once (no transport retries), with an explicit timeout, and counted by operation type in
`OpCounter` (embedding / db_read / db_write / db_rpc / storage_sign / storage_read / storage_delete / storage_admin):
the reported counts are measured, not assumed. `RequestBudget` refuses a request BEFORE it is sent when its cap is
reached. Secrets (service key, OpenAI key) are read from the environment by the caller and never logged; error
messages carry the HTTP status and the error type only, never response bodies (which can echo inputs).

Schema: supabase/migrations/002_gate_c_documents.sql (poc_documents, poc_uploads, poc_register_document,
poc_store_chunks, poc_activate_document, poc_match_active_chunks, poc_consistency).
"""
from __future__ import annotations

import json
import math
import threading
import time
from urllib.parse import quote

from scripts.adapters import AdapterError, DuplicateContent

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_PRICE_PER_1M = 0.02          # USD per 1M input tokens (OpenAI pricing page, recorded in Gate B)
DOC_COLUMNS = ("doc_id,document_key,version,sha256,filename,size_bytes,origin,run_id,state,is_active,reason,retryable,"
               "message,parser,parser_version,chunk_count,storage_bucket,storage_path,attempts,deadline_at,created_at,"
               "updated_at,processed_at")


class BudgetExceeded(AdapterError):
    pass


class LegacyProtected(DuplicateContent):
    """The file's chunk ids already exist as Gate B legacy rows: never re-registered (would overwrite them)."""

    def __init__(self, sha256: str):
        super().__init__({"doc_id": None, "sha256": sha256, "state": "LEGACY", "reason": "LEGACY_PROTECTED"})


class OpCounter:
    """Thread-safe counts of HTTP requests actually sent, by operation type."""

    def __init__(self):
        self._lock = threading.Lock()
        self.counts: dict[str, int] = {}

    def add(self, op: str) -> None:
        with self._lock:
            self.counts[op] = self.counts.get(op, 0) + 1

    def snapshot(self) -> dict:
        with self._lock:
            return dict(sorted(self.counts.items()))


class RequestBudget:
    """Hard cap per operation type (e.g. {"embedding": 15}); checked and reserved before a request is sent."""

    def __init__(self, caps: dict[str, int] | None = None, used: dict[str, int] | None = None):
        self._lock = threading.Lock()
        self.caps, self.used = dict(caps or {}), dict(used or {})

    def take(self, op: str) -> None:
        with self._lock:
            cap = self.caps.get(op)
            if cap is not None and self.used.get(op, 0) >= cap:
                raise BudgetExceeded(f"{op} request cap {cap} reached; nothing sent")
            self.used[op] = self.used.get(op, 0) + 1


def _client(timeout: float):
    import httpx
    return httpx.Client(timeout=httpx.Timeout(timeout), transport=httpx.HTTPTransport(retries=0), follow_redirects=False)


class HttpError(AdapterError):
    def __init__(self, op: str, status: int, code: str = ""):
        super().__init__(f"{op} failed: HTTP {status}{(' ' + code) if code else ''}")
        self.op, self.status_code, self.code = op, status, (code or None)


def _error_code(resp) -> str:
    """Only a short machine code from an error body (PostgREST 'code', Storage 'error'), never the message."""
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return ""
    if isinstance(body, dict):
        for k in ("code", "error", "statusCode"):
            v = body.get(k)
            if isinstance(v, (str, int)) and len(str(v)) <= 40:
                return str(v)
    return ""


def estimate_tokens(texts: list[str]) -> int:
    """Upper-bound token estimate without a tokenizer download: 1 token per character (Korean is ~1-2 chars/token
    in cl100k, ASCII ~4), so the cost estimate is conservative."""
    return sum(len(t) for t in texts)


class OpenAIEmbedder:
    """text-embedding-3-small, one HTTP request per embed_documents call, no retries, deadline-aware timeout."""

    def __init__(self, api_key: str, *, counter: OpCounter, budget: RequestBudget | None = None, timeout_s: float = 30.0,
                 deadline: float | None = None, clock=time.monotonic, model: str = EMBEDDING_MODEL):
        self.api_key, self.counter, self.budget = api_key, counter, budget or RequestBudget()
        self.timeout_s, self.deadline, self.clock, self.model = timeout_s, deadline, clock, model
        self.requests, self.estimated_tokens, self.usage_tokens = 0, 0, 0

    def _timeout(self) -> float:
        if self.deadline is None:
            return self.timeout_s
        remaining = self.deadline - self.clock()
        if remaining < 2.0:
            raise TimeoutError("processing deadline reached before the embedding request; nothing sent")
        return min(self.timeout_s, remaining)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        timeout = self._timeout()
        self.budget.take("embedding")
        self.counter.add("embedding")
        self.requests += 1
        self.estimated_tokens += estimate_tokens(texts)
        with _client(timeout) as c:
            r = c.post("https://api.openai.com/v1/embeddings", headers={"Authorization": "Bearer " + self.api_key},
                       json={"model": self.model, "input": texts})
        if r.status_code != 200:
            raise HttpError("embedding", r.status_code, _error_code(r))
        body = r.json()
        self.usage_tokens += int((body.get("usage") or {}).get("total_tokens") or 0)
        data = sorted(body.get("data") or [], key=lambda d: d.get("index", 0))
        return [d.get("embedding") for d in data]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def cost_usd(self) -> float:
        tokens = self.usage_tokens or self.estimated_tokens
        return tokens * EMBEDDING_PRICE_PER_1M / 1_000_000


def _normalize(rec: dict | None) -> dict | None:
    """DB row -> the record shape the service layer and the Mock use."""
    if rec is None:
        return None
    out = dict(rec)
    out["chunks"] = rec.get("chunk_count", 0)
    out["size"] = rec.get("size_bytes")
    out["interrupted"] = bool(rec.get("state") == "PROCESSING" and rec.get("deadline_at")
                              and _past(rec["deadline_at"]))
    return out


def _past(ts: str) -> bool:
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")) < datetime.now(timezone.utc)
    except ValueError:
        return False


class SupabaseRepository:
    """poc_documents / poc_chunks through PostgREST with the service key (server side only)."""

    UPDATABLE = {"state", "reason", "retryable", "message", "parser", "parser_version", "processed_at", "material", "notice"}

    def __init__(self, url: str, key: str, *, run_id: str, counter: OpCounter, timeout_s: float = 15.0,
                 deadline_s: int = 120, storage_bucket: str | None = None, storage_path: str | None = None):
        self.base = url.rstrip("/") + "/rest/v1"
        self.headers = {"apikey": key, "Authorization": "Bearer " + key, "Content-Type": "application/json"}
        self.run_id, self.counter, self.timeout_s, self.deadline_s = run_id, counter, timeout_s, deadline_s
        self.storage_bucket, self.storage_path = storage_bucket, storage_path
        self.store_requests = 0

    # --- transport ---
    def _send(self, op: str, method: str, path: str, *, params=None, body=None, prefer: str | None = None):
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        self.counter.add(op)
        with _client(self.timeout_s) as c:
            r = c.request(method, self.base + path, params=params, headers=headers,
                          content=None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"))
        if r.status_code >= 300:
            raise HttpError(op, r.status_code, _error_code(r))
        return r.json() if r.content else None

    def rpc(self, name: str, args: dict, op: str = "db_rpc"):
        return self._send(op, "POST", f"/rpc/{name}", body=args)

    # --- queries ---
    def get(self, doc_id: str) -> dict | None:
        rows = self._send("db_read", "GET", "/poc_documents", params={"select": DOC_COLUMNS, "doc_id": f"eq.{doc_id}"})
        return _normalize(rows[0]) if rows else None

    def find_sha(self, sha256: str) -> dict | None:
        rows = self._send("db_read", "GET", "/poc_documents", params={"select": DOC_COLUMNS, "sha256": f"eq.{sha256}"})
        return _normalize(rows[0]) if rows else None

    def versions(self, document_key: str) -> list[dict]:
        rows = self._send("db_read", "GET", "/poc_documents",
                          params={"select": DOC_COLUMNS, "document_key": f"eq.{document_key}", "order": "version.asc"})
        return [_normalize(r) for r in rows]

    def active(self, document_key: str) -> dict | None:
        return next((d for d in self.versions(document_key) if d["state"] == "ACTIVE"), None)

    def consistency(self) -> dict:
        res = self.rpc("poc_consistency", {}, op="db_read")
        return {**res, "ok": not res.get("problems")}

    # --- commands ---
    def register(self, *, sha256: str, document_key: str, filename: str, size: int, origin: str) -> tuple[dict, str]:
        res = self.rpc("poc_register_document", {
            "p_document_key": document_key, "p_sha256": sha256, "p_filename": filename, "p_size": size,
            "p_origin": "online" if origin.startswith("online") else "local", "p_run_id": self.run_id,
            "p_deadline_s": self.deadline_s, "p_storage_bucket": self.storage_bucket, "p_storage_path": self.storage_path})
        reg, doc = res["registration"], _normalize(res.get("document"))
        if reg == "LEGACY_PROTECTED":
            raise LegacyProtected(sha256)
        if reg == "DUPLICATE":
            raise DuplicateContent(doc)
        return doc, reg

    def update(self, doc_id: str, **fields) -> dict:
        """Only a PROCESSING record is updated (an ACTIVE/SUPERSEDED version is never rewritten). Success (ACTIVE) is
        set only by poc_activate_document; a terminal failure state clears the deadline."""
        from datetime import datetime, timezone
        body = {k: v for k, v in fields.items() if k in self.UPDATABLE}
        if body.get("state") in ("DONE", "READY", "DRY_RUN_OK", "ACTIVE"):
            body.pop("state")
        if body.get("state", "PROCESSING") != "PROCESSING":
            body["deadline_at"] = None
        body["updated_at"] = datetime.now(timezone.utc).isoformat()
        rows = self._send("db_write", "PATCH", "/poc_documents", params={"doc_id": f"eq.{doc_id}", "state": "eq.PROCESSING"},
                          body=body, prefer="return=representation")
        return _normalize(rows[0]) if rows else (self.get(doc_id) or {})

    def upsert_chunks(self, doc_id: str, rows: list[dict]) -> None:
        self.store_requests += 1
        payload = [{"id": r["id"], "source": r["source"], "page": r["page"], "content": r["content"],
                    "embedding": r["embedding"]} for r in rows]
        self.rpc("poc_store_chunks", {"p_doc_id": doc_id, "p_rows": payload}, op="db_write")

    def activate(self, doc_id: str, *, expected_chunks: int | None = None, parser: str | None = None,
                 parser_version: str | None = None) -> list[str]:
        if expected_chunks is None:
            raise AdapterError("activation needs the expected chunk count")
        res = self.rpc("poc_activate_document", {"p_doc_id": doc_id, "p_expected_chunks": expected_chunks,
                                                 "p_parser": parser, "p_parser_version": parser_version}, op="db_write")
        return list(res.get("superseded") or [])

    def match(self, vector: list[float], k: int = 4, include_legacy: bool = True) -> list[dict]:
        return self.rpc("poc_match_active_chunks", {"query_embedding": vector, "match_count": k,
                                                    "include_legacy": include_legacy}, op="db_read")

    # --- upload tickets (C-3) ---
    def create_upload(self, row: dict) -> dict:
        return self._send("db_write", "POST", "/poc_uploads", body=row, prefer="return=representation")[0]

    def get_upload(self, upload_id: str) -> dict | None:
        rows = self._send("db_read", "GET", "/poc_uploads", params={"select": "*", "upload_id": f"eq.{upload_id}"})
        return rows[0] if rows else None

    def claim_upload(self, upload_id: str, from_state: str = "ISSUED") -> dict | None:
        """Atomic ISSUED -> CLAIMED (conditional PATCH): of two concurrent completes, exactly one gets the row."""
        rows = self._send("db_write", "PATCH", "/poc_uploads",
                          params={"upload_id": f"eq.{upload_id}", "state": f"eq.{from_state}"},
                          body={"state": "CLAIMED"}, prefer="return=representation")
        return rows[0] if rows else None

    def finish_upload(self, upload_id: str, state: str, result: str, doc_id: str | None = None) -> None:
        self._send("db_write", "PATCH", "/poc_uploads", params={"upload_id": f"eq.{upload_id}"},
                   body={"state": state, "result": result, "doc_id": doc_id})


class SupabaseStorage:
    """Private bucket access with the service key (server side only)."""

    def __init__(self, url: str, key: str, bucket: str, *, counter: OpCounter, timeout_s: float = 30.0):
        self.base = url.rstrip("/") + "/storage/v1"
        self.headers = {"apikey": key, "Authorization": "Bearer " + key}
        self.bucket, self.counter, self.timeout_s = bucket, counter, timeout_s

    def _url(self, *parts: str) -> str:
        return self.base + "/" + "/".join(quote(p, safe="/") for p in parts)

    def _send(self, op: str, method: str, url: str, **kw):
        self.counter.add(op)
        with _client(self.timeout_s) as c:
            r = c.request(method, url, headers={**self.headers, **kw.pop("headers", {})}, **kw)
        return r

    def bucket_info(self) -> dict | None:
        r = self._send("storage_admin", "GET", self._url("bucket", self.bucket))
        if r.status_code in (400, 404):
            return None
        if r.status_code != 200:
            raise HttpError("storage_admin", r.status_code, _error_code(r))
        return r.json()

    def create_bucket(self, max_bytes: int) -> None:
        r = self._send("storage_admin", "POST", self._url("bucket"),
                       json={"id": self.bucket, "name": self.bucket, "public": False, "file_size_limit": max_bytes,
                             "allowed_mime_types": ["application/pdf"]})
        if r.status_code != 200:
            raise HttpError("storage_admin", r.status_code, _error_code(r))

    def signed_upload(self, path: str) -> dict:
        """Returns {"url": absolute signed upload URL (contains the one-time token), "token": ...}."""
        r = self._send("storage_sign", "POST", self._url("object", "upload", "sign", self.bucket, path))
        if r.status_code != 200:
            raise HttpError("storage_sign", r.status_code, _error_code(r))
        rel = r.json().get("url") or ""
        token = rel.split("token=", 1)[1] if "token=" in rel else ""
        return {"url": self.base + rel, "token": token}

    def head(self, path: str) -> dict | None:
        r = self._send("storage_read", "GET", self._url("object", "info", self.bucket, path))
        if r.status_code in (400, 404):
            return None
        if r.status_code != 200:
            raise HttpError("storage_read", r.status_code, _error_code(r))
        return r.json()

    def download(self, path: str, max_bytes: int) -> bytes:
        """Streams the object and stops past max_bytes (the client-reported size is never trusted)."""
        self.counter.add("storage_read")
        import httpx
        with httpx.Client(timeout=httpx.Timeout(self.timeout_s), transport=httpx.HTTPTransport(retries=0)) as c:
            with c.stream("GET", self._url("object", self.bucket, path), headers=self.headers) as r:
                if r.status_code != 200:
                    raise HttpError("storage_read", r.status_code)
                data = bytearray()
                for part in r.iter_bytes():
                    data += part
                    if len(data) > max_bytes:
                        raise ValueError("object larger than the online limit")
        return bytes(data)

    def remove(self, paths: list[str]) -> int:
        r = self._send("storage_delete", "DELETE", self._url("object", self.bucket), json={"prefixes": paths})
        if r.status_code != 200:
            raise HttpError("storage_delete", r.status_code, _error_code(r))
        return len(r.json() or [])


def finite_vector(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)
