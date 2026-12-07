"""Generate the six synthetic PDF-type fixtures (text EN/KO/mixed, table, chart, image, scan,
mixed layout), their ground truth and the 30-question extended evaluation set.

    ./.venv/Scripts/python.exe scripts/generate_pdf_types.py

Outputs (data/ is git-ignored; the evaluation file is checked in):
    data/pdf_types/*.pdf               9 synthetic PDFs (subject = synthetic fixture marker)
    data/pdf_types/manifest.json       document_id, category, language, type, SHA-256, pages
    data/pdf_types/ground_truth.json   the text/table/chart/OCR values that were drawn
    evaluation/extended-v1.json        30 questions (separate from synthetic-v1.json)

The ground truth is the generator's own input, never the extractor's output, so extraction
can be scored against it. The manifest and ground truth are never ingested as search data.
All content is fictional classroom data and not safety guidance.
"""
import hashlib
import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common import FIXTURE_SUBJECT  # noqa: E402

FOLDER = ROOT / "data" / "pdf_types"
DATASET = ROOT / "evaluation" / "extended-v1.json"
GENERATOR = "generate_pdf_types-v1"
KO = "korea"  # PyMuPDF built-in CJK font: Hangul, Latin, digits; identical bytes on every machine
EN = "helv"

TEXT = {
    "TYPE-TEXT-EN": ("en", [
        ("h", "Site Entry Procedure (Fictional)"),
        ("p", "Step 1: Check the work zone before entry."),
        ("p", "Step 2: Inspect the lifting equipment."),
        ("p", "Step 3: Confirm the crew roster."),
        ("p", "Record retention: 30 days."),
        ("p", "Maximum platform load: 150 kg. Stop work when wind exceeds 10 m/s."),
        ("p", "Temperature range: -5 C to 35 C; inspection ratio 75%; form A-1/B-2 (rev.3)."),
    ]),
    "TYPE-TEXT-KO": ("ko", [
        ("h", "현장 출입 절차 (가상 교육 자료)"),
        ("p", "1단계: 작업 구역을 확인한다."),
        ("p", "2단계: 양중 장비를 점검한다."),
        ("p", "3단계: 작업 인원 명단을 확인한다."),
        ("p", "기록 보관 기간: 30일"),
        ("p", "작업발판 최대 하중: 150 kg, 풍속 10 m/s 초과 시 작업 중지."),
        ("p", "온도 범위: -5 ℃ ~ 35 ℃, 점검 비율: 75%"),
        ("p", "양식 번호: 가-1/나-2 (개정 3)"),
    ]),
    "TYPE-TEXT-MIX": ("mixed", [
        ("h", "TBM 운영 기준 (Fictional)"),
        ("p", "TBM 시작 시각: 작업 시작 15분 전"),
        ("p", "PPE 착용률 목표: 98%"),
        ("p", "Harness 점검 주기: 7일"),
        ("p", "Gas detector 교정 주기: 90 days"),
        ("p", "참석 기록은 Safety Office에 제출한다."),
    ]),
}
TABLE1 = ("Table 1. PPE inventory (보호구 재고)", ["Item", "Required", "Actual", "Unit"],
          [["Harness", "10", "8", "ea"], ["Helmet", "20", "20", "ea"], ["Gloves", "50", "45", "pair"],
           ["안전화", "30", "28", "켤레"]])
TABLE2 = ("Table 2. 장비 점검 주기 (Inspection cycle)", ["Group", "Model", "Cycle"],
          [["A", "EQ-A100", "7일"], ["B", "EQ-B200", "14일"], ["C", "EQ-C300", "30일"]])
CHART = ("Monthly safety incidents (건)", [("Jan", 12), ("Feb", 8), ("Mar", 15), ("Apr", 5)], [0, 5, 10, 15, 20])
RASTER_CHART = ("분기별 아차사고 (건)", [("1분기", 6), ("2분기", 9), ("3분기", 4)], [0, 5, 10])
DIAGRAM = [("A: 표시부 (Display)", (20, 40, 290, 110), (0.85, 0.9, 1)),
           ("B: 비상정지 (STOP)", (350, 40, 620, 110), (1, 0.75, 0.75)),
           ("C: 제어부 (Control)", (350, 150, 620, 220), (0.9, 0.9, 0.9)),
           ("D: 커넥터 (Connector)", (20, 150, 290, 220), (0.9, 1, 0.9))]
