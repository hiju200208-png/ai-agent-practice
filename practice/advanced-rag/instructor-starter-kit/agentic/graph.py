"""Run service for the integrated agent: start / resume / cancel / status / stream.

Identifiers:
  thread_id   one question's execution (LangGraph thread, checkpoint key, paid-call ledger scope); server-issued UUID
  attempt     execution attempt of a thread (1 = first run, 2.. = resumes); run id = "<thread_id>#<attempt>"
  owner       hash of the caller's user id: threads, checkpoints access and memory are owner-scoped
  agent ids   "<thread_id>/retrieval/<task>" for subagents (parent = thread)
  trace id    LangSmith root run id (only when tracing is allowed)
"""
from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from agentic.agents import TERMINAL, RunCtx, build_graph
from agentic.checkpoint import StoreCheckpointSaver
from agentic.harness import Harness, HarnessStop, Limits, UncertainCall, classify
from agentic.tools import Tools
from agentic.tracing import make_client, material_scope, run_tracing, tracing_allowed


class RunRefused(Exception):
    def __init__(self, code: str, http: int):
        super().__init__(code)
        self.code, self.http = code, http


@dataclass
class Deps:
    store: Any
    backend: Any
    base_embeddings: Any = None      # provider Embeddings (LIVE) or LocalHashEmbeddings (MOCK)
    model: Any = None                # chat model (LIVE) or None (MOCK extractive)
    live: bool = False
    scope: str = "gate-d"
    caps: dict = field(default_factory=dict)
    materials: list | None = None
    strategy: str = "hybrid"
    multi: bool = True
    counters: dict = field(default_factory=dict)
    trace_cap: int | None = None
    trace_client_factory: Any = None   # tests inject a mock-transport client
    verify_gate: bool = True           # evaluation baseline ablation only (see RunCtx.verify_gate)


