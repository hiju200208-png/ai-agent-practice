"""Gate C / C-4 remediation: query parts, notice separation and final evidence selection (pure functions, no I/O).

Retrieval in hybrid mode has two separate steps:
  1. candidate expansion  - the RPC returns up to CANDIDATES ranked chunks for the question and for each part of a
                            composite question (one embedding request, one RPC call);
  2. final selection      - FINAL_K chunks (unchanged: 4) are picked from the candidates.
Nothing here knows any document, page or evaluation question: rules use only the question's sentence structure,
chunk ranks and document metadata (material / notice).
"""
import re
from collections import defaultdict

FINAL_K = 4          # number of sources passed to the model and reported (Hit@4 is defined on these)
CANDIDATES = 8       # candidates per query vector (RPC caps at 10)
MAX_PARTS = 2        # a composite question is split into at most 2 parts (RPC accepts at most 3 vectors)

# Korean clause joints that end one question and start another: "...하고, ...", "...이며, ...", "...인가요? ...".
_JOINT = re.compile(r"(?<=[가-힣])(?:고|며)\s*,\s+|\?\s+|\s+그리고\s+")
_MIN_PART = 6        # characters (without spaces); shorter fragments are not independent questions


def question_parts(question: str) -> list[str]:
    """Parts of a composite question, or [] when the question is not composite. Generic sentence rule only."""
    parts = [p.strip(" ,?") for p in _JOINT.split(question.strip()) if p and p.strip(" ,?")]
    if len(parts) < 2 or any(len(re.sub(r"\s", "", p)) < _MIN_PART for p in parts):
        return []
    return parts[:MAX_PARTS]


def strip_notice(content: str, notice: str | None) -> str:
    """Remove the document's usage notice from a chunk (whitespace-insensitive). The stored chunk is not changed."""
    if not notice or not notice.split():
        return content
    pattern = r"\s*".join(map(re.escape, notice.split()))
    out = re.sub(pattern, "", content)
    return "\n".join(line.strip() for line in out.splitlines() if line.strip())


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def select_evidence(rows: list[dict], n_queries: int, k: int = FINAL_K) -> list[dict]:
    """Pick k chunks from ranked candidates.

    rows: RPC rows with query_index (0 = whole question, 1.. = parts) and rank (1 = best).
    Single question: candidates of the question in rank order.
    Composite question: round-robin over the parts' lists (best of part 1, best of part 2, second of part 1, ...),
    then the whole question's list fills any free slot. Duplicates (same id or same text after notice removal) and
    notice-only chunks are skipped. Returned rows carry the notice-free content plus material/notice.
    """
    lists = defaultdict(list)
    for r in sorted(rows, key=lambda r: (r["query_index"], r["rank"])):
        lists[r["query_index"]].append(r)
    if n_queries > 1:
        part_lists = [lists[i] for i in range(1, n_queries)]
        order = [lst[i] for i in range(max((len(x) for x in part_lists), default=0)) for lst in part_lists if i < len(lst)]
        order += lists[0]
    else:
        order = lists[0]
    picked, seen_ids, seen_text = [], set(), set()
    for r in order:
        if len(picked) == k:
            break
        text = strip_notice(r["content"], r.get("notice"))
        key = _norm(text)
        if r["id"] in seen_ids or not key or key in seen_text:
            continue
        seen_ids.add(r["id"])
        seen_text.add(key)
        picked.append({"id": r["id"], "source": r["source"], "page": r["page"], "content": text,
                       "similarity": r.get("similarity"), "document_id": r.get("document_id"),
                       "version": r.get("version"), "material": r.get("material"), "notice": r.get("notice"),
                       "query_index": r["query_index"], "rank": r["rank"]})
    return picked


def materials(evidence: list[dict]) -> list[dict]:
    """One entry per document that carries material metadata (what the user must be told about the sources)."""
    out, seen = [], set()
    for e in evidence:
        if e.get("material") and e.get("document_id") not in seen:
            seen.add(e.get("document_id"))
            out.append({"document_id": e.get("document_id"), "material": e["material"], "notice": e.get("notice")})
    return out
