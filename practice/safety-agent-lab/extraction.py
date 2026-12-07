"""Page structure analysis for six PDF content types (text, table, chart, image, scan, mixed).

Everything here is local and deterministic except OCR, whose engine and confidence are
recorded. What is *not* implemented is reported, never guessed:

* tables: ruled tables found by PyMuPDF ``find_tables``; merged cells are kept as empty
  cells (``merged_or_empty_cells``) and never filled in.
* charts: vector bar charts only (filled rectangles on a common baseline with numeric axis
  ticks). Raster charts are images; their values are not read (status ``RASTER_NOT_PARSED``).
* images: position, size, OCR text and caption. OCR does not describe shapes, colours or
  spatial relations; that needs an approved vision model (HOLD).
* scanned pages: page-level OCR with per-line confidence.
"""
import re
from statistics import median

import ocr

EXTRACTOR_VERSION = "extract-v1"
NUMBER = re.compile(r"^-?\d+(?:[.,]\d+)?$")
CAPTION = re.compile(r"^(figure|fig\.|그림|image|도면)\s*\d*", re.IGNORECASE)


def _rect(values):
    return [round(float(v), 1) for v in values]


def _inside(bbox, region, margin=2.0):
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return region[0] - margin <= cx <= region[2] + margin and region[1] - margin <= cy <= region[3] + margin


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def text_blocks(page):
    """Text blocks with font size, in visual reading order (two-column aware)."""
    blocks = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        lines, sizes = [], []
        for line in block["lines"]:
            spans = [span for span in line["spans"] if span["text"].strip()]
            if spans:
                lines.append(_clean("".join(span["text"] for span in line["spans"])))
                sizes.extend(span["size"] for span in spans)
        if lines:
            blocks.append({"bbox": _rect(block["bbox"]), "text": " ".join(lines), "lines": lines,
                           "size": round(max(sizes), 1)})
    return reading_order(blocks, page.rect.width)


def reading_order(blocks, width):
    """Full-width blocks split the page into bands; inside a band read left column, then right."""
    middle = width / 2
    def side(block):
        x0, _, x1, _ = block["bbox"]
        if x0 < middle - 5 < middle + 5 < x1 and x1 - x0 > width * 0.55:
            return None  # spans both columns (title, wide paragraph)
        return 0 if x0 < middle - 5 else 1
    ordered, band = [], []
    for block in sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0])):
        if side(block) is None:
            ordered.extend(sorted(band, key=lambda b: (side(b), b["bbox"][1])))
            band = []
            ordered.append(block)
        else:
            band.append(block)
    ordered.extend(sorted(band, key=lambda b: (side(b), b["bbox"][1])))
    columns = {side(b) for b in blocks} >= {0, 1}
    for index, block in enumerate(ordered):
        block["order"] = index
    return ordered if not columns else [dict(b, two_column=True) for b in ordered]


def _title_above(region, blocks, used, limit=40):
    above = [b for b in blocks if id(b) not in used and b["bbox"][3] <= region[1] + 1 and region[1] - b["bbox"][3] <= limit
             and b["bbox"][0] < region[2] and b["bbox"][2] > region[0]]
    if not above:
        return None, None
    best = max(above, key=lambda b: b["bbox"][3])
    return best, best["text"]


def find_tables(page, blocks, used):
    tables = []
    try:
        found = page.find_tables().tables
    except Exception:  # Unusual drawings: report no table instead of failing the page.
        found = []
    for index, table in enumerate(found, 1):
        rows = [[_clean(cell) if cell is not None else "" for cell in row] for row in table.extract()]
        rows = [row for row in rows if any(row)]
        if len(rows) < 2:
            continue
        bbox = _rect(table.bbox)
        for block in blocks:
            if _inside(block["bbox"], bbox):
                used.add(id(block))
        title_block, title = _title_above(bbox, blocks, used)
        if title_block is not None:
            used.add(id(title_block))
        empty = sum(cell == "" for row in rows[1:] for cell in row)
        tables.append({"type": "table", "table_id": f"p{page.number + 1}-t{index}", "bbox": bbox, "title": title,
                       "header": rows[0], "rows": rows[1:], "n_rows": len(rows), "n_cols": len(rows[0]),
                       "data_cells": sum(len(row) for row in rows[1:]), "merged_or_empty_cells": empty,
                       "method": "pymupdf.find_tables"})
    return tables


