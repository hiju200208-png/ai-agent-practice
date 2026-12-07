"""Regression tests for defects found in the 2026-12-05 local PoC (IMP-03, IMP-05, IMP-06).
They must run without network access, provider keys or a database."""
import logging

import pytest
from fastapi.testclient import TestClient

import api.index as poc

client = TestClient(poc.app)


def ask(question, **kw):
    return client.post("/api/query", json={"question": question, **kw})


# IMP-03: routing must not treat "방법"(method) or similar words as law references.
@pytest.mark.parametrize("question", [
    "법령", "법", "안전 규정 알려줘", "관련 법규 확인", "안전대 설치 기준",
    "산업안전보건법에 따른 안전대 의무", "중대재해처벌법 적용 대상", "시행규칙 제32조",
])
def test_regulation_questions_route_to_regulation(question):
    r = ask(question)
    assert r.status_code == 200
    assert r.json()["route"] == "regulation"


@pytest.mark.parametrize("question", [
    "예방", "추락 사고를 줄이려면?", "보호구 착용 방법", "추락 사고 예방 방법",
    "안전 방법", "안전대 사용법", "위험성평가 기법", "보호구 착용법을 알려줘",
])
def test_prevention_questions_route_to_prevention(question):
    r = ask(question)
    assert r.status_code == 200
    assert r.json()["route"] == "prevention"


# IMP-05: blank or invisible-only questions are rejected at the API boundary.
@pytest.mark.parametrize("question", ["   ", "\t\n", "　", "​", " ​ ﻿ "])
def test_blank_questions_rejected(question):
    assert ask(question).status_code == 422


def test_question_with_surrounding_spaces_still_accepted():
    r = ask("  법령  ")
    assert r.status_code == 200 and r.json()["route"] == "regulation"


# IMP-08: explicit charset so Windows PowerShell 5.1 Invoke-RestMethod decodes Korean text.
@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/health", None), ("post", "/api/query", {"question": "법령"}), ("post", "/api/query", {"question": ""}),
])
def test_json_responses_declare_utf8(method, path, body):
    r = client.get(path) if method == "get" else client.post(path, json=body)
    assert r.headers["content-type"].replace(" ", "").lower() == "application/json;charset=utf-8"


# IMP-06: a 503 must leave an error record with a trace id, without secrets or question text.
def _boom(*args, **kwargs):
    raise RuntimeError("upstream said: credential fragment FAKE-CRED-FRAGMENT-123")


def test_503_is_logged_with_trace_id(monkeypatch, caplog):
    monkeypatch.setattr(poc.graph, "invoke", _boom)
    with caplog.at_level(logging.ERROR, logger="instructor_poc"):
        r = ask("민감한 원문 질문 텍스트")
    assert r.status_code == 503
    trace_id = r.headers.get("x-trace-id")
    assert trace_id and trace_id in r.json()["detail"]
    records = [rec.getMessage() for rec in caplog.records if rec.name == "instructor_poc"]
    assert any(trace_id in m and "RuntimeError" in m for m in records), records
    logged = caplog.text + r.text
    assert "FAKE-CRED-FRAGMENT-123" not in logged
    assert "민감한 원문 질문 텍스트" not in logged


def test_503_log_does_not_contain_live_token(monkeypatch, caplog):
    monkeypatch.setattr(poc.graph, "invoke", _boom)
    monkeypatch.setenv("LIVE_ENABLED", "1")
    monkeypatch.setenv("POC_TOKEN", "tok-very-secret-xyz")
    with caplog.at_level(logging.DEBUG):
        r = client.post("/api/query", json={"question": "법령", "live": True},
                        headers={"Authorization": "Bearer tok-very-secret-xyz"})
    assert r.status_code == 503
    assert "tok-very-secret-xyz" not in caplog.text + r.text
