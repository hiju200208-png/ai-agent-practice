"""Gate D test helpers: the real LangChain/OpenAI SDK objects with an httpx.MockTransport (no network, no cost).

`Upstream` answers OpenAI embeddings and chat-completions requests. Chat answers are scripted (a list of AgentAnswer
dicts, or a callable(request_json) -> dict); every request is appended to an optional JSON-lines file so a test can count
requests across processes (crash / resume tests run the first half in a subprocess).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from agentic.graph import AgentService, Deps
from agentic.harness import Limits
from agentic.retrieval import LocalHashEmbeddings, LocalSearchBackend
from agentic.store import SqliteAgentStore

CORPUS = json.loads((Path(__file__).resolve().parents[1] / "agentic" / "fixtures" / "dev_corpus.json").read_text(encoding="utf-8"))["chunks"]


def chunk_id(doc_key: str, page: int) -> str:
    return next(c["id"] for c in CORPUS if c["document_key"] == doc_key and c["page"] == page)


class Upstream:
    def __init__(self, answers=None, *, log_path: str | None = None, emb_status: int = 200, chat_status: int = 200):
        self.answers = answers if callable(answers) else list(answers or [])
        self.log_path, self.emb_status, self.chat_status = log_path, emb_status, chat_status
        self.emb_req, self.chat_req, self.other = [], [], []
        self.local = LocalHashEmbeddings(1536)

    def _log(self, kind):
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"kind": kind, "pid": os.getpid()}) + "\n")

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/embeddings"):
            self.emb_req.append(request)
            self._log("embedding")
            if self.emb_status != 200:
                return httpx.Response(self.emb_status, json={"error": {"message": "upstream error"}})
            texts = json.loads(request.content)["input"]
            vecs = self.local.embed_documents(texts)
            return httpx.Response(200, json={"object": "list", "model": "text-embedding-3-small",
                                             "usage": {"prompt_tokens": 5, "total_tokens": 5},
                                             "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)]})
        if path.endswith("/chat/completions"):
            self.chat_req.append(request)
            self._log("llm")
            if self.chat_status != 200:
                return httpx.Response(self.chat_status, json={"error": {"message": "upstream error"}})
            body = json.loads(request.content)
            if callable(self.answers):
                ans = self.answers(body)
            else:
                ans = self.answers.pop(0) if self.answers else {"decision": "ABSTAIN", "reason": "none", "answer": "",
                                                                "citations": [], "unanswered": []}
            return httpx.Response(200, json={"id": "c1", "object": "chat.completion", "created": 0, "model": "test-chat-model",
                                             "choices": [{"index": 0, "finish_reason": "stop",
                                                          "message": {"role": "assistant", "content": json.dumps(ans, ensure_ascii=False)}}],
                                             "usage": {"prompt_tokens": 900, "completion_tokens": 80, "total_tokens": 980}})
        self.other.append(request)
        return httpx.Response(599)


def counted(up: Upstream, counter: dict, name: str):
    def hook(req):
        counter[name] = counter.get(name, 0) + 1
    return httpx.Client(transport=httpx.MockTransport(up.handler), event_hooks={"request": [hook]})


def service(db_path: str, up: Upstream, *, limits: Limits | None = None, caps: dict | None = None, backend=None,
            materials=None, multi: bool = True, strategy: str = "hybrid", lease_s: float | None = None, trace_client=None,
            trace_cap: int | None = None, cancel_poll_s: float = 0.5, verify_gate: bool = True) -> AgentService:
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings
    counters: dict = {}
    emb = OpenAIEmbeddings(model="text-embedding-3-small", api_key="placeholder-openai-key", max_retries=0,
                           check_embedding_ctx_length=False, http_client=counted(up, counters, "embedding"))
    model = ChatOpenAI(model="test-chat-model", api_key="placeholder-openai-key", max_retries=0, max_tokens=700,
                       http_client=counted(up, counters, "llm"))
    deps = Deps(store=SqliteAgentStore(db_path), backend=backend or LocalSearchBackend(CORPUS, LocalHashEmbeddings(1536)),
                base_embeddings=emb, model=model, live=True, scope="test", caps=caps or {}, materials=materials,
                strategy=strategy, multi=multi, counters=counters, trace_cap=trace_cap,
                trace_client_factory=(lambda: trace_client) if trace_client is not None else None,
                verify_gate=verify_gate)
    return AgentService(deps, limits=limits, lease_s=lease_s, cancel_poll_s=cancel_poll_s)


def good_answer(doc_key: str, page: int, text: str) -> dict:
    cid = chunk_id(doc_key, page)
    return {"decision": "ANSWER", "reason": "supported", "answer": f"{text} 합성 교육 자료의 내용입니다. [출처: {cid}]",
            "citations": [cid], "unanswered": []}


def run_start_subprocess(db_path: str, log_path: str, question: str, thread_id: str, answers_json: str, lease_s: float):
    """Entry point for crash tests (python -c): runs a start that is expected to die at AGENT_FAULT."""
    up = Upstream(json.loads(answers_json), log_path=log_path)
    svc = service(db_path, up, lease_s=lease_s)
    svc.start(question, "a" * 32, thread_id=thread_id)
