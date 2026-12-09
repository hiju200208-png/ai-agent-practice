"""Common PDF processing engine (Gate C / C-1): ONE implementation of validate -> SHA-256 -> parse (AUTO
fallback) -> document quality gate -> chunk -> chunk quality gate -> embed -> store, shared by

  - scripts/ingest.py        local single-file CLI (unchanged interface, exit codes and messages)
  - scripts/batch_ingest.py  local bulk processing (manifest, resume, duplicates)
  - api/documents.py         small online registration (Mock storage / embedding / repository in C-1)

Nothing here talks to a network by itself: embedding and storage are callables passed in by the caller
(real clients in ingest.py, Mock adapters in scripts/adapters.py). The Gate B safety controls stay here, in one
place: FAIL always blocks, WARN needs explicit approval, the chunk gate is checked as well as the document gate,
vectors are checked (count, dimension, finite values) before anything is stored, each batch is sent once
(no retry), and errors are classified without their message text.

Online limits (ProcessingLimits) are PROJECT POLICY, not platform limits: one PDF per request, 10 MB, 30 pages,
60 s processing budget, OCR-needing documents go to local processing. Over a limit the result is LOCAL_REQUIRED
(nothing embedded or stored). The time budget is checked between stages (cooperative): a single slow parser call
is not interrupted, the next stage boundary turns it into LOCAL_REQUIRED.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from scripts.pdf_parsers import select_parser
from scripts.pdf_quality import FAIL, PASS, WARN, Thresholds, chunk_pages, gate_decision

CHUNK_SIZE, CHUNK_STEP, BATCH = 1000, 800, 16  # original Starter Kit settings (overlap 200)
MAX_PDF_BYTES = 50 * 1024 * 1024               # hard limit for any path (local or online)
EMBEDDING_DIM = 1536

# Outcomes shared by batch and online processing (ingest.py keeps its exit codes 0/1/2/3/4).
READY, DONE, DRY_RUN_OK = "READY", "DONE", "DRY_RUN_OK"
QUALITY_BLOCKED, INVALID, LOCAL_REQUIRED, FAILED = "QUALITY_BLOCKED", "INVALID", "LOCAL_REQUIRED", "FAILED"


class InvalidPdf(ValueError):
    pass


def check_pdf_bytes(data: bytes, max_bytes: int = MAX_PDF_BYTES) -> None:
    if not data:
        raise InvalidPdf("empty file")
    if len(data) > max_bytes:
        raise InvalidPdf(f"file larger than {max_bytes} bytes")
    if b"%PDF-" not in data[:1024]:
        raise InvalidPdf("missing %PDF- header (not a PDF)")


def validate_pdf(path: Path, max_bytes: int = MAX_PDF_BYTES) -> bytes:
    path = Path(path)
    if not path.is_file():
        raise InvalidPdf(f"not a file: {path.name}")
    size = path.stat().st_size
    if size == 0:
        raise InvalidPdf("empty file")
    if size > max_bytes:
        raise InvalidPdf(f"file larger than {max_bytes} bytes")
    data = path.read_bytes()  # read-only: the source PDF is never modified
    check_pdf_bytes(data, max_bytes)
    return data


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_VERSION_SUFFIX = re.compile(r"([ _.\-]*(v|ver|rev|r)\.?\d+([._]\d+)*|[ _\-]*\(\d+\))+$", re.I)


def document_key_from_filename(name: str) -> str:
    """Logical document id derived from a file name (the file SHA identifies the CONTENT, this the DOCUMENT):
    NFC, no extension, lower case, separators collapsed, a trailing version marker (v2, rev3, ver1.1, (2))
    removed. 'Manual_v2.pdf' and 'manual v3.PDF' are versions of the document 'manual'. An explicit key from
    the caller always wins over this derivation."""
    stem = unicodedata.normalize("NFC", Path(name).name)
    stem = re.sub(r"\.pdf$", "", stem, flags=re.I).strip()
    stem = _VERSION_SUFFIX.sub("", stem) or stem
    key = re.sub(r"[\s_\-.]+", "-", stem.lower()).strip("-")
    return key[:120] or "document"


def normalize_document_key(key: str) -> str:
    key = re.sub(r"[\s_\-.]+", "-", unicodedata.normalize("NFC", key).strip().lower()).strip("-")
    if not key or len(key) > 120 or not re.fullmatch(r"[\w\-]+", key):
        raise ValueError("document key: 1-120 letters, digits, '-' or '_'")
    return key


@dataclass(frozen=True)
class ProcessingLimits:
    """Online processing policy (configurable per deployment; not Vercel's own limits)."""
    max_bytes: int = 10 * 1024 * 1024
    max_pages: int = 30
    time_budget_s: float = 60.0

    @classmethod
    def from_env(cls, env=os.environ) -> "ProcessingLimits":
        def num(name, default, cast):
            raw = (env.get(name) or "").strip()
            try:
                value = cast(raw) if raw else default
            except ValueError:
                return default
            return value if value > 0 else default
        return cls(max_bytes=min(num("ONLINE_MAX_PDF_BYTES", cls.max_bytes, int), MAX_PDF_BYTES),
                   max_pages=num("ONLINE_MAX_PAGES", cls.max_pages, int),
                   time_budget_s=num("ONLINE_TIME_BUDGET_S", cls.time_budget_s, float))


def count_pages(path: Path) -> int | None:
    """Page count without extracting text (pypdf, in every lock file). None when the file cannot be read;
    the parsers then decide (a damaged PDF becomes a parser FAIL, as in ingest.py)."""
    try:
        import pypdf
        return len(pypdf.PdfReader(path).pages)
    except Exception:  # noqa: BLE001 - unreadable here is reported by the parser stage
        return None


@dataclass
class Prepared:
    """Result of steps 1-8 (no external call has happened). `code` follows ingest.py: 0 ready, 1 blocked,
    2 invalid input. `rows` keeps the chunks even when blocked (for reporting); only code 0 may embed them. `outcome`/`reason` are the machine-readable form used by batch and online callers."""
    source: str
    sha256: str = ""
    code: int = 2
    outcome: str = INVALID
    reason: str = ""
    retryable: bool = False
    status: str = FAIL
    stage: str = "validate"
    parser: str | None = None
    parser_version: str | None = None
    selection_reason: str = ""
    attempts: list = field(default_factory=list)
    layout_notes: list = field(default_factory=list)
    pages: list = field(default_factory=list)
    document_findings: list = field(default_factory=list)
    page_count: int | None = None
    chunk_status: str | None = None
    rows: list = field(default_factory=list)
    message: str = ""
    seconds: float = 0.0

    @property
    def chunk_ids(self) -> list:
        return [r["id"] for r in self.rows]

    def summary(self) -> dict:
        """JSON-safe, no document text."""
        return {"source": self.source, "sha256": self.sha256, "outcome": self.outcome, "reason": self.reason,
                "retryable": self.retryable, "status": self.status, "stage": self.stage, "parser": self.parser,
                "parser_version": self.parser_version, "selection_reason": self.selection_reason,
                "attempts": self.attempts, "page_count": self.page_count, "chunk_status": self.chunk_status,
                "chunks": len(self.rows), "layout_notes": self.layout_notes,
                "pages": [{"page": p["page"], "status": p["status"],
                           "findings": [f["code"] for f in p["findings"] if f["status"] != PASS]} for p in self.pages],
                "message": self.message, "seconds": round(self.seconds, 4)}


def page_summary(p, notes=()) -> dict:
    return {"page": p.page, "status": p.status, "nonspace": p.nonspace, "metrics": p.metrics, "scripts": dict(p.scripts),
            "findings": [f.__dict__ for f in p.findings], "notes": list(notes)}


def _blocked_reason(attempts) -> str:
    reasons = [r for a in attempts for r in a.reasons]
    if any(r.endswith("IMAGE_ONLY_PAGE") for r in reasons):
        return "OCR_REQUIRED"
    if attempts and all(r.startswith(("PARSE_ERROR", "PARSER_UNAVAILABLE")) for a in attempts for r in a.reasons[:1]):
        return "PARSER_UNAVAILABLE" if any("PARSER_UNAVAILABLE" in a.reasons for a in attempts) else "PARSE_ERROR"
    if any("PARSER_UNAVAILABLE" in a.reasons for a in attempts):
        return "QUALITY_FAIL_FALLBACK_UNAVAILABLE"
    return "QUALITY_FAIL"


def prepare(path: Path, *, strategy: str = "auto", expected: str = "ko", allow_warn: bool = False,
            th: Thresholds = Thresholds(), parsers=None, expected_chunks: int | None = None,
            chunk_size: int = CHUNK_SIZE, chunk_step: int = CHUNK_STEP, max_bytes: int = MAX_PDF_BYTES,
            limits: ProcessingLimits | None = None, clock: Callable[[], float] | None = None,
            source: str | None = None) -> Prepared:
    """Steps 1-8. `limits` turns on the online policy (LOCAL_REQUIRED instead of processing)."""
    path = Path(path)
    clock = clock or time.perf_counter  # high resolution (monotonic is ~15 ms on Windows)
    t0 = clock()
    rep = Prepared(source=source or path.name)

    def finish(code, outcome, reason="", *, retryable=False):
        rep.code, rep.outcome, rep.reason, rep.retryable = code, outcome, reason, retryable
        rep.seconds = clock() - t0
        return rep

    def over_budget() -> bool:
        return limits is not None and clock() - t0 > limits.time_budget_s

    def local_required(reason, message):
        rep.status, rep.rows = FAIL, []
        rep.message = f"LOCAL_REQUIRED ({reason}): {message}; nothing embedded or stored"
        return finish(1, LOCAL_REQUIRED, reason)

    try:
        data = validate_pdf(path, max_bytes)                                # 1
    except InvalidPdf as exc:
        rep.message = f"invalid input: {exc}"
        return finish(2, INVALID, "NOT_PDF" if "header" in str(exc) else "INVALID_FILE")
    rep.sha256 = sha256_hex(data)                                           # 2
    if limits is not None:
        if len(data) > limits.max_bytes:
            rep.stage = "limits"
            return local_required("FILE_TOO_LARGE", f"{len(data)} bytes > online limit {limits.max_bytes}")
        rep.page_count = count_pages(path)
        if rep.page_count is not None and rep.page_count > limits.max_pages:
            rep.stage = "limits"
            return local_required("PAGE_LIMIT_EXCEEDED", f"{rep.page_count} pages > online limit {limits.max_pages}")
    rep.stage = "parse"
    kw = {"parsers": parsers} if parsers is not None else {}
    sel = select_parser(path, strategy, expected, th, **kw)                 # 3-5
    rep.attempts = [a.summary() for a in sel.attempts]
    rep.selection_reason = sel.reason
    if over_budget():
        return local_required("TIME_BUDGET_EXCEEDED", f"parsing exceeded the {limits.time_budget_s:g}s budget")
    if sel.chosen is None:                                                  # 6
        rep.stage, rep.status = "quality_gate", FAIL
        rep.message = "BLOCKED: no parser passed the Data Quality Gate; nothing embedded or stored"
        last = sel.attempts[-1] if sel.attempts else None
        if last and last.report:
            rep.pages = [page_summary(p) for p in last.report.pages]
        reason = _blocked_reason(sel.attempts)
        if limits is not None and reason in ("OCR_REQUIRED", "PARSER_UNAVAILABLE", "QUALITY_FAIL_FALLBACK_UNAVAILABLE"):
            # OCR and the fallback parser exist only in the local toolchain: hand the document to local processing.
            rep.stage = "quality_gate"
            return local_required(reason, "this document needs the local toolchain (OCR or fallback parser)")
        return finish(1, QUALITY_BLOCKED, reason)
    ch = sel.chosen
    rep.parser, rep.parser_version = ch.parser, ch.version
    rep.pages = [page_summary(p, notes) for p, notes in zip(ch.report.pages, [pt.notes for pt in ch.result.pages])]
    rep.document_findings = [f.__dict__ for f in ch.report.findings]
    rep.layout_notes = [f"p{pt.page}:{n}" for pt in ch.result.pages for n in pt.notes]
    if rep.page_count is None:
        rep.page_count = len(ch.result.pages)
    rep.stage = "chunk"
    rows = chunk_pages([(p.page, p.text) for p in ch.result.pages], rep.sha256, rep.source,  # 7
                       chunk_size, chunk_step)
    rep.rows = rows
    gate = gate_decision(ch.status, rows, expected, th, allow_warn)         # 8 (same policy as eval_parsers)
    rep.chunk_status, rep.status = gate.chunk_status, gate.status
    if gate.reason in ("NO_CHUNKS", "CHUNK_FAIL", "DOCUMENT_FAIL"):
        rep.stage = "chunk_gate"
        rep.message = "BLOCKED: chunk quality FAIL or no chunks; nothing embedded or stored"
        return finish(1, QUALITY_BLOCKED, gate.reason)
    if gate.reason == "WARN_NOT_APPROVED":
        rep.stage = "quality_gate"
        rep.message = "BLOCKED: gate result WARN; review the report and re-run with --allow-warn to accept"
        return finish(1, QUALITY_BLOCKED, "WARN_NOT_APPROVED", retryable=True)
    if expected_chunks is not None and len(rows) != expected_chunks:
        rep.stage, rep.status = "scope_check", FAIL
        rep.message = f"BLOCKED: {len(rows)} chunks != --expect-chunks {expected_chunks}; nothing embedded or stored"
        return finish(1, QUALITY_BLOCKED, "CHUNK_COUNT_MISMATCH")
    if over_budget():
        return local_required("TIME_BUDGET_EXCEEDED", f"processing exceeded the {limits.time_budget_s:g}s budget")
    rep.stage = "ready"
    return finish(0, READY)


def classify_error(exc: BaseException) -> dict:
    """오류 메시지 없이 종류와 코드만 반환한다."""
    import httpx

    try:
        import psycopg
    except ImportError:
        psycopg = None

    names = {cls.__name__ for cls in type(exc).__mro__}

    response = getattr(exc, "response", None)
    status = (
        getattr(exc, "status_code", None)
        or getattr(response, "status_code", None)
    )

    sqlstate = getattr(exc, "sqlstate", None)
    is_postgres = (
        psycopg is not None
        and isinstance(exc, psycopg.Error)
    )

    if (
        "APITimeoutError" in names
        or isinstance(exc, (httpx.TimeoutException, TimeoutError))
        or (
            is_postgres
            and isinstance(exc, psycopg.errors.ConnectionTimeout)
        )
    ):
        kind = "TIMEOUT"

    elif (
        "APIConnectionError" in names
        or isinstance(exc, (httpx.TransportError, ConnectionError))
    ):
        kind = "CONNECTION"

    elif isinstance(status, int):
        kind = f"HTTP_{status}"

    elif (
        "APIError" in names
        and type(exc).__module__.startswith("postgrest")
    ):
        kind = "DB_API_ERROR"

    elif is_postgres:
        if (
            isinstance(sqlstate, str)
            and sqlstate.startswith("08")
        ):
            kind = "CONNECTION"
        elif (
            isinstance(exc, psycopg.OperationalError)
            and not sqlstate
        ):
            kind = "CONNECTION"
        else:
            kind = "DB_ERROR"

    else:
        kind = "ERROR"

    code = (
        sqlstate
        if isinstance(sqlstate, str) and sqlstate
        else getattr(exc, "code", None)
    )

    return {
        "kind": kind,
        "type": type(exc).__name__,
        "status_code": status if isinstance(status, int) else None,
        "code": (
            code
            if isinstance(code, str) and len(code) <= 16
            else None
        ),
    }


def vector_problem(vectors, n: int, dim: int | None) -> str | None:
    """None when there are n finite numeric vectors of one length (== dim when given)."""
    if not isinstance(vectors, list) or len(vectors) != n:
        return f"expected {n} vectors, got {len(vectors) if isinstance(vectors, list) else type(vectors).__name__}"
    lengths = {len(v) if isinstance(v, (list, tuple)) else -1 for v in vectors}
    if len(lengths) != 1 or -1 in lengths or 0 in lengths:
        return f"inconsistent or empty vectors (lengths {sorted(lengths)})"
    if dim is not None and lengths != {dim}:
        return f"dimension {lengths.pop()} != {dim}"
    for v in vectors:
        for x in v:
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
                return "non-finite or non-numeric value (NaN/Infinity)"
    return None


def embedding_requests_needed(n_rows: int, batch: int = BATCH) -> int:
    return -(-n_rows // batch) if n_rows else 0


def embed_and_store(rows: list[dict], embed: Callable[[list[str]], list], store: Callable[[list[dict]], object], *,
                    dim: int | None, progress, batch: int = BATCH, on_error: Callable[[], None] = lambda: None) -> int:
    """Steps 9-10, batch by batch, each request sent once. `progress` is any object with the attributes
    stage, status, error, message, embedding_calls, db_writes (ingest's RunReport, batch/online records).
    Returns 0 stored, 3 embedding failed or invalid (that batch not written), 4 store failed (state unknown)."""
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        progress.stage = "embed"
        progress.embedding_calls += 1
        try:
            vectors = embed([r["content"] for r in part])
        except Exception as exc:  # noqa: BLE001 - never retried; classified without its text
            progress.status, progress.error = FAIL, classify_error(exc)
            on_error()
            progress.message = (f"EMBEDDING_FAILED ({progress.error['kind']}); not retried; this batch was not written "
                                f"(database writes so far: {progress.db_writes})")
            return 3
        problem = vector_problem(vectors, len(part), dim)
        if problem:
            progress.status, progress.error = FAIL, {"kind": "INVALID_EMBEDDING", "type": None, "status_code": None,
                                                     "code": None}
            on_error()
            progress.message = (f"INVALID_EMBEDDING ({problem}); this batch was not written "
                                f"(database writes so far: {progress.db_writes})")
            return 3
        for row, vec in zip(part, vectors, strict=True):
            row["embedding"] = vec
        progress.stage = "store"
        progress.db_writes += 1  # counted as attempted: a failed request may still have been committed
        try:
            store(part)
        except Exception as exc:  # noqa: BLE001 - never retried
            progress.status, progress.error = FAIL, classify_error(exc)
            on_error()
            progress.message = (f"DB_WRITE_FAILED ({progress.error['kind']}); not retried; DATABASE STATE UNKNOWN: "
                                f"query the target rows before any other action (write requests sent: {progress.db_writes})")
            return 4
    return 0


@dataclass
class StoreProgress:
    """Minimal `progress` object for batch and online callers."""
    stage: str = "embed"
    status: str = PASS
    error: dict | None = None
    message: str = ""
    embedding_calls: int = 0
    db_writes: int = 0


__all__ = ["BATCH", "CHUNK_SIZE", "CHUNK_STEP", "DONE", "DRY_RUN_OK", "EMBEDDING_DIM", "FAILED", "INVALID",
           "InvalidPdf", "LOCAL_REQUIRED", "MAX_PDF_BYTES", "Prepared", "ProcessingLimits", "QUALITY_BLOCKED", "READY",
           "StoreProgress", "WARN", "check_pdf_bytes", "classify_error", "count_pages", "document_key_from_filename",
           "embed_and_store", "embedding_requests_needed", "normalize_document_key", "page_summary", "prepare",
           "sha256_hex", "validate_pdf", "vector_problem"]
