"""Gate C 회귀 검사.

개인 DB 실습에서:
- LIVE hybrid 요청은 외부 호출 전에 차단한다.
- hybrid 프롬프트 구성은 별도로 검사한다.
- legacy 검색은 가짜 개인 DB 연결로 검사한다.
"""

import json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

import api.index as poc
from scripts import evidence as ev
from scripts.adapters import MockEmbedder, MockRepository
from scripts.doc_service import process_document
from tests import pdf_fixtures as fx
from tests.offline_helpers import (
    CHUNK_PREFIX,
    TOKEN,
    Upstream,
    offline,
    upstream,
)


NOTICE = "연습용 가상 문서 실제 규정 아님"

A = "a" * 64
B = "b" * 64
C = "c" * 64
LEG = "d" * 64


@pytest.fixture(autouse=True)
def clean_mode(monkeypatch):
    for key in (
        "RAG_DATA_MODE",
        "ONLINE_INGEST_MODE",
        "RETRIEVAL_RPC",
    ):
        monkeypatch.delenv(key, raising=False)


def row(
    qi,
    rank,
    doc,
    page,
    content,
    material="synthetic",
    notice=NOTICE,
    sim=0.5,
):
    sha = {
        "doc-a": A,
        "doc-b": B,
        "doc-c": C,
        None: LEG,
    }[doc]

    return {
        "query_index": qi,
        "rank": rank,
        "id": f"{sha}:{page}:0",
        "source": f"{doc}.pdf",
        "page": page,
        "content": content,
        "similarity": sim,
        "document_id": f"{doc}@v1" if doc else None,
        "document_key": doc,
        "version": 1 if doc else None,
        "material": material if doc else None,
        "notice": notice if doc else None,
    }


# 복합 질문 분리
@pytest.mark.parametrize(
    "q, n",
    [
        (
            "사다리 작업 높이는 몇 미터까지이고, "
            "안전모 턱끈은 어떻게 조이나요?",
            2,
        ),
        (
            "용접 작업 전 소화기는 어디에 두며, "
            "불티 비산 방지포는 몇 장 깔아야 하나요?",
            2,
        ),
        (
            "굴착면 기울기는 얼마인가요? "
            "흙막이 점검은 언제 하나요?",
            2,
        ),
        (
            "분전반 잠금 장치는 누가 해제하나요 "
            "그리고 해제 기록은 어디에 남기나요?",
            2,
        ),
    ],
)
def test_r01_composite_questions_split(q, n):
    parts = ev.question_parts(q)

    assert len(parts) == n
    assert all(len(part) >= 6 for part in parts)


@pytest.mark.parametrize(
    "q",
    [
        "안전대 고리는 어디에 걸어야 하나요?",
        "보호구를 착용하고 작업해야 하는 구역은 어디인가요?",
        "A, B, C 등급 중 어느 등급의 장갑을 쓰나요?",
        "점검하고, 끝?",
        "오늘 날씨는?",
    ],
)
def test_r02_single_questions_not_split(q):
    assert ev.question_parts(q) == []


def test_r03_parts_capped():
    q = (
        "첫째 설비 점검은 몇 개이고, "
        "둘째 설비 점검은 무엇이며, "
        "셋째 설비 점검은 어디인가요?"
    )

    assert len(ev.question_parts(q)) == ev.MAX_PARTS


# 고지와 사실 근거 분리
def test_r04_strip_notice_whitespace_insensitive_and_source_unchanged():
    content = f"{NOTICE}\n발판 폭은 40센티미터 이상이다"

    assert (
        ev.strip_notice(content, NOTICE)
        == "발판 폭은 40센티미터 이상이다"
    )

    spaced = ev.strip_notice(
        content.replace(" ", "  "),
        NOTICE,
    )

    assert "연습용" not in spaced
    assert "40센티미터" in spaced
    assert ev.strip_notice(content, None) == content
    assert ev.strip_notice("본문", "") == "본문"


def test_r05_notice_only_chunk_is_not_evidence():
    rows = [
        row(0, 1, "doc-a", 1, NOTICE),
        row(
            0,
            2,
            "doc-b",
            1,
            f"{NOTICE}\n난간 높이는 120센티미터이다",
        ),
    ]

    picked = ev.select_evidence(rows, n_queries=1)

    assert [item["id"] for item in picked] == [f"{B}:1:0"]
    assert NOTICE not in picked[0]["content"]
    assert picked[0]["material"] == "synthetic"
    assert picked[0]["notice"] == NOTICE


