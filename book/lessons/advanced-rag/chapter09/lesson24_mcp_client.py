"""Optional actual MCP stdio list/call check; approved local mcp package required."""
import asyncio
import json
import sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    server=Path(__file__).resolve().with_name("lesson24_mcp_server.py")
    params=StdioServerParameters(command=sys.executable,args=[str(server)])
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write) as session:
            await session.initialize()
            tools=await session.list_tools()
            names=[t.name for t in tools.tools]
            if names!=["search_fall"]:
                raise RuntimeError("unexpected tool exposure")
            result=await session.call_tool("search_fall",arguments={"query":"안전대 실제 수량"})
            if result.isError:
                raise RuntimeError("MCP tool returned error")
            print(json.dumps({"tools":names,"result":result.model_dump(mode="json")},ensure_ascii=False,indent=2))
if __name__=="__main__":
    asyncio.run(main())
