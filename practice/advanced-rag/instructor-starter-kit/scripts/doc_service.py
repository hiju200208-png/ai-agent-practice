"""Register -> process -> store -> activate, shared by local batch and the online endpoint (Mock or real adapters).

The processing itself is scripts/pdf_engine.py (one engine); this module only adds the document/version
bookkeeping around it, through a repository and an embedder adapter (scripts/adapters.py Mock, or
scripts/saas_adapters.py Supabase/OpenAI).

Record states: PROCESSING -> ACTIVE (stored and searchable) | QUALITY_BLOCKED | LOCAL_REQUIRED | INVALID | FAILED.
A new version becomes ACTIVE only after ALL of its chunks are stored and the repository has re-checked the stored
count (activate(expected_chunks=...)); only then is the previous ACTIVE version SUPERSEDED, in the same repository
transaction. Until activation the new chunks are invisible to retrieval, so a failure at any step never exposes a
partial version and never hides the previous one.
FAILED after an embedding error is retryable (nothing was stored for that batch); FAILED after a store or activation
error is NOT retryable: the repository state must be checked first.

Deadline (online, IMP-41): `deadline` is an absolute clock() value. Parsing is checked against the policy budget by
the engine; before embedding, a version that cannot be finished in the remaining time becomes LOCAL_REQUIRED
(TIME_BUDGET_EXCEEDED) with nothing embedded; the embedder's own request timeout is capped by the same deadline.
The repository record carries deadline_at, so a process killed by the platform leaves a PROCESSING record that is
reported as interrupted after its deadline and may be taken over by a new registration of the same bytes.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from scripts.pdf_engine import (BATCH, DONE, FAILED, LOCAL_REQUIRED, READY, StoreProgress, classify_error,
                                embed_and_store, prepare)

TERMINAL_OK = (DONE,)
MATERIALS = ("synthetic", "real")


def check_material(material: str | None, notice: str | None) -> None:
    if material is not None and material not in MATERIALS:
        raise ValueError("material must be synthetic or real")
    if notice is not None and not (1 <= len(notice.strip()) <= 500):
        raise ValueError("notice must be 1-500 characters")
SECONDS_PER_EMBED_BATCH = 10.0   # conservative planning value for one embedding request + one store request


def process_document(path: Path, *, sha256: str, repo, embedder, document_key: str, filename: str, origin: str,
                     dim: int | None, deadline: float | None = None, clock=time.monotonic, material: str | None = None,
                     notice: str | None = None, **prepare_kwargs) -> dict:
    """Raises adapters.DuplicateContent when the same bytes are already registered (nothing processed).
    material/notice (IMP-48): optional document metadata ('synthetic' | 'real', and the usage notice printed in the
    document). They are stored on the version record; the PDF and its chunks are not changed."""
    check_material(material, notice)
    rec, registration = repo.register(sha256=sha256, document_key=document_key, filename=filename,
                                      size=Path(path).stat().st_size, origin=origin)
    doc_id = rec["doc_id"]
    if material or notice:
        repo.update(doc_id, material=material, notice=notice)
    prep = prepare(path, source=filename, **prepare_kwargs)
    out = {"document_id": doc_id, "document_key": document_key, "version": rec["version"],
           "registration": registration, "sha256": sha256, "superseded": [], "embedding_calls": 0, "store_writes": 0,
           "error": None, "prepared": prep.summary()}

    def fail(state, reason, retryable, message):
        repo.update(doc_id, state=state, outcome=state, reason=reason, retryable=retryable, chunks=0, message=message,
                    parser=prep.parser, parser_version=prep.parser_version)
        return {**out, "status": state, "reason": reason, "retryable": retryable, "chunks": 0, "message": message}

    if prep.sha256 and prep.sha256 != sha256:  # the bytes changed between hashing and processing
        prep.outcome, prep.reason, prep.message = FAILED, "CONTENT_CHANGED", "file changed while being processed"
    if prep.outcome != READY:
        return fail(prep.outcome, prep.reason, prep.retryable, prep.message)
    if deadline is not None:
        needed = math.ceil(len(prep.rows) / BATCH) * SECONDS_PER_EMBED_BATCH
        if deadline - clock() < needed:
            return fail(LOCAL_REQUIRED, "TIME_BUDGET_EXCEEDED", False,
                        f"not enough time left to embed {len(prep.rows)} chunks online: process this PDF locally")
    progress = StoreProgress()
    code = embed_and_store(prep.rows, embedder.embed_documents, lambda batch: repo.upsert_chunks(doc_id, batch),
                           dim=dim, progress=progress)
    out.update(embedding_calls=progress.embedding_calls, store_writes=progress.db_writes, error=progress.error)
    if code == 3:
        return fail(FAILED, "EMBEDDING_FAILED", True, progress.message)
    if code == 4:
        return fail(FAILED, "REPOSITORY_FAILED_STATE_UNKNOWN", False, progress.message)
    if code:
        return fail(FAILED, "STORE_FAILED", False, progress.message)
    try:
        out["superseded"] = repo.activate(doc_id, expected_chunks=len(prep.rows), parser=prep.parser,
                                          parser_version=prep.parser_version)
    except Exception as exc:  # noqa: BLE001 - activation refused or state unknown; nothing new became visible
        out["error"] = classify_error(exc)
        return fail(FAILED, "ACTIVATION_FAILED", False, "activation failed; previous version unchanged")
    return {**out, "status": DONE, "reason": "", "retryable": False, "chunks": len(prep.rows),
            "message": f"stored {len(prep.rows)} chunks; version {rec['version']} is ACTIVE"}
