"""Controlled retrieval comparison of PDF parser strategies: pypdf, pypdfium2, auto (+ Quality Gate).

Every strategy gets the same PDF, questions, chunking (1000/800, overlap 200), embedding
function, Top-K and cosine similarity; only the extracted text differs.

  OFFLINE (default): embeddings are a local hashed character n-gram vector. NO API call.
                     It is a lexical proxy to exercise the harness, NOT text-embedding-3-small:
                     its scores must never be reported as model retrieval accuracy.
  LIVE             : text-embedding-3-small via OPENAI_API_KEY. Needs --mode live AND
                     --approve-live-api-cost (an explicit approval switch); never writes to a DB.
                     LIVE applies the ingestion Data Quality Gate (document + chunk) BEFORE any call
                     (B03-23D): FAIL is never sent whatever is approved, WARN only with --allow-warn.
                     Blocked strategies are reported with their reason; the questions are embedded and
                     the embedding client is created only if at least one strategy was admitted.

Questions file (JSON): [{"question": "...", "gold_pages": [3]}, ...]
Output: JSON metrics (no document text) to stdout or --out. --out is checked before parsing: it may not
be the input PDF or the questions file (any spelling or link), a directory, or in a missing directory.
Exit codes: 0 evaluated, 1 LIVE and every strategy blocked by the gate, 2 usage / unsafe or unwritable --out.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.pdf_parsers import select_parser  # noqa: E402
from scripts.pdf_quality import FAIL, Thresholds, chunk_pages, gate_decision  # noqa: E402
from scripts.safe_output import UnsafeOutputPath, atomic_write_text, check_output_path  # noqa: E402

STRATEGIES = ("pypdf", "pypdfium2", "auto")
OFFLINE_DIM = 1536


class CountingEmbedder:
    """Wraps an embed function and counts calls/texts (the 'external API calls' metric).

    With `factory` the client is created lazily on the first call, so a LIVE run whose every strategy is
    blocked by the gate never creates an embedding client at all."""

    def __init__(self, fn: Callable[[list[str]], list[list[float]]] | None = None, external: bool = False,
                 factory: Callable[[], Callable[[list[str]], list[list[float]]]] | None = None):
        if fn is None and factory is None:
            raise ValueError("fn or factory is required")
        self.fn, self.factory, self.external = fn, factory, external
        self.calls = self.texts = self.clients_created = 0

    def __call__(self, texts: list[str]) -> list[list[float]]:
        if self.fn is None:
            self.fn = self.factory()
            self.clients_created += 1
        self.calls += 1
        self.texts += len(texts)
        return self.fn(texts)


def offline_embed(texts: list[str]) -> list[list[float]]:
    """Deterministic hashed character 1-3 gram counts (whitespace-normalised), L2 normalised."""
    out = []
    for t in texts:
        s = " ".join(t.split())
        v = [0.0] * OFFLINE_DIM
        for n in (1, 2, 3):
            for i in range(len(s) - n + 1):
                g = s[i:i + n]
                if g.strip():
                    h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big")
                    v[h % OFFLINE_DIM] += 1.0
        out.append(v)
    return out


def live_embed_factory() -> Callable[[list[str]], list[list[float]]]:
    from dotenv import load_dotenv
    from langchain_openai import OpenAIEmbeddings
    load_dotenv()
    model = OpenAIEmbeddings(model="text-embedding-3-small", request_timeout=30, max_retries=0)
    return model.embed_documents


def cosine(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return 0.0 if not na or not nb else sum(x * y for x, y in zip(a, b)) / (na * nb)


def retrieval_metrics(ranked_pages: list[int], gold: set[int], k: int) -> dict:
    """Rank = position of the first chunk whose page is a gold page (1-based, None if absent)."""
    rank = next((i for i, p in enumerate(ranked_pages, 1) if p in gold), None)
    top = ranked_pages[:k]
    return {
        "gold_rank": rank,
        "hit@1": float(rank is not None and rank <= 1),
        "hit@3": float(rank is not None and rank <= 3),
        "mrr": 1.0 / rank if rank else 0.0,
        f"recall@{k}": len(gold & set(top)) / len(gold) if gold else 0.0,
    }


def evaluate(pdf: Path, questions: list[dict], embed: CountingEmbedder, top_k: int = 4, expected: str = "ko",
             strategies=None, th: Thresholds = Thresholds(), parsers=None, allow_warn: bool = False) -> dict:
    if strategies is None:  # an injected registry compares exactly its own parsers (+ auto)
        strategies = STRATEGIES if parsers is None else tuple(parsers) + ("auto",)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    live = embed.external
    results, admitted, blocked = {}, {}, {}
    # Phase 1 (local only): parse, chunk and gate every strategy. Nothing is embedded yet.
    for strategy in strategies:
        t = time.perf_counter()
        sel = select_parser(pdf, strategy, expected, th, parsers)
        parse_s = time.perf_counter() - t
        # Explicit parsers are compared even when the gate FAILs (that is the point of the
        # comparison); AUTO uses only what the gate let through, exactly like ingestion.
        attempt = sel.chosen if strategy == "auto" else sel.attempts[0]
        entry = {
            "gate_status": sel.status if strategy == "auto" else attempt.status,
            "parser": attempt.parser if attempt else None,
            "parser_version": attempt.version if attempt else None,
            "selection_reason": sel.reason,
            "attempts": [a.summary() for a in sel.attempts],
            "parse_seconds": round(parse_s, 4),
        }
        results[strategy] = entry
        if attempt is None or attempt.result is None or not attempt.result.pages:
            entry.update({"page_success_rate": 0.0, "chunks": 0, "questions": [], "summary": None,
                          "embedding_api_calls": 0, "note": "no text admitted (all parsers failed the gate)"})
            if live:
                entry.update({"live_status": "BLOCKED", "blocked_reason": "DOCUMENT_FAIL"})
                blocked[strategy] = "DOCUMENT_FAIL"
            continue
        pages = attempt.result.pages
        ok = sum(p.status != FAIL for p in attempt.report.pages) if attempt.report else 0
        entry["page_success_rate"] = round(ok / len(pages), 4)
        entry["page_status"] = {p.page: p.status for p in attempt.report.pages} if attempt.report else {}
        rows = chunk_pages([(p.page, p.text) for p in pages], digest, pdf.name)
        entry["chunks"] = len(rows)
        gate = gate_decision(attempt.status, rows, expected, th, allow_warn)  # same policy as ingest.py
        entry.update({"document_status": attempt.status, "chunk_status": gate.chunk_status,
                      "quality_status": gate.status})
        if live and not gate.allowed:
            entry.update({"live_status": "BLOCKED", "blocked_reason": gate.reason, "questions": [],
                          "summary": None, "embedding_api_calls": 0})
            blocked[strategy] = gate.reason
            continue
        if live:
            entry["live_status"] = "EVALUATED"
        admitted[strategy] = rows  # OFFLINE admits everything: a local diagnostic, nothing leaves the machine
    # Phase 2: embed only admitted text. No admitted strategy -> no question embedding, no client.
    q_vecs = embed([q["question"] for q in questions]) if questions and admitted else []
    for strategy, rows in admitted.items():
        entry = results[strategy]
        calls_before = embed.calls
        c_vecs = embed([r["content"] for r in rows]) if rows else []
        per_q = []
        for q, qv in zip(questions, q_vecs):
            scored = sorted(((cosine(qv, cv), r) for r, cv in zip(rows, c_vecs)), key=lambda x: -x[0])
            ranked = [r["page"] for _, r in scored]
            m = retrieval_metrics(ranked, set(q["gold_pages"]), top_k)
            m["top_k"] = [{"id": r["id"].split(":", 1)[1], "page": r["page"], "cosine": round(s, 4)}
                          for s, r in scored[:top_k]]
            m["page_best_cosine"] = {p: round(max(s for s, r in scored if r["page"] == p), 4)
                                     for p in sorted({r["page"] for r in rows})}
            per_q.append(m)
        entry["questions"] = per_q
        n = len(per_q) or 1
        keys = ("hit@1", "hit@3", "mrr", f"recall@{top_k}")
        entry["summary"] = {k: round(sum(m[k] for m in per_q) / n, 4) for k in keys}
        entry["embedding_api_calls"] = (embed.calls - calls_before) if embed.external else 0
    return {
        "pdf_sha256": digest, "source": pdf.name, "expected": expected, "top_k": top_k,
        "chunking": {"size": 1000, "step": 800, "overlap": 200}, "similarity": "cosine",
        "embedding": "text-embedding-3-small" if embed.external else "OFFLINE hashed char 1-3gram (lexical proxy)",
        "mode": "LIVE" if embed.external else "OFFLINE",
        "accuracy_kind": ("model retrieval accuracy (text-embedding-3-small)" if embed.external else
                          "LEXICAL PROXY ONLY - not model retrieval accuracy; do not report as such"),
        "external_api_calls_total": embed.calls if embed.external else 0,
        "quality_policy": {"allow_warn": allow_warn,
                           "applies": "LIVE: FAIL never sent, WARN only with --allow-warn" if live else
                           "OFFLINE diagnostic: every strategy evaluated locally, nothing sent"},
        "evaluation_denominator": {"strategies_total": len(results), "questions_total": len(questions),
                                   "evaluated": list(admitted), "blocked": blocked},
        "questions": [{"question_index": i, "gold_pages": q["gold_pages"]} for i, q in enumerate(questions)],
        "results": results,
    }


def main(argv=None, live_factory: Callable = live_embed_factory) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pdf", type=Path)
    p.add_argument("--questions", type=Path, required=True)
    p.add_argument("--mode", choices=("offline", "live"), default="offline")
    p.add_argument("--approve-live-api-cost", action="store_true",
                   help="explicit approval for LIVE embedding calls (required with --mode live)")
    p.add_argument("--top-k", type=int, default=4, help="same as the API RPC match_count (default 4)")
    p.add_argument("--expected-lang", choices=("ko", "en", "auto"), default="ko")
    p.add_argument("--strategies", default=",".join(STRATEGIES))
    p.add_argument("--allow-warn", action="store_true",
                   help="LIVE: accept a WARN gate result (same meaning as ingest.py); FAIL is never sent")
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    if a.mode == "live" and not a.approve_live_api_cost:
        p.error("--mode live requires --approve-live-api-cost (explicit approval of API cost and data transfer)")
    strategies = tuple(s for s in a.strategies.split(",") if s)
    if not set(strategies) <= set(STRATEGIES):
        p.error(f"strategies must be a subset of {STRATEGIES}")
    if a.out:  # before parsing and before any client: never overwrite the PDF or the questions file
        try:
            check_output_path(a.out, [a.pdf, a.questions])
        except UnsafeOutputPath as exc:
            p.error(f"--out: {exc}")
    questions = json.loads(a.questions.read_text(encoding="utf-8"))
    embed = (CountingEmbedder(factory=live_factory, external=True) if a.mode == "live"
             else CountingEmbedder(offline_embed, False))
    result = evaluate(a.pdf, questions, embed, a.top_k, a.expected_lang, strategies, allow_warn=a.allow_warn)
    out = json.dumps(result, ensure_ascii=False, indent=2)
    code = 1 if embed.external and not result["evaluation_denominator"]["evaluated"] else 0
    if a.out:
        try:
            atomic_write_text(a.out, out, protected=[a.pdf, a.questions])
        except (OSError, UnsafeOutputPath) as exc:
            print(f"report not written ({type(exc).__name__}: {exc}); existing files were left unchanged",
                  file=sys.stderr)
            return 2
    else:
        print(out)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
