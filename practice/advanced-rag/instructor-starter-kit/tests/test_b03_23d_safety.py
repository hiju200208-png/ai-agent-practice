"""B03-23D blocking-defect regression tests (FIX-01..30).

DEFECT-01: the parser comparison CLI (scripts/eval_parsers.py) sent quality-FAIL text to the embedder in LIVE
mode. LIVE must apply the same document + chunk gate as ingestion before any external call.
DEFECT-02: --out / --report could point at the input PDF or the questions JSON and overwrite it.

Everything here is synthetic: fake parsers, a spy embedder factory, tmp files. No network, no Supabase,
no real PDF. Each protection test also checks the protected inputs' SHA-256 (FIX-30).
"""
import hashlib
import json
import os
import socket
import sys
from pathlib import Path

import pytest

import scripts.eval_parsers as ev
import scripts.ingest as ingest
from scripts.pdf_parsers import PARSERS
from tests import pdf_fixtures as fx
from tests.test_ingest_pipeline import BROKEN, GOOD_KO, Spy, fake_parser

QUESTIONS = [{"question": "안전대 착용 전 점검사항은 무엇인가요?", "gold_pages": [1]}]
WARN_TEXT = "안전대 점검"  # 6 non-space chars < 20 -> LOW_TEXT WARN (document gate)
# A long clean page with 8 U+FFFD at its very end: the page share stays below 1% (document WARN), but the
# short tail chunk exceeds 1% -> chunk gate FAIL while the document gate is only WARN.
CHUNK_FAIL_TEXT = ("안전대 착용 전 점검사항을 확인하고 추락 방지 조치를 한다. " * 60) + "�" * 8


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("network access in B03-23D safety tests")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


class LiveSpy:
    """Stands in for the LIVE embedding client: records client creation and every embedded text."""

    def __init__(self):
        self.clients = 0
        self.batches: list[list[str]] = []

    def factory(self):
        self.clients += 1

        def embed(texts):
            self.batches.append(list(texts))
            return ev.offline_embed(texts)
        return embed

    @property
    def texts(self) -> list[str]:
        return [t for b in self.batches for t in b]


@pytest.fixture
def files(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(fx.latin_pdf([["synthetic"]]))  # parsers are faked; the bytes only need to be a PDF
    q = tmp_path / "q.json"
    q.write_text(json.dumps(QUESTIONS, ensure_ascii=False), encoding="utf-8")
    return pdf, q, tmp_path / "report.json"


def use_parsers(monkeypatch, **pages):
    for name, texts in pages.items():
        monkeypatch.setitem(PARSERS, name, fake_parser(name, texts))


def run_eval(files, spy, *args, out=None):
    pdf, q, default_out = files
    argv = [str(pdf), "--questions", str(q), "--out", str(out or default_out), *args]
    return ev.main(argv, live_factory=spy.factory)


LIVE = ("--mode", "live", "--approve-live-api-cost")


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ---- DEFECT-01: LIVE evaluation must respect the Data Quality Gate --------------------------------------

def test_fix01_live_document_fail_is_blocked(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3)
    before = sha(files[0])
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, "--strategies", "pypdf")
    r = read(files[2])
    assert code == 1 and spy.clients == 0 and spy.batches == []
    entry = r["results"]["pypdf"]
    assert entry["live_status"] == "BLOCKED" and entry["blocked_reason"] == "DOCUMENT_FAIL"
    assert entry["embedding_api_calls"] == 0 and r["external_api_calls_total"] == 0
    assert sha(files[0]) == before


def test_fix02_live_chunk_fail_is_blocked_even_when_document_warn_is_accepted(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[CHUNK_FAIL_TEXT])
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, "--allow-warn", "--strategies", "pypdf")
    entry = read(files[2])["results"]["pypdf"]
    assert entry["document_status"] == "WARN" and entry["chunk_status"] == "FAIL"
    assert entry["live_status"] == "BLOCKED" and entry["blocked_reason"] == "CHUNK_FAIL"
    assert code == 1 and spy.clients == 0 and spy.texts == []


