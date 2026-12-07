"""Show or set the central LIVE/REAL_DATA budget (instructor only, after PM approval).

Limits start at 0, so provider calls are refused until an instructor sets them:

    ./.venv/Scripts/python.exe scripts/live_budget.py --show
    ./.venv/Scripts/python.exe scripts/live_budget.py --set ingestion_embedding_calls=4 \
        --set query_embedding_calls=8 --set input_tokens=3000 --set output_tokens=0

Setting a limit never resets what was already used. This script makes no provider call.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

import common  # noqa: E402  (loads .env)

KINDS = ("ingestion_embedding_calls", "query_embedding_calls", "llm_generation_calls",
         "input_tokens", "output_tokens")


def parse_limit(text):
    kind, _, value = text.partition("=")
    if kind not in KINDS or not value.isdecimal() or int(value) > 10_000_000:
        raise argparse.ArgumentTypeError(f"use KIND=N with KIND in {', '.join(KINDS)}")
    return kind, int(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--set", type=parse_limit, action="append", default=[], metavar="KIND=N")
    args = parser.parse_args()
    # Budget administration uses the writer DB directly; it does not need model approval.
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=5) as conn:
        for kind, value in args.set:
            conn.execute("UPDATE live_budget SET max_amount=%s WHERE kind=%s", (value, kind))
        rows = conn.execute("SELECT kind,max_amount,used_amount FROM live_budget ORDER BY kind").fetchall()
    for row in rows:
        print(f"{row['kind']}: used {row['used_amount']} / max {row['max_amount']}")
    print(f"mode={common.current_mode()} data={common.data_source()}")


if __name__ == "__main__":
    main()