# 최종 근거 선택
def test_r06_single_question_keeps_rank_order_and_k():
    rows = [
        row(
            0,
            i,
            "doc-a" if i % 2 else "doc-b",
            i,
            f"사실 {i}",
        )
        for i in range(1, 9)
    ]

    picked = ev.select_evidence(rows, n_queries=1)

    assert [item["rank"] for item in picked] == [1, 2, 3, 4]
    assert len(picked) == ev.FINAL_K


def test_r07_composite_round_robin_beats_dominant_distractor():
    rows = [
        row(0, i, "doc-c", i, f"방해 문서 {i}")
        for i in range(1, 9)
    ]

    rows += [
        row(1, 1, "doc-a", 2, "첫째 사실"),
        row(1, 2, "doc-c", 1, "방해 문서 1"),
    ]

    rows += [
        row(2, 1, "doc-c", 2, "방해 문서 2"),
        row(2, 2, "doc-b", 2, "둘째 사실"),
    ]

    picked = ev.select_evidence(rows, n_queries=3)
    ids = [item["id"] for item in picked]

    assert len(ids) == 4
    assert f"{A}:2:0" in ids
    assert f"{B}:2:0" in ids


def test_r08_duplicate_text_and_ids_removed():
    rows = [
        row(0, 1, "doc-a", 1, f"{NOTICE}\n같은 문장"),
        row(0, 2, "doc-b", 1, "같은 문장"),
        row(0, 3, "doc-a", 1, "같은 문장"),
        row(0, 4, "doc-c", 1, "다른 문장"),
    ]

    picked = ev.select_evidence(rows, n_queries=1)

    assert [item["id"] for item in picked] == [
        f"{A}:1:0",
        f"{C}:1:0",
    ]


def test_r09_materials_one_per_document_legacy_unlisted():
    rows = [
        row(0, 1, "doc-a", 1, "가"),
        row(0, 2, "doc-a", 2, "나"),
        row(0, 3, None, 1, "실제 문서 근거"),
        row(
            0,
            4,
            "doc-b",
            1,
            "다",
            material="real",
            notice=None,
        ),
    ]

    result = ev.materials(
        ev.select_evidence(rows, n_queries=1)
    )

    assert result == [
        {
            "document_id": "doc-a@v1",
            "material": "synthetic",
            "notice": NOTICE,
        },
        {
            "document_id": "doc-b@v1",
            "material": "real",
            "notice": None,
        },
    ]


# 실행 모드 설정
def test_r10_data_mode_rules(monkeypatch):
    assert poc.data_mode() == "legacy"

    monkeypatch.setenv("ONLINE_INGEST_MODE", "supabase")
    assert poc.data_mode() == "hybrid"

    monkeypatch.setenv("RAG_DATA_MODE", "legacy")
    with pytest.raises(ValueError):
        poc.data_mode()

    monkeypatch.delenv("ONLINE_INGEST_MODE")
    monkeypatch.setenv("RAG_DATA_MODE", "bogus")

    with pytest.raises(ValueError):
        poc.data_mode()

    monkeypatch.setenv("RAG_DATA_MODE", "hybrid")
    assert poc.hybrid_rpc() == "poc_match_active_chunks_multi"

    monkeypatch.setenv("RETRIEVAL_RPC", "poc_match_chunks")
    with pytest.raises(ValueError):
        poc.hybrid_rpc()


class HybridUpstream(Upstream):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows
        self.multi_req = []

    def handler(self, request):
        if (
            request.url.host == "db.test"
            and request.url.path.endswith(
                "/rpc/poc_match_active_chunks_multi"
            )
        ):
            self.multi_req.append(request)
            return httpx.Response(200, json=self.rows)

        return super().handler(request)


@pytest.fixture
def hybrid(upstream, monkeypatch):
    rows = [
        row(
            0,
            1,
            "doc-a",
            1,
            f"{NOTICE}\n발판 폭은 40센티미터 이상이다",
        ),
        row(0, 2, None, 3, "실제 문서 근거"),
        row(
            1,
            1,
            "doc-a",
            1,
            f"{NOTICE}\n발판 폭은 40센티미터 이상이다",
        ),
        row(
            2,
            1,
            "doc-b",
            2,
            "난간 높이는 120센티미터이다",
        ),
    ]

    up = HybridUpstream(rows)

    monkeypatch.setattr(
        poc,
        "_transport",
        lambda: httpx.MockTransport(up.handler),
    )
    monkeypatch.setenv("RAG_DATA_MODE", "hybrid")

    return up


