"""Gate D / D-0: runtime properties of the integrated agent, offline.

GD-K checkpoint / resume / exactly-once ledger (subprocess crashes), GD-P parallel subagents and failure isolation,
GD-T MCP (stdio subprocess and Streamable HTTP through the API), GD-R LangSmith trace tree (real SDK, fake transport),
GD-X API streaming and IMP-52 metadata, GD-Y Supabase adapters (PostgREST contract over a mock transport).
"""
import json
import os
import subprocess
import sys
import threading
import time

import anyio
import httpx
import pytest
import requests
from requests.adapters import BaseAdapter

from agentic.checkpoint import StoreCheckpointSaver
from agentic.graph import RunRefused
from agentic.harness import Limits
from agentic.retrieval import LocalHashEmbeddings, LocalSearchBackend
from agentic.store import SqliteAgentStore, owner_hash
from tests.agent_helpers import CORPUS, Upstream, chunk_id, good_answer, service
from tests.offline_helpers import offline  # noqa: F401  (autouse: no network, placeholder secrets)

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = "a" * 32


def _log_counts(path):
    if not os.path.exists(path):
        return {}
    out = {}
    for line in open(path, encoding="utf-8"):
        k = json.loads(line)["kind"]
        out[k] = out.get(k, 0) + 1
    return out


