"""The Seed server: MCP over HTTP (Streamable HTTP, JSON responses) for one trusted pack root.

    seed-server --root PACKS --data DATA [--checkout CHECKOUT] [--host 127.0.0.1] [--port 8765] [--config FILE]
    seed-server play admin --data DATA COMMAND ...      operate the play API (`theseed_server.play_admin`)

`theseed_server.app` is the server (routes, authentication, limits); `theseed_server.settings` what it runs with;
`theseed_server.token` the bearer token. The tools and the JSON-RPC are `theseed.mcp`'s; nothing in the SDK imports this
package.
"""

__version__ = "0.2.0"


def main(argv: list[str] | None = None) -> int:
    from .app import main as _main
    return _main(argv)


__all__ = ["__version__", "main"]
