"""Context engineering: what the answer agent sees.

  build_context   selected evidence -> context items within a token budget. Each item keeps its full chunk id,
                  page, material and (separately) the notice; when the budget is exceeded the chunk is compressed
                  extractively: sentences with query terms or numbers are kept, in original order, plus the first
                  line (title). Compression never rewrites text, so every kept number/term is verbatim source text.
  check_lossless  compression check: every id survives, and every number/term the kept text could support is
                  verbatim in the original chunk (nothing invented by compression).
  Working memory  compressed notes are written to the store (owner-scoped, content-hash reference); the graph state
                  carries only the references, the answer agent dereferences them (ownership + integrity checked).
  Conversation memory (previous turns of the same owner + thread) is a separate, non-citable field.
"""
from __future__ import annotations

import json
import re

from scripts.saas_adapters import estimate_tokens

CONTEXT_TOKEN_BUDGET = 2400
_SENT = re.compile(r"(?<=[.!?。])\s+|\n+")
_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT.split(text) if s and s.strip()]


def compress(text: str, terms: list[str], max_chars: int) -> str:
    sents = _sentences(text)
    if not sents or len(text) <= max_chars:
        return text
    keep = {0}
    scored = sorted(range(len(sents)), key=lambda i: (-(sum(t in sents[i] for t in terms) * 2 + bool(_NUM.search(sents[i]))), i))
    size = len(sents[0])
    for i in scored:
        if i in keep:
            continue
        if not (any(t in sents[i] for t in terms) or _NUM.search(sents[i])):
            continue
        if size + len(sents[i]) > max_chars:
            continue
        keep.add(i)
        size += len(sents[i])
    return "\n".join(sents[i] for i in sorted(keep))


def build_context(evidence: list[dict], terms: list[str], budget: int = CONTEXT_TOKEN_BUDGET) -> dict:
    items = [{"id": e["id"], "source": e.get("source"), "page": e.get("page"),
              "material": e.get("material") or "unclassified", "content": e["text"]} for e in evidence]
    before = estimate_tokens([json.dumps(items, ensure_ascii=False)])
    compressed = False
    if before > budget and items:
        per = max(200, (budget - 200) // len(items))
        for it in items:
            if len(it["content"]) > per:
                it["content"] = compress(it["content"], terms, per)
                compressed = True
    after = estimate_tokens([json.dumps(items, ensure_ascii=False)])
    return {"items": items, "tokens_before": before, "tokens_after": after, "compressed": compressed, "budget": budget}


def check_lossless(evidence: list[dict], context: dict) -> dict:
    by_id = {e["id"]: e["text"] for e in evidence}
    ids_ok = [it["id"] for it in context["items"]] == [e["id"] for e in evidence]
    verbatim = all(all(s in by_id[it["id"]] for s in _sentences(it["content"])) for it in context["items"])
    return {"ids_preserved": ids_ok, "verbatim_sentences": verbatim}


def materials_of(evidence: list[dict]) -> list[dict]:
    out, seen = [], set()
    for e in evidence:
        doc = e.get("document_id") or e.get("source")
        if doc in seen:
            continue
        seen.add(doc)
        out.append({"document_id": e.get("document_id"), "source": e.get("source"),
                    "material": e.get("material") or "unclassified", "notice": e.get("notice")})
    return out