def live(q):
    return TestClient(poc.app).post(
        "/api/query",
        json={
            "question": q,
            "live": True,
        },
        headers={
            "Authorization": "Bearer " + TOKEN,
        },
    )


@pytest.mark.parametrize(
    "env",
    [
        {
            "RAG_DATA_MODE": "hybrid",
            "RETRIEVAL_RPC": "poc_match_chunks",
        },
        {
            "ONLINE_INGEST_MODE": "supabase",
            "RETRIEVAL_RPC": "poc_match_chunks",
        },
        {
            "ONLINE_INGEST_MODE": "supabase",
            "RAG_DATA_MODE": "legacy",
        },
        {
            "RAG_DATA_MODE": "bogus",
        },
    ],
)
def test_r11_misconfigured_mode_fails_closed_before_any_provider_call(
    upstream,
    monkeypatch,
    env,
):
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    r = live("발판 폭은 얼마인가요?")

    assert r.status_code == 503
    assert not upstream.emb_req
    assert not upstream.chat_req
    assert not upstream.rpc_req
    assert not upstream.other


# 개인 DB 경로에서는 hybrid 실행을 허용하지 않는다.
def test_r12_personal_db_blocks_hybrid_before_external_calls(
    hybrid,
    monkeypatch,
):
    import scripts.personal_db as personal_db

    def forbidden_connection():
        raise AssertionError(
            "hybrid 요청에서 DB에 접속하면 안 됩니다."
        )

    monkeypatch.setattr(
        personal_db,
        "get_connection",
        forbidden_connection,
    )

    r = live("발판 폭과 난간 높이는 얼마인가요?")

    assert r.status_code == 503
    assert not hybrid.emb_req
    assert not hybrid.chat_req
    assert not hybrid.multi_req
    assert not hybrid.rpc_req
    assert not hybrid.other


# 프롬프트 구성은 외부 호출 없이 별도로 검사한다.
def test_r13_hybrid_prompt_separates_notice_and_material(hybrid):
    evidence = ev.select_evidence(
        hybrid.rows,
        n_queries=3,
    )

    messages = poc.build_messages({
        "route": "prevention",
        "question": "발판 폭과 난간 높이는 얼마인가요?",
        "evidence": evidence,
    })

    system = messages[0][1]
    human = json.loads(messages[1][1])

    assert "합성" in system
    assert "보류" in system
    assert "notice" in system
    assert "실제 법령" in system

    assert all(
        NOTICE not in item["content"]
        for item in human["evidence"]
    )

    materials = {
        item["id"]: item["material"]
        for item in human["evidence"]
    }

    assert materials == {
        f"{A}:1:0": "synthetic",
        f"{B}:2:0": "synthetic",
        f"{LEG}:3:0": "unclassified",
    }

    assert human["source_materials"][0] == {
        "document_id": "doc-a@v1",
        "material": "synthetic",
        "notice": NOTICE,
    }


