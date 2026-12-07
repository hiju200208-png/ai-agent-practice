"""Chapter 15 FIX-04..09: PDF types, adaptive chunking, reader, limits, registry, batched ingest."""
import asyncio
import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pymupdf

import agent
import chunking
import common
import extraction
import pipeline
import reader


def table_pdf():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((45, 82), "Table 1. PPE inventory", fontsize=11)
    rows = [["Item", "Required", "Actual"], ["Harness", "10", "8"], ["Helmet", "20", "20"]]
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            rect = pymupdf.Rect(45 + c * 90, 90 + r * 22, 135 + c * 90, 112 + r * 22)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 5, rect.y1 - 7), cell, fontsize=10)
    return doc


def chart_pdf():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((45, 80), "Monthly incidents (cases)", fontsize=12)
    base, scale = 260, 8
    for tick in (0, 10, 20):
        page.insert_text((45, base - tick * scale + 4), str(tick), fontsize=9)
    for i, (label, value) in enumerate((("Jan", 12), ("Feb", 8), ("Mar", 15))):
        left = 90 + i * 70
        page.draw_rect(pymupdf.Rect(left, base - value * scale, left + 40, base), color=None, fill=(0.2, 0.4, 0.7))
        page.insert_text((left + 4, base + 14), label, fontsize=9)
    return doc


class ExtractionTests(unittest.TestCase):
    def test_table_rows_keep_header_and_cells(self):
        with table_pdf() as doc:
            page = extraction.analyze_page(doc[0], run_ocr=False)
        table = next(e for e in page["elements"] if e["type"] == "table")
        self.assertEqual((table["n_rows"], table["n_cols"], table["data_cells"]), (3, 3, 6))
        self.assertEqual(table["rows"][0], ["Harness", "10", "8"])
        self.assertEqual(table["title"], "Table 1. PPE inventory")
        rows = chunking.advanced_page(page, 700, 100)
        self.assertIn(("table_row", "Table 1. PPE inventory | Item: Harness | Required: 10 | Actual: 8"),
                      [(kind, text) for kind, text, _ in rows])
        # Table text is stored once, inside the table structure, not again as body text.
        self.assertFalse([text for kind, text, _ in rows if kind == "text" and "Harness" in text])

    def test_vector_bar_values_come_from_axis_scale(self):
        with chart_pdf() as doc:
            page = extraction.analyze_page(doc[0], run_ocr=False)
        chart = next(e for e in page["elements"] if e["type"] == "chart")
        self.assertEqual([(p["label"], p["value"]) for p in chart["points"]], [("Jan", 12), ("Feb", 8), ("Mar", 15)])
        self.assertEqual((chart["title"], chart["unit"]), ("Monthly incidents (cases)", "cases"))

    def test_scanned_page_reports_ocr_status_instead_of_empty_text(self):
        with pymupdf.open() as scratch:
            src = scratch.new_page()
            src.insert_text((45, 70), "Scanned line 42", fontsize=16)
            png = src.get_pixmap(dpi=150).tobytes("png")
        with pymupdf.open() as doc:
            doc.new_page().insert_image(pymupdf.Rect(0, 0, 595, 842), stream=png)
            doc.new_page()
            with patch.dict(os.environ, {"LAB_OCR": "off"}):
                scanned = extraction.analyze_page(doc[0])
                blank = extraction.analyze_page(doc[1])
        self.assertEqual(scanned["page_type"], "scanned")
        self.assertEqual(scanned["elements"][0]["ocr"]["status"], "UNAVAILABLE")
        self.assertEqual(blank["page_type"], "blank")

    def test_two_column_reading_order(self):
        blocks = [{"bbox": [320, 100, 500, 112], "text": "R1"}, {"bbox": [45, 100, 250, 112], "text": "L1"},
                  {"bbox": [45, 120, 250, 132], "text": "L2"}, {"bbox": [45, 60, 560, 75], "text": "Title"}]
        ordered = [b["text"] for b in extraction.reading_order(blocks, 595)]
        self.assertEqual(ordered, ["Title", "L1", "L2", "R1"])