def find_bar_charts(page, blocks, used):
    """Vector bar chart: >=2 filled rectangles sharing a bottom edge + >=2 numeric y-axis ticks.

    Ticks and category labels are read at word level (labels on one line form one text block).
    Bar values come from the bar top mapped through the tick scale, not from printed numbers.
    """
    bars = []
    for drawing in page.get_drawings():
        fill = drawing.get("fill")
        if fill is None or min(fill) > 0.95:  # no fill or white background
            continue
        for item in drawing["items"]:
            if item[0] == "re":
                rect = item[1]
                if 2 < rect.width < page.rect.width * 0.4 and rect.height > 1:
                    bars.append(_rect(rect))
    groups = {}
    for bar in bars:
        groups.setdefault(round(bar[3]), []).append(bar)
    words = [(_rect(w[:4]), w[4]) for w in page.get_text("words")]
    charts = []
    for index, (base, group) in enumerate(sorted(groups.items()), 1):
        if len(group) < 2:
            continue
        group.sort(key=lambda b: b[0])
        left, top = group[0][0], min(b[1] for b in group)
        span = base - top
        ticks = [(box, text) for box, text in words if NUMBER.match(text) and box[2] <= left + 1
                 and left - box[2] <= 60 and top - span <= (box[1] + box[3]) / 2 <= base + 10]
        if len(ticks) < 2:
            continue
        points = sorted(((float(text.replace(",", "")), (box[1] + box[3]) / 2) for box, text in ticks), key=lambda p: p[1])
        (v1, y1), (v2, y2) = points[0], points[-1]
        if y1 == y2:
            continue
        slope = (v2 - v1) / (y2 - y1)
        boxes = [b for b in group] + [box for box, _ in ticks]
        data = []
        for bar in group:
            label = [text for box, text in words if base - 1 <= box[1] <= base + 25
                     and bar[0] - 8 <= (box[0] + box[2]) / 2 <= bar[2] + 8]
            label_boxes = [box for box, text in words if base - 1 <= box[1] <= base + 25
                           and bar[0] - 8 <= (box[0] + box[2]) / 2 <= bar[2] + 8]
            boxes.extend(label_boxes)
            value = v1 + (bar[1] - y1) * slope
            value = int(round(value)) if abs(value - round(value)) < 0.15 else round(value, 2)
            # A number printed just above the bar is a value label: keep it as a cross-check.
            printed = [(box, text) for box, text in words if NUMBER.match(text) and 0 <= bar[1] - box[3] <= 18
                       and bar[0] - 4 <= (box[0] + box[2]) / 2 <= bar[2] + 4]
            point = {"label": " ".join(label) or None, "value": value, "bbox": bar}
            if printed:
                boxes.append(printed[0][0])
                point["printed_label"] = printed[0][1]
                point["label_agrees"] = float(printed[0][1].replace(",", "")) == float(value)
            data.append(point)
        region = _union(boxes)
        for block in blocks:
            if _inside(block["bbox"], region):
                used.add(id(block))
        title_block, title = _title_above(region, blocks, used, 60)
        if title_block is None:  # titles are often set farther above; accept the nearest larger text
            sizes = sorted(b["size"] for b in blocks)
            body = sizes[len(sizes) // 2] if sizes else 0
            title_block, title = _title_above(region, [b for b in blocks if b["size"] > body], used, 150)
        if title_block is not None:
            used.add(id(title_block))
        found = re.search(r"\(([^()]{1,20})\)", title or "")
        charts.append({"type": "chart", "chart_id": f"p{page.number + 1}-c{index}", "bbox": region, "title": title,
                       "unit": found.group(1) if found else None, "points": data,
                       "ticks": sorted(v for v, _ in points), "method": "vector_bar_coordinates"})
    return charts


def find_images(page, blocks, used):
    images = []
    area = page.rect.width * page.rect.height
    for index, info in enumerate(page.get_image_info(xrefs=True), 1):
        bbox = _rect(info["bbox"])
        coverage = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) / area
        if coverage < 0.005:
            continue
        caption = next((b for b in blocks if id(b) not in used and CAPTION.match(b["text"])
                        and 0 <= b["bbox"][1] - bbox[3] <= 40), None)
        if caption is not None:
            used.add(id(caption))
        images.append({"type": "image", "image_id": f"p{page.number + 1}-i{index}", "bbox": bbox,
                       "xref": info.get("xref"), "pixels": [info.get("width"), info.get("height")],
                       "page_coverage": round(coverage, 3), "caption": caption["text"] if caption else None,
                       "visual_description": "NOT_ANALYZED (requires an approved vision model)",
                       "ocr": {"status": "SKIPPED", "engine": "none", "lines": [], "mean_confidence": None}})
    return images


