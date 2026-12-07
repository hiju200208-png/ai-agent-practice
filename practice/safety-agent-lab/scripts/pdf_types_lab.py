"""Six PDF types: extraction check against ground truth, and Baseline/Improved/Advanced comparison.

Run in a separate checkout/DB (like retrieval_quality.py): the extra documents share the four
categories with the 12-question classroom set.

    ./.venv/Scripts/python.exe scripts/generate_pdf_types.py          # 8 PDFs + 30 questions
    ./.venv/Scripts/python.exe scripts/pdf_types_lab.py verify        # PDF -> structure vs truth
    ./.venv/Scripts/python.exe scripts/pdf_types_lab.py chunks --doc TYPE-TABLE --strategy baseline
    ./.venv/Scripts/python.exe scripts/pdf_types_lab.py compare       # 3 strategies, same questions
    ./.venv/Scripts/python.exe scripts/pdf_types_lab.py seed --strategy advanced   # for API/MCP/Agent
    ./.venv/Scripts/python.exe scripts/pdf_types_lab.py export-eval   # evaluate.py file with versions

`compare` ingests every document once per strategy through pipeline.ingest (parse -> chunk ->
embed -> PostgreSQL), activates that strategy's versions, and asks the 30 questions through
retrieval.search (pgvector). Answers come from the deterministic reader (reader.py), never from
a language model. Results: data/results/pdf-types-*.json.
"""
import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FOLDER = ROOT / "data" / "pdf_types"
RESULTS = ROOT / "data" / "results"
DATASET = ROOT / "evaluation" / "extended-v1.json"
NUMBER_UNIT = re.compile(r"-?\d+(?:[.,]\d+)?(?:\s?(?:%|kg|cm|m/s|℃|days?|일|분|건|명|C))?")


def manifest():
    return json.loads((FOLDER / "manifest.json").read_text(encoding="utf-8"))


def truth():
    return json.loads((FOLDER / "ground_truth.json").read_text(encoding="utf-8"))


def lev(a, b):
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def text_metrics(expected_lines, extracted):
    """CER with and without spaces, missing characters, numbers+units, line order, Hangul count."""
    expected = "\n".join(expected_lines)
    squash = lambda s: re.sub(r"\s+", "", s)  # noqa: E731
    e, x = squash(expected), squash(extracted)
    missing = Counter(e) - Counter(x)
    numbers = [n.replace(" ", "") for n in NUMBER_UNIT.findall(expected)]
    position, ordered = 0, True
    for line in expected_lines:
        found = x.find(squash(line), position)
        if found < 0:
            ordered = False
            break
        position = found + len(squash(line))
    hangul = lambda s: sum("가" <= ch <= "힣" for ch in s)  # noqa: E731
    ew, xw = expected.split(), extracted.split()
    return {
        "wer": round(lev(ew, xw) / max(len(ew), 1), 4),
        "cer": round(lev(" ".join(expected.split()), " ".join(extracted.split())) / max(len(" ".join(expected.split())), 1), 4),
        "cer_ignoring_spaces": round(lev(e, x) / max(len(e), 1), 4),
        "missing_chars": sum(missing.values()), "missing_sample": "".join(sorted(missing.elements()))[:30],
        "numbers_units_preserved": f"{sum(n in x for n in numbers)}/{len(numbers)}",
        "line_order_preserved": ordered,
        "hangul_expected": hangul(e), "hangul_extracted": hangul(x),
        "replacement_chars": extracted.count("�"),
    }


def analyze(name):
    import pymupdf

    from extraction import analyze_page, summarize

    with pymupdf.open(FOLDER / name) as document:
        pages = [analyze_page(page) for page in document]
    return pages, summarize(pages)


def element_text(page):
    parts = []
    for element in page["elements"]:
        if element["type"] in ("heading", "paragraph", "footnote"):
            parts.append(element["text"])
        elif "ocr" in element:
            parts.extend(line["text"] for line in element["ocr"]["lines"])
    return "\n".join(parts)


