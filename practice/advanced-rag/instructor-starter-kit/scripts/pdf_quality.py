"""Data Quality Gate for text extracted from PDFs (stdlib only, no network).

This is a HEURISTIC check of the extracted characters. It catches empty pages, broken
character mapping (e.g. CIDs read as code points), replacement/control characters and
script mismatches. It does NOT prove that the text means what the document says: a PASS
can still contain wrong reading order, split words or missing tables. See
reports/DATA_QUALITY_GATE_DESIGN.md for the rationale and limits of every threshold.

Statuses: PASS < WARN < FAIL. Boundary rule for every ratio:
    value <= warn            -> no finding
    warn < value < fail      -> WARN
    value >= fail            -> FAIL
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
_RANK = {PASS: 0, WARN: 1, FAIL: 2}

# Scripts that a document in each expected language may legitimately contain (letters only;
# digits, punctuation and symbols are script-neutral). Korean text routinely mixes Hanja and
# Latin (units, abbreviations, English terms); technical text in both languages uses Greek
# letters as symbols (μ, Ω, Δ, α).  None = no expectation (multilingual/unknown).
EXPECTED_SCRIPTS: dict[str, frozenset[str] | None] = {
    "ko": frozenset({"hangul", "han", "latin", "greek"}),
    "en": frozenset({"latin", "greek"}),
    "auto": None,
}
# Scripts that are counted as one family for the fragmentation check (CJK documents mix them).
_FAMILY = {"hangul": "cjk", "han": "cjk", "hiragana": "cjk", "katakana": "cjk", "bopomofo": "cjk"}
_ALLOWED_CONTROLS = set("\t\n\r\f\v")
_GARBAGE = [
    re.compile(r"\(cid:\d+\)"),                       # unmapped glyph marker (pdfminer style)
    re.compile("�{2,}"),                        # runs of replacement characters
    re.compile(r"([^\w\s.\-_=·*~…─━|/\\])\1{3,}"),    # 4+ identical symbols, e.g. □□□□ ????
]


@dataclass(frozen=True)
class Thresholds:
    """All gate thresholds. Initial values are documented in DATA_QUALITY_GATE_DESIGN.md."""
    min_page_chars: int = 20            # non-whitespace chars; 0 -> FAIL, 1..min-1 -> WARN
    replacement_warn: float = 0.0       # share of U+FFFD among non-whitespace chars
    replacement_fail: float = 0.01
    invalid_warn: float = 0.005         # control (except \t\n\r\f\v), private-use, unassigned, surrogate
    invalid_fail: float = 0.02
    unexpected_warn: float = 0.05       # share of letters outside the expected scripts
    unexpected_fail: float = 0.20
    fragment_min_share: float = 0.05    # a script "counts" for fragmentation from this share of letters
    fragment_fail_scripts: int = 4      # >= this many script families on one page -> FAIL
    jamo_warn: float = 0.10             # isolated Hangul jamo among Hangul letters (split syllables)
    jamo_fail: float = 0.30
    garbage_warn: float = 0.0           # share of chars inside repeated broken-glyph patterns
    garbage_fail: float = 0.05
    min_doc_hangul_ratio: float = 0.10  # expected=ko: Hangul share of all letters below this -> WARN


@dataclass
class Finding:
    code: str
    status: str
    value: float | int
    limit: float | int
    message: str


@dataclass
class PageQuality:
    page: int
    status: str
    chars: int
    nonspace: int
    letters: int
    metrics: dict
    scripts: dict
    findings: list[Finding] = field(default_factory=list)


@dataclass
class QualityReport:
    status: str
    expected: str
    pages: list[PageQuality]
    findings: list[Finding]
    thresholds: Thresholds

    def reasons(self) -> list[str]:
        out = [f"doc:{f.code}" for f in self.findings if f.status != PASS]
        out += [f"p{p.page}:{f.code}" for p in self.pages for f in p.findings if f.status != PASS]
        return out

    def to_dict(self) -> dict:
        return asdict(self)


def worst(*statuses: str) -> str:
    return max(statuses, key=_RANK.__getitem__, default=PASS)


def char_script(ch: str) -> str | None:
    """Script of a letter/mark, or None for script-neutral characters."""
    cat = unicodedata.category(ch)
    if not (cat.startswith("L") or cat.startswith("M")):
        return None
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3:
        return "hangul"
    if 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F or 0xA960 <= o <= 0xA97F or 0xD7B0 <= o <= 0xD7FF:
        return "hangul_jamo"
    name = unicodedata.name(ch, "")
    if not name:
        return "unknown"
    first = name.split(" ", 1)[0]
    if cat.startswith("M") and first == "COMBINING":
        return None  # inherited marks (accents) belong to the base letter
    if first in ("CJK", "KANGXI", "IDEOGRAPHIC"):
        return "han"
    if first == "LATIN" or (first == "FULLWIDTH" and "LATIN" in name):
        return "latin"
    if first == "HALFWIDTH" and "KATAKANA" in name:
        return "katakana"
    return first.lower()


def _is_invalid(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return (cat == "Cc" and ch not in _ALLOWED_CONTROLS) or cat in ("Co", "Cn", "Cs")


def _ratio_finding(code, value, warn, fail, what) -> Finding | None:
    if value >= fail:
        return Finding(code, FAIL, round(value, 4), fail, f"{what} {value:.2%} >= {fail:.2%}")
    if value > warn:
        return Finding(code, WARN, round(value, 4), warn, f"{what} {value:.2%} > {warn:.2%}")
    return None


def text_metrics(text: str) -> tuple[dict, Counter]:
    nonspace = [c for c in text if not c.isspace()]
    scripts: Counter = Counter()
    for c in nonspace:
        s = char_script(c)
        if s:
            scripts[s] += 1
    garbage = sum(len(m.group(0)) for rx in _GARBAGE for m in rx.finditer(text))
    return {
        "chars": len(text),
        "nonspace": len(nonspace),
        "letters": sum(scripts.values()),
        "replacement": sum(c == "�" for c in nonspace),
        "invalid": sum(_is_invalid(c) for c in nonspace),
        "garbage_chars": garbage,
    }, scripts


def evaluate_text(text: str, expected: str = "ko", th: Thresholds = Thresholds(), page: int = 0,
                  has_images: bool | None = None, min_chars: int | None = None) -> PageQuality:
    """Quality of one page (or chunk) of extracted text."""
    if expected not in EXPECTED_SCRIPTS:
        raise ValueError(f"expected must be one of {sorted(EXPECTED_SCRIPTS)}")
    m, scripts = text_metrics(text)
    n, letters = m["nonspace"], m["letters"]
    min_chars = th.min_page_chars if min_chars is None else min_chars
    findings: list[Finding] = []
    if n == 0:
        code = "IMAGE_ONLY_PAGE" if has_images else "EMPTY_TEXT"
        msg = "no extractable text; page has images (scanned/image-only, OCR not implemented)" if has_images \
            else "no extractable text"
        findings.append(Finding(code, FAIL, 0, 1, msg))
    else:
        if n < min_chars:
            findings.append(Finding("LOW_TEXT", WARN, n, min_chars, f"only {n} non-whitespace chars < {min_chars}"))
        ratios = {
            "replacement_ratio": m["replacement"] / n,
            "invalid_ratio": m["invalid"] / n,
            "garbage_ratio": m["garbage_chars"] / n,
        }
        for code, key, w, f, what in (
            ("REPLACEMENT_CHAR", "replacement_ratio", th.replacement_warn, th.replacement_fail, "U+FFFD share"),
            ("INVALID_CHAR", "invalid_ratio", th.invalid_warn, th.invalid_fail, "control/private-use/unassigned share"),
            ("BROKEN_PATTERN", "garbage_ratio", th.garbage_warn, th.garbage_fail, "repeated broken-glyph pattern share"),
        ):
            fd = _ratio_finding(code, ratios[key], w, f, what)
            if fd:
                findings.append(fd)
        m.update({k: round(v, 4) for k, v in ratios.items()})
        if letters:
            allowed = EXPECTED_SCRIPTS[expected]
            if allowed is not None:
                unexpected = sum(v for s, v in scripts.items()
                                 if (("hangul" if s == "hangul_jamo" else s) not in allowed))
                m["unexpected_script_ratio"] = round(unexpected / letters, 4)
                fd = _ratio_finding("SCRIPT_MISMATCH", unexpected / letters, th.unexpected_warn,
                                    th.unexpected_fail, f"letters outside expected scripts ({expected})")
                if fd:
                    findings.append(fd)
            families = Counter()
            for s, v in scripts.items():
                families[_FAMILY.get("hangul" if s == "hangul_jamo" else s, s)] += v
            major = sorted(f for f, v in families.items() if v / letters >= th.fragment_min_share)
            m["script_families"] = major
            if len(major) >= th.fragment_fail_scripts:
                findings.append(Finding("SCRIPT_FRAGMENTATION", FAIL, len(major), th.fragment_fail_scripts,
                                        f"{len(major)} script families >= {th.fragment_fail_scripts}: {major}"))
            hangul_all = scripts["hangul"] + scripts["hangul_jamo"]
            if hangul_all:
                jr = scripts["hangul_jamo"] / hangul_all
                m["isolated_jamo_ratio"] = round(jr, 4)
                fd = _ratio_finding("HANGUL_JAMO_SPLIT", jr, th.jamo_warn, th.jamo_fail, "isolated Hangul jamo share")
                if fd:
                    findings.append(fd)
    status = worst(*(f.status for f in findings))
    return PageQuality(page, status, m["chars"], n, letters, m, dict(scripts.most_common()), findings)


def evaluate_document(pages: list[tuple[int, str, bool | None]], expected: str = "ko",
                      th: Thresholds = Thresholds()) -> QualityReport:
    """pages: (page_number, text, has_images). Any FAIL page makes the document FAIL."""
    pq = [evaluate_text(t, expected, th, page=no, has_images=img) for no, t, img in pages]
    findings: list[Finding] = []
    if not pq:
        findings.append(Finding("NO_PAGES", FAIL, 0, 1, "document has no pages"))
    else:
        failed = sum(p.status == FAIL for p in pq)
        if failed:  # no partial loads: one FAIL page fails the whole document
            findings.append(Finding("FAILED_PAGES", FAIL, failed, 0, f"{failed}/{len(pq)} pages FAIL"))
        if expected == "ko":
            letters = sum(p.letters for p in pq)
            hangul = sum(p.scripts.get("hangul", 0) + p.scripts.get("hangul_jamo", 0) for p in pq)
            if letters and hangul / letters < th.min_doc_hangul_ratio:
                findings.append(Finding("KOREAN_RATIO_LOW", WARN, round(hangul / letters, 4), th.min_doc_hangul_ratio,
                                        f"Hangul share {hangul / letters:.2%} < {th.min_doc_hangul_ratio:.0%} "
                                        "for a document expected to be Korean"))
    status = worst(*(f.status for f in findings), *(p.status for p in pq))
    return QualityReport(status, expected, pq, findings, th)


def evaluate_chunks(rows: list[dict], expected: str = "ko", th: Thresholds = Thresholds()) -> list[PageQuality]:
    """Chunk-level re-check after splitting (no minimum length: a short tail chunk is legitimate)."""
    return [evaluate_text(r["content"], expected, th, page=r["page"], min_chars=1) for r in rows]


def chunk_pages(pages: list[tuple[int, str]], digest: str, source: str, size: int = 1000,
                step: int = 800) -> list[dict]:
    """The Starter Kit's original chunking, unchanged: windows of `size` chars every `step` chars
    (overlap = size - step), stripped, empty windows dropped, id = sha256:page:offset."""
    if not 0 < step <= size:
        raise ValueError("require 0 < step <= size")
    rows = []
    for i, content in pages:
        for j in range(0, len(content), step):
            chunk = content[j:j + size].strip()
            if chunk:
                rows.append({"id": f"{digest}:{i}:{j}", "source": source, "page": i, "content": chunk})
    return rows


@dataclass(frozen=True)
class GateDecision:
    """May this chunked text leave the machine (embedding API / DB)? Shared by ingest.py and eval_parsers.py."""
    status: str          # worst(document, chunks)
    chunk_status: str    # worst chunk status; FAIL when there are no chunks
    allowed: bool
    reason: str          # "" when allowed, else DOCUMENT_FAIL | NO_CHUNKS | CHUNK_FAIL | WARN_NOT_APPROVED


def gate_decision(document_status: str, rows: list[dict], expected: str = "ko", th: Thresholds = Thresholds(),
                  allow_warn: bool = False) -> GateDecision:
    """The one external-transfer policy (B03-23D): FAIL never passes, whatever is approved; WARN passes only
    with an explicit quality approval (--allow-warn); the chunk gate is checked as well as the document gate."""
    cq = evaluate_chunks(rows, expected, th)
    chunk_status = worst(*(c.status for c in cq)) if cq else FAIL
    status = worst(document_status, chunk_status)
    if document_status == FAIL:
        reason = "DOCUMENT_FAIL"
    elif not rows:
        reason = "NO_CHUNKS"
    elif chunk_status == FAIL:
        reason = "CHUNK_FAIL"
    elif status == WARN and not allow_warn:
        reason = "WARN_NOT_APPROVED"
    else:
        reason = ""
    return GateDecision(status, chunk_status, reason == "", reason)


def plan_reingestion(existing: list[dict], new_rows: list[dict]) -> dict:
    """Compare rows already stored for the same source with rows about to be upserted.

    poc_chunks upsert overwrites matching ids only.  Rows of the same source whose id is not
    produced again (different chunk count, revised PDF => different sha256) stay in the table
    and keep being retrieved: these are reported as `stale`.
    """
    sources = {r["source"] for r in new_rows}
    new_ids = {r["id"] for r in new_rows}
    same_source = [r for r in existing if r["source"] in sources]
    old_ids = {r["id"] for r in same_source}
    stale = sorted(old_ids - new_ids)
    return {
        "overwrite": sorted(old_ids & new_ids),
        "insert": sorted(new_ids - old_ids),
        "stale": stale,
        "stale_other_digest": sorted(i for i in stale if i.split(":", 1)[0] not in {n.split(":", 1)[0] for n in new_ids}),
        "safe_without_delete": not stale,
    }
