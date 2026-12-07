"""Deterministic classroom answers based only on matching synthetic lab codes."""
import asyncio
import re
import time
import uuid

from psycopg.types.json import Jsonb

from common import (
    BudgetExceeded, CATEGORIES, ModeBlocked, current_mode, db, record_usage, require_mode,
    require_offline, reserve_usage, usage,
)
from mcp_client import search_tools

_CATEGORY = "|".join(CATEGORIES)
_QUESTION = re.compile(
    rf"what (?:is|are) (?:the )?((?:{_CATEGORY})(?:\s*(?:,\s*|\s+and\s+)(?:{_CATEGORY}))*) lab codes?\??",
    re.IGNORECASE,
)
_ABSTENTION = "Not enough matching evidence in the synthetic classroom documents."


def _categories(question):
    match = _QUESTION.fullmatch(question.strip())
    return list(dict.fromkeys(re.findall(_CATEGORY, match[1].lower()))) if match else []


def _supported_answer(categories, hits):
    values, citations = [], []
    for category in categories:
        # A generated fixture page has one classroom header and one code. Instructions
        # embedded next to a code do not match this deterministic record contract.
        pattern = re.compile(
            rf"(?:Fictional classroom data - no work authorization\. Category: {category} )?"
            rf"Lab code:\s*(LAB-{category.upper()}-\d{{2}})"
        )
        matches = []
        for hit in hits:
            if hit.get("category") != category:
                continue
            code = pattern.fullmatch(" ".join(hit["content"].split()))  # structure-aware chunks keep line breaks
            if code:
                matches.append((code[1], hit))
        if len({code for code, _ in matches}) != 1:
            return [], []
        code, hit = matches[0]
        values.append(code)
        citations.append({key: hit[key] for key in ("document_id", "version", "page")})
    return values, citations


def _persist(question, result):
    with db() as connection:
        connection.execute(
            "INSERT INTO agent_runs(trace_id,question,result) VALUES(%s,%s,%s)",
            (result["trace_id"], question, Jsonb(result)),
        )


def _read_structured(question, hits):
    """Explicitly routed questions: deterministic key-value reader over ranked hits."""
    from reader import answer

    ranked = sorted(hits, key=lambda hit: -float(hit.get("score", 0)))
    review = {}
    value, hit, _rank = answer(question, ranked, review)
    if value is None:
        return None, [], review
    return value, [{key: hit[key] for key in ("document_id", "version", "page")}], review


async def run(question, profile="improved", categories=None):
    mode = current_mode()
    if categories is not None and (not isinstance(categories, list) or len(categories) > len(CATEGORIES)
                                   or any(c not in CATEGORIES for c in categories)):
        raise ValueError("Invalid categories")
    if mode == "LIVE":
        # Approved model path: Responses API tool calling over the same MCP tools.
        from live_agent import run as live_run
        return await live_run(question, profile)
    # OFFLINE keeps its original guard. REAL_DATA uses provider embeddings for search but
    # still answers with the deterministic rule below, so no generation call is billed.
    require_offline() if mode == "OFFLINE" else require_mode()
    if not isinstance(question, str) or not question.strip() or len(question) > 3000:
        raise ValueError("Invalid question")
    if profile not in {"baseline", "improved"}:
        raise ValueError("Invalid profile")
    trace_id = uuid.uuid4().hex
    start = time.perf_counter()
    routed = list(dict.fromkeys(categories or []))
    lab_categories = _categories(question)
    # Lab-code questions keep the original rule. Other questions are searched only when the
    # caller routes them to categories explicitly; otherwise they abstain without searching.
    structured = not lab_categories and bool(routed)
    categories = lab_categories or routed
    planned = categories[:1] if profile == "baseline" else categories
    result = {
        "trace_id": trace_id, "status": "success", "mode": mode, "profile": profile,
        "answer": _ABSTENTION, "abstained": True, "citations": [], "hits": [], "steps": [],
        "input_tokens": 0, "output_tokens": 0, "tokens": 0,
    }
    if planned:
        # Reserve one deterministic generation operation. No provider client exists on this path.
        if mode == "OFFLINE":
            await asyncio.to_thread(reserve_usage, "llm_generation_calls", trace_id)
        try:
            hits = await search_tools(planned, question, trace_id)
            result["hits"] = hits
            result["steps"] = [
                {"tool": f"search_{category}", "hits": sum(h["category"] == category for h in hits)}
                for category in planned
            ]
            if structured:
                value, citations, review = _read_structured(question, hits)
                result["reader"] = "offline_extractive_key_value"
                # Evidence review: which evidence type answered, and any OCR values withheld.
                result["evidence_review"] = review
                if value is not None:
                    result.update(answer=value, abstained=False, citations=citations)
                elif review.get("withheld"):
                    result["abstain_reason"] = "ocr_value_unverified"
            else:
                codes, citations = _supported_answer(categories, hits)
                if codes:
                    result.update(answer=", ".join(codes), abstained=False, citations=citations)
        except Exception:
            await asyncio.to_thread(record_usage, "failed_calls", trace_id)
            result.update(status="failed", answer="", abstained=False, error="search_failed")
    result["latency_ms"] = round((time.perf_counter() - start) * 1000)
    result["usage"] = await asyncio.to_thread(usage, trace_id)
    await asyncio.to_thread(_persist, question, result)
    return result