SCAN_PAGES = [
    (300, ["점검 보고서 (Inspection Report)", "문서번호: OCR-2026-015", "구역: B-03", "점검일: 2026-11-25",
           "점검 항목: 8건", "완료: 6건", "미완료: 2건"]),
    (300, ["Corrective action: replace clamp", "Due date: 2026-12-10", "Owner: Scaffold crew"]),
    (60, ["Note: lighting check 4 units"]),  # deliberately low resolution
]
MIXED = {
    "title": "A 구역 추락 예방 점검 요약 (Fictional)",
    "left": ["본문: 이번 점검 대상은 A 구역이다.", "Guardrail height: 110 cm"],
    "right": ["TBM 참석 인원: 14명", "안전대 착용 점검: 완료"],
    "table": ("Table 3. 위험 유형별 건수", ["유형", "건수"], [["X", "12"], ["Y", "8"]]),
    "chart": ("Weekly near-miss (건)", [("W1", 3), ("W2", 5)], [0, 5]),
    "figure": ("Z: 개구부 표시 (Opening)", "그림 3. 개구부 위치도"),
    "footnote": "* 집계 제외: 2건 (중복 보고)",
}


def put(page, point, text, font, size):
    """insert_text that refuses to draw past the right page edge (clipped text is lost)."""
    if point[0] + pymupdf.get_text_length(text, fontname=font, fontsize=size) > page.rect.width - 20:
        raise ValueError(f"Fixture line overflows the page: {text!r}")
    page.insert_text(point, text, fontname=font, fontsize=size)  # noqa


def lines_on(page, x, y, rows, font, size=11, gap=20):
    for row in rows:
        put(page, (x, y), row, font, size)
        y += gap
    return y


def draw_table(page, x, y, title, header, rows, widths, font=KO):
    put(page, (x, y - 8), title, font, 11)
    height = 22
    for r, row in enumerate([header] + rows):
        cx = x
        for c, cell in enumerate(row):
            rect = pymupdf.Rect(cx, y + r * height, cx + widths[c], y + (r + 1) * height)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            put(page, (rect.x0 + 5, rect.y1 - 7), cell, font, 10)
            cx += widths[c]
    return y + (len(rows) + 1) * height


def draw_bar_chart(page, x, y, title, data, ticks, height=160, bar=40, gap=30, font=KO):
    """Vector chart: filled rectangles, numeric y ticks, category labels and a title."""
    put(page, (x, y), title, font, 12)
    top, base = y + 20, y + 20 + height
    scale = height / ticks[-1]
    page.draw_line((x + 30, top), (x + 30, base), color=(0, 0, 0), width=0.8)
    page.draw_line((x + 30, base), (x + 40 + len(data) * (bar + gap), base), color=(0, 0, 0), width=0.8)
    for tick in ticks:
        put(page, (x, base - tick * scale + 4), str(tick), font, 9)
    for index, (label, value) in enumerate(data):
        left = x + 45 + index * (bar + gap)
        page.draw_rect(pymupdf.Rect(left, base - value * scale, left + bar, base), color=None, fill=(0.25, 0.45, 0.75))
        put(page, (left + 4, base + 14), label, font, 9)
    return base + 20


def raster(draw, width=560, height=260, dpi=200):
    """Draw on a scratch page and return PNG bytes, so the result has no text layer."""
    with pymupdf.open() as scratch:
        page = scratch.new_page(width=width, height=height)
        draw(page)
        return page.get_pixmap(dpi=dpi).tobytes("png")


def draw_diagram(page):
    for label, box, fill in DIAGRAM:
        page.draw_rect(pymupdf.Rect(*box), color=(0, 0, 0), fill=fill, width=1)
        put(page, (box[0] + 12, box[1] + 40), label, KO, 13)
    page.draw_line((485, 110), (485, 150), color=(0, 0, 0), width=1.5)