class AgentService:
    def __init__(self, deps: Deps, limits: Limits | None = None, lease_s: float | None = None, cancel_poll_s: float = 0.5):
        self.d = deps
        self.cancel_poll_s = cancel_poll_s     # cancel flag re-read interval (bounds store reads per run)
        self.limits = limits or Limits.from_env()
        self.lease_s = lease_s if lease_s is not None else self.limits.deadline_s + 30

    # ---- helpers ----
    def _ctx(self, thread_id: str, owner: str, attempt: int, usage: dict | None, traced: bool) -> RunCtx:
        from agentic.retrieval import BatchedEmbeddings
        last = {"t": 0.0, "v": False}

        def cancel_check():
            now = time.monotonic()
            if now - last["t"] >= self.cancel_poll_s:
                last["t"], last["v"] = now, self.d.store.cancel_requested(thread_id)
            return last["v"]
        h = Harness(self.limits, cancel_check=cancel_check, usage=usage)
        return RunCtx(store=self.d.store, backend=self.d.backend, tools=Tools(self.d.backend, self.d.materials), harness=h,
                      thread_id=thread_id, owner=owner, attempt=attempt,
                      batched=BatchedEmbeddings(self.d.base_embeddings) if self.d.base_embeddings is not None else None,
                      model=self.d.model, scope=self.d.scope, caps=self.d.caps, materials=self.d.materials,
                      strategy=self.d.strategy, multi=self.d.multi, trace_synthetic_only=traced,
                      verify_gate=self.d.verify_gate)

    def _graph(self, ctx: RunCtx):
        return build_graph(ctx, checkpointer=StoreCheckpointSaver(self.d.store))

    def _config(self, thread_id: str, root_run_id: str | None = None):
        cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": self.limits.max_steps + 6,
               "run_name": "agentic_rag", "metadata": {"thread_id": thread_id}}
        if root_run_id:
            cfg["run_id"] = root_run_id
        return cfg

    def _trace(self, requested: bool, thread_id: str, attempt: int):
        ok, why = tracing_allowed(requested)
        if not ok:
            return None, why, None
        r = self.d.store.begin_call(thread_id, f"trace:{attempt}", "langsmith_trace", self.d.scope, self.d.trace_cap)
        if r["status"] == "CAP":
            return None, "cumulative trace cap reached", None
        if r["status"] != "GO":
            return None, "trace slot already used", None
        client = (self.d.trace_client_factory or (lambda: make_client(self.d.counters)))()
        return client, "ok", str(uuid.uuid4())

    # ---- public ----
    def start(self, question: str, owner: str, *, conversation_id: str | None = None, trace: bool = False,
              thread_id: str | None = None, on_event=None) -> dict:
        thread_id = thread_id or str(uuid.uuid4())
        import hashlib
        c = self.d.store.claim(thread_id, owner, self._lease_owner(), self.lease_s, create=True,
                               question_sha=hashlib.sha256(question.encode()).hexdigest(), run_id=thread_id)
        if c["result"] != "NEW":
            raise RunRefused(c["result"], 404 if c["result"] == "FORBIDDEN" else 409)
        inp = {"question": question, "owner": owner, "thread_id": thread_id, "conversation_id": conversation_id or thread_id,
               "live": self.d.live, "attempts": 0, "replans": 0}
        return self._execute(thread_id, owner, 1, inp, trace, on_event)

    def resume(self, thread_id: str, owner: str, *, trace: bool = False) -> dict:
        c = self.d.store.claim(thread_id, owner, self._lease_owner(), self.lease_s, create=False)
        if c["result"] in ("NOT_FOUND", "FORBIDDEN"):
            raise RunRefused("NOT_FOUND", 404)
        if c["result"] != "RESUME":
            raise RunRefused(c["result"], 409)
        t = self.d.store.get_thread(thread_id)
        return self._execute(thread_id, owner, int(t.get("attempts") or 2), None, trace)

    def cancel(self, thread_id: str, owner: str) -> str:
        return self.d.store.request_cancel(thread_id, owner)

    def status(self, thread_id: str, owner: str) -> dict:
        t = self.d.store.get_thread(thread_id)
        if t is None or t["owner"] != owner:
            raise RunRefused("NOT_FOUND", 404)
        ctx = self._ctx(thread_id, owner, int(t.get("attempts") or 1), None, False)
        snap = self._graph(ctx).get_state(self._config(thread_id))
        return {"thread_id": thread_id, "status": t["status"], "attempts": t["attempts"], "cancel_requested": t["cancel_requested"],
                "next_nodes": list(snap.next) if snap else [], "result": t.get("result"), "error": t.get("error"),
                "checkpoints": sum(1 for _ in StoreCheckpointSaver(self.d.store).list(self._config(thread_id))),
                "events": len(self.d.store.events(thread_id))}

    def _lease_owner(self) -> str:
        return f"{os.getpid()}-{uuid.uuid4().hex[:8]}"

    def _execute(self, thread_id: str, owner: str, attempt: int, inp: dict | None, trace: bool, on_event=None) -> dict:
        lease = self._current_lease(thread_id)
        prior = None
        if inp is None:
            ctx0 = self._ctx(thread_id, owner, attempt, None, False)
            snap = self._graph(ctx0).get_state(self._config(thread_id))
            prior = (snap.values or {}).get("harness") if snap else None
        client, trace_why, root = self._trace(trace, thread_id, attempt)
        ctx = self._ctx(thread_id, owner, attempt, {k: v for k, v in (prior or {}).items() if k != "limits"}, client is not None)
        graph = self._graph(ctx)
        cfg = self._config(thread_id, root)
        state, err = None, None
        # durability=sync: each step's checkpoint is persisted before the next step starts. The default (async) can lose
        # the last checkpoint when the process dies (observed in GD-K01), which would repeat a completed node on resume.
        try:
            with run_tracing(client is not None, client, metadata={"thread_id": thread_id, "attempt": attempt}):
                if on_event is None:
                    state = graph.invoke(inp, cfg, durability="sync")
                else:
                    for chunk in graph.stream(inp, cfg, stream_mode="updates", durability="sync"):
                        for node, upd in chunk.items():
                            on_event({"node": node, "status": (upd or {}).get("status") if isinstance(upd, dict) else None})
                    state = graph.get_state(self._config(thread_id)).values
        except (HarnessStop, UncertainCall, Exception) as exc:  # noqa: BLE001
            err = classify(exc)
        finally:
            if client is not None:
                try:
                    client.flush()
                except Exception:  # noqa: BLE001
                    self.d.counters["langsmith_errors"] = self.d.counters.get("langsmith_errors", 0) + 1
                self.d.store.end_call(thread_id, f"trace:{attempt}", "DONE")
        if err is not None:
            st = err["status"]
            if st == "FAILED":
                st = "FAILED" if err["retryable"] else "STOPPED"
            if st in ("STOPPED", "CANCELLED"):   # a stop raised inside a subagent: terminal, like a node-level stop
                state = (graph.get_state(self._config(thread_id)).values or {}) | {"status": st, "error": err,
                                                                                   "outcome": {"decision": st, "reason": err["code"]}}
            self.d.store.release(thread_id, lease, st, None, err)
            result = self._result(thread_id, state or graph.get_state(self._config(thread_id)).values or {}, st, err)
        else:
            st = state.get("status") if state.get("status") in TERMINAL else "FAILED"
            result = self._result(thread_id, state, st, state.get("error"))
            self.d.store.release(thread_id, lease, st, {k: result[k] for k in ("status", "decision", "reason")}, state.get("error"))
        result["attempt"] = attempt
        result["trace"] = {"enabled": client is not None, "why": trace_why, "root_run_id": root}
        result["http_requests"] = dict(self.d.counters)
        return result

    def _current_lease(self, thread_id: str) -> str:
        return self.d.store.get_thread(thread_id)["lease_owner"]

    @staticmethod
    def _result(thread_id: str, s: dict, status: str, error: dict | None) -> dict:
        out = s.get("outcome") or {}
        ev = s.get("evidence") or []
        return {"thread_id": thread_id, "status": status, "decision": out.get("decision"), "reason": out.get("reason"),
                "answer": out.get("answer", "") if status in ("DONE", "ABSTAINED") else "",
                "citations": out.get("citations", []), "unanswered": out.get("unanswered", []),
                "withheld": bool(out.get("withheld")), "violations": out.get("violations", []),
                "qtype": s.get("qtype"), "plan": [{k: t.get(k) for k in ("id", "query", "replan_of")} for t in s.get("plan", [])],
                "subagents": [{k: r.get(k) for k in ("agent_id", "parent_id", "task_id", "status", "role")} | {"candidates": len(r.get("candidates") or [])}
                              for r in s.get("part_results", [])],
                "sources": [{k: e.get(k) for k in ("id", "source", "page", "document_id", "version", "material", "similarity",
                                                     "coverage", "score", "ranks")} for e in ev],
                "materials": [{"material": e.get("material") or "unclassified", "notice": e.get("notice"),
                               "document_id": e.get("document_id")} for e in {(e.get("document_id") or e.get("source")): e for e in ev}.values()],
                "verification": s.get("verification"), "context": s.get("context_meta"), "replans": s.get("replans", 0),
                "answer_attempts": s.get("attempts", 0), "usage": s.get("harness"), "nodes": [e["node"] for e in s.get("events", [])],
                "error": error}


