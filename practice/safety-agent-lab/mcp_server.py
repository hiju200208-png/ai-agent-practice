"""Expose only the four classroom search tools over MCP stdio."""
from typing import Annotated

# Windows: importing an extension module for the first time inside a tool call (worker
# thread) while the stdio reader is blocked on the pipe can hang. The OpenAI SDK imports
# numpy lazily to decode embeddings, so load the provider-path modules before serving.
import numpy  # noqa: F401
import openai  # noqa: F401
from mcp.server.fastmcp import FastMCP
from pydantic import Field
from retrieval import search

mcp = FastMCP("SafetyReadOnly")
TopK = Annotated[int, Field(strict=True, ge=1, le=10)]


def query_category(category, query, top_k, trace_id):
    if trace_id is not None and (
        len(trace_id) != 32 or any(c not in "0123456789abcdef" for c in trace_id)
    ):
        raise ValueError("Invalid trace ID")
    return search(category, query, top_k, trace_id=trace_id)


@mcp.tool()
def search_fall(query: str, top_k: TopK = 5, trace_id: str | None = None) -> list[dict]:
    """Search synthetic fall lab records."""
    return query_category("fall", query, top_k, trace_id)


@mcp.tool()
def search_equipment(query: str, top_k: TopK = 5, trace_id: str | None = None) -> list[dict]:
    """Search synthetic equipment lab records."""
    return query_category("equipment", query, top_k, trace_id)


@mcp.tool()
def search_management(query: str, top_k: TopK = 5, trace_id: str | None = None) -> list[dict]:
    """Search synthetic management lab records."""
    return query_category("management", query, top_k, trace_id)


@mcp.tool()
def search_accidents(query: str, top_k: TopK = 5, trace_id: str | None = None) -> list[dict]:
    """Search synthetic accidents lab records."""
    return query_category("accidents", query, top_k, trace_id)


if __name__ == "__main__":
    mcp.run(transport="stdio")
