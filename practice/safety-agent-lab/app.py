"""Local-only HTTP API for the safety-agent classroom lab."""
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
import psycopg

from agent import run
from common import BudgetExceeded, Conflict, Missing, ModeBlocked, db, processing_version, require_mode, usage
from pipeline import activate_version, deactivate, ingest

class UTF8JSONResponse(JSONResponse):
    """Declare UTF-8 explicitly: Windows PowerShell 5.1 Invoke-RestMethod otherwise decodes
    Korean text in JSON responses as ISO-8859-1 (for example "건" shown as "ê±´")."""
    media_type = "application/json; charset=utf-8"


app = FastAPI(
    default_response_class=UTF8JSONResponse,
    title="Safety Agent Lab",
    description=("Local classroom lab. OFFLINE output is deterministic. REAL_DATA/LIVE run only after "
                 "separate data and model approvals. No output can be used as safety guidance."),
)
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
TraceId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Category = Literal["fall", "equipment", "management", "accidents"]


class Question(BaseModel):
    question: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=3000)]
    profile: Literal["baseline", "improved"] = "improved"
    # Optional explicit routing for non-lab-code questions (tables, charts, OCR ...).
    # OFFLINE answers them with the deterministic key-value reader; omitted = original behaviour.
    categories: list[Category] | None = Field(default=None, max_length=4)

    model_config = {"json_schema_extra": {"examples": [
        {"question": "What are the fall and management lab codes?", "profile": "improved"}
    ]}}


class Document(BaseModel):
    doc: Identifier
    category: Category
    title: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=1000)
    path: str = Field(min_length=1, max_length=1000)
    sha: Annotated[str, StringConstraints(pattern=r"^[A-Fa-f0-9]{64}$")]


class Activation(BaseModel):
    doc: Identifier
    version: int = Field(strict=True, gt=0)


class Feedback(BaseModel):
    trace_id: TraceId
    helpful: bool = Field(strict=True)
    note: str = Field(default="", max_length=1000)


ERRORS = {
    403: {"description": "Mode blocked pending data and model approval"},
    404: {"description": "Requested document, version, or trace was not found"},
    409: {"description": "Resource or version state conflicts with this operation"},
    422: {"description": "Invalid input"},
    429: {"description": "Team request budget exhausted"},
    503: {"description": "Local database or service is unavailable"},
}


def domain_error(code, detail):
    async def handler(_request: Request, _error: Exception):
        return UTF8JSONResponse(status_code=code, content={"detail": detail})
    return handler


for error_type, code, detail in (
    (Missing, 404, "Resource not found."),
    (Conflict, 409, "Resource state conflicts with this operation."),
    (ValueError, 422, "Invalid input."),
    (ModeBlocked, 403, "External data and model modes are blocked pending approval."),
    (BudgetExceeded, 429, "Team request budget exhausted."),
    (psycopg.Error, 503, "Local database is unavailable."),
):
    app.add_exception_handler(error_type, domain_error(code, detail))


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, error: RequestValidationError):
    # Same body as FastAPI's default 422, but with charset=utf-8 like every other response.
    return UTF8JSONResponse(status_code=422, content={"detail": jsonable_encoder(error.errors())})


@app.exception_handler(Exception)
async def unexpected_error(_request: Request, _error: Exception):
    return UTF8JSONResponse(status_code=500, content={"detail": "Internal lab error."})


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready", responses={403: ERRORS[403], 503: ERRORS[503]})
def ready():
    mode = require_mode()
    version = processing_version()
    try:
        with db() as connection:
            searchable = connection.execute(
                "SELECT count(*) AS n FROM documents d JOIN versions v ON v.id=d.active_version"
                " WHERE v.processing_version=%s AND v.status='READY'", (version,)).fetchone()["n"]
    except Exception:
        raise HTTPException(503, "Local database is unavailable.") from None
    result = {"status": "db_ready", "mode": mode, "processing_version": version, "searchable_documents": searchable}
    if not searchable:
        # An empty DB or a server started with a different LAB_CHUNKING/model answers every
        # question with an abstention; say so instead of looking healthy.
        result["warning"] = "No active documents match this server's processing_version; check the folder, LAB_CHUNKING and seeding."
    return result


@app.post("/agent/run", responses={code: ERRORS[code] for code in (403, 422, 429, 503)})
async def agent(q: Question):
    result = await run(q.question, q.profile, q.categories)
    if result["status"] == "failed":
        return UTF8JSONResponse(
            status_code=503,
            content={"status": "failed", "detail": "Agent run failed.",
                     "error": result.get("error", "search_failed"),
                     "trace_id": result["trace_id"], "mode": result["mode"]},
        )
    return result


@app.get("/documents")
def documents():
    with db() as connection:
        return connection.execute(
            "SELECT id,category,title,source_url,active_version FROM documents ORDER BY id"
        ).fetchall()


@app.get("/documents/{doc}/versions")
def versions(doc: Identifier):
    with db() as connection:
        if not connection.execute("SELECT 1 FROM documents WHERE id=%s", (doc,)).fetchone():
            raise Missing()
        return connection.execute(
            """SELECT v.id,v.sha256,v.processing_version,v.created_at,v.status,v.pages_total,v.pages_done,
                      v.detail,(SELECT count(*) FROM chunks c WHERE c.version_id=v.id) AS chunks,
                      (SELECT jsonb_object_agg(content_type,n) FROM (SELECT content_type,count(*) AS n FROM chunks c
                        WHERE c.version_id=v.id GROUP BY content_type) t) AS content_types
               FROM versions v WHERE v.document_id=%s ORDER BY v.id""",
            (doc,),
        ).fetchall()


@app.get("/pipeline/runs")
def pipeline_runs():
    with db() as connection:
        return connection.execute(
            "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT 50"
        ).fetchall()


@app.post("/documents/ingest", responses={code: ERRORS[code] for code in (403, 409, 422, 429)})
def add(d: Document):
    return ingest(d.doc, d.category, d.title, d.url, d.path, d.sha, activate=False)


@app.post("/documents/activate", responses={code: ERRORS[code] for code in (404, 409, 422)})
def activate(d: Activation):
    return {"status": activate_version(d.doc, d.version)}


@app.delete("/documents/{doc}", responses={404: ERRORS[404]})
def remove(doc: Identifier):
    return {"status": deactivate(doc)}


@app.get("/traces")
def traces():
    with db() as connection:
        return connection.execute(
            "SELECT trace_id,question,result FROM agent_runs ORDER BY created_at DESC LIMIT 50"
        ).fetchall()


@app.get("/evaluations")
def evaluations():
    with db() as connection:
        return connection.execute(
            "SELECT * FROM evaluation_runs ORDER BY id DESC LIMIT 50"
        ).fetchall()


@app.get("/usage")
def usage_totals():
    mode = require_mode()
    with db() as connection:
        budget = connection.execute("SELECT kind,max_amount,used_amount FROM live_budget ORDER BY kind").fetchall()
    billing = "not billed" if mode == "OFFLINE" else "provider usage recorded; confirm cost on the provider usage dashboard"
    return {"mode": mode, "billing": billing, "usage": usage(), "live_budget": budget}


@app.post("/feedback", responses={404: ERRORS[404]})
def feedback(f: Feedback):
    with db() as connection:
        result = connection.execute(
            """INSERT INTO feedback(trace_id,helpful,note)
               SELECT trace_id,%s,%s FROM agent_runs WHERE trace_id=%s
               RETURNING id""",
            (f.helpful, f.note, f.trace_id),
        ).fetchone()
        if result is None:
            raise Missing()
    return {"status": "saved"}
