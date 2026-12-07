"""Seed the checked-in synthetic evaluation contract using a clean lab DB."""
import argparse
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.generate_fixture import generate
from pipeline import ingest

if __name__ == "__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--variant", choices=("v1","v2","extra"),default="v1")
    args=cli.parse_args()
    for row in generate():
        if row["variant"] != args.variant:
            continue
        doc=row["document_id"]
        path=ROOT/"data"/"fixtures"/row["file"]
        outcome=ingest(doc,row["category"],"Synthetic "+doc,"https://example.invalid/synthetic/"+doc,path,row["sha256"],args.variant!="v2")
        print(doc,outcome)
