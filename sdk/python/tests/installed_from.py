#!/usr/bin/env python3
"""Whether every SDK distribution of this environment was installed from what the install check made, said by the
origin pip recorded for it (its direct_url.json): the very wheel the check built, given to pip as a file, or the very
package directory of the check's copy, installed editable. A distribution pip took by name (from a package index or a
directory of wheels to look in) has no recorded origin, so it never passes.

    python installed_from.py WHEEL_OR_DIRECTORY...

Each argument is a wheel file or a package directory. For a wheel, the distribution its file name names must be
installed from that file: the recorded URL is the file's, the recorded hash (when pip recorded one) is the file's, and
the version is the one in its name. For a directory, the distribution its pyproject.toml names must be installed
editable from that directory. Any other SDK distribution (`the-seed`, `theseed-*`) installed fails it too. Exit 0 when
everything holds; 1, with one line for each distribution that does not; 2 for an argument that is neither.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tomllib
import urllib.parse
import urllib.request
from importlib import metadata
from pathlib import Path

NAME = "installed_from.py"


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def is_sdk(name: str) -> bool:
    return name == "the-seed" or name.startswith("theseed-")


def recorded_path(url) -> str | None:
    """The local path a recorded `file:` URL names, None for any other URL."""
    if not isinstance(url, str):
        return None
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "file" or parts.netloc not in ("", "localhost") or parts.query or parts.fragment:
        return None
    return urllib.request.url2pathname(parts.path)


def same_file(recorded: str | None, made: Path) -> bool:
    try:
        return recorded is not None and os.path.samefile(recorded, made)
    except OSError:
        return False


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def expected(argument: str) -> tuple[str, str, Path, str | None]:
    """(the canonical name, "wheel" or "editable", the path, the version a wheel's name gives) of one argument."""
    path = Path(argument)
    if path.is_file() and path.name.endswith(".whl"):
        parts = path.name[:-len(".whl")].split("-")
        if len(parts) < 5:
            raise SystemExit(f"{NAME}: {argument}: not a wheel's file name")
        return canonical(parts[0]), "wheel", path, parts[1]
    if path.is_dir() and (path / "pyproject.toml").is_file():
        with open(path / "pyproject.toml", "rb") as f:
            return canonical(tomllib.load(f)["project"]["name"]), "editable", path, None
    raise SystemExit(f"{NAME}: {argument}: neither a wheel file nor a package directory")


def problem(dist, kind: str, path: Path, version: str | None) -> str | None:
    """What is wrong with `dist` as the one installed from `path`, None when nothing is."""
    if dist is None:
        return "not installed"
    try:
        origin = json.loads(dist.read_text("direct_url.json") or "null")
    except ValueError:
        origin = "unreadable"
    if not isinstance(origin, dict):
        return "installed by name (pip recorded no origin), not from what the check made"
    recorded = recorded_path(origin.get("url"))
    if kind == "wheel":
        archive = origin.get("archive_info")
        if not isinstance(archive, dict):
            return "not installed from a wheel file"
        if not same_file(recorded, path):
            return f"installed from another place, not from {path}"
        hashes = archive.get("hashes") if isinstance(archive.get("hashes"), dict) else {}
        digest = hashes.get("sha256")
        if digest is None and isinstance(archive.get("hash"), str) and archive["hash"].startswith("sha256="):
            digest = archive["hash"][len("sha256="):]
        if digest is not None and digest != sha256(path):
            return f"installed from a file whose hash is not that of {path}"
        if dist.version != version:
            return f"version {dist.version}, not that of {path.name}"
        return None
    if not (isinstance(origin.get("dir_info"), dict) and origin["dir_info"].get("editable") is True):
        return "not installed editable from a directory"
    if not same_file(recorded, path):
        return f"installed editable from another place, not from {path}"
    return None


def main(arguments: list[str]) -> int:
    if not arguments:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        wanted = [expected(a) for a in arguments]
    except SystemExit as stop:
        print(stop, file=sys.stderr)
        return 2
    installed: dict = {}
    for dist in metadata.distributions():               # the first of a name on the path is the one imported
        name = dist.metadata["Name"]
        if name:
            installed.setdefault(canonical(name), dist)
    problems = []
    for name, kind, path, version in wanted:
        found = problem(installed.get(name), kind, path, version)
        if found:
            problems.append(f"{NAME}: {name}: {found}")
    made = {name for name, *_ in wanted}
    for name in sorted(n for n in installed if is_sdk(n) and n not in made):
        problems.append(f"{NAME}: {name}: installed, but not from what the check made")
    for line in problems:
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