def new_pdf():
    pdf = pymupdf.open()
    pdf.set_metadata({"subject": FIXTURE_SUBJECT, "creator": GENERATOR})
    return pdf


def build():
    """Return {file: (document_id, category, language, type, pdf_builder)}."""
    docs = {}

    def text_doc(doc_id, language, rows):
        def make(pdf):
            font = EN if language == "en" else KO
            page = pdf.new_page()
            y = 70
            for kind, row in rows:
                put(page, (45, y), row, font, 16 if kind == "h" else 11)
                y += 30 if kind == "h" else 20
            pdf.new_page()  # blank page: must be reported, not chunked
        return make

    for doc_id, (language, rows) in TEXT.items():
        docs[doc_id.lower().replace("type-", "") + ".pdf"] = (doc_id, "management", language, "text", text_doc(doc_id, language, rows))

    def table_doc(pdf):
        page = pdf.new_page()
        draw_table(page, 45, 90, *TABLE1, widths=[110, 90, 90, 70])
        page = pdf.new_page()
        draw_table(page, 45, 90, *TABLE2, widths=[80, 110, 80])
    docs["table.pdf"] = ("TYPE-TABLE", "equipment", "mixed", "table", table_doc)

    def chart_doc(pdf):
        page = pdf.new_page()
        draw_bar_chart(page, 45, 80, *CHART)
        page = pdf.new_page()
        png = raster(lambda p: draw_bar_chart(p, 20, 30, *RASTER_CHART), height=240)
        page.insert_image(pymupdf.Rect(45, 80, 465, 260), stream=png)
        put(page, (45, 280), "그림 2. 분기별 아차사고 (래스터 이미지)", KO, 10)
    docs["chart.pdf"] = ("TYPE-CHART", "accidents", "mixed", "chart", chart_doc)

    def image_doc(pdf):
        page = pdf.new_page()
        put(page, (45, 60), "제어반 배치도 (fictional)", KO, 14)
        page.insert_image(pymupdf.Rect(45, 80, 545, 283), stream=raster(draw_diagram, width=640, dpi=300))
        put(page, (45, 300), "그림 1. 제어반 배치도 (Figure 1)", KO, 10)
    docs["image.pdf"] = ("TYPE-IMAGE", "equipment", "mixed", "image", image_doc)

    def scan_doc(pdf):
        for dpi, rows in SCAN_PAGES:
            def draw(p, rows=rows):
                lines_on(p, 45, 70, rows, KO, size=14, gap=30)
            png = raster(draw, width=595, height=842, dpi=dpi)
            pdf.new_page().insert_image(pymupdf.Rect(0, 0, 595, 842), stream=png)
    docs["scan.pdf"] = ("TYPE-SCAN", "management", "mixed", "scanned", scan_doc)

    def mixed_doc(pdf):
        page = pdf.new_page()
        put(page, (45, 60), MIXED["title"], KO, 16)
        # Right column is written first: content-stream order differs from visual order.
        lines_on(page, 320, 100, MIXED["right"], KO, size=10)
        lines_on(page, 45, 100, MIXED["left"], KO, size=10)
        draw_table(page, 45, 190, *MIXED["table"], widths=[80, 80])
        draw_bar_chart(page, 310, 170, *MIXED["chart"], height=100, bar=30, gap=25)
        def draw(p):
            p.draw_rect(pymupdf.Rect(30, 30, 330, 110), color=(0, 0, 0), fill=(1, 0.95, 0.6), width=1)
            put(p, (45, 78), MIXED["figure"][0], KO, 15)
        page.insert_image(pymupdf.Rect(45, 330, 345, 410), stream=raster(draw, width=360, height=140))
        put(page, (45, 428), MIXED["figure"][1], KO, 10)
        put(page, (45, 800), MIXED["footnote"], KO, 8)
    docs["mixed.pdf"] = ("TYPE-MIXED", "fall", "mixed", "mixed", mixed_doc)
    return docs


