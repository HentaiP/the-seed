"""Reading a zone: every file kind parsed strictly, then the zone validated as a whole.

Every file of a pack is untrusted input: it is read as bytes under a hard cap (through `theseed.fs`, from the pack root's
descriptor) before it is decoded or parsed, and every deviation from the Seed templates is reported. A zone with any
error refuses to run: there is no partial acceptance and no guessing at non-standard shapes.
"""

from __future__ import annotations

import dataclasses
import errno
import os
import re
from dataclasses import replace
from itertools import islice
from pathlib import Path

import yaml

from theseed.core.errors import BudgetSpent, PackError
from theseed.core.ids import FLAG_SET_RE, NAME_RE, WINDOWS_DEVICE_STEMS, ZONES_DIR
from theseed.core.limits import Diagnostics, Meter, ValidationLimits, _file_scope, _nerr
from theseed.core.sections import PERSONA_FORBIDDEN_TAGS
from theseed.core.text import (_list_text, _short, _show, _text, has_visible_text, line_head,
                               reject_format_characters, safe_line, visible_form)
from theseed.core.types import Npc, Period, Persona, Phase, Quest, ValidationResult, Zone
from theseed.fs.access import (PackRoot, _link_below, _plain_parts, is_dir_beneath, is_link_beneath, kind_beneath,
                               lexists_beneath, read_limited, safe_file, scan_beneath, single_root)

from .fields import (AFTERWARDS_CHARS, CARRIES_CHARS, FINISHED_CHARS, APPEARS_KEYS, ENV_REQUIRED, ENV_SPEC, MAGIC_SYSTEMS, MANIFEST_SPEC, MAX_CARRIES, MAX_PERIODS, NPC_SPEC, ONE_OF_RULE, PERIOD_KEYS,
                     PERSONA_FM_OPTIONAL, PERSONA_FM_SPEC, PERSONA_SPEC,
                     QUEST_SPEC, RULE_KEYS, RULE_SCOPES, ZONE_README_SPEC, _flag_ref_list, _is_num, _name_list, _num, _text_list,
                     _txt, _unknown, check_fields, one_of_flags)
from .living import ROUTINE_FILE, line_rule, one_line, parse_chimes, parse_routine, parse_weather
from .events import EVENTS_DIR, MAX_EVENTS, event_files, parse_event
from .foes import FOES_FILE, parse_foes
from .trades import ITEMS_FILE, MAX_SIDES, TRADES_FILE, counts, in_zone, parse_items, parse_pack_trades, parse_trades
from .yaml_loader import load_yaml

FRONT_RE = re.compile(r"\A---[ \t]*\n(?:(.*?)\n)??---[ \t]*(?:\n|\Z)", re.S)
# Indentation is horizontal whitespace only: `\s*` would also span newlines, and a long run of blank lines
# would then be rescanned from every line start (quadratic).
FENCE_LINE_RE = re.compile(r"^[^\S\n]*(```|~~~)", re.M)
YAML_BLOCK_RE = re.compile(r"^```yaml\n(.*?)\n```[ \t]*$", re.S | re.M)
# Ingestion bounds. A zone is untrusted input: every file is read as bytes under a hard cap before it is decoded
# or parsed, and the frontmatter handed to the YAML parser has a cap of its own.
MAX_FILE_BYTES = 1024 * 1024                 # any file the loader reads (manifest, environment, README, NPC, quest, persona)
FRONTMATTER_MAX_BYTES = 64 * 1024            # README / quest frontmatter
PERSONA_MAX_FRONTMATTER_BYTES = 4 * 1024     # persona frontmatter is six short keys
PERSONA_MAX_RAW_BYTES = 256 * 1024           # persona body before comments are stripped; refused without further parsing
PERSONA_MAX_BYTES = 24 * 1024                # persona body the narrator receives
PERSONA_ANCHOR_HEADING = "## 測試錨點"
PERSONA_ANCHOR_COLUMNS = ("類型", "試探", "通過的反應")
ANCHOR_SECTION_END_RE = re.compile(r" {0,3}#{1,2}[ \t]")   # the next level-one or level-two heading ends the section
TABLE_PIPES = ("|", "｜")
ESCAPED_PIPE = chr(92) + "|"           # a backslash before a pipe: markdown's way to put a | inside a table cell
TABLE_RULE_RE = re.compile(r"^:?-{3,}:?$")
DEFAULT_PHASES = [("morning", "上午", 360), ("afternoon", "下午", 300), ("evening", "傍晚", 180), ("night", "夜晚", 600)]


def read_text(path: Path, where: str, errors: list[str], limit: int | None = None, root: Path | None = None,
              meter: "Meter | None" = None) -> str | None:
    """The file's text. At most `limit` bytes (default MAX_FILE_BYTES) are read, as bytes, before anything is
    decoded or parsed; a longer file is an error and nothing more of it is touched. With `root` (the trusted pack root,
    which `path` must lie below) the file is opened by `open_beneath`: containment is enforced by the open itself, not
    by an earlier look at the path, so a file or directory replaced after that look cannot redirect the read outside the
    pack. Where the platform has no such calls (not HAVE_DIR_FD) the read is a plain open and the caller's checks are
    all there is. The bytes read are charged to `meter` (BudgetSpent when its budget is spent)."""
    limit = MAX_FILE_BYTES if limit is None else limit
    try:
        raw = read_limited(path, limit, root)
    except OSError as e:
        linked = e.errno in (errno.ELOOP, errno.ENOTDIR) and root is not None and _link_below(path, root)
        errors.append(f"{where}: cannot be read ({'symlinks are refused' if linked else e.strerror or type(e).__name__})")
        return None
    return _decode_text(raw, where, errors, limit, meter)


def _decode_text(raw: bytes, where: str, errors: list[str], limit: int, meter) -> str | None:
    if meter is not None:
        meter.read(len(raw))
    if len(raw) > limit:
        errors.append(f"{where}: is larger than {limit // 1024} KiB")
        return None
    try:     # line ends are normalised as a text-mode read does it: CRLF first, then a lone CR
        return raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        errors.append(f"{where}: is not valid UTF-8")
    return None


# --------------------------------------------------------------------------- trust boundary

def check_chain(zone: Path, boundary) -> None:
    """Zone must sit inside the trusted boundary with no symlinked directory in between. A path is user input: it
    reaches a message only through `safe_line`, so it cannot carry a terminal escape into the error. `boundary` is a path
    or a PackRoot (then every component is looked at through its pinned descriptor)."""
    base = boundary.path if isinstance(boundary, PackRoot) else boundary
    if zone != base and base not in zone.parents:
        raise SystemExit(f"zone {safe_line(zone)} is outside the trusted pack root {safe_line(base)} (use --pack-root)")
    cur = base
    parts = zone.relative_to(base).parts
    for depth, part in enumerate(parts, 1):
        cur = cur / part
        if is_link_beneath(boundary, parts[:depth]) if isinstance(boundary, PackRoot) else cur.is_symlink():
            raise SystemExit(f"zone path contains a symlinked directory below the pack root: {safe_line(cur)}")


