#!/usr/bin/env python3
"""The installed `theseed-nexus[sign]`: its `sign` extra brought `cryptography`, and the installed `seed` signs and
verifies with it. Run by the install check with the interpreter of the environment it made, from outside the checkout:

    python -I nexus_signed_roundtrip.py SEED PACK_DIR WORK_DIR

SEED is the installed `seed` command, PACK_DIR a world pack (the example), WORK_DIR a directory the check owns; what this
writes goes in a new directory below it, removed at the end. It checks that the installed theseed-nexus declares
cryptography under the `sign` extra, that cryptography is installed, and that a keygen, a signed export from the avatar's
home, a verify against the printed trust-list entry and the import back home all succeed (exit 0, the snapshot restored).
Exit 0 when all of it holds; 1, with one line saying what did not.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

NAME = "nexus_signed_roundtrip.py"


def fail(message: str) -> int:
    print(f"{NAME}: {message}", file=sys.stderr)
    return 1


def run(seed: str, *argv: str, cwd: Path) -> str:
    done = subprocess.run([seed, "nexus", *argv], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          timeout=300)
    if done.returncode != 0:
        raise RuntimeError(f"seed nexus {argv[0]} exited {done.returncode}: {done.stderr.strip()[-400:]}")
    return done.stdout


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {NAME} SEED PACK_DIR WORK_DIR", file=sys.stderr)
        return 2
    seed, pack, work = argv[0], str(Path(argv[1]).resolve()), Path(argv[2])
    requires = metadata.requires("theseed-nexus") or []
    if not any(r.replace(" ", "").startswith("cryptography") and 'extra=="sign"' in r.replace(" ", "")
               for r in requires):
        return fail(f"theseed-nexus does not declare cryptography under its sign extra: {requires}")
    try:
        version = metadata.version("cryptography")
    except metadata.PackageNotFoundError:
        return fail("cryptography is not installed: the sign extra did not bring it")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        here = Path(tmp)
        try:
            trust = run(seed, "keygen", "--keys", str(here / "keys"), "--deployment", "install-check", "--key-id",
                        "k1", "--world", "mistweir-example", cwd=here)
            (here / "trust.yaml").write_text(trust, encoding="utf-8")
            (here / "character.json").write_text(json.dumps(
                {"avatar_id": "install_check", "display_name": "Install Check",
                 "skills": {"one_handed_sword": 500}}), encoding="utf-8")
            packet = run(seed, "export", str(here / "character.json"), "--pack", pack, "--key",
                         str(here / "keys" / "k1.key"), "--ledger", str(here / "ledger"), "--target-world",
                         "mistweir-example", cwd=here)
            (here / "packet.json").write_text(packet, encoding="utf-8")
            verified = json.loads(run(seed, "verify", str(here / "packet.json"), "--trust", str(here / "trust.yaml"),
                                      "--world", "mistweir-example", cwd=here))
            imported = json.loads(run(seed, "import", str(here / "packet.json"), "--pack", pack, "--trust",
                                      str(here / "trust.yaml"), "--ledger", str(here / "ledger"), "--deployment",
                                      "install-check", cwd=here))
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return fail(str(exc))
        if verified.get("trust") != "signed" or imported["report"].get("returned_home") is not True:
            return fail(f"the round trip did not verify as signed and come home: {verified}, {imported['report']}")
    print(f"{NAME}: theseed-nexus[sign] installed cryptography {version}; keygen, a signed export, verify and the "
          "import home passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