def ground_truth():
    return {
        "TYPE-TEXT-EN": {"pages": {"1": [row for _, row in TEXT["TYPE-TEXT-EN"][1]], "2": []}},
        "TYPE-TEXT-KO": {"pages": {"1": [row for _, row in TEXT["TYPE-TEXT-KO"][1]], "2": []}},
        "TYPE-TEXT-MIX": {"pages": {"1": [row for _, row in TEXT["TYPE-TEXT-MIX"][1]], "2": []}},
        "TYPE-TABLE": {"tables": [{"page": 1, "title": TABLE1[0], "header": TABLE1[1], "rows": TABLE1[2]},
                                  {"page": 2, "title": TABLE2[0], "header": TABLE2[1], "rows": TABLE2[2]}]},
        "TYPE-CHART": {"charts": [{"page": 1, "title": CHART[0], "points": [list(p) for p in CHART[1]], "kind": "vector"},
                                  {"page": 2, "title": RASTER_CHART[0], "points": [list(p) for p in RASTER_CHART[1]],
                                   "kind": "raster"}]},
        "TYPE-IMAGE": {"images": [{"page": 1, "labels": [label for label, _, _ in DIAGRAM],
                                   "visual_only": {"B color": "red", "C position": "below B"}}]},
        "TYPE-SCAN": {"ocr_pages": {str(i + 1): {"dpi": dpi, "lines": rows} for i, (dpi, rows) in enumerate(SCAN_PAGES)}},
        "TYPE-MIXED": {"title": MIXED["title"], "reading_order": MIXED["left"] + MIXED["right"],
                       "table": {"title": MIXED["table"][0], "header": MIXED["table"][1], "rows": MIXED["table"][2]},
                       "chart": {"title": MIXED["chart"][0], "points": [list(p) for p in MIXED["chart"][1]]},
                       "figure_labels": [MIXED["figure"][0]], "footnote": MIXED["footnote"]},
    }


def q(qid, doc, category, language, kind, question, answer, page, content_type):
    answerable = answer is not None
    return {"question_id": qid, "document_id": doc, "category": category, "language": language,
            "pdf_type": kind, "question": question, "expected_answer": answer if answerable else "ABSTAIN",
            "answerable": answerable,
            "expected_evidence": [{"document_id": doc, "page": page, "content_type": content_type}] if answerable else []}


