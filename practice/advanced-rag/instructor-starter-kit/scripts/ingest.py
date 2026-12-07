"""Local-only initial load for one approved text PDF; not incremental migration.

Order (enforced; nothing external happens before step 9):
 1 validate file  2 sha256  3 parse all pages  4 page quality  5 parser choice/fallback
 6 final gate  7 chunk  8 chunk quality  9 embed  10 Supabase upsert  11 report

Parsers: AUTO = pypdf, then pypdfium2 if pypdf is not PASS.
WARN blocks unless --allow-warn; FAIL always blocks (no flag overrides it).
Exit codes: 0 loaded (or dry-run gate passed), 1 quality gate blocked (or --expect-chunks mismatch),
2 usage / invalid file / unsafe or unwritable --report path (checked before parsing: it may never be the
input PDF), 3 embedding failed or returned invalid vectors (nothing written), 4 database write failed
(DATABASE STATE UNKNOWN: query the target rows before doing anything else).
Usage (unchanged):   python scripts/ingest.py file.pdf --approved
Parse + gate only:   python scripts/ingest.py file.pdf --dry-run

Execution controls (B03-24B): every external request is sent once. The OpenAI SDK, LangChain and the
Supabase/PostgREST client all run with retries disabled, and the HTTP clients count the requests they send
(embedding_http_requests / db_http_requests in the report). HTTP_TIMEOUT_S is an httpx per-phase limit
(connect, write, pool, and read = longest wait between received bytes), not a wall-clock cap on a request.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):  # `python scripts/ingest.py` keeps working
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.pdf_engine import (BATCH, CHUNK_SIZE, CHUNK_STEP, MAX_PDF_BYTES, InvalidPdf,  # noqa: E402,F401
                                classify_error, embed_and_store, page_summary, prepare, vector_problem)
from scripts.pdf_engine import validate_pdf as _engine_validate_pdf  # noqa: E402
from scripts.pdf_parsers import STRATEGIES  # noqa: E402
from scripts.pdf_quality import FAIL, PASS, WARN, Thresholds  # noqa: E402,F401
from scripts.safe_output import UnsafeOutputPath, atomic_write_text, check_output_path  # noqa: E402

def validate_pdf(path: Path) -> bytes:
    return _engine_validate_pdf(path, MAX_PDF_BYTES)


EMBEDDING_MODEL, EMBEDDING_DIM = "text-embedding-3-small", 1536
HTTP_TIMEOUT_S = 30.0  # httpx per-phase limit (connect / write / pool / read gap), not a total deadline


class HttpCounter:
    """httpx request hook: counts every HTTP request actually handed to the transport (retries included)."""

    def __init__(self):
        self.requests = 0

    def __call__(self, request) -> None:
        self.requests += 1


def http_client(counter: HttpCounter, transport=None):
    """Plain httpx client: no transport retries, 30 s per-phase timeout, request counting."""
    import httpx
    return httpx.Client(timeout=httpx.Timeout(HTTP_TIMEOUT_S),
                        transport=transport if transport is not None else httpx.HTTPTransport(retries=0),
                        event_hooks={"request": [counter]})


def default_embedder(*, client=None):
    from langchain_openai import OpenAIEmbeddings
    # max_retries=0: the OpenAI SDK sends each request once (LangChain's sync path adds no retry layer).
    # check_embedding_ctx_length=False: raw text in one batch request; no tiktoken encoding download.
    # Chunks are <= 1000 characters, far below the model's 8191-token input limit.
    return OpenAIEmbeddings(model=EMBEDDING_MODEL, max_retries=0, timeout=HTTP_TIMEOUT_S,
                            check_embedding_ctx_length=False, http_client=client)


def default_db(*, client=None):
    from supabase import create_client
    from supabase.lib.client_options import SyncClientOptions
    # postgrest_client_retry=False: no automatic resend (by default postgrest-py retries GET/HEAD on 503/520
    # and network errors; the upsert is a POST and was never retried, but nothing is resent now).
    # With an explicit httpx client, the timeout comes from that client (HTTP_TIMEOUT_S).
    options = SyncClientOptions(postgrest_client_retry=False, postgrest_client_timeout=HTTP_TIMEOUT_S, httpx_client=client)
    return create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"], options=options)


@dataclass
class RunReport:
    source: str
    sha256: str = ""
    dry_run: bool = False
    strategy: str = ""
    expected: str = ""
    status: str = FAIL
    stage: str = "validate"
    parser: str | None = None
    parser_version: str | None = None
    selection_reason: str = ""
    attempts: list = field(default_factory=list)
    layout_notes: list = field(default_factory=list)  # non-blocking (e.g. DROP_CAP_SPLIT), never gate WARNs
    pages: list = field(default_factory=list)
    document_findings: list = field(default_factory=list)
    chunks: int = 0
    chunk_ids: list = field(default_factory=list)
    chunk_status: str | None = None
    chunk_settings: dict = field(default_factory=lambda: {"size": CHUNK_SIZE, "step": CHUNK_STEP,
                                                          "overlap": CHUNK_SIZE - CHUNK_STEP})
    embedding_calls: int = 0
    db_writes: int = 0
    embedding_http_requests: int | None = None  # counted at the HTTP layer (default clients only)
    db_http_requests: int | None = None
    error: dict | None = None  # kind/type/status only, never the exception text
    message: str = ""

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, indent=2)


def run(pdf: Path, *, approved: bool, dry_run: bool = False, strategy: str = "auto", expected: str = "ko",
        allow_warn: bool = False, th: Thresholds = Thresholds(), parsers=None,
        embedder_factory: Callable = default_embedder, db_factory: Callable = default_db,
        expected_chunks: int | None = None, embedding_dim: int | None = None,
        http_transport=None) -> tuple[int, RunReport]:
    rep = RunReport(source=pdf.name, dry_run=dry_run, strategy=strategy, expected=expected)
    prep = prepare(pdf, strategy=strategy, expected=expected, allow_warn=allow_warn, th=th, parsers=parsers,  # 1-8
                   expected_chunks=expected_chunks, chunk_size=CHUNK_SIZE, chunk_step=CHUNK_STEP,
                   max_bytes=MAX_PDF_BYTES)
    for name in ("sha256", "status", "stage", "parser", "parser_version", "selection_reason", "attempts",
                 "layout_notes", "pages", "document_findings", "chunk_status", "message"):
        setattr(rep, name, getattr(prep, name))
    rows = prep.rows
    rep.chunks, rep.chunk_ids = len(rows), prep.chunk_ids
    if prep.code != 0:
        return prep.code, rep
    rep.stage = "chunk"
    if dry_run:
        rep.stage = "dry_run"
        rep.message = f"DRY-RUN: gate {rep.status}; {len(rows)} chunks would be embedded (no API/DB call made)"
        return 0, rep
    if not approved:
        rep.message = "--approved is required for a real load"
        return 2, rep
    rep.stage = "embed"
    emb_counter, db_counter = HttpCounter(), HttpCounter()
    if embedder_factory is default_embedder:                                # 9
        model = default_embedder(client=http_client(emb_counter, http_transport))
        rep.embedding_http_requests = 0
        dim = embedding_dim if embedding_dim is not None else EMBEDDING_DIM
    else:
        model, dim = embedder_factory(), embedding_dim
    if db_factory is default_db:
        db = default_db(client=http_client(db_counter, http_transport))
        rep.db_http_requests = 0
    else:
        db = db_factory()

    def counts():
        if rep.embedding_http_requests is not None:
            rep.embedding_http_requests = emb_counter.requests
        if rep.db_http_requests is not None:
            rep.db_http_requests = db_counter.requests

    code = embed_and_store(rows, model.embed_documents,                     # 9-10
                           lambda batch: db.table("poc_chunks").upsert(batch).execute(),
                           dim=dim, progress=rep, batch=BATCH, on_error=counts)
    if code:
        return code, rep
    counts()
    rep.stage = "done"
    rep.message = f"Loaded {len(rows)} chunks; sha256={rep.sha256}"
    return 0, rep


_page_summary = page_summary  # kept for compatibility


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pdf", type=Path)
    p.add_argument("--approved", action="store_true", help="required for a real load (data and API cost approved)")
    p.add_argument("--dry-run", action="store_true", help="parse + quality gate + chunk only; no API, no DB")
    p.add_argument("--parser", choices=STRATEGIES, default=os.getenv("INGEST_PDF_PARSER", "auto"),
                   help="auto (default; env INGEST_PDF_PARSER: pypdf -> pypdfium2) | pypdf | pypdfium2")
    p.add_argument("--expected-lang", choices=("ko", "en", "auto"), default="ko",
                   help="scripts the document is expected to contain (ko = Hangul+Hanja+Latin)")
    p.add_argument("--allow-warn", action="store_true", help="accept a WARN gate result")
    p.add_argument("--report", type=Path, help="write the JSON run report (no document text) to this path")
    p.add_argument("--expect-chunks", type=int, metavar="N",
                   help="block before any external call unless exactly N chunks are produced (approved scope)")
    return p


def main(argv=None, **deps) -> int:
    a = build_parser().parse_args(argv)
    if not a.dry_run and not a.approved:
        build_parser().error("the following arguments are required: --approved (or use --dry-run)")
    if a.report:  # before parsing and before any client: the report may never replace the source PDF
        try:
            check_output_path(a.report, [a.pdf])
        except UnsafeOutputPath as exc:
            build_parser().error(f"--report: {exc}")
    if not a.dry_run:
        from dotenv import load_dotenv
        load_dotenv()
    code, rep = run(a.pdf, approved=a.approved, dry_run=a.dry_run, strategy=a.parser, expected=a.expected_lang,
                    allow_warn=a.allow_warn, expected_chunks=a.expect_chunks, **deps)
    if a.report:
        try:
            atomic_write_text(a.report, rep.to_json(), protected=[a.pdf])
        except (OSError, UnsafeOutputPath) as exc:
            print(f"report not written ({type(exc).__name__}: {exc}); existing files were left unchanged",
                  file=sys.stderr)
            if rep.db_writes:  # the report failure says nothing about the database: it was already written to
                print(f"the run itself ended with exit {code} at stage '{rep.stage}' after {rep.db_writes} database "
                      "write request(s); verify the database by query, do not re-run", file=sys.stderr)
            code = 2
    print(rep.to_json() if a.dry_run or code else rep.message)
    if code and not a.dry_run:
        print(rep.message, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
