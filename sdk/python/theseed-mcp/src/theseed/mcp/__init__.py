"""The Seed SDK MCP server: world-pack tools for coding agents, offline.

`theseed.mcp.tools` holds the tools (`SeedTools`: specs, templates, zone validation, audit, nexus conversion,
scaffolding) and no transport; `theseed.mcp.stdio` serves them as newline-delimited JSON-RPC 2.0 on stdin/stdout
(`SeedServer`, `main`); `theseed.mcp.termination` is how a termination signal waits for a scratch directory.
"""

from .stdio import SeedServer, main
from .tools import SeedTools, StartupError, ToolError

__all__ = ["SeedServer", "SeedTools", "StartupError", "ToolError", "main"]
