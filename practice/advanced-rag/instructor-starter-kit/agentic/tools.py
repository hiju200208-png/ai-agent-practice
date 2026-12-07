"""Read-only tools shared by the agents (in-process) and the MCP server. No tool writes anything.

  search_documents(query, limit)      keyword search (no embedding request, so no paid call)
  get_evidence(chunk_ids)             chunk text (notice removed) + material + document state, by full chunk id
  get_document_status(document_key)   versions and states of a document key

Permissions are per role: a role may call only the tools listed for it (the answer agent has none). Arguments are
validated with pydantic before the backend is touched. Each call is admitted by the harness (tool budget) and traced
as a LangSmith "tool" run when tracing is enabled.
"""
from __future__ import annotations

from langsmith import traceable
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentic.retrieval import document_titles, fuse_and_rerank, keyword_terms
from agentic.verify import FULL_ID
from scripts.evidence import strip_notice

ROLE_TOOLS = {
    "planner": frozenset(),
    "retrieval": frozenset({"search_documents"}),
    "evidence": frozenset(),
    "answer": frozenset(),
    "verification": frozenset({"get_evidence"}),
    "mcp": frozenset({"search_documents", "get_evidence", "get_document_status"}),
}


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=2, max_length=300)
    limit: int = Field(default=4, ge=1, le=8)


class EvidenceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_ids: list[str] = Field(min_length=1, max_length=8)

    @field_validator("chunk_ids")
    @classmethod
    def full_ids(cls, v):
        bad = [x for x in v if not FULL_ID.match(x)]
        if bad:
            raise ValueError("chunk ids must be full ids (<64 hex>:<page>:<index>)")
        return v


class StatusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_key: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9][a-z0-9_-]*$")


class ToolDenied(PermissionError):
    pass


class Tools:
    def __init__(self, backend, materials: list[str] | None = None):
        self.backend, self.materials = backend, materials

    @traceable(run_type="tool", name="search_documents")
    def search_documents(self, query: str, limit: int = 4) -> list[dict]:
        a = SearchArgs(query=query, limit=limit)
        terms = keyword_terms(a.query)
        rows = self.backend.search(None, terms, a.limit, self.materials, keyword=True)
        ranked = fuse_and_rerank(rows, terms, titles=document_titles(self.backend, rows))
        return [{"id": d["id"], "source": d.get("source"), "page": d.get("page"), "material": d.get("material") or "unclassified",
                 "coverage": round(d.get("coverage") or 0, 3), "snippet": d["text"][:300]} for d in ranked[: a.limit]]

    @traceable(run_type="tool", name="get_evidence")
    def get_evidence(self, chunk_ids: list[str]) -> list[dict]:
        a = EvidenceArgs(chunk_ids=chunk_ids)
        rows = self.backend.get_chunks(a.chunk_ids)
        if self.materials is not None:
            rows = [r for r in rows if r.get("material") in self.materials]
        return [{"id": r["id"], "source": r.get("source"), "page": r.get("page"), "document_id": r.get("document_id"),
                 "version": r.get("version"), "material": r.get("material") or "unclassified", "notice": r.get("notice"),
                 "content": strip_notice(r.get("content") or "", r.get("notice"))} for r in rows]

    @traceable(run_type="tool", name="get_document_status")
    def get_document_status(self, document_key: str) -> list[dict]:
        a = StatusArgs(document_key=document_key)
        return self.backend.documents(a.document_key)

    def call(self, role: str, name: str, args: dict, harness=None, kind: str = "tool"):
        if name not in ROLE_TOOLS.get(role, frozenset()):
            raise ToolDenied(f"role {role} may not call {name}")
        if harness is not None:
            harness.admit(kind)
        return getattr(self, name)(**args)
