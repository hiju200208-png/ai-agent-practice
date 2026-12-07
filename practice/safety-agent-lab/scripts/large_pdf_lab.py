"""Large-PDF operations rehearsal with synthetic files (Issue #80 / FIX-07).

    ./.venv/Scripts/python.exe scripts/large_pdf_lab.py generate   # synthetic large PDFs
    ./.venv/Scripts/python.exe scripts/large_pdf_lab.py run        # 12-step scenario, JSON report

The real survey (17 PDFs, 602 pages, ~141 MB, largest 138 pages and ~80.8 MB) motivates the
sizes; no real document is used. Generated files (data/large/, git-ignored):

    big-140p.pdf      140 text pages, ~1 chunk each            > classroom 80-page limit
    big-140p-v2.pdf   same, page 137 revised (BIG-137-R2)      revision / rollback
    big-12mb.pdf      6 pages + incompressible images, >10 MiB > classroom byte limit
    big-85mb.pdf      140 pages, ~85 MB                         ~ largest surveyed file
    big-210p.pdf      210 short pages                          > large-profile 200-page limit

Run it in a separate checkout/DB: it adds BIG-* documents to the "management" category.
"""
import argparse
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common import FIXTURE_SUBJECT  # noqa: E402

FOLDER = ROOT / "data" / "large"


def page_text(n, revision=False):
    code = f"BIG-{n:03d}" + ("-R2" if revision and n == 137 else "")
    return [f"Synthetic large manual - page {n} (fictional)",
            f"Inspection code for page {n}: {code}",
            f"Checklist item {n}: confirm guardrail, lighting and access route before work."]


def noise_png(seed, width=1000, height=700):
    data = random.Random(seed).randbytes(width * height * 3)
    return pymupdf.Pixmap(pymupdf.csRGB, width, height, data, False).tobytes("png")


def build(path, pages, *, revision=False, images=0, short=False):
    if path.exists():
        return
    with pymupdf.open() as pdf:
        pdf.set_metadata({"subject": FIXTURE_SUBJECT, "creator": "large_pdf_lab-v1"})
        for n in range(1, pages + 1):
            page = pdf.new_page()
            lines = [f"Short page {n}"] if short else page_text(n, revision)
            for i, line in enumerate(lines):
                page.insert_text((45, 70 + 20 * i), line, fontname="helv", fontsize=11)
            if n <= images:  # image pages make the file large without changing its text
                page.insert_image(pymupdf.Rect(45, 140, 545, 490), stream=noise_png(n))
        pdf.save(path, no_new_id=True)


