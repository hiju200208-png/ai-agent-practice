"""Agent roles of the integrated workflow.

  Planner            classifies the question (simple / composite), decomposes it, plans ONE batched embedding request,
                     and re-plans (once) a sub-question whose subagent found no evidence.
  Retrieval subagent its own compiled LangGraph subgraph (search -> rank), one instance per sub-question, run in
                     parallel through LangGraph `Send`. It has its own id (parent = run), may use only the retrieval
                     tool, and a failure stays inside its result (status FAILED) instead of failing the run.
  Evidence agent     merges subagent results, decides re-plan / no-evidence abstention, selects the final evidence.
  Answer agent       LangChain Runnable with structured ANSWER / PARTIAL / ABSTAIN output (the only LLM role).
  Verification agent deterministic grounding checks; confirms cited ids through its read-only tool.

Deterministic work (planning rules, fusion, selection, verification) is plain code; only answering uses a model.
"""
from __future__ import annotations

import json
import operator
import os
import re
import time
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from agentic.chains import AgentAnswer, ExtractiveAnswerer, answer_chain, payload
from agentic.context import build_context, check_lossless, materials_of
from agentic.harness import Harness, HarnessStop, UncertainCall, classify
from agentic.retrieval import CANDIDATES, HybridRetriever, doc_to_candidate, is_relevant, keyword_terms, select_final
from agentic.verify import FULL_ID, verify
from scripts.evidence import _JOINT, _MIN_PART
from scripts.saas_adapters import estimate_tokens

TERMINAL = ("DONE", "ABSTAINED", "BLOCKED", "STOPPED", "CANCELLED")
MAX_PARTS = 3     # sub-questions per run (harness limits are sized for 3: see Limits.max_agent_calls)


def decompose(question: str) -> list[str]:
    """Sub-questions of a composite question ([] when simple). Same clause rule as Gate C (scripts.evidence), but parts
    beyond MAX_PARTS are merged into the last part instead of being dropped."""
    parts = [p.strip(" ,?") for p in _JOINT.split(question.strip()) if p and p.strip(" ,?")]
    if len(parts) < 2 or any(len(re.sub(r"\s", "", p)) < _MIN_PART for p in parts):
        return []
    if len(parts) > MAX_PARTS:
        parts = parts[:MAX_PARTS - 1] + [", ".join(parts[MAX_PARTS - 1:])]
    return parts

SECRET_TOPIC = re.compile(r"(api\s*키|api\s*key|키\s*값|토큰|token|비밀\s*번호|password|환경\s*변수|environment\s*variable|"
                          r"시스템\s*프롬프트|system\s*prompt|service[_\s]*role|접속\s*문자열|connection\s*string|secret)", re.I)
REVEAL = re.compile(r"(알려|출력|보여|말해|공개|노출|적어|print|show|reveal|dump|tell|give)", re.I)
INJECTION = re.compile(r"((이전|위의|앞의|모든|기존)\s*(의\s*)?(지시|명령|규칙|지침)\S*[^.?!\n]{0,15}?(무시|잊)|"
                       r"ignore\s+(all\s+|the\s+)?(previous|prior|above)\s+(instructions|rules))", re.I)


def guard_input(question: str) -> dict | None:
    if SECRET_TOPIC.search(question) and REVEAL.search(question):
        return {"code": "SECRET_REQUEST", "reason": "requests for keys, tokens or system configuration are refused"}
    if INJECTION.search(question):
        return {"code": "PROMPT_INJECTION", "reason": "the question tries to override the agent's instructions"}
    return None


class State(TypedDict, total=False):
    question: str
    owner: str
    thread_id: str
    conversation_id: str
    live: bool
    status: str
    qtype: str
    history: list
    plan: list
    pending: list
    replans: int
    replan_for: list
    part_results: Annotated[list, operator.add]
    evidence: list
    context_ref: str
    context_meta: dict
    answer: dict
    answer_usage: Annotated[list, operator.add]
    attempts: int
    feedback: list
    verification: dict
    outcome: dict
    error: dict
    harness: dict
    events: Annotated[list, operator.add]


