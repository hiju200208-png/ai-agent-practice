"""Approved local PDF ingestion using a personal PostgreSQL account.

Order:
1. Validate PDF
2. Calculate SHA256
3. Parse pages
4. Check page quality
5. Select parser
6. Check document quality
7. Create chunks
8. Check chunk quality
9. Create embeddings
10. Store chunks in the personal DB schema
11. Report results

Dry-run performs parsing, quality checks, and chunking only.
It does not call an embedding API or connect to the database.

Exit codes:
0: Success
1: Quality gate blocked
2: Usage, input, or report-path error
3: Embedding failed
4: Database write failed; inspect stored rows before retrying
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


# Keep direct execution working:
# python scripts/ingest.py ...
if __package__ in (None, ""):
    sys.path.insert(
        0,
        str(Path(__file__).resolve().parent.parent),
    )


from scripts.pdf_engine import (
    BATCH,
    CHUNK_SIZE,
    CHUNK_STEP,
    MAX_PDF_BYTES,
    InvalidPdf,
    classify_error,
    embed_and_store,
    page_summary,
    prepare,
    vector_problem,
)
from scripts.pdf_engine import validate_pdf as _engine_validate_pdf
from scripts.pdf_parsers import STRATEGIES
from scripts.pdf_quality import FAIL, PASS, WARN, Thresholds
from scripts.safe_output import (
    UnsafeOutputPath,
    atomic_write_text,
    check_output_path,
)


EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIM = 1536
HTTP_TIMEOUT_S = 30.0


def validate_pdf(path: Path) -> bytes:
    return _engine_validate_pdf(path, MAX_PDF_BYTES)


class HttpCounter:
    """Count HTTP requests actually sent."""

    def __init__(self):
        self.requests = 0

    def __call__(self, request) -> None:
        self.requests += 1


def http_client(counter: HttpCounter, transport=None):
    """HTTP client without automatic transport retries."""
    import httpx

    return httpx.Client(
        timeout=httpx.Timeout(HTTP_TIMEOUT_S),
        transport=(
            transport
            if transport is not None
            else httpx.HTTPTransport(retries=0)
        ),
        event_hooks={"request": [counter]},
    )


def default_embedder(*, client=None):
    from langchain_openai import OpenAIEmbeddings

    return OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        max_retries=0,
        timeout=HTTP_TIMEOUT_S,
        check_embedding_ctx_length=False,
        http_client=client,
    )


def default_db(*, client=None):
    """Check personal DB access before embedding; return the chunk store."""
    from psycopg import sql

    from scripts.personal_db import (
        PersonalChunkStore,
        get_connection,
    )

    # The DB adapter does not use the optional HTTP client.
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("""
                    SELECT id
                    FROM {}.poc_chunks
                    LIMIT 0
                """).format(
                    sql.Identifier(os.environ["DB_SCHEMA"])
                )
            )

    return PersonalChunkStore()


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

    # Non-blocking layout notes.
    layout_notes: list = field(default_factory=list)

    pages: list = field(default_factory=list)
    document_findings: list = field(default_factory=list)
    chunks: int = 0
    chunk_ids: list = field(default_factory=list)
    chunk_status: str | None = None

    chunk_settings: dict = field(
        default_factory=lambda: {
            "size": CHUNK_SIZE,
            "step": CHUNK_STEP,
            "overlap": CHUNK_SIZE - CHUNK_STEP,
        }
    )

    embedding_calls: int = 0
    db_writes: int = 0
    embedding_http_requests: int | None = None

    # Personal PostgreSQL connections do not use HTTP.
    db_http_requests: int | None = None

    # Error metadata only; do not include credentials or document text.
    error: dict | None = None
    message: str = ""

    def to_json(self) -> str:
        return json.dumps(
            self.__dict__,
            ensure_ascii=False,
            indent=2,
        )


def run(
    pdf: Path,
    *,
    approved: bool,
    dry_run: bool = False,
    strategy: str = "auto",
    expected: str = "ko",
    allow_warn: bool = False,
    th: Thresholds = Thresholds(),
    parsers=None,
    embedder_factory: Callable = default_embedder,
    db_factory: Callable = default_db,
    expected_chunks: int | None = None,
    embedding_dim: int | None = None,
    http_transport=None,
) -> tuple[int, RunReport]:
    rep = RunReport(
        source=pdf.name,
        dry_run=dry_run,
        strategy=strategy,
        expected=expected,
    )

    prep = prepare(
        pdf,
        strategy=strategy,
        expected=expected,
        allow_warn=allow_warn,
        th=th,
        parsers=parsers,
        expected_chunks=expected_chunks,
        chunk_size=CHUNK_SIZE,
        chunk_step=CHUNK_STEP,
        max_bytes=MAX_PDF_BYTES,
    )

    for name in (
        "sha256",
        "status",
        "stage",
        "parser",
        "parser_version",
        "selection_reason",
        "attempts",
        "layout_notes",
        "pages",
        "document_findings",
        "chunk_status",
        "message",
    ):
        setattr(rep, name, getattr(prep, name))

    rows = prep.rows
    rep.chunks = len(rows)
    rep.chunk_ids = prep.chunk_ids

    if prep.code != 0:
        return prep.code, rep

    rep.stage = "chunk"

    if dry_run:
        rep.stage = "dry_run"
        rep.message = (
            f"DRY-RUN: gate {rep.status}; "
            f"{len(rows)} chunks would be embedded "
            "(no API/DB call made)"
        )
        return 0, rep

    if not approved:
        rep.message = "--approved is required for a real load"
        return 2, rep

    rep.stage = "embed"
    emb_counter = HttpCounter()

    if embedder_factory is default_embedder:
        model = default_embedder(
            client=http_client(
                emb_counter,
                http_transport,
            )
        )
        rep.embedding_http_requests = 0
        dim = (
            embedding_dim
            if embedding_dim is not None
            else EMBEDDING_DIM
        )
    else:
        model = embedder_factory()
        dim = embedding_dim

    if db_factory is default_db:
        db = default_db()
        write_batch = db.upsert
        rep.db_http_requests = None
    else:
        # Preserve the injected DB interface used by existing tests.
        db = db_factory()
        write_batch = (
            lambda batch:
            db.table("poc_chunks").upsert(batch).execute()
        )

    def counts():
        if rep.embedding_http_requests is not None:
            rep.embedding_http_requests = emb_counter.requests

    code = embed_and_store(
        rows,
        model.embed_documents,
        write_batch,
        dim=dim,
        progress=rep,
        batch=BATCH,
        on_error=counts,
    )

    if code:
        return code, rep

    counts()
    rep.stage = "done"
    rep.message = (
        f"Loaded {len(rows)} chunks; "
        f"sha256={rep.sha256}"
    )
    return 0, rep


# Kept for compatibility.
_page_summary = page_summary


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    p.add_argument(
        "pdf",
        type=Path,
    )

    p.add_argument(
        "--approved",
        action="store_true",
        help="required for a real load (data and API cost approved)",
    )

    p.add_argument(
        "--dry-run",
        action="store_true",
        help="parse + quality gate + chunk only; no API, no DB",
    )

    p.add_argument(
        "--parser",
        choices=STRATEGIES,
        default=os.getenv("INGEST_PDF_PARSER", "auto"),
        help=(
            "auto (default; env INGEST_PDF_PARSER: "
            "pypdf -> pypdfium2) | pypdf | pypdfium2"
        ),
    )

    p.add_argument(
        "--expected-lang",
        choices=("ko", "en", "auto"),
        default="ko",
    )

    p.add_argument(
        "--allow-warn",
        action="store_true",
        help="accept a WARN gate result",
    )

    p.add_argument(
        "--report",
        type=Path,
        help="write the JSON run report (no document text) to this path",
    )

    p.add_argument(
        "--expect-chunks",
        type=int,
        metavar="N",
        help=(
            "block before any external call unless exactly "
            "N chunks are produced (approved scope)"
        ),
    )

    return p


def main(argv=None, **deps) -> int:
    a = build_parser().parse_args(argv)

    if not a.dry_run and not a.approved:
        build_parser().error(
            "the following arguments are required: "
            "--approved (or use --dry-run)"
        )

    # Validate the report path before parsing or opening clients.
    if a.report:
        try:
            check_output_path(a.report, [a.pdf])
        except UnsafeOutputPath as exc:
            build_parser().error(f"--report: {exc}")

    if not a.dry_run:
        from dotenv import load_dotenv

        load_dotenv()

    code, rep = run(
        a.pdf,
        approved=a.approved,
        dry_run=a.dry_run,
        strategy=a.parser,
        expected=a.expected_lang,
        allow_warn=a.allow_warn,
        expected_chunks=a.expect_chunks,
        **deps,
    )

    if a.report:
        try:
            atomic_write_text(
                a.report,
                rep.to_json(),
                protected=[a.pdf],
            )
        except (OSError, UnsafeOutputPath) as exc:
            print(
                f"report not written "
                f"({type(exc).__name__}: {exc}); "
                "existing files were left unchanged",
                file=sys.stderr,
            )

            if rep.db_writes:
                print(
                    f"the run itself ended with exit {code} "
                    f"at stage '{rep.stage}' after "
                    f"{rep.db_writes} database write request(s); "
                    "verify the database by query, do not re-run",
                    file=sys.stderr,
                )

            code = 2

    print(
        rep.to_json()
        if a.dry_run or code
        else rep.message
    )

    if code and not a.dry_run:
        print(
            rep.message,
            file=sys.stderr,
        )

    return code


if __name__ == "__main__":
    raise SystemExit(main())