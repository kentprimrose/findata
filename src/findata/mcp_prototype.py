"""A synthetic-only MCP stdio prototype; no network or portfolio access."""

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer("findata-synthetic", version="0.1.0")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def get_data_health() -> dict[str, str]:
    """Return prototype status without reading data or accessing services."""
    return {
        "status": "synthetic",
        "coverage": "none",
        "message": "Prototype only; no market or portfolio data is connected.",
    }


def main() -> None:
    """Serve the synthetic prototype over stdio only."""
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
