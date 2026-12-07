"""Gate D agent API (separate from /api/query, which keeps the Gate B/C behaviour).

  GET  /api/agent/policy                    limits and mode (no secrets)
  POST /api/agent/session                   signed per-user session token (needs the PoC token)
  POST /api/agent/runs                      start a run  {question, live?, conversation_id?, trace?}
  POST /api/agent/runs/stream               same, as Server-Sent Events (node progress, then the result)
  GET  /api/agent/runs/{thread_id}          status (owner only)
  POST /api/agent/runs/{thread_id}/resume   resume an interrupted / failed run (never a completed or uncertain one)
  POST /api/agent/runs/{thread_id}/cancel   request cancellation (checked before every node and call)
  /api/mcp                                  MCP Streamable HTTP (read-only tools; MCP_ENABLED=1 + PoC token)

Identity: MOCK runs may use `X-Agent-User` (synthetic development corpus only). LIVE runs need BOTH the PoC token
(`Authorization: Bearer`, LIVE_ENABLED=1, AGENT_LIVE_ENABLED=1) and a signed session (`X-Agent-Session`). Another
owner's thread answers 404 (no probing). The session is a PoC stand-in for real user authentication (D05).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import threading
import time
import uuid

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

router = APIRouter()
USER = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
INVISIBLE = "​‌‍⁠﻿"
_lock = threading.Lock()
_live = {"n": 0}
_mock = {}


class RunBody(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    live: bool = False
    trace: bool = False
    conversation_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("question")
    @classmethod
    def visible(cls, v):
        if not v.strip().strip(INVISIBLE).strip():
            raise ValueError("question must contain visible characters")
        return v


class SessionBody(BaseModel):
    user: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    ttl_s: int = Field(default=3600, ge=60, le=86400)


def _key() -> bytes:
    token = os.getenv("POC_TOKEN", "")
    if not token:
        raise HTTPException(403, "sessions are disabled (no PoC token configured)")
    return hmac.new(token.encode(), b"agent-session-v1", hashlib.sha256).digest()


def _bearer_ok(authorization: str) -> bool:
    token = os.getenv("POC_TOKEN", "")
    return bool(token) and secrets.compare_digest(authorization, "Bearer " + token)


def issue_session(user: str, ttl_s: int) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"u": user, "exp": int(time.time()) + ttl_s}).encode()).decode().rstrip("=")
    sig = hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session(tok: str) -> str:
    try:
        payload, sig = tok.split(".")
        if not secrets.compare_digest(sig, hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if data["exp"] < time.time() or not USER.match(data["u"]):
            raise ValueError
        return data["u"]
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(401, "invalid or expired agent session") from None


def owner_for(live: bool, session: str, user: str) -> str:
    from agentic.store import owner_hash
    if session:
        return owner_hash("user:" + verify_session(session))
    if not live and USER.match(user or ""):
        return owner_hash("mock:" + user)
    raise HTTPException(401, "X-Agent-Session (LIVE) or X-Agent-User (MOCK) required")


def _live_admit(authorization: str) -> None:
    if os.getenv("LIVE_ENABLED") != "1" or os.getenv("AGENT_LIVE_ENABLED") != "1" or not _bearer_ok(authorization):
        raise HTTPException(403, "Agent LIVE disabled or unauthorized")
    raw = (os.getenv("AGENT_LIVE_MAX_REQUESTS") or "").strip()
    with _lock:
        if raw:
            try:
                limit = max(int(raw), 0)
            except ValueError:
                limit = 0
            if _live["n"] >= limit:
                raise HTTPException(429, "agent LIVE request limit for this process reached (AGENT_LIVE_MAX_REQUESTS)")
        _live["n"] += 1


def service(live: bool):
    from agentic.graph import AgentService, live_deps, mock_deps
    try:
        if live:
            return AgentService(live_deps())
        if "svc" not in _mock:
            _mock["svc"] = AgentService(mock_deps())
        return _mock["svc"]
    except (ValueError, KeyError) as exc:
        raise HTTPException(503, f"agent configuration invalid ({type(exc).__name__}); nothing was sent") from None


def _refused(exc):
    return JSONResponse({"status": "REFUSED", "code": exc.code}, status_code=exc.http)


@router.get("/api/agent/policy")
def policy():
    from agentic.harness import PRICE_SOURCE, Limits
    from dataclasses import asdict
    return {"agent_live": os.getenv("AGENT_LIVE_ENABLED") == "1" and os.getenv("LIVE_ENABLED") == "1",
            "limits": asdict(Limits.from_env()), "retrieval": os.getenv("AGENT_RETRIEVAL") or "hybrid",
            "keyword_channel": os.getenv("AGENT_KEYWORD") or "pg_trgm", "material_scope": os.getenv("AGENT_MATERIAL_SCOPE") or "all",
            "tracing": os.getenv("AGENT_TRACING") == "1", "mcp": os.getenv("MCP_ENABLED") == "1", "price_source": PRICE_SOURCE}


@router.post("/api/agent/session")
def session(body: SessionBody, authorization: str = Header(default="")):
    if not _bearer_ok(authorization):
        raise HTTPException(403, "PoC token required to issue sessions")
    return {"session": issue_session(body.user, body.ttl_s), "user": body.user, "ttl_s": body.ttl_s}


@router.post("/api/agent/runs")
def start(body: RunBody, authorization: str = Header(default=""), x_agent_session: str = Header(default=""),
          x_agent_user: str = Header(default="")):
    from agentic.graph import RunRefused
    owner = owner_for(body.live, x_agent_session, x_agent_user)
    if body.live:
        _live_admit(authorization)
    svc = service(body.live)
    try:
        return svc.start(body.question, owner, conversation_id=body.conversation_id, trace=body.trace)
    except RunRefused as exc:
        return _refused(exc)


@router.post("/api/agent/runs/stream")
def stream(body: RunBody, authorization: str = Header(default=""), x_agent_session: str = Header(default=""),
           x_agent_user: str = Header(default="")):
    from agentic.graph import RunRefused
    owner = owner_for(body.live, x_agent_session, x_agent_user)
    if body.live:
        _live_admit(authorization)
    svc = service(body.live)
    tid = str(uuid.uuid4())
    q: queue.Queue = queue.Queue()

    def work():
        try:
            res = svc.start(body.question, owner, conversation_id=body.conversation_id, trace=body.trace, thread_id=tid,
                            on_event=lambda e: q.put(("node", e)))
            q.put(("result", res))
        except RunRefused as exc:
            q.put(("refused", {"code": exc.code}))
        except Exception as exc:  # noqa: BLE001
            q.put(("error", {"error_type": type(exc).__name__}))
        finally:
            q.put(None)
    threading.Thread(target=work, daemon=True).start()

    def events():
        yield f"event: start\ndata: {json.dumps({'thread_id': tid})}\n\n"
        while True:
            item = q.get()
            if item is None:
                return
            kind, data = item
            yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    return StreamingResponse(events(), media_type="text/event-stream; charset=utf-8",
                             headers={"Cache-Control": "no-store", "X-Thread-Id": tid})


@router.get("/api/agent/runs/{thread_id}")
def status(thread_id: str, live: bool = False, x_agent_session: str = Header(default=""), x_agent_user: str = Header(default="")):
    from agentic.graph import RunRefused
    owner = owner_for(live, x_agent_session, x_agent_user)
    try:
        return service(live).status(str(uuid.UUID(thread_id)), owner)
    except (ValueError, RunRefused):
        raise HTTPException(404, "unknown run") from None


@router.post("/api/agent/runs/{thread_id}/resume")
def resume(thread_id: str, live: bool = False, trace: bool = False, authorization: str = Header(default=""),
           x_agent_session: str = Header(default=""), x_agent_user: str = Header(default="")):
    from agentic.graph import RunRefused
    owner = owner_for(live, x_agent_session, x_agent_user)
    if live:
        _live_admit(authorization)
    try:
        tid = str(uuid.UUID(thread_id))
    except ValueError:
        raise HTTPException(404, "unknown run") from None
    try:
        return service(live).resume(tid, owner, trace=trace)
    except RunRefused as exc:
        return _refused(exc)


@router.post("/api/agent/runs/{thread_id}/cancel")
def cancel(thread_id: str, live: bool = False, x_agent_session: str = Header(default=""), x_agent_user: str = Header(default="")):
    owner = owner_for(live, x_agent_session, x_agent_user)
    try:
        r = service(live).cancel(str(uuid.UUID(thread_id)), owner)
    except ValueError:
        raise HTTPException(404, "unknown run") from None
    if r == "NOT_FOUND":
        raise HTTPException(404, "unknown run")
    return {"thread_id": thread_id, "cancel": r}


def mcp_app():
    from agentic.mcp_server import MCPHttpApp, _tools_from_env
    return MCPHttpApp(lambda: _tools_from_env(os.getenv("MCP_LIVE") == "1"))
