"""LOCAL ONLY. Synthetic users, no real authentication or persistent storage."""
import logging
import secrets
from pathlib import Path
from uuid import uuid4
from typing import Literal
from fastapi import FastAPI, Header, HTTPException, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from lesson25_lab import execute, L24

app=FastAPI(title="Lesson 25 local fixture",version="0.2")
log=logging.getLogger("lesson25.trace")
TOKENS={}
SESSIONS={}
class Login(BaseModel):
    model_config=ConfigDict(extra="forbid")
    user:Literal["A","B"]
class Query(BaseModel):
    model_config=ConfigDict(strict=True,extra="forbid")
    question:str=Field(min_length=1,max_length=1000)
    strategy:Literal["single","sequential","parallel"]="single"
    session_id:str
    live:Literal[False]=False
    @field_validator("question")
    @classmethod
    def nonblank(cls,v):
        if not v.strip(): raise ValueError("blank question")
        return v

def principal(authorization:str=Header(default="")):
    if not authorization.startswith("Bearer ") or authorization[7:] not in TOKENS:
        raise HTTPException(401,"fixture session required")
    return TOKENS[authorization[7:]]
def owned(session_id,user):
    if session_id not in SESSIONS or SESSIONS[session_id]["owner"]!=user:
        raise HTTPException(403,"session access denied")
    return SESSIONS[session_id]
@app.get("/",response_class=HTMLResponse)
def ui():
    return Path(__file__).with_name("lesson25_ui.html").read_text(encoding="utf-8")
@app.get("/api/health")
def health():
    return {"status":"ok","mode":"FIXTURE","live_enabled":False}
@app.post("/api/fixture-session")
def login(body:Login):
    # Deliberately unauthenticated synthetic identity selector. Never deploy.
    token=secrets.token_urlsafe(32)
    sid=uuid4().hex
    TOKENS[token]=body.user
    SESSIONS[sid]={"owner":body.user,"turns":0}
    return {"token":token,"session_id":sid}
@app.get("/api/session/{session_id}")
def session(session_id:str,user:str=Depends(principal)):
    return {"session_id":session_id,"turns":owned(session_id,user)["turns"]}
def verified_fixture_sources(sources):
    """Fail closed if a returned citation cannot be matched to the fixture corpus."""
    corpus=L24.L19.corpus()
    fields=("document_id","chunk_id","page","version","source")
    for item in sources:
        if not isinstance(item,dict) or any(item.get(k) is None for k in fields):
            return False
        if not any(all(item[k]==doc.get(k) for k in fields) for doc in corpus):
            return False
    return True

@app.post("/api/query")
def query(body:Query,user:str=Depends(principal)):
    state=owned(body.session_id,user)
    trace_id=uuid4().hex
    try:
        r=execute(body.question,body.strategy)
    except Exception:
        log.warning("trace=%s status=ERROR",trace_id)
        raise HTTPException(503,"fixture execution failed")
    if not verified_fixture_sources(r.get("sources", [])):
        log.warning("trace=%s status=INVALID_CITATION",trace_id)
        raise HTTPException(503,"fixture citation verification failed")
    state["turns"]+=1
    log.warning("trace=%s mode=FIXTURE strategy=%s status=%s calls=%d elapsed_ms=%.3f",
                trace_id,body.strategy,r["status"],r["calls"],r["elapsed_ms"])
    return {**r,"trace_id":trace_id}
