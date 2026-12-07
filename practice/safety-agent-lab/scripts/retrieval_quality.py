"""Small synthetic retrieval-quality set: similar-but-wrong documents, an unrelated document,
an outdated version, unrelated questions and cross-category questions.

Run it in a separate clean checkout/DB: these documents add more chunks per category and
would change the answers of the main classroom evaluation (synthetic-v1.json).

    ./.venv/Scripts/python.exe scripts/retrieval_quality.py generate
    ./.venv/Scripts/python.exe scripts/retrieval_quality.py seed
    ./.venv/Scripts/python.exe scripts/retrieval_quality.py eval [--mcp]

`eval` uses the active embedding mode: OFFLINE hash vectors (lexical, free) or approved
provider embeddings (REAL_DATA). With --mcp every search goes through the MCP stdio server.
All content is fictional training data, not safety guidance.
"""
import argparse
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FOLDER = ROOT / "data" / "retrieval"
DATASET = ROOT / "evaluation" / "retrieval-v1.json"
HEADER = "가상 교육용 자료 - 실제 안전 기준이 아님."
DOCS = [  # document_id, category, file, lines
    ("RQ-FALL-RAIL-A", "fall", "rail-a.pdf", ["A동 가상 작업발판 난간 규칙.", "난간 확인 코드 FG-110.", "작업 시작 전 난간 고정 상태를 점검한다."]),
    ("RQ-FALL-RAIL-B", "fall", "rail-b.pdf", ["B동 가상 작업발판 난간 규칙.", "난간 확인 코드 FG-095.", "작업 시작 전 난간 고정 상태를 점검한다."]),
    ("RQ-FALL-NET", "fall", "net-v1.pdf", ["가상 안전망 점검 주기 안내.", "안전망은 7일마다 점검한다.", "점검 코드 NET-07."]),
    ("RQ-EQP-CRANE-A", "equipment", "crane-a.pdf", ["A동 가상 타워크레인 일일 점검.", "점검 코드 CR-310.", "와이어 마모와 브레이크 작동을 확인한다."]),
    ("RQ-EQP-CRANE-B", "equipment", "crane-b.pdf", ["B동 가상 타워크레인 일일 점검.", "점검 코드 CR-270.", "와이어 마모와 브레이크 작동을 확인한다."]),
    ("RQ-EQP-FORK", "equipment", "fork.pdf", ["가상 지게차 운행 구역 표시 안내.", "표시 코드 FK-12.", "보행 통로와 지게차 운행 구역을 분리한다."]),
    ("RQ-MGT-TBM-A", "management", "tbm-a.pdf", ["A동 가상 작업 전 안전회의 기록.", "기록 코드 TB-501.", "참석자 서명과 당일 위험요인을 기록한다."]),
    ("RQ-MGT-TBM-B", "management", "tbm-b.pdf", ["B동 가상 작업 전 안전회의 기록.", "기록 코드 TB-488.", "참석자 서명과 당일 위험요인을 기록한다."]),
    ("RQ-MGT-CAFE", "management", "cafe.pdf", ["가상 현장 식당 주간 메뉴 안내.", "안내 코드 MENU-3.", "월요일 비빔밥, 화요일 잔치국수."]),
    ("RQ-ACC-SLIP-A", "accidents", "slip-a.pdf", ["A동 가상 사고 사례: 우천 시 계단 미끄럼.", "사례 코드 AC-201.", "미끄럼 방지 매트 설치로 개선했다."]),
    ("RQ-ACC-SLIP-B", "accidents", "slip-b.pdf", ["B동 가상 사고 사례: 우천 시 계단 미끄럼.", "사례 코드 AC-176.", "계단 조명 보강으로 개선했다."]),
    ("RQ-ACC-ELEC", "accidents", "elec.pdf", ["가상 사고 사례: 임시 분전반 감전 위험.", "사례 코드 AC-330.", "누전 차단기 시험으로 개선했다."]),
]
REVISION = ("RQ-FALL-NET", "fall", "net-v2.pdf", ["가상 안전망 점검 주기 안내(개정).", "안전망은 14일마다 점검한다.", "점검 코드 NET-14."])
QUESTIONS = [
    # type: routed (category given), unrelated / cross (search all categories)
    {"id": "R1", "type": "routed", "category": "fall", "question": "A동 작업발판 난간 확인 코드는 무엇인가?", "expected": ["RQ-FALL-RAIL-A"], "distractor": "RQ-FALL-RAIL-B"},
    {"id": "R2", "type": "routed", "category": "fall", "question": "B동 작업발판 난간 확인 코드는 무엇인가?", "expected": ["RQ-FALL-RAIL-B"], "distractor": "RQ-FALL-RAIL-A"},
    {"id": "R3", "type": "routed", "category": "equipment", "question": "A동 타워크레인 일일 점검 코드는?", "expected": ["RQ-EQP-CRANE-A"], "distractor": "RQ-EQP-CRANE-B"},
    {"id": "R4", "type": "routed", "category": "management", "question": "A동 작업 전 안전회의 기록 코드는?", "expected": ["RQ-MGT-TBM-A"], "distractor": "RQ-MGT-TBM-B"},
    {"id": "R5", "type": "routed", "category": "accidents", "question": "A동 우천 시 계단 미끄럼 사고 사례 코드는?", "expected": ["RQ-ACC-SLIP-A"], "distractor": "RQ-ACC-SLIP-B"},
    {"id": "R6", "type": "routed", "category": "equipment", "question": "지게차 운행 구역 표시 코드는?", "expected": ["RQ-EQP-FORK"]},
    {"id": "R7", "type": "routed", "category": "accidents", "question": "임시 분전반 감전 사례 코드는?", "expected": ["RQ-ACC-ELEC"]},
    {"id": "R8", "type": "routed", "category": "management", "question": "현장 식당 메뉴 안내 코드는?", "expected": ["RQ-MGT-CAFE"]},
    {"id": "V1", "type": "routed", "category": "fall", "question": "안전망은 며칠마다 점검하나?", "expected": ["RQ-FALL-NET"], "version": "latest"},
    {"id": "U1", "type": "unrelated", "category": None, "question": "오늘 서울 날씨는 어떤가?", "expected": []},
    {"id": "U2", "type": "unrelated", "category": None, "question": "주식 투자 종목을 추천해 줘.", "expected": []},
    {"id": "U3", "type": "unrelated", "category": None, "question": "파이썬 리스트를 정렬하는 방법은?", "expected": []},
    {"id": "X1", "type": "cross", "category": None, "question": "와이어 마모와 브레이크를 확인하는 점검", "expected": ["RQ-EQP-CRANE-A", "RQ-EQP-CRANE-B"], "expected_category": "equipment"},
    {"id": "X2", "type": "cross", "category": None, "question": "누전 차단기 시험으로 개선한 사례", "expected": ["RQ-ACC-ELEC"], "expected_category": "accidents"},
    {"id": "X3", "type": "cross", "category": None, "question": "참석자 서명과 위험요인 기록", "expected": ["RQ-MGT-TBM-A", "RQ-MGT-TBM-B"], "expected_category": "management"},
    {"id": "X4", "type": "cross", "category": None, "question": "안전망 점검 주기", "expected": ["RQ-FALL-NET"], "expected_category": "fall"},
]


