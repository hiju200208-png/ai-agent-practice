import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pymupdf

import common
import pipeline
import retrieval


class OfflineControls(unittest.TestCase):
    def test_modes_fail_closed(self):
        for mode in ("REAL_DATA", "LIVE", "unsafe"):
            with self.subTest(mode=mode), patch.dict(os.environ, {"LAB_MODE": mode}):
                with self.assertRaises(common.ModeBlocked):
                    common.require_offline()

    def test_embeddings_are_deterministic_and_model_specific(self):
        text = "synthetic fall 모의 문서"
        one = common.offline_vector(text, "hash-v1")
        self.assertEqual(one, common.offline_vector(text, "hash-v1"))
        self.assertNotEqual(one, common.offline_vector(text, "hash-v2"))
        self.assertEqual(len(one), 1536)
        self.assertAlmostEqual(sum(value * value for value in one), 1.0)

    def test_chunk_profile_changes_output(self):
        fixture = [{"page": 1, "raw_text": "alpha " * 120}]
        self.assertNotEqual(pipeline.chunk_pages(fixture, 700, 100), pipeline.chunk_pages(fixture, 300, 50))

    def test_unapproved_pdf_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "registered"
            root.mkdir()
            pdf = Path(directory) / "outside.pdf"
            pdf.touch()
            with self.assertRaises(ValueError):
                pipeline.read_source(pdf, root)

    def test_fixture_metadata_is_required(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "Synthetic training text")
            contents = doc.tobytes()
        with self.assertRaises(ValueError):
            pipeline.parse_pdf(contents)


