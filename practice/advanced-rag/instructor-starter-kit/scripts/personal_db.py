import os

import psycopg
from psycopg import sql


def get_connection():
    schema = os.environ["DB_SCHEMA"]

    # 이번 실습에서는 본인 스키마만 허용
    if schema != "ax2_hiju200208_png":
        raise ValueError("Unexpected DB_SCHEMA")

    expected_user = os.environ["DB_USER"].split(".")[0]
    if expected_user != "ax2_hiju200208_png":
        raise ValueError("Unexpected DB_USER")

    conn = psycopg.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ["DB_PORT"]),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode=os.environ["DB_SSLMODE"],
        connect_timeout=10,
    )

    try:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("SET LOCAL search_path TO {}, extensions").format(
                    sql.Identifier(schema)
                )
            )

            cur.execute("""
                SELECT
                    session_user,
                    current_user,
                    current_schema(),
                    has_schema_privilege(
                        current_user, 'extensions', 'USAGE'
                    )
            """)
            login_user, user, current_schema, extensions_usage = cur.fetchone()

            if login_user != expected_user or user != expected_user:
                raise PermissionError("DB account mismatch")
            if current_schema != schema:
                raise PermissionError("DB schema mismatch")
            if not extensions_usage:
                raise PermissionError("extensions USAGE required")

        return conn

    except Exception:
        conn.close()
        raise

class PersonalChunkStore:
    def upsert(self, rows):
        import json

        schema = os.environ["DB_SCHEMA"]

        statement = sql.SQL("""
            INSERT INTO {}.poc_chunks
                (id, source, page, content, embedding)
            VALUES (%s, %s, %s, %s, %s::extensions.vector)
            ON CONFLICT (id) DO UPDATE SET
                source = EXCLUDED.source,
                page = EXCLUDED.page,
                content = EXCLUDED.content,
                embedding = EXCLUDED.embedding
        """).format(sql.Identifier(schema))

        values = [
            (
                row["id"],
                row["source"],
                row["page"],
                row["content"],
                json.dumps(row["embedding"], allow_nan=False),
            )
            for row in rows
        ]

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(statement, values)