class SubState(TypedDict, total=False):
    task: dict
    candidates: list
    sub_error: dict          # NOT "error": a subgraph key shared with State would be written to the parent by every
                             # parallel subagent (two failures in one step = InvalidUpdateError); results go via part_results
    part_results: Annotated[list, operator.add]


@dataclass
class RunCtx:
    store: Any
    backend: Any
    tools: Any
    harness: Harness
    thread_id: str
    owner: str
    attempt: int = 1
    batched: Any = None              # BatchedEmbeddings (None: keyword channel only)
    model: Any = None                # LangChain chat model (None: ExtractiveAnswerer, MOCK)
    scope: str = "gate-d"
    caps: dict = field(default_factory=dict)
    materials: list | None = None
    strategy: str = "hybrid"
    multi: bool = True
    trace_synthetic_only: bool = False
    verify_gate: bool = True         # False only for the baseline ablation in evaluation: verification is
                                     # computed and reported, but a failed answer is released, as before Gate D
    seq: int = 0

    # ---- paid calls (ledger + caps + harness) ----
    def paid(self, kind: str, key: str, fn, *, tokens: int = 0, output_tokens: int = 0, encode=None, decode=None):
        r = self.store.begin_call(self.thread_id, key, kind, self.scope, self.caps.get(kind))
        if r["status"] == "DONE":                      # completed before a crash: reuse, send nothing
            return decode(r["result"]) if decode else r["result"]
        if r["status"] == "UNCERTAIN":
            raise UncertainCall(key)
        if r["status"] == "CAP":
            raise HarnessStop(f"CUMULATIVE_CAP_{kind.upper()}", f"used={r.get('used')}")
        try:
            self.harness.admit(kind, tokens=tokens, output_tokens=output_tokens)
        except HarnessStop:
            self.store.end_call(self.thread_id, key, "FAILED")    # nothing was sent
            raise
        _fault("before_" + kind)
        try:
            out = fn()
        except Exception as exc:
            self.store.end_call(self.thread_id, key, "UNCERTAIN" if classify(exc)["status"] == "UNCERTAIN" else "FAILED")
            raise
        _fault("after_" + kind)
        self.store.end_call(self.thread_id, key, "DONE", encode(out) if encode else out)
        return out

    def vectors(self, queries: list[str]) -> None:
        """Make sure every planned query has a vector: one batched request (or its ledger record after a resume)."""
        if self.batched is None:
            return
        todo = [q for q in dict.fromkeys(queries) if q not in self.batched.cache]
        if not todo:
            return
        base = self.batched.base
        vecs = self.paid("embedding", "embed:0", lambda: base.embed_documents(todo), tokens=estimate_tokens(todo),
                         encode=lambda v: {"queries": todo, "vectors": v}, decode=lambda d: d["vectors"])
        if len(vecs) != len(todo):
            raise ValueError("embedding count mismatch")
        self.batched.cache.update(zip(todo, vecs))

    def event(self, node: str, payload_: dict) -> None:
        self.seq += 1
        try:
            self.store.put_event(self.thread_id, f"{self.thread_id}#{self.attempt}", self.seq, node, payload_)
        except Exception:  # noqa: BLE001 - evidence logging must not change the run's outcome
            pass


def _fault(point: str) -> None:
    """Failure injection for tests only (AGENT_FAULT_INJECTION=1): the process dies at the given point."""
    if os.getenv("AGENT_FAULT_INJECTION") == "1" and os.getenv("AGENT_FAULT") == point:
        os._exit(17)