def find_manifest(zone: Path, boundary) -> Path | None:
    """The nearest directory from `zone` up to the trusted boundary (a path or a PackRoot) that holds a world-pack.yaml."""
    base = boundary.path if isinstance(boundary, PackRoot) else boundary
    for d in [zone, *zone.parents]:
        if d != base and base not in d.parents:
            return None
        if (lexists_beneath(boundary, boundary.parts(d / "world-pack.yaml")) if isinstance(boundary, PackRoot)
                else os.path.lexists(d / "world-pack.yaml")):
            return d
    return None


# --------------------------------------------------------------------------- parsers (strict)

def parse_frontmatter(text: str, where: str, errors: list[str], session: "ValidationSession",
                      max_bytes: int | None = None, refuse_escaped_format: bool = False) -> tuple[dict | None, str]:
    """(meta, body). meta is None when there is no frontmatter; errors are appended for bad ones. Frontmatter
    larger than `max_bytes` (UTF-8; default FRONTMATTER_MAX_BYTES) is an error and is not handed to the YAML parser.
    `refuse_escaped_format` is `load_yaml`'s: for files whose values name or prompt (personas)."""
    max_bytes = FRONTMATTER_MAX_BYTES if max_bytes is None else max_bytes
    if not text.startswith("---"):
        return None, text
    m = FRONT_RE.match(text)
    if not m:
        errors.append(f"{where}: frontmatter is not terminated")
        return {}, text
    raw = m.group(1) or ""
    if len(raw.encode("utf-8")) > max_bytes:
        errors.append(f"{where}: frontmatter is larger than {max_bytes // 1024} KiB")
        return {}, text[m.end():]
    try:
        meta = session.yaml(raw, refuse_escaped_format) if raw.strip() else {}
    except yaml.YAMLError as e:
        errors.append(f"{where}: frontmatter does not parse ({_short(e)})")
        return {}, text[m.end():]
    if not isinstance(meta, dict):
        errors.append(f"{where}: frontmatter must be a mapping")
        return {}, text[m.end():]
    return meta, text[m.end():]


def parse_manifest(path: Path, errors: list[str], root: Path | None, session: "ValidationSession") -> dict:
    where = "world-pack.yaml"
    text = read_text(path, where, errors, root=root, meter=session.meter)
    if text is None:
        return {}
    try:
        data = session.yaml(text)
    except yaml.YAMLError as e:
        errors.append(f"{where}: does not parse ({_short(e)})")
        return {}
    if not isinstance(data, dict):
        errors.append(f"{where}: must be a mapping")
        return {}
    check_fields(data, MANIFEST_SPEC, where, errors)
    parse_shared_flags(data, errors)
    parse_newcomer(data, errors)
    if not (isinstance(data.get("ruleset"), dict) and "magic_system" in data["ruleset"]):
        errors.append(f"{where}: ruleset.magic_system is required ({' / '.join(MAGIC_SYSTEMS)})")
    return data


def parse_newcomer(data: dict, errors: list[str]) -> None:
    """The optional `newcomer` mapping of the manifest: `{carries: [...]}`, what everybody has with them when they come to this
    world, a line each; in a pack with items.yaml, what is counted too, as `{<item id>: how many}` among the lines or alone."""
    if "newcomer" not in data:
        return
    where, newcomer = "world-pack.yaml newcomer", data["newcomer"]
    if not isinstance(newcomer, dict) or set(newcomer) != {"carries"}:
        errors.append(f"{where}: must be {{carries: [lines]}}")
        return
    lines = newcomer["carries"]
    if isinstance(lines, dict):                   # counted, for a pack with items.yaml (`trade_problems` knows the items)
        counts(lines, f"{where}.carries", errors, least=0)
        return
    counted = [line for line in lines if isinstance(line, dict)] if isinstance(lines, list) else []
    if not isinstance(lines, list) or not lines or len(lines) - len(counted) > MAX_CARRIES or len(counted) > MAX_SIDES:
        errors.append(f"{where}.carries: must be a list of 1 to {MAX_CARRIES} lines")
        return
    had: set[str] = set()
    for i, line in enumerate(lines):
        if isinstance(line, dict):
            for key in counts(line, f"{where}.carries[{i}]", errors, least=0):
                if key in had:
                    errors.append(f"{where}.carries[{i}]: {_show(key)} is counted twice")
                had.add(key)
        elif not one_line(line, CARRIES_CHARS):
            errors.append(f"{where}.carries[{i}] {line_rule(CARRIES_CHARS)}")


def parse_shared_flags(data: dict, errors: list[str]) -> None:
    """The optional `shared_flags` mapping of the manifest: `<flag>: {owner: <zone_id>}`. The flag name follows the
    flag-name rule; `owner` is the zone that alone may make the flag hold (and is the only key of the mapping)."""
    if "shared_flags" not in data:
        return
    where = "world-pack.yaml shared_flags"
    shared = data["shared_flags"]
    if not isinstance(shared, dict):
        errors.append(f"{where}: must be a mapping of flag name -> {{owner: zone_id}}")
        return
    for name, spec in shared.items():
        if not (isinstance(name, str) and NAME_RE.fullmatch(name)):
            errors.append(f"{where}: invalid flag name {_show(name)}")
            continue
        w = f"{where}.{name}"
        if not isinstance(spec, dict) or set(spec) != {"owner"}:
            errors.append(f"{w}: must be {{owner: <zone_id>}}")
            continue
        owner = spec["owner"]
        if not (isinstance(owner, str) and owner and "/" not in owner and "\x00" not in owner
                and has_visible_text(owner)):
            errors.append(f"{w}.owner: must be a zone id (text without /)")


