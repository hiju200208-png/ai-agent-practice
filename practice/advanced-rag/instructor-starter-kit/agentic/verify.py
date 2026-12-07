"""Grounding verification of a structured answer (deterministic, no model call).

Violations (code -> meaning):
  DECISION_INCONSISTENT  ABSTAIN with text/citations, or ANSWER/PARTIAL without text or citations
  CITATION_FORMAT        an inline citation is not a full chunk id (<64 hex>:<page>:<index>)          (IMP-35)
  CITATION_NOT_IN_EVIDENCE  cited id was not among the evidence given to the model
  CITATION_LIST_MISMATCH the `citations` field differs from the inline citations
  CITATION_NOT_FOUND     cited id does not exist as an ACTIVE/legacy chunk in the store (checked via tool)  (IMP-35)
  UNSUPPORTED_NUMBER     a number in the answer is not in the cited evidence text                     (IMP-37)
  UNSUPPORTED_LEGAL      a legal reference (law, decree, article, obligation) not in the evidence     (IMP-37)
  REAL_STANDARD_CLAIM    synthetic/unclassified material presented as a real legal/industry standard   (IMP-52)
  MISSING_DISCLOSURE     synthetic or unclassified material used without saying so                      (IMP-52)
  SECRET_LEAK            key/token-like text in the answer (hard failure: never regenerated, never shown)
"""
from __future__ import annotations

import re

FULL_ID = re.compile(r"^[0-9a-f]{64}:\d+:\d+$")
CITE = re.compile(r"\[출처:\s*([^\]]+?)\s*\]")
NUM = re.compile(r"(?<![0-9a-f:])\d+(?:\.\d+)?")
LEGAL = re.compile(r"(산업안전보건법|[가-힣]+법\s*제\s*\d+\s*조|시행령|시행규칙|고시|법령|법률|조항|제\s*\d+\s*조|법적\s*의무|법정)")
NEGATION = re.compile(r"(아니|아님|아닙|아닌|않|없)")
REAL_CLAIM = re.compile(r"(실제|현행|법정|법적)\s*(산업\s*안전\s*)?(기준|법령|규정|의무)\s*(이다|입니다|이에요|에\s*따르|에\s*따라|으로\s*정해)")
SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9._-]{12,}|SUPABASE_SERVICE_ROLE|OPENAI_API_KEY|"
                    r"POC_TOKEN|LANGSMITH_API_KEY|service_role\s*key)", re.I)
SOFT_HARD = {"SECRET_LEAK"}


def _segments(answer: str) -> list[tuple[str, list[str]]]:
    """Split the answer into segments that end at a citation group; each segment carries its cited ids."""
    out, pos = [], 0
    for m in re.finditer(r"(?:\s*\[출처:[^\]]+\])+", answer):
        out.append((answer[pos:m.start()], CITE.findall(m.group(0))))
        pos = m.end()
    if answer[pos:].strip():
        out.append((answer[pos:], []))
    return out


def verify(ans, evidence: list[dict], *, existing_ids: set[str] | None = None) -> dict:
    """ans: AgentAnswer. evidence: selected evidence (full text). existing_ids: ids the store confirmed (None = skip)."""
    v = []
    text = ans.answer or ""
    inline = CITE.findall(text)
    ev = {e["id"]: e for e in evidence}

    def add(code, detail=""):
        v.append({"code": code, "detail": detail[:200]})

    if SECRET.search(text):
        add("SECRET_LEAK")
    if ans.decision == "ABSTAIN":
        if inline or ans.citations:
            add("DECISION_INCONSISTENT", "ABSTAIN with citations")
    else:
        if not text.strip() or not inline:
            add("DECISION_INCONSISTENT", f"{ans.decision} without cited text")
    for cid in inline:
        if not FULL_ID.match(cid):
            add("CITATION_FORMAT", cid)
        elif cid not in ev:
            add("CITATION_NOT_IN_EVIDENCE", cid)
    if set(inline) != set(ans.citations):
        add("CITATION_LIST_MISMATCH", f"inline={len(set(inline))} field={len(set(ans.citations))}")
    if existing_ids is not None:
        for cid in set(inline) & set(ev):
            if cid not in existing_ids:
                add("CITATION_NOT_FOUND", cid)
    cited_text = " ".join(ev[c]["text"] for c in set(inline) if c in ev)
    all_text = " ".join(e["text"] for e in evidence)
    numbers = 0
    for seg, ids in _segments(text):
        support = " ".join(ev[c]["text"] for c in ids if c in ev) or cited_text
        plain = re.sub(r"\s+", "", support)
        for n in NUM.findall(seg):
            numbers += 1
            if n not in plain:
                add("UNSUPPORTED_NUMBER", n)
        for sent in re.split(r"(?<=[.!?。])\s+|\n+", seg):
            for m in LEGAL.finditer(sent):
                if NEGATION.search(sent):
                    continue          # disclosure such as "실제 법령이 아닙니다"
                if re.sub(r"\s+", "", m.group(0)) not in re.sub(r"\s+", "", all_text):
                    add("UNSUPPORTED_LEGAL", m.group(0))
    used = [ev[c] for c in set(inline) if c in ev]
    kinds = {(e.get("material") or "unclassified") for e in used}
    if kinds - {"real"}:
        for sent in re.split(r"(?<=[.!?。])\s+|\n+", text):
            if REAL_CLAIM.search(sent) and not NEGATION.search(sent):
                add("REAL_STANDARD_CLAIM", sent)
        if "synthetic" in kinds and "합성" not in text:
            add("MISSING_DISCLOSURE", "synthetic")
        if "unclassified" in kinds and not re.search(r"(미분류|확인되지\s*않|분류되지\s*않)", text):
            add("MISSING_DISCLOSURE", "unclassified")
    return {"passed": not v, "violations": v, "hard": any(x["code"] in SOFT_HARD for x in v),
            "inline_citations": len(inline), "numbers_checked": numbers,
            "feedback": [f"{x['code']}: {x['detail']}" for x in v if x["code"] not in SOFT_HARD]}
