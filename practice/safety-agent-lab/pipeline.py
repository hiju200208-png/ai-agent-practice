"""Ingest synthetic (or separately approved) lab PDFs and manage validated version pointers.

Chunking (LAB_CHUNKING): baseline (default, original 700/100 page windows), improved
(structure-aware), advanced (per-element adaptive with tables, charts, images, OCR).
Limits (LAB_LIMIT_PROFILE): classroom (default, one transaction per document) or large
(page batches that commit separately and can resume; searchable only after activation).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pymupdf
from psycopg.types.json import Jsonb

from common import (
    CATEGORIES, FIXTURE_SUBJECT, Conflict, Missing, chunking_strategy, data_root, db, embed,
    data_source, is_live_provider, limits, processing_version, profile, record_usage,
    require_data_permission, require_mode, synthetic_registry,
)

# Classroom profile values, kept as module constants for compatibility.
MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 80
MAX_CHUNKS = 1000
BATCH_SIZE = 32
TIME_LIMIT = 30


def read_source(path, root, max_bytes=MAX_BYTES):
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix.lower() != ".pdf" or not path.is_file():
        raise ValueError("Use a synthetic PDF under the configured data directory.")
    with path.open("rb") as source:
        raw = source.read(max_bytes + 1)
    if not raw or len(raw) > max_bytes:
        raise ValueError("PDF is empty or exceeds the byte limit.")
    return raw


def hash_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def inspect_source(path, root, max_bytes):
    """Large files: check location and size and hash in 1 MiB blocks without loading them."""
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix.lower() != ".pdf" or not path.is_file():
        raise ValueError("Use a synthetic PDF under the configured data directory.")
    size = path.stat().st_size
    if not size or size > max_bytes:
        raise ValueError("PDF is empty or exceeds the byte limit.")
    return path, size, hash_file(path)


def check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("Offline processing exceeded its time limit.")


def synthetic_allowed(document, digest):
    """Generated fixtures carry the subject marker; instructor PDFs must be registered by SHA-256."""
    return document.metadata.get("subject") == FIXTURE_SUBJECT or digest in synthetic_registry()


@contextmanager
def open_pdf(source, *, synthetic=True, max_pages=MAX_PAGES, digest=None):
    """Open bytes or a path and apply page, encryption and synthetic-origin checks."""
    try:
        if isinstance(source, (bytes, bytearray)):
            document = pymupdf.open(stream=source, filetype="pdf")
        else:
            document = pymupdf.open(source, filetype="pdf")
    except (pymupdf.FileDataError, pymupdf.EmptyFileError) as exc:
        raise ValueError("PDF could not be parsed.") from exc
    with document:
        if not 1 <= len(document) <= max_pages:
            raise ValueError("PDF page limit exceeded.")
        if document.needs_pass:
            raise ValueError("Encrypted PDFs are not accepted.")
        if synthetic:
            if digest is None:
                digest = hashlib.sha256(source).hexdigest() if isinstance(source, (bytes, bytearray)) else hash_file(source)
            if not synthetic_allowed(document, digest):
                raise ValueError("Only generated synthetic PDFs are accepted in OFFLINE mode. "
                                 "Register an instructor-made synthetic PDF with scripts/register_synthetic.py.")
        yield document


def parse_pdf(raw, deadline=None, *, synthetic=True):
    if deadline is None:
        deadline = time.monotonic() + TIME_LIMIT
    with open_pdf(raw, synthetic=synthetic) as document:
        pages = []
        for page in document:
            check_deadline(deadline)
            pages.append({"page": page.number + 1, "raw_text": page.get_text()})
    return pages


def chunk_pages(pages, size, overlap, deadline=None, max_chunks=MAX_CHUNKS):
    if deadline is None:
        deadline = time.monotonic() + TIME_LIMIT
    rows = []
    for page in pages:
        text = re.sub(r"\s+", " ", page["raw_text"]).strip()
        for index, start in enumerate(range(0, len(text), size - overlap)):
            check_deadline(deadline)
            chunk = text[start:start + size]
            if re.search(r"[^\W_]", chunk):
                if len(rows) >= max_chunks:
                    raise ValueError("Document exceeds the chunk limit.")
                rows.append((page["page"], index, chunk))
            if start + size >= len(text):
                break
    if not rows:
        raise ValueError("No searchable text; review the synthetic fixture.")
    return rows


def simple_page_type(text):
    chars = len(text.strip())
    return "blank" if chars == 0 else ("low_text" if chars < 20 else "text")


def process_pages(document, numbers, strategy, size, overlap, deadline):
    """Return (page_rows, chunk_rows) for the given 1-based page numbers.

    page_rows: (page, raw_text, page_type, analysis); chunk_rows: (page, index, content, type, meta).
    """
    from chunking import chunk_analysis
    from extraction import analyze_page

    page_rows, analyses = [], []
    for number in numbers:
        check_deadline(deadline)
        page = document[number - 1]
        if strategy == "baseline":
            text = page.get_text()
            page_rows.append((number, text, simple_page_type(text), {}))
            analyses.append({"page": number, "raw_text": text})
        else:
            analysis = analyze_page(page, run_ocr=strategy == "advanced")
            stored = {k: analysis[k] for k in ("content_types", "two_column", "chars")}
            stored["elements"] = [{k: v for k, v in e.items() if k != "size"} for e in analysis["elements"]
                                  if e["type"] in ("table", "chart", "image", "ocr_text")]
            page_rows.append((number, analysis["raw_text"], analysis["page_type"], stored))
            analyses.append(analysis)
    try:
        if strategy == "baseline":
            chunks = [(p, i, c, "text", {"method": "page-char"})
                      for p, i, c in chunk_pages(analyses, size, overlap, deadline, max_chunks=10 ** 9)]
        else:
            chunks = chunk_analysis(analyses, strategy, size, overlap)
    except ValueError:  # this batch has no searchable text; the caller decides for the document
        chunks = []
    return page_rows, chunks


def write_archive(path, raw, digest):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise Conflict("Archive checksum differs from the expected content.")
        return
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if hashlib.sha256(temp.read_bytes()).hexdigest() != digest:
            raise OSError("Archive temporary checksum mismatch.")
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def copy_archive(dest, source, digest):
    """Streaming variant of write_archive for large files."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if not dest.is_file() or hash_file(dest) != digest:
            raise Conflict("Archive checksum differs from the expected content.")
        return
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".pending-", delete=False) as stream:
            temp = Path(stream.name)
            with Path(source).open("rb") as src:
                shutil.copyfileobj(src, stream, 1 << 20)
            stream.flush()
            os.fsync(stream.fileno())
        if hash_file(temp) != digest:
            raise OSError("Archive temporary checksum mismatch.")
        os.replace(temp, dest)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def log(doc, action, status, detail):
    with db() as c:
        c.execute(
            "INSERT INTO pipeline_runs(document_id,action,status,detail) VALUES(%s,%s,%s,%s)",
            (doc, action, status, Jsonb(detail)),
        )


