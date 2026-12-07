"""Offline corpus identity verification; no download or external API."""
import argparse
import hashlib
import json
from pathlib import Path
from pypdf import PdfReader

def verify(root, manifest):
    results = []
    for doc in manifest["documents"]:
        path = root / doc["filename"]
        result = {"document_id": doc["document_id"], "status": "MISSING"}
        if path.is_file():
            try:
                with path.open("rb") as f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
                pages = len(PdfReader(path).pages)
                size = path.stat().st_size
                result.update(sha256=digest, pages=pages, bytes=size,
                              status="PASS" if (digest, pages, size) == (doc["sha256"], doc["pages"], doc["bytes"]) else "MISMATCH")
            except Exception as exc:
                result.update(status="ERROR", error_type=type(exc).__name__)
        results.append(result)
    return results

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(Path(__file__).with_name("corpus_manifest.json").read_text(encoding="utf-8"))
    results = verify(args.root, manifest)
    report = {"version": manifest["version"], "results": results}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    passed = sum(r["status"] == "PASS" for r in results)
    print(f"PASS {passed}/{len(results)}")
    return 0 if passed == len(results) else 1

if __name__ == "__main__":
    raise SystemExit(main())