def generate():
    FOLDER.mkdir(parents=True, exist_ok=True)
    specs = {"big-140p.pdf": dict(pages=140), "big-140p-v2.pdf": dict(pages=140, revision=True),
             "big-12mb.pdf": dict(pages=6, images=6), "big-85mb.pdf": dict(pages=140, images=40),
             "big-210p.pdf": dict(pages=210, short=True)}
    rows = []
    for name, spec in specs.items():
        path = FOLDER / name
        build(path, **spec)
        with pymupdf.open(path) as pdf:
            pages = len(pdf)
        rows.append({"file": name, "pages": pages, "bytes": path.stat().st_size,
                     "mib": round(path.stat().st_size / 2 ** 20, 2),
                     "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    (FOLDER / "manifest.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return rows


def _env(**values):
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = str(value)


def run():
    import psutil

    from common import db
    from pipeline import activate_version, ingest
    from retrieval import search

    files = {row["file"]: row for row in generate()}
    process = psutil.Process()
    steps = []

    def step(name, expect, func):
        rss_before = process.memory_info().rss
        started = time.perf_counter()
        try:
            outcome = func()
            status = "OK"
        except Exception as exc:  # the scenario records expected refusals as results
            outcome, status = {"error": type(exc).__name__, "message": str(exc)[:160]}, "RAISED"
        steps.append({"step": len(steps) + 1, "name": name, "expected": expect, "status": status,
                      "outcome": outcome, "elapsed_ms": round((time.perf_counter() - started) * 1000),
                      "rss_mib_after": round(process.memory_info().rss / 2 ** 20, 1),
                      "rss_mib_delta": round((process.memory_info().rss - rss_before) / 2 ** 20, 1)})
        return outcome

    def add(doc, name, activate=False):
        row = files[name]
        return ingest(doc, "management", "Synthetic " + doc, "https://example.invalid/large/" + doc,
                      FOLDER / name, row["sha256"], activate=activate)

    def version_state(doc):
        with db() as connection:
            rows = connection.execute(
                "SELECT v.id,v.status,v.pages_done,v.pages_total,(SELECT count(*) FROM chunks c WHERE c.version_id=v.id) AS chunks,"
                " (SELECT max(page) FROM chunks c WHERE c.version_id=v.id) AS max_chunk_page, d.active_version"
                " FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.document_id=%s ORDER BY v.id", (doc,)).fetchall()
        return [dict(r) for r in rows]

    def top(query):
        hits = search("management", query, 1)
        return {k: hits[0][k] for k in ("document_id", "version", "page", "content")} if hits else None

    _env(LAB_LIMIT_PROFILE="classroom", LAB_TIME_LIMIT_SECONDS=None, LAB_FAIL_AFTER_PAGE=None, LAB_CHUNKING="baseline")
    step("classroom: 140 pages", "RAISED ValueError page limit", lambda: add("BIG-MANUAL", "big-140p.pdf"))
    step("classroom: >10 MiB", "RAISED ValueError byte limit", lambda: add("BIG-IMAGES", "big-12mb.pdf"))
    _env(LAB_LIMIT_PROFILE="large", LAB_FAIL_AFTER_PAGE=60)
    step("large: injected failure after page 60", "RAISED RuntimeError, version FAILED with pages_done 60",
         lambda: add("BIG-MANUAL", "big-140p.pdf", activate=True))
    step("state after interruption", "FAILED, pages_done < 140, no chunk beyond pages_done, not active",
         lambda: version_state("BIG-MANUAL"))
    step("search while candidate is incomplete", "no BIG-MANUAL hit", lambda: top("Inspection code for page 137"))
    _env(LAB_FAIL_AFTER_PAGE=None)
    step("large: rerun resumes", "SUCCESS, resumed_from_page > 1, pages 140", lambda: add("BIG-MANUAL", "big-140p.pdf", activate=True))
    step("large: duplicate rerun", "SKIPPED, embedding_calls 0", lambda: add("BIG-MANUAL", "big-140p.pdf", activate=True))
    step("search after activation", "BIG-MANUAL page 137, BIG-137", lambda: top("Inspection code for page 137 BIG-137"))
    revision = step("large: stage revision v2", "SUCCESS, not active", lambda: add("BIG-MANUAL", "big-140p-v2.pdf"))
    states = version_state("BIG-MANUAL")
    v1 = states[0]["id"]
    if isinstance(revision, dict) and revision.get("version"):
        step("activate v2", "ACTIVE", lambda: activate_version("BIG-MANUAL", revision["version"]))
        step("search after v2", "page 137 content has BIG-137-R2", lambda: top("Inspection code for page 137 BIG-137"))
        step("rollback to v1", "ACTIVE", lambda: activate_version("BIG-MANUAL", v1))
        step("search after rollback", "page 137 content has BIG-137 (no R2)", lambda: top("Inspection code for page 137 BIG-137"))
    step("large: ~85 MB / 140 pages", "SUCCESS", lambda: add("BIG-85MB", "big-85mb.pdf", activate=True))
    step("large: 210 pages", "RAISED ValueError page limit (200)", lambda: add("BIG-210P", "big-210p.pdf"))
    _env(LAB_LIMIT_PROFILE="large", LAB_TIME_LIMIT_SECONDS=1, LAB_CHUNKING="advanced")
    step("large: 1 s time limit with advanced chunking", "RAISED TimeoutError (or SUCCESS if the machine is fast enough)",
         lambda: add("BIG-ADV", "big-140p.pdf"))
    _env(LAB_TIME_LIMIT_SECONDS=None, LAB_CHUNKING=None)
    step("state after timeout", "FAILED version, not active", lambda: version_state("BIG-ADV"))
    _env(LAB_LIMIT_PROFILE=None)
    report = {"files": list(files.values()), "steps": steps, "final_state": version_state("BIG-MANUAL")}
    out = ROOT / "data" / "results" / "large-pdf-lab.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    report["saved"] = str(out.relative_to(ROOT))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("generate", "run"))
    args = parser.parse_args()
    result = {"files": generate()} if args.command == "generate" else run()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