class ChunkingTests(unittest.TestCase):
    def test_sections_keep_heading_and_size(self):
        units = [("heading", "Procedure"), ("paragraph", "Step one. " * 40), ("paragraph", "Records: 30 days")]
        chunks = chunking.section_chunks(units, 200, 20)
        self.assertTrue(all(len(text) <= 200 for text, _ in chunks))
        self.assertTrue(all(text.startswith("[Procedure]") for text, _ in chunks))
        self.assertIn("Records: 30 days", chunks[-1][0])

    def test_processing_versions(self):
        with patch.dict(os.environ, {"LAB_MODE": "OFFLINE", "LAB_CHUNKING": "baseline"}):
            self.assertEqual(common.processing_version(), "OFFLINE:page-char-v2:700:100:hash-v1:1536")
        with patch.dict(os.environ, {"LAB_MODE": "OFFLINE", "LAB_CHUNKING": "improved"}):
            self.assertIn(":structure-v1:", common.processing_version())
        with patch.dict(os.environ, {"LAB_MODE": "OFFLINE", "LAB_CHUNKING": "advanced", "LAB_OCR": "off"}):
            self.assertIn(":adaptive-v1+ocr-none:", common.processing_version())
        with patch.dict(os.environ, {"LAB_CHUNKING": "semantic"}), self.assertRaises(ValueError):
            common.chunking_strategy()

    def test_ocr_preprocessing_is_part_of_processing_version(self):
        import ocr
        env = {"LAB_MODE": "OFFLINE", "LAB_CHUNKING": "advanced", "LAB_OCR": "rapidocr"}
        with patch.object(ocr, "engine_name", return_value="rapidocr"):
            with patch.dict(os.environ, env):
                os.environ.pop("LAB_OCR_PAD", None); os.environ.pop("LAB_OCR_UNCLIP", None)
                self.assertIn("+ocr-rapidocr-pad40-unclip1.8:", common.processing_version())
            with patch.dict(os.environ, dict(env, LAB_OCR_PAD="0", LAB_OCR_UNCLIP="1.6")):
                self.assertIn("+ocr-rapidocr:", common.processing_version())
            with patch.dict(os.environ, dict(env, LAB_OCR_PAD="500")), self.assertRaises(ValueError):
                common.processing_version()

    def test_korean_hash_model_matches_particle_forms(self):
        cos = lambda a, b: sum(x * y for x, y in zip(a, b))  # noqa: E731
        q, d = "배치도에서 D는", "제어반 배치도 (fictional)"
        self.assertEqual(cos(common.offline_vector(q, "hash-v1"), common.offline_vector(d, "hash-v1")), 0)
        self.assertGreater(cos(common.offline_vector(q, "hash-ko-v1"), common.offline_vector(d, "hash-ko-v1")), 0)


class ReaderTests(unittest.TestCase):
    ROW = {"content_type": "table_row", "content": "Table 1. PPE | Item: Harness | Required: 10 | Actual: 8"}

    def test_table_row_needs_entity_and_field(self):
        self.assertEqual(reader.read("What is the Actual quantity of Harness?", self.ROW), "8")
        self.assertEqual(reader.read("What is the Required quantity of Harness?", self.ROW), "10")
        self.assertIsNone(reader.read("What is the Actual quantity of Helmet?", self.ROW))

    def test_flat_table_text_is_not_readable(self):
        flat = {"content_type": "text", "content": "Table 1. PPE Item Required Actual Harness 10 8"}
        self.assertIsNone(reader.read("What is the Actual quantity of Harness?", flat))

    def test_unmatched_content_word_abstains(self):
        hit = {"content": "OCR text:\nB: 비상정지 (STOP)\nCaption: 제어반 배치도"}
        self.assertEqual(reader.read("제어반 배치도에서 B는?", hit), "비상정지 (STOP)")
        self.assertIsNone(reader.read("제어반 배치도에서 B의 색상은?", hit))

    def test_head_field_and_number_note(self):
        hit = {"content": "Corrective action: replace clamp\nDue date: 2026-12-10"}
        self.assertEqual(reader.read("What is the corrective action due date?", hit), "2026-12-10")
        note = {"content": "Footnote (page 1)\n* 집계 제외: 2건 (중복 보고)"}
        self.assertEqual(reader.read("집계 제외 건수는?", note), "2건")
        self.assertFalse(reader.matches("2 026-12-10", "2026-12-10"))


