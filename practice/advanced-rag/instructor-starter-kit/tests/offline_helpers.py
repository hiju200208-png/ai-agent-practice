"""Offline test helpers: mock HTTP and block non-loopback socket connections."""
import base64
import json
import socket
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import api.index as poc

TOKEN = "placeholder-poc-token-for-tests"
CHUNK_PREFIX = "f" * 64


def _placeholder_token(*parts):
    return ".".join(base64.urlsafe_b64encode(p.encode()).decode().rstrip("=") for p in parts)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    real_connect = socket.socket.connect

    def loopback_only(sock, address, *a, **k):
        # asyncio on Windows connects a local socket pair for its event loop; anything else is a real network call.
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"real network access attempted: {host}")
        return real_connect(sock, address, *a, **k)

    def refuse(*a, **k):
        raise AssertionError("real network access attempted")
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-openai-key")
    monkeypatch.setenv("SUPABASE_URL", "https://db.test")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", _placeholder_token('{"alg":"none"}', '{"role":"test"}', "unsigned"))
    monkeypatch.setenv("CHAT_MODEL", "test-chat-model")
    monkeypatch.setenv("LIVE_ENABLED", "1")
    monkeypatch.setenv("POC_TOKEN", TOKEN)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    for k in ("CHAT_MAX_TOKENS", "LIVE_MAX_REQUESTS", "OPENAI_BASE_URL", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(poc, "_live_admitted", 0)


class Upstream:
    def __init__(self, emb=200, chat=200, finish="stop"):
        self.emb, self.chat, self.finish = emb, chat, finish
        self.emb_req, self.chat_req, self.rpc_req, self.other = [], [], [], []

    def handler(self, request):
        path = request.url.path
        if request.url.host == "api.openai.com" and path.endswith("/embeddings"):
            self.emb_req.append(request)
            if self.emb != 200:
                return httpx.Response(self.emb, json={"error": {"message": "upstream error"}})
            n = len(json.loads(request.content)["input"])
            return httpx.Response(200, json={"object": "list", "model": "text-embedding-3-small", "usage": {"prompt_tokens": 5, "total_tokens": 5},
                                             "data": [{"object": "embedding", "index": i, "embedding": [0.01] * 1536} for i in range(n)]})
        if request.url.host == "api.openai.com" and path.endswith("/chat/completions"):
            self.chat_req.append(request)
            if self.chat != 200:
                return httpx.Response(self.chat, json={"error": {"message": "upstream error"}})
            return httpx.Response(200, json={"id": "c1", "object": "chat.completion", "created": 0, "model": "test-chat-model",
                                             "choices": [{"index": 0, "finish_reason": self.finish,
                                                          "message": {"role": "assistant", "content": "답변 [" + CHUNK_PREFIX + ":3:0]"}}],
                                             "usage": {"prompt_tokens": 1234, "completion_tokens": 56, "total_tokens": 1290,
                                                       "completion_tokens_details": {"reasoning_tokens": 40}}})
        if request.url.host == "db.test" and path.endswith("/rpc/poc_match_chunks"):
            self.rpc_req.append(request)
            return httpx.Response(200, json=[{"id": f"{CHUNK_PREFIX}:{p}:0", "source": "doc.pdf", "page": p, "content": "근거", "similarity": s}
                                             for p, s in ((3, 0.5), (1, 0.4), (2, 0.3))])
        self.other.append(request)
        return httpx.Response(599)


@pytest.fixture
def upstream(monkeypatch):
    import langchain_openai
    import supabase
    up = Upstream()
    created = {"db_options": []}
    real_chat, real_emb, real_create = langchain_openai.ChatOpenAI, langchain_openai.OpenAIEmbeddings, supabase.create_client
    # Only the transport is replaced: the API's own counted httpx clients (event hooks, timeouts) stay in use.
    monkeypatch.setattr(poc, "_transport", lambda: httpx.MockTransport(up.handler))

    def chat(**kw):
        created["chat"] = kw
        return real_chat(**kw)

    def emb(**kw):
        created["emb"] = kw
        return real_emb(**kw)

    def create(url, key, options=None):
        created["db_options"].append(options)
        return real_create(url, key, options=options)
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", chat)
    monkeypatch.setattr(langchain_openai, "OpenAIEmbeddings", emb)
    monkeypatch.setattr(supabase, "create_client", create)
    up.created = created
    return up
