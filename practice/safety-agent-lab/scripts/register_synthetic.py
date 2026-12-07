"""Register an instructor-made synthetic PDF so OFFLINE ingestion accepts it.

OFFLINE accepts only synthetic documents. Generated fixtures carry a subject marker; a PDF
you drew yourself (for example data/manual_test/table_test.pdf) does not. Instead of turning
the check off, record an explicit, auditable statement: who made the file, how, and its
SHA-256. Any later change to the file changes the SHA and the registration no longer applies.

    ./.venv/Scripts/python.exe scripts/register_synthetic.py data/manual_test/table_test.pdf `
        --by "instructor" --how "PyMuPDF script, fictional table" --confirm-synthetic
    ./.venv/Scripts/python.exe scripts/register_synthetic.py --list

The registry (data/synthetic-registry.json) is local, git-ignored data. Registering a real
or third-party document here is a policy violation: real documents need LAB_DATA=approved_real
and the separate approval file.
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common import data_root  # noqa: E402


def registry_path():
    return data_root() / "synthetic-registry.json"


def load():
    path = registry_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"documents": []}


def register(pdf, by, how, confirmed):
    if not confirmed:
        raise SystemExit("Refused: add --confirm-synthetic to state the file contains only fictional data.")
    if not by.strip() or not how.strip():
        raise SystemExit("Refused: --by and --how are required.")
    root = data_root()
    path = Path(pdf).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix.lower() != ".pdf":
        raise SystemExit(f"Refused: the PDF must be under {root}.")
    import pymupdf

    with pymupdf.open(path) as document:  # must be a readable PDF before it is registered
        pages = len(document)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = load()
    rows = [row for row in payload["documents"] if row.get("sha256") != digest]
    entry = {"sha256": digest, "file": path.relative_to(root).as_posix(), "pages": pages, "bytes": path.stat().st_size,
             "registered_by": by.strip(), "created_with": how.strip(), "confirmed_synthetic": True,
             "registered_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    payload["documents"] = rows + [entry]
    registry_path().parent.mkdir(parents=True, exist_ok=True)
    registry_path().write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pdf", nargs="?")
    parser.add_argument("--by", default="")
    parser.add_argument("--how", default="")
    parser.add_argument("--confirm-synthetic", action="store_true")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list or not args.pdf:
        print(json.dumps(load(), ensure_ascii=False, indent=2))
        return
    print(json.dumps(register(args.pdf, args.by, args.how, args.confirm_synthetic), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
