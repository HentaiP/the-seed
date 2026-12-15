#!/usr/bin/env python3
"""One MCP session with a seed-mcp command: `initialize`, then the `list_templates` tool. Exit 0 when the server
answered both and listed the templates of the checkout it serves (`persona.md` among them), else 1 with what went wrong.

    python sdk/python/tests/seed_mcp_session.py SEED-MCP [ARGUMENT...]
    python sdk/python/tests/seed_mcp_session.py .venv/bin/seed-mcp --root kernel/runtime/examples/mistweir --checkout .

CI runs it with the Python of a fresh environment on the seed-mcp installed there, from outside the checkout. The
answers are read here as UTF-8 bytes, so the console code page of the system plays no part, and what it prints is ASCII.
`test_install.py` runs it on the checkout's own seed-mcp. Standard library only.
"""

from __future__ import annotations

import json
import subprocess
import sys

REQUESTS = (
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "seed-mcp-session", "version": "1"}}},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_templates", "arguments": {}}},
)


def main(command: list[str]) -> int:
    if not command:
        print("usage: seed_mcp_session.py SEED-MCP [ARGUMENT...]", file=sys.stderr)
        return 2
    done = subprocess.run(command, input="".join(json.dumps(r) + "\n" for r in REQUESTS).encode("ascii"),
                          capture_output=True, timeout=120)
    if done.returncode != 0:
        print(f"seed-mcp exited with {done.returncode}", file=sys.stderr)
        return 1
    answers = {}
    try:
        for line in done.stdout.decode("utf-8").splitlines():
            answer = json.loads(line)
            answers[answer.get("id") if isinstance(answer, dict) else None] = answer
    except ValueError:
        print("seed-mcp wrote something that is not one JSON answer per line", file=sys.stderr)
        return 1
    listed = (answers.get(2) or {}).get("result") or {}
    text = "".join(part.get("text", "") for part in listed.get("content", []) if isinstance(part, dict))
    if "result" not in (answers.get(1) or {}) or listed.get("isError") or "persona.md" not in text:
        print("seed-mcp did not list the templates of the checkout it serves", file=sys.stderr)
        return 1
    print("seed-mcp: initialized, and list_templates named the checkout's templates (persona.md among them)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
