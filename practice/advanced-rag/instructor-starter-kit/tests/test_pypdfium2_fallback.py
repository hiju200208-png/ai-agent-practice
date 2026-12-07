"""B03-23A/B: pypdfium2 default fallback parser (DPQ-F01..F20).

These tests use the REAL pypdf and pypdfium2 libraries on synthetic fixtures (tests/pdf_fixtures.py);
fakes are used only for the embedding API / Supabase (Spy) and for fault injection. None of them is
skipped when the locked dependencies (requirements-dev.txt) are installed: pypdfium2 is a hard
import here on purpose, so a missing lock entry fails loudly instead of skipping.
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pypdfium2
import pytest

import scripts.ingest as ingest
import scripts.pdf_parsers as pp
from scripts.pdf_parsers import PARSERS, parse_pypdf, parse_pypdfium2, select_parser, try_parser
from scripts.pdf_quality import FAIL, PASS, WARN, Thresholds, evaluate_document
from tests import pdf_fixtures as fx
from tests.test_ingest_pipeline import BROKEN, GOOD_KO, Spy, fake_parser, run
from tests.test_pdf_quality import EN_PAGES, KO_PAGES, KOREA1_PAGES

KIT = Path(__file__).resolve().parent.parent
DROP_CAPS = [("A", "nchorage connector"), ("B", "ody support harness"), ("C", "onnector hook")]
DROP_BODY = ["Inspect the harness webbing before work at height.", "Check the lanyard, the hook and the buckles."]


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def gate(res, expected="ko"):
    return evaluate_document([(p.page, p.text, p.has_images) for p in res.pages], expected)


@pytest.fixture
def broken_pdf(tmp_path):  # Adobe-Korea1 Identity-H without /ToUnicode (the PoC defect class)
    return write(tmp_path, "broken.pdf", fx.korea1_without_tounicode_pdf(KOREA1_PAGES))


@pytest.fixture
def no_network(monkeypatch):
    def deny(*a, **k):
        raise AssertionError("network access")
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


# DPQ-F01 ------------------------------------------------------------------------------------
def test_f01_pypdfium2_korean(tmp_path):
    res = parse_pypdfium2(write(tmp_path, "ko.pdf", fx.korean_tounicode_pdf(KO_PAGES)))
    assert res.parser == "pypdfium2" and res.error is None
    assert [p.page for p in res.pages] == [1, 2]
    for page, lines in zip(res.pages, KO_PAGES):
        assert page.text.split("\n") == lines          # exact text, LF line endings, nothing added
    rep = gate(res)
    assert rep.status == PASS, rep.reasons()
    assert all(p.metrics["unexpected_script_ratio"] == 0 for p in rep.pages)


# DPQ-F02 ------------------------------------------------------------------------------------
def test_f02_pypdfium2_english(tmp_path):
    res = parse_pypdfium2(write(tmp_path, "en.pdf", fx.latin_pdf(EN_PAGES)))
    assert res.pages[0].text.split("\n") == EN_PAGES[0]
    assert gate(res, "en").status == PASS


# DPQ-F03 ------------------------------------------------------------------------------------
def test_f03_pypdfium2_korean_english_mixed(tmp_path):
    latin = [["Fall protection harness check"], ["Lanyard hook inspection"]]
    res = parse_pypdfium2(write(tmp_path, "mix.pdf", fx.korean_tounicode_pdf(KO_PAGES, latin)))
    assert "안전대 착용 전 점검사항 확인" in res.pages[0].text and "Fall protection harness check" in res.pages[0].text
    rep = gate(res)
    assert rep.status == PASS, rep.reasons()
    assert all(p.scripts.get("hangul") and p.scripts.get("latin") for p in rep.pages)


# DPQ-F04 ------------------------------------------------------------------------------------
def test_f04_missing_tounicode_korean_is_decoded(broken_pdf):
    res = parse_pypdfium2(broken_pdf)
    for page, lines in zip(res.pages, KOREA1_PAGES):
        assert page.text.split("\n") == lines          # Adobe-Korea1 CIDs mapped to the right Hangul
    assert gate(res).status == PASS
    assert gate(parse_pypdf(broken_pdf)).status == FAIL  # same file: pypdf reproduces the defect


# DPQ-F05 ------------------------------------------------------------------------------------
def test_f05_auto_falls_back_from_pypdf_to_pypdfium2(broken_pdf, tmp_path):
    sel = select_parser(broken_pdf, "auto")            # default registry, real libraries
    assert [(a.parser, a.status) for a in sel.attempts] == [("pypdf", FAIL), ("pypdfium2", PASS)]
    assert sel.chosen.parser == "pypdfium2" and sel.chosen.result.pages[0].text.split("\n") == KOREA1_PAGES[0]
    # pypdf PASS -> pypdfium2 is not even tried
    good = select_parser(write(tmp_path, "ko.pdf", fx.korean_tounicode_pdf(KO_PAGES)), "auto")
    assert [a.parser for a in good.attempts] == ["pypdf"] and good.chosen.parser == "pypdf"
    assert pp.AUTO_ORDER == ("pypdf", "pypdfium2")


# DPQ-F06 ------------------------------------------------------------------------------------
def test_f06_auto_uses_supported_parsers(broken_pdf, monkeypatch):
    spy = Spy()
    code, rep = run(broken_pdf, spy, dry_run=True)
    assert code == 0 and rep.parser == "pypdfium2" and rep.status == PASS and rep.chunks == 2
    assert [a["parser"] for a in rep.attempts] == ["pypdf", "pypdfium2"] and spy.events == []


# DPQ-F07 ------------------------------------------------------------------------------------
def test_f07_pypdfium2_quality_fail_blocks_loading(tmp_path):
    spy = Spy()   # real parsers: a scanned (image-only) document fails for pypdf AND pypdfium2
    code, rep = run(write(tmp_path, "scan.pdf", fx.image_only_pdf(2)), spy, allow_warn=True)
    assert code == 1 and rep.status == FAIL and rep.stage == "quality_gate"
    assert [(a["parser"], a["status"]) for a in rep.attempts] == [("pypdf", FAIL), ("pypdfium2", FAIL)]
    assert spy.events == [] and rep.embedding_calls == 0 and rep.db_writes == 0
    # injected: pypdf FAIL and pypdfium2 FAIL (garbled) -> blocked, nothing external
    parsers = {"pypdf": fake_parser("pypdf", [BROKEN]), "pypdfium2": fake_parser("pypdfium2", [BROKEN])}
    code, rep = run(write(tmp_path, "x.pdf", fx.latin_pdf([["x"]])), spy, parsers=parsers)
    assert code == 1 and spy.events == []


# DPQ-F08 / F09 ------------------------------------------------------------------------------
@pytest.mark.parametrize("pages", [[BROKEN], [""], ["안전대 ��� 점검 (cid:3)(cid:9)"]])
def test_f08_all_parsers_fail_zero_embedding_calls(tmp_path, pages):
    spy = Spy()
    parsers = {"pypdf": fake_parser("pypdf", pages), "pypdfium2": fake_parser("pypdfium2", pages)}
    code, rep = run(write(tmp_path, "x.pdf", fx.latin_pdf([["x"]])), spy, parsers=parsers, allow_warn=True)
    assert code == 1 and rep.embedding_calls == 0
    assert not [e for e in spy.events if e.startswith(("embed", "embedder"))]


def test_f09_all_parsers_fail_zero_db_writes(tmp_path):
    spy = Spy()
    code, rep = run(write(tmp_path, "scan.pdf", fx.image_only_pdf(1)), spy, allow_warn=True)  # real parsers
    assert code == 1 and rep.db_writes == 0 and spy.rows == {}
    assert not [e for e in spy.events if e.startswith(("db", "upsert"))]


# DPQ-F10 ------------------------------------------------------------------------------------
def test_f10_dry_run_makes_no_external_call(broken_pdf, no_network, monkeypatch, capsys):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: pytest.fail(".env read during dry-run"))
    spy = Spy()
    code = ingest.main([str(broken_pdf), "--dry-run"], embedder_factory=spy.embedder, db_factory=spy.db)
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and spy.events == []
    assert out["stage"] == "dry_run" and out["parser"] == "pypdfium2"
    assert out["embedding_calls"] == 0 and out["db_writes"] == 0
    assert "안전대" not in json.dumps(out, ensure_ascii=False)   # metrics only, never document text


# DPQ-F11 ------------------------------------------------------------------------------------
def test_f11_page_numbers_and_sha256_preserved(tmp_path):
    # page 2 empty: numbering must not shift (and the existing policy fails the document: EMPTY_TEXT)
    gap = parse_pypdfium2(write(tmp_path, "gap.pdf", fx.korea1_without_tounicode_pdf([KOREA1_PAGES[0], [], KOREA1_PAGES[1]])))
    assert [p.page for p in gap.pages] == [1, 2, 3] and gap.pages[1].text == ""
    assert gap.pages[2].text.split("\n") == KOREA1_PAGES[1]
    assert gate(gap).status == FAIL
    data = fx.korea1_without_tounicode_pdf([KOREA1_PAGES[0], KOREA1_PAGES[1], KOREA1_PAGES[0]])
    pdf = write(tmp_path, "three.pdf", data)
    spy = Spy()
    code, rep = run(pdf, spy, dry_run=True)                              # AUTO -> pypdfium2
    digest = hashlib.sha256(data).hexdigest()
    assert code == 0 and rep.parser == "pypdfium2"
    assert rep.sha256 == digest and pdf.read_bytes() == data          # source untouched
    assert rep.chunk_ids == [f"{digest}:{n}:0" for n in (1, 2, 3)]       # page numbers kept in ids
    assert [p["page"] for p in rep.pages] == [1, 2, 3]


# DPQ-F12 ------------------------------------------------------------------------------------
class _Closable:
    closed: list

    def close(self):
        self.closed.append(type(self).__name__)


def _fake_pdfium(closed, fail_on_text=True):
    class TextPage(_Closable):
        def get_text_range(self, *a):
            if fail_on_text:
                raise RuntimeError("injected extraction failure")
            return "x"

    class Page(_Closable):
        def get_textpage(self):
            return TextPage()

        def get_objects(self, **k):
            return iter(())

    class Doc(_Closable):
        def __init__(self, path):
            pass

        def __len__(self):
            return 2

        def __getitem__(self, i):
            return Page()

    for c in (TextPage, Page, Doc):
        c.closed = closed
    return Doc


def test_f12_parser_exception_releases_resources(monkeypatch, tmp_path):
    closed = []
    monkeypatch.setattr(pypdfium2, "PdfDocument", _fake_pdfium(closed))
    a = try_parser("pypdfium2", tmp_path / "x.pdf", "ko", Thresholds())
    assert a.status == FAIL and a.reasons == ["PARSE_ERROR:RuntimeError"]
    assert a.version.startswith(pypdfium2.version.PYPDFIUM_INFO.version)   # version recorded on failure too
    assert closed == ["TextPage", "Page", "Doc"]                            # closed although extraction raised


def test_f12_real_parse_releases_file_handle(tmp_path, broken_pdf):
    res = parse_pypdfium2(broken_pdf)
    assert res.pages
    moved = broken_pdf.rename(tmp_path / "moved.pdf")   # fails on Windows if a handle is left open
    os.remove(moved)
    assert not moved.exists()


def test_f12_pdfium_init_failure_is_parser_unavailable(monkeypatch, broken_pdf):
    def boom():
        raise OSError("simulated: cannot load PDFium shared library")
    monkeypatch.setattr(pp, "_pypdfium2_version", boom)
    a = try_parser("pypdfium2", broken_pdf, "ko", Thresholds())
    assert (a.version, a.status, a.reasons) == ("init-failed", FAIL, ["PARSER_UNAVAILABLE"])
    monkeypatch.setitem(sys.modules, "pypdfium2", None)
    a = try_parser("pypdfium2", broken_pdf, "ko", Thresholds())
    assert (a.version, a.reasons) == ("not-installed", ["PARSER_UNAVAILABLE"])
    # AUTO then blocks the defect document instead of crashing or loading garbled text
    spy = Spy()
    code, rep = run(broken_pdf, spy)
    assert code == 1 and spy.events == []


# DPQ-F13 ------------------------------------------------------------------------------------
@pytest.mark.parametrize("data", [b"%PDF-1.7\n" + b"\x00garbage" * 64,
                                  fx.korea1_without_tounicode_pdf(KOREA1_PAGES)[:120]])
def test_f13_damaged_pdf_is_a_parser_fail_not_a_crash(tmp_path, data):
    pdf = write(tmp_path, "damaged.pdf", data)
    a = try_parser("pypdfium2", pdf, "ko", Thresholds())
    assert a.status == FAIL and a.reasons[0].startswith(("PARSE_ERROR", "doc:", "p1:"))
    spy = Spy()
    code, rep = run(pdf, spy, allow_warn=True)
    assert code == 1 and spy.events == [] and rep.stage == "quality_gate"


def test_f13_not_a_pdf_is_rejected_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setitem(PARSERS, "pypdfium2", lambda p: pytest.fail("parser called for invalid input"))
    code, rep = run(write(tmp_path, "x.pdf", b"PK\x03\x04 zip"), Spy())
    assert code == 2 and rep.stage == "validate"


# DPQ-F14 ------------------------------------------------------------------------------------
def test_f14_image_only_pdf(tmp_path):
    res = parse_pypdfium2(write(tmp_path, "scan.pdf", fx.image_only_pdf(1)))
    assert res.pages[0].text.strip() == "" and res.pages[0].has_images is True
    rep = gate(res)
    assert rep.status == FAIL and "IMAGE_ONLY_PAGE" in {f.code for f in rep.pages[0].findings}


# DPQ-F15 ------------------------------------------------------------------------------------
def test_f15_cli_compatibility(broken_pdf, monkeypatch):
    p = ingest.build_parser()
    assert p.parse_args([str(broken_pdf), "--approved"]).parser == "auto"
    assert p.parse_args([str(broken_pdf), "--dry-run", "--parser", "pypdfium2"]).parser == "pypdfium2"
    monkeypatch.setenv("INGEST_PDF_PARSER", "pypdfium2")
    assert ingest.build_parser().parse_args([str(broken_pdf), "--approved"]).parser == "pypdfium2"
    with pytest.raises(SystemExit) as e:
        ingest.build_parser().parse_args([str(broken_pdf), "--parser", "ocr"])
    assert e.value.code == 2


def test_f15_script_invocation_with_default_auto(broken_pdf):
    env = {**os.environ, "OPENAI_BASE_URL": "http://127.0.0.1:9/blocked", "PYTHONIOENCODING": "utf-8"}
    env.pop("INGEST_PDF_PARSER", None)
    r = subprocess.run([sys.executable, "scripts/ingest.py", str(broken_pdf), "--dry-run"],
                       cwd=KIT, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["strategy"] == "auto" and out["parser"] == "pypdfium2" and out["stage"] == "dry_run"


# DPQ-F16 ------------------------------------------------------------------------------------
def test_f16_drop_cap_split_is_a_note_not_a_gate_warn(tmp_path):
    pdf = write(tmp_path, "dropcap.pdf", fx.drop_cap_pdf(DROP_CAPS, DROP_BODY))
    res = parse_pypdfium2(pdf)
    notes = res.pages[0].notes
    assert [n.split("'")[1] for n in notes] == ["A", "B", "C"] and all(n.startswith("DROP_CAP_SPLIT") for n in notes)
    assert "nchorage" in notes[0] and "26.0pt" in notes[0] and "17.0pt" in notes[0]
    raw_text = res.pages[0].text
    assert "A nchorage connector" in raw_text and "Anchorage" not in raw_text   # recorded, never repaired
    spy = Spy()
    code, rep = run(pdf, spy, strategy="pypdfium2", expected="en", dry_run=True)
    assert code == 0 and rep.status == PASS                    # a layout note does not WARN or block
    assert rep.layout_notes == [f"p1:{n}" for n in notes]
    assert not [f for p in rep.pages for f in p["findings"] if "DROP_CAP" in f["code"]]
    assert not [f for f in rep.document_findings if "DROP_CAP" in f["code"]]


def test_f16_no_false_drop_cap_on_uniform_text(tmp_path):
    assert parse_pypdfium2(write(tmp_path, "en.pdf", fx.latin_pdf(EN_PAGES))).pages[0].notes == []


# DPQ-F17 ------------------------------------------------------------------------------------


def test_f17_lock_files(tmp_path):
    def pins(name):
        return {l.split("==")[0].strip().lower(): l.split("==")[1].split(";")[0].strip()
                for l in (KIT / name).read_text(encoding="utf-8").splitlines()
                if "==" in l and not l.lstrip().startswith("#")}
    runtime, ingest_pins = pins("requirements.txt"), pins("requirements-ingest.txt")
    # Gate C / C-3 (IMP-44, verified on a Vercel Preview build): pypdfium2 moved from requirements-ingest.txt into the
    # runtime lock so online registration uses the same AUTO chain as local processing. Still one exact pin = installed.
    assert runtime["pypdfium2"] == pypdfium2.version.PYPDFIUM_INFO.version
    assert ingest_pins == {}                                # ingest = runtime (-r requirements.txt), no second pin
    assert "-r requirements.txt" in (KIT / "requirements-ingest.txt").read_text(encoding="utf-8")
    assert "-r requirements-ingest.txt" in (KIT / "requirements-dev.txt").read_text(encoding="utf-8")


# DPQ-F18 ------------------------------------------------------------------------------------
def test_f18_parser_versions_and_selection_reason_recorded(broken_pdf, tmp_path):
    spy = Spy()
    report = tmp_path / "r.json"
    code = ingest.main([str(broken_pdf), "--dry-run", "--report", str(report)],
                       embedder_factory=spy.embedder, db_factory=spy.db)
    r = json.loads(report.read_text(encoding="utf-8"))
    import pypdf
    pdfium_version = f"{pypdfium2.version.PYPDFIUM_INFO.version} (pdfium {pypdfium2.version.PDFIUM_INFO.build})"
    assert code == 0 and r["parser"] == "pypdfium2" and r["parser_version"] == pdfium_version
    assert [(a["parser"], a["version"], a["status"]) for a in r["attempts"]] == [
        ("pypdf", pypdf.__version__, FAIL), ("pypdfium2", pdfium_version, PASS)]
    assert r["selection_reason"].startswith("fallback: pypdf FAIL (") and r["selection_reason"].endswith("-> pypdfium2 PASS")
    assert "SCRIPT_MISMATCH" in r["selection_reason"] or "KOREAN_RATIO_LOW" in r["selection_reason"]


# DPQ-F19 ------------------------------------------------------------------------------------
def test_f19_warn_requires_explicit_approval(tmp_path):
    pdf = write(tmp_path, "short.pdf", fx.korean_tounicode_pdf([["안전대 점검"]]))   # LOW_TEXT -> WARN
    spy = Spy()
    code, rep = run(pdf, spy)                                  # real pypdf WARN -> pypdfium2 WARN
    assert [(a["parser"], a["status"]) for a in rep.attempts] == [("pypdf", WARN), ("pypdfium2", WARN)]
    assert code == 1 and rep.status == WARN and rep.message.startswith("BLOCKED") and spy.events == []
    code, rep = run(pdf, spy, allow_warn=True, dry_run=True)
    assert code == 0 and spy.events == []
    code, rep = run(pdf, spy, allow_warn=True)
    assert code == 0 and rep.parser == "pypdf"                 # tie -> the original parser is kept
    assert spy.events == ["embedder_factory", "db_factory", "embed:1", "upsert:1"]


# DPQ-F20 ------------------------------------------------------------------------------------
@pytest.mark.parametrize("strategy", ["auto", "pypdf", "pypdfium2"])
def test_f20_fail_cannot_be_bypassed(tmp_path, strategy, monkeypatch, capsys):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    pdf = write(tmp_path, "scan.pdf", fx.image_only_pdf(1))
    spy = Spy()
    code, rep = run(pdf, spy, strategy=strategy, approved=True, allow_warn=True)
    assert code == 1 and rep.status == FAIL and spy.events == []
    # the CLI with every permissive flag still blocks
    code = ingest.main([str(pdf), "--approved", "--allow-warn", "--parser", strategy],
                       embedder_factory=spy.embedder, db_factory=spy.db)
    assert code == 1 and spy.events == [] and "BLOCKED" in capsys.readouterr().err


def test_f20_chunk_gate_fail_cannot_be_bypassed(tmp_path):
    spy = Spy()   # page gate PASS, but a FAIL chunk still blocks under --allow-warn
    parsers = {"pypdf": fake_parser("pypdf", [GOOD_KO + " " + BROKEN * 6])}
    code, rep = run(write(tmp_path, "x.pdf", fx.latin_pdf([["x"]])), spy, parsers=parsers, allow_warn=True)
    assert code == 1 and spy.events == []


# eval_parsers: pypdfium2 comparison (real parsers, OFFLINE proxy; LIVE only with a fake embedder) --
def test_eval_offline_compares_pypdfium2_with_real_parsers(broken_pdf, no_network, monkeypatch):
    import scripts.eval_parsers as ev
    q = [{"question": "안전대 고리 정상 사용", "gold_pages": [2]}]
    r = ev.evaluate(broken_pdf, q, ev.CountingEmbedder(ev.offline_embed, False))
    res = r["results"]
    assert list(res) == ["pypdf", "pypdfium2", "auto"]
    assert r["mode"] == "OFFLINE" and r["external_api_calls_total"] == 0
    assert r["accuracy_kind"].startswith("LEXICAL PROXY ONLY")       # never reported as model accuracy
    assert res["pypdf"]["gate_status"] == FAIL and res["pypdfium2"]["gate_status"] == PASS
    assert res["auto"]["parser"] == "pypdfium2" and res["auto"]["selection_reason"].startswith("fallback:")
    assert res["pypdfium2"]["questions"][0]["gold_rank"] == 1
    assert all(v["embedding_api_calls"] == 0 for v in res.values())
    assert "안전대" not in json.dumps(r, ensure_ascii=False)


def test_eval_live_path_with_pypdfium2_uses_fake_embedder_only(broken_pdf, tmp_path, no_network):
    import scripts.eval_parsers as ev
    qf = tmp_path / "q.json"
    qf.write_text(json.dumps([{"question": "안전대 고리", "gold_pages": [2]}], ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "r.json"
    calls = []
    fake = lambda: (lambda texts: calls.append(len(texts)) or ev.offline_embed(texts))   # stands in for the API
    assert ev.main([str(broken_pdf), "--questions", str(qf), "--mode", "live", "--approve-live-api-cost",
                    "--strategies", "pypdfium2,auto", "--out", str(out)], live_factory=fake) == 0
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["mode"] == "LIVE" and r["accuracy_kind"].startswith("model retrieval accuracy")
    assert r["external_api_calls_total"] == len(calls) == 3          # questions + 2 strategies x chunks
    with pytest.raises(SystemExit):                                   # still needs the approval switch
        ev.main([str(broken_pdf), "--questions", str(qf), "--mode", "live"], live_factory=fake)