class OcrAnswerPolicyTests(unittest.TestCase):
    """R1: OCR segmentation artefacts must not become answers; text-layer evidence is untouched."""

    def hit(self, content, kind="ocr_text", low=None, **extra):
        return dict({"content": content, "content_type": kind, "document_id": "D", "page": 1,
                     "metadata": {"low_confidence_lines": low if low is not None else []}}, **extra)

    def test_split_values_from_ocr_are_withheld(self):
        for content, question, reason in (
            ("Due dat e: 20 26-12-1 0", "What is the corrective action due date?", "ocr_digit_split"),
            ("구역: B -03", "점검 보고서 구역은?", "ocr_code_split"),
            ("B: 비상정지 (ST OP)", "제어반 배치도에서 B는?", "ocr_word_fragment"),
        ):
            with self.subTest(content=content):
                review = {}
                hits = [self.hit(content + "\n점검 보고서 제어반 배치도 corrective action")]
                self.assertEqual(reader.answer(question, hits, review), (None, None, None))
                self.assertEqual(review["withheld"][0]["reason"], reason)

    def test_clean_ocr_values_and_text_layer_still_answer(self):
        self.assertEqual(reader.answer("점검 보고서 문서번호는?", [self.hit("점검 보고서\n문서번호:OCR-2026-015")])[0], "OCR-2026-015")
        self.assertEqual(reader.answer("점검 보고서 구역은?", [self.hit("점검 보고서\n구역: B -03", kind="text")])[0], "B -03")
        self.assertEqual(reader.answer("Who is the owner?", [self.hit("Owner: Scaffold crew")])[0], "Scaffold crew")

    def test_low_confidence_source_line_is_withheld_and_next_hit_used(self):
        review = {}
        hits = [self.hit("점검 보고서\n완료: 6건", low=["완료: 6건"]), self.hit("점검 보고서 완료: 6건", kind="text", page=2)]
        value, hit, rank = reader.answer("점검 보고서 완료 건수는?", hits, review)
        self.assertEqual((value, hit["page"], rank), ("6건", 2, 2))
        self.assertEqual(review["withheld"][0]["reason"], "ocr_low_confidence_line")

    def test_policy_off_restores_previous_behaviour(self):
        with patch.dict(os.environ, {"LAB_OCR_ANSWER_POLICY": "off"}):
            self.assertEqual(reader.answer("점검 보고서 구역은?", [self.hit("점검 보고서\n구역: B -03")])[0], "B -03")
        with patch.dict(os.environ, {"LAB_OCR_ANSWER_POLICY": "maybe"}), self.assertRaises(ValueError):
            reader.ocr_policy()


