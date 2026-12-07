"""Synthetic PDF fixtures written byte-by-byte for the Data Quality Gate tests.

All text here is written for these tests (no customer or external training material).
No font program is embedded: text extraction only needs the content stream plus either a
/ToUnicode CMap or a predefined character collection (Adobe-Korea1), so the files stay tiny.
"""
from __future__ import annotations

import zlib

# Adobe-Korea1 CIDs for a few Hangul syllables (public Adobe-Korea1-2 character collection;
# CID -> Unicode is defined by Adobe's predefined Adobe-Korea1-UCS2 CMap).  The values were checked against Adobe's publicly licensed
# Adobe-Korea1-2 cid2code.txt; see THIRD_PARTY_NOTICES.md.  They reproduce the defect class "Identity-H + Adobe-Korea1 + no
# /ToUnicode" (found in the PoC PDF) without any third-party document.
KOREA1_CIDS: dict[str, int] = {
    "안": 2441, "전": 2681, "대": 1536, "착": 2865, "용": 2570, "시": 2342, "점": 2684, "검": 1128,
    "사": 2190, "항": 3302, "추": 2934, "락": 1733, "방": 2001, "지": 2769, "고": 1162, "리": 1851,
    "벨": 2032, "트": 3167, "죔": 2729, "줄": 2740, "확": 3355, "인": 2635, "작": 2648, "업": 2488,
    "주": 2737, "요": 2563, "정": 2687, "상": 2202, "높": 1451, "이": 2633, "보": 2049, "호": 3344,
    "구": 1203, "비": 2106, "조": 2705, "치": 2966, " ": 1,
}


def _pdf(objects: list[bytes]) -> bytes:
    """Serialize numbered objects (1-based) with a valid xref table; object 1 is the catalog."""
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def _stream(data: bytes, extra: bytes = b"") -> bytes:
    data = zlib.compress(data)
    return b"<< /Length %d /Filter /FlateDecode %s>>\nstream\n" % (len(data), extra) + data + b"\nendstream"


def _doc(page_contents: list[bytes], resources: bytes, extra_objects: list[bytes]) -> bytes:
    """Catalog(1) Pages(2) then shared extra objects (3..) then page/content pairs."""
    n_extra = len(extra_objects)
    first_page = 3 + n_extra
    kids = [first_page + 2 * i for i in range(len(page_contents))]
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))]
    objs += extra_objects
    for i, content in enumerate(page_contents):
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources %s /Contents %d 0 R >>"
                    % (resources, kids[i] + 1))
        objs.append(_stream(content))
    return _pdf(objs)


def _escape(s: str) -> bytes:
    return s.encode("latin-1").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def latin_pdf(pages: list[list[str]]) -> bytes:
    """Pages of ASCII/Latin-1 lines in the standard Helvetica font (no embedding)."""
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    contents = []
    for lines in pages:
        ops = [b"BT /F1 11 Tf 14 TL 50 790 Td"]
        ops += [b"(%s) Tj T*" % _escape(line) for line in lines]
        ops.append(b"ET")
        contents.append(b"\n".join(ops))
    return _doc(contents, b"<< /Font << /F1 3 0 R >> >>", [font])


def _tounicode(mapping: dict[int, str]) -> bytes:
    pairs = b"\n".join(b"<%04X> <%s>" % (cid, ch.encode("utf-16-be").hex().upper().encode()) for cid, ch in mapping.items())
    body = (b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            b"/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"%d beginbfchar\n%s\nendbfchar\nendcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
            % (len(mapping), pairs))
    return _stream(body)


