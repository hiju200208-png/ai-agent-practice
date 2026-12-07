"""Local bulk PDF processing (Gate C / C-1) on the common engine (scripts/pdf_engine.py).

  python scripts/batch_ingest.py PDF_OR_DIR [...] --manifest out/manifest.json                  # dry-run
  python scripts/batch_ingest.py PDF_OR_DIR [...] --manifest out/m.json --mode mock --mock-store out/store.json

  python scripts/batch_ingest.py PDF_OR_DIR [...] --manifest out/live.json --mode live --approved --run-id gatec-x \
         --max-embedding-requests 15 --max-cost-usd 0.01 --env-file .env                                  # real load

Modes: dry-run (parse + quality gates + chunking; no embedding, no storage), mock (Mock embedding + Mock repository,
network-free) and live (Gate C / C-2: OpenAI embeddings + Supabase poc_documents/poc_chunks through
scripts/saas_adapters.py). live needs --approved, --run-id (stored on every record: the cleanup scope),
--max-embedding-requests (hard cap, checked before each request is sent) and --max-cost-usd (estimated stop line,
checked before each document); it reads OPENAI_API_KEY / SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY from the
environment or read-only from --env-file, never prints them, sends every request once (no retries) and records the
HTTP requests actually sent by type. A new version is activated only after all its chunks are stored
(poc_activate_document); a file whose chunks already exist as Gate B legacy rows is refused (LEGACY_PROTECTED).

Manifest (JSON, written atomically after every document, never into an input file):
  - one entry per distinct file SHA-256: files, logical document_key, status, stage, gate results, reasons,
    retryable, chunk count, request counts, timestamps (no document text);
  - status PENDING -> RUNNING -> DONE | DRY_RUN_OK | QUALITY_BLOCKED | LOCAL_REQUIRED | INVALID | FAILED, or
    DUPLICATE_IN_BATCH / DUPLICATE_CONTENT (same bytes already registered) / SKIPPED_* on resume.
Resume: re-running with the same manifest skips documents already DONE/DRY_RUN_OK (never re-processed) and
blocked/invalid ones; a RUNNING entry (the process stopped mid-document) is processed again and marked
`resumed_after_interrupt`; FAILED entries are processed again only with --retry-failed. The manifest records the
configuration; a different configuration is refused (use a new manifest).
Identity: the file SHA-256 identifies the CONTENT (same bytes under two names = duplicate); document_key
identifies the DOCUMENT (from the file name without its version marker, or --document-key for a single file).
New bytes for an existing document_key become a new VERSION; the previous version is SUPERSEDED in mock mode.
Limits: --max-files (default 200) and --max-embedding-requests (stops before a document would exceed it).
Exit codes: 0 every document DONE/DRY_RUN_OK/duplicate/skipped, 1 any document blocked/local-required/invalid/
failed or the request cap stopped the run, 2 usage or unsafe output path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):  # `python scripts/batch_ingest.py` works like ingest.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.adapters import DuplicateContent, MockEmbedder, MockRepository  # noqa: E402
from scripts.doc_service import process_document  # noqa: E402
from scripts.pdf_engine import (BATCH, CHUNK_SIZE, CHUNK_STEP, DONE, DRY_RUN_OK, EMBEDDING_DIM, FAILED,  # noqa: E402
                                INVALID, MAX_PDF_BYTES, READY, document_key_from_filename, embedding_requests_needed,
                                normalize_document_key, prepare)
from scripts.pdf_parsers import STRATEGIES  # noqa: E402
from scripts.safe_output import UnsafeOutputPath, atomic_write_text, check_output_path  # noqa: E402

MANIFEST_VERSION = 1
OK_STATES = (DONE, DRY_RUN_OK, "DUPLICATE_IN_BATCH", "DUPLICATE_CONTENT", "SKIPPED_ALREADY_DONE")
NEVER_REDO = (DONE, DRY_RUN_OK)
BLOCKED_STATES = ("QUALITY_BLOCKED", "LOCAL_REQUIRED", INVALID)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def collect(inputs: list[Path], recursive: bool) -> list[Path]:
    found: dict[str, Path] = {}
    for item in inputs:
        if item.is_dir():
            pattern = "**/*" if recursive else "*"
            for p in item.glob(pattern):
                if p.is_file() and p.suffix.lower() == ".pdf":
                    found.setdefault(str(p.resolve()).lower(), p)
        elif item.is_file():
            found.setdefault(str(item.resolve()).lower(), item)
        else:
            raise FileNotFoundError(f"input not found: {item}")
    return sorted(found.values(), key=lambda p: str(p).lower())


def file_sha(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_PDF_BYTES:
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def config_of(a) -> dict:
    cfg = {"mode": a.mode, "parser": a.parser, "expected_lang": a.expected_lang, "allow_warn": a.allow_warn,
           "chunk_size": CHUNK_SIZE, "chunk_step": CHUNK_STEP, "embedding_batch": BATCH,
           "embedding_dim": EMBEDDING_DIM if a.mode in ("mock", "live") else None}
    if a.mode == "live":
        cfg["run_id"] = a.run_id
    return cfg


def live_settings(env_file: Path | None) -> dict:
    """Credentials from the environment, or read-only from an env file (values never printed)."""
    import os
    values = {}
    if env_file:
        from dotenv import dotenv_values
        values = dotenv_values(env_file)
    out = {k: os.environ.get(k) or values.get(k) for k in ("OPENAI_API_KEY", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")}
    missing = [k for k, v in out.items() if not v]
    if missing:
        raise ValueError("missing settings for --mode live: " + ", ".join(missing))
    return out


def live_adapters(a):
    from scripts.saas_adapters import OpCounter, OpenAIEmbedder, RequestBudget, SupabaseRepository
    s = live_settings(a.env_file)
    counter = OpCounter()
    budget = RequestBudget({"embedding": a.max_embedding_requests})
    repo = SupabaseRepository(s["SUPABASE_URL"], s["SUPABASE_SERVICE_ROLE_KEY"], run_id=a.run_id, counter=counter,
                              deadline_s=600)
    embedder = OpenAIEmbedder(s["OPENAI_API_KEY"], counter=counter, budget=budget)
    return repo, embedder, counter


def estimated_cost(rows: list[dict]) -> float:
    from scripts.saas_adapters import EMBEDDING_PRICE_PER_1M, estimate_tokens
    return estimate_tokens([r["content"] for r in rows]) * EMBEDDING_PRICE_PER_1M / 1_000_000


class Manifest:
    def __init__(self, path: Path, config: dict, protected: list[Path]):
        self.path, self.protected = path, protected
        digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("manifest_version") != MANIFEST_VERSION or data.get("config_sha256") != digest:
                raise ValueError("the manifest belongs to a different configuration; use a new --manifest path")
            self.data = data
        else:
            self.data = {"manifest_version": MANIFEST_VERSION, "tool": "batch_ingest", "config": config,
                         "config_sha256": digest, "created_utc": now(), "runs": [], "documents": {}}

    @property
    def docs(self) -> dict:
        return self.data["documents"]

    def save(self) -> None:
        self.data["updated_utc"] = now()
        counts: dict[str, int] = {}
        for d in self.docs.values():
            counts[d["status"]] = counts.get(d["status"], 0) + 1
        self.data["summary"] = dict(sorted(counts.items()))
        atomic_write_text(self.path, json.dumps(self.data, ensure_ascii=False, indent=1), protected=self.protected)


def run(a) -> int:
    files = collect(a.inputs, a.recursive)
    if not files:
        print("no PDF files found", file=sys.stderr)
        return 2
    if len(files) > a.max_files:
        print(f"{len(files)} files > --max-files {a.max_files}; nothing processed", file=sys.stderr)
        return 2
    if a.document_key and len(files) != 1:
        print("--document-key applies to exactly one input file", file=sys.stderr)
        return 2
    protected = list(files)
    m = Manifest(a.manifest, config_of(a), protected)
    repo = embedder = counter = None
    if a.mode == "mock":
        repo, embedder = MockRepository(a.mock_store, protected=protected + [a.manifest]), MockEmbedder(EMBEDDING_DIM)
    elif a.mode == "live":
        repo, embedder, counter = live_adapters(a)
    run_rec = {"started_utc": now(), "files": len(files), "processed": 0, "embedding_requests": 0, "stopped": None,
               "estimated_cost_usd": 0.0}
    m.data["runs"].append(run_rec)
    seen: dict[str, str] = {}
    prep_kwargs = {"strategy": a.parser, "expected": a.expected_lang, "allow_warn": a.allow_warn}
    exit_code = 0
    for path in files:
        sha = file_sha(path)
        if sha is None:  # unreadable or over the hard size limit: keyed by name, never processed
            key = f"invalid:{path.name}"
            m.docs[key] = {"sha256": None, "files": [str(path)], "document_key": None, "status": INVALID,
                           "reason": "UNREADABLE_OR_TOO_LARGE", "retryable": False, "updated_utc": now()}
            m.save()
            exit_code = 1
            continue
        entry = m.docs.get(sha)
        if sha in seen:  # same bytes twice in this batch
            entry["files"] = sorted(set(entry["files"]) | {str(path)})
            dups = entry.setdefault("duplicates_in_batch", [])
            if str(path) not in dups:  # a resumed run must not list the same copy again
                dups.append(str(path))
            m.save()
            continue
        seen[sha] = str(path)
        doc_key = normalize_document_key(a.document_key) if a.document_key else document_key_from_filename(path.name)
        if entry and entry["status"] in NEVER_REDO:
            entry["files"] = sorted(set(entry["files"]) | {str(path)})
            entry["last_skip_utc"], entry["skip_reason"] = now(), "SKIPPED_ALREADY_DONE"
            m.save()
            continue
        if entry and entry["status"] in BLOCKED_STATES and not a.retry_failed:
            entry["last_skip_utc"], entry["skip_reason"] = now(), "SKIPPED_PREVIOUSLY_BLOCKED"
            exit_code = 1
            m.save()
            continue
        if entry and entry["status"] == FAILED and not a.retry_failed:
            entry["last_skip_utc"], entry["skip_reason"] = now(), "SKIPPED_FAILED_USE_RETRY_FAILED"
            exit_code = 1
            m.save()
            continue
        interrupted = bool(entry and entry["status"] == "RUNNING")
        entry = {"sha256": sha, "files": [str(path)], "document_key": doc_key, "status": "RUNNING",
                 "started_utc": now(), "resumed_after_interrupt": interrupted,
                 "attempt": (entry or {}).get("attempt", 0) + 1}
        m.docs[sha] = entry
        m.save()  # RUNNING is on disk before any work: a crash here is visible to the next run
        if a.mode == "dry-run":
            prep = prepare(path, **prep_kwargs)
            status = DRY_RUN_OK if prep.outcome == READY else prep.outcome
            entry.update(status=status, reason=prep.reason, retryable=prep.retryable, stage=prep.stage,
                         gate=prep.summary(), chunks=len(prep.rows) if prep.outcome == READY else 0,
                         message=prep.message if prep.outcome != READY else
                         f"DRY-RUN: gate {prep.status}; {len(prep.rows)} chunks would be embedded (no API/DB call made)")
        else:
            # Request cap: decided before the document, from its chunk count (dry pass, no external call).
            need, cost = 0, 0.0
            if a.max_embedding_requests is not None or a.mode == "live":
                probe = prepare(path, **prep_kwargs)
                if probe.outcome == READY:
                    need, cost = embedding_requests_needed(len(probe.rows)), estimated_cost(probe.rows)
            if a.max_embedding_requests is not None and run_rec["embedding_requests"] + need > a.max_embedding_requests:
                entry.update(status="PENDING", reason="STOPPED_REQUEST_CAP", stage="cap_check")
                run_rec["stopped"] = "STOPPED_REQUEST_CAP"
                m.save()
                exit_code = 1
                break
            if a.mode == "live" and run_rec["estimated_cost_usd"] + cost > a.max_cost_usd:
                entry.update(status="PENDING", reason="STOPPED_COST_LINE", stage="cap_check")
                run_rec["stopped"] = "STOPPED_COST_LINE"
                m.save()
                exit_code = 1
                break
            try:
                res = process_document(path, sha256=sha, repo=repo, embedder=embedder, document_key=doc_key,
                                       filename=path.name, origin="local-batch", dim=EMBEDDING_DIM,
                                       material=getattr(a, "material", None),
                                       notice=getattr(a, "notice", None), **prep_kwargs)
            except DuplicateContent as dup:
                ex = dup.existing or {}
                entry.update(status="DUPLICATE_CONTENT", reason=ex.get("reason") if ex.get("state") == "LEGACY"
                             else "SAME_SHA_ALREADY_REGISTERED", existing_document_id=ex.get("doc_id"),
                             existing_state=ex.get("state"))
            except Exception as exc:  # noqa: BLE001 - repository unreachable/refused: stop, state must be checked
                from scripts.pdf_engine import classify_error
                entry.update(status=FAILED, reason="REPOSITORY_UNAVAILABLE", retryable=False, error=classify_error(exc),
                             message="registration failed before processing; check the repository, then rerun")
                run_rec["stopped"] = "STOPPED_REPOSITORY_ERROR"
                entry["finished_utc"] = now()
                m.save()
                exit_code = 1
                break
            else:
                run_rec["embedding_requests"] += res["embedding_calls"]
                if res["embedding_calls"]:
                    run_rec["estimated_cost_usd"] = round(run_rec["estimated_cost_usd"] + cost, 8)
                entry.update(status=res["status"], reason=res["reason"], retryable=res["retryable"],
                             stage=res["prepared"]["stage"], gate=res["prepared"], chunks=res["chunks"],
                             document_id=res["document_id"], version=res["version"],
                             registration=res["registration"], superseded=res["superseded"],
                             embedding_requests=res["embedding_calls"], store_writes=res["store_writes"],
                             error=res["error"], message=res["message"])
        entry["finished_utc"] = now()
        run_rec["processed"] += 1
        if entry["status"] not in OK_STATES:
            exit_code = 1
        m.save()
    run_rec["finished_utc"] = now()
    if a.mode == "mock":
        m.data["mock_repository_consistency"] = repo.consistency()
    elif a.mode == "live":
        try:
            m.data["live_consistency"] = repo.consistency()
        except Exception as exc:  # noqa: BLE001
            m.data["live_consistency"] = {"ok": False, "error": type(exc).__name__}
        run_rec["http_requests"] = counter.snapshot()
    m.save()
    print(json.dumps({"manifest": str(a.manifest), "summary": m.data["summary"], "run": run_rec,
                      "consistency": m.data.get("mock_repository_consistency") or m.data.get("live_consistency")}, ensure_ascii=False, indent=1))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("inputs", type=Path, nargs="+", help="PDF files and/or directories (*.pdf)")
    p.add_argument("--manifest", type=Path, required=True, help="processing manifest (created or resumed)")
    p.add_argument("--mode", choices=("dry-run", "mock", "live"), default="dry-run",
                   help="dry-run (default), mock (Mock embedding + repository) or live (OpenAI + Supabase)")
    p.add_argument("--approved", action="store_true", help="live: confirms the PDFs are approved for external transfer")
    p.add_argument("--run-id", help="live: run identifier stored on every record (letters, digits, - _)")
    p.add_argument("--max-cost-usd", type=float, default=0.01, help="live: estimated embedding cost stop line")
    p.add_argument("--env-file", type=Path, help="live: read credentials from this file (read-only)")
    p.add_argument("--mock-store", type=Path, help="Mock repository JSON file (required with --mode mock)")
    p.add_argument("--recursive", action="store_true", help="search directories recursively")
    p.add_argument("--parser", choices=STRATEGIES, default="auto")
    p.add_argument("--expected-lang", choices=("ko", "en", "auto"), default="ko")
    p.add_argument("--allow-warn", action="store_true", help="accept WARN gate results")
    p.add_argument("--document-key", help="logical document id (only with exactly one input file)")
    p.add_argument("--material", choices=("synthetic", "real"),
                   help="document metadata for every input: synthetic training material or an approved real document")
    p.add_argument("--notice", help="usage notice printed in the documents (stored as metadata, shown to users, never cited)")
    p.add_argument("--retry-failed", action="store_true", help="process FAILED / blocked entries again")
    p.add_argument("--max-files", type=int, default=200)
    p.add_argument("--max-embedding-requests", type=int, help="stop before exceeding this many requests (live: required)")
    return p


def main(argv=None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    if a.mode == "mock" and not a.mock_store:
        parser.error("--mode mock requires --mock-store")
    if a.mode == "live":
        import re
        if not a.approved:
            parser.error("--mode live requires --approved (PDFs approved for external transfer)")
        if not a.run_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", a.run_id):
            parser.error("--mode live requires --run-id (1-64 letters, digits, - or _)")
        if a.max_embedding_requests is None or a.max_embedding_requests < 1:
            parser.error("--mode live requires --max-embedding-requests N (N >= 1)")
        if not 0 < a.max_cost_usd <= 1:
            parser.error("--max-cost-usd must be in (0, 1]")
    if a.notice is not None and not 1 <= len(a.notice.strip()) <= 500:
        parser.error("--notice must be 1-500 characters")
    try:
        inputs = collect(a.inputs, a.recursive)
        check_output_path(a.manifest, inputs)
        if a.mock_store:
            check_output_path(a.mock_store, inputs + [a.manifest])
    except (FileNotFoundError, UnsafeOutputPath) as exc:
        parser.error(str(exc))
    try:
        return run(a)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