def parse_phases(items, where: str, errors: list[str]) -> list[Phase]:
    if not isinstance(items, list) or not items:
        errors.append(f"{where}: phases must be a non-empty list")
        return []
    out, seen = [], set()
    for i, x in enumerate(items):
        w = f"{where}[{i}]"
        if not isinstance(x, dict):
            errors.append(f"{w}: must be a mapping")
            continue
        _unknown(x, {"id", "name", "duration_min", "temp_c_range", "note"}, w, errors)
        pid, mins, tr = x.get("id"), x.get("duration_min"), x.get("temp_c_range")
        if not (isinstance(pid, str) and NAME_RE.fullmatch(pid)) or pid in seen:
            errors.append(f"{w}: id must be a unique name")
            continue
        if isinstance(mins, bool) or not isinstance(mins, int) or mins < 1:
            errors.append(f"{w}: duration_min must be a positive integer")
            continue
        if not (isinstance(tr, list) and len(tr) == 2 and all(_num(t) is not None for t in tr)):
            errors.append(f"{w}: temp_c_range must be [start, end] numbers")
            continue
        if ("name" in x and not _text(x["name"])) or ("note" in x and not isinstance(x["note"], str)):
            errors.append(f"{w}: name/note must be text")
            continue
        seen.add(pid)
        out.append(Phase(pid, x.get("name", pid), mins, (float(tr[0]), float(tr[1])), x.get("note", "")))
    return out


def parse_environment(path: Path, errors: list[str], root: Path | None, session: "ValidationSession"
                      ) -> tuple[dict, list[Phase], list[tuple[str, list[Phase]]]]:
    where = "environment.yaml"
    text = read_text(path, where, errors, root=root, meter=session.meter)
    if text is None:
        return {}, [], []
    try:
        env = session.yaml(text)
    except yaml.YAMLError as e:
        errors.append(f"{where}: does not parse ({_short(e)})")
        return {}, [], []
    if not isinstance(env, dict):
        errors.append(f"{where}: must be a mapping")
        return {}, [], []
    check_fields(env, ENV_SPEC, where, errors)
    for block, key in ENV_REQUIRED:
        if not (isinstance(env.get(block), dict) and key in env[block]):
            errors.append(f"{where}: {block}.{key} is required")
    temp = env.get("atmosphere", {}).get("temperature_c") if isinstance(env.get("atmosphere"), dict) else None
    primary: list[Phase] = []
    extra: list[tuple[str, list[Phase]]] = []
    if "cycles" in env:
        cycles = env["cycles"]
        if not isinstance(cycles, list) or not cycles:
            errors.append(f"{where}: cycles must be a non-empty list")
        else:
            ids, phase_ids = set(), set()
            for i, c in enumerate(cycles):
                w = f"{where}: cycles[{i}]"
                if not isinstance(c, dict) or not (isinstance(c.get("id"), str) and NAME_RE.fullmatch(c["id"])) or c["id"] in ids:
                    errors.append(f"{w} must be a mapping with a unique id")
                    continue
                check_fields(c, {"id": _txt, "phases": lambda v: True}, w, errors)
                ids.add(c["id"])
                ph = parse_phases(c.get("phases"), f"{w}.phases", errors)
                dup = sorted({p.id for p in ph} & phase_ids)
                if dup:
                    errors.append(f"{w}: phase ids {_list_text(dup)} are already used by another cycle (ids are zone-wide)")
                phase_ids |= {p.id for p in ph}
                if primary:
                    extra.append((c["id"], ph))
                else:
                    primary = ph
    elif _is_num(temp):
        day, night = temp + 3.0, temp - 5.0
        ranges = {"morning": (night, day), "afternoon": (day, day), "evening": (day, night), "night": (night, night)}
        primary = [Phase(pid, nm, mins, ranges[pid]) for pid, nm, mins in DEFAULT_PHASES]
    return env, primary, extra


def parse_npc(path: Path, errors: list[str], root: Path | None, session: "ValidationSession") -> Npc | None:
    where = f"npcs/{path.name}"
    before = _nerr(errors)
    text = read_text(path, where, errors, root=root, meter=session.meter)
    if text is None:
        return None
    reject_format_characters(text, where, errors)    # names are identities: two that look alike must not differ
    if text.startswith("---"):
        errors.append(f"{where}: NPC cards take no frontmatter; put everything in the single ```yaml block")
    # Only "exactly two fence lines" is acceptable, so counting stops at three; the block pattern
    # is only worth running once the fences can possibly add up (each of its starts is a fence).
    fences = list(islice(FENCE_LINE_RE.finditer(text), 3))
    blocks = YAML_BLOCK_RE.findall(text) if len(fences) == 2 else []
    if len(blocks) != 1 or len(fences) != 2:
        errors.append(f"{where}: must contain exactly one ```yaml block and no other code fences")
        return None
    try:
        card = session.yaml(blocks[0], refuse_escaped_format=True)    # names are identities: an escape may not spell what the raw check refuses
    except yaml.YAMLError as e:
        errors.append(f"{where}: yaml does not parse ({_short(e)})")
        return None
    if not isinstance(card, dict):
        errors.append(f"{where}: yaml block must be a mapping")
        return None
    check_fields(card, NPC_SPEC, where, errors)
    for k in ("npc_id", "name"):
        if k not in card:
            errors.append(f"{where}: {k} is required")
    npc_id = card.get("npc_id")
    if isinstance(npc_id, str):
        if npc_id.casefold() == "player":
            errors.append(f"{where}: npc_id 'player' is what the engine calls whoever plays (their words, as the NPCs "
                          "remember them): give the NPC another id")
        elif npc_id.casefold() == ZONES_DIR:
            errors.append(f"{where}: npc_id {_show(npc_id)} names the directory of the zones' memories: give the NPC another id")
        elif npc_id.upper() in WINDOWS_DEVICE_STEMS:
            errors.append(f"{where}: npc_id {_show(npc_id)} names a device on Windows: give the NPC another id")
    requires, one_of, until, afterwards = None, (), (), ""
    if "appears_when" in card:
        aw = card["appears_when"]
        if not isinstance(aw, dict) or set(aw) - APPEARS_KEYS \
                or not all(_flag_ref_list(refs) for key, refs in aw.items() if key not in ("afterwards", "requires_any_flags")):
            errors.append(f"{where}: appears_when must be {{requires_flags: [flag names or <zone_id>/<flag> "
                          f"references], until_flags: [the same]}}, either or both, and with until_flags afterwards: a line of text")
        else:
            requires, until = list(aw.get("requires_flags", [])), tuple(aw.get("until_flags", ()))
            if "requires_any_flags" in aw:
                if one_of_flags(aw["requires_any_flags"]):
                    one_of = tuple(aw["requires_any_flags"])
                else:
                    errors.append(f"{where}: appears_when.requires_any_flags {ONE_OF_RULE}")
            if "afterwards" in aw:
                said = aw["afterwards"]
                if not until:
                    errors.append(f"{where}: appears_when.afterwards is what is said once until_flags ended it: there are none")
                elif not one_line(said, AFTERWARDS_CHARS):
                    errors.append(f"{where}: appears_when.afterwards {line_rule(AFTERWARDS_CHARS)}")
                else:
                    afterwards = said.strip()
    persona = card.get("persona")
    if not isinstance(persona, dict):
        errors.append(f"{where}: persona must be a mapping")
        return None
    check_persona(persona, f"{where}.persona", f"{where}: persona", errors)
    periods = parse_periods(card["periods"], where, errors) if "periods" in card else []
    if _nerr(errors) > before:
        return None
    npc = Npc(path, card["npc_id"], card["name"].strip(), card.get("role", "").strip(),
              [a.strip() for a in card.get("aliases", [])], requires, persona, card.get("publicly_known", False),
              until, afterwards, requires_any_flags=one_of)
    npc.periods = tuple(Period(item["id"], tuple(item["when_flags"]), replace(
        npc, role=item.get("role", npc.role).strip(), persona={**persona, **item.get("persona", {})})) for item in periods)
    return npc


