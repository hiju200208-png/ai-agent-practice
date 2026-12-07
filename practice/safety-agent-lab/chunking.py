"""Three chunking strategies over the same PDF, for a fair comparison.

* baseline  - Level 1: page text, whitespace collapsed, fixed 700/100 character windows
              (the original ``pipeline.chunk_pages``; unchanged so earlier results reproduce).
* improved  - Level 2: text layer only, structure-aware recursive chunking: heading sections,
              then paragraphs/lines, then sentences, then characters. Line breaks are kept.
* advanced  - Level 3: adaptive routing per element: text sections, one chunk per table row
              (header joined to every cell), one per chart data point, one per image (caption +
              OCR text + status), page OCR text with confidence, footnotes. Text that belongs to
              a table/chart/figure is stored once, inside that structure, not again as body text.
"""
import re

STRATEGIES = ("baseline", "improved", "advanced")
VERSION_TAGS = {"baseline": "page-char-v2", "improved": "structure-v1", "advanced": "adaptive-v1"}
SENTENCE = re.compile(r"(?<=[.!?。])\s+|(?<=다\.)\s*")


def _searchable(text):
    return bool(re.search(r"[^\W_]", text))


def _split_long(text, size, overlap):
    """Sentence split first; a sentence longer than size falls back to character windows."""
    pieces, current = [], ""
    for sentence in [s for s in SENTENCE.split(text) if s and s.strip()]:
        if len(sentence) > size:
            if current:
                pieces.append(current)
                current = ""
            step = size - overlap
            pieces.extend(sentence[i:i + size] for i in range(0, len(sentence), step) if sentence[i:i + size].strip())
            continue
        candidate = f"{current} {sentence}".strip()
        if len(candidate) > size and current:
            pieces.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def section_chunks(units, size, overlap):
    """units: [(kind, text)] in reading order. Headings open a section and prefix its chunks."""
    chunks, heading, lines = [], None, []

    def flush():
        if not lines:
            return
        prefix = f"[{heading}]\n" if heading else ""
        body = ""
        for line in lines:
            parts = _split_long(line, size - len(prefix), overlap) if len(line) > size - len(prefix) else [line]
            for part in parts:
                if body and len(prefix) + len(body) + 1 + len(part) > size:
                    chunks.append((prefix + body, heading))
                    body = part
                else:
                    body = f"{body}\n{part}" if body else part
        if body:
            chunks.append((prefix + body, heading))
        lines.clear()

    for kind, text in units:
        if kind == "heading":
            flush()
            heading = text
        else:
            lines.append(text)
    flush()
    if heading and not chunks:  # a heading alone still identifies the page
        chunks.append((heading, heading))
    return chunks


def _row(cells, header):
    return " | ".join(f"{h or f'col{i + 1}'}: {c}" for i, (h, c) in enumerate(zip(header, cells)))


def advanced_page(page, size, overlap):
    rows, units, unit_meta = [], [], []
    for element in page["elements"]:
        kind = element["type"]
        if kind in ("heading", "paragraph"):
            units.append((kind, element["text"]))
            unit_meta.append(element["bbox"])
        elif kind == "table":
            title = element["title"] or element["table_id"]
            for index, cells in enumerate(element["rows"]):
                rows.append(("table_row", f"{title} | {_row(cells, element['header'])}", {
                    "table_id": element["table_id"], "row_index": index, "header": element["header"],
                    "table_title": element["title"], "bbox": element["bbox"], "method": element["method"],
                    "merged_or_empty_cells": element["merged_or_empty_cells"]}))
        elif kind == "chart":
            title = element["title"] or element["chart_id"]
            for index, point in enumerate(element["points"]):
                rows.append(("chart_point", f"{title} | {point['label'] or f'bar{index + 1}'}: {point['value']}", {
                    "chart_id": element["chart_id"], "point_index": index, "unit": element["unit"],
                    "chart_title": element["title"], "bbox": point["bbox"], "method": element["method"],
                    "ticks": element["ticks"]}))
        elif kind == "image":
            result = element["ocr"]
            text = "\n".join(line["text"] for line in result["lines"])
            content = "\n".join(part for part in (
                f"Image {element['image_id']} (page {page['page']})", element["caption"] and f"Caption: {element['caption']}",
                text and f"OCR text:\n{text}") if part)
            rows.append(("image", content, {
                "image_id": element["image_id"], "bbox": element["bbox"], "pixels": element["pixels"],
                "caption": element["caption"], "ocr_status": result["status"], "ocr_engine": result["engine"],
                "ocr_mean_confidence": result["mean_confidence"],
                "low_confidence_lines": sum(line.get("low_confidence", False) for line in result["lines"]),
                "visual_description": element["visual_description"], "method": "ocr_on_image_region"}))
        elif kind == "ocr_text":
            result = element["ocr"]
            if result["lines"]:
                text = "\n".join(line["text"] for line in result["lines"])
                for part in _split_long(text, size, overlap) if len(text) > size else [text]:
                    rows.append(("ocr_text", part, {
                        "ocr_status": result["status"], "ocr_engine": result["engine"],
                        "ocr_mean_confidence": result["mean_confidence"],
                        "low_confidence_lines": [line["text"] for line in result["lines"] if line["low_confidence"]],
                        "method": "page_ocr", "review_required": result["status"] != "OK"}))
        elif kind == "footnote":
            rows.append(("footnote", f"Footnote (page {page['page']})\n{element['text']}", {
                "bbox": element["bbox"], "method": "footnote_block"}))
    sections = section_chunks(units, size, overlap)
    text_rows = [("text", text, {"heading_path": [heading] if heading else [], "method": "section_paragraph"})
                 for text, heading in sections]
    return text_rows + rows


def chunk_analysis(pages, strategy, size, overlap):
    """Return rows (page, chunk_index, content, content_type, metadata) for improved/advanced."""
    if strategy not in ("improved", "advanced"):
        raise ValueError("chunk_analysis handles improved and advanced only.")
    out = []
    for page in pages:
        if strategy == "improved":
            units = [("heading" if b["size"] >= _body_size(page) * 1.25 and len(b["text"]) <= 120 else "paragraph", b["text"])
                     for b in page["blocks"]]
            rows = [("text", text, {"heading_path": [heading] if heading else [], "method": "recursive_structure"})
                    for text, heading in section_chunks(units, size, overlap)]
        else:
            rows = advanced_page(page, size, overlap)
        index = 0
        for content_type, content, meta in rows:
            if _searchable(content):
                meta = dict(meta, page_type=page["page_type"])
                out.append((page["page"], index, content, content_type, meta))
                index += 1
    if not out:
        raise ValueError("No searchable text; check page types (scanned pages need OCR).")
    return out


def _body_size(page):
    sizes = sorted(b["size"] for b in page["blocks"])
    return sizes[len(sizes) // 2] if sizes else 0