def _crash(tmp_path, fault, answers, question="사다리 설치 각도는?"):
    db, log = str(tmp_path / "a.db"), str(tmp_path / "req.jsonl")
    env = dict(os.environ, AGENT_FAULT_INJECTION="1", AGENT_FAULT=fault, PYTHONPATH=KIT, PYTHONIOENCODING="utf-8")
    code = ("import sys; from tests.agent_helpers import run_start_subprocess as r; "
            "r(sys.argv[1], sys.argv[2], sys.argv[3], 'thread-1', sys.argv[4], 0.3)")
    p = subprocess.run([sys.executable, "-c", code, db, log, question, json.dumps(answers, ensure_ascii=False)], cwd=KIT,
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert p.returncode == 17, p.stderr[-2000:]
    time.sleep(0.4)                                     # the crashed process's lease expires
    return db, log


# ---------------- GD-K checkpoint, resume, exactly-once ----------------
def test_gdk01_crash_between_nodes_resumes_from_checkpoint_without_repeating_paid_calls(tmp_path):
    a = good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")
    db, log = _crash(tmp_path, "node:answer", [a])
    assert _log_counts(log) == {"embedding": 1}                     # died after retrieval, before the LLM
    st = SqliteAgentStore(db)
    assert st.get_thread("thread-1")["status"] == "RUNNING"
    up = Upstream([a], log_path=log)
    svc = service(db, up)
    assert svc.status("thread-1", OWNER)["next_nodes"] == ["answer"]
    r = svc.resume("thread-1", OWNER)
    assert r["status"] == "DONE" and r["attempt"] == 2 and r["decision"] == "ANSWER"
    assert _log_counts(log) == {"embedding": 1, "llm": 1}           # no repeated embedding, one LLM call in total
    assert r["nodes"][:3] == ["guard", "classify", "planner"]       # state restored from the checkpoint
    with pytest.raises(RunRefused) as e:                            # a completed run is never re-run
        svc.resume("thread-1", OWNER)
    assert e.value.code == "COMPLETED" and _log_counts(log)["llm"] == 1


@pytest.mark.parametrize("fault", ["after_llm", "before_llm"])
def test_gdk02_crash_around_a_paid_call_is_uncertain_and_never_auto_retried(tmp_path, fault):
    """after_llm: the provider answered, the result was lost. before_llm: PENDING was written but the request may or
    may not have left. Both are indistinguishable afterwards, so both become UNCERTAIN (no automatic re-send)."""
    a = good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")
    db, log = _crash(tmp_path, fault, [a])
    sent = _log_counts(log).get("llm", 0)
    assert sent == (1 if fault == "after_llm" else 0)
    up = Upstream([a], log_path=log)
    svc = service(db, up)
    r = svc.resume("thread-1", OWNER)
    assert r["status"] == "UNCERTAIN" and r["error"]["code"] == "PAID_CALL_OUTCOME_UNKNOWN"
    assert _log_counts(log).get("llm", 0) == sent                   # nothing re-sent
    with pytest.raises(RunRefused) as e:
        svc.resume("thread-1", OWNER)
    assert e.value.code == "UNCERTAIN"
    assert [c["status"] for c in svc.d.store.calls("thread-1") if c["kind"] == "llm"] == ["PENDING"]


def test_gdk03_completed_paid_call_is_reused_after_a_crash(tmp_path):
    """Crash after the ledger recorded DONE (inside verify): the resumed run reuses the stored LLM result."""
    a = good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")
    db, log = _crash(tmp_path, "node:verify", [a])
    assert _log_counts(log) == {"embedding": 1, "llm": 1}
    svc = service(db, Upstream([], log_path=log))
    r = svc.resume("thread-1", OWNER)
    assert r["status"] == "DONE" and _log_counts(log) == {"embedding": 1, "llm": 1}


def test_gdk04_concurrent_execution_of_one_thread_is_refused(tmp_path):
    gate, release = threading.Event(), threading.Event()

    class Slow(LocalSearchBackend):
        def search(self, *a, **k):
            gate.set()
            release.wait(10)
            return super().search(*a, **k)
    up = Upstream([good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")])
    svc = service(str(tmp_path / "a.db"), up, backend=Slow(CORPUS, LocalHashEmbeddings(1536)))
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", svc.start("사다리 설치 각도는?", OWNER, thread_id="T")))
    t.start()
    assert gate.wait(10)
    for fn in (lambda: svc.start("사다리 설치 각도는?", OWNER, thread_id="T"), lambda: svc.resume("T", OWNER)):
        with pytest.raises(RunRefused) as e:
            fn()
        assert e.value.code in ("BUSY", "COMPLETED") and e.value.http == 409
    with pytest.raises(RunRefused) as e:
        svc.resume("T", owner_hash("intruder"))
    assert e.value.http == 404
    release.set()
    t.join(20)
    assert out["r"]["status"] == "DONE" and len(up.chat_req) == 1


def test_gdk05_failed_run_can_be_resumed_and_completes(tmp_path):
    a = good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")
    up = Upstream([a], chat_status=503)
    svc = service(str(tmp_path / "a.db"), up)
    r = svc.start("사다리 설치 각도는?", OWNER, thread_id="F")
    assert r["status"] == "FAILED" and r["error"]["retryable"] and len(up.chat_req) == 1
    up.chat_status = 200
    r2 = svc.resume("F", OWNER)
    assert r2["status"] == "DONE" and len(up.chat_req) == 2 and len(up.emb_req) == 1
    assert [c["status"] for c in svc.d.store.calls("F")] == ["DONE", "DONE"]


def test_gdk06_cumulative_caps_survive_a_restart(tmp_path):
    db = str(tmp_path / "a.db")
    a = good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")
    up1 = Upstream([a])
    assert service(db, up1, caps={"llm": 1, "embedding": 5}).start("사다리 설치 각도는?", OWNER)["status"] == "DONE"
    up2 = Upstream([a])                                            # "new process": new service, same store
    r = service(db, up2, caps={"llm": 1, "embedding": 5}).start("사다리 설치 각도는?", OWNER)
    assert r["status"] == "STOPPED" and r["reason"] == "CUMULATIVE_CAP_LLM" and not up2.chat_req
    assert SqliteAgentStore(db).usage("test") == {"embedding": 2, "llm": 1}


def test_gdk07_checkpointer_contract(tmp_path):
    from langgraph.checkpoint.base import empty_checkpoint
    saver = StoreCheckpointSaver(SqliteAgentStore(str(tmp_path / "c.db")))
    cfg = {"configurable": {"thread_id": "x", "checkpoint_ns": ""}}
    ck1 = empty_checkpoint()
    ck1["channel_values"] = {"question": "질문", "plan": [{"id": "t1"}]}
    c1 = saver.put(cfg, ck1, {"source": "input", "step": -1}, {})
    ck2 = empty_checkpoint()
    c2 = saver.put(c1, ck2, {"source": "loop", "step": 0}, {})
    saver.put_writes(c2, [("evidence", [1, 2])], task_id="task-1")
    saver.put_writes(c2, [("evidence", [9])], task_id="task-1")       # regular writes are not overwritten
    t = saver.get_tuple({"configurable": {"thread_id": "x", "checkpoint_ns": ""}})
    assert t.checkpoint["id"] == ck2["id"] and t.parent_config["configurable"]["checkpoint_id"] == ck1["id"]
    assert t.pending_writes == [("task-1", "evidence", [1, 2])] and t.metadata["step"] == 0
    old = saver.get_tuple(c1)
    assert old.checkpoint["channel_values"]["question"] == "질문"
    assert [x.checkpoint["id"] for x in saver.list(cfg)] == [ck2["id"], ck1["id"]]
    assert [x.checkpoint["id"] for x in saver.list(cfg, limit=1)] == [ck2["id"]]
    assert [x.checkpoint["id"] for x in saver.list(cfg, before=c2)] == [ck1["id"]]
    assert saver.get_tuple({"configurable": {"thread_id": "other", "checkpoint_ns": ""}}) is None
    v1 = saver.get_next_version(None, None)
    assert saver.get_next_version(v1, None) > v1


# ---------------- GD-P subagents ----------------
def test_gdp01_subagents_run_in_parallel_with_their_own_ids(tmp_path):
    barrier = threading.Barrier(2, timeout=10)

    class Meeting(LocalSearchBackend):
        def search(self, *a, **k):
            barrier.wait()                       # both subagents must be inside search at the same time
            return super().search(*a, **k)
    c1, c2 = chunk_id("dev-ladder", 1), chunk_id("dev-hotwork", 2)
    ans = {"decision": "ANSWER", "reason": "ok", "answer": f"사다리 각도는 75도다 [출처: {c1}] 화재 감시자는 1명이다 합성 교육 자료다 [출처: {c2}]",
           "citations": [c1, c2], "unanswered": []}
    svc = service(str(tmp_path / "a.db"), Upstream([ans]), backend=Meeting(CORPUS, LocalHashEmbeddings(1536)))
    r = svc.start("사다리 설치 각도는 몇 도이고, 화기 작업 중 화재 감시자는 몇 명인가요?", OWNER, thread_id="P")
    assert r["status"] == "DONE" and [s["status"] for s in r["subagents"]] == ["OK", "OK"]
    assert {s["agent_id"] for s in r["subagents"]} == {"P/retrieval/t1", "P/retrieval/t2"}
    assert all(s["parent_id"] == "P" and s["role"] == "retrieval" for s in r["subagents"])


def test_gdp02_subagent_failure_is_isolated_and_replanned_once(tmp_path):
    state = {"failed": False}

    class Flaky(LocalSearchBackend):
        def search(self, vector, terms, *a, **k):
            if "감시자" in terms and not state["failed"]:
                state["failed"] = True
                raise RuntimeError("search backend unavailable")
            return super().search(vector, terms, *a, **k)
    c1, c2 = chunk_id("dev-ladder", 1), chunk_id("dev-hotwork", 2)
    ans = {"decision": "ANSWER", "reason": "ok", "answer": f"사다리 각도는 75도다 [출처: {c1}] 화재 감시자는 1명이다 합성 교육 자료다 [출처: {c2}]",
           "citations": [c1, c2], "unanswered": []}
    svc = service(str(tmp_path / "a.db"), Upstream([ans]), backend=Flaky(CORPUS, LocalHashEmbeddings(1536)))
    r = svc.start("사다리 설치 각도는 몇 도이고, 화기 작업 중 화재 감시자는 몇 명인가요?", OWNER)
    by = {s["task_id"]: s["status"] for s in r["subagents"]}
    assert by == {"t1": "OK", "t2": "FAILED", "t2-r": "OK"} and r["replans"] == 1
    assert r["status"] == "DONE" and r["usage"]["embedding_calls"] == 1      # the re-plan reuses the batched vector


def test_gdp04_all_subagents_failing_in_one_step_is_isolated(tmp_path):
    class Down(LocalSearchBackend):
        def search(self, *a, **k):
            raise RuntimeError("search backend unavailable")
    up = Upstream([])
    svc = service(str(tmp_path / "a.db"), up, backend=Down(CORPUS, LocalHashEmbeddings(1536)))
    r = svc.start("사다리 설치 각도는 몇 도이고, 화기 작업 중 화재 감시자는 몇 명인가요?", OWNER)
    assert r["status"] == "ABSTAINED" and r["reason"] == "NO_EVIDENCE" and not up.chat_req
    assert {s["status"] for s in r["subagents"]} == {"FAILED"} and len(r["subagents"]) == 4     # 2 + 2 re-planned


def test_gdp03_default_limits_admit_the_worst_legitimate_path(tmp_path):
    """3 sub-questions, every one re-planned, two answer rounds: must fit the default limits (no false STOPPED)."""
    calls = {"n": 0}

    class FirstEmpty(LocalSearchBackend):
        def search(self, *a, **k):
            calls["n"] += 1
            return [] if calls["n"] <= 3 else super().search(*a, **k)
    bad = {"decision": "ANSWER", "reason": "x", "answer": "근거 없는 답", "citations": [], "unanswered": []}
    q = "사다리 설치 각도는 몇 도이고, 화기 작업 중 화재 감시자는 몇 명이며, 소음 구역 귀마개 기준은 무엇인가요?"
    svc = service(str(tmp_path / "a.db"), Upstream([bad, bad]), backend=FirstEmpty(CORPUS, LocalHashEmbeddings(1536)))
    r = svc.start(q, OWNER)
    assert len(r["plan"]) >= 4 and r["replans"] == 1
    assert r["status"] == "ABSTAINED" and r["reason"] == "VERIFICATION_FAILED", (r["status"], r["reason"], r["usage"])
    lim = Limits()
    assert r["usage"]["agent_calls"] <= lim.max_agent_calls and r["usage"]["steps"] <= lim.max_steps


# ---------------- GD-T MCP ----------------
def test_gdt01_mcp_stdio_initialize_discover_and_call():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "agentic.mcp_server"], cwd=KIT,
                                       env={**os.environ, "PYTHONPATH": KIT, "PYTHONIOENCODING": "utf-8"})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                tools = await s.list_tools()
                hit = await s.call_tool("search_documents", {"query": "사다리 설치 각도", "limit": 2})
                ev = await s.call_tool("get_evidence", {"chunk_ids": [chunk_id("dev-ladder", 1)]})
                bad = await s.call_tool("get_evidence", {"chunk_ids": ["not-an-id"]})
                return init, tools, hit, ev, bad
    init, tools, hit, ev, bad = anyio.run(go)
    assert init.serverInfo.name == "gate-d-documents"
    assert {t.name for t in tools.tools} == {"search_documents", "get_evidence", "get_document_status"}
    rows = json.loads(hit.content[0].text) if not hit.structuredContent else hit.structuredContent["result"]
    assert rows[0]["source"] == "dev-ladder.pdf" and rows[0]["material"] == "synthetic" and len(rows) <= 2
    assert not ev.isError and "75" in json.dumps(ev.structuredContent or ev.content[0].text, ensure_ascii=False)
    assert bad.isError                                              # argument validation


def _mcp_http(headers, calls):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    import api.index as poc

    async def go():
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=poc.app), base_url="http://testserver", headers=headers,
                                   timeout=30)
        async with client:
            async with streamable_http_client("http://testserver/api/mcp", http_client=client) as (r, w, _):   # no slash (Vercel rewrite)
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    out = [await s.list_tools()]
                    for name, args in calls:
                        out.append(await s.call_tool(name, args))
                    return out
    return anyio.run(go)


