"""Read-only pgvector search over the active processing profile (offline or approved provider)."""
import argparse
import json
import os

from common import CATEGORIES, db, embed, processing_version, require_mode


def search(category, query, top_k=5, candidate_version=None, *, trace_id=None):
    require_mode()
    if category not in CATEGORIES or not isinstance(query, str) or not query.strip() or len(query) > 3000:
        raise ValueError("Invalid category or search query.")
    if type(top_k) is not int or not 1 <= top_k <= 10:
        raise ValueError("top_k must be between 1 and 10.")
    if candidate_version is not None and (type(candidate_version) is not int or candidate_version <= 0):
        raise ValueError("Invalid candidate version.")
    min_score = float(os.getenv("LAB_MIN_SCORE", "0.01"))
    if not 0 <= min_score <= 1:
        raise ValueError("LAB_MIN_SCORE must be between 0 and 1.")
    vector = str(embed([query], "query_embedding_calls", trace_id)[0])
    with db(readonly=True) as connection:
        return connection.execute(
            """
            SELECT * FROM (
              SELECT d.id AS document_id,d.title,d.source_url,d.category,
                     v.id AS version,v.sha256,v.processing_version,ch.page,ch.content,
                     1-(ch.embedding <=> %s::vector) AS score,ch.chunk_index,
                     ch.content_type,ch.chunking_strategy,ch.metadata
              FROM documents d JOIN versions v ON v.document_id=d.id
              JOIN chunks ch ON ch.version_id=v.id
              WHERE d.category=%s AND v.processing_version=%s
                AND v.id=COALESCE(%s,d.active_version) AND v.status='READY'
            ) AS matches
            WHERE score >= %s
            ORDER BY score DESC, document_id, version, page, chunk_index LIMIT %s
            """, (vector, category, processing_version(), candidate_version, min_score, top_k),
        ).fetchall()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("category", choices=CATEGORIES)
    parser.add_argument("query")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--candidate-version", type=int)
    args = parser.parse_args()
    print(json.dumps(search(args.category, args.query, args.top_k, args.candidate_version), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
