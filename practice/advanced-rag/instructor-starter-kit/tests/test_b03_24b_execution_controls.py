"""개인 DB 방식의 적재 실행 제어 검사.

- 임베딩: 실제 SDK + httpx.MockTransport
- DB: 실제 PersonalChunkStore + 가짜 PostgreSQL 연결
- 실제 API 호출과 DB 접속 없음
"""

import copy
import json
import socket
import sys

import httpx
import psycopg
import pytest

import scripts.ingest as ingest
import scripts.personal_db as personal_db
from tests import pdf_fixtures as fx
from tests.test_pdf_quality import KO_PAGES, KOREA1_PAGES


OPENAI_KEY = "placeholder-openai-key-for-mock-transport"
SCHEMA = "ax2_hiju200208_png"

_current_server = None


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, statement, params=None):
        text = (
            statement.as_string()
            if hasattr(statement, "as_string")
            else str(statement)
        )

        # default_db()의 저장 전 테이블 접근 확인
        assert "SELECT id" in text
        assert f'"{SCHEMA}".poc_chunks' in text
        assert "LIMIT 0" in text

        self.connection.server.preflight_queries.append(text)

    def executemany(self, statement, values):
        server = self.connection.server
        text = statement.as_string()
        values = list(values)

        assert f'"{SCHEMA}".poc_chunks' in text
        assert "public.poc_chunks" not in text
        assert "ON CONFLICT (id) DO UPDATE" in text
        assert "%s::extensions.vector" in text

        # 실패한 시도도 기록해서 재시도 여부를 확인한다.
        server.db_requests.append({
            "sql": text,
            "values": copy.deepcopy(values),
        })

        if server.db == "internal":
            error_class = psycopg.errors.lookup("XX000")
            raise error_class("SECRET-IN-BODY")

        if server.db == "connection_timeout":
            raise psycopg.errors.ConnectionTimeout(
                "SECRET-IN-BODY"
            )

        if server.db == "connection":
            raise psycopg.OperationalError(
                "SECRET-IN-BODY"
            )

        self.connection.pending.extend(
            copy.deepcopy(values)
        )


class FakeConnection:
    def __init__(self, server):
        self.server = server
        self.pending = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.server.committed.extend(self.pending)
        else:
            self.server.rollbacks += 1

        self.pending.clear()
        return False

    def cursor(self, *args, **kwargs):
        return FakeCursor(self)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(
            "실제 네트워크 또는 PostgreSQL 접속 시도"
        )

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(psycopg, "connect", refuse)

    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    monkeypatch.setenv("DB_SCHEMA", SCHEMA)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")

    for key in (
        "OPENAI_BASE_URL",
        "OPENAI_ORG_ID",
        "OPENAI_PROJECT_ID",
        "LANGSMITH_API_KEY",
        "LANGCHAIN_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(
        sys.modules[__name__],
        "_current_server",
        None,
    )

    def fake_connection():
        if _current_server is None:
            raise AssertionError("가짜 DB가 준비되지 않았습니다.")

        _current_server.connections += 1
        return FakeConnection(_current_server)

    # 실제 저장 클래스는 유지하고 연결만 가짜로 바꾼다.
    monkeypatch.setattr(
        personal_db,
        "get_connection",
        fake_connection,
    )


@pytest.fixture
def ko_pdf(tmp_path):
    path = tmp_path / "ko.pdf"
    path.write_bytes(
        fx.korean_tounicode_pdf(KO_PAGES)
    )
    return path