def lock_document(connection, doc):
    connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (doc,))


def _insert_rows(cursor, version, page_rows, chunks, strategy, trace_id, deadline, batch, counter):
    cursor.executemany(
        "INSERT INTO pages(version_id,page,raw_text,page_type,analysis) VALUES(%s,%s,%s,%s,%s)",
        [(version, number, text, kind, Jsonb(analysis)) for number, text, kind, analysis in page_rows],
    )
    for start in range(0, len(chunks), batch):
        check_deadline(deadline)
        part = chunks[start:start + batch]
        vectors = embed([row[2] for row in part], trace_id=trace_id)
        counter["calls"] += 1
        if len(vectors) != len(part):
            raise RuntimeError("Embedding result count mismatch.")
        cursor.executemany(
            "INSERT INTO chunks(version_id,page,chunk_index,content,embedding,content_type,chunking_strategy,metadata)"
            " VALUES(%s,%s,%s,%s,%s::vector,%s,%s,%s)",
            [(version, page, index, content, str(vector), kind, strategy, Jsonb(meta))
             for (page, index, content, kind, meta), vector in zip(part, vectors, strict=True)],
        )


def _validate(doc, category, title, url, expected_sha, synthetic):
    if category not in CATEGORIES or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", doc):
        raise ValueError("Invalid document ID or category.")
    if not title.strip():
        raise ValueError("A document title is required.")
    if synthetic and not url.startswith(("fixture://", "https://example.invalid/")):
        raise ValueError("Use a title and synthetic document source identifier.")
    if not synthetic and not url.startswith("https://"):
        raise ValueError("Approved real documents need their official https source URL.")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha):
        raise ValueError("A SHA-256 value is required.")


def _count(values):
    out = {}
    for value in values:
        out[value] = out.get(value, 0) + 1
    return out