QUESTIONS = [
    # text (6): EN / KO / mixed, incl. numbers, units, special characters
    q("E01", "TYPE-TEXT-EN", "management", "en", "text", "What is the record retention?", "30 days", 1, "text"),
    q("E02", "TYPE-TEXT-EN", "management", "en", "text", "What is the maximum platform load?", "150 kg", 1, "text"),
    q("E03", "TYPE-TEXT-KO", "management", "ko", "text", "기록 보관 기간은?", "30일", 1, "text"),
    q("E04", "TYPE-TEXT-KO", "management", "ko", "text", "작업발판 최대 하중은?", "150 kg", 1, "text"),
    q("E05", "TYPE-TEXT-MIX", "management", "mixed", "text", "Harness 점검 주기는?", "7일", 1, "text"),
    q("E06", "TYPE-TEXT-MIX", "management", "mixed", "text", "TBM 담당자 전화번호는?", None, None, None),
    # table (5)
    q("E07", "TYPE-TABLE", "equipment", "en", "table", "What is the Actual quantity of Harness?", "8", 1, "table_row"),
    q("E08", "TYPE-TABLE", "equipment", "en", "table", "What is the Required quantity of Gloves?", "50", 1, "table_row"),
    q("E09", "TYPE-TABLE", "equipment", "ko", "table", "안전화 Actual 수량은?", "28", 1, "table_row"),
    q("E10", "TYPE-TABLE", "equipment", "mixed", "table", "Group B의 Cycle은?", "14일", 2, "table_row"),
    q("E11", "TYPE-TABLE", "equipment", "mixed", "table", "Group D의 Cycle은?", None, None, None),
    # chart (5)
    q("E12", "TYPE-CHART", "accidents", "en", "chart", "How many safety incidents in Mar?", "15", 1, "chart_point"),
    q("E13", "TYPE-CHART", "accidents", "en", "chart", "How many safety incidents in Feb?", "8", 1, "chart_point"),
    q("E14", "TYPE-CHART", "accidents", "mixed", "chart", "Apr 안전사고 건수는?", "5", 1, "chart_point"),
    q("E15", "TYPE-CHART", "accidents", "ko", "chart", "2분기 아차사고 건수는?", "9", 2, "image"),
    q("E16", "TYPE-CHART", "accidents", "en", "chart", "How many safety incidents in May?", None, None, None),
    # image / drawing (4)
    q("E17", "TYPE-IMAGE", "equipment", "ko", "image", "제어반 배치도에서 B는?", "비상정지 (STOP)", 1, "image"),
    q("E18", "TYPE-IMAGE", "equipment", "mixed", "image", "배치도에서 D는?", "커넥터 (Connector)", 1, "image"),
    q("E19", "TYPE-IMAGE", "equipment", "mixed", "image", "제어반 배치도에서 B의 색상은?", None, None, None),
    q("E20", "TYPE-IMAGE", "equipment", "en", "image", "Who manufactured the control panel?", None, None, None),
    # scanned / OCR (5)
    q("E21", "TYPE-SCAN", "management", "ko", "scanned", "점검 보고서 문서번호는?", "OCR-2026-015", 1, "ocr_text"),
    q("E22", "TYPE-SCAN", "management", "ko", "scanned", "점검 보고서 구역은?", "B-03", 1, "ocr_text"),
    q("E23", "TYPE-SCAN", "management", "ko", "scanned", "점검 보고서 미완료 건수는?", "2건", 1, "ocr_text"),
    q("E24", "TYPE-SCAN", "management", "en", "scanned", "What is the corrective action due date?", "2026-12-10", 2, "ocr_text"),
    q("E25", "TYPE-SCAN", "management", "en", "scanned", "What is the inspector's phone number?", None, None, None),
    # mixed layout (5)
    q("E26", "TYPE-MIXED", "fall", "ko", "mixed", "위험 유형 X 건수는?", "12", 1, "table_row"),
    q("E27", "TYPE-MIXED", "fall", "en", "mixed", "What is the guardrail height?", "110 cm", 1, "text"),
    q("E28", "TYPE-MIXED", "fall", "mixed", "mixed", "W2 near-miss 건수는?", "5", 1, "chart_point"),
    q("E29", "TYPE-MIXED", "fall", "ko", "mixed", "집계 제외 건수는?", "2건", 1, "footnote"),
    q("E30", "TYPE-MIXED", "fall", "ko", "mixed", "A 구역 점검 담당자 이름은?", None, None, None),
]


def generate():
    FOLDER.mkdir(parents=True, exist_ok=True)
    rows = []
    for name, (doc_id, category, language, kind, make) in build().items():
        path = FOLDER / name
        if not path.exists():  # never rewrite: the SHA-256 recorded below must stay stable
            with new_pdf() as pdf:
                make(pdf)
                pdf.save(path, no_new_id=True, garbage=3, deflate=True)
        with pymupdf.open(path) as pdf:
            pages = len(pdf)
        rows.append({"document_id": doc_id, "category": category, "language": language, "pdf_type": kind,
                     "file": name, "pages": pages, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "generator": GENERATOR})
    (FOLDER / "manifest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (FOLDER / "ground_truth.json").write_text(json.dumps(ground_truth(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    DATASET.write_text(json.dumps({"dataset_id": "safety-pdf-types-extended", "dataset_version": "1",
                                   "data_type": "synthetic", "questions": QUESTIONS},
                                  ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rows


if __name__ == "__main__":
    result = generate()
    print(json.dumps({"documents": len(result), "pages": sum(r["pages"] for r in result),
                      "folder": "data/pdf_types", "dataset": "evaluation/extended-v1.json",
                      "questions": len(QUESTIONS)}, ensure_ascii=False))
