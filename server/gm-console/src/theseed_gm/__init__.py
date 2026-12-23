"""The GM console: a web page for whoever operates a seed-server, on the server's own host.

    seed-gm-console --config FILE            serve the console (127.0.0.1 only)
    seed-gm-console --config FILE --check    say whether the configuration can be served, and stop

A process of its own, beside the server: it reads `<data>` without a lock and never edits a record; what it does to the
world it hands to the running server as `seed-server play admin` does, through `<data>/play/admin/` (RFC-0004 §2.14).

`theseed_gm.settings` is what it runs with, `theseed_gm.store` how it reads `<data>`, `theseed_gm.views` what the pages
show, `theseed_gm.actions` the commands and their one-time ids, `theseed_gm.audit` the record of who did what,
`theseed_gm.sources` the logs and the read-only records, and `theseed_gm.web` the HTTP server and who it lets in.
"""

__version__ = "0.2.0"


def main(argv: list[str] | None = None) -> int:
    from .web import main as _main
    return _main(argv)


__all__ = ["__version__", "main"]