def ingest(doc, category, title, url, path, expected_sha, activate=True):
    require_mode()
    synthetic = data_source() == "synthetic"
    limit = limits()
    deadline = time.monotonic() + limit["time_limit"]
    trace_id = uuid4().hex
    counter = {"calls": 0}
    try:
        _validate(doc, category, title, url, expected_sha, synthetic)
        if limit["page_batch"]:
            return _ingest_batched(doc, category, title, url, path, expected_sha, activate, synthetic,
                                   limit, deadline, trace_id, counter)
        root = data_root()
        raw = read_source(path, root, limit["max_bytes"])
        digest = hashlib.sha256(raw).hexdigest()
        if digest != expected_sha.lower():
            raise ValueError("SHA mismatch.")
        # Separate approvals: storing/parsing a real document, and sending its text out.
        require_data_permission(doc, digest, "local_processing")
        if is_live_provider():
            require_data_permission(doc, digest, "external_embedding")
        processing = processing_version()
        strategy = chunking_strategy()
        size, overlap, _model = profile()
        with db() as connection:
            lock_document(connection, doc)
            check_deadline(deadline)
            existing = connection.execute("SELECT * FROM documents WHERE id=%s", (doc,)).fetchone()
            if existing and (existing["category"], existing["title"], existing["source_url"]) != (category, title, url):
                raise Conflict("Document metadata differs; use the original values.")
            found = connection.execute(
                "SELECT id FROM versions WHERE document_id=%s AND sha256=%s AND processing_version=%s",
                (doc, digest, processing),
            ).fetchone()
            if found:
                detail = {"status": "SKIPPED", "version": found["id"], "trace_id": trace_id, "embedding_calls": 0}
            else:
                started = time.perf_counter()
                with open_pdf(raw, synthetic=synthetic, max_pages=limit["max_pages"], digest=digest) as document:
                    numbers = list(range(1, len(document) + 1))
                    page_rows, chunks = process_pages(document, numbers, strategy, size, overlap, deadline)
                if not chunks:
                    raise ValueError("No searchable text; review the synthetic fixture.")
                if len(chunks) > limit["max_chunks"]:
                    raise ValueError("Document exceeds the chunk limit.")
                dest = root / "raw" / (digest + ".pdf")
                if not existing:
                    connection.execute(
                        "INSERT INTO documents(id,category,title,source_url) VALUES(%s,%s,%s,%s)",
                        (doc, category, title, url),
                    )
                version = connection.execute(
                    "INSERT INTO versions(document_id,sha256,processing_version,file_path,status,pages_total,pages_done)"
                    " VALUES(%s,%s,%s,%s,'READY',%s,%s) RETURNING id",
                    (doc, digest, processing, str(dest), len(page_rows), len(page_rows)),
                ).fetchone()["id"]
                with connection.cursor() as cursor:
                    _insert_rows(cursor, version, page_rows, chunks, strategy, trace_id, deadline,
                                 limit["embed_batch"], counter)
                if activate and not existing:
                    connection.execute("UPDATE documents SET active_version=%s WHERE id=%s", (version, doc))
                check_deadline(deadline)
                write_archive(dest, raw, digest)
                detail = {
                    "status": "SUCCESS", "version": version, "trace_id": trace_id, "embedding_calls": counter["calls"],
                    "pages": len(page_rows), "chunks": len(chunks),
                    "low_text_pages": [row[0] for row in page_rows if len(row[1].strip()) < 20],
                }
                if strategy != "baseline":
                    detail.update(chunking=strategy, page_types={str(r[0]): r[2] for r in page_rows},
                                  content_types=_count(c[3] for c in chunks),
                                  elapsed_ms=round((time.perf_counter() - started) * 1000))
            connection.execute(
                "INSERT INTO pipeline_runs(document_id,action,status,detail) VALUES(%s,%s,%s,%s)",
                (doc, "ingest", detail["status"], Jsonb(detail)),
            )
        return detail
    except Exception as exc:
        # A logging outage must not mask the reason the document transaction rolled back.
        try:
            record_usage("failed_calls", trace_id)
            log(doc, "ingest", "FAILED", {"error": type(exc).__name__, "embedding_calls": counter["calls"],
                                          "trace_id": trace_id})
        except Exception:
            pass
        raise