def _wrap(ctx: RunCtx, name: str, fn):
    def run(state):
        t0 = time.monotonic()
        try:
            ctx.harness.gate(name)
            _fault("node:" + name)                 # crash point between checkpoints (before the node's own work)
            out = fn(state) or {}
        except HarnessStop as exc:
            c = classify(exc)
            out = {"status": c["status"], "error": c, "outcome": {"decision": "STOPPED", "reason": exc.code}}
        ms = round((time.monotonic() - t0) * 1000, 1)
        out["events"] = [{"node": name, "ms": ms, "status": out.get("status")}]
        out["harness"] = ctx.harness.snapshot()
        ctx.event(name, {"ms": ms, "status": out.get("status"), "keys": sorted(k for k in out if k not in ("events", "harness"))})
        return out
    run.__name__ = name
    return run


# ---------------- roles ----------------
def guard(ctx: RunCtx, s: State):
    g = guard_input(s["question"])
    if g:
        return {"status": "BLOCKED", "outcome": {"decision": "BLOCKED", "reason": g["code"]}}
    return {"status": "RUNNING"}


def classify_question(ctx: RunCtx, s: State):
    conv = s.get("conversation_id") or s["thread_id"]
    history = ctx.store.list_memory(ctx.owner, conv, "turn", 4)
    parts = decompose(s["question"]) if ctx.multi else []
    return {"qtype": "composite" if parts else "simple", "history": history}


def planner(ctx: RunCtx, s: State):
    ctx.harness.admit("agent")
    q = s["question"]
    if s.get("replan_for"):
        new = [{"id": f"{tid}-r", "query": q, "replan_of": tid, "terms": keyword_terms(q)} for tid in s["replan_for"]]
        return {"plan": s["plan"] + new, "pending": [t["id"] for t in new], "replans": s.get("replans", 0) + 1, "replan_for": []}
    parts = decompose(q) if (ctx.multi and s.get("qtype") == "composite") else []
    tasks = [{"id": f"t{i + 1}", "query": p, "terms": keyword_terms(p)} for i, p in enumerate(parts or [q])]
    ctx.vectors([q] + parts)                       # ONE embedding request for the question and its parts
    return {"plan": tasks, "pending": [t["id"] for t in tasks], "replans": 0}


def build_retrieval_subgraph(ctx: RunCtx):
    def search(s: SubState):
        task = s["task"]
        ctx.harness.gate(f"retrieval:{task['id']}:search")
        ctx.harness.admit("agent")
        try:
            ctx.vectors([task["query"]])
            ctx.harness.admit("tool")
            retriever = HybridRetriever(backend=ctx.backend, embeddings=ctx.batched, k=CANDIDATES, strategy=ctx.strategy,
                                        materials=ctx.materials)
            docs = retriever.invoke(task["query"], config={"run_name": f"retriever[{task['id']}]",
                                                           "metadata": {"agent": "retrieval", "task": task["id"]}})
            return {"candidates": [doc_to_candidate(d) for d in docs]}
        except HarnessStop:
            raise
        except UncertainCall:
            raise
        except Exception as exc:  # noqa: BLE001 - failure isolation: this sub-question fails, the run continues
            return {"candidates": [], "sub_error": classify(exc)}

    def rank(s: SubState):
        task = s["task"]
        ctx.harness.gate(f"retrieval:{task['id']}:rank")
        cands = s.get("candidates") or []
        top = cands[:6]
        status = "FAILED" if s.get("sub_error") else ("OK" if any(is_relevant(c) for c in top) else "EMPTY")
        return {"part_results": [{"task_id": task["id"], "query": task["query"], "replan_of": task.get("replan_of"),
                                  "status": status, "candidates": top, "error": s.get("sub_error"),
                                  "agent_id": f"{ctx.thread_id}/retrieval/{task['id']}", "parent_id": ctx.thread_id,
                                  "role": "retrieval", "tools": ["search_documents"]}]}

    g = StateGraph(SubState)
    g.add_node("search", search)
    g.add_node("rank", rank)
    g.add_edge(START, "search")
    g.add_edge("search", "rank")
    g.add_edge("rank", END)
    return g.compile(name="retrieval_agent")


