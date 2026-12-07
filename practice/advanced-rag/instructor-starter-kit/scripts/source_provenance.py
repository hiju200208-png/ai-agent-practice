"""Offline PDF source identity and page provenance helpers.

No network calls, secrets, uploads, or changes to the existing ingest pipeline.
A source manifest is metadata only: never treat it as proof of a successful upload.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import quote

_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_DOC_RE = re.compile(r"^[A-Za-z0-9_-]{1,120}$")


def source_manifest(pdf: Path, *, document_id: str, bucket: str = "source-pdfs") -> dict:
    """Return a deterministic manifest; upload_status is intentionally NOT_UPLOADED."""
    pdf = Path(pdf)
    if not pdf.is_file() or not pdf.name.lower().endswith(".pdf"):
        raise ValueError("existing PDF path required")
    if not _DOC_RE.fullmatch(document_id):
        raise ValueError("invalid document_id")
    if not _BUCKET_RE.fullmatch(bucket):
        raise ValueError("invalid storage bucket")
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    path = f"documents/{document_id}/{digest}/{quote(pdf.name, safe='')}"
    return {
        "document_id": document_id,
        "original_filename": pdf.name,
        "sha256": digest,
        "storage_bucket": bucket,
        "storage_path": path,
        "size_bytes": pdf.stat().st_size,
        "upload_status": "NOT_UPLOADED",
    }


def chunk_provenance(chunk: dict, *, document_id: str) -> dict:
    """Copy an existing page-numbered chunk without changing its original fields."""
    if not _DOC_RE.fullmatch(document_id):
        raise ValueError("invalid document_id")
    page = chunk.get("page")
    if type(page) is not int or page < 1:
        raise ValueError("chunk requires a 1-based page number")
    if not isinstance(chunk.get("id"), str) or not chunk["id"]:
        raise ValueError("chunk requires id")
    return {**chunk, "document_id": document_id, "page_start": page, "page_end": page}


def validate_source_reference(manifest: dict, chunk: dict) -> bool:
    """Check local reference consistency; not a remote Storage existence check."""
    return (
        isinstance(manifest, dict)
        and isinstance(chunk, dict)
        and bool(_SHA_RE.fullmatch(str(manifest.get("sha256", ""))))
        and chunk.get("document_id") == manifest.get("document_id")
        and type(chunk.get("page_start")) is int
        and type(chunk.get("page_end")) is int
        and 1 <= chunk["page_start"] <= chunk["page_end"]
    )