def _ingest_batched(doc, category, title, url, path, expected_sha, activate, synthetic, limit, deadline, trace_id, counter):
    """Large profile: each page batch commits on its own; a failed or interrupted run resumes.

    The version stays PROCESSING (or FAILED) until every page is stored, and activation only
    accepts READY versions, so searches keep using the previous active version meanwhile.
    """
    root = data_root()
    source, size_bytes, digest = inspect_source(path, root, limit["max_bytes"])
    if digest != expected_sha.lower():
        raise ValueError("SHA mismatch.")
    require_data_permission(doc, digest, "local_processing")
    if is_live_provider():
        require_data_permission(doc, digest, "external_embedding")
    processing = processing_version()
    strategy = chunking_strategy()
    size, overlap, _model = profile()
    dest = root / "raw" / (digest + ".pdf")
    started = time.perf_counter()
    with db() as guard:  # session lock: one ingest per document across all batch transactions
        guard.autocommit = True
        guard.execute("SELECT pg_advisory_lock(hashtext(%s))", (doc,))
        try:
            with open_pdf(str(source), synthetic=synthetic, max_pages=limit["max_pages"], digest=digest) as document:
                total = len(document)
                with db() as connection:
                    existing = connection.execute("SELECT * FROM documents WHERE id=%s", (doc,)).fetchone()
                    if existing and (existing["category"], existing["title"], existing["source_url"]) != (category, title, url):
                        raise Conflict("Document metadata differs; use the original values.")
                    found = connection.execute(
                        "SELECT * FROM versions WHERE document_id=%s AND sha256=%s AND processing_version=%s",
                        (doc, digest, processing)).fetchone()
                    if found and found["status"] == "READY":
                        detail = {"status": "SKIPPED", "version": found["id"], "trace_id": trace_id, "embedding_calls": 0}
                        connection.execute(
                            "INSERT INTO pipeline_runs(document_id,action,status,detail) VALUES(%s,'ingest','SKIPPED',%s)",
                            (doc, Jsonb(detail)))
                        return detail
                    if not existing:
                        connection.execute("INSERT INTO documents(id,category,title,source_url) VALUES(%s,%s,%s,%s)",
                                           (doc, category, title, url))
                    if found:
                        version, done = found["id"], found["pages_done"]
                        connection.execute("UPDATE versions SET status='PROCESSING', detail=detail || %s WHERE id=%s",
                                           (Jsonb({"resumed_from_page": done + 1}), version))
                    else:
                        version = connection.execute(
                            "INSERT INTO versions(document_id,sha256,processing_version,file_path,status,pages_total,pages_done)"
                            " VALUES(%s,%s,%s,%s,'PROCESSING',%s,0) RETURNING id",
                            (doc, digest, processing, str(dest), total)).fetchone()["id"]
                        done = 0
                    stored = connection.execute("SELECT count(*) AS n FROM chunks WHERE version_id=%s",
                                                (version,)).fetchone()["n"]
                resumed_from = done + 1
                for first in range(done + 1, total + 1, limit["page_batch"]):
                    numbers = list(range(first, min(first + limit["page_batch"], total + 1)))
                    page_rows, chunks = process_pages(document, numbers, strategy, size, overlap, deadline)
                    if stored + len(chunks) > limit["max_chunks"]:
                        raise ValueError("Document exceeds the chunk limit.")
                    if counter["calls"] + -(-len(chunks) // limit["embed_batch"]) > limit["max_embedding_calls"]:
                        raise ValueError("Embedding call limit for one run would be exceeded.")
                    with db() as connection, connection.cursor() as cursor:
                        _insert_rows(cursor, version, page_rows, chunks, strategy, trace_id, deadline,
                                     limit["embed_batch"], counter)
                        cursor.execute("UPDATE versions SET pages_done=%s, detail=detail || %s WHERE id=%s",
                                       (numbers[-1], Jsonb({"progress": f"{numbers[-1]}/{total}"}), version))
                    stored += len(chunks)
                    inject = os.getenv("LAB_FAIL_AFTER_PAGE", "").strip()
                    if inject and synthetic and numbers[-1] >= int(inject) and numbers[-1] < total:
                        # Rehearsal only: simulate a crash after this batch was committed.
                        raise RuntimeError(f"Injected rehearsal failure after page {numbers[-1]}.")
            if stored == 0:
                raise ValueError("No searchable text; review the synthetic fixture.")
            check_deadline(deadline)
            copy_archive(dest, source, digest)
            with db() as connection:
                connection.execute("UPDATE versions SET status='READY' WHERE id=%s", (version,))
                current = connection.execute("SELECT active_version FROM documents WHERE id=%s", (doc,)).fetchone()
                first_ready = not connection.execute(
                    "SELECT 1 FROM versions WHERE document_id=%s AND status='READY' AND id<>%s", (doc, version)).fetchone()
                # Same rule as the classroom path ("activate a new document"), also when an earlier
                # failed attempt already created the document row.
                if activate and current["active_version"] is None and first_ready:
                    connection.execute("UPDATE documents SET active_version=%s WHERE id=%s", (version, doc))
                detail = {"status": "SUCCESS", "version": version, "trace_id": trace_id,
                          "embedding_calls": counter["calls"], "pages": total, "chunks": stored,
                          "resumed_from_page": resumed_from, "bytes": size_bytes, "limit_profile": limit["name"],
                          "chunking": strategy, "elapsed_ms": round((time.perf_counter() - started) * 1000)}
                connection.execute(
                    "INSERT INTO pipeline_runs(document_id,action,status,detail) VALUES(%s,'ingest','SUCCESS',%s)",
                    (doc, Jsonb(detail)))
            return detail
        except Exception as exc:
            try:
                with db() as connection:
                    connection.execute(
                        "UPDATE versions SET status='FAILED', detail=detail || %s"
                        " WHERE document_id=%s AND sha256=%s AND processing_version=%s AND status<>'READY'",
                        (Jsonb({"last_error": type(exc).__name__}), doc, digest, processing))
            except Exception:
                pass
            raise
        finally:
            guard.execute("SELECT pg_advisory_unlock(hashtext(%s))", (doc,))


def activate_version(doc, version):
    with db() as connection:
        lock_document(connection, doc)
        current = connection.execute("SELECT active_version FROM documents WHERE id=%s", (doc,)).fetchone()
        if current is None:
            raise Missing("Document not found.")
        candidate = connection.execute(
            "SELECT document_id,processing_version,status FROM versions WHERE id=%s", (version,)).fetchone()
        if candidate is None:
            raise Missing("Version not found.")
        if candidate["document_id"] != doc or candidate["processing_version"] != processing_version():
            raise Conflict("Version belongs to another document or processing profile.")
        if candidate["status"] != "READY":
            raise Conflict("Only fully processed (READY) versions can be activated.")
        if current["active_version"] == version:
            return "NO_CHANGE"
        connection.execute("UPDATE documents SET active_version=%s WHERE id=%s", (version, doc))
        connection.execute(
            "INSERT INTO pipeline_runs(document_id,action,status,detail) VALUES(%s,'activate','SUCCESS',%s)",
            (doc, Jsonb({"version": version, "previous_version": current["active_version"]})),
        )
        return "ACTIVE"


def deactivate(doc):
    with db() as connection:
        lock_document(connection, doc)
        current = connection.execute("SELECT active_version FROM documents WHERE id=%s", (doc,)).fetchone()
        if current is None:
            raise Missing("Document not found.")
        if current["active_version"] is None:
            return "NO_CHANGE"
        connection.execute("UPDATE documents SET active_version=NULL WHERE id=%s", (doc,))
        connection.execute(
            "INSERT INTO pipeline_runs(document_id,action,status,detail) VALUES(%s,'deactivate','SUCCESS',%s)",
            (doc, Jsonb({"previous_version": current["active_version"]})),
        )
        return "INACTIVE"


def list_orphans():
    """Report unreferenced archives without changing files."""
    with db() as connection:
        referenced = {Path(row["file_path"]).resolve() for row in connection.execute("SELECT file_path FROM versions")}
    return sorted(str(path) for path in (data_root() / "raw").glob("*.pdf") if path.resolve() not in referenced)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("ingest")
    for arg in ("doc", "category", "title", "url", "path", "sha"):
        add.add_argument("--" + arg, required=True)
    add.add_argument("--stage-only", action="store_true")
    activate = sub.add_parser("activate")
    activate.add_argument("--doc", required=True)
    activate.add_argument("--version", required=True, type=int)
    disable = sub.add_parser("deactivate")
    disable.add_argument("--doc", required=True)
    sub.add_parser("orphans")
    args = parser.parse_args()
    if args.cmd == "ingest":
        result = ingest(args.doc, args.category, args.title, args.url, args.path, args.sha, not args.stage_only)
    elif args.cmd == "activate":
        result = {"status": activate_version(args.doc, args.version)}
    elif args.cmd == "deactivate":
        result = {"status": deactivate(args.doc)}
    else:
        result = {"orphan_archives": list_orphans()}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
