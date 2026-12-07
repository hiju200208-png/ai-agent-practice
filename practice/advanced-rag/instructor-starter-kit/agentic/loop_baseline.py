"""D10 comparison: the same roles driven by a hand-written Python loop instead of LangGraph.

It reuses the role functions of agentic.agents (same prompts, same tools, same ledger and harness) so the comparison
isolates the orchestration layer. What the loop does NOT have, and the LangGraph version does:
  - checkpoints / resume after a crash (state lives only in local variables),
  - parallel subagents (sub-questions run one after another),
  - declarative conditional edges and a step limit enforced by the runtime (recursion_limit),
  - a status query of a running thread (next nodes) and node-level streaming.
Used by tests (GD-L) and the D10 comparison table of the Gate D report.
"""
from __future__ import annotations

import uuid

from agentic import agents as A
from agentic.retrieval import CANDIDATES, HybridRetriever, doc_to_candidate, is_relevant


def run_python_loop(service, question: str, owner: str) -> dict:
    thread_id = f"loop-{uuid.uuid4()}"
    ctx = service._ctx(thread_id, owner, 1, None, False)
    s: dict = {"question": question, "owner": owner, "thread_id": thread_id, "conversation_id": thread_id,
               "attempts": 0, "replans": 0, "part_results": []}
    actions: list[str] = []

    def step(name, fn):
        ctx.harness.gate(name)
        actions.append(name)
        out = fn(ctx, s) or {}
        s.update(out)
        return out

    step("guard", A.guard)
    if s.get("status") in A.TERMINAL:
        return _out(s, actions, ctx)
    step("classify", A.classify_question)
    step("planner", A.planner)
    while True:
        by_id = {t["id"]: t for t in s["plan"]}
        for tid in s["pending"]:                      # sequential: no fan-out runtime
            task = by_id[tid]
            ctx.harness.gate(f"retrieval:{tid}")
            actions.append(f"retrieval:{tid}")
            ctx.harness.admit("agent")
            ctx.vectors([task["query"]])
            ctx.harness.admit("tool")
            docs = HybridRetriever(backend=ctx.backend, embeddings=ctx.batched, k=CANDIDATES, strategy=ctx.strategy,
                                   materials=ctx.materials).invoke(task["query"])
            top = [doc_to_candidate(d) for d in docs][:6]
            s["part_results"].append({"task_id": tid, "query": task["query"], "replan_of": task.get("replan_of"),
                                      "status": "OK" if any(is_relevant(c) for c in top) else "EMPTY", "candidates": top})
        step("evidence", A.evidence_agent)
        if s.get("status") in A.TERMINAL:
            return _out(s, actions, ctx)
        if s.get("replan_for"):
            step("planner", A.planner)
            continue
        break
    step("context", A.context_builder)
    while True:
        step("answer", A.answer_agent)
        step("verify", A.verification_agent)
        v = s["verification"]
        if v["passed"]:
            step("finalize", A.finalize)
            break
        if v["hard"] or s["attempts"] >= ctx.harness.limits.max_answer_attempts:
            step("withhold", A.withhold)
            break
    return _out(s, actions, ctx)


def _out(s: dict, actions: list, ctx) -> dict:
    out = s.get("outcome") or {}
    snap = ctx.harness.snapshot()
    return {"status": s.get("status"), "decision": out.get("decision"), "reason": out.get("reason"), "actions": actions,
            "checkpoints": 0, "llm_calls": snap.get("llm_calls"), "usage": snap}