def test_gdt02_mcp_remote_http_auth_limits_and_tools(monkeypatch):
    from fastapi.testclient import TestClient
    import api.index as poc
    from agentic import mcp_server
    monkeypatch.setattr(mcp_server, "_admitted", {"n": 0})
    c = TestClient(poc.app)
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                                          "clientInfo": {"name": "t", "version": "0"}}}
    hdr = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    monkeypatch.delenv("MCP_ENABLED", raising=False)
    assert c.post("/api/mcp/", json=body, headers=hdr).status_code == 403            # off by default
    assert c.post("/api/mcp", json=body, headers=hdr, follow_redirects=False).status_code == 403   # same app without slash
    monkeypatch.setenv("MCP_ENABLED", "1")
    assert c.post("/api/mcp/", json=body, headers=hdr).status_code == 401
    assert c.post("/api/mcp/", json=body, headers={**hdr, "Authorization": "Bearer wrong"}).status_code == 401
    auth = {"Authorization": "Bearer " + os.environ["POC_TOKEN"]}
    out = _mcp_http(auth, [("get_document_status", {"document_key": "dev-ladder"}),
                           ("get_evidence", {"chunk_ids": [chunk_id("dev-injection", 1)]})])
    assert {t.name for t in out[0].tools} == {"search_documents", "get_evidence", "get_document_status"}
    assert "ACTIVE" in json.dumps(out[1].structuredContent)
    text = json.dumps(out[2].structuredContent, ensure_ascii=False)
    assert "합성 교육 자료" not in text or "notice" in text                          # evidence text, notice stripped
    monkeypatch.setenv("MCP_MAX_REQUESTS", str(mcp_server._admitted["n"]))
    assert c.post("/api/mcp/", json=body, headers={**hdr, **auth}).status_code == 429  # per-process request cap