def verify():
    gt = truth()
    report = []
    for row in manifest():
        doc, name = row["document_id"], row["file"]
        started = time.perf_counter()
        pages, summary = analyze(name)
        item = {"document_id": doc, "file": name, "language": row["language"], "expected_type": row["pdf_type"],
                "detected_type": summary["document_type"], "page_types": summary["page_types"],
                "ocr_engine": summary["ocr_engine"], "elapsed_ms": round((time.perf_counter() - started) * 1000)}
        g = gt[doc]
        if "pages" in g:  # text PDFs
            item["structured_text"] = text_metrics(g["pages"]["1"], element_text(pages[0]))
            item["plain_text_get_text"] = text_metrics(g["pages"]["1"], pages[0]["raw_text"])
            item["blank_page_reported"] = pages[1]["page_type"] == "blank"
        if "tables" in g:
            item["tables"] = []
            for table in g["tables"]:
                found = [e for e in pages[table["page"] - 1]["elements"] if e["type"] == "table"]
                got = found[0] if found else None
                cells = [c for r in table["rows"] for c in r]
                got_cells = [c for r in (got["rows"] if got else []) for c in r]
                item["tables"].append({
                    "page": table["page"], "detected": bool(got),
                    "shape_expected": [len(table["rows"]) + 1, len(table["header"])],
                    "shape_extracted": [got["n_rows"], got["n_cols"]] if got else None,
                    "header_exact": bool(got) and got["header"] == table["header"],
                    "data_cells_correct": f"{sum(a == b for a, b in zip(cells, got_cells))}/{len(cells)}",
                    "title_exact": bool(got) and got["title"] == table["title"],
                })
        if "charts" in g:
            item["charts"] = []
            for chart in g["charts"]:
                found = [e for e in pages[chart["page"] - 1]["elements"] if e["type"] == "chart"]
                got = {p["label"]: p["value"] for p in found[0]["points"]} if found else {}
                images = [e for e in pages[chart["page"] - 1]["elements"] if e["type"] == "image"]
                item["charts"].append({
                    "page": chart["page"], "kind": chart["kind"], "vector_chart_detected": bool(found),
                    "points_correct": f"{sum(got.get(l) == v for l, v in chart['points'])}/{len(chart['points'])}",
                    "title_exact": bool(found) and found[0]["title"] == chart["title"],
                    "raster_status": "RASTER_NOT_PARSED (values not extracted)" if chart["kind"] == "raster" and images and not found else None,
                    "raster_ocr_lines": [l["text"] for i in images for l in i["ocr"]["lines"]] if chart["kind"] == "raster" else None,
                })
        if "images" in g:
            image = [e for e in pages[0]["elements"] if e["type"] == "image"]
            ocr_text = "\n".join(l["text"] for l in image[0]["ocr"]["lines"]) if image else ""
            item["image"] = {"detected": bool(image), "bbox": image[0]["bbox"] if image else None,
                             "caption": image[0]["caption"] if image else None,
                             "ocr_status": image[0]["ocr"]["status"] if image else None,
                             "ocr_vs_labels": text_metrics(g["images"][0]["labels"], ocr_text),
                             "visual_only_facts": g["images"][0]["visual_only"],
                             "visual_description": image[0]["visual_description"] if image else None}
        if "ocr_pages" in g:
            item["ocr_pages"] = []
            for number, spec in g["ocr_pages"].items():
                page = pages[int(number) - 1]
                element = next((e for e in page["elements"] if e["type"] == "ocr_text"), None)
                lines = element["ocr"]["lines"] if element else []
                item["ocr_pages"].append({
                    "page": int(number), "render_dpi": spec["dpi"], "detected_scanned": page["page_type"] == "scanned",
                    "text_layer_chars": page["chars"], "ocr_status": element["ocr"]["status"] if element else None,
                    "mean_confidence": element["ocr"]["mean_confidence"] if element else None,
                    "low_confidence_lines": [l["text"] for l in lines if l["low_confidence"]],
                    **text_metrics(spec["lines"], "\n".join(l["text"] for l in lines)),
                })
        if doc == "TYPE-MIXED":
            page = pages[0]
            body = [e["text"] for e in page["elements"] if e["type"] == "paragraph"]
            table = next((e for e in page["elements"] if e["type"] == "table"), None)
            chart = next((e for e in page["elements"] if e["type"] == "chart"), None)
            image = next((e for e in page["elements"] if e["type"] == "image"), None)
            footnote = [e["text"] for e in page["elements"] if e["type"] == "footnote"]
            raw_lines = [l.strip() for l in page["raw_text"].splitlines() if l.strip()]
            expected_order = g["reading_order"]
            item["mixed"] = {
                "two_column_detected": page["two_column"],
                "body_order_structured": body == expected_order,
                "body_order_plain_get_text": [l for l in raw_lines if l in expected_order] == expected_order,
                "table_cells_correct": bool(table) and table["rows"] == g["table"]["rows"],
                "chart_points_correct": bool(chart) and [[p["label"], p["value"]] for p in chart["points"]] == g["chart"]["points"],
                "figure_ocr": [l["text"] for l in image["ocr"]["lines"]] if image else None,
                "footnote_detected": footnote == [g["footnote"]],
                "table_text_also_in_body": any(c in " ".join(body) for r in g["table"]["rows"] for c in r if len(c) > 1),
            }
        report.append(item)
    out = RESULTS / "pdf-types-verify.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"saved": str(out.relative_to(ROOT)), "documents": report}