@pytest.mark.parametrize("flags", [(), ("--allow-warn",)], ids=["fix03_live_approval", "fix04_live_and_warn_approval"])
def test_fix03_fix04_fail_is_blocked_whatever_is_approved(files, monkeypatch, flags):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3, pypdfium2=[BROKEN] * 3)
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, *flags, "--strategies", "pypdf,pypdfium2,auto")
    r = read(files[2])
    assert code == 1 and spy.clients == 0 and spy.texts == []
    assert {k: v["live_status"] for k, v in r["results"].items()} == dict.fromkeys(("pypdf", "pypdfium2", "auto"), "BLOCKED")


def test_fix05_fail_is_blocked_with_every_approval_on_both_clis(files, monkeypatch, tmp_path):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3)
    spy = LiveSpy()
    assert run_eval(files, spy, *LIVE, "--allow-warn", "--strategies", "pypdf") == 1
    assert spy.clients == 0 and spy.texts == []
    ing = Spy()
    code = ingest.main([str(files[0]), "--approved", "--allow-warn", "--parser", "pypdf"],
                       embedder_factory=ing.embedder, db_factory=ing.db)
    assert code == 1 and ing.events == []


def test_fix06_all_parsers_fail_means_no_question_embedding(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3, pypdfium2=[""] * 3)
    spy = LiveSpy()
    run_eval(files, spy, *LIVE, "--allow-warn", "--strategies", "pypdf,pypdfium2,auto")
    assert QUESTIONS[0]["question"] not in spy.texts and spy.batches == []


def test_fix07_all_parsers_fail_means_no_client_is_created(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3, pypdfium2=[BROKEN] * 3)
    spy = LiveSpy()
    run_eval(files, spy, *LIVE, "--strategies", "pypdf,pypdfium2,auto")
    assert spy.clients == 0


def test_fix08_mixed_pass_and_fail_sends_only_admitted_text(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3, pypdfium2=[GOOD_KO] * 3)
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, "--strategies", "pypdf,pypdfium2,auto")
    r = read(files[2])
    assert code == 0 and spy.clients == 1
    assert not any(BROKEN.split()[0] in t for t in spy.texts)          # no FAIL text left the machine
    assert spy.texts[0] == QUESTIONS[0]["question"]                     # questions only after the gate
    res = r["results"]
    assert res["pypdf"]["live_status"] == "BLOCKED" and res["pypdf"]["blocked_reason"] == "DOCUMENT_FAIL"
    assert res["pypdfium2"]["live_status"] == res["auto"]["live_status"] == "EVALUATED"
    assert res["auto"]["parser"] == "pypdfium2" and res["pypdfium2"]["summary"]["mrr"] == 1.0
    assert r["external_api_calls_total"] == len(spy.batches) == 3       # questions + 2 admitted strategies


def test_fix09_warn_is_blocked_without_explicit_quality_approval(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[WARN_TEXT])
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, "--strategies", "pypdf")
    entry = read(files[2])["results"]["pypdf"]
    assert code == 1 and spy.clients == 0
    assert entry["quality_status"] == "WARN" and entry["blocked_reason"] == "WARN_NOT_APPROVED"


def test_fix10_warn_is_evaluated_with_allow_warn(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[WARN_TEXT])
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, "--allow-warn", "--strategies", "pypdf")
    r = read(files[2])
    assert code == 0 and spy.clients == 1 and r["results"]["pypdf"]["live_status"] == "EVALUATED"
    assert r["quality_policy"]["allow_warn"] is True


def test_fix11_pass_takes_the_normal_live_path(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[GOOD_KO] * 3)
    spy = LiveSpy()
    code = run_eval(files, spy, *LIVE, "--strategies", "pypdf")
    r = read(files[2])
    entry = r["results"]["pypdf"]
    assert code == 0 and spy.clients == 1 and len(spy.batches) == 2   # questions batch + chunks batch
    assert r["mode"] == "LIVE" and entry["live_status"] == "EVALUATED" and entry["embedding_api_calls"] == 1
    assert entry["questions"][0]["gold_rank"] == 1 and "blocked_reason" not in entry