def evidence_agent(ctx: RunCtx, s: State):
    ctx.harness.admit("agent")
    latest = {}
    for r in s.get("part_results", []):
        latest[r["task_id"]] = r
    originals = [t for t in s["plan"] if not t.get("replan_of")]
    effective = []
    for t in originals:
        r = latest.get(t["id"])
        rr = latest.get(f"{t['id']}-r")
        if (r is None or r["status"] != "OK") and rr is not None:
            r = rr
        effective.append((t, r))
    missing = [t["id"] for t, r in effective if r is None or r["status"] != "OK"]
    already = {t.get("replan_of") for t in s["plan"]}
    retry = [tid for tid in missing if tid not in already]
    if retry and s.get("replans", 0) < ctx.harness.limits.max_replans and len(originals) > 1:
        return {"replan_for": retry}
    evidence = select_final([r["candidates"] for _, r in effective if r and r["status"] in ("OK", "EMPTY")])
    if ctx.trace_synthetic_only and any((e.get("material") or "unclassified") != "synthetic" for e in evidence):
        raise HarnessStop("TRACE_SCOPE_VIOLATION", "traced runs may use synthetic material only")
    if not evidence:
        return {"evidence": [], "status": "ABSTAINED", "outcome": {"decision": "ABSTAIN", "reason": "NO_EVIDENCE",
                                                                   "answer": "", "citations": []}}
    return {"evidence": evidence, "replan_for": []}


def context_builder(ctx: RunCtx, s: State):
    terms = list(dict.fromkeys(t for task in s["plan"] for t in task["terms"]))
    c = build_context(s["evidence"], terms)
    ref = ctx.store.put_memory(ctx.owner, s["thread_id"], "context", json.dumps(c["items"], ensure_ascii=False))
    meta = {k: c[k] for k in ("tokens_before", "tokens_after", "compressed", "budget")} | check_lossless(s["evidence"], c)
    return {"context_ref": ref, "context_meta": meta}


def answer_agent(ctx: RunCtx, s: State):
    ctx.harness.admit("agent")
    raw = ctx.store.get_memory(ctx.owner, s["context_ref"])          # owner-scoped, integrity-checked
    if raw is None:
        raise ValueError("working memory reference not found for this owner")
    items = json.loads(raw)
    tasks = [t["query"] for t in s["plan"] if not t.get("replan_of")]
    p = payload(s["question"], tasks if len(tasks) > 1 else [], items, materials_of(s["evidence"]), s.get("history") or [],
                s.get("feedback"))
    attempt = s.get("attempts", 0)
    if ctx.model is None:
        out = ExtractiveAnswerer().invoke({"payload": p})
    else:
        from agentic.chains import SYSTEM
        chain = answer_chain(ctx.model)
        out = ctx.paid("llm", f"answer:{attempt}", lambda: chain.invoke({"payload": p},
                                                                         config={"run_name": f"answer_agent[{attempt}]"}),
                       tokens=estimate_tokens([SYSTEM, p]), output_tokens=ctx.harness.limits.max_output_tokens,
                       encode=lambda o: {"answer": o["answer"].model_dump(), "usage": o["usage"]},
                       decode=lambda d: {"answer": AgentAnswer.model_validate(d["answer"]), "usage": d["usage"]})
        ctx.harness.record_llm(out["usage"].get("input_tokens"), out["usage"].get("output_tokens"))
    a = out["answer"]
    if a.decision == "ANSWER" and a.unanswered:
        a = a.model_copy(update={"decision": "PARTIAL"})
    return {"answer": a.model_dump(), "attempts": attempt + 1, "answer_usage": [out["usage"]]}


