"""Safe ingestion pipeline tests (DPQ-07..17, 20). Embedding API and Supabase are fakes."""
import hashlib
import importlib.util
import os
import random
import socket
import subprocess
import sys
import types
from pathlib import Path

import pytest

import scripts.ingest as ingest
from scripts.pdf_parsers import PARSERS, PageText, ParseResult, select_parser
from scripts.pdf_quality import FAIL, PASS, WARN, chunk_pages, plan_reingestion
from tests import pdf_fixtures as fx
from tests.test_pdf_quality import KO_PAGES, KOREA1_PAGES

KIT = Path(__file__).resolve().parent.parent
GOOD_KO = "안전대 착용 전 점검사항: 죔줄, 고리, 벨트 상태를 확인하고 추락 방지 조치를 한다. " * 3
BROKEN = "ЖЗЙ ФЫЯ شمس ظلام 가나다 " * 4


class Spy:
    """Records every external interaction. Any call means the API/DB was reached."""

    def __init__(self):
        self.events = []
        self.rows = {}

    # embedding model
    def embedder(self):
        self.events.append("embedder_factory")
        return self

    def embed_documents(self, texts):
        self.events.append(f"embed:{len(texts)}")
        return [[0.1] * 4 for _ in texts]

    # supabase client
    def db(self):
        self.events.append("db_factory")
        return self

    def table(self, name):
        assert name == "poc_chunks"
        return self

    def upsert(self, batch):
        self.events.append(f"upsert:{len(batch)}")
        for r in batch:
            self.rows[r["id"]] = dict(r)  # upsert = overwrite by primary key, never delete
        return self

    def execute(self):
        return self


def fake_parser(name, pages, log=None, version="test"):
    def parse(path):
        if log is not None:
            log.append(f"parse:{name}")
        return ParseResult(name, version, [PageText(i, t, False) for i, t in enumerate(pages, 1)], 0.001)
    return parse


def run(pdf, spy, **kw):
    kw.setdefault("approved", True)
    return ingest.run(pdf, embedder_factory=spy.embedder, db_factory=spy.db, **kw)


@pytest.fixture
def ko_pdf(tmp_path):
    p = tmp_path / "ko.pdf"
    p.write_bytes(fx.korean_tounicode_pdf(KO_PAGES))
    return p


@pytest.fixture
def broken_pdf(tmp_path):
    p = tmp_path / "broken.pdf"
    p.write_bytes(fx.korea1_without_tounicode_pdf(KOREA1_PAGES))
    return p


# DPQ-07 -------------------------------------------------------------------------------------
def test_dpq07_pypdf_pass_does_not_try_fallback(ko_pdf):
    log = []
    parsers = {"pypdf": PARSERS["pypdf"], "pypdfium2": fake_parser("pypdfium2", [GOOD_KO], log)}
    sel = select_parser(ko_pdf, "auto", parsers=parsers)
    assert sel.chosen.parser == "pypdf" and sel.status == PASS
    assert [a.parser for a in sel.attempts] == ["pypdf"] and log == []


# DPQ-08 -------------------------------------------------------------------------------------
def test_dpq08_fallback_when_pypdf_fails(tmp_path):
    log = []
    parsers = {"pypdf": fake_parser("pypdf", [BROKEN], log), "pypdfium2": fake_parser("pypdfium2", [GOOD_KO], log)}
    sel = select_parser(tmp_path / "x.pdf", "auto", parsers=parsers)
    assert log == ["parse:pypdf", "parse:pypdfium2"]
    assert [a.status for a in sel.attempts] == [FAIL, PASS]
    assert sel.chosen.parser == "pypdfium2"
    assert "p1:SCRIPT_MISMATCH" in sel.attempts[0].reasons


def test_dpq08_warn_tries_fallback_and_prefers_pass(tmp_path):
    parsers = {"pypdf": fake_parser("pypdf", ["안전대 점검"]), "pypdfium2": fake_parser("pypdfium2", [GOOD_KO])}
    sel = select_parser(tmp_path / "x.pdf", "auto", parsers=parsers)
    assert [a.status for a in sel.attempts] == [WARN, PASS] and sel.chosen.parser == "pypdfium2"
    # both WARN -> keep the first (original) parser
    parsers["pypdfium2"] = fake_parser("pypdfium2", ["추락 방지"])
    assert select_parser(tmp_path / "x.pdf", "auto", parsers=parsers).chosen.parser == "pypdf"