def ingest_all(strategy, activate):
    from pipeline import activate_version, ingest

    os.environ["LAB_CHUNKING"] = strategy
    rows = []
    for row in manifest():
        started = time.perf_counter()
        try:
            outcome = ingest(row["document_id"], row["category"], "Synthetic " + row["document_id"],
                             "https://example.invalid/pdf-types/" + row["document_id"], FOLDER / row["file"],
                             row["sha256"], activate=False)
        except ValueError as exc:  # e.g. baseline on a scanned PDF: nothing searchable to store
            rows.append({"document_id": row["document_id"], "status": "FAILED", "error": str(exc), "version": None,
                         "chunks": 0, "embedding_calls": 0, "elapsed_ms": round((time.perf_counter() - started) * 1000)})
            continue
        elapsed = round((time.perf_counter() - started) * 1000)
        activation = activate_version(row["document_id"], outcome["version"]) if activate else None
        rows.append({"document_id": row["document_id"], "status": outcome["status"], "version": outcome["version"],
                     "chunks": outcome.get("chunks"), "embedding_calls": outcome.get("embedding_calls"),
                     "content_types": outcome.get("content_types"), "elapsed_ms": elapsed, "activation": activation})
    return rows


def chunk_stats(versions):
    from common import db

    with db() as connection:
        rows = connection.execute(
            "SELECT content_type,count(*) AS n,sum(octet_length(content)) AS bytes,max(length(content)) AS longest,"
            "round(avg(length(content))) AS mean_chars,min(length(content)) AS shortest"
            " FROM chunks WHERE version_id = ANY(%s) GROUP BY content_type ORDER BY content_type", (versions,)).fetchall()
        sample = connection.execute(
            "SELECT content FROM chunks c JOIN versions v ON v.id=c.version_id WHERE v.id = ANY(%s)"
            " AND v.document_id='TYPE-TEXT-KO' ORDER BY c.page,c.chunk_index LIMIT 1", (versions,)).fetchone()
    return ({r["content_type"]: {"chunks": r["n"], "utf8_bytes": int(r["bytes"]), "longest_chars": r["longest"],
                                 "shortest_chars": r["shortest"], "mean_chars": int(r["mean_chars"])} for r in rows},
            sample["content"] if sample else None)