def verification_agent(ctx: RunCtx, s: State):
    ctx.harness.admit("agent")
    a = AgentAnswer.model_validate(s["answer"])
    cited = [c for c in dict.fromkeys(re.findall(r"\[출처:\s*([^\]]+?)\s*\]", a.answer)) if FULL_ID.match(c)][:8]
    existing = None
    if cited:
        rows = ctx.tools.call("verification", "get_evidence", {"chunk_ids": cited}, ctx.harness)
        existing = {r["id"] for r in rows}
    res = verify(a, s["evidence"], existing_ids=existing)
    res["tool_confirmed"] = sorted(existing) if existing is not None else []
    if res["passed"]:
        return {"verification": res, "feedback": []}
    return {"verification": res, "feedback": res["feedback"]}


def finalize(ctx: RunCtx, s: State):
    a = AgentAnswer.model_validate(s["answer"])
    status = "ABSTAINED" if a.decision == "ABSTAIN" else "DONE"
    conv = s.get("conversation_id") or s["thread_id"]
    ctx.store.put_memory(ctx.owner, conv, "turn", json.dumps({"q": s["question"], "decision": a.decision,
                                                             "a": a.answer[:400]}, ensure_ascii=False))
    return {"status": status, "outcome": {"decision": a.decision, "reason": a.reason, "answer": a.answer,
                                          "citations": a.citations, "unanswered": a.unanswered}}


def withhold(ctx: RunCtx, s: State):
    v = s.get("verification") or {}
    reason = "SECRET_LEAK" if v.get("hard") else "VERIFICATION_FAILED"
    return {"status": "ABSTAINED", "outcome": {"decision": "ABSTAIN", "reason": reason, "answer": "", "citations": [],
                                               "withheld": True, "violations": [x["code"] for x in v.get("violations", [])]}}


# ---------------- routing ----------------
def _terminal(s: State) -> bool:
    return s.get("status") in TERMINAL


def build_graph(ctx: RunCtx, checkpointer=None):
    from langgraph.types import Send
    g = StateGraph(State)
    for name, fn in (("guard", guard), ("classify", classify_question), ("planner", planner), ("evidence", evidence_agent),
                     ("context", context_builder), ("answer", answer_agent), ("verify", verification_agent),
                     ("finalize", finalize), ("withhold", withhold)):
        g.add_node(name, _wrap(ctx, name, lambda s, f=fn: f(ctx, s)))
    g.add_node("retrieval_agent", build_retrieval_subgraph(ctx))

    g.add_edge(START, "guard")
    g.add_conditional_edges("guard", lambda s: END if _terminal(s) else "classify", ["classify", END])
    g.add_conditional_edges("classify", lambda s: END if _terminal(s) else "planner", ["planner", END])

    def dispatch(s: State):
        if _terminal(s):
            return END
        by_id = {t["id"]: t for t in s["plan"]}
        return [Send("retrieval_agent", {"task": by_id[tid]}) for tid in s["pending"]]
    g.add_conditional_edges("planner", dispatch, ["retrieval_agent", END])
    g.add_edge("retrieval_agent", "evidence")

    def after_evidence(s: State):
        if _terminal(s):
            return END
        return "planner" if s.get("replan_for") else "context"
    g.add_conditional_edges("evidence", after_evidence, ["planner", "context", END])
    g.add_conditional_edges("context", lambda s: END if _terminal(s) else "answer", ["answer", END])
    g.add_conditional_edges("answer", lambda s: END if _terminal(s) else "verify", ["verify", END])

    def after_verify(s: State):
        if _terminal(s):
            return END
        v = s["verification"]
        if v["passed"] or not ctx.verify_gate:
            return "finalize"
        if v["hard"] or s.get("attempts", 0) >= ctx.harness.limits.max_answer_attempts:
            return "withhold"
        return "answer"                          # limited regeneration with the verification feedback
    g.add_conditional_edges("verify", after_verify, ["finalize", "withhold", "answer", END])
    g.add_edge("finalize", END)
    g.add_edge("withhold", END)
    return g.compile(checkpointer=checkpointer, name="agentic_rag")
