"""Optional local MCP stdio fixture. Fixed role, no external resources."""
from mcp.server.fastmcp import FastMCP
from lesson24_lab import dispatch

mcp=FastMCP("Lesson24FallReadOnly")

@mcp.tool()
def search_fall(query: str) -> dict:
    """Read synthetic fall equipment counts only."""
    return dispatch("fall","search_fall",{"query":query})

if __name__=="__main__":
    mcp.run(transport="stdio")