def test_fix12_live_without_cost_approval_creates_nothing(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[GOOD_KO] * 3)
    spy = LiveSpy()
    with pytest.raises(SystemExit) as e:
        run_eval(files, spy, "--mode", "live", "--allow-warn", "--strategies", "pypdf")
    assert e.value.code == 2 and spy.clients == 0 and not files[2].exists()


def test_fix13_offline_still_diagnoses_fail_parsers(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3, pypdfium2=[GOOD_KO] * 3)
    spy = LiveSpy()
    code = run_eval(files, spy, "--strategies", "pypdf,pypdfium2,auto")
    r = read(files[2])
    assert code == 0 and spy.clients == 0 and r["mode"] == "OFFLINE" and r["external_api_calls_total"] == 0
    pypdf = r["results"]["pypdf"]
    assert pypdf["gate_status"] == "FAIL" and pypdf["chunks"] == 3 and pypdf["summary"] is not None
    assert "live_status" not in pypdf  # OFFLINE is a local diagnostic: nothing is sent, nothing is blocked


def test_fix14_blocked_reasons_and_denominator_are_recorded(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[BROKEN] * 3, pypdfium2=[WARN_TEXT])
    spy = LiveSpy()
    run_eval(files, spy, *LIVE, "--strategies", "pypdf,pypdfium2,auto")
    d = read(files[2])["evaluation_denominator"]
    assert d["strategies_total"] == 3 and d["questions_total"] == 1
    assert d["evaluated"] == []
    assert d["blocked"] == {"pypdf": "DOCUMENT_FAIL", "pypdfium2": "WARN_NOT_APPROVED", "auto": "WARN_NOT_APPROVED"}


def test_fix15_ingest_policy_is_unchanged(files, monkeypatch):
    """The shared policy keeps ingestion's stages, messages and exit codes (DPQ-10/11 cover the rest)."""
    pdf = files[0]
    cases = [([BROKEN], (), 1, "quality_gate", "BLOCKED: no parser passed"),
             ([CHUNK_FAIL_TEXT], ("--allow-warn",), 1, "chunk_gate", "BLOCKED: chunk quality FAIL"),
             ([WARN_TEXT], (), 1, "quality_gate", "BLOCKED: gate result WARN"),
             ([GOOD_KO], (), 0, "done", "Loaded 1 chunks")]
    for pages, flags, code, stage, message in cases:
        use_parsers(monkeypatch, pypdf=pages)
        spy = Spy()
        got, rep = ingest.run(pdf, approved=True, strategy="pypdf", allow_warn=bool(flags),
                              embedder_factory=spy.embedder, db_factory=spy.db)
        assert (got, rep.stage) == (code, stage) and rep.message.startswith(message), (pages[0][:10], rep.message)
        assert (spy.events != []) == (code == 0)


# ---- DEFECT-02: report output must never overwrite an input ----------------------------------------------

def ingest_report(pdf: Path, report, spy=None, *extra):
    spy = spy or Spy()
    return ingest.main([str(pdf), "--dry-run", "--report", str(report), *extra],
                       embedder_factory=spy.embedder, db_factory=spy.db)


def expect_refused(call):
    with pytest.raises(SystemExit) as e:
        call()
    assert e.value.code == 2


def test_fix16_ingest_report_equal_to_input_pdf_is_refused(files, monkeypatch):
    pdf = files[0]
    log = []
    monkeypatch.setitem(PARSERS, "pypdf", fake_parser("pypdf", [GOOD_KO], log))
    before = sha(pdf)
    spy = Spy()
    expect_refused(lambda: ingest.main([str(pdf), "--approved", "--report", str(pdf)],
                                       embedder_factory=spy.embedder, db_factory=spy.db))
    assert sha(pdf) == before and log == [] and spy.events == []   # refused before parsing


def test_fix17_eval_out_equal_to_input_pdf_is_refused(files, monkeypatch):
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    before = sha(files[0])
    spy = LiveSpy()
    expect_refused(lambda: run_eval(files, spy, *LIVE, "--strategies", "pypdf", out=files[0]))
    assert sha(files[0]) == before and spy.clients == 0


