"""PDF text extraction backends and quality-based parser selection (no network).

- pypdf     : the Starter Kit's original parser and AUTO's primary (BSD-3-Clause, locked).
- pypdfium2 : AUTO's DEFAULT FALLBACK (B03-23A). Python bindings to Google PDFium,
              Apache-2.0 / BSD-3-Clause; the wheel bundles PDFium (BSD-3) and permissive
              dependency licenses (see THIRD_PARTY_NOTICES.md).
              Locked in requirements.txt for local and runtime use.
- auto      : pypdf first; if its document-level gate result is not PASS, pypdfium2; pick the
              best non-FAIL result (PASS > WARN, earlier parser wins ties); nothing if all
              FAIL.

Selection is per DOCUMENT, not per page: every chunk of one document comes from one parser
and one version, which keeps chunk ids/provenance reproducible (trade-offs in the design doc).
Parsers never modify text beyond normalising line endings (CRLF -> LF); layout observations
such as drop-cap splits are recorded as notes, never "repaired".
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from scripts.pdf_quality import FAIL, PASS, WARN, QualityReport, Thresholds, evaluate_document

AUTO_ORDER = ("pypdf", "pypdfium2")
STRATEGIES = ("auto", "pypdf", "pypdfium2")
UNAVAILABLE_VERSIONS = ("not-installed", "init-failed")
DROP_CAP_RATIO = 1.4


@dataclass
class PageText:
    page: int
    text: str
    has_images: bool | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class ParseResult:
    parser: str
    version: str
    pages: list[PageText]
    seconds: float
    error: str | None = None


def _drop_cap_matches(caps, words):
    """Shared geometry rule. caps/words: (text, size, (x0, y0, x1, y1)) in one coordinate system.
    A drop cap is a single capital set >= DROP_CAP_RATIO x larger than a lower-case word that
    starts just right of it (gap 0..cap size) on an overlapping vertical band."""
    notes = []
    for t, size, (x0, y0, x1, y1) in caps:
        if len(t) != 1 or not t.isupper():
            continue
        for w, wsize, (sx0, sy0, sx1, sy1) in words:
            if (w[:1].islower() and wsize > 0 and size >= DROP_CAP_RATIO * wsize and 0 <= sx0 - x1 <= size
                    and min(y1, sy1) - max(y0, sy0) > 0.5 * abs(sy1 - sy0)):
                notes.append(f"DROP_CAP_SPLIT: large '{t}' ({size:.1f}pt) before '{w.split()[0][:12]}' ({wsize:.1f}pt)")
                break
    return notes


def parse_pypdf(path: Path) -> ParseResult:
    import pypdf
    t = time.perf_counter()
    pages = []
    for i, page in enumerate(pypdf.PdfReader(path).pages, 1):
        has_images = None
        try:
            xobjects = page.get("/Resources", {}).get_object().get("/XObject")
            if xobjects is not None:
                xobjects = xobjects.get_object()
                has_images = any(x.get_object().get("/Subtype") == "/Image" for x in xobjects.values())
            else:
                has_images = False
        except Exception:  # resource inspection is best-effort only
            has_images = None
        pages.append(PageText(i, page.extract_text() or "", has_images))
    return ParseResult("pypdf", pypdf.__version__, pages, time.perf_counter() - t)






def _pdfium_drop_cap_notes(textpage, raw) -> list[str]:
    """Drop-cap rule on PDFium character boxes (left, bottom, right, top).
    FPDFText_GetFontSize is the nominal Tf size (often 1.0 when the text matrix scales the
    glyphs), so the effective size is Tf size x sqrt(|det(text matrix)|)."""
    import ctypes
    import math
    n = textpage.count_chars()
    text = textpage.get_text_range(0, n) if n else ""
    m = raw.FS_MATRIX()

    def size(i):
        nominal = raw.FPDFText_GetFontSize(textpage.raw, i)
        if raw.FPDFText_GetMatrix(textpage.raw, i, ctypes.byref(m)):
            nominal *= math.sqrt(abs(m.a * m.d - m.b * m.c))
        return round(nominal, 1)

    chars = [(text[i], size(i), textpage.get_charbox(i)) for i in range(min(n, len(text)))]
    sizes = sorted(c[1] for c in chars if c[0].strip())
    if not sizes:
        return []
    body = sizes[len(sizes) // 2]
    caps = [(ch, size, box) for ch, size, box in chars
            if ch.isupper() and size >= DROP_CAP_RATIO * body]
    if not caps:
        return []
    words, i = [], 0
    while i < len(chars):                       # word = run of non-space chars of one font size
        if not chars[i][0].strip():
            i += 1
            continue
        j = i
        while j + 1 < len(chars) and chars[j + 1][0].strip() and chars[j + 1][1] == chars[i][1]:
            j += 1
        x0, y0 = chars[i][2][0], min(c[2][1] for c in chars[i:j + 1])
        x1, y1 = chars[j][2][2], max(c[2][3] for c in chars[i:j + 1])
        words.append(("".join(c[0] for c in chars[i:j + 1]), chars[i][1], (x0, y0, x1, y1)))
        i = j + 1
    return _drop_cap_matches(caps, words)


def _pypdfium2_version() -> str:
    from pypdfium2 import version
    return f"{version.PYPDFIUM_INFO.version} (pdfium {version.PDFIUM_INFO.build})"


def parse_pypdfium2(path: Path) -> ParseResult:
    """Text per page via PDFium. Every PdfDocument/PdfPage/PdfTextPage is closed in `finally`,
    also when extraction raises (resource release on Windows file handles and native memory)."""
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
        version = _pypdfium2_version()
    except ImportError as exc:
        return ParseResult("pypdfium2", "not-installed", [], 0.0,
                           f"pypdfium2 is not installed (pip install -r requirements-ingest.txt): {type(exc).__name__}")
    except Exception as exc:  # native library present but failed to load/initialise
        return ParseResult("pypdfium2", "init-failed", [], 0.0, f"PDFium initialisation failed: {type(exc).__name__}")
    t = time.perf_counter()
    pages = []
    doc = pdfium.PdfDocument(path)  # PdfiumError (RuntimeError) on damaged/encrypted input
    try:
        for i in range(len(doc)):
            page = doc[i]
            textpage = None
            try:
                textpage = page.get_textpage()
                text = textpage.get_text_range().replace("\r\n", "\n").replace("\r", "\n")
                has_images = next(iter(page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE,), max_depth=2)), None) is not None
                try:
                    notes = _pdfium_drop_cap_notes(textpage, raw)
                except Exception:
                    notes = []
                pages.append(PageText(i + 1, text, has_images, notes))
            finally:
                if textpage is not None:
                    textpage.close()
                page.close()
    finally:
        doc.close()
    return ParseResult("pypdfium2", version, pages, time.perf_counter() - t)


PARSERS: dict[str, Callable[[Path], ParseResult]] = {
    "pypdf": parse_pypdf, "pypdfium2": parse_pypdfium2}


def _version_or_unknown(name: str) -> str:
    try:
        if name == "pypdfium2":
            return _pypdfium2_version()
        if name == "pypdf":
            import pypdf
            return pypdf.__version__
    except Exception:
        pass
    return "unknown"


@dataclass
class Attempt:
    parser: str
    version: str
    status: str
    reasons: list[str]
    seconds: float
    result: ParseResult | None = None
    report: QualityReport | None = None

    def summary(self) -> dict:
        return {"parser": self.parser, "version": self.version, "status": self.status,
                "reasons": self.reasons, "seconds": round(self.seconds, 4)}


@dataclass
class Selection:
    strategy: str
    attempts: list[Attempt]
    chosen: Attempt | None

    @property
    def status(self) -> str:
        return self.chosen.status if self.chosen else FAIL

    @property
    def reason(self) -> str:
        """Why this parser was (or no parser was) selected - recorded in every ingest report."""
        if not self.attempts:
            return "no parser attempted"
        first = self.attempts[0]
        if self.chosen is None:
            return "all parsers FAIL: " + "; ".join(f"{a.parser}={a.status}({','.join(a.reasons[:3])})" for a in self.attempts)
        if self.chosen is first and len(self.attempts) == 1:
            return f"{first.parser} {first.status}" + ("" if self.strategy == "auto" else " (explicit strategy)")
        if self.chosen is first:
            return (f"{first.parser} {first.status}; fallback(s) " +
                    ", ".join(f"{a.parser}={a.status}" for a in self.attempts[1:]) + f" not better; kept {first.parser}")
        return (f"fallback: {first.parser} {first.status} ({','.join(first.reasons[:3])}) -> "
                f"{self.chosen.parser} {self.chosen.status}")


def try_parser(name: str, path: Path, expected: str, th: Thresholds,
               parsers: dict[str, Callable[[Path], ParseResult]] = PARSERS) -> Attempt:
    try:
        res = parsers[name](path)
    except Exception as exc:  # a parser crash is a FAIL of that parser, not of the pipeline
        return Attempt(name, _version_or_unknown(name), FAIL, [f"PARSE_ERROR:{type(exc).__name__}"], 0.0)
    if res.error:
        return Attempt(name, res.version, FAIL,
                       ["PARSER_UNAVAILABLE" if res.version in UNAVAILABLE_VERSIONS else "PARSE_ERROR"], res.seconds, res)
    report = evaluate_document([(p.page, p.text, p.has_images) for p in res.pages], expected, th)
    return Attempt(name, res.version, report.status, report.reasons(), res.seconds, res, report)


def auto_order(parsers: dict | None) -> tuple[str, ...]:
    """Default registry -> AUTO_ORDER (pypdf, pypdfium2). An injected registry (tests, the eval
    harness) defines its own fallback chain in insertion order."""
    return AUTO_ORDER if parsers is None or parsers is PARSERS else tuple(parsers)


def select_parser(path: Path, strategy: str = "auto", expected: str = "ko", th: Thresholds = Thresholds(),
                  parsers: dict[str, Callable[[Path], ParseResult]] | None = None) -> Selection:
    if strategy not in STRATEGIES:
        raise ValueError(f"strategy must be one of {STRATEGIES}")
    order = auto_order(parsers) if strategy == "auto" else (strategy,)
    parsers = PARSERS if parsers is None else parsers
    attempts: list[Attempt] = []
    for name in order:
        a = try_parser(name, path, expected, th, parsers)
        attempts.append(a)
        if a.status == PASS:
            break
    candidates = [a for a in attempts if a.status in (PASS, WARN)]
    chosen = min(candidates, key=lambda a: (a.status != PASS, attempts.index(a))) if candidates else None
    return Selection(strategy, attempts, chosen)