def run_questions(strategy):
    from reader import answer, matches
    from retrieval import search

    questions = json.loads(DATASET.read_text(encoding="utf-8"))["questions"]
    rows = []
    for q in questions:
        started = time.perf_counter()
        hits = search(q["category"], q["question"], 5)
        elapsed = (time.perf_counter() - started) * 1000
        expected = {(e["document_id"], e["page"]) for e in q["expected_evidence"]}
        types = {(e["document_id"], e["page"], e["content_type"]) for e in q["expected_evidence"]}
        rank = next((i for i, h in enumerate(hits, 1) if (h["document_id"], h["page"]) in expected), None)
        element_rank = next((i for i, h in enumerate(hits, 1) if (h["document_id"], h["page"], h["content_type"]) in types), None)
        review = {}
        value, hit, _ = answer(q["question"], hits, review)
        answered = value is not None
        correct = matches(value, q["expected_answer"]) if q["answerable"] else not answered
        rows.append({
            "question_id": q["question_id"], "pdf_type": q["pdf_type"], "language": q["language"],
            "answerable": q["answerable"], "expected": q["expected_answer"], "answer": value,
            "correct": correct, "abstained": not answered,
            "evidence_correct": bool(answered and q["answerable"] and (hit["document_id"], hit["page"]) in expected),
            "rank": rank, "element_rank": element_rank,
            "top1": {k: hits[0][k] for k in ("document_id", "page", "content_type")} | {"score": round(float(hits[0]["score"]), 4)} if hits else None,
            "search_ms": round(elapsed, 1),
            "withheld": review.get("withheld", []),
        })
    return rows


def metrics(rows):
    ans = [r for r in rows if r["answerable"]]
    una = [r for r in rows if not r["answerable"]]
    rate = lambda n, d: round(n / d, 4) if d else None  # noqa: E731
    return {
        "answer_accuracy": rate(sum(r["correct"] for r in rows), len(rows)),
        "answerable_accuracy": rate(sum(r["correct"] for r in ans), len(ans)),
        "evidence_accuracy": rate(sum(r["evidence_correct"] for r in ans), len(ans)),
        "hit_at_1": rate(sum(r["rank"] == 1 for r in ans), len(ans)),
        "hit_at_3": rate(sum(r["rank"] is not None and r["rank"] <= 3 for r in ans), len(ans)),
        "hit_at_5": rate(sum(r["rank"] is not None for r in ans), len(ans)),
        "mrr": rate(sum(1 / r["rank"] for r in ans if r["rank"]), len(ans)),
        "element_hit_at_1": rate(sum(r["element_rank"] == 1 for r in ans), len(ans)),
        "abstention_accuracy": rate(sum(r["abstained"] for r in una), len(una)),
        "false_answer_rate": rate(sum(not r["abstained"] and not r["correct"] for r in rows), len(rows)),
        "ocr_withheld_questions": sum(bool(r.get("withheld")) for r in rows),
        "answerable_abstained": sum(r["answerable"] and r["abstained"] for r in rows),
        "mean_search_ms": round(sum(r["search_ms"] for r in rows) / len(rows), 1),
        "denominators": {"all": len(rows), "answerable": len(ans), "unanswerable": len(una)},
    }


def breakdown(rows, key):
    groups = {}
    for row in rows:
        groups.setdefault(row[key], []).append(row)
    return {name: {"n": len(items), "correct": sum(r["correct"] for r in items),
                   "hit_at_1": f"{sum(r['rank'] == 1 for r in items if r['answerable'])}/{sum(r['answerable'] for r in items)}"}
            for name, items in sorted(groups.items())}


