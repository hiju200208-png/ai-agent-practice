"""Probe the already running localhost API and the MCP subprocess."""
import argparse
import asyncio
import sys
from pathlib import Path
import requests
from mcp import ClientSession
from mcp.client.stdio import stdio_client

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcp_client import server

PORT=8000

def check(method,path,status,**kw):
    response=requests.request(method,f"http://127.0.0.1:{PORT}"+path,timeout=45,**kw)
    assert response.status_code==status,(path,response.status_code,status)
    print(f"{method} {path}: {status}")
    return response.json()

async def tools():
    async with stdio_client(server()) as (read,write):
        async with ClientSession(read,write) as session:
            await session.initialize()
            names={item.name for item in (await session.list_tools()).tools}
            assert names=={"search_fall","search_equipment","search_management","search_accidents"}
            for name in sorted(names):
                response=await session.call_tool(name,{"query":"Lab code","top_k":1})
                assert not response.isError,name
                print(f"MCP {name}: OK")
            for name,arguments in [("search_fall",{"query":" "}),("unregistered_audit_tool",{"query":"Lab code"})]:
                assert (await session.call_tool(name,arguments)).isError
                print(f"MCP {name}: rejected")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--mcp-only",action="store_true")
    parser.add_argument("--port",type=int,default=8000)
    args=parser.parse_args()
    PORT=args.port
    if not args.mcp_only:
        for p in ("/health","/ready","/documents","/pipeline/runs","/traces","/evaluations","/openapi.json"):
            check("GET",p,200)
        check("POST","/agent/run",422,json={"question":" "})
        result=check("POST","/agent/run",200,json={"question":"What is the fall lab code?"})
        assert result["answer"]=="LAB-FALL-01"
        check("POST","/feedback",200,json={"trace_id":result["trace_id"],"helpful":True,"note":"synthetic"})
        check("POST","/feedback",404,json={"trace_id":"f" * 32,"helpful":False})
        check("DELETE","/documents/absent-document",404)
    asyncio.run(tools())