def test_dpq08_real_fallback_on_cid_font_without_tounicode(broken_pdf):
    # B03-23A: the DEFAULT auto chain is pypdf -> pypdfium2 (DPQ-F05). This test keeps checking
    # the pypdfium2 fallback chain when injected explicitly.
    sel = select_parser(broken_pdf, "auto", parsers={"pypdf": PARSERS["pypdf"], "pypdfium2": PARSERS["pypdfium2"]})
    assert [(a.parser, a.status) for a in sel.attempts] == [("pypdf", FAIL), ("pypdfium2", PASS)]
    assert "안전대 착용 전 점검사항 확인" in sel.chosen.result.pages[0].text


# DPQ-09 -------------------------------------------------------------------------------------










# DPQ-10 / 11 / 12 ---------------------------------------------------------------------------
def test_dpq10_all_parsers_fail_blocks_pipeline(tmp_path, ko_pdf):
    spy = Spy()
    parsers = {"pypdf": fake_parser("pypdf", [BROKEN]), "pypdfium2": fake_parser("pypdfium2", [""])}
    code, rep = run(ko_pdf, spy, parsers=parsers)
    assert code == 1 and rep.status == FAIL and rep.stage == "quality_gate" and rep.message.startswith("BLOCKED")
    assert [a["status"] for a in rep.attempts] == [FAIL, FAIL]


@pytest.mark.parametrize("pages", [[BROKEN], [""], ["   "], ["안전대 ��� 점검 (cid:3)(cid:9)"]])
def test_dpq11_dpq12_failed_gate_makes_zero_api_and_db_calls(ko_pdf, pages):
    spy = Spy()
    parsers = {"pypdf": fake_parser("pypdf", pages), "pypdfium2": fake_parser("pypdfium2", pages)}
    code, rep = run(ko_pdf, spy, parsers=parsers)
    assert code == 1
    assert spy.events == []                       # factories never even constructed
    assert rep.embedding_calls == 0 and rep.db_writes == 0 and spy.rows == {}


def test_dpq11_warn_blocks_unless_accepted(ko_pdf):
    spy = Spy()
    parsers = {"pypdf": fake_parser("pypdf", ["안전대 점검"]), "pypdfium2": fake_parser("pypdfium2", ["안전대 점검"])}
    code, rep = run(ko_pdf, spy, parsers=parsers)
    assert code == 1 and rep.status == WARN and spy.events == []
    code, rep = run(ko_pdf, spy, parsers=parsers, allow_warn=True)
    assert code == 0 and spy.events == ["embedder_factory", "db_factory", "embed:1", "upsert:1"]


def test_external_calls_happen_only_after_gate(ko_pdf):
    spy = Spy()
    log = spy.events
    parsers = {"pypdf": fake_parser("pypdf", [BROKEN], log), "pypdfium2": fake_parser("pypdfium2", [GOOD_KO], log)}
    code, rep = run(ko_pdf, spy, parsers=parsers)
    assert code == 0
    assert log[:3] == ["parse:pypdf", "parse:pypdfium2", "embedder_factory"]
    assert rep.parser == "pypdfium2" and rep.embedding_calls == 1 and rep.db_writes == 1


# DPQ-13 -------------------------------------------------------------------------------------
def _legacy_chunks(pages, digest, source):
    """Verbatim copy of the loop in the original scripts/ingest.py (commit 1fa0672)."""
    rows = []
    for i, content in pages:
        for j in range(0, len(content), 800):
            chunk = content[j:j + 1000].strip()
            if chunk:
                rows.append({"id": f"{digest}:{i}:{j}", "source": source, "page": i, "content": chunk})
    return rows


