"""Where the people of a zone stand in its 3D scene, told to the models as background (RFC-0004 §2.19).

A scene is somebody else's program, and a browser is the player's: neither may bring a word to a model. What a turn brings
is codes (`staging`: the scene, and for its characters the code of a spot). The words for them are in the operator's own list
of scenes, the `scenes.json` of the 3D page (`play.scenes_file`), which is read here once, at the start:

    {"scenes": {"harbor": {"zone": "zone-021", "npcs": {"guard": {"name": "守門人", "spots": {"gate": "站在門邊，看著進出的人"}}}}}}

A code that is not there, or a scene of another zone than the player is in, says nothing. A scene that one walks through several
zones of has `areas` in the place of `zone` and `npcs`: a code of each → its own two.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass

from .play_names import plain_text

SCENES_MAX_BYTES = 1024 * 1024
SPOT_CHARS = 60
SPOTS_MAX = 32                                  # of one character
STAGED_MAX = 64                                 # characters one turn says it of
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
SPOT = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


class ScenesError(ValueError):
    """The scenes file cannot be used: the server does not start, and says which part of it."""


@dataclass(frozen=True)
class Scene:
    """What a scene shows of one zone."""
    zone: str
    npcs: dict[str, tuple[str, dict[str, str]]]     # the code of a character -> (their name, a spot's code -> the words)


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")


def load_scenes(path: str) -> dict[str, tuple[Scene, ...]]:
    """The scenes of `path` that give their characters spots, each as its zones. Everything else in the file is the 3D page's."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ScenesError("play.scenes_file is not a regular file")
            raw = f.read(SCENES_MAX_BYTES + 1)
    except OSError as failure:
        raise ScenesError(f"play.scenes_file cannot be read ({failure.strerror or 'error'})") from None
    if len(raw) > SCENES_MAX_BYTES:
        raise ScenesError(f"play.scenes_file is larger than {SCENES_MAX_BYTES} bytes")
    if raw.startswith(b"\xef\xbb\xbf"):         # (deploy_files.py of the 3D page refuses it too: one list for both)
        raise ScenesError("play.scenes_file begins with a byte order mark: save it as UTF-8 without BOM")
    try:
        scenes = json.loads(raw.decode("utf-8"), parse_constant=_not_json).get("scenes")
    except (ValueError, AttributeError, RecursionError):
        scenes = None
    if not isinstance(scenes, dict):
        raise ScenesError("play.scenes_file is not a list of scenes in JSON (UTF-8)")
    out = {}
    for name, scene in scenes.items():
        areas = _object(scene, name).get("areas")
        parts = [((name,), scene)] if areas is None else [((name, code), _object(area, f"{name}.areas.{code}"))
                                                          for code, area in _object(areas, f"{name}.areas").items()]
        found = tuple(one for codes, part in parts if (one := _part(codes, part)) is not None)
        if len({one.zone for one in found}) < len(found):
            raise ScenesError(f"play.scenes_file: two areas of {name} are the same zone")
        if found:
            out[name] = found
    return out


def _part(codes: tuple[str, ...], part: dict) -> Scene | None:
    """One zone of a scene (`codes`: of the scene, and of the area when it has several), None when nobody in it has spots."""
    name = ".areas.".join(codes)
    npcs = {}
    for code, npc in _object(part.get("npcs", {}), f"{name}.npcs").items():
        at = f"{name}.npcs.{code}"
        spots = _object(_object(npc, at).get("spots", {}), f"{at}.spots")
        if not spots:
            continue
        called = npc.get("name")
        called = plain_text(called, max_chars=40, newlines=False) if isinstance(called, str) else None
        if not CODE.fullmatch(code) or called is None:
            raise ScenesError(f"play.scenes_file: {at} needs a code and a name")
        if len(spots) > SPOTS_MAX:
            raise ScenesError(f"play.scenes_file: {at}.spots has more than {SPOTS_MAX}")
        npcs[code] = called, {spot: _words(spot, words, at) for spot, words in spots.items()}
    if not npcs:
        return None
    if not all(CODE.fullmatch(code) for code in codes) or not isinstance(part.get("zone"), str) or not part["zone"].strip():
        raise ScenesError(f"play.scenes_file: {name} needs a code and a zone")
    return Scene(part["zone"].strip(), npcs)


def _object(value, at: str) -> dict:
    if not isinstance(value, dict):
        raise ScenesError(f"play.scenes_file: {at} is not an object")
    return value


def _words(spot: str, words, at: str) -> str:
    text = plain_text(words, max_chars=SPOT_CHARS, newlines=False) if isinstance(words, str) else None
    if not SPOT.fullmatch(spot) or text is None:
        raise ScenesError(f"play.scenes_file: {at}.spots.{spot} is a short code (a-z, 0-9, - and _) and one line of 1 to {SPOT_CHARS} characters")
    return text


def staging_ok(value) -> bool:
    """Whether the `staging` of a request has its shape: codes, and nothing that could be a sentence."""
    if not isinstance(value, dict) or set(value) != {"scene", "npcs"} or not isinstance(value["npcs"], dict):
        return False
    return isinstance(value["scene"], str) and CODE.fullmatch(value["scene"]) is not None and len(value["npcs"]) <= STAGED_MAX \
        and all(CODE.fullmatch(code) and isinstance(spot, str) and SPOT.fullmatch(spot) for code, spot in value["npcs"].items())


def staged(scenes: dict[str, tuple[Scene, ...]], staging: dict | None, zone: str) -> dict[str, str]:
    """The name of a character -> where they stand, in the operator's words."""
    scene = next((one for one in scenes.get(staging["scene"], ()) if one.zone == zone), None) if staging else None
    if scene is None:
        return {}
    out = {}
    for code, spot in staging["npcs"].items():
        name, spots = scene.npcs.get(code, ("", {}))
        if spot in spots:
            out[name] = spots[spot]
    return out
