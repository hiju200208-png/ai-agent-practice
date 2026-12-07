"""Data Quality Gate tests (DPQ-01..06, 18, 19). Offline; synthetic fixtures only."""
import importlib.util

import pytest

from scripts.pdf_parsers import parse_pypdf
from scripts.pdf_quality import (FAIL, PASS, WARN, Thresholds, char_script, evaluate_document,
                                 evaluate_text)
from tests import pdf_fixtures as fx


KO_PAGES = [["안전대 착용 전 점검사항 확인", "죔줄 고리 벨트 상태 확인", "추락 방지 작업 주요 조치"],
            ["보호구 착용 상태 점검", "높이 작업 비상 조치 확인", "안전대 고리 정상 상태"]]
# Only characters with a known Adobe-Korea1 CID (tests/pdf_fixtures.py::KOREA1_CIDS).
KOREA1_PAGES = [["안전대 착용 전 점검사항 확인", "죔줄 고리 벨트 정상 확인", "추락 방지 작업 주요 조치"],
                ["보호구 착용 사항 점검", "높이 작업 비상 조치 확인", "안전대 고리 정상 사용"]]
EN_PAGES = [["Fall protection checklist before work at height.",
             "Inspect the harness webbing, buckles and the lanyard hook."]]


def codes(q):
    return {f.code for f in q.findings}


def doc(parse_result, expected="ko"):
    return evaluate_document([(p.page, p.text, p.has_images) for p in parse_result.pages], expected)


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return p


# DPQ-01 -------------------------------------------------------------------------------------
def test_dpq01_korean_pdf_pypdf(tmp_path):
    res = parse_pypdf(write(tmp_path, "ko.pdf", fx.korean_tounicode_pdf(KO_PAGES)))
    assert [p.page for p in res.pages] == [1, 2]
    assert "안전대 착용 전 점검사항 확인" in res.pages[0].text
    rep = doc(res)
    assert rep.status == PASS, rep.reasons()
    assert all(p.metrics["unexpected_script_ratio"] == 0 for p in rep.pages)




# DPQ-02 -------------------------------------------------------------------------------------
def test_dpq02_english_pdf(tmp_path):
    res = parse_pypdf(write(tmp_path, "en.pdf", fx.latin_pdf(EN_PAGES)))
    assert "Inspect the harness webbing" in res.pages[0].text
    assert doc(res, "en").status == PASS
    assert doc(res, "auto").status == PASS
    # An English document declared as Korean is not "broken": only a WARN about the language.
    ko = doc(res, "ko")
    assert ko.status == WARN and {f.code for f in ko.findings} == {"KOREAN_RATIO_LOW"}


# DPQ-03 -------------------------------------------------------------------------------------
def test_dpq03_mixed_korean_english_pdf(tmp_path):
    latin = [["Anchorage, Body support, Connector (ABC)"], ["PPE: full body harness, EN 361"]]
    res = parse_pypdf(write(tmp_path, "mix.pdf", fx.korean_tounicode_pdf(KO_PAGES, latin)))
    assert "Body support" in res.pages[0].text and "안전대" in res.pages[0].text
    rep = doc(res)
    assert rep.status == PASS, rep.reasons()
    assert rep.pages[0].scripts["latin"] > 0 and rep.pages[0].scripts["hangul"] > 0


# DPQ-04 -------------------------------------------------------------------------------------
def test_dpq04_broken_korean_from_cid_font_without_tounicode(tmp_path):
    """The PoC defect class: Adobe-Korea1 Identity-H font without /ToUnicode -> pypdf garbles."""
    res = parse_pypdf(write(tmp_path, "broken.pdf", fx.korea1_without_tounicode_pdf(KOREA1_PAGES)))
    assert "안전대" not in res.pages[0].text
    rep = doc(res)
    assert rep.status == FAIL
    assert "SCRIPT_MISMATCH" in codes(rep.pages[0])
    assert "FAILED_PAGES" in codes(rep)


@pytest.mark.parametrize("text,code", [
    ("ЖЗЙ ФЫЯ شمس ظلام " * 4, "SCRIPT_MISMATCH"),      # synthetic mixed-script sample
    ("ㅇㅏㄴㅈㅓㄴㄷㅐ ㅊㅏㄱㅇㅛㅇ ㅈㅓㅁㄱㅓㅁ 안전", "HANGUL_JAMO_SPLIT"),
    ("안전대 (cid:12)(cid:57)(cid:301) 점검 (cid:4)(cid:4)", "BROKEN_PATTERN"),
    ("안전대 착용 � 점검 � 사항 � 확인 작업", "REPLACEMENT_CHAR"),
    ("안전대 착용  점검사항 확인 작업 주요", "INVALID_CHAR"),
])
def test_dpq04_broken_text_patterns(text, code):
    q = evaluate_text(text, "ko")
    assert q.status == FAIL and code in codes(q), q.findings


# DPQ-05 -------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["", "   \n\t  ", "\n\f\n"])
def test_dpq05_empty_text_fails(text):
    q = evaluate_text(text)
    assert q.status == FAIL and codes(q) == {"EMPTY_TEXT"}


