"""The Seed command line: `seed` (validate, audit, play, preview, probe, nexus) and `seed-mcp`.

The `the-seed` distribution installs both and depends on every SDK package at the same version; `python -m theseed.cli`
is `seed` too. The runtime's own command (`kernel/runtime/seed_runtime.py`) is `theseed.cli.runtime`;
`theseed.cli.signals` is how a command ends when it is asked to.
"""


def main(argv: list[str] | None = None) -> int:
    from .commands import main as _main
    return _main(argv)


def mcp_main(argv: list[str] | None = None) -> int:
    from .commands import mcp_main as _mcp_main
    return _mcp_main(argv)


__all__ = ["main", "mcp_main"]