# 가짜 DB 연결로 개인 스키마 검색과 API 응답을 검사한다.
def test_r14_legacy_uses_personal_schema_and_top4(
    upstream,
    monkeypatch,
):
    import scripts.personal_db as personal_db

    schema = "ax2_hiju200208_png"

    monkeypatch.setenv("DB_SCHEMA", schema)
    monkeypatch.setenv("RAG_DATA_MODE", "legacy")
    monkeypatch.setenv("RETRIEVAL_RPC", "poc_match_chunks")
    monkeypatch.delenv("ONLINE_INGEST_MODE", raising=False)

    rows = [
        {
            "id": f"{CHUNK_PREFIX}:{page}:0",
            "source": "doc.pdf",
            "page": page,
            "content": "근거",
            "similarity": similarity,
        }
        for page, similarity in (
            (3, 0.5),
            (1, 0.4),
            (2, 0.3),
        )
    ]

    preflight = MagicMock()
    preflight.__enter__.return_value = preflight
    preflight.fetchone.return_value = (
        f"{schema}.poc_match_chunks",
    )

    search = MagicMock()
    search.__enter__.return_value = search
    search.fetchall.return_value = rows

    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.cursor.side_effect = [
        preflight,
        search,
    ]

    connection_factory = MagicMock(return_value=conn)

    monkeypatch.setattr(
        personal_db,
        "get_connection",
        connection_factory,
    )

    r = live("안전대 점검")

    assert r.status_code == 200, r.text

    body = r.json()
    assert body["mode"] == "LIVE"
    assert "materials" not in body

    connection_factory.assert_called_once()

    signature = preflight.execute.call_args.args[1][0]
    assert signature == (
        f"{schema}.poc_match_chunks(extensions.vector,integer)"
    )

    statement, params = search.execute.call_args.args
    query_text = statement.as_string()

    assert (
        '"ax2_hiju200208_png"."poc_match_chunks"'
        in query_text
    )
    assert len(json.loads(params[0])) == 1536
    assert params[1] == 4

    assert len(upstream.emb_req) == 1
    assert len(upstream.chat_req) == 1
    assert not upstream.rpc_req
    assert not upstream.other

    assert body["usage"]["embedding_calls"] == 1
    assert body["usage"]["llm_calls"] == 1
    assert body["usage"]["http_requests"] == {
        "embedding": 1,
        "llm": 1,
    }

    assert [item["id"] for item in body["sources"]] == [
        item["id"] for item in rows
    ]

    sent = json.loads(
        upstream.chat_req[0].content
    )["messages"]

    assert sent[0]["content"] == poc.LEGACY_SYSTEM

    assert set(json.loads(sent[1]["content"])) == {
        "role",
        "question",
        "evidence",
    }


def test_r15_hybrid_mock_query_unchanged(monkeypatch):
    monkeypatch.setenv("RAG_DATA_MODE", "hybrid")

    r = TestClient(poc.app).post(
        "/api/query",
        json={
            "question": "안전대 점검",
        },
    )

    assert r.status_code == 200
    assert r.json()["mode"] == "MOCK"
    assert r.json()["sources"] == []


# 등록 시 문서 성격 메타데이터 검사
def test_r16_material_metadata_stored_and_validated(tmp_path):
    import hashlib

    p = tmp_path / "m.pdf"
    p.write_bytes(
        fx.korean_tounicode_pdf([
            [
                NOTICE,
                "발판 폭은 40센티미터 이상이다",
                "작업 전 추락 방지 조치 확인",
                "보호구 착용 상태 점검 항목 확인",
            ]
        ])
    )

    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    repo = MockRepository(tmp_path / "store.json")

    res = process_document(
        p,
        sha256=sha,
        repo=repo,
        embedder=MockEmbedder(1536),
        document_key="m",
        filename="m.pdf",
        origin="local-batch",
        dim=1536,
        material="synthetic",
        notice=NOTICE,
    )

    assert res["status"] == "DONE"

    rec = repo.documents[res["document_id"]]
    assert rec["material"] == "synthetic"
    assert rec["notice"] == NOTICE

    for bad in (
        {"material": "fake"},
        {"notice": ""},
        {"notice": "x" * 501},
    ):
        with pytest.raises(ValueError):
            process_document(
                p,
                sha256=sha,
                repo=repo,
                embedder=MockEmbedder(1536),
                document_key="m",
                filename="m.pdf",
                origin="local-batch",
                dim=1536,
                **bad,
            )


def test_r17_batch_cli_notice_validated(tmp_path):
    from scripts import batch_ingest

    p = tmp_path / "x.pdf"
    p.write_bytes(
        fx.korean_tounicode_pdf([
            ["발판 폭은 40센티미터 이상이다"]
        ])
    )

    with pytest.raises(SystemExit) as exc:
        batch_ingest.main([
            str(p),
            "--manifest",
            str(tmp_path / "m.json"),
            "--notice",
            "  ",
        ])

    assert exc.value.code == 2


def test_r18_migration_003_is_additive():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "supabase/migrations/003_gate_c_material_metadata.sql"
    )

    text = migration.read_text(encoding="utf-8")

    body = "\n".join(
        line
        for line in text.splitlines()
        if not line.strip().startswith("--")
    ).lower()

    assert "poc_match_chunks(" not in body
    assert "alter table public.poc_chunks" not in body
    assert "delete " not in body
    assert "truncate" not in body
    assert "drop " not in body

    assert (
        "grant execute on function "
        "public.poc_match_active_chunks_multi"
        "(jsonb, integer, boolean) to service_role"
        in body
    )

    assert "from public, anon, authenticated" in body
    assert "c.is_active is true and d.state = 'active'" in body