def test_fix18_relative_and_absolute_spelling_of_the_same_file(files, monkeypatch):
    pdf = files[0]
    monkeypatch.chdir(pdf.parent)
    before = sha(pdf)
    expect_refused(lambda: ingest_report(pdf.resolve(), Path(pdf.name)))
    expect_refused(lambda: ingest_report(Path(pdf.name), pdf.resolve()))
    assert sha(pdf) == before


def test_fix19_parent_segments_are_normalised(files):
    pdf = files[0]
    (pdf.parent / "sub").mkdir()
    before = sha(pdf)
    expect_refused(lambda: ingest_report(pdf, pdf.parent / "sub" / ".." / pdf.name))
    expect_refused(lambda: ingest_report(pdf, Path(str(pdf.parent / "sub") + os.sep + ".." + os.sep + pdf.name)))
    assert sha(pdf) == before


def test_fix20_case_variant_on_case_insensitive_filesystems(files, monkeypatch):
    pdf = files[0]
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    variant = pdf.with_name(pdf.name.upper())
    before = sha(pdf)
    if variant.exists():  # Windows / default macOS: DOC.PDF is the same file as doc.pdf
        expect_refused(lambda: ingest_report(pdf, variant, None, "--parser", "pypdf"))
    else:                 # case-sensitive filesystem: DOC.PDF is a different, new file
        assert ingest_report(pdf, variant, None, "--parser", "pypdf") == 0 and read(variant)["status"] == "PASS"
    assert sha(pdf) == before


def _alias_through_link(pdf: Path) -> Path:
    """A path that reaches pdf through a link: a file symlink, or (Windows without the symlink privilege)
    a directory junction, which needs no privilege. Both are reparse points that realpath/samefile follow."""
    link = pdf.with_name("alias.pdf")
    try:
        os.symlink(pdf, link)
        return link
    except OSError:
        if sys.platform != "win32":
            raise
    import _winapi
    junction = pdf.parent / "junction"
    _winapi.CreateJunction(str(pdf.parent), str(junction))
    return junction / pdf.name


def test_fix21_link_to_the_input_is_refused(files):
    pdf = files[0]
    alias = _alias_through_link(pdf)
    before = sha(pdf)
    expect_refused(lambda: ingest_report(pdf, alias))
    assert sha(pdf) == before and pdf.is_file()


def test_fix22_hard_link_to_the_input_is_refused(files, monkeypatch):
    pdf = files[0]
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    hard = pdf.with_name("hard.pdf")
    os.link(pdf, hard)
    before = sha(pdf)
    expect_refused(lambda: ingest_report(pdf, hard))
    spy = LiveSpy()
    expect_refused(lambda: run_eval(files, spy, "--strategies", "pypdf", out=hard))
    assert sha(pdf) == sha(hard) == before


def test_fix23_questions_json_is_protected(files, monkeypatch):
    pdf, q, _ = files
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    before = sha(q)
    spy = LiveSpy()
    expect_refused(lambda: run_eval(files, spy, *LIVE, "--strategies", "pypdf", out=q))
    expect_refused(lambda: run_eval(files, spy, "--strategies", "pypdf", out=q))   # OFFLINE too
    assert sha(q) == before and spy.clients == 0


def test_fix24_missing_parent_directory_is_refused_before_work(files, monkeypatch):
    pdf = files[0]
    log = []
    monkeypatch.setitem(PARSERS, "pypdf", fake_parser("pypdf", [GOOD_KO], log))
    missing = pdf.parent / "missing" / "r.json"
    expect_refused(lambda: ingest_report(pdf, missing, None, "--parser", "pypdf"))
    spy = LiveSpy()
    expect_refused(lambda: run_eval(files, spy, *LIVE, "--strategies", "pypdf", out=missing))
    assert log == [] and spy.clients == 0 and not missing.parent.exists()