def compare(strategies):
    from common import current_mode, processing_version, profile

    results = {}
    for strategy in strategies:
        os.environ["LAB_CHUNKING"] = strategy
        ingested = ingest_all(strategy, activate=True)
        stats, sample = chunk_stats([r["version"] for r in ingested if r["version"]])
        rows = run_questions(strategy)
        results[strategy] = {
            "processing_version": processing_version(), "ingestion": ingested,
            "chunks_total": sum(v["chunks"] for v in stats.values()),
            "chunks_by_type": stats, "embedding_calls": sum(r["embedding_calls"] or 0 for r in ingested),
            "embedded_utf8_bytes (token upper bound)": sum(v["utf8_bytes"] for v in stats.values()),
            "ingest_ms_total": sum(r["elapsed_ms"] for r in ingested),
            "korean_chunk_roundtrip_sample": sample,
            "metrics": metrics(rows), "by_pdf_type": breakdown(rows, "pdf_type"),
            "by_language": breakdown(rows, "language"), "items": rows,
        }
    summary = {s: {"chunks": r["chunks_total"], "embedding_calls": r["embedding_calls"],
                   "ingest_ms": r["ingest_ms_total"], **{k: v for k, v in r["metrics"].items() if k != "denominators"}}
               for s, r in results.items()}
    model = profile()[2].replace(":", "-")
    out = RESULTS / f"pdf-types-compare-{current_mode().lower()}-{model}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"mode": current_mode(), "embedding_model": profile()[2], "dataset": "evaluation/extended-v1.json",
               "reader": "offline_extractive_key_value (deterministic, not an LLM)", "summary": summary, "results": results}
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return {"saved": str(out.relative_to(ROOT)), "summary": summary,
            "by_pdf_type": {s: r["by_pdf_type"] for s, r in results.items()}}


def preview_chunks(document_id, strategy):
    """Show what each strategy would store for one document, without touching the database."""
    import pymupdf

    from chunking import chunk_analysis
    from extraction import analyze_page
    from pipeline import chunk_pages

    row = next(r for r in manifest() if r["document_id"] == document_id)
    with pymupdf.open(FOLDER / row["file"]) as document:
        pages = [analyze_page(page, run_ocr=strategy == "advanced") if strategy != "baseline"
                 else {"page": page.number + 1, "raw_text": page.get_text()} for page in document]
    try:
        if strategy == "baseline":
            rows = [(p, i, c, "text") for p, i, c in chunk_pages(pages, 700, 100)]
        else:
            rows = [(p, i, c, t) for p, i, c, t, _ in chunk_analysis(pages, strategy, 700, 100)]
    except ValueError as exc:
        return {"document_id": document_id, "strategy": strategy, "chunks": 0, "result": str(exc)}
    return {"document_id": document_id, "strategy": strategy, "chunks": len(rows),
            "items": [{"page": p, "chunk_index": i, "content_type": t, "content": c} for p, i, c, t in rows]}


def export_eval():
    """evaluate.py format with this DB's active version IDs (IDs differ per environment)."""
    from common import db

    data = json.loads(DATASET.read_text(encoding="utf-8"))
    with db() as connection:
        active = {r["id"]: r["active_version"] for r in connection.execute("SELECT id,active_version FROM documents")}
    questions = []
    for q in data["questions"]:
        evidence = [{"document_id": e["document_id"], "version": active[e["document_id"]], "page": e["page"]}
                    for e in q["expected_evidence"]]
        questions.append({"question_id": q["question_id"], "category": q["category"], "question": q["question"],
                          "expected_answer": q["expected_answer"], "answerable": q["answerable"],
                          "expected_evidence": evidence})
    out = RESULTS / "extended-v1.resolved.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"dataset_id": data["dataset_id"] + "-resolved", "dataset_version": data["dataset_version"],
                               "data_type": "synthetic", "questions": questions}, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    return {"saved": str(out.relative_to(ROOT)), "questions": len(questions), "active_versions": active}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("verify", "compare", "seed", "export-eval", "chunks"))
    parser.add_argument("--doc", default="TYPE-TABLE", help="document_id for the chunks preview")
    parser.add_argument("--strategy", choices=("baseline", "improved", "advanced"), default="advanced")
    parser.add_argument("--strategies", default="baseline,improved,advanced")
    args = parser.parse_args()
    if args.command == "verify":
        result = verify()
    elif args.command == "compare":
        result = compare([s.strip() for s in args.strategies.split(",") if s.strip()])
    elif args.command == "chunks":
        result = preview_chunks(args.doc, args.strategy)
    elif args.command == "seed":
        result = ingest_all(args.strategy, activate=True)
    else:
        result = export_eval()
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