class LimitAndRegistryTests(unittest.TestCase):
    def test_limit_profiles_never_unlimited(self):
        with patch.dict(os.environ, {"LAB_LIMIT_PROFILE": "classroom"}):
            self.assertEqual((common.limits()["max_bytes"], common.limits()["max_pages"]), (10 * 2 ** 20, 80))
        with patch.dict(os.environ, {"LAB_LIMIT_PROFILE": "large", "LAB_TIME_LIMIT_SECONDS": "5"}):
            self.assertEqual((common.limits()["max_pages"], common.limits()["time_limit"]), (200, 5))
        with patch.dict(os.environ, {"LAB_LIMIT_PROFILE": "large", "LAB_TIME_LIMIT_SECONDS": "100000"}):
            with self.assertRaises(ValueError):
                common.limits()
        with patch.dict(os.environ, {"LAB_LIMIT_PROFILE": "unlimited"}), self.assertRaises(ValueError):
            common.limits()

    def test_registry_accepts_only_registered_sha(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"LAB_DATA_DIR": folder}):
            with pymupdf.open() as doc:
                doc.new_page().insert_text((50, 50), "Instructor drawn synthetic table")
                raw = doc.tobytes()
            with self.assertRaises(ValueError):
                pipeline.parse_pdf(raw)
            entry = {"sha256": sha256(raw).hexdigest(), "registered_by": "instructor", "confirmed_synthetic": True}
            (Path(folder) / "synthetic-registry.json").write_text(json.dumps({"documents": [entry]}), encoding="utf-8")
            self.assertEqual(len(pipeline.parse_pdf(raw)), 1)
            with self.assertRaises(ValueError):  # any change to the bytes voids the registration
                pipeline.parse_pdf(raw + b"\n%changed")
            unconfirmed = dict(entry, confirmed_synthetic=False)
            (Path(folder) / "synthetic-registry.json").write_text(json.dumps({"documents": [unconfirmed]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                pipeline.parse_pdf(raw)


class RoutedAgentTests(unittest.TestCase):
    def setUp(self):
        for name in ("require_offline", "reserve_usage", "record_usage", "usage", "db"):
            patcher = patch.object(agent, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        agent.usage.return_value = {}

    def test_routed_question_uses_reader_and_cites_hit(self):
        hit = {"document_id": "TYPE-TABLE", "version": 7, "page": 1, "category": "equipment", "score": 0.3,
               "content_type": "table_row", "content": "PPE | Item: Harness | Required: 10 | Actual: 8"}
        with patch.object(agent, "search_tools", AsyncMock(return_value=[hit])) as search:
            result = asyncio.run(agent.run("What is the Actual quantity of Harness?", "improved", ["equipment"]))
        self.assertEqual(search.await_args.args[0], ["equipment"])
        self.assertEqual((result["answer"], result["abstained"]), ("8", False))
        self.assertEqual(result["citations"], [{"document_id": "TYPE-TABLE", "version": 7, "page": 1}])
        self.assertEqual(result["evidence_review"]["source"], "table_row")

    def test_routed_ocr_split_value_abstains_with_reason(self):
        hit = {"document_id": "TYPE-SCAN", "version": 3, "page": 1, "category": "management", "score": 0.3,
               "content_type": "ocr_text", "content": "점검 보고서\n구역: B -03", "metadata": {"low_confidence_lines": []}}
        with patch.object(agent, "search_tools", AsyncMock(return_value=[hit])):
            result = asyncio.run(agent.run("점검 보고서 구역은?", "improved", ["management"]))
        self.assertTrue(result["abstained"])
        self.assertEqual(result["abstain_reason"], "ocr_value_unverified")
        self.assertEqual(result["evidence_review"]["withheld"][0]["value"], "B -03")

    def test_unrouted_question_still_does_not_search(self):
        with patch.object(agent, "search_tools", AsyncMock()) as search:
            result = asyncio.run(agent.run("What is the Actual quantity of Harness?"))
        search.assert_not_awaited()
        self.assertTrue(result["abstained"])

    def test_invalid_categories_rejected(self):
        with self.assertRaises(ValueError):
            asyncio.run(agent.run("x", "improved", ["unknown"]))


@unittest.skipUnless(os.getenv("SAFETY_TEST_DB") == "1", "isolated starter DB explicitly required")
class PdfTypeDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        env = patch.dict(os.environ, {"LAB_DATA_DIR": str(self.root), "LAB_MODE": "OFFLINE"})
        env.start()
        self.addCleanup(env.stop)

    def save(self, doc, name):
        doc.set_metadata({"subject": common.FIXTURE_SUBJECT})
        path = self.root / name
        doc.save(path)
        doc.close()
        return path, sha256(path.read_bytes()).hexdigest()

    def cleanup(self, doc_id):
        with common.db() as connection:
            connection.execute("UPDATE documents SET active_version=NULL WHERE id=%s", (doc_id,))
            ids = [r["id"] for r in connection.execute("SELECT id FROM versions WHERE document_id=%s", (doc_id,))]
            connection.execute("DELETE FROM chunks WHERE version_id = ANY(%s)", (ids,))
            connection.execute("DELETE FROM pages WHERE version_id = ANY(%s)", (ids,))
            connection.execute("DELETE FROM versions WHERE document_id=%s", (doc_id,))
            connection.execute("DELETE FROM pipeline_runs WHERE document_id=%s", (doc_id,))
            connection.execute("DELETE FROM documents WHERE id=%s", (doc_id,))

    def test_advanced_ingest_stores_types_and_search_returns_them(self):
        from uuid import uuid4

        from retrieval import search

        doc_id = "tp-table-" + uuid4().hex[:8]
        self.addCleanup(self.cleanup, doc_id)
        path, digest = self.save(table_pdf(), "table.pdf")
        with patch.dict(os.environ, {"LAB_CHUNKING": "advanced", "LAB_OCR": "off"}):
            result = pipeline.ingest(doc_id, "equipment", "Synthetic", "fixture://t", path, digest)
            self.assertEqual(result["content_types"], {"table_row": 2})
            hits = search("equipment", "Harness Actual", 3)
        top = next(h for h in hits if h["document_id"] == doc_id)
        self.assertEqual((top["content_type"], top["chunking_strategy"]), ("table_row", "advanced"))
        self.assertEqual(top["metadata"]["header"], ["Item", "Required", "Actual"])

    def test_batched_failure_keeps_partial_version_inactive_then_resumes(self):
        from uuid import uuid4

        doc_id = "tp-big-" + uuid4().hex[:8]
        self.addCleanup(self.cleanup, doc_id)
        pdf = pymupdf.open()
        for n in range(1, 46):
            pdf.new_page().insert_text((50, 60), f"Large synthetic page {n} code L-{n}")
        path, digest = self.save(pdf, "big.pdf")
        add = lambda: pipeline.ingest(doc_id, "management", "Synthetic", "fixture://b", path, digest)  # noqa: E731
        with patch.dict(os.environ, {"LAB_LIMIT_PROFILE": "large", "LAB_FAIL_AFTER_PAGE": "20"}):
            with self.assertRaises(RuntimeError):
                add()
        with common.db() as connection:
            version = connection.execute("SELECT * FROM versions WHERE document_id=%s", (doc_id,)).fetchone()
            pages = connection.execute("SELECT max(page) AS p FROM chunks WHERE version_id=%s", (version["id"],)).fetchone()["p"]
            active = connection.execute("SELECT active_version FROM documents WHERE id=%s", (doc_id,)).fetchone()["active_version"]
        self.assertEqual((version["status"], version["pages_done"], pages, active), ("FAILED", 20, 20, None))
        with patch.dict(os.environ, {"LAB_LIMIT_PROFILE": "large"}):
            with self.assertRaises(common.Conflict):
                pipeline.activate_version(doc_id, version["id"])
            result = add()
            self.assertEqual((result["status"], result["resumed_from_page"], result["chunks"]), ("SUCCESS", 21, 45))
            self.assertEqual(add()["status"], "SKIPPED")
        with common.db() as connection:
            active = connection.execute("SELECT active_version FROM documents WHERE id=%s", (doc_id,)).fetchone()["active_version"]
        self.assertEqual(active, version["id"])


if __name__ == "__main__":
    unittest.main()
