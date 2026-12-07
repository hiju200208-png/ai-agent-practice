"""Service verification against a fresh, seeded localhost lab."""
import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mcp import ClientSession
from mcp.client.stdio import stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import CATEGORIES  # noqa: E402
from mcp_client import server  # noqa: E402


async def check_mcp():
    async with asyncio.timeout(45):
        async with stdio_client(server()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = {tool.name for tool in (await session.list_tools()).tools}
                assert tools == {f"search_{category}" for category in CATEGORIES}
                print(f"MCP list_tools: {len(tools)} PASS")
                for category in CATEGORIES:
                    result = await session.call_tool(
                        f"search_{category}", {"query": f"What is the {category} lab code?", "top_k": 5}
                    )
                    assert not result.isError, category
                    rows = result.structuredContent["result"]
                    assert rows and all(row["category"] == category for row in rows), category
                    assert any(row["document_id"] == f"LAB-{category.upper()}" for row in rows), category
                    print(f"MCP call_tool: {category} PASS")
                for name, args in (
                    ("search_fall", {"query": ""}),
                    ("search_fall", {"query": "fall", "top_k": 0}),
                    ("search_fall", {"query": "fall", "top_k": True}),
                    ("missing_tool", {"query": "fall"}),
                ):
                    result = await session.call_tool(name, args)
                    assert result.isError, name
                    print(f"MCP rejected: {name} PASS")
    print("MCP stdio context closed")


def check_http(base):
    def request(method, path, expected, body=None, description=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = Request(base + path, data=data, method=method, headers=headers)
        try:
            response = urlopen(req, timeout=40)
        except HTTPError as error:
            response = error
        with response:
            status = response.status
            payload = json.load(response)
        assert status == expected, (path, status, expected)
        print(f"HTTP {method} {path} {status} PASS {description or ''}".rstrip())
        return payload

    request("GET", "/health", 200)
    request("GET", "/ready", 200)
    docs = request("GET", "/documents", 200)
    ids = {doc["id"]: doc["active_version"] for doc in docs}
    assert all(ids.get(f"LAB-{category.upper()}") for category in CATEGORIES)
    request("GET", "/pipeline/runs", 200)
    request("GET", "/evaluations", 200)
    request("GET", "/usage", 200)
    for profile in ("baseline", "improved"):
        row = request("POST", "/agent/run", 200, {
            "question": "What are the fall and management lab codes?", "profile": profile
        }, profile)
        assert row["abstained"] is (profile == "baseline")
        if profile == "improved":
            assert row["answer"] == "LAB-FALL-01, LAB-MANAGEMENT-01"
            assert len(row["citations"]) == 2 and row["mode"] == "OFFLINE"
            assert row["tokens"] == 0
            trace_id = row["trace_id"]
    request("POST", "/agent/run", 422, {"question": "  "})
    request("POST", "/documents/activate", 404, {"doc": "LAB-FALL", "version": 2147483647})
    request("POST", "/documents/activate", 409, {"doc": "LAB-FALL", "version": ids["LAB-EQUIPMENT"]})
    request("GET", "/documents/LAB-FALL/versions", 200)
    request("DELETE", "/documents/LAB-DOES-NOT-EXIST", 404)
    request("POST", "/feedback", 200, {"trace_id": trace_id, "helpful": True})
    request("POST", "/feedback", 404, {"trace_id": "f" * 32, "helpful": True})
    request("GET", "/traces", 200)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true", help="also exercise localhost:8000")
    parser.add_argument("--http-only", action="store_true", help="only exercise localhost:8000")
    args = parser.parse_args()
    if not args.http_only:
        asyncio.run(check_mcp())
    if args.http or args.http_only:
        check_http("http://127.0.0.1:8000")


if __name__ == "__main__":
    main()