def cid_pdf(pages: list[list[list[int]]], to_unicode: dict[int, str] | None, latin_lines: list[list[str]] | None = None,
            ordering: bytes = b"Korea1") -> bytes:
    """Pages of lines of CIDs in a Type0 / Identity-H font.

    to_unicode=None reproduces the defect class found in the PoC PDF: an Adobe-Korea1 CID font
    without a /ToUnicode CMap.  Optional Latin lines (Helvetica) are appended per page.
    """
    extra = [
        # 3: Type0 font, 4: descendant CIDFont, 5: font descriptor, 6: Helvetica, [7: ToUnicode]
        b"<< /Type /Font /Subtype /Type0 /BaseFont /SynthKR /Encoding /Identity-H /DescendantFonts [4 0 R]"
        + (b" /ToUnicode 7 0 R" if to_unicode else b"") + b" >>",
        b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /SynthKR /CIDSystemInfo << /Registry (Adobe) /Ordering (%s)"
        b" /Supplement 2 >> /FontDescriptor 5 0 R /DW 1000 >>" % ordering,
        b"<< /Type /FontDescriptor /FontName /SynthKR /Flags 4 /FontBBox [0 -120 1000 880] /ItalicAngle 0"
        b" /Ascent 880 /Descent -120 /CapHeight 700 /StemV 80 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    if to_unicode:
        extra.append(_tounicode(to_unicode))
    contents = []
    for p, lines in enumerate(pages):
        ops = [b"BT /K1 12 Tf 16 TL 50 790 Td"]
        ops += [b"<%s> Tj T*" % b"".join(b"%04X" % c for c in line) for line in lines]
        ops.append(b"/F1 11 Tf")
        ops += [b"(%s) Tj T*" % _escape(s) for s in (latin_lines[p] if latin_lines else [])]
        ops.append(b"ET")
        contents.append(b"\n".join(ops))
    return _doc(contents, b"<< /Font << /K1 3 0 R /F1 6 0 R >> >>", extra)


def image_only_pdf(n_pages: int = 1) -> bytes:
    """Pages that only paint an 8x8 grey image (a stand-in for a scanned page)."""
    img = _stream(bytes(range(64)), b"/Type /XObject /Subtype /Image /Width 8 /Height 8 /ColorSpace /DeviceGray /BitsPerComponent 8 ")
    return _doc([b"q 400 0 0 400 100 300 cm /Im1 Do Q"] * n_pages, b"<< /XObject << /Im1 3 0 R >> >>", [img])


def korea1_without_tounicode_pdf(pages: list[list[str]], latin_lines: list[list[str]] | None = None) -> bytes:
    """Korean text in an Adobe-Korea1 Identity-H font with no /ToUnicode (the PoC defect class).

    pypdf reads each CID as a Unicode code point (garbled text); PDFium maps it through Korea1.
    Only characters in KOREA1_CIDS can be used.
    """
    return cid_pdf([[[KOREA1_CIDS[c] for c in line] for line in lines] for lines in pages], None, latin_lines)


def korean_tounicode_pdf(pages: list[list[str]], latin_lines: list[list[str]] | None = None) -> bytes:
    """Correctly tagged Korean text: every distinct character gets a CID and a ToUnicode entry."""
    chars = sorted({c for lines in pages for line in lines for c in line})
    cid = {c: i + 1 for i, c in enumerate(chars)}
    return cid_pdf([[[cid[c] for c in line] for line in lines] for lines in pages],
                   {v: k for k, v in cid.items()}, latin_lines)


# Helvetica advance widths (AFM, 1/1000 em) for the drop-cap capitals used below.
_HELV_CAP_WIDTH = {"A": 667, "B": 667, "C": 722}


def drop_cap_pdf(entries: list[tuple[str, str]], body_lines: list[str]) -> bytes:
    """English page whose headings start with a drop cap, like the PoC PDF's layout:
    a 26pt capital followed (gap ~9pt) by the rest of the word at 17pt, drawn with Tf 1 and a
    scaling text matrix (Tm) - nominal font size 1, effective size from the matrix.
    Extractors return the capital and the rest of the word as separate pieces."""
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    ops, y = [], 760
    for cap, rest in entries:
        x_rest = 50 + _HELV_CAP_WIDTH[cap] * 26 / 1000 + 9
        ops.append(b"BT /F1 1 Tf 26 0 0 26 50 %d Tm (%s) Tj ET" % (y, _escape(cap)))
        ops.append(b"BT /F1 1 Tf 17 0 0 17 %.2f %d Tm (%s) Tj ET" % (x_rest, y, _escape(rest)))
        y -= 50
    ops.append(b"BT /F1 11 Tf 14 TL 50 %d Td" % y)
    ops += [b"(%s) Tj T*" % _escape(line) for line in body_lines]
    ops.append(b"ET")
    return _doc([b"\n".join(ops)], b"<< /Font << /F1 3 0 R >> >>", [font])