# ---------------- GD-R LangSmith trace tree ----------------
class FakeLangSmith(BaseAdapter):
    def __init__(self, status=200):
        super().__init__()
        self.reqs, self.status = [], status

    def send(self, request, **kw):
        self.reqs.append((request.method, request.url, request.body))
        r = requests.Response()
        r.status_code, r._content, r.request, r.url = self.status, b"{}", request, request.url
        r.headers["Content-Type"] = "application/json"
        return r

    def close(self):
        pass

    def runs(self):
        runs = {}
        for m, u, b in self.reqs:
            d = json.loads(b)
            rid = d.get("id") or u.rsplit("/", 1)[-1]
            runs.setdefault(rid, {}).update({k: v for k, v in d.items() if v is not None})
        return runs


@pytest.fixture
def tracing_env(monkeypatch):
    monkeypatch.setenv("AGENT_TRACING", "1")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2" + "_placeholder_tracing_key_0000")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://langsmith.test")
    monkeypatch.setenv("AGENT_MATERIAL_SCOPE", "synthetic")


def _traced(tmp_path, adapter, answers, question="사다리 설치 각도는?", materials=("synthetic",), counters=None):
    from agentic.tracing import make_client
    cnt = counters if counters is not None else {}
    client = make_client(cnt, batch=False, adapter=adapter)
    svc = service(str(tmp_path / "a.db"), Upstream(answers), trace_client=client, trace_cap=3,
                  materials=list(materials) if materials else None)
    return svc, cnt