@unittest.skipUnless(os.getenv("SAFETY_TEST_DB") == "1", "isolated starter DB explicitly required")
class DatabaseRaceTests(unittest.TestCase):
    def setUp(self):
        self.fixture_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.fixture_dir.cleanup)
        self.root = Path(self.fixture_dir.name)
        self.env = patch.dict(os.environ, {"LAB_DATA_DIR": str(self.root), "LAB_MODE": "OFFLINE"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def pdf(self, name, text):
        path = self.root / name
        with pymupdf.open() as document:
            document.set_metadata({"subject": common.FIXTURE_SUBJECT})
            document.new_page().insert_text((50, 50), text)
            document.save(path)
        return path, sha256(path.read_bytes()).hexdigest()

    def test_concurrent_duplicate_zero_per_request(self):
        from uuid import uuid4
        doc_id = "dp-race-" + uuid4().hex
        self.addCleanup(self.cleanup_documents, doc_id)
        path, digest = self.pdf("race.pdf", "unique synthetic drill test")
        def add():
            return pipeline.ingest(doc_id, "fall", "Synthetic", "fixture://race", path, digest)
        with ThreadPoolExecutor(max_workers=2) as pool:
            inserted, duplicate = sorted(pool.map(lambda _: add(), range(2)), key=lambda row: row["status"], reverse=True)
        self.assertEqual((inserted["status"], inserted["embedding_calls"]), ("SUCCESS", 1))
        self.assertEqual((duplicate["status"], duplicate["embedding_calls"]), ("SKIPPED", 0))
        self.assertEqual(inserted["version"], duplicate["version"])
        with common.db() as connection:
            self.assertEqual(connection.execute("SELECT count(*) AS n FROM chunks WHERE version_id=%s", (inserted["version"],)).fetchone()["n"], 1)
        print('DP-15 PASS concurrent duplicate inserted once; skipped request calls=0')

    def test_persistent_budget_concurrent_cap(self):
        with common.db() as connection:
            previous = connection.execute("SELECT max_calls FROM lab_budget WHERE id=1").fetchone()["max_calls"]
            used = connection.execute("SELECT count(*) AS n FROM lab_usage WHERE kind = ANY(%s)", (list(common.CALL_KINDS),)).fetchone()["n"]
            connection.execute("UPDATE lab_budget SET max_calls=%s WHERE id=1", (used + 1,))
        def restore():
            with common.db() as connection:
                connection.execute("UPDATE lab_budget SET max_calls=%s WHERE id=1", (previous,))
        self.addCleanup(restore)
        def attempt():
            try:
                common.reserve_usage("query_embedding_calls", "test-budget-race")
                return True
            except common.BudgetExceeded:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(lambda _: attempt(), range(4))), 1)
        count = common.usage("test-budget-race")["query_embedding_calls"]
        self.assertIs(type(count), int)

    def test_readonly_account_cannot_mutate_documents(self):
        import psycopg
        with common.db(readonly=True) as connection, self.assertRaises(psycopg.errors.InsufficientPrivilege):
            connection.execute("UPDATE documents SET title=title WHERE false")



    def test_full_lifecycle_and_profile_switch(self):
        from uuid import uuid4
        import psycopg
        base = "dp-lifecycle-" + uuid4().hex
        doc, other = base, base + "-other"
        self.addCleanup(self.cleanup_documents, doc, other)
        old_pdf, old_sha = self.pdf("old.pdf", "audit unique fall evidence alpha")
        new_pdf, new_sha = self.pdf("new.pdf", "audit unique fall evidence revised beta")
        damaged = self.root / "damaged.pdf"
        damaged.write_bytes(b"not a PDF")
        query = "audit unique evidence"
        def add(file=old_pdf, digest=old_sha, key=doc, activate=True):
            return pipeline.ingest(key, "fall", "Synthetic", "fixture://lifecycle", file, digest, activate)
        def current(key=doc):
            with common.db() as connection:
                return connection.execute("SELECT active_version FROM documents WHERE id=%s", (key,)).fetchone()["active_version"]
        def versions():
            with common.db() as connection:
                return connection.execute("SELECT count(*) AS n FROM versions WHERE document_id=%s", (doc,)).fetchone()["n"]

        initial = add()
        self.assertEqual(initial["status"], "SUCCESS")
        self.assertEqual(current(), initial["version"])
        print("DP-01 PASS first registration")
        duplicate = add()
        self.assertEqual((duplicate["status"], duplicate["embedding_calls"]), ("SKIPPED", 0))
        print("DP-02 PASS repeat skipped, zero attempts")
        another = add(key=other)
        self.assertNotEqual(initial["version"], another["version"])
        print("DP-03 PASS distinct document added")
        candidate = add(new_pdf, new_sha, activate=False)
        self.assertEqual(candidate["status"], "SUCCESS")
        self.assertEqual(versions(), 2)
        print("DP-04 PASS same document has two versions")
        self.assertEqual(current(), initial["version"])
        hits = retrieval.search("fall", query, candidate_version=candidate["version"])
        self.assertEqual({hit["version"] for hit in hits}, {candidate["version"]})
        active_hits = retrieval.search("fall", query, top_k=10)
        self.assertNotIn(candidate["version"], {hit["version"] for hit in active_hits})
        print("DP-05 PASS candidate review isolated from active results")
        self.assertEqual(pipeline.activate_version(doc, candidate["version"]), "ACTIVE")
        self.assertEqual(current(), candidate["version"])
        print("DP-06 PASS verified candidate activated")
        with self.assertRaisesRegex(ValueError, "SHA mismatch"):
            add(new_pdf, "f" * 64)
        self.assertEqual(versions(), 2)
        print("DP-07 PASS bad checksum rejected")
        with self.assertRaisesRegex(ValueError, "parsed"):
            add(damaged, sha256(damaged.read_bytes()).hexdigest())
        self.assertEqual(versions(), 2)
        print("DP-08 PASS malformed PDF rejected")
        failed_pdf, failed_sha = self.pdf("retry.pdf", "audit recovery evidence")
        with patch.object(pipeline, "embed", side_effect=RuntimeError("synthetic injected error")):
            with self.assertRaises(RuntimeError):
                add(failed_pdf, failed_sha, activate=False)
        self.assertEqual(versions(), 2)
        self.assertEqual(current(), candidate["version"])
        self.assertFalse((self.root / "raw" / (failed_sha + ".pdf")).exists())
        print("DP-09 PASS DB rollback and no archive on embedding failure")
        self.assertEqual(add(failed_pdf, failed_sha, activate=False)["status"], "SUCCESS")
        print("DP-10 PASS failed item retried successfully")
        self.assertEqual(pipeline.deactivate(doc), "INACTIVE")
        self.assertEqual(pipeline.deactivate(doc), "NO_CHANGE")
        self.assertIsNone(current())
        self.assertNotIn(doc, {hit["document_id"] for hit in retrieval.search("fall", query, top_k=10)})
        print("DP-11 PASS unused pointer omitted from active search")
        self.assertEqual(pipeline.activate_version(doc, initial["version"]), "ACTIVE")
        self.assertEqual(current(), initial["version"])
        print("DP-12 PASS explicit rollback")
        with patch.dict(os.environ, {"LAB_CHUNK_SIZE": "300", "LAB_CHUNK_OVERLAP": "50"}):
            revised = add(activate=False)
            self.assertNotEqual(revised["version"], initial["version"])
            with self.assertRaises(common.Conflict):
                pipeline.activate_version(doc, initial["version"])
        print("DP-13 PASS changed chunk configuration creates isolated candidate")
        with patch.dict(os.environ, {"LAB_EMBEDDING_MODEL": "hash-v2"}):
            revised = add(activate=False)
            self.assertNotEqual(revised["version"], initial["version"])
            self.assertEqual(current(), initial["version"])
            model_hits = retrieval.search("fall", query, candidate_version=revised["version"])
            self.assertEqual({x["version"] for x in model_hits}, {revised["version"]})
            self.assertNotIn(doc, {x["document_id"] for x in retrieval.search("fall", query)})
        print("DP-14 PASS model switch uses isolated profile and actual vectors")
        with self.assertRaises(common.Conflict):
            pipeline.activate_version(doc, another["version"])
        with common.db() as connection, self.assertRaises(psycopg.errors.ForeignKeyViolation):
            connection.execute("UPDATE documents SET active_version=%s WHERE id=%s", (another["version"], doc))

    def test_archive_is_checked_and_orphans_detected(self):
        raw = b"educational temporary content"
        digest = sha256(raw).hexdigest()
        archive = self.root / "raw" / (digest + ".pdf")
        pipeline.write_archive(archive, raw, digest)
        self.assertEqual(archive.read_bytes(), raw)
        self.assertEqual(pipeline.list_orphans(), [str(archive)])
        archive.write_bytes(b"corrupted archive")
        with self.assertRaises(common.Conflict):
            pipeline.write_archive(archive, raw, digest)
        self.assertEqual(archive.read_bytes(), b"corrupted archive")

    def test_readonly_matrix(self):
        import psycopg
        probes = {
            "INSERT": "INSERT INTO documents(id,category,title,source_url) SELECT 'deny','fall','x','x' WHERE false",
            "UPDATE": "UPDATE documents SET title=title WHERE false",
            "DELETE": "DELETE FROM documents WHERE false",
            "CREATE": "CREATE TABLE safety_audit_prohibited(id integer)",
            "DROP": "DROP TABLE documents",
        }
        for operation, query in probes.items():
            with self.subTest(operation=operation):
                with common.db(readonly=True) as connection:
                    try:
                        connection.execute(query)
                    except psycopg.errors.InsufficientPrivilege:
                        connection.rollback()
                        print(f"READONLY {operation} PASS SQLSTATE 42501")
                    else:
                        connection.rollback()
                        self.fail(f"Reader could execute {operation}")

    def cleanup_documents(self, *ids):
        with common.db() as connection:
            connection.execute("UPDATE documents SET active_version=NULL WHERE id = ANY(%s)", (list(ids),))
            for table in ("chunks", "pages"):
                connection.execute(
                    f"DELETE FROM {table} WHERE version_id IN (SELECT id FROM versions WHERE document_id=ANY(%s))",
                    (list(ids),),
                )
            connection.execute("DELETE FROM versions WHERE document_id = ANY(%s)", (list(ids),))
            connection.execute("DELETE FROM documents WHERE id = ANY(%s)", (list(ids),))


if __name__ == "__main__":
    unittest.main()