def test_dpq13_chunking_identical_to_original():
    rnd = random.Random(13)
    alphabet = "안전대 점검 Harness \n"
    for n in (0, 1, 799, 800, 801, 1000, 1001, 1600, 2400, 3001):
        pages = [(1, "".join(rnd.choice(alphabet) for _ in range(n))), (2, "  " * (n % 7))]
        assert chunk_pages(pages, "d", "s.pdf") == _legacy_chunks(pages, "d", "s.pdf")
    assert (ingest.CHUNK_SIZE, ingest.CHUNK_STEP, ingest.CHUNK_SIZE - ingest.CHUNK_STEP) == (1000, 800, 200)


def test_dpq13_overlap_is_200_chars():
    text = "".join(chr(0xAC00 + i % 2000) for i in range(2500))
    rows = chunk_pages([(1, text)], "d", "s.pdf")
    assert [r["id"] for r in rows] == ["d:1:0", "d:1:800", "d:1:1600", "d:1:2400"]
    assert rows[0]["content"][800:] == rows[1]["content"][:200] and len(rows[0]["content"]) == 1000
    with pytest.raises(ValueError):
        chunk_pages([(1, text)], "d", "s.pdf", size=500, step=800)


def test_dpq13_rows_sent_to_db_follow_settings(ko_pdf):
    spy = Spy()
    code, rep = run(ko_pdf, spy, parsers={"pypdf": fake_parser("pypdf", [GOOD_KO * 10])})
    assert code == 0 and rep.chunk_settings == {"size": 1000, "step": 800, "overlap": 200}
    assert all(len(r["content"]) <= 1000 for r in spy.rows.values())
    assert sorted(int(i.rsplit(":", 1)[1]) for i in spy.rows) == list(range(0, len(GOOD_KO * 10), 800))


# DPQ-14 -------------------------------------------------------------------------------------
def test_dpq14_sha256_and_page_tracking_and_source_untouched(ko_pdf):
    before = (ko_pdf.read_bytes(), ko_pdf.stat().st_mtime_ns)
    digest = hashlib.sha256(before[0]).hexdigest()
    spy = Spy()
    code, rep = run(ko_pdf, spy)
    assert code == 0 and rep.sha256 == digest and rep.parser == "pypdf" and rep.parser_version
    assert set(spy.rows) == {f"{digest}:1:0", f"{digest}:2:0"}
    assert {(r["page"], r["source"]) for r in spy.rows.values()} == {(1, "ko.pdf"), (2, "ko.pdf")}
    assert "안전대 착용 전 점검사항 확인" in spy.rows[f"{digest}:1:0"]["content"]
    assert all(len(r["embedding"]) == 4 for r in spy.rows.values())
    assert (ko_pdf.read_bytes(), ko_pdf.stat().st_mtime_ns) == before
    assert rep.message == f"Loaded 2 chunks; sha256={digest}"  # original success line


# DPQ-15 -------------------------------------------------------------------------------------
def test_dpq15_dry_run_makes_no_external_call(ko_pdf, monkeypatch, capsys):
    def no_network(*a, **k):
        raise AssertionError("network access during dry-run")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: (_ for _ in ()).throw(AssertionError(".env read")))
    spy = Spy()
    code = ingest.main([str(ko_pdf), "--dry-run"], embedder_factory=spy.embedder, db_factory=spy.db)
    out = capsys.readouterr().out
    assert code == 0 and spy.events == []
    assert '"stage": "dry_run"' in out and '"embedding_calls": 0' in out and '"db_writes": 0' in out
    assert "안전대" not in out  # the report carries metrics, never document text


def test_dpq15_dry_run_reports_blocked_document(broken_pdf, tmp_path):
    spy = Spy()
    report = tmp_path / "r.json"
    code = ingest.main([str(broken_pdf), "--dry-run", "--parser", "pypdf", "--report", str(report)],
                       embedder_factory=spy.embedder, db_factory=spy.db)
    assert code == 1 and spy.events == [] and '"status": "FAIL"' in report.read_text(encoding="utf-8")


