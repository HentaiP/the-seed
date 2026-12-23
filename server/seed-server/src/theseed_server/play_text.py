"""A turn's text in its record: what is kept of it, and what is told of it (RFC-0004 §2.15).

A record holds a turn's text once (`narration`), and beside it the structure the engine gave it (`passages`): where the
body ends (what follows is the offered actions) and where each passage stands, by characters, with the speaker's display
name of a line. The text and the structure have a SHA-256 each, written with the turn's commit mark before the world
writes anything: a turn recovered later is told only with the very text it was let commit with. The text alone would
not do: a narration may quote what reads exactly as a line does, so two structures can make one text.

`format` marks a record of this shape. With the mark, a hash that is missing is one that does not match; a record without
it was written before, and its text is told as it is, without passages.
"""

from __future__ import annotations

import hashlib
import json

from theseed.session.shared import reply_digest

FORMAT = 2
#: what a record keeps of a turn that was let commit, beside its commit mark and state; a turn that was not has none
KEPT = ("passages", "narration_sha256", "passages_sha256")


def _structure_digest(structure) -> str:
    text = json.dumps(structure, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def kept(written) -> dict:
    """What a record keeps of what a turn wrote (`theseed.session.engine.Writing`) before the turn is committed: the
    structure and the two hashes, no word of the text."""
    parts = [{"kind": p.kind, "start": p.start, "end": p.end, **({} if p.name is None else {"name": p.name})}
             for p in written.passages]
    structure = {"body": written.body_chars, "parts": parts}
    return {"passages": structure, "narration_sha256": reply_digest(written.text),
            "passages_sha256": _structure_digest(structure)}


def vouched(rec: dict, text: str) -> bool:
    """Whether `text` is the one the record's turn was let commit with (any text is, for a record of before)."""
    return "format" not in rec or reply_digest(text) == rec.get("narration_sha256")


def told(rec: dict) -> tuple[str | None, list[dict] | None]:
    """(the narration, the passages) a committed turn's record tells: ("", None) when its text is not the one that was
    written, None for passages that are not (or that a record of before never had)."""
    text = rec.get("narration")
    if "format" not in rec:
        return text, None
    if not isinstance(text, str) or not vouched(rec, text):
        return "", None
    structure = rec.get("passages")
    if structure is None or _structure_digest(structure) != rec.get("passages_sha256"):
        return text, None
    return text, [{"kind": part["kind"], **({"name": part["name"]} if "name" in part else {}),
                   "text": text[part["start"]:part["end"]]} for part in structure["parts"]]
