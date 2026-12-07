"""Read-only MCP subprocess client for the localhost teaching lab."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from common import CATEGORIES, is_live_provider, require_mode

SERVER = Path(__file__).with_name("mcp_server.py").resolve()
PASSTHROUGH = (
    "READ_DATABASE_URL", "LAB_MODE", "LAB_PROCESSING_PROFILE", "LAB_CHUNK_SIZE",
    "LAB_CHUNK_OVERLAP", "LAB_EMBEDDING_MODEL", "LAB_MIN_SCORE", "LAB_DATA_DIR",
    "LAB_MAX_QUERY_CALLS", "LAB_DATA", "LAB_DATA_APPROVAL_FILE", "LAB_CHUNKING", "LAB_OCR", "LAB_OCR_PAD", "LAB_OCR_UNCLIP",
)
# Provider settings reach the MCP subprocess only in approved provider modes.
PROVIDER_PASSTHROUGH = (
    "ENABLE_PAID_CALLS", "LIVE_APPROVAL_ID", "OPENAI_API_KEY", "OPENAI_EMBEDDING_MODEL",
    "OPENAI_MODEL", "LIVE_TIMEOUT_SECONDS",
)


class ToolFailure(RuntimeError):
    """Safe failure category, never containing raw MCP errors."""


def server():
    require_mode()
    names = PASSTHROUGH + (PROVIDER_PASSTHROUGH if is_live_provider() else ())
    env = {key: os.environ[key] for key in names if key in os.environ}
    env["PYTHONUTF8"] = "1"
    return StdioServerParameters(
        command=sys.executable, args=[str(SERVER)], cwd=str(SERVER.parent), env=env
    )


async def search_tools(categories, query, trace_id=None):
    if any(category not in CATEGORIES for category in categories):
        raise ValueError("Unknown search category")
    hits = []
    async with asyncio.timeout(30):
        async with stdio_client(server()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                for category in categories:
                    name = f"search_{category}"
                    if name not in names:
                        raise ToolFailure("Missing registered tool")
                    args = {"query": query, "top_k": 5}
                    if trace_id is not None:
                        args["trace_id"] = trace_id
                    result = await session.call_tool(name, args)
                    if result.isError:
                        raise ToolFailure("MCP query rejected")
                    payload = result.structuredContent
                    if isinstance(payload, dict):
                        payload = payload.get("result")
                    if not isinstance(payload, list) or any(
                        not isinstance(hit, dict) or hit.get("category") != category
                        for hit in payload
                    ):
                        raise ToolFailure("Invalid MCP search result")
                    hits.extend(payload)
    return hits


async def call(name, query):
    if name not in {f"search_{category}" for category in CATEGORIES}:
        raise ValueError("Unknown search tool")
    rows = await search_tools([name.removeprefix("search_")], query)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("name", choices=[f"search_{category}" for category in CATEGORIES])
    parser.add_argument("query")
    args = parser.parse_args()
    try:
        asyncio.run(call(args.name, args.query))
    except (OSError, RuntimeError, ValueError, ExceptionGroup):
        print("MCP search failed. Check local database and lab settings.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