# DPQ-16 -------------------------------------------------------------------------------------
def test_dpq16_cli_compatibility(ko_pdf, monkeypatch, capsys):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    with pytest.raises(SystemExit) as e:               # --approved still mandatory for a real load
        ingest.main([str(ko_pdf)])
    assert e.value.code == 2
    a = ingest.build_parser().parse_args([str(ko_pdf), "--approved"])
    assert a.approved and a.parser == "auto" and not a.dry_run and a.expected_lang == "ko"
    spy = Spy()
    assert ingest.main([str(ko_pdf), "--approved"], embedder_factory=spy.embedder, db_factory=spy.db) == 0
    assert capsys.readouterr().out.startswith("Loaded 2 chunks; sha256=")
    monkeypatch.setenv("INGEST_PDF_PARSER", "pypdf")
    assert ingest.build_parser().parse_args([str(ko_pdf), "--approved"]).parser == "pypdf"


def test_dpq16_script_path_invocation_still_works(ko_pdf):
    env = {**os.environ, "OPENAI_BASE_URL": "http://127.0.0.1:9/blocked", "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, "scripts/ingest.py", str(ko_pdf), "--dry-run", "--parser", "pypdf"],
                       cwd=KIT, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    assert '"status": "PASS"' in r.stdout


# DPQ-17 -------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,data,code", [
    ("missing.pdf", None, 2),
    ("empty.pdf", b"", 2),
    ("notes.pdf", "안전대 점검 텍스트 파일".encode(), 2),
    ("corrupt.pdf", b"%PDF-1.7\n" + bytes(range(256)) * 4, 1),   # header ok, body garbage -> parser error
    ("truncated.pdf", fx.latin_pdf([["Truncated file"]])[:120], 1),
])
def test_dpq17_invalid_pdf(tmp_path, name, data, code):
    p = tmp_path / name
    if data is not None:
        p.write_bytes(data)
    spy = Spy()
    got, rep = run(p, spy)
    assert got == code and rep.status == FAIL and spy.events == []
    if code == 1:
        assert all(a["status"] == FAIL for a in rep.attempts)


def test_dpq17_directory_is_rejected(tmp_path):
    assert run(tmp_path, Spy())[0] == 2


# DPQ-20 -------------------------------------------------------------------------------------
def test_dpq20_reingestion_leaves_stale_rows_with_upsert_only(ko_pdf):
    """Rows from an earlier load that the new load does not produce again survive an upsert."""
    digest = hashlib.sha256(ko_pdf.read_bytes()).hexdigest()
    spy = Spy()
    legacy = [{"id": f"{digest}:1:0", "source": "ko.pdf", "page": 1, "content": "broken"},
              {"id": f"{digest}:1:800", "source": "ko.pdf", "page": 1, "content": "broken tail"},
              {"id": "olddigest:1:0", "source": "ko.pdf", "page": 1, "content": "older revision"},
              {"id": "zzz:1:0", "source": "other.pdf", "page": 1, "content": "other doc"}]
    spy.rows = {r["id"]: r for r in legacy}
    code, rep = run(ko_pdf, spy)
    assert code == 0
    plan = plan_reingestion(legacy, [{"id": i, "source": "ko.pdf"} for i in rep.chunk_ids])
    assert plan["overwrite"] == [f"{digest}:1:0"]
    assert plan["insert"] == [f"{digest}:2:0"]
    assert plan["stale"] == sorted([f"{digest}:1:800", "olddigest:1:0"])
    assert plan["stale_other_digest"] == ["olddigest:1:0"] and plan["safe_without_delete"] is False
    # the fake table behaves like poc_chunks upsert: stale rows are still there and still searchable
    assert {f"{digest}:1:800", "olddigest:1:0", "zzz:1:0"} <= set(spy.rows)
    assert spy.rows[f"{digest}:1:0"]["content"] != "broken"


def test_dpq20_same_ids_are_safe_without_delete():
    rows = [{"id": "d:1:0", "source": "a.pdf"}, {"id": "d:2:0", "source": "a.pdf"}]
    plan = plan_reingestion(rows, rows)
    assert plan["safe_without_delete"] and plan["overwrite"] == ["d:1:0", "d:2:0"] and not plan["insert"]


def test_schema_has_no_delete_grant_for_service_role():
    """Documents why stale rows cannot be removed by the ingest key today (see PDF_REINGESTION_PLAN)."""
    sql = (KIT / "supabase" / "schema.sql").read_text(encoding="utf-8").lower()
    assert "grant select, insert, update on public.poc_chunks to service_role" in sql
    assert "delete" not in sql
