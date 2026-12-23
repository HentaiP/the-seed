"""Helpers for the tests that look into a single-player save on disk (RFC-0002 §2.6: `index.json` and one file per
zone under `zones/`).

    read_save(directory)            the save as one v2 object, as `SaveGame.read` gives it
    put_save(directory, data)       a save (one v2 or v1 object, possibly broken on purpose) put in place of the one there:
                                    the index and the zone files are removed and `data` is written as the world.json of
                                    the earlier single-file layout, which `SaveGame.read` still reads (and the next
                                    write converts)
    save_files(directory)           the bytes of every file of the save (index.json, the zone files, world.json)
    first_write(game, session, lock) the save begun with what `session` played so far, and written
    another(store)                  a store of its own over what `store` holds: the same directory, or a copy of what is in the process
    put_files(directory, files)     a save's files put back as `save_files` gave them, nothing else of the save left
"""

from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.fs import SaveRoot  # noqa: E402
from theseed.memory import InMemoryStore, SqliteStore  # noqa: E402
from theseed.session.save import INDEX_FILE, WORLD_FILE, ZONES_DIR, SaveGame  # noqa: E402


def read_save(directory) -> dict:
    root = SaveRoot.open(Path(directory))
    try:
        return SaveGame(root).read()
    finally:
        root.close()


def another(store):
    if hasattr(store, "place"):
        return SqliteStore(store.place, policy=store.policy)
    new = InMemoryStore(policy=store.policy)
    new.__dict__.update({name: copy.deepcopy(value) for name, value in vars(store).items()
                         if name not in ("policy", "_mutex", "record") and not callable(value) and type(value).__module__ != "_thread"})
    return new


def first_write(game: SaveGame, session, lock: dict) -> SaveGame:
    game.start(session)
    game.write(session, lock)
    return game


def _clear(directory: Path) -> None:
    for name in (INDEX_FILE, WORLD_FILE):
        if (directory / name).is_file() or (directory / name).is_symlink():
            (directory / name).unlink()
    if (directory / ZONES_DIR).is_dir():
        shutil.rmtree(directory / ZONES_DIR)


def put_save(directory, data, *, raw: bytes | None = None) -> None:
    directory = Path(directory)
    _clear(directory)
    payload = raw if raw is not None else json.dumps(data, ensure_ascii=False).encode("utf-8")
    (directory / WORLD_FILE).write_bytes(payload)


def save_files(directory) -> dict[str, bytes]:
    directory = Path(directory)
    files = {}
    for name in (INDEX_FILE, WORLD_FILE):
        if (directory / name).is_file():
            files[name] = (directory / name).read_bytes()
    if (directory / ZONES_DIR).is_dir():
        for path in sorted((directory / ZONES_DIR).iterdir()):
            files[f"{ZONES_DIR}/{path.name}"] = path.read_bytes()
    return files


def put_files(directory, files: dict[str, bytes]) -> None:
    directory = Path(directory)
    _clear(directory)
    for rel, data in files.items():
        (directory / rel).parent.mkdir(parents=True, exist_ok=True)
        (directory / rel).write_bytes(data)


def stable_files(directory) -> dict[str, bytes]:
    """Every file below `directory`, by path, with the save's zone files named by their zone id (`zones/<zone id>`)
    and index.json's file names put the same way: two saves that hold the same state compare equal whatever names
    their writes drew for the zone files."""
    directory = Path(directory)
    files = {p.relative_to(directory).as_posix(): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}
    if INDEX_FILE not in files:
        return files
    index = json.loads(files[INDEX_FILE])
    names = {entry["file"]: f"{ZONES_DIR}/<{zid}>" for zid, entry in index["zones"].items()}
    text = files[INDEX_FILE].decode("utf-8")
    for old, new in names.items():
        text = text.replace(old, new)
    files[INDEX_FILE] = text.encode("utf-8")
    return {names.get(rel, rel): data for rel, data in files.items()}