def _ocr_region(page, clip=None):
    return ocr.ocr_png(page.get_pixmap(clip=clip, dpi=ocr.OCR_DPI).tobytes("png"))


def analyze_page(page, *, run_ocr=True):
    """Return the page's raw text, type and structured elements (JSON-serialisable)."""
    raw = page.get_text()
    blocks = text_blocks(page)
    used = set()
    tables = find_tables(page, blocks, used)
    charts = find_bar_charts(page, blocks, used)
    images = find_images(page, blocks, used)
    chars = len(raw.strip())
    coverage = sum(image["page_coverage"] for image in images)
    if chars < 20 and coverage >= 0.5:
        page_type = "scanned"
    elif chars == 0 and not images:
        page_type = "blank"
    elif chars < 20 and not images:
        page_type = "low_text"
    elif chars < 20:
        page_type = "image_only"  # figure without a text layer: OCR/vision needed for its content
    else:
        page_type = "text"
    elements = []
    if page_type == "scanned":
        result = _ocr_region(page) if run_ocr else {"status": "SKIPPED", "engine": "none", "lines": [], "mean_confidence": None}
        elements.append({"type": "ocr_text", "bbox": _rect(page.rect), "ocr": result, "order": -1})
        images = []
    elif run_ocr:
        for image in images:
            image["ocr"] = _ocr_region(page, image["bbox"])
    sizes = [b["size"] for b in blocks]
    body = median(sizes) if sizes else 0
    for block in blocks:
        if id(block) in used:
            continue
        if block["size"] >= body * 1.25 and len(block["text"]) <= 120:
            kind = "heading"
        elif block["bbox"][1] >= page.rect.height * 0.85 and block["size"] < body:
            kind = "footnote"
        else:
            kind = "paragraph"
        elements.append({"type": kind, "text": block["text"], "bbox": block["bbox"], "order": block["order"],
                         "size": block["size"]})
    # Structured elements go before the first text block that starts below them.
    for element in tables + charts + images:
        below = [b["order"] for b in blocks if b["bbox"][1] >= element["bbox"][1] - 1]
        element["order"] = (min(below) - 0.5) if below else len(blocks) + element["bbox"][1] / 10_000
        elements.append(element)
    elements.sort(key=lambda e: e["order"])
    types = sorted({e["type"] for e in elements})
    return {"page": page.number + 1, "raw_text": raw, "page_type": page_type, "chars": chars,
            "two_column": any(b.get("two_column") for b in blocks), "content_types": types,
            "elements": elements, "blocks": [{k: b[k] for k in ("text", "bbox", "size", "order")} for b in blocks]}


def summarize(pages):
    """Document-level type: the content kinds found across pages."""
    kinds = set()
    for page in pages:
        kinds.update(t for t in page["content_types"] if t in ("table", "chart", "image", "ocr_text"))
        if page["page_type"] == "scanned":
            kinds.add("scanned")
    text = any(t in ("paragraph", "heading") for page in pages for t in page["content_types"])
    structured = kinds - {"ocr_text"}
    # One structured kind (with or without body text) names the type; several make it mixed.
    doc_type = "text" if not structured else (next(iter(structured)) if len(structured) == 1 else "mixed")
    return {"document_type": doc_type, "content_kinds": sorted(kinds | ({"text"} if text else set())),
            "page_types": {str(p["page"]): p["page_type"] for p in pages},
            "ocr_engine": ocr.engine_name(), "extractor": EXTRACTOR_VERSION}
