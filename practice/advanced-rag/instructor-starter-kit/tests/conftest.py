import pytest as _pytest


@_pytest.fixture(autouse=True)
def block_real_postgres_connections(monkeypatch):
    import psycopg

    def refuse_connection(*args, **kwargs):
        raise AssertionError(
            "실제 PostgreSQL 접속 차단: "
            "테스트에서는 가짜 DB 연결을 사용해야 합니다."
        )

    monkeypatch.setattr(
        psycopg,
        "connect",
        refuse_connection,
    )
    monkeypatch.setattr(
        psycopg.Connection,
        "connect",
        refuse_connection,
    )