@pytest.fixture
def broken_pdf(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(
        fx.korea1_without_tounicode_pdf(KOREA1_PAGES)
    )
    return path


class Server:
    def __init__(
        self,
        emb="ok",
        db="ok",
        dim=ingest.EMBEDDING_DIM,
    ):
        global _current_server

        self.emb = emb
        self.db = db
        self.dim = dim

        self.emb_requests = []
        self.db_requests = []
        self.other = []

        self.preflight_queries = []
        self.committed = []
        self.connections = 0
        self.rollbacks = 0

        _current_server = self

    def handler(self, request):
        if (
            request.url.host == "api.openai.com"
            and request.url.path.endswith("/embeddings")
        ):
            self.emb_requests.append(request)
            return self._embedding(request)

        self.other.append(request)
        return httpx.Response(599)

    def _embedding(self, request):
        if self.emb == "429":
            return httpx.Response(
                429,
                json={
                    "error": {
                        "message": "rate limited",
                        "type": "rate_limit",
                    }
                },
            )

        if self.emb == "500":
            return httpx.Response(
                500,
                json={
                    "error": {
                        "message": "SECRET-IN-BODY",
                    }
                },
            )

        if self.emb == "connect":
            raise httpx.ConnectError(
                "connection refused",
                request=request,
            )

        if self.emb == "read_timeout":
            raise httpx.ReadTimeout(
                "read timed out",
                request=request,
            )

        texts = json.loads(request.content)["input"]

        if self.emb == "nan":
            vector = (
                [0.01] * (self.dim - 1)
                + [float("nan")]
            )
        elif self.emb == "inf":
            vector = (
                [0.01] * (self.dim - 1)
                + [float("inf")]
            )
        else:
            vector = [0.01] * self.dim

        body = {
            "object": "list",
            "model": ingest.EMBEDDING_MODEL,
            "usage": {
                "prompt_tokens": 7,
                "total_tokens": 7,
            },
            "data": [
                {
                    "object": "embedding",
                    "index": i,
                    "embedding": vector,
                }
                for i in range(len(texts))
            ],
        }

        return httpx.Response(
            200,
            content=json.dumps(body),
            headers={
                "content-type": "application/json",
            },
        )


def run(pdf, server, **kwargs):
    kwargs.setdefault("approved", True)

    return ingest.run(
        pdf,
        http_transport=httpx.MockTransport(server.handler),
        **kwargs,
    )


def assert_clean(report):
    text = report.to_json()

    assert OPENAI_KEY not in text
    assert "SECRET-IN-BODY" not in text
    assert "안전대" not in text


def test_exc01_one_embedding_request_and_one_upsert(ko_pdf):
    server = Server()
    code, report = run(ko_pdf, server)

    assert code == 0, report.message
    assert len(server.emb_requests) == 1
    assert report.embedding_http_requests == 1
    assert report.embedding_calls == 1

    assert len(server.db_requests) == 1
    assert report.db_http_requests is None
    assert report.db_writes == 1
    assert not server.other

    sent = json.loads(server.emb_requests[0].content)

    assert sent["model"] == "text-embedding-3-small"
    assert all(isinstance(text, str) for text in sent["input"])
    assert len(sent["input"]) == report.chunks

    stored = server.db_requests[0]["values"]

    assert [item[0] for item in stored] == report.chunk_ids
    assert all(
        len(json.loads(item[4])) == 1536
        for item in stored
    )
    assert len(server.committed) == report.chunks

    request = server.emb_requests[0]
    assert request.extensions["timeout"] == {
        "connect": 30.0,
        "read": 30.0,
        "write": 30.0,
        "pool": 30.0,
    }
    assert request.headers.get(
        "x-stainless-retry-count"
    ) == "0"

    assert_clean(report)


def test_exc02_default_clients_are_configured_without_retries():
    server = Server()
    counter = ingest.HttpCounter()

    model = ingest.default_embedder(
        client=ingest.http_client(
            counter,
            httpx.MockTransport(server.handler),
        )
    )

    assert model.max_retries == 0
    assert model.request_timeout == 30.0
    assert model.check_embedding_ctx_length is False
    assert model.client._client.max_retries == 0

    db = ingest.default_db()

    assert isinstance(
        db,
        personal_db.PersonalChunkStore,
    )
    assert server.connections == 1
    assert len(server.preflight_queries) == 1
    assert not server.db_requests


@pytest.mark.parametrize(
    "kind, expected",
    [
        ("429", "HTTP_429"),
        ("500", "HTTP_500"),
        ("connect", "CONNECTION"),
        ("read_timeout", "TIMEOUT"),
    ],
)
def test_exc03_06_embedding_errors_are_sent_once_and_write_nothing(
    ko_pdf,
    kind,
    expected,
):
    server = Server(emb=kind)
    code, report = run(ko_pdf, server)

    assert code == 3
    assert report.error["kind"] == expected
    assert report.stage == "embed"

    assert len(server.emb_requests) == 1
    assert report.embedding_http_requests == 1

    assert not server.db_requests
    assert not server.committed
    assert report.db_http_requests is None
    assert report.db_writes == 0

    assert "not retried" in report.message
    assert_clean(report)


@pytest.mark.parametrize(
    "emb, dim, why",
    [
        ("ok", 4, "dimension"),
        ("ok", 1535, "dimension"),
        ("nan", 1536, "non-finite"),
        ("inf", 1536, "non-finite"),
    ],
)
def test_exc07_08_invalid_vectors_write_nothing(
    ko_pdf,
    emb,
    dim,
    why,
):
    server = Server(emb=emb, dim=dim)
    code, report = run(ko_pdf, server)

    assert code == 3
    assert report.error["kind"] == "INVALID_EMBEDDING"
    assert why in report.message

    assert len(server.emb_requests) == 1
    assert not server.db_requests
    assert not server.committed
    assert report.db_writes == 0


def test_exc09_quality_fail_creates_no_client(
    broken_pdf,
    monkeypatch,
):
    server = Server()
    made = []
    real = ingest.http_client

    def tracked_client(*args, **kwargs):
        made.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(
        ingest,
        "http_client",
        tracked_client,
    )

    code, report = run(
        broken_pdf,
        server,
        strategy="pypdf",
    )

    assert code == 1
    assert not made
    assert not server.emb_requests
    assert not server.db_requests
    assert server.connections == 0

    assert report.embedding_http_requests is None
    assert report.db_http_requests is None


def test_exc10_expect_chunks_mismatch_blocks_before_any_client(
    ko_pdf,
    monkeypatch,
):
    server = Server()
    made = []
    real = ingest.http_client

    def tracked_client(*args, **kwargs):
        made.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(
        ingest,
        "http_client",
        tracked_client,
    )

    code, report = run(
        ko_pdf,
        server,
        expected_chunks=99,
    )

    assert code == 1
    assert report.stage == "scope_check"
    assert not made
    assert not server.emb_requests
    assert not server.db_requests
    assert server.connections == 0

    code, report = run(
        ko_pdf,
        server,
        expected_chunks=report.chunks,
    )

    assert code == 0
    assert len(server.emb_requests) == 1
    assert len(server.db_requests) == 1


@pytest.mark.parametrize(
    "kind, expected, sql_code",
    [
        ("internal", "DB_ERROR", "XX000"),
        ("connection_timeout", "TIMEOUT", None),
        ("connection", "CONNECTION", None),
    ],
)
def test_exc11_db_write_failure_is_not_retried_and_state_unknown(
    ko_pdf,
    kind,
    expected,
    sql_code,
):
    server = Server(db=kind)
    code, report = run(ko_pdf, server)

    assert code == 4
    assert report.stage == "store"
    assert report.error["kind"] == expected
    assert report.error["code"] == sql_code

    assert len(server.db_requests) == 1
    assert report.db_http_requests is None
    assert report.db_writes == 1

    assert not server.committed
    assert server.rollbacks == 1

    assert "DATABASE STATE UNKNOWN" in report.message
    assert "not retried" in report.message
    assert_clean(report)


def test_exc12_report_failure_after_write_points_to_db_check(
    ko_pdf,
    tmp_path,
    monkeypatch,
    capsys,
):
    server = Server()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(
        ingest,
        "atomic_write_text",
        fail,
    )

    code = ingest.main(
        [
            str(ko_pdf),
            "--approved",
            "--report",
            str(tmp_path / "r.json"),
        ],
        http_transport=httpx.MockTransport(server.handler),
    )

    err = capsys.readouterr().err

    assert code == 2
    assert len(server.db_requests) == 1
    assert server.committed

    assert "report not written" in err
    assert "verify the database by query" in err
    assert "exit 0" in err

    assert OPENAI_KEY not in err
    assert "SECRET-IN-BODY" not in err


def test_exc13_cli_expect_chunks_flag(ko_pdf, capsys):
    server = Server()

    code = ingest.main(
        [
            str(ko_pdf),
            "--approved",
            "--expect-chunks",
            "999",
        ],
        http_transport=httpx.MockTransport(server.handler),
    )

    assert code == 1
    assert not server.emb_requests
    assert not server.db_requests
    assert server.connections == 0

    assert "--expect-chunks" in capsys.readouterr().err


def test_exc14_classify_error_never_carries_message():
    request = httpx.Request(
        "POST",
        "https://api.openai.com/v1/embeddings",
    )

    info = ingest.classify_error(
        httpx.ReadTimeout(
            "token sk-leak",
            request=request,
        )
    )

    assert info == {
        "kind": "TIMEOUT",
        "type": "ReadTimeout",
        "status_code": None,
        "code": None,
    }
    assert "sk-leak" not in json.dumps(info)

    error_class = psycopg.errors.lookup("XX000")
    db_info = ingest.classify_error(
        error_class("SECRET-IN-BODY")
    )

    assert db_info["kind"] == "DB_ERROR"
    assert db_info["code"] == "XX000"
    assert "SECRET-IN-BODY" not in json.dumps(db_info)


def test_exc15_vector_problem_rules():
    assert ingest.vector_problem(
        [[0.1] * 3, [0.2] * 3], 2, None
    ) is None

    assert ingest.vector_problem(
        [[0.1] * 3, [0.2] * 2], 2, None
    )

    assert ingest.vector_problem(
        [[0.1] * 3], 2, None
    )

    assert ingest.vector_problem(
        [[True, 0.1, 0.2]], 1, None
    )

    assert ingest.vector_problem(
        [[0.1] * 3], 1, 1536
    )


def test_exc16_injected_fakes_keep_working_without_http_counts(
    ko_pdf,
):
    from tests.test_ingest_pipeline import Spy

    spy = Spy()

    code, report = ingest.run(
        ko_pdf,
        approved=True,
        embedder_factory=spy.embedder,
        db_factory=spy.db,
    )

    assert code == 0
    assert report.embedding_http_requests is None
    assert report.db_http_requests is None