def check_persona(persona: dict, fields: str, where: str, errors: list[str], whole: bool = True) -> None:
    """The `persona` of a card, or, not `whole`, what a period of it says in place of that: what is there is judged alike."""
    check_fields(persona, PERSONA_SPEC, fields, errors)
    if whole and "speech_style" not in persona:
        errors.append(f"{where}.speech_style is required")
    ks = persona.get("knowledge_scope")
    if (whole or "knowledge_scope" in persona) and not (
            isinstance(ks, dict) and not set(ks) - {"knows", "does_not_know"}
            and _text_list(ks.get("knows")) and _text_list(ks.get("does_not_know"))):
        errors.append(f"{where}.knowledge_scope must have non-empty knows and does_not_know lists")
    routine = persona.get("daily_routine")
    if (whole or "daily_routine" in persona) and not (
            isinstance(routine, dict) and routine and all(isinstance(k, str) and _text(v) for k, v in routine.items())):
        errors.append(f"{where}.daily_routine must map phase ids to text")


def parse_periods(items, where: str, errors: list[str]) -> list[dict]:
    """The `periods` of a card: each says which flags begin it and what of the card is another then (`role`, and of `persona`
    each key whole)."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_PERIODS:
        errors.append(f"{where}: periods must be a list of 1 to {MAX_PERIODS}")
        return []
    seen: set[str] = set()
    for i, item in enumerate(items):
        w = f"{where}: periods[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{w}: must be a mapping")
            continue
        _unknown(item, PERIOD_KEYS, w, errors)
        if not (isinstance(item.get("id"), str) and NAME_RE.fullmatch(item["id"])) or item["id"] in seen:
            errors.append(f"{w}: id must be a unique name")
        else:
            seen.add(item["id"])
        if not _flag_ref_list(item.get("when_flags")) or not item["when_flags"]:
            errors.append(f"{w}: when_flags must be a non-empty list of flag names or <zone_id>/<flag> references")
        if "role" not in item and "persona" not in item:
            errors.append(f"{w}: says nothing that is another then: give role, or persona, or both")
        if "role" in item and not _text(item["role"]):
            errors.append(f"{w}: role must be text")
        if "persona" in item:
            if not isinstance(item["persona"], dict) or not item["persona"]:
                errors.append(f"{w}: persona must be a mapping of what is another then")
            else:
                check_persona(item["persona"], f"{w}.persona", f"{w}: persona", errors, whole=False)
    return items


def _table_cells(line: str) -> list[str] | None:
    """Cells of a markdown table row (the row must start and end with `|`), or None for a non-row."""
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|")) or len(s) < 2:
        return None
    return [c.strip() for c in s[1:-1].split("|")]


def _table_shaped(line: str) -> bool:
    """A line that looks like a table row to a reader: it has a `|` or a full-width `｜` somewhere."""
    return any(p in line for p in TABLE_PIPES)


def _strip_brackets(text: str) -> str:
    """Drop one outer 「」 pair, but only when its opening bracket is the one the final closing bracket
    belongs to: `「a」「b」` is two quotes, not one quote around `a」「b`."""
    t = text.strip()
    if len(t) < 2 or t[0] != "「" or t[-1] != "」":
        return t
    depth = 0
    for i, ch in enumerate(t):
        depth += (ch == "「") - (ch == "」")
        if depth <= 0 and i < len(t) - 1:
            return t
    return t[1:-1].strip()


def parse_anchor_table(section: str, where: str, errors: list[str]) -> list[tuple[str, str, str]]:
    """The 測試錨點 table: one contiguous run of `|` rows — header, separator, then data rows of exactly
    three columns (類型｜試探｜通過的反應). Prose around that run is ignored, but a line that looks like a table
    row (it has a `|` or `｜`) and is not part of the run — a data row missing its opening pipe, a row written
    with full-width bars, a second table — is an error, so a row can never vanish into "prose". The 試探
    must still say something once its 「」 are removed."""
    before = _nerr(errors)
    label = PERSONA_ANCHOR_HEADING[3:]
    lines = section.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip().startswith("|")), None)
    if start is None:
        shaped = next((ln for ln in lines if _table_shaped(ln)), None)
        if shaped is None:
            errors.append(f"{where}: {label} must hold a markdown table")
        else:
            errors.append(f"{where}: {label} must be a markdown table (every row starts and ends with |; "
                          f"found {shaped.strip()[:40]!r})")
        return []
    end = start
    while end < len(lines) and lines[end].strip().startswith("|"):
        end += 1
    if any(ESCAPED_PIPE in ln for ln in lines[start:end]):
        # Cells are split at every `|`: an escaped one would split a cell (a valid row would be refused as having four
        # columns) or glue two (a row that reads as two columns would be accepted as three). The syntax is not supported.
        errors.append(f"{where}: {label} rows may not contain an escaped pipe (a backslash before |): write the character "
                      "another way (the full-width ｜ is fine)")
        return []
    rows = [_table_cells(ln) for ln in lines[start:end]]
    if any(r is None for r in rows):
        errors.append(f"{where}: {label} must be a markdown table (every row starts and ends with |)")
        return []
    for i, ln in enumerate(lines):
        if start <= i < end or not _table_shaped(ln):
            continue
        if ln.strip().startswith("|"):
            errors.append(f"{where}: {label} must hold exactly one markdown table")
        else:
            errors.append(f"{where}: {label} has a line that looks like a table row but is not part of the table "
                          f"(every row starts and ends with |; found {ln.strip()[:40]!r})")
        return []
    if tuple(rows[0]) != PERSONA_ANCHOR_COLUMNS:
        errors.append(f"{where}: {label} header must be " + "｜".join(PERSONA_ANCHOR_COLUMNS))
        return []
    if len(rows) < 2 or not all(TABLE_RULE_RE.match(c) for c in rows[1]):
        errors.append(f"{where}: {label} needs a separator row right after the header (| :--- | :--- | :--- |)")
        return []
    if len(rows[1]) != len(PERSONA_ANCHOR_COLUMNS):
        errors.append(f"{where}: {label} separator row must have exactly {len(PERSONA_ANCHOR_COLUMNS)} columns")
        return []
    if len(rows) < 3:
        errors.append(f"{where}: {label} needs at least one data row")
        return []
    anchors = []
    for i, cells in enumerate(rows[2:], start=1):
        if len(cells) != 3:
            errors.append(f"{where}: {label} row {i} must have exactly 3 columns")
        elif tuple(cells) == PERSONA_ANCHOR_COLUMNS or all(TABLE_RULE_RE.match(c) for c in cells):
            errors.append(f"{where}: {label} row {i} repeats the header or the separator row (a second table right after the "
                          "first one?)")
        elif not all(has_visible_text(c) for c in cells):      # a cell of invisible characters is empty
            errors.append(f"{where}: {label} row {i} has an empty cell")
        else:
            prompt = _strip_brackets(cells[1])
            if not re.sub(r"[「」\s]", "", visible_form(prompt)):
                errors.append(f"{where}: {label} row {i} has an empty 試探 (nothing is left once 「」 are removed)")
            else:
                anchors.append((cells[0], prompt, cells[2]))
    return anchors if _nerr(errors) == before else []


def split_anchor_section(body: str, where: str, errors: list[str]) -> tuple[str, str | None]:
    """(body without the 測試錨點 section, that section's text or None when there is no such heading).
    The heading must read exactly `## 測試錨點` and appear once: a near miss or a second copy would
    otherwise stay in the body and be sent to the narrator, probes included. The section ends at the next
    level-one or level-two heading (or at the end of the body); whatever follows stays in the body."""
    lines = body.splitlines()
    shown = [visible_form(ln) for ln in lines]     # a heading is recognised by what a reader sees, not by its raw text
    hits = [i for i, v in enumerate(shown) if "測試錨點" in v and v.lstrip().startswith("#")]
    if any("測試錨點" in v and not v.lstrip().startswith("#") for v in shown):
        from .places import _MARKDOWN
        for token in _MARKDOWN.parse("\n".join(shown)):
            if token.type == "heading_open" and token.markup in ("=", "-"):
                start, stop = token.map
                if any("測試錨點" in v for v in shown[start:stop - 1]):
                    hits.append(start)
    if not hits:
        return body, None
    if len(hits) > 1:
        errors.append(f"{where}: {PERSONA_ANCHOR_HEADING[3:]} may appear only once (found {len(hits)} headings)")
        return body, None
    start = hits[0]
    if lines[start] != PERSONA_ANCHOR_HEADING:      # literally: padding before or after it is a near miss like any other
        errors.append(f"{where}: the section heading must be exactly `{PERSONA_ANCHOR_HEADING}`")
        return body, None
    end = next((i for i in range(start + 1, len(lines)) if ANCHOR_SECTION_END_RE.match(shown[i])), len(lines))
    return "\n".join(lines[:start] + lines[end:]), "\n".join(lines[start + 1:end])


def strip_html_comments(text: str) -> tuple[str, bool]:
    """(text without `<!-- -->` comments, whether one was left unterminated). One forward scan, so a
    body full of `<!--` with no `-->` costs a single pass instead of rescanning from every opener."""
    out: list[str] = []
    i = 0
    while True:
        start = text.find("<!--", i)
        if start < 0:
            out.append(text[i:])
            return "".join(out), False
        out.append(text[i:start])
        end = text.find("-->", start + 4)
        if end < 0:
            return "".join(out), True
        i = end + 3


#: each marker no line of a persona's body may begin with, and it as such a line is compared with it: spaces make no difference
_FORBIDDEN_HEADS = tuple((tag, "".join(line_head(tag).split())) for tag in PERSONA_FORBIDDEN_TAGS)


def parse_persona(path: Path, errors: list[str], root: Path | None, session: "ValidationSession") -> Persona | None:
    where = f"personas/{path.name}"
    before = _nerr(errors)
    text = read_text(path, where, errors, root=root, meter=session.meter)      # bounded binary read: nothing larger than MAX_FILE_BYTES is decoded
    if text is None:
        return None
    reject_format_characters(text, where, errors)   # listed with the rest: the file is still read, its other errors show too
    parsed = _nerr(errors)
    meta, body = parse_frontmatter(text, where, errors, session, PERSONA_MAX_FRONTMATTER_BYTES, refuse_escaped_format=True)
    if meta is None:
        errors.append(f"{where}: personas need frontmatter (templates/persona.md)")
        return None
    if _nerr(errors) > parsed:    # unterminated, oversized, not YAML or not a mapping: nothing below can be judged
        return None
    check_fields(meta, {**PERSONA_FM_SPEC, **PERSONA_FM_OPTIONAL}, where, errors)
    for key in PERSONA_FM_SPEC:
        if key not in meta:
            errors.append(f"{where}: {key} is required")
    # A raw cap runs before anything walks the body: a file of repeated `<!--` with no `-->` must not
    # become a quadratic scan, and an oversized file is refused before it is parsed any further.
    if len(body.encode("utf-8")) > PERSONA_MAX_RAW_BYTES:
        errors.append(f"{where}: body is larger than {PERSONA_MAX_RAW_BYTES // 1024} KiB before HTML comments "
                      "are stripped")
        return None
    # Comments are stripped before the size, fence and prompt checks.
    body, unterminated = strip_html_comments(body)
    if unterminated:
        errors.append(f"{where}: HTML comment is not terminated")
    if len(body.encode("utf-8")) > PERSONA_MAX_BYTES:
        errors.append(f"{where}: body is larger than {PERSONA_MAX_BYTES // 1024} KiB (UTF-8)")
        return None             # an oversized body is not walked any further
    lines = body.splitlines()
    shown = [visible_form(ln) for ln in lines]      # what a reader sees: every check below looks at this, not at raw text
    if any("```" in v or "~~~" in v for v in shown):      # anywhere in a visible line (a quote or a list item too), as for backticks
        errors.append(f"{where}: the body must be prose (code fences are refused)")
    for head in map(line_head, lines):          # the body is data: it may not forge a delimiter or a section
        tag = next((t for t, form in _FORBIDDEN_HEADS if "".join(head.split()).startswith(form)), None)
        if head.startswith("====="):
            errors.append(f"{where}: a body line may not start with '=====' "
                          "(that delimiter belongs to the persona block)")
            break
        if tag is not None:
            errors.append(f"{where}: a body line may not open an engine section (found {tag!r})")
            break
    rest, section = split_anchor_section(body, where, errors)
    anchors = parse_anchor_table(section, where, errors) if section is not None else []
    if not has_visible_text(rest):    # checked after the anchor section is removed: a body may not be anchors only,
        errors.append(f"{where}: the body is empty")        # nor made of characters that render as nothing
    if _nerr(errors) > before:
        return None
    return Persona(path, meta["persona_id"].strip(), meta["npc_id"], meta["tier"], meta["version"].strip(),
                   meta["source"], meta["license"].strip(), re.sub(r"\n{3,}", "\n\n", rest).strip(), anchors, meta.get("period", ""))


def validate_rule(name: str, rule, where: str, errors: list[str]) -> dict | None:
    if not (isinstance(name, str) and NAME_RE.fullmatch(name)):
        errors.append(f"{where}: invalid flag name {_show(name)}")
        return None
    if not isinstance(rule, dict):
        errors.append(f"{where}.{name}: must be a mapping (write {{}} for an unconditional rule)")
        return None
    before = _nerr(errors)
    _unknown(rule, RULE_KEYS, f"{where}.{name}", errors)
    for k in ("requires_flags", "excludes_flags"):
        if k in rule and not _flag_ref_list(rule[k]):
            errors.append(f"{where}.{name}.{k}: must be a list of flag names or <zone_id>/<flag> references")
    if "requires_any_flags" in rule and not one_of_flags(rule["requires_any_flags"]):
        errors.append(f"{where}.{name}.requires_any_flags: {ONE_OF_RULE}")
    for k in ("phases", "npc_present"):
        if k in rule and not _name_list(rule[k]):
            errors.append(f"{where}.{name}.{k}: must be a list of names")
    if "trigger" in rule and not _text(rule["trigger"]):
        errors.append(f"{where}.{name}.trigger: must be text")
    if "scope" in rule and rule["scope"] not in RULE_SCOPES:
        errors.append(f"{where}.{name}.scope: must be player or world")
    return rule if _nerr(errors) == before else None


def parse_quest(path: Path, errors: list[str], root: Path | None, session: "ValidationSession") -> Quest | None:
    where = f"quests/{path.name}"
    before = _nerr(errors)
    text = read_text(path, where, errors, root=root, meter=session.meter)
    if text is None:
        return None
    meta, body = parse_frontmatter(text, where, errors, session)
    if meta is None:
        errors.append(f"{where}: quests need frontmatter (templates/quest.md)")
        return None
    check_fields(meta, QUEST_SPEC, where, errors)
    rules: dict[str, dict] = {}
    if "flag_rules" in meta:
        fr = meta["flag_rules"]
        if not isinstance(fr, dict):
            errors.append(f"{where}: flag_rules must be a mapping of flag name -> rule")
        else:
            for name, rule in fr.items():
                r = validate_rule(name, rule, f"{where} flag_rules", errors)
                if r is not None:
                    rules[name] = r
    said = meta.get("afterwards", {})
    if not isinstance(said, dict) or "afterwards" in meta and not said:
        errors.append(f"{where}: afterwards must map a flag of the quest to what is still to be seen once it is set")
        said = {}
    for flag, text in said.items():
        if not one_line(text, FINISHED_CHARS):
            errors.append(f"{where}: afterwards.{flag if isinstance(flag, str) else _show(flag)} {line_rule(FINISHED_CHARS)}")
    if _nerr(errors) > before:
        return None
    flags = list(dict.fromkeys(list(rules) + FLAG_SET_RE.findall(body)))
    for flag in said:
        if flag not in flags:
            errors.append(f"{where}: afterwards: {_show(flag)} is not a flag of this quest")
    return Quest(path, meta, body, flags, rules, tuple(meta.get("until_flags", ())), tuple(meta.get("during", ())),
                 {flag: text.strip() for flag, text in said.items()})


def _weathers(env: dict) -> set[str]:
    """The ids of the weathers that come by themselves in a zone."""
    atmosphere = env.get("atmosphere") if isinstance(env, dict) else None
    cycle = atmosphere.get("weather_cycle") if isinstance(atmosphere, dict) else None
    return {name for name in cycle if isinstance(name, str)} if isinstance(cycle, list) else set()


def _files(folder: Path, root: PackRoot, errors: list[str], meter: "Meter | None" = None) -> list[Path]:
    """The `*.md` files directly inside `folder` (a zone's npcs/, personas/ or quests/), sorted; a folder that is
    not there is no files. `root` is the trusted pack root, opened once: the folder is looked at, listed (see
    `scan_beneath`) and its entries checked through it, and every entry is charged to `meter`."""
    rel = root.parts(folder)
    if not lexists_beneath(root, rel):
        return []
    try:
        kind = kind_beneath(root, rel)
        link = kind == "link"
        bad = kind != "dir"
    except OSError as e:
        errors.append(f"{folder.name}/: cannot be inspected ({e.strerror or type(e).__name__})")
        return []
    if bad:
        errors.append(f"{folder.name}/: must be a real directory inside the pack root" + (" (symlinks are refused)" if link else ""))
        return []
    try:
        entries = scan_beneath(root, rel, meter)
    except OSError as e:
        errors.append(f"{folder.name}/: cannot be listed ({e.strerror or type(e).__name__})")
        return []
    out = []
    for name, _ in entries:
        p = folder / name
        if p.suffix != ".md":
            continue
        try:
            ok = safe_file(p, root)
        except OSError as e:
            errors.append(f"{folder.name}/{p.name}: cannot be inspected ({e.strerror or type(e).__name__})")
            continue
        if not ok:
            errors.append(f"{folder.name}/{p.name}: must be a regular file inside the pack root (symlinks are refused)")
            continue
        out.append(p)
    return out


class ValidationSession:
    """What the zones of one validation run share: the limits, the YAML meter (the YAML of every zone of an audit is
    charged to one budget) and the manifests that are already parsed.

    Every zone looks for its nearest world-pack.yaml, and in a pack that is usually the same file for
    all of them. It is parsed once; each zone gets the same parsed data and a replay of the same errors
    (so each zone still reports the manifest's problems, they are just not recomputed 500 times).
    """

    def __init__(self, limits: ValidationLimits | None = None):
        self.limits = limits
        self.meter = Meter(limits) if limits is not None else None
        self.parsed_manifests = 0
        self._manifests: dict[str, tuple[dict, list[str], int]] = {}
        self._items: dict[str, tuple] = {}
        self._pack_trades: dict[str, tuple] = {}

    def yaml(self, text: str, refuse_escaped_format: bool = False, nodes: int | None = None):
        """`load_yaml` under this run's limits, charged to this run's meter. `nodes`: how many this document may have, when it is not
        what any may."""
        limits = self.limits if nodes is None or self.limits is None else dataclasses.replace(self.limits, yaml_nodes=nodes)
        return load_yaml(text, limits, self.meter, refuse_escaped_format)

    def manifests(self) -> list[tuple[str, dict]]:
        """(path, parsed data) of every manifest this run parsed, in the order they were first parsed."""
        return [(key, data) for key, (data, _, _) in self._manifests.items()]

    def manifest(self, path: Path, errors: list[str], root: Path | None) -> dict:
        """The parsed manifest at `path`; its errors are added to `errors` exactly as parsing it would."""
        if str(path) not in self._manifests:
            self.parsed_manifests += 1
        return self._once(self._manifests, path, parse_manifest, "world-pack.yaml", errors, root)

    def items(self, path: Path, errors: list[str], root) -> tuple:
        """The items of `items.yaml` at `path` (`parse_items`), read once for all the zones as the manifest is."""
        return self._once(self._items, path, parse_items, ITEMS_FILE, errors, root)

    def pack_trades(self, path: Path, errors: list[str], root) -> tuple:
        """The trades of the pack's own file (`parse_pack_trades`), read once likewise."""
        return self._once(self._pack_trades, path, parse_pack_trades, TRADES_FILE, errors, root)

    def _once(self, kept: dict, path: Path, parse, label: str, errors: list[str], root):
        key = str(path)
        cached = kept.get(key)
        if cached is None:
            own: list[str] = Diagnostics(self.limits) if self.limits is not None else []
            with _file_scope(own, label):
                data = parse(path, own, root, self)
            cached = kept[key] = (data, list(own), _nerr(own))
        data, messages, total = cached
        if isinstance(errors, Diagnostics):
            errors.replay(messages, total)
        else:
            errors.extend(messages)
        return data


def load_zone_at(path: Path, boundary=None,
                 limits: ValidationLimits | None = None,
                 session: ValidationSession | None = None) -> Zone:
    """Load and fully validate the zone at `path` (the call the command line and an audit make; `load_zone` and
    `validate_zone` are the same with the zone named relative to its pack root). `boundary` is the trusted pack root
    (default: cwd): a path, opened here once for
    this zone, or a PackRoot that is open already. Either way every file and directory of the pack is looked at, listed
    and read through that one root descriptor (see `theseed.fs.PackRoot`), never resolved by name again.
    Zone.errors is empty only if everything matches the Seed formats.
    `limits` is optional (the command line passes the defaults): see ValidationLimits. `session` is what an
    audit shares between its zones (see ValidationSession); a single zone gets a session of its own."""
    pack = boundary if isinstance(boundary, PackRoot) else None
    if pack is not None:
        given, boundary = pack.given, pack.path
    else:
        raw_root = Path(boundary if boundary is not None else os.getcwd())
        given = single_root(raw_root if raw_root.is_absolute() else Path(os.getcwd()) / raw_root)   # no '..' collapsing yet
        boundary = Path(os.path.realpath(given))                                         # resolve in filesystem order
    raw_zone = single_root(Path(path) if Path(path).is_absolute() else Path(os.getcwd()) / Path(path))
    for prefix in (given, boundary):  # textual prefix (given or canonical spelling): rebase onto the real root
        if raw_zone.is_relative_to(prefix):
            suffix = raw_zone.parts[len(prefix.parts):]
            if ".." in suffix:
                raise SystemExit(f"zone path must not use '..' below the pack root: {safe_line(path)}")
            path = boundary.joinpath(*suffix)
            break
    else:
        raise SystemExit(f"zone {safe_line(raw_zone)} is outside the trusted pack root {safe_line(given)} (use --pack-root)")
    if pack is not None:
        return _load_zone(path, pack, limits, session)
    try:
        pack = PackRoot.open(given)
    except OSError:
        raise SystemExit(f"zone directory not found: {safe_line(path)}") from None
    with pack:
        return _load_zone(path, pack, limits, session)


def _bag_file(path: Path, pack: PackRoot, errors: list[str]) -> bool:
    """An unknown trade cannot count as an absent one when catching up a save."""
    try:
        return kind_beneath(pack, pack.parts(path)) is not None
    except OSError as failure:
        errors.append(f"{path.name}: cannot be checked ({failure.strerror or type(failure).__name__})")
        return False


def _load_zone(path: Path, pack: PackRoot, limits: ValidationLimits | None,
               session: ValidationSession | None) -> Zone:
    """`load_zone` once the zone path is known to lie below the open pack root `pack`."""
    check_chain(path, pack)              # a link on the way is named as one; the look below never resolves it
    if not is_dir_beneath(pack, pack.parts(path)):
        raise SystemExit(f"zone directory not found: {safe_line(path)}")
    session = session if session is not None else ValidationSession(limits)
    meter = session.meter
    errors: list[str] = Diagnostics(limits) if limits is not None else []
    mdir = find_manifest(path, pack)
    if mdir is not None and is_link_beneath(pack, pack.parts(mdir / "world-pack.yaml")):
        errors.append("world-pack.yaml: symlinks are refused")
    root = mdir or path
    world: dict = {}
    readme_meta, readme_body = {}, ""
    env, primary, extra = {}, [], []
    npcs: list[Npc] = []
    personas: list[Persona] = []
    quests: list[Quest] = []
    routine, chimes, notes = (), None, []
    special, weather_days, spots, events = {}, (), {}, []
    foes, hero, wakes = (), None, ""
    items, trades, of_the_pack = None, (), ()
    trades_known = True
    stopped = False
    try:
        if mdir is None:
            errors.append("world-pack.yaml: not found between the zone and the pack root")
        elif not safe_file(mdir / "world-pack.yaml", pack):
            errors.append("world-pack.yaml: must be a regular file")
        else:
            world = session.manifest(mdir / "world-pack.yaml", errors, pack)
        if lexists_beneath(pack, pack.parts(path / "README.md")):
            if safe_file(path / "README.md", pack):
                with _file_scope(errors, "README.md"):
                    text = read_text(path / "README.md", "README.md", errors, root=pack, meter=session.meter)
                    if text is not None:
                        m, readme_body = parse_frontmatter(text, "README.md", errors, session)
                        readme_meta = m or {}
                        check_fields(readme_meta, ZONE_README_SPEC, "README.md", errors)
            else:
                errors.append("README.md: must be a regular file inside the pack root (symlinks are refused)")
        if not safe_file(path / "environment.yaml", pack):
            errors.append("environment.yaml: missing, or not a regular file inside the pack root")
        else:
            with _file_scope(errors, "environment.yaml"):
                env, primary, extra = parse_environment(path / "environment.yaml", errors, pack, session)
        for folder, parse, found in (("npcs", parse_npc, npcs), ("personas", parse_persona, personas),
                                     ("quests", parse_quest, quests)):
            with _file_scope(errors, f"{folder}/"):
                files = _files(path / folder, pack, errors, session.meter)
            for p in files:
                with _file_scope(errors, f"{folder}/{p.name}"):
                    if (item := parse(p, errors, pack, session)):
                        found.append(item)
        with _file_scope(errors, "environment.yaml"):
            special, weather_days = parse_weather(env, errors, _weathers(env))
        has_routine, has_chimes = lexists_beneath(pack, pack.parts(path / ROUTINE_FILE)), "chimes" in env
        written, notes = event_files(path / EVENTS_DIR, pack, limits)
        if len(written) > MAX_EVENTS:
            errors.append(f"{EVENTS_DIR}/: {len(written)} events; a zone has at most {MAX_EVENTS}")
            written = []
        has_foes = lexists_beneath(pack, pack.parts(path / FOES_FILE))
        if has_routine or has_chimes or written or has_foes:
            from .places import extract_places            # (a reader of Markdown: only who has one of these needs it here)
            places = extract_places(readme_body)
        if has_chimes:
            with _file_scope(errors, "environment.yaml"):
                chimes = parse_chimes(env["chimes"], errors, primary, places)
        if has_routine:
            with _file_scope(errors, ROUTINE_FILE):
                routine, more, spots = parse_routine(path / ROUTINE_FILE, errors, pack, session, primary, places, {*_weathers(env), *special})
            notes = [*notes, *more]
        if has_foes:
            with _file_scope(errors, FOES_FILE):
                foe_places = {**{name: name for name in (*places, *spots.values())}, **spots}
                foes, hero, wakes, more = parse_foes(path / FOES_FILE, errors, pack, session, primary, foe_places,
                                                     {group.id for group in routine if group.npc_id is None})
            notes = [*notes, *more]
        about = {"routine": {group.id: group.name for group in routine}, "npcs": {npc.id for npc in npcs},
                 "bells": {bell.id for bell in chimes.bells} if chimes is not None else set(), "every_min": chimes.every_min if chimes is not None else 0,
                 "weathers": {*_weathers(env), *special}}
        for p in written:
            with _file_scope(errors, f"{EVENTS_DIR}/{p.name}"):
                event = parse_event(p, errors, pack, session, primary, {**{name: name for name in places}, **spots}, about)
            if event is not None:
                events.append(event)
        if mdir is not None and _bag_file(mdir / ITEMS_FILE, pack, errors):
            items, more = session.items(mdir / ITEMS_FILE, errors, pack)
            notes = [*notes, *more]
        if _bag_file(path / TRADES_FILE, pack, errors):
            with _file_scope(errors, TRADES_FILE):
                trades, more = parse_trades(path / TRADES_FILE, errors, pack, session)
            trades_known = not more
            if items is not None:                 # (in a pack that counts nothing a file of theirs is nobody's business)
                notes = [*notes, *more]
        if mdir is not None and mdir != path and _bag_file(mdir / TRADES_FILE, pack, errors):       # (a pack of one zone has one file)
            of_the_pack, more = session.pack_trades(mdir / TRADES_FILE, errors, pack)
            trades_known = trades_known and not more
            trades = in_zone(trades, of_the_pack, env.get("zone_id") or readme_meta.get("zone_id"))
            if items is not None:
                notes = [*notes, *more]
    except BudgetSpent as spent:
        # The YAML of this validation (or of the whole audit it belongs to) is more than the budget
        # allows: what is left is not parsed and the cross-file analysis, which would be running on
        # half a zone, is skipped. One bounded error says so.
        stopped = True
        errors.append(str(spent))
    zone = Zone(path, root, world, readme_meta, readme_body, env, npcs, quests, errors,
                [p for p in personas if not p.period], stopped, list(notes), routine=routine, chimes=chimes, special_weather=special, weather_days=weather_days, events=tuple(events),
                period_personas=[p for p in personas if p.period], foes=foes, hero=hero, wakes=wakes, items=items, trades=trades, pack_trades=of_the_pack,
                trades_known=trades_known)
    zone._primary, zone._extra = primary, extra  # type: ignore[attr-defined]
    if not stopped:
        from .analysis import cross_validate      # (it reads READMEs, and their Markdown: `parse_manifest` alone needs none of it)
        cross_validate(zone, limits)
    return zone


def _unreadable(path: Path, message: str) -> Zone:
    """A zone that could not be read at all: no data, one error."""
    zone = Zone(path, path, {}, {}, "", {}, [], [], [message])
    zone._primary, zone._extra = [], []  # type: ignore[attr-defined]
    return zone


def validate_zone(root, zone_rel: str = ".", *, limits: ValidationLimits | None = ValidationLimits(),
                  session: ValidationSession | None = None) -> ValidationResult:
    """Validate the zone `zone_rel` (a `/`-separated path below the pack root, `.` for the root itself) without raising.
    `root` is a PackRoot, or a path that is opened for this call. The result says whether the zone matches the Seed
    formats and holds the zone as far as it could be read; a zone path that is not a plain directory below the root is a
    result with that one error. `limits` defaults to the budgets the command line uses; None means no budgets."""
    owned = None
    if not isinstance(root, PackRoot):
        try:
            root = owned = PackRoot.open(root)
        except OSError as exc:
            where = Path(os.fspath(root))
            return ValidationResult(_unreadable(where, f"pack root {safe_line(where)} cannot be opened "
                                                       f"({exc.strerror or type(exc).__name__})"))
    try:
        try:
            parts = _plain_parts(zone_rel)
        except OSError:
            return ValidationResult(_unreadable(root.path, "zone path must be a plain path below the pack root: "
                                                           f"{safe_line(zone_rel)}"))
        path = root.path.joinpath(*parts)
        try:
            zone = load_zone_at(path, root, limits, session)
        except SystemExit as exc:          # the zone path itself is unusable: not found, or a link on the way
            zone = _unreadable(path, str(exc))
        return ValidationResult(zone)
    finally:
        if owned is not None:
            owned.close()


def load_zone(root, zone_rel: str = ".", *, limits: ValidationLimits | None = ValidationLimits(),
              session: ValidationSession | None = None) -> Zone:
    """The zone `zone_rel` below the pack root `root`, fully validated (see `validate_zone`). A zone that does not match
    the Seed formats raises PackError, which holds every error that was kept and how many were found."""
    result = validate_zone(root, zone_rel, limits=limits, session=session)
    if not result.ok:
        raise PackError(result.errors, result.error_total)
    return result.zone