def test_dpq05_short_text_warns_and_empty_document_fails():
    assert codes(evaluate_text("안전대 점검")) == {"LOW_TEXT"}
    rep = evaluate_document([(1, "", None), (2, "", None)])
    assert rep.status == FAIL and "FAILED_PAGES" in codes(rep)
    assert evaluate_document([]).status == FAIL


# DPQ-06 -------------------------------------------------------------------------------------
def test_dpq06_image_only_pdf(tmp_path):
    res = parse_pypdf(write(tmp_path, "scan.pdf", fx.image_only_pdf(2)))
    assert [p.has_images for p in res.pages] == [True, True]
    rep = doc(res)
    assert rep.status == FAIL
    assert all(codes(p) == {"IMAGE_ONLY_PAGE"} for p in rep.pages)




# DPQ-18 boundaries: value <= warn -> none; warn < value < fail -> WARN; value >= fail -> FAIL ----
def _ko_with(n_other: int, other: str, total: int = 100) -> str:
    return "가" * (total - n_other) + other * n_other


@pytest.mark.parametrize("n,expected", [(5, PASS), (6, WARN), (19, WARN), (20, FAIL)])
def test_dpq18_script_mismatch_boundaries(n, expected):
    q = evaluate_text(_ko_with(n, "Ж"), "ko")
    assert q.metrics["unexpected_script_ratio"] == n / 100
    assert q.status == expected


@pytest.mark.parametrize("n,expected", [(5, PASS), (6, WARN), (19, WARN), (20, FAIL)])
def test_dpq18_invalid_char_boundaries(n, expected):
    text = "가" * (1000 - 2 * n) + "가" * n  # interleaved, so no repeated-glyph run
    q = evaluate_text(text, "ko")
    assert q.nonspace == 1000
    assert q.status == expected, q.findings


@pytest.mark.parametrize("n,expected", [(0, PASS), (1, WARN), (2, FAIL)])
def test_dpq18_replacement_boundaries(n, expected):
    text = "가나" * 100  # 200 non-space chars; replacements kept apart (no run pattern)
    text = "".join(c + ("�" if i < n else "") for i, c in enumerate(text[: 200 - n]))
    q = evaluate_text(text, "ko")
    assert q.nonspace == 200 and q.status == expected


@pytest.mark.parametrize("n,expected", [(0, FAIL), (1, WARN), (19, WARN), (20, PASS)])
def test_dpq18_min_chars_boundaries(n, expected):
    assert evaluate_text("가" * n).status == expected


@pytest.mark.parametrize("scripts,expected", [("가Aж", PASS), ("가Aжا", FAIL)])
def test_dpq18_fragmentation_boundary(scripts, expected):
    assert evaluate_text("".join(c * 25 for c in scripts), "auto").status == expected


def test_dpq18_thresholds_are_configurable():
    text = _ko_with(10, "Ж")
    assert evaluate_text(text, "ko").status == WARN
    assert evaluate_text(text, "ko", Thresholds(unexpected_warn=0.10)).status == PASS
    assert evaluate_text(text, "ko", Thresholds(unexpected_fail=0.10)).status == FAIL
    with pytest.raises(ValueError):
        evaluate_text(text, "fr")


# DPQ-19 multilingual documents are not flagged as broken ------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("산업안전보건법(産業安全保健法) 제32조: 안전대(安全帶) 착용. 허용 오차 ±5 μm, 저항 10 Ω, 온도 25 °C ① ② ※ → •", "ko"),
    ("안전대 착용 전 점검사항: Full Body Harness, D-ring, Shock Absorber, KS/EN 361 인증 확인", "ko"),
    ("Le café naïve résumé — Größe, Ærøskøbing, São Paulo, Dvořák; fiancée façade jalapeño.", "en"),
    ("安全帯の点検 チェックリスト 안전대 점검 Safety harness 安全带检查", "auto"),
    ("Проверка страховочной привязи перед работой на высоте. Check the harness first.", "auto"),
    ("فحص حزام الأمان قبل العمل على المرتفعات Check the harness before work at height", "auto"),
    ("Ζώνη ασφαλείας: έλεγχος πριν από την εργασία σε ύψος. Harness inspection checklist.", "auto"),
])
def test_dpq19_multilingual_not_false_positive(text, expected):
    q = evaluate_text(text, expected)
    assert q.status == PASS, q.findings


def test_dpq19_korean_with_some_japanese_is_not_fail():
    # A short Japanese quotation in a Korean document is at most a WARN, never FAIL.
    q = evaluate_text("안전대 착용 전 점검사항을 확인하고 작업을 시작합니다. 引用: あんぜん", "ko")
    assert q.status in (PASS, WARN)


def test_char_script_classification():
    assert [char_script(c) for c in "가ㄱ安Aaあアж1 .※"] == [
        "hangul", "hangul_jamo", "han", "latin", "latin", "hiragana", "katakana", "cyrillic", None, None, None, None]