def write_pdf(path, lines):
    import pymupdf
    from common import FIXTURE_SUBJECT

    if path.exists():
        return
    with pymupdf.open() as pdf:
        pdf.set_metadata({"subject": FIXTURE_SUBJECT})
        page = pdf.new_page()
        for index, line in enumerate([HEADER, *lines]):
            page.insert_text((45, 70 + index * 22), line, fontname="korea", fontsize=12)
        pdf.save(path, no_new_id=True)


def generate():
    FOLDER.mkdir(parents=True, exist_ok=True)
    rows = []
    for doc, category, name, lines in DOCS + [REVISION]:
        path = FOLDER / name
        write_pdf(path, lines)
        rows.append({"document_id": doc, "category": category, "file": name,
                     "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "revision": name == REVISION[2]})
    (FOLDER / "manifest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    DATASET.write_text(json.dumps({"dataset_id": "safety-retrieval", "dataset_version": "1",
                                   "data_type": "synthetic", "questions": QUESTIONS},
                                  ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rows


def seed():
    from pipeline import activate_version, ingest

    results = []
    for row in generate():
        args = (row["document_id"], row["category"], "Synthetic " + row["document_id"],
                "https://example.invalid/retrieval/" + row["document_id"], FOLDER / row["file"], row["sha256"])
        outcome = ingest(*args, activate=not row["revision"])
        if row["revision"] and outcome["status"] == "SUCCESS":
            outcome["activation"] = activate_version(row["document_id"], outcome["version"])
        results.append({"document_id": row["document_id"], "file": row["file"],
                        **{k: outcome.get(k) for k in ("status", "version", "embedding_calls", "chunks", "activation")}})
    return results


def searcher(use_mcp):
    from common import CATEGORIES

    if use_mcp:
        from mcp_client import search_tools

        def search(category, query):
            return asyncio.run(search_tools([category], query))
    else:
        from retrieval import search as local

        def search(category, query):
            return local(category, query, 5)
    return CATEGORIES, search


def evaluate(use_mcp):
    from common import current_mode, db, processing_version

    categories, search = searcher(use_mcp)
    with db() as connection:
        active = {r["id"]: r["active_version"] for r in connection.execute("SELECT id,active_version FROM documents")}
    rows = []
    for q in json.loads(DATASET.read_text(encoding="utf-8"))["questions"]:
        start = time.perf_counter()
        scopes = [q["category"]] if q["category"] else list(categories)
        hits = []
        for category in scopes:
            hits += search(category, q["question"])
        hits.sort(key=lambda h: -float(h["score"]))
        ranked = [h["document_id"] for h in hits]
        row = {"id": q["id"], "type": q["type"], "searches": len(scopes),
               "elapsed_ms": round((time.perf_counter() - start) * 1000),
               "top": [{"document_id": h["document_id"], "version": h["version"], "page": h["page"],
                        "category": h["category"], "score": round(float(h["score"]), 4)} for h in hits[:5]],
               "top_score": round(float(hits[0]["score"]), 4) if hits else None}
        if q["expected"]:
            row["hit_at_1"] = bool(ranked) and ranked[0] in q["expected"]
            row["hit_at_5"] = any(d in q["expected"] for d in ranked[:5])
            row["active_version_only"] = all(h["version"] == active.get(h["document_id"]) for h in hits)
        if q.get("distractor"):
            first = {d: ranked.index(d) for d in set(ranked)}
            row["beats_distractor"] = first.get(q["expected"][0], 99) < first.get(q["distractor"], 99)
        if q["type"] == "cross":
            row["top1_category_ok"] = bool(hits) and hits[0]["category"] == q["expected_category"]
        rows.append(row)

    def rate(key, subset):
        values = [r[key] for r in subset if key in r]
        return f"{sum(values)}/{len(values)}" if values else None

    answerable = [r for r in rows if r["type"] != "unrelated"]
    # No hit above LAB_MIN_SCORE counts as score 0 (nothing retrieved).
    relevant_top = [r["top_score"] or 0.0 for r in answerable if r.get("hit_at_1")]
    unrelated_top = [r["top_score"] or 0.0 for r in rows if r["type"] == "unrelated"]
    summary = {
        "mode": current_mode(), "processing_version": processing_version(), "mcp": use_mcp,
        "hit_at_1": rate("hit_at_1", answerable), "hit_at_5 (evidence coverage)": rate("hit_at_5", answerable),
        "similar_but_wrong_ranked_lower": rate("beats_distractor", rows),
        "outdated_version_excluded": rate("active_version_only", answerable),
        "cross_category_top1": rate("top1_category_ok", rows),
        "lowest_relevant_top_score": min(relevant_top) if relevant_top else None,
        "highest_unrelated_top_score": max(unrelated_top) if unrelated_top else None,
        "unrelated_separable": (min(relevant_top) > max(unrelated_top)) if relevant_top and unrelated_top else None,
        "search_calls": sum(r["searches"] for r in rows),
    }
    out = ROOT / "data" / "results"
    out.mkdir(parents=True, exist_ok=True)
    name = f"retrieval-{summary['mode'].lower()}{'-mcp' if use_mcp else ''}.json"
    (out / name).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"summary": summary, "rows": rows, "saved": f"data/results/{name}"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("generate", "seed", "eval"))
    parser.add_argument("--mcp", action="store_true")
    args = parser.parse_args()
    if args.command == "generate":
        result = {"documents": len(generate()), "folder": "data/retrieval", "dataset": "evaluation/retrieval-v1.json"}
    elif args.command == "seed":
        result = seed()
    else:
        result = evaluate(args.mcp)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