def test_fix25_directory_output_is_refused(files, monkeypatch):
    pdf = files[0]
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    folder = pdf.parent / "out_dir"
    folder.mkdir()
    expect_refused(lambda: ingest_report(pdf, folder))
    spy = LiveSpy()
    expect_refused(lambda: run_eval(files, spy, "--strategies", "pypdf", out=folder))
    assert folder.is_dir() and list(folder.iterdir()) == []


def _leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


def test_fix26_normal_reports_are_written(files, monkeypatch):
    pdf, q, out = files
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    before = (sha(pdf), sha(q))
    assert ingest_report(pdf, out.with_name("ingest.json"), None, "--parser", "pypdf") == 0
    assert read(out.with_name("ingest.json"))["stage"] == "dry_run"
    assert run_eval(files, LiveSpy(), "--strategies", "pypdf") == 0 and read(out)["mode"] == "OFFLINE"
    out.write_text("{}", encoding="utf-8")                       # an existing report is replaced atomically
    assert run_eval(files, LiveSpy(), "--strategies", "pypdf") == 0 and read(out)["mode"] == "OFFLINE"
    assert _leftovers(pdf.parent) == [] and (sha(pdf), sha(q)) == before


def test_fix27_fix28_failed_save_keeps_old_report_and_removes_temp(files, monkeypatch, capsys):
    from scripts import safe_output
    pdf, q, out = files
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    out.write_text('{"previous": true}', encoding="utf-8")
    before = (sha(pdf), sha(q), sha(out))

    def disk_full(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(safe_output.os, "replace", disk_full)
    assert run_eval(files, LiveSpy(), "--strategies", "pypdf") == 2
    assert ingest_report(pdf, out, None, "--parser", "pypdf") == 2
    assert "report not written" in capsys.readouterr().err
    assert (sha(pdf), sha(q), sha(out)) == before and _leftovers(pdf.parent) == []


def test_fix28_temp_file_removed_when_writing_itself_fails(tmp_path, monkeypatch):
    from scripts import safe_output
    target = tmp_path / "r.json"

    real_fdopen = safe_output.os.fdopen

    def failing_fdopen(fd, *a, **k):
        f = real_fdopen(fd, *a, **k)
        def write(_text):
            raise OSError(5, "I/O error")
        f.write = write
        return f
    monkeypatch.setattr(safe_output.os, "fdopen", failing_fdopen)
    with pytest.raises(OSError):
        safe_output.atomic_write_text(target, "{}")
    assert list(tmp_path.iterdir()) == []


def test_fix29_bad_output_path_creates_no_client_and_parses_nothing(files, monkeypatch):
    pdf = files[0]
    log = []
    monkeypatch.setitem(PARSERS, "pypdf", fake_parser("pypdf", [GOOD_KO], log))
    spy = LiveSpy()
    for bad in (pdf, pdf.parent, pdf.parent / "missing" / "r.json"):
        expect_refused(lambda: run_eval(files, spy, *LIVE, "--strategies", "pypdf", out=bad))
        ing = Spy()
        expect_refused(lambda: ingest.main([str(pdf), "--approved", "--report", str(bad)],
                                           embedder_factory=ing.embedder, db_factory=ing.db))
        assert ing.events == []
    assert spy.clients == 0 and log == []


def test_fix30_inputs_are_byte_identical_after_every_refusal(files, monkeypatch):
    """Summary check over all refusal routes at once (each test above also checks its own inputs)."""
    pdf, q, _ = files
    use_parsers(monkeypatch, pypdf=[GOOD_KO])
    before = (sha(pdf), sha(q))
    hard = pdf.with_name("hard2.pdf")
    os.link(pdf, hard)
    spy = LiveSpy()
    for bad in (pdf, q, hard, pdf.parent / "." / pdf.name, pdf.parent):
        expect_refused(lambda: run_eval(files, spy, *LIVE, "--strategies", "pypdf", out=bad))
        if bad != q:  # the questions file is an input of eval_parsers.py only, not of ingest.py
            expect_refused(lambda: ingest_report(pdf, bad))
    assert (sha(pdf), sha(q)) == before and sha(hard) == before[0] and spy.clients == 0
