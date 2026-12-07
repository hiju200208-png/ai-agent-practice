"""Mock adapters for Gate C / C-1: embedding, document repository and object storage, with no network.

These stand in for OpenAI embeddings, a Supabase document/version schema and Supabase Storage until C-2/C-3
are approved. They model the behaviour the real adapters must keep, so batch and online code is written once:

  MockEmbedder    deterministic unit vectors (same text -> same vector), request counting, failure injection
  MockRepository  documents keyed by logical document_key with numbered versions; the file SHA-256 is unique
                  (a second registration of the same bytes is a DUPLICATE, whatever its file name); one ACTIVE
                  version per document (activating v2 marks v1 SUPERSEDED: search must use ACTIVE rows only);
                  registration is atomic under a lock (concurrent duplicates: exactly one wins); optional JSON
                  persistence (atomic replace) so a local mock run can be resumed; failure injection
  MockStorage     content-addressed files under a local directory (key = sha256.pdf), never overwritten

A Mock result is never evidence of Supabase, Storage or Vercel behaviour (those are NOT_VERIFIED until C-2/C-3).
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import os
import struct
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from scripts.safe_output import atomic_write_text

ACTIVE, SUPERSEDED = "ACTIVE", "SUPERSEDED"
RECEIVED, PROCESSING = "RECEIVED", "PROCESSING"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AdapterError(RuntimeError):
    pass


class MockEmbedder:
    """Deterministic, network-free embeddings: unit vectors from SHA-256 of the text."""

    def __init__(self, dim: int = 1536, fail_after: int | None = None, bad_vectors: bool = False):
        self.dim, self.fail_after, self.bad_vectors = dim, fail_after, bad_vectors
        self.requests = 0  # one call = one (mock) embedding request

    def _vector(self, text: str) -> list[float]:
        out, counter = [], 0
        while len(out) < self.dim:
            block = hashlib.sha256(f"{counter}:{text}".encode("utf-8")).digest()
            out += [x / 2**31 - 1.0 for x in struct.unpack(">8I", block)]
            counter += 1
        v = out[:self.dim]
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.requests += 1
        if self.fail_after is not None and self.requests > self.fail_after:
            raise TimeoutError("mock embedding timeout")
        vectors = [self._vector(t) for t in texts]
        if self.bad_vectors and vectors:
            vectors[0][0] = float("nan")
        return vectors


class DuplicateContent(AdapterError):
    def __init__(self, existing: dict):
        super().__init__("same file content (sha256) already registered")
        self.existing = existing


class MockRepository:
    """In-memory document/version/chunk store (optionally persisted to one JSON file)."""

    def __init__(self, path: Path | None = None, *, protected: list[Path] = (), fail_store_after: int | None = None):
        self._lock = threading.RLock()
        self.path, self.protected = (Path(path) if path else None), list(protected)
        self.fail_store_after = fail_store_after
        self.store_requests = 0
        self.documents: dict[str, dict] = {}   # doc_id -> record
        self.chunks: dict[str, dict] = {}      # chunk id -> {doc_id, page, embedding_dim, content_sha256}
        if self.path and self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("kind") != "mock_repository":
                raise AdapterError(f"{self.path.name} is not a mock repository file")
            self.documents, self.chunks = data["documents"], data["chunks"]

    # --- persistence ---
    def _save(self) -> None:
        if self.path:
            atomic_write_text(self.path, json.dumps({"kind": "mock_repository", "documents": self.documents,
                                                     "chunks": self.chunks}, ensure_ascii=False, indent=1),
                              protected=self.protected)

    # --- queries ---
    def get(self, doc_id: str) -> dict | None:
        with self._lock:
            d = self.documents.get(doc_id)
            return copy.deepcopy(d) if d else None

    def find_sha(self, sha256: str) -> dict | None:
        with self._lock:
            for d in self.documents.values():
                if d["sha256"] == sha256:
                    return copy.deepcopy(d)
            return None

    def versions(self, document_key: str) -> list[dict]:
        with self._lock:
            return sorted((copy.deepcopy(d) for d in self.documents.values() if d["document_key"] == document_key),
                          key=lambda d: d["version"])

    def active(self, document_key: str) -> dict | None:
        return next((d for d in self.versions(document_key) if d["state"] == ACTIVE), None)

    def searchable_chunk_ids(self) -> list[str]:
        """What retrieval may see: chunks of ACTIVE versions only."""
        with self._lock:
            live = {i for i, d in self.documents.items() if d["state"] == ACTIVE}
            return sorted(c for c, v in self.chunks.items() if v["doc_id"] in live)

    # --- commands ---
    def register(self, *, sha256: str, document_key: str, filename: str, size: int, origin: str) -> tuple[dict, str]:
        """Atomically create a version record. Raises DuplicateContent when the bytes are already registered,
        unless that earlier registration FAILED with a retryable error (then the same record is reused)."""
        with self._lock:
            existing = next((d for d in self.documents.values() if d["sha256"] == sha256), None)
            if existing:
                if existing["state"] == "FAILED" and existing.get("retryable"):
                    existing.update(state=PROCESSING, retries=existing.get("retries", 0) + 1, updated_utc=utc_now())
                    self._save()
                    return copy.deepcopy(existing), "RETRY"
                raise DuplicateContent(copy.deepcopy(existing))
            prior = [d for d in self.documents.values() if d["document_key"] == document_key]
            version = max((d["version"] for d in prior), default=0) + 1
            doc_id = f"{document_key}@v{version}"
            rec = {"doc_id": doc_id, "document_key": document_key, "version": version, "sha256": sha256,
                   "filename": filename, "size": size, "origin": origin, "state": PROCESSING, "outcome": None,
                   "reason": None, "retryable": False, "chunks": 0, "created_utc": utc_now(), "updated_utc": utc_now()}
            self.documents[doc_id] = rec
            self._save()
            return copy.deepcopy(rec), ("NEW_VERSION" if prior else "NEW_DOCUMENT")

    def update(self, doc_id: str, **fields) -> dict:
        with self._lock:
            rec = self.documents[doc_id]
            rec.update(fields, updated_utc=utc_now())
            self._save()
            return copy.deepcopy(rec)

    def upsert_chunks(self, doc_id: str, rows: list[dict]) -> None:
        with self._lock:
            self.store_requests += 1
            if self.fail_store_after is not None and self.store_requests > self.fail_store_after:
                raise ConnectionError("mock repository write failed")
            for r in rows:
                self.chunks[r["id"]] = {"doc_id": doc_id, "page": r["page"], "embedding_dim": len(r["embedding"]),
                                        "content_sha256": hashlib.sha256(r["content"].encode("utf-8")).hexdigest()}
            self._save()

    def activate(self, doc_id: str, *, expected_chunks: int | None = None, parser: str | None = None,
                 parser_version: str | None = None) -> list[str]:
        """Make this version the only ACTIVE one of its document; returns the versions it superseded.
        Like poc_activate_document: refuses unless the version is PROCESSING and (when given) exactly
        expected_chunks chunks are stored for it."""
        with self._lock:
            rec = self.documents[doc_id]
            if rec["state"] != PROCESSING:
                raise AdapterError(f"{doc_id} is {rec['state']}, not PROCESSING")
            stored = sum(c["doc_id"] == doc_id for c in self.chunks.values())
            if expected_chunks is not None and (expected_chunks < 1 or stored != expected_chunks):
                raise AdapterError(f"stored chunks {stored} != expected {expected_chunks}")
            rec.update(chunks=stored, outcome="DONE", reason="", retryable=False, parser=parser or rec.get("parser"),
                       parser_version=parser_version or rec.get("parser_version"),
                       message=f"stored {stored} chunks")
            superseded = []
            for d in self.documents.values():
                if d["document_key"] == rec["document_key"] and d["doc_id"] != doc_id and d["state"] == ACTIVE:
                    d.update(state=SUPERSEDED, updated_utc=utc_now())
                    superseded.append(d["doc_id"])
            rec.update(state=ACTIVE, updated_utc=utc_now())
            self._save()
            return superseded

    def consistency(self) -> dict:
        """C-10 checks (mock): one ACTIVE version per document, chunk counts match, no orphan chunks,
        unique SHA, chunk ids carry their document's SHA, one embedding dimension."""
        with self._lock:
            problems = []
            by_key: dict[str, list] = {}
            for d in self.documents.values():
                by_key.setdefault(d["document_key"], []).append(d)
            for key, docs in by_key.items():
                if sum(d["state"] == ACTIVE for d in docs) > 1:
                    problems.append(f"{key}: more than one ACTIVE version")
            shas = [d["sha256"] for d in self.documents.values()]
            if len(shas) != len(set(shas)):
                problems.append("duplicate sha256")
            per_doc: dict[str, int] = {}
            for cid, c in self.chunks.items():
                d = self.documents.get(c["doc_id"])
                if d is None:
                    problems.append(f"orphan chunk {cid}")
                    continue
                per_doc[c["doc_id"]] = per_doc.get(c["doc_id"], 0) + 1
                if not cid.startswith(d["sha256"] + ":"):
                    problems.append(f"chunk {cid} does not carry its document sha256")
            for i, d in self.documents.items():
                if d["state"] == ACTIVE and per_doc.get(i, 0) != d["chunks"]:
                    problems.append(f"{i}: {per_doc.get(i, 0)} stored chunks != {d['chunks']}")
            dims = {c["embedding_dim"] for c in self.chunks.values()}
            if len(dims) > 1:
                problems.append(f"mixed embedding dimensions {sorted(dims)}")
            return {"ok": not problems, "problems": problems, "documents": len(self.documents),
                    "active": sum(d["state"] == ACTIVE for d in self.documents.values()), "chunks": len(self.chunks),
                    "searchable_chunks": len(self.searchable_chunk_ids())}


class MockStorage:
    """Content-addressed local files standing in for Supabase Storage (no upload anywhere)."""

    def __init__(self, root: Path, fail: bool = False):
        self.root, self.fail = Path(root), fail
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def put(self, data: bytes, sha256: str) -> str:
        """Idempotent and safe under concurrent uploads of the same bytes (one writer, unique temp file)."""
        if self.fail:
            raise ConnectionError("mock storage unavailable")
        if hashlib.sha256(data).hexdigest() != sha256:
            raise AdapterError("content does not match its sha256")
        key = f"{sha256}.pdf"
        target = self.root / key
        with self._lock:
            if not target.exists():  # same key = same bytes: never overwritten
                fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f".{key}.", suffix=".tmp")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                    os.replace(tmp, target)
                except BaseException:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(tmp)
                    raise
        return key

    def path(self, key: str) -> Path:
        if not key.endswith(".pdf") or "/" in key or "\\" in key or ".." in key:
            raise AdapterError("invalid storage key")
        return self.root / key