# ---------------- dependency construction ----------------
def _counted_http(counter: dict, name: str, timeout: float, transport=None):
    import httpx

    def hook(req):
        counter[name] = counter.get(name, 0) + 1
    return httpx.Client(timeout=httpx.Timeout(timeout), transport=transport or httpx.HTTPTransport(retries=0),
                        event_hooks={"request": [hook]})


def _cap(name: str):
    raw = (os.getenv(name) or "").strip()
    if not raw:
        raise ValueError(f"{name} is required in LIVE agent mode (cumulative cap)")
    return max(int(raw), 0)


def live_deps(transport=None) -> Deps:
    """LIVE: Supabase store + search (no DB connection string), OpenAI embeddings and chat model, cumulative caps."""
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings
    from agentic.retrieval import SupabaseSearchBackend
    from agentic.store import SupabaseAgentStore
    counters: dict = {}
    caps = {"embedding": _cap("AGENT_CAP_EMBEDDING"), "llm": _cap("AGENT_CAP_LLM")}
    trace_cap = _cap("AGENT_CAP_TRACES") if os.getenv("AGENT_TRACING") == "1" else 0
    strategy = (os.getenv("AGENT_RETRIEVAL") or "hybrid").strip()
    if strategy not in ("hybrid", "baseline"):
        raise ValueError("AGENT_RETRIEVAL must be hybrid or baseline")
    limits = Limits.from_env()
    url, key = os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    emb = OpenAIEmbeddings(model="text-embedding-3-small", request_timeout=15, max_retries=0, check_embedding_ctx_length=False,
                           http_client=_counted_http(counters, "embedding", 15, transport))
    model = ChatOpenAI(model=os.environ["CHAT_MODEL"], timeout=30, max_retries=0, max_tokens=limits.max_output_tokens,
                       http_client=_counted_http(counters, "llm", 30, transport))
    return Deps(store=SupabaseAgentStore(url, key, counter=counters, transport=transport),
                backend=SupabaseSearchBackend(url, key, counter=counters, keyword=os.getenv("AGENT_KEYWORD") or "pg_trgm",
                                              transport=transport),
                base_embeddings=emb, model=model, live=True, scope=os.getenv("AGENT_USAGE_SCOPE") or "gate-d", caps=caps,
                materials=material_scope(), strategy=strategy, multi=os.getenv("AGENT_MULTI", "1") != "0",
                counters=counters, trace_cap=trace_cap)


def mock_deps(path: str | None = None) -> Deps:
    """MOCK: local SQLite store and the bundled synthetic development corpus; no external call of any kind."""
    import json
    import tempfile
    from pathlib import Path
    from agentic.retrieval import LocalHashEmbeddings, LocalSearchBackend
    from agentic.store import SqliteAgentStore
    corpus = json.loads((Path(__file__).parent / "fixtures" / "dev_corpus.json").read_text(encoding="utf-8"))["chunks"]
    emb = LocalHashEmbeddings()
    db = path or os.getenv("AGENT_SQLITE_PATH") or str(Path(tempfile.gettempdir()) / "agentic_mock.sqlite3")
    return Deps(store=SqliteAgentStore(db), backend=LocalSearchBackend(corpus, emb), base_embeddings=emb, model=None,
                live=False, scope="mock", caps={}, materials=None, strategy=os.getenv("AGENT_RETRIEVAL") or "hybrid",
                multi=os.getenv("AGENT_MULTI", "1") != "0")