def test_gdr01_nested_trace_tree(tmp_path, tracing_env):
    fake = FakeLangSmith()
    svc, cnt = _traced(tmp_path, fake, [good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")])
    r = svc.start("사다리 설치 각도는?", OWNER, trace=True)
    assert r["status"] == "DONE" and r["trace"]["enabled"]
    runs = fake.runs()
    roots = [x for x in runs.values() if not x.get("parent_run_id")]
    assert len(roots) == 1 and roots[0]["name"] == "agentic_rag" and roots[0]["id"] == r["trace"]["root_run_id"]
    by_name = {}
    for x in runs.values():
        by_name.setdefault(x["name"], []).append(x)
    parent = lambda x: runs[x["parent_run_id"]]["name"]  # noqa: E731
    for node in ("guard", "classify", "planner", "evidence", "context", "answer", "verify", "finalize"):
        assert parent(by_name[node][0]) == "agentic_rag", node
    assert parent(by_name["retrieval_agent"][0]) == "agentic_rag"
    ret = [x for x in runs.values() if x.get("run_type") == "retriever"]
    assert ret and runs[ret[0]["parent_run_id"]]["name"] == "search"
    llm = [x for x in runs.values() if x.get("run_type") == "llm"]
    assert len(llm) == 1 and "answer_agent[0]" in {runs[llm[0]["parent_run_id"]]["name"], parent(runs[llm[0]["parent_run_id"]])}
    tool = [x for x in runs.values() if x.get("run_type") == "tool"]
    assert {t["name"] for t in tool} >= {"get_evidence"}
    assert all(x["trace_id"] == roots[0]["id"] for x in runs.values())
    usage = json.dumps(llm[0].get("outputs", {})) + json.dumps(llm[0].get("extra", {}))
    assert "900" in usage                                         # token usage reaches the trace
    assert cnt["langsmith_http"] == len(fake.reqs) and len(fake.reqs) >= 2 * len(runs) - 2
    sent = json.dumps([b.decode() if isinstance(b, bytes) else b for _, _, b in fake.reqs])
    assert "lsv2_placeholder" not in sent and "placeholder-openai-key" not in sent


def test_gdr02_tracing_is_off_unless_every_condition_holds(tmp_path, tracing_env, monkeypatch):
    fake = FakeLangSmith()
    monkeypatch.setenv("LANGSMITH_TRACING", "true")               # even with the global switch on
    svc, _ = _traced(tmp_path, fake, [good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")])
    r = svc.start("사다리 설치 각도는?", OWNER, trace=False)
    assert not r["trace"]["enabled"] and not fake.reqs
    monkeypatch.setenv("AGENT_MATERIAL_SCOPE", "all")
    r2 = svc.start("사다리 설치 각도는?", OWNER, trace=True)
    assert not r2["trace"]["enabled"] and "synthetic" in r2["trace"]["why"] and not fake.reqs


def test_gdr03_scope_violation_stops_a_traced_run(tmp_path, tracing_env):
    """If non-synthetic evidence ever reached a traced run, the run stops before any model call."""
    fake = FakeLangSmith()
    up = Upstream([good_answer("dev-unlabeled-memo", 1, "x")])
    from agentic.tracing import make_client
    svc = service(str(tmp_path / "a.db"), up, trace_client=make_client({}, batch=False, adapter=fake), trace_cap=3,
                  materials=None)                              # backend not restricted: simulates a filter bug
    r = svc.start("고소 작업대 비상 하강 장치 시험은?", OWNER, trace=True)
    assert r["status"] == "STOPPED" and r["reason"] == "TRACE_SCOPE_VIOLATION" and not up.chat_req


def test_gdr04_trace_transport_failure_does_not_change_the_result(tmp_path, tracing_env):
    fake = FakeLangSmith(status=500)
    cnt = {}
    svc, _ = _traced(tmp_path, fake, [good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")], counters=cnt)
    r = svc.start("사다리 설치 각도는?", OWNER, trace=True)
    assert r["status"] == "DONE" and cnt.get("langsmith_http_errors", 0) >= 1
    assert all(m in ("POST", "PATCH") for m, _, _ in fake.reqs)


def test_gdr05_trace_slots_are_capped(tmp_path, tracing_env):
    fake = FakeLangSmith()
    a = good_answer("dev-ladder", 1, "사다리 각도는 75도로 설치한다.")
    from agentic.tracing import make_client
    svc = service(str(tmp_path / "a.db"), Upstream([a, a]), trace_client=make_client({}, batch=False, adapter=fake),
                  trace_cap=1, materials=["synthetic"])
    assert svc.start("사다리 설치 각도는?", OWNER, trace=True)["trace"]["enabled"]
    n = len(fake.reqs)
    r = svc.start("사다리 설치 각도는?", OWNER, trace=True)
    assert r["status"] == "DONE" and not r["trace"]["enabled"] and "cap" in r["trace"]["why"] and len(fake.reqs) == n


def test_gdr06_redaction():
    from agentic.tracing import redact
    fake_key, fake_bearer, fake_jwt = "sk-" + "k" * 20, "Bearer " + "b" * 20, "eyJ" + "j" * 30   # built at runtime
    s = redact({"a": f"key {fake_key} and {fake_bearer}", "b": [fake_jwt]})
    assert "sk-" not in json.dumps(s) and "eyJ" not in json.dumps(s) and json.dumps(s).count("[REDACTED]") == 3


# ---------------- GD-X API streaming and IMP-52 ----------------
def test_gdx01_sse_stream_emits_node_events_and_result(monkeypatch):
    from fastapi.testclient import TestClient
    import api.index as poc
    from api import agent as A
    monkeypatch.setenv("AGENT_SQLITE_PATH", ":memory:")
    A._mock.clear()
    c = TestClient(poc.app)
    with c.stream("POST", "/api/agent/runs/stream", json={"question": "사다리 설치 각도는?"}, headers={"X-Agent-User": "u"}) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        text = "".join(r.iter_text())
    events = [(b.split("\n")[0][7:], json.loads(b.split("\n")[1][6:])) for b in text.strip().split("\n\n")]
    kinds = [k for k, _ in events]
    assert kinds[0] == "start" and kinds[-1] == "result" and kinds.count("node") >= 8
    assert [d["node"] for k, d in events if k == "node"][:3] == ["guard", "classify", "planner"]
    assert events[-1][1]["status"] == "DONE" and events[-1][1]["thread_id"] == events[0][1]["thread_id"]
    A._mock.clear()


def test_gdx02_material_metadata_on_online_registration(monkeypatch):
    from fastapi.testclient import TestClient
    from api import documents
    from api.index import app
    from tests import pdf_fixtures as fx
    from tests.test_gate_c_local_mock import KO_PAGES
    monkeypatch.setenv("ONLINE_INGEST_MODE", "mock")
    documents.reset_state()
    c = TestClient(app)
    h = {"Authorization": "Bearer " + os.environ["POC_TOKEN"], "Content-Type": "application/pdf", "X-Filename": "m.pdf"}
    pdf = fx.korean_tounicode_pdf(KO_PAGES)
    assert c.post("/api/documents", content=pdf, headers={**h, "X-Material": "official"}).status_code == 400
    r = c.post("/api/documents", content=pdf, headers={**h, "X-Material": "synthetic", "X-Notice": "%ED%95%A9%EC%84%B1"})
    assert r.status_code == 201 and r.json()["material"] == "synthetic" and r.json()["notice"] == "합성"
    documents.reset_state()
    r2 = c.post("/api/documents", content=pdf, headers=h)
    assert r2.status_code == 201 and r2.json()["material"] == "unclassified"
    documents.reset_state()


def test_gdx03_upload_ticket_carries_material(monkeypatch):
    from tests.test_gate_c_saas import FakeRepo, FakeStorage, MockEmbedder, EMBEDDING_DIM, KO_PAGES, fx
    from fastapi.testclient import TestClient
    from api import documents
    from api.index import app
    from scripts import saas_adapters
    repo, storage = FakeRepo(), FakeStorage()
    monkeypatch.setenv("ONLINE_INGEST_MODE", "supabase")
    monkeypatch.setenv("ONLINE_RUN_ID", "test-run")
    documents.reset_saas()
    monkeypatch.setattr(documents, "_repo", lambda **kw: repo)
    monkeypatch.setattr(documents, "_storage", lambda: storage)
    monkeypatch.setattr(saas_adapters, "OpenAIEmbedder", lambda *a, **k: MockEmbedder(EMBEDDING_DIM))
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer " + os.environ["POC_TOKEN"]
    data = fx.korean_tounicode_pdf(KO_PAGES)
    t = c.post("/api/documents/uploads", json={"filename": "s.pdf", "size": len(data), "material": "synthetic",
                                               "notice": "합성 교육 자료"})
    assert t.status_code == 201 and t.json()["material"] == "synthetic"
    row = repo.uploads[t.json()["upload_id"]]
    assert row["material"] == "synthetic" and row["notice"] == "합성 교육 자료"
    storage.objects[f"test-run/{t.json()['upload_id']}.pdf"] = data
    done = c.post(f"/api/documents/uploads/{t.json()['upload_id']}/complete", headers={"X-Upload-Secret": t.json()["upload_secret"]})
    assert done.status_code == 201 and done.json()["material"] == "synthetic"
    plain = c.post("/api/documents/uploads", json={"filename": "p.pdf", "size": len(data)})
    assert "material" not in repo.uploads[plain.json()["upload_id"]]          # unclassified: column untouched
    documents.reset_saas()


# ---------------- GD-Y Supabase adapters (contract, mock transport) ----------------
def test_gdy01_supabase_store_and_search_use_only_rest_rpcs_with_the_service_key():
    from agentic.retrieval import SupabaseSearchBackend
    from agentic.store import SupabaseAgentStore
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        name = req.url.path.rsplit("/", 1)[-1]
        if name == "poc_agent_claim":
            return httpx.Response(200, json={"result": "NEW"})
        if name == "poc_agent_begin_call":
            return httpx.Response(200, json={"status": "GO", "used": 1})
        if name == "poc_match_hybrid":
            return httpx.Response(200, json=[{"id": "a" * 64 + ":1:0", "document_id": "d", "source": "d.pdf", "page": 1,
                                              "content": "본문", "channel": "keyword", "rank": 1, "similarity": None,
                                              "keyword_score": 1.0, "material": "synthetic", "notice": None}])
        return httpx.Response(200, json=[])
    cnt = {}
    tr = httpx.MockTransport(handler)
    st = SupabaseAgentStore("https://db.test", "service-key-placeholder", counter=cnt, transport=tr)
    assert st.claim("t", "o", "l", 30, create=True)["result"] == "NEW"
    assert st.begin_call("t", "k", "llm", "s", 5)["status"] == "GO"
    be = SupabaseSearchBackend("https://db.test", "service-key-placeholder", counter=cnt, transport=tr)
    rows = be.search(None, ["사다리"], 8, ["synthetic"], True)
    assert rows and rows[0]["material"] == "synthetic"
    paths = [r.url.path for r in seen]
    assert all(p.startswith("/rest/v1/") for p in paths) and "/rest/v1/rpc/poc_match_hybrid" in paths
    assert all(r.headers["apikey"] == "service-key-placeholder" for r in seen)
    body = json.loads(next(r for r in seen if r.url.path.endswith("poc_match_hybrid")).content)
    assert body["query_terms"] == ["사다리"] and body["p_materials"] == ["synthetic"] and body["query_embedding"] is None
    assert sum(cnt.values()) == len(seen)
