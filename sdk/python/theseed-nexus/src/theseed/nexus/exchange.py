"""Export and import: an avatar leaves one world as a signed packet and enters another through its profile.

    world = world_from_manifest(manifest)                              # a world pack's world-pack.yaml, parsed
    packet = export_avatar(character, world, key, target_world="mistweir-example", ledger=ledger)   # signed v2 packet
    report = verify_packet(packet, trust)                              # who signed it, and that it is intact
    result = import_avatar(packet, target_world, trust, ledger, deployment_id="mw-main")   # .character, .report

`character` is the avatar as the player layer of a save holds it (a dict, read, never changed):

    avatar_id, display_name, titles
    appearance: {height_cm, proportions: {name: ratio}, appearance_ref}
    appearance_original: {height_cm, proportions: {...}}   # what a world clamped, kept so the next world sees the original
    skills: {local skill: proficiency}                      # this world's own skills
    suspended_skills: {domain: proficiency}                 # domains this world holds suspended (kept whole)
    home: {...}                                             # the sealed home block it arrived with, carried as it is
    imported_as_visitor: true                               # a copy of an avatar of this deployment, imported as a
                                                            # visitor (`as_visitor`): it never seals a home snapshot

Any other key (currency, inventory, quest state...) is never read: it stays in this world, and the packet names where
(`origin_vault_ref`). `import_avatar` returns a character of the same shape for the target world.

The rules:
- Skills cross as canonical domains (`domains.yaml`). Leaving, a local skill becomes its domain at its own value (no
  ratio is undone: that would inflate); entering, a domain becomes the target's local skill at `ratio`, rounded half
  up, capped at the profile's cap. A domain the target suspends (its profile, or magic in a `magic_system: none` world),
  maps to nothing, or does not know is kept whole in `suspended_skills`, never dropped.
- Appearance crosses as it is; a value outside the target's range is clamped into it and the original kept
  (`appearance_original`, and in the report), and the next export sends the original.
- A packet is for one world: `target.world_id` (and, when the exporter names it, `target.deployment_id`), inside what
  the signature covers. Another world, or another deployment than the one named, refuses it (`wrong_target`), so one
  packet cannot put the avatar into several worlds whose ledgers do not know of each other. It expires: `expires_at` is
  required, `DEFAULT_LIFETIME` after the export unless asked otherwise, `MAX_LIFETIME` at most.
- The home block: when an avatar leaves the deployment that is its home (it carries no home block: an avatar at
  home never does, a restore takes it off), that deployment seals (signs) a snapshot of its native skills and
  suspended domains with its vault reference, and records it in its own ledger (`home_sealed`): a later export of the same avatar records a newer
  snapshot, which supersedes every older one. Other worlds, and other deployments of the same world, carry the block
  unread (they never seal over it). So does this deployment for a character that carries its own home block (a copy
  imported as a visitor, `imported_as_visitor`, or one whose snapshot was restored or released since): it leaves as a
  visitor with that block, which can never be restored again, and the avatar this deployment keeps is not marked
  away. Back home, the snapshot is restored (skills and suspended domains as they were when it left) instead of
  converting the domains only when the home world's trust list accepts the seal for that world id, the importing
  deployment is the one that sealed it (`deployment_id`, when given: a ledger several deployments share holds the
  others' snapshots too), and the ledger's latest record for the avatar is that very snapshot, sealed by the same
  deployment and key at the same time, and not yet restored; restoring records it, so it is used once. An older snapshot, one this ledger never sealed, or one
  already restored is not used: playing an older packet cannot roll the avatar back. Such a packet of an avatar whose
  home is this deployment is refused (`home_not_restorable`): imported, it would replace the avatar this world keeps
  with an older or unchecked copy. The operator may import it as a visitor instead (`as_visitor`: the domains are
  converted, the report says why; the character is marked `imported_as_visitor`). An avatar whose home is another
  deployment of this world is a visitor here. Every import names its deployment (`deployment_id`, required: the id
  this deployment's key was made for), so whether a home block is this deployment's is never guessed from a ledger.
- Away: from a signed export from its home until that snapshot is restored there, or the home's operator releases it
  (`release_avatar`: the snapshot is given up, never restored), the avatar is away (`is_away`, `away_status`) and its
  home refuses to export it again (`ExportRefused`, reason `away`), so it never has two snapshots out at once. An
  export given a ledger checks this whatever home block the character carries. A visiting avatar a deployment exported
  with its ledger is recorded as gone (`visitor_departed`): that deployment refuses to export it again (`departed`)
  until it is imported there again, so one visit does not send out several copies. A visit is one deployment's: every
  import records the deployment that took the avatar in, and another deployment's import (the next stop of the same
  trip, on a ledger they share) never ends this one's departure; the next stop may send it on. Another deployment
  sharing the ledger may still send on a visitor that carries the very snapshot the avatar is away with (a signed
  export only).
  A release (`release_avatar`, which names the deployment) undoes only a record that deployment wrote: the snapshot
  it sealed, or the departure it recorded; when both are pending, the packet id says which.
- A visitor an import returns can always leave again: one the next export would refuse (more suspended domains than
  a packet holds, say) is refused (`unexportable`), nothing recorded; so is an export of such a character. An avatar
  restored at home is never refused for that (it is home): the report warns (`report["warnings"]`), and its next
  export is refused (`unexportable`) until the home's profile or the avatar's skills change.
- Progress comes home: restored, each native skill takes max(its sealed value, `returned_value` of its domain as the
  packet carries it back: times the home profile's ratio, rounded half up, at most the cap). The home profile may close
  a domain to it (`returns: false`); a domain suspended at home, or carried back suspended, keeps its sealed value. The
  world that signed the packet coming home computed that progress: a home that trusts a key takes what the key's
  world says the avatar learned, within its own profile's ratios and cap. The report lists, for every skill, the
  snapshot, the converted and the adopted value (`report["returned"]`).
- New skills come home only between partners: a domain the avatar took up away and has no native skill for is added
  (times the home ratio, rounded half up, at most the cap) only when the home world declares the world that signed the
  packet a partner (`nexus_compatibility.partners`) and that world declares the home world a partner inside the
  signed packet (`origin.partners`, which the exporter takes from its own world pack). Otherwise, and for a domain the
  home profile suspends, does not know, does not map or closes (`returns: false`), or one past what a packet carries,
  it is listed in `not_taken` with the reason; so is a domain carried back suspended (not a native skill's).
- Refused: a packet outside the schema, damaged (integrity), unsigned (unless `allow_unsigned`: development only), signed
  by a key not on the trust list or not for its world id, with a signature that does not match, for another world or
  deployment, expired, exported in the future, already imported (its packet_id or its nonce in the ledger, among the
  packets of the same origin world and deployment: another origin cannot use up an id it saw), or into a world that
  takes no avatars in.
- The ledger forgets what can no longer matter (`split_entries`): an import whose packet expired more than
  `PRUNE_GRACE` ago (that packet is refused as expired anyway), a home record a newer one of the same avatar
  superseded, and a departure a newer arrival or departure of the same avatar at the same deployment superseded (each
  deployment that sent an avatar on keeps its own). What it forgets of the snapshots (superseded seals, restores and
  releases) and of the departures goes to its archive, which is never read again: the latest home record of each
  avatar decides everything, so the ledger grows with the avatars that ever left, not with their trips.
- The ledger format is strict and starts with the first release of v2 (`RECORD_FIELDS`): a ledger holding any line
  that is not exactly a record this version writes (a field missing, of another type or unknown, an `event` this
  version does not know) is refused whole (`check_record`, NexusError), never read in part, skipped or guessed at.
"""

from __future__ import annotations

import base64
import contextlib
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Context, Decimal, DivisionByZero, InvalidOperation, Overflow
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol

from theseed.core.text import bounded_repr, describe_names, safe_line

from .canonical import CanonicalError, normalise
from .packet import (AVATAR_ID_RE, DISPLAY_NAME_MAX, EARLIEST, ID_RE, LATEST, LOCAL_SKILL_RE, MAX_DOMAINS,
                     MAX_LIFETIME, MAX_NATIVE, MAX_PARTNERS,
                     MAX_REF_CHARS, MAX_TITLE_CHARS, MAX_TITLES, NATIVE_RANGE, SCHEMA_V1, SCHEMA_V2,
                     SKILL_RANGE, DOMAIN_RE, PacketError, _clean_text, _int_map, check_appearance, check_home,
                     check_packet_v2, integrity_of, legacy_view, parse_time, utc_text)
from .profiles import Profile, ProfileError, load_profile
from .trust import (DeploymentKey, TrustList, TrustRefused, seal_home, sign_packet, verify_home_seal,
                    verify_packet_signature)

FUTURE_SKEW = timedelta(minutes=5)
DEFAULT_LIFETIME = timedelta(days=7)          # a packet's expires_at, unless the exporter asks for another
PRUNE_GRACE = timedelta(days=1)               # how long after its packet expired an import is still remembered
CHARACTER_KEYS = {"avatar_id", "display_name", "titles", "appearance", "appearance_original", "skills",
                  "suspended_skills", "home", "imported_as_visitor"}
# How many suspended domains an export reads before it refuses the character as `unexportable` (more than a packet
# carries) rather than as malformed: any count past `MAX_DOMAINS` is refused, this only bounds what is read.
EXPORT_SUSPENDED_LIMIT = MAX_DOMAINS + MAX_NATIVE
VISITOR_COPY = "imported_as_visitor"         # the mark an `as_visitor` import puts on the character it returns
NOT_TRANSFERRED = ["currency", "world_exclusive_items"]
# Every ratio is computed in this context, never the caller's (`decimal.getcontext()` is theirs to change): 28 digits
# hold any value times any ratio exactly, and an impossible operation raises instead of rounding quietly.
DECIMAL_CONTEXT = Context(prec=28, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow])


class NexusError(ValueError):
    """An export or import that cannot be made (bad input, a world that takes no avatars...); exit status 2."""


class ImportRefused(NexusError):
    """A packet the target refuses to trust or take: `reason` is a short code (exit status 1)."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class ExportRefused(NexusError):
    """An export the home world refuses: `reason` is a short code (exit status 1). `away`: the avatar left with a
    snapshot that has not come back, so it cannot leave again until it returns or the operator releases it."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class World:
    """What Nexus needs of a world pack: its id, its profile, its magic rule, and whether avatars may come and go."""

    world_id: str
    profile: Profile
    magic_none: bool = False
    accepts_inbound: bool = True
    exports_outbound: bool = True
    partners: frozenset[str] = frozenset()    # the worlds it declares partners: new skills come home from them

    def extra_suspended_categories(self) -> frozenset[str]:
        return frozenset({"magic"}) if self.magic_none else frozenset()


def world_from_manifest(manifest: Any, profiles_dir: Path | None = None) -> World:
    """The World of a parsed world-pack.yaml: its `nexus_compatibility.conversion_profile` loaded (ProfileError when it
    cannot be), or NexusError for a manifest without what Nexus needs."""
    if not isinstance(manifest, dict):
        raise NexusError("world-pack.yaml must be a mapping")
    world_id = manifest.get("world_id")
    if not isinstance(world_id, str) or not ID_RE.match(world_id):
        raise NexusError("world-pack.yaml: world_id must match [a-z0-9][a-z0-9_.-]{0,63} to exchange avatars")
    nexus = manifest.get("nexus_compatibility")
    if not isinstance(nexus, dict) or "conversion_profile" not in nexus:
        raise NexusError("world-pack.yaml: nexus_compatibility.conversion_profile is required to exchange avatars")
    partners = check_partners(nexus.get("partners", []), world_id, "world-pack.yaml: nexus_compatibility.partners")
    profile = load_profile(nexus["conversion_profile"], profiles_dir)
    ruleset = manifest.get("ruleset") if isinstance(manifest.get("ruleset"), dict) else {}
    return World(world_id, profile, ruleset.get("magic_system") == "none",
                 nexus.get("accepts_inbound_avatars") is not False, nexus.get("exports_outbound_avatars") is not False,
                 frozenset(partners))


def check_partners(value: Any, world_id: str, where: str) -> list[str]:
    """A world's partner declaration: a list of at most `MAX_PARTNERS` other world ids, none twice (NexusError)."""
    if not isinstance(value, list) or len(value) > MAX_PARTNERS:
        raise NexusError(f"{where} must be a list of at most {MAX_PARTNERS} world ids")
    for item in value:
        if not isinstance(item, str) or not ID_RE.match(item):
            raise NexusError(f"{where}: every entry must match [a-z0-9][a-z0-9_.-]{{0,63}}")
    if len(set(value)) != len(value):
        raise NexusError(f"{where} names a world twice")
    if world_id in value:
        raise NexusError(f"{where} names the world itself ({world_id})")
    return list(value)


# ------------------------------------------------------------------------------------------------ the import ledger

class Ledger(Protocol):
    """Where a deployment remembers what it imported (packet ids, nonces, restored home snapshots), the home snapshots
    it sealed and the visitors it sent on. `seen`, `seen_from`, `latest_home`, `presence`, `prune` and `record`
    are used inside `transaction()`, which makes them one atomic step against every other import or export of the same
    ledger. `seen_from(kind, origin_world, origin_deployment, value)` looks a packet id or a nonce up among the imports
    of packets from that origin only: a replay comes from the origin that signed it, and another origin cannot use an
    id up before the packet that carries it arrives. `presence(avatar_id)` gives, for every deployment that recorded
    a visitor's arrival (an import) or departure of the avatar, the latest such record, by the id of the deployment
    that wrote it (`deployment_id`): a visit is one deployment's, and another deployment's import of the visitor never
    ends a departure this one recorded. Every record a ledger reads is checked (`check_record`): one that is not
    exactly a record this version writes (an unreleased development version's departure without its
    `deployment_id`, a newer version's kind of record, say) refuses the whole ledger (NexusError).
    `transaction(create=False)` (a query: `away_status`, `release_avatar`) never makes the ledger: one that is not
    there is an error, not an empty ledger, so a mistyped path is never taken for "not away". A ledger that can refuse
    a write it has room for no more (`store.FileLedger`: a file past the size it may be read at) may also define
    `room_for(entry)`, raising NexusError when `record(entry)` would be refused: an import asks it before it delivers
    the character, so a character is never handed over for a record that is then refused. It is optional."""

    def transaction(self, *, create: bool = True) -> contextlib.AbstractContextManager[Any]: ...
    def seen(self, kind: str, value: str) -> bool: ...
    def seen_from(self, kind: str, origin_world: str, origin_deployment: str, value: str) -> bool: ...
    def latest_home(self, avatar_id: str) -> dict | None: ...
    def presence(self, avatar_id: str) -> dict[str, dict]: ...
    def prune(self, moment: datetime) -> None: ...
    def record(self, entry: dict) -> None: ...


SEEN_KEYS = ("packet_id", "nonce", "legacy_integrity")
SEEN_FROM_KEYS = ("packet_id", "nonce")          # looked up per origin (world, deployment): `seen_from`
HOME_EVENTS = ("home_sealed", "home_released")
DEPARTED = "visitor_departed"
VISITOR_RELEASED = "visitor_released"
EVENTS = (*HOME_EVENTS, DEPARTED, VISITOR_RELEASED)
# The three kinds of import record (they carry no `event`): a v2 packet's, a v2 packet's that restored the avatar's
# home snapshot, and a v1 packet's (development mode). `record_kind` tells them apart.
IMPORTED, RESTORED, IMPORTED_V1 = "an import", "a restore", "a v1 import"
IMPORTS = (IMPORTED, RESTORED, IMPORTED_V1)
TEXT, TIME = "text", "a UTC time"                # what a field holds: any text, or a time as `utc_text` writes it

_HOME_FIELDS = {"avatar_id": TEXT, "deployment_id": TEXT, "snapshot_id": TEXT, "sealed_at": TIME, "key_id": TEXT,
                "exported_packet_id": TEXT, "target_world": TEXT, "expires_at": TIME}
_IMPORT_FIELDS = {"imported_at": TIME, "avatar_id": TEXT, "deployment_id": TEXT, "origin_world": TEXT, "trust": TEXT}
_V2_IMPORT_FIELDS = {**_IMPORT_FIELDS, "packet_id": TEXT, "nonce": TEXT, "origin_deployment": TEXT, "expires_at": TIME}
# Every kind of record this version writes, and every field of it, with what the field holds: the whole of the
# ledger format, which starts with the first release of v2. A record is read only when it is one of these exactly
# (`check_record`): every field there, of its type, and no other; anything else refuses the whole ledger.
RECORD_FIELDS: dict[str, dict[str, str]] = {
    "home_sealed": {"event": TEXT, "recorded_at": TIME, **_HOME_FIELDS},
    "home_released": {"event": TEXT, "released_at": TIME, **_HOME_FIELDS},
    DEPARTED: {"event": TEXT, "departed_at": TIME, "avatar_id": TEXT, "deployment_id": TEXT,
               "exported_packet_id": TEXT, "target_world": TEXT, "expires_at": TIME, "home_world": TEXT,
               "home_deployment": TEXT},
    VISITOR_RELEASED: {"event": TEXT, "released_at": TIME, "avatar_id": TEXT, "deployment_id": TEXT,
                       "departed_at": TIME, "exported_packet_id": TEXT, "target_world": TEXT, "expires_at": TIME},
    IMPORTED: _V2_IMPORT_FIELDS,
    RESTORED: {**_V2_IMPORT_FIELDS, "home_snapshot_id": TEXT, "origin_key_id": TEXT, "home_sealed_at": TIME,
               "home_deployment_id": TEXT},
    IMPORTED_V1: {**_IMPORT_FIELDS, "legacy_integrity": TEXT},
}
# The trust an import of each kind records (`Verified.trust`): a restore is always of a signed packet.
TRUST_LEVELS = {IMPORTED: ("signed", "unsigned (development mode)"), RESTORED: ("signed",),
                IMPORTED_V1: ("legacy v1 (development mode)",)}

_DEVELOPMENT = ("this version reads only the records it writes, whole. An unreleased development version of Nexus v2 "
                "wrote such records (the ledger format starts with the first release of v2): if one wrote this "
                "ledger, delete it (and its archive) and start a new one. If this deployment's own ledger was edited "
                "or damaged instead, do not delete it (a packet it took could then be taken once more, and an avatar "
                "away would no longer be): put that line back as it was. Nothing is taken from this ledger until then")
_NEWER = ("a newer version of Nexus may have written this ledger: open it with the same version or a newer one. "
          "Nothing is taken from it with this version")


def record_kind(entry: dict) -> str:
    """The kind of a record `check_record` passed: its `event`, or which import it is (a v1 packet's carries the v1
    digest, a restore the home snapshot's id)."""
    if "event" in entry:
        return entry["event"]
    if "legacy_integrity" in entry:
        return IMPORTED_V1
    return RESTORED if "home_snapshot_id" in entry else IMPORTED


def _record_problem(entry: Any) -> tuple[str, str] | None:
    """What makes `entry` a record this version does not read, and what the operator does about it; None when it is
    one of `RECORD_FIELDS` exactly."""
    if not isinstance(entry, dict):
        return "is not a record (a JSON object)", "the ledger is damaged there: put that line back as it was. " \
                                                  "Nothing is taken from this ledger until then"
    if "event" in entry:
        event = entry["event"]
        if not isinstance(event, str) or event not in EVENTS:
            shown = safe_line(bounded_repr(event, 40)) if isinstance(event, str) else "an event that is not text"
            return f"is a kind of record this version does not know ({shown})", _NEWER
    kind = record_kind(entry)
    fields = RECORD_FIELDS[kind]
    unknown = [name for name in entry if name not in fields]
    if unknown:
        return (f"({kind}) holds what this version never writes into it ({safe_line(describe_names(unknown))})",
                f"{_NEWER}. If no newer version wrote it: {_DEVELOPMENT}")
    missing = [name for name in fields if name not in entry]
    if missing:
        return f"({kind}) has no {', '.join(missing)}", _DEVELOPMENT
    for name, holds in fields.items():
        value = entry[name]
        if not isinstance(value, str):
            return f"({kind}) has a field {name} that is not text", _DEVELOPMENT
        if holds == TIME:
            try:
                parse_time(value, name)
            except PacketError:
                return f"({kind}) has a field {name} that is not a UTC time (YYYY-MM-DDTHH:MM:SSZ)", _DEVELOPMENT
    if kind in TRUST_LEVELS and entry["trust"] not in TRUST_LEVELS[kind]:
        return f"({kind}) has a trust {kind} never records", _DEVELOPMENT
    return None


def check_record(entry: Any, where: str) -> None:
    """NexusError when `entry`, the record of a ledger at `where` ("line 3", for the message), is not one this version
    writes, exactly (`RECORD_FIELDS`): a line that is not an object, an `event` this version does not know (a newer
    version may have written it), a field this version never writes into that kind of record, or one it writes that
    is not there, or not of its type (text, a UTC time; an import's `trust` one of `TRUST_LEVELS`). Such a record is
    never guessed at, skipped or kept unread: the whole ledger is refused, in one line that names `where`, says what
    is wrong (by the names of the fields, never their values) and what to do."""
    problem = _record_problem(entry)
    if problem is not None:
        what, todo = problem
        raise NexusError(f"the ledger's {where} {what}: {todo}")


def _checked_for_writing(entry: dict) -> dict:
    """`entry`, about to be recorded, when this version can read it back (`check_record`); a NexusError otherwise, and
    nothing is recorded: a ledger never holds a record its own version would refuse."""
    problem = _record_problem(entry)
    if problem is not None:
        raise NexusError(f"a record about to be written {problem[0]}, which this version could not read back: "
                         "nothing is recorded")
    return entry


def _home_event(entry: dict) -> bool:
    """A record (checked) that says what became of an avatar's home snapshot: sealed here, restored here, or released
    here."""
    return record_kind(entry) in (*HOME_EVENTS, RESTORED)


def _presence_event(entry: dict) -> bool:
    """A record (checked) that says whether a visiting avatar is here: a visitor's import (it arrived),
    `visitor_departed`, or `visitor_released` (the operator undid a departure). An import that restored a home
    snapshot is not one: it is the avatar the home keeps coming back, and a copy of it that left as a visitor
    (`imported_as_visitor`) has not."""
    return record_kind(entry) in (DEPARTED, VISITOR_RELEASED, IMPORTED, IMPORTED_V1)


def _away(latest: dict | None) -> dict | None:
    """The `home_sealed` record that makes an avatar away (its latest home event, neither restored nor released)."""
    return latest if latest is not None and record_kind(latest) == "home_sealed" else None


def _carries_away_snapshot(away: dict, home: dict | None, world_id: str, deployment: str, sealed_here: bool,
                           signed: bool) -> bool:
    """Whether an export may go ahead although the ledger says the avatar is away: only when the ledger is shared by
    several deployments of a world, the avatar is away from another one of them, the character carries the very
    snapshot it is away with (a visitor on its way, which the deployment that sealed it may still restore), and the
    export is signed (an unsigned one has no deployment: it is never another one). Away from this deployment, unsigned,
    or carrying anything else (no block, another snapshot, a block of another world), it is refused."""
    return (signed and not sealed_here and home is not None and home["world_id"] == world_id
            and away["deployment_id"] != deployment
            and all(home.get(k) == away[k] for k in ("snapshot_id", "deployment_id", "sealed_at", "key_id")))


def _departed(latest: dict | None) -> dict | None:
    """`latest` (a deployment's latest presence record of an avatar) when it is a `visitor_departed` record: that
    visitor left that deployment and was not imported there again."""
    return latest if latest is not None and record_kind(latest) == DEPARTED else None


def _departures(presence: dict[str, dict], deployment: str | None) -> list[dict]:
    """The departures that keep `deployment` from exporting a visitor (`presence`: `Ledger.presence`): the one it
    recorded itself, unless the visitor was imported there since. With `deployment` None (an unsigned export, which
    names no deployment), every deployment's."""
    latest = list(presence.values()) if deployment is None else [presence.get(deployment)]
    return [record for record in map(_departed, latest) if record is not None]


def _expired_long_ago(entry: dict, moment: datetime) -> bool:
    """Whether the packet of an import (checked) expired more than `PRUNE_GRACE` before `moment`. A v1 import
    (development mode) carries no expiry: never."""
    if record_kind(entry) == IMPORTED_V1:
        return False
    return parse_time(entry["expires_at"], "expires_at") + PRUNE_GRACE < moment


def split_entries(entries: list[dict], moment: datetime) -> tuple[list[dict], list[dict]]:
    """`entries` split into what still decides something at `moment` (kept) and the records of snapshots and
    departures that no longer do (archived: never read again, kept as evidence of who used or gave up each snapshot).
    An import whose packet expired more than `PRUNE_GRACE` ago is dropped outright (verify refuses that packet as
    expired before the ledger is looked at).

    - The latest home event of every avatar is kept, whatever it is: a restored snapshot stays restored, the newest
      sealed one stays the only one restorable, and the avatar stays known as this deployment's own.
    - A home event a newer one of the same avatar superseded no longer decides anything (only the latest is ever
      compared): a seal or a release goes to the archive at once; a restore once its packet expired long ago (until
      then its packet id and nonce still refuse a replay).
    - The latest presence event of every avatar at every deployment (the one that wrote it) is kept when it is a
      departure; a departure superseded at its deployment, and every release of one (which says no more than no
      record would), is archived.
    - An import whose packet expired more than `PRUNE_GRACE` ago is dropped (a restore archived), unless it is its
      avatar's latest home event; a v1 import (development mode) carries no expiry and is kept.

    So the ledger holds one home record per avatar that ever left, one departure per avatar and deployment that sent
    it on (its latest), plus the imports of the last month. Every entry is checked first (`check_record`): one this
    version does not write, exactly, refuses them all, and nothing is split."""
    for number, entry in enumerate(entries, 1):
        check_record(entry, f"record {number}")
    return _split_checked(entries, moment)


def _split_checked(entries: list[dict], moment: datetime) -> tuple[list[dict], list[dict]]:
    """`split_entries` of entries `check_record` passed already (a ledger's, checked as it was read): each record is
    checked once a transaction, not once for every step that reads it."""
    latest_home: dict[str, int] = {}
    latest_presence: dict[tuple[str, str], int] = {}
    for number, entry in enumerate(entries):
        if _home_event(entry):
            latest_home[entry["avatar_id"]] = number
        if _presence_event(entry):
            latest_presence[(entry["avatar_id"], entry["deployment_id"])] = number
    keep_home, keep_presence = set(latest_home.values()), set(latest_presence.values())
    kept: list[dict] = []
    archived: list[dict] = []
    for number, entry in enumerate(entries):
        kind = record_kind(entry)
        if number in keep_home:
            kept.append(entry)
        elif kind == DEPARTED:
            (kept if number in keep_presence else archived).append(entry)
        elif kind == VISITOR_RELEASED:                    # it only says "not departed", as no record does
            archived.append(entry)
        elif kind in HOME_EVENTS:
            archived.append(entry)
        elif _expired_long_ago(entry, moment):            # an import
            if kind == RESTORED:
                archived.append(entry)
        else:
            kept.append(entry)
    return kept, archived


def prune_entries(entries: list[dict], moment: datetime) -> list[dict]:
    """What `split_entries` keeps."""
    return split_entries(entries, moment)[0]


class LedgerIndex:
    """The entries of a ledger, indexed: `seen` looks a packet id, a nonce or a v1 digest up in a set,
    `latest_home` gives an avatar's latest home event (`home_sealed`, `home_released`, or an import that restored a
    snapshot), `presence` its latest visitor import, `visitor_departed` or `visitor_released` at each deployment (by
    the `deployment_id` of the record), and `seen_from` looks a packet id or a nonce up among the imports from one
    origin. Every entry is checked first (`check_record`): one that is not exactly a record this version writes
    refuses them all, so what is indexed reads only fields its kind always holds."""

    def __init__(self, entries: list[dict]):
        self.entries: list[dict] = []
        self._seen: dict[str, set[str]] = {kind: set() for kind in SEEN_KEYS}
        self._seen_from: dict[str, set[tuple[Any, Any, str]]] = {kind: set() for kind in SEEN_FROM_KEYS}
        self._home: dict[str, dict] = {}
        self._presence: dict[str, dict[str, dict]] = {}
        for number, entry in enumerate(entries, 1):
            check_record(entry, f"record {number}")
        for entry in entries:
            self.add(entry)

    @classmethod
    def _of_checked(cls, entries: list[dict]) -> "LedgerIndex":
        """The index of entries `check_record` passed already (a ledger's, checked as it was read, or what
        `_split_checked` kept of them): not checked again."""
        index = cls([])
        for entry in entries:
            index.add(entry)
        return index

    def add(self, entry: dict) -> None:
        """Index `entry`, a record `check_record` passed: every field read here is one its kind always holds."""
        self.entries.append(entry)
        kind = record_kind(entry)
        if kind == IMPORTED_V1:
            self._seen["legacy_integrity"].add(entry["legacy_integrity"])
        elif kind in IMPORTS:
            for key in SEEN_FROM_KEYS:
                self._seen[key].add(entry[key])
                self._seen_from[key].add((entry["origin_world"], entry["origin_deployment"], entry[key]))
        if _home_event(entry):
            self._home[entry["avatar_id"]] = entry
        if _presence_event(entry):
            self._presence.setdefault(entry["avatar_id"], {})[entry["deployment_id"]] = entry

    def seen(self, kind: str, value: str) -> bool:
        """Whether an import recorded `value` as its `kind` (one of `SEEN_KEYS`: a packet id, a nonce, a v1 digest)."""
        if kind not in self._seen:
            raise ValueError(f"seen looks up one of {', '.join(SEEN_KEYS)}")
        return value in self._seen[kind]

    def seen_from(self, kind: str, origin_world: str, origin_deployment: str, value: str) -> bool:
        return (origin_world, origin_deployment, value) in self._seen_from[kind]

    def latest_home(self, avatar_id: str) -> dict | None:
        return self._home.get(avatar_id)

    def presence(self, avatar_id: str) -> dict[str, dict]:
        return dict(self._presence.get(avatar_id, {}))


class MemoryLedger:
    """A ledger held in memory (tests, one process). `entries` are what `record` was given, less what `prune` dropped;
    `archived` what it archived. `transaction()` holds a lock, so threads sharing it check and record as one step."""

    def __init__(self, entries: list[dict] | None = None):
        self.entries: list[dict] = list(entries or [])
        self.archived: list[dict] = []
        self._lock = threading.Lock()
        self._index: LedgerIndex | None = None

    @contextlib.contextmanager
    def transaction(self, *, create: bool = True) -> Iterator["MemoryLedger"]:
        with self._lock:
            self._index = LedgerIndex(self.entries)        # checked: a test may have put anything in `entries`
            try:
                yield self
            finally:
                self._index = None

    def _live(self) -> LedgerIndex:
        if self._index is None:
            raise RuntimeError("MemoryLedger used outside a transaction")
        return self._index

    def seen(self, kind: str, value: str) -> bool:
        return self._live().seen(kind, value)

    def seen_from(self, kind: str, origin_world: str, origin_deployment: str, value: str) -> bool:
        return self._live().seen_from(kind, origin_world, origin_deployment, value)

    def latest_home(self, avatar_id: str) -> dict | None:
        return self._live().latest_home(avatar_id)

    def presence(self, avatar_id: str) -> dict[str, dict]:
        return self._live().presence(avatar_id)

    def prune(self, moment: datetime) -> None:
        self._live()                                       # the transaction checked every entry
        kept, archived = _split_checked(self.entries, moment)
        self.entries[:] = kept
        self.archived.extend(archived)
        self._index = LedgerIndex._of_checked(self.entries)

    def record(self, entry: dict) -> None:
        index = self._live()
        self.entries.append(dict(_checked_for_writing(entry)))
        index.add(self.entries[-1])


# ------------------------------------------------------------------------------------------------ the character

def _now(now: datetime | None) -> datetime:
    """`now` (the current time when None) in UTC, whole seconds. A naive datetime is refused: Python would take it as
    local time, and a packet's times are UTC."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise NexusError("now must be a datetime with a time zone (for instance datetime.now(timezone.utc))")
    moment = now.astimezone(timezone.utc).replace(microsecond=0)
    if not EARLIEST <= moment <= LATEST:
        raise NexusError(f"now must lie between {utc_text(EARLIEST)} and {utc_text(LATEST)}")
    return moment


def _target_id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise NexusError(f"{where} must match [a-z0-9][a-z0-9_.-]{{0,63}}")
    return value


def check_character(character: Any, *, suspended_limit: int = MAX_DOMAINS) -> dict:
    """The Nexus fields of a player-layer character, checked (NexusError); everything else in it is ignored.
    `suspended_limit` is how many suspended domains it may hold (an export checks more than a packet carries as
    `unexportable` instead: the character is well formed, it only cannot leave)."""
    if not isinstance(character, dict):
        raise NexusError("the character must be an object")
    try:
        normalise({k: character[k] for k in CHARACTER_KEYS if k in character})
    except CanonicalError as exc:
        raise NexusError(f"character: {exc}") from None
    avatar_id = character.get("avatar_id")
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        raise NexusError("character.avatar_id must match [a-z0-9_-]{3,40}")
    try:
        _clean_text(character.get("display_name"), "character.display_name", DISPLAY_NAME_MAX)
        titles = character.get("titles", [])
        if not isinstance(titles, list) or len(titles) > MAX_TITLES:
            raise PacketError(f"character.titles must be a list of at most {MAX_TITLES} texts")
        for i, title in enumerate(titles):
            _clean_text(title, f"character.titles[{i}]", MAX_TITLE_CHARS)
        check_appearance(character.get("appearance", {"height_cm": 170, "proportions": {}}), "character.appearance")
        original = character.get("appearance_original", {})
        if not isinstance(original, dict) or set(original) - {"height_cm", "proportions"}:
            raise PacketError("character.appearance_original must be {height_cm, proportions}")
        if "height_cm" in original:
            check_appearance({"height_cm": original["height_cm"], "proportions": original.get("proportions", {})},
                             "character.appearance_original")
        elif "proportions" in original:
            check_appearance({"height_cm": 170, "proportions": original["proportions"]}, "character.appearance_original")
        _int_map(character.get("skills", {}), "character.skills", LOCAL_SKILL_RE, MAX_NATIVE, NATIVE_RANGE)
        _int_map(character.get("suspended_skills", {}), "character.suspended_skills", DOMAIN_RE, suspended_limit,
                 SKILL_RANGE)
        if "home" in character:
            check_home(character["home"])
        if VISITOR_COPY in character:
            if character[VISITOR_COPY] is not True:
                raise PacketError(f"character.{VISITOR_COPY} must be true when present")
            if "home" not in character:
                raise PacketError(f"character.{VISITOR_COPY}: a copy imported as a visitor carries the home block "
                                  "it came with")
    except PacketError as exc:
        raise NexusError(str(exc)) from None
    return character


def _appearance_out(character: dict) -> dict:
    """The appearance a packet carries: the character's, with what a world clamped put back to its original."""
    current = character.get("appearance", {"height_cm": 170, "proportions": {}})
    original = character.get("appearance_original", {})
    out = {"height_cm": original.get("height_cm", current["height_cm"]),
           "proportions": {**current.get("proportions", {}), **original.get("proportions", {})}}
    if "appearance_ref" in current:
        out["appearance_ref"] = current["appearance_ref"]
    return out


# ------------------------------------------------------------------------------------------------ export

def export_avatar(character: Any, world: World, key: DeploymentKey | None, *, target_world: str,
                  target_deployment: str | None = None, ledger: Ledger | None = None, vault_ref: str | None = None,
                  expires_in: timedelta | None = None, now: datetime | None = None,
                  unsigned: bool = False) -> dict:
    """The v2 packet of `character` leaving `world` for the world `target_world` (and, when given, its deployment
    `target_deployment`: then no other deployment of that world takes it), signed by `key` (the deployment's).
    `unsigned=True` (development only) makes a packet without signature or seal, which a target accepts only in
    development mode.

    The packet expires `expires_in` after now (`DEFAULT_LIFETIME` when None; at most `MAX_LIFETIME`). When this
    deployment is the avatar's home (the character carries no home block), the new snapshot it seals is recorded in
    `ledger`, this deployment's ledger (the one its imports use), which a signed export of that kind needs: only the
    latest snapshot recorded there is ever restored. A home block of another world, or of another deployment of this
    world, is carried unread; so is one of this deployment (a copy imported `as_visitor`, marked
    `imported_as_visitor`, or a snapshot restored or released since): that character leaves as a visitor and never
    seals a new snapshot over the avatar this deployment keeps. A signed export of a character carrying this
    deployment's block needs the ledger as well, marked a copy or not: only the ledger tells whether the snapshot it
    carries is still out, and records that the copy left.

    With `ledger`, the export is refused (`ExportRefused`) while the avatar is away from this deployment (`away`,
    whatever home block the character carries), and while a visitor this deployment already sent on has not been
    imported here again (`departed`: another deployment sharing the ledger taking it in does not count; an unsigned
    export, which names no deployment, is refused for any deployment's departure); a signed export of a visitor
    records its departure (`visitor_departed`, with this deployment's id). Without a ledger a visitor's export is not
    limited: the save layer must then take the visitor out of play itself.

    A character whose packet could not be made (its skills standing for more domains than a packet carries, or more
    suspended domains than that: an avatar restored at home after its profile mapped more of its skills, say) is
    refused (`ExportRefused`, reason `unexportable`), nothing recorded.

    The packet's `origin.partners` is the world's partner declaration (`World.partners`), signed with the packet.

    `vault_ref` is this world's reference to where the avatar's currency and world-exclusive items stay (opaque, at
    most 256 characters; default `<world_id>:<avatar_id>`)."""
    character = check_character(character, suspended_limit=EXPORT_SUSPENDED_LIMIT)
    try:
        _leaves_again(character, world)
    except NexusError as exc:
        raise ExportRefused("unexportable", f"avatar {character['avatar_id']} cannot leave world {world.world_id}: "
                                            f"{exc}; it leaves once that is no longer so (this world's profile, or "
                                            "the avatar's skills or suspended domains, changed)") from None
    if not world.exports_outbound:
        raise NexusError(f"world {world.world_id} does not export avatars (nexus_compatibility.exports_outbound_avatars)")
    if key is None and not unsigned:
        raise NexusError("a deployment key is needed to sign the packet (unsigned packets are for development only)")
    target: dict[str, str] = {"world_id": _target_id(target_world, "target_world")}
    if target_deployment is not None:
        target["deployment_id"] = _target_id(target_deployment, "target_deployment")
    lifetime = DEFAULT_LIFETIME if expires_in is None else expires_in
    # the packet's times are whole seconds: under one second, expires_at would be exported_at
    if not isinstance(lifetime, timedelta) or lifetime < timedelta(seconds=1) or lifetime > MAX_LIFETIME:
        raise NexusError(f"expires_in must be at least 1 second and at most {MAX_LIFETIME.days} days")
    moment = _now(now)
    avatar_id = character["avatar_id"]
    vault = vault_ref if vault_ref is not None else f"{world.world_id}:{avatar_id}"
    try:
        _clean_text(vault, "vault_ref", MAX_REF_CHARS)
    except PacketError as exc:
        raise NexusError(str(exc)) from None
    deployment = key.deployment_id if key is not None else "unsigned"
    key_id = key.key_id if key is not None else "unsigned"

    skills: dict[str, int] = {}
    for local, value in character.get("skills", {}).items():
        domain = world.profile.domain_of(local)
        if domain is not None:
            skills[domain] = max(skills.get(domain, 0), min(SKILL_RANGE[1], value))
    suspended = {d: v for d, v in character.get("suspended_skills", {}).items() if d not in skills}

    home = character.get("home")
    copy = character.get(VISITOR_COPY) is True
    home_here = home is not None and home["world_id"] == world.world_id and home["deployment_id"] == deployment
    # A new snapshot only for an avatar that carries no home block (an avatar at home never does: a restore takes it
    # off). A character carrying a block of this deployment is a copy whose snapshot was not restored here (imported
    # as a visitor, or the snapshot restored or released since): sealed, it would come back `returned_home` and
    # replace the avatar this deployment keeps. It leaves as a visitor with its block, which is never restored again.
    # (An unsigned block, development only, is never restored at all: an unsigned export still makes a new one.)
    sealed_here = not copy and (home is None or (home_here and key is None))
    if (sealed_here or home_here) and key is not None and ledger is None:
        raise NexusError(f"world {world.world_id} is this avatar's home: the snapshot it seals must be recorded in this "
                         "deployment's ledger (the one its imports use), or it could never be restored; and a "
                         "character that carries this deployment's home block (a copy imported as a visitor, "
                         "marked or not) is told from the avatar it keeps, and recorded as gone, only by that ledger")
    if sealed_here:                                             # this world is the avatar's home: a new snapshot
        home = {"world_id": world.world_id, "deployment_id": deployment, "key_id": key_id, "avatar_id": avatar_id,
                "snapshot_id": str(uuid.uuid4()), "sealed_at": utc_text(moment), "origin_vault_ref": vault,
                "native_skills": dict(character.get("skills", {})),
                "native_suspended": dict(character.get("suspended_skills", {}))}
        if key is not None:
            home = seal_home(home, key)
        try:
            check_home(home)
        except PacketError as exc:
            raise NexusError(f"the home snapshot is too large or invalid: {exc}") from None
    elif home["avatar_id"] != avatar_id:
        raise NexusError("character.home belongs to another avatar")

    packet: dict[str, Any] = {
        "schema": SCHEMA_V2,
        "packet_id": str(uuid.uuid4()),
        "exported_at": utc_text(moment),
        "nonce": base64.urlsafe_b64encode(os.urandom(18)).decode("ascii"),
        "expires_at": utc_text(moment + lifetime),
        "origin": {"world_id": world.world_id, "deployment_id": deployment, "key_id": key_id,
                   **({"partners": sorted(world.partners)} if world.partners else {})},
        "target": target,
        "avatar_id": avatar_id,
        "display_name": character["display_name"],
        "titles": list(character.get("titles", [])),
        "appearance": _appearance_out(character),
        "skills": skills,
        "suspended_skills": suspended,
        "origin_vault_ref": vault,
        "home": home,
    }
    packet = normalise(packet)
    packet["integrity"] = integrity_of(packet)
    if key is not None:
        packet = sign_packet(packet, key)
    try:
        packet = check_packet_v2(packet, require_signature=key is not None)
    except PacketError as exc:
        raise NexusError(f"the packet would be invalid: {exc}") from None
    if ledger is not None:
        with ledger.transaction():     # checked and recorded as one step, before the packet is handed out
            ledger.prune(moment)
            away = _away(ledger.latest_home(avatar_id))
            if away is not None and not _carries_away_snapshot(away, home, world.world_id, deployment, sealed_here,
                                                                key is not None):
                raise ExportRefused("away", f"avatar {avatar_id} is away: it left at {away['sealed_at']} for "
                                            f"{away['target_world']} and has not come back; it leaves again once "
                                            "it is home (its snapshot restored), or once this world's operator "
                                            "releases it (seed nexus release), which gives that snapshot up")
            gone = [] if sealed_here else _departures(ledger.presence(avatar_id),
                                                       deployment if key is not None else None)
            if gone:
                raise ExportRefused("departed", f"avatar {avatar_id} already left at {gone[0]['departed_at']} "
                                                f"for {gone[0]['target_world']} (packet "
                                                f"{gone[0]['exported_packet_id']}, recorded by deployment "
                                                f"{gone[0]['deployment_id']}): a "
                                                "visitor leaves a deployment once per visit, and may leave it again "
                                                "after it is imported there again")
            if key is not None:        # an unsigned packet carries no seal: nothing to restore, nothing to record
                common = {"avatar_id": avatar_id, "exported_packet_id": packet["packet_id"],
                          "target_world": target["world_id"], "expires_at": packet["expires_at"]}
                if sealed_here:
                    ledger.record({"event": "home_sealed", "recorded_at": utc_text(moment), **common,
                                   "snapshot_id": home["snapshot_id"], "sealed_at": home["sealed_at"],
                                   "deployment_id": home["deployment_id"], "key_id": home["key_id"]})
                else:
                    ledger.record({"event": DEPARTED, "departed_at": utc_text(moment), **common,
                                   "deployment_id": deployment,     # who recorded it: only it releases it
                                   "home_world": home["world_id"], "home_deployment": home["deployment_id"]})
    return packet


# ------------------------------------------------------------------------------------------------ away and release

def away_status(ledger: Ledger, avatar_id: str) -> dict | None:
    """Whether `avatar_id`, at home in the world of `ledger`, is away: None when it is not, else what its home world
    recorded when it left (`snapshot_id`, `sealed_at`, `target_world`, `exported_packet_id`, `expires_at`: when the
    packet it left with stops being accepted...). The avatar is away from a signed export from home until its snapshot
    is restored here or the operator releases it. The save layer asks this to keep an away avatar out of play. A query:
    a ledger that is not there is an error (NexusError), never made, never taken for "not away"."""
    with ledger.transaction(create=False):
        away = _away(ledger.latest_home(avatar_id))
        return dict(away) if away is not None else None


def is_away(ledger: Ledger, avatar_id: str) -> bool:
    """`away_status(ledger, avatar_id) is not None`."""
    return away_status(ledger, avatar_id) is not None


def _deployment_id(value: Any, what: str) -> str:
    """This deployment's id, which `what` needs (NexusError when it is missing or malformed, saying which value)."""
    if value is None:
        raise NexusError(f"{what} needs this deployment's id (deployment_id; on the command line --deployment): the "
                         "id its key was made for (seed nexus keygen --deployment, the key's deployment_id), the same "
                         "for every import, export and release of this deployment")
    return _target_id(value, "deployment_id")


def _pending(ledger: Ledger, avatar_id: str) -> list[dict]:
    """The records a release could undo for `avatar_id`: its `home_sealed` record when it is away, and, at every
    deployment, the `visitor_departed` record that is its latest presence record there (inside a transaction)."""
    found = [_away(ledger.latest_home(avatar_id))] + _departures(ledger.presence(avatar_id), None)
    return [record for record in found if record is not None]


def pending_export(ledger: Ledger, avatar_id: str, packet_id: str) -> dict | None:
    """The record the export of packet `packet_id` left in `ledger` while it still decides something (the snapshot
    it sealed, the avatar still away with it; or the departure it recorded, the visitor not back): what a release of
    that packet would undo. None when there is none. A query (the ledger is never made)."""
    with ledger.transaction(create=False):
        for record in _pending(ledger, avatar_id):
            if record["exported_packet_id"] == packet_id:
                return dict(record)
    return None


def release_avatar(ledger: Ledger, avatar_id: str, *, deployment_id: str | None = None, packet_id: str | None = None,
                   now: datetime | None = None) -> dict:
    """Undo, as the operator of deployment `deployment_id` (required), what an export of `avatar_id` from that
    deployment left pending, and only that: a record another deployment sharing the ledger wrote is never touched.

    - The snapshot this deployment sealed, the avatar still away with it: given up, recorded as `home_released`; that
      snapshot is never restored after this, and the avatar may leave again (a new snapshot).
    - A visitor this deployment recorded as gone (`visitor_departed`: an export whose packet was never delivered,
      say): the departure is undone (`visitor_released`), and the visitor may leave again.

    When both are pending (a copy imported as a visitor left, then the avatar the home keeps left too), `packet_id`
    (the packet the export printed) says which; given, it must name one of them. NexusError when there is nothing of
    this deployment's to release (the message says what other deployments recorded), when `packet_id` names none, or
    when the ledger is not there (it is never made here). Only a release that succeeds changes the ledger: it records
    the release (and prunes, as every write does). Returns the record; `packet_still_valid` is true when the
    packet it left with has not expired yet: a world may still import it, and the avatar is then there as well as here
    (the operator released it knowing that)."""
    moment = _now(now)
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        raise NexusError("avatar_id must match [a-z0-9_-]{3,40}")
    deployment = _deployment_id(deployment_id, "a release")
    if packet_id is not None and (not isinstance(packet_id, str) or not packet_id or len(packet_id) > 64):
        raise NexusError("packet_id must be the packet_id of the packet the export printed")
    with ledger.transaction(create=False):
        ledger.prune(moment)
        pending = _pending(ledger, avatar_id)
        mine = [r for r in pending if r["deployment_id"] == deployment]
        if packet_id is not None:
            mine = [r for r in mine if r["exported_packet_id"] == packet_id]
        if not mine:
            others = "; ".join(f"{'away with a snapshot' if r['event'] == 'home_sealed' else 'a departed visitor'}"
                               f" (packet {r['exported_packet_id']}), recorded by deployment {r['deployment_id']}"
                               for r in pending)
            asked = f" for packet {packet_id}" if packet_id is not None else ""
            raise NexusError(f"avatar {avatar_id} has nothing deployment {deployment} recorded to release{asked}"
                             + (f" (in this ledger: {others}; only the deployment that recorded it releases it)"
                                if others else ": it is neither away nor a departed visitor in this ledger"))
        if len(mine) > 1:
            raise NexusError(f"avatar {avatar_id} is away with the snapshot of packet "
                             f"{mine[0]['exported_packet_id']} and a copy of it left as a visitor with packet "
                             f"{mine[1]['exported_packet_id']}: "
                             "name the packet to release (packet_id, --packet)")
        record = mine[0]
        if record_kind(record) == DEPARTED:
            entry = {"event": VISITOR_RELEASED, "released_at": utc_text(moment), "avatar_id": avatar_id,
                     **{k: record[k] for k in ("departed_at", "exported_packet_id", "target_world", "expires_at",
                                               "deployment_id")}}
        else:
            entry = {"event": "home_released", "released_at": utc_text(moment), "avatar_id": avatar_id,
                     **{k: record[k] for k in ("snapshot_id", "sealed_at", "deployment_id", "key_id",
                                                   "exported_packet_id", "target_world", "expires_at")}}
        ledger.record(entry)
    return {**entry, "packet_still_valid": packet_still_valid(entry, moment)}


def packet_still_valid(record: dict, moment: datetime) -> bool | None:
    """Whether the packet a `home_sealed`, `home_released` or departure record names is still accepted at `moment`
    (its `expires_at`, which every such record holds: `check_record`); None when `record` gives no time that parses."""
    try:
        return parse_time(record.get("expires_at"), "expires_at") > moment
    except PacketError:
        return None


# ------------------------------------------------------------------------------------------------ verify

@dataclass
class Verified:
    packet: dict                 # a v2 packet, or the v2 fields of a v1 one (`legacy_view`)
    trust: str                   # "signed", "unsigned (development mode)" or "legacy v1 (development mode)"
    report: dict = field(default_factory=dict)


def verify_packet(packet: Any, trust: TrustList | None, *, allow_unsigned: bool = False,
                  world_id: str | None = None, deployment_id: str | None = None,
                  now: datetime | None = None) -> Verified:
    """Check a packet from outside: its format, its integrity, its signature against `trust`, that it is for
    `world_id` (when given; and for `deployment_id` when the packet names a deployment), its times. Without `world_id`
    the target is not compared, and the report says so (`target_checked: false`). ImportRefused when it cannot be
    trusted; SigningUnavailable when a signature needs checking and `cryptography` is missing."""
    moment = _now(now)
    if isinstance(packet, dict) and packet.get("schema") == SCHEMA_V1:
        if not allow_unsigned:
            raise ImportRefused("legacy_unsigned", "a v1 packet carries no signature: it is accepted only in "
                                                   "development mode (--allow-unsigned)")
        try:
            view = legacy_view(packet)
        except PacketError as exc:
            raise ImportRefused("invalid", str(exc)) from None
        if not isinstance(packet.get("target_world"), str):
            raise ImportRefused("invalid", "a v1 packet must name its target_world (the v1 target profile): it is "
                                           "imported only into the world it names")
        report = {"schema": SCHEMA_V1, "trust": "legacy v1 (development mode)", "origin": view["origin"],
                  "target": {"v1_target_profile": packet["target_world"]}, "target_checked": False,
                  "expiry_checked": False,
                  "limits": "a v1 packet names a v1 target profile, not a world, and carries no times: import takes "
                            "it only into a world of that id or with that conversion profile, and never checks "
                            "expiry"}
        return Verified(view, "legacy v1 (development mode)", report)
    try:
        packet = check_packet_v2(packet)
    except PacketError as exc:
        raise ImportRefused("invalid", f"not a valid {SCHEMA_V2} packet: {exc}") from None
    if integrity_of(packet) != packet["integrity"]:
        raise ImportRefused("damaged", "integrity does not match the content: the packet was damaged or edited")
    if "signature" in packet:
        try:
            verify_packet_signature(packet, trust)
        except TrustRefused as exc:
            raise ImportRefused(exc.reason, str(exc)) from None
        level = "signed"
    elif allow_unsigned:
        level = "unsigned (development mode)"
    else:
        raise ImportRefused("unsigned", "the packet is not signed; unsigned packets are accepted only in development "
                                        "mode (--allow-unsigned)")
    target = packet["target"]
    try:
        expires = parse_time(packet["expires_at"], "expires_at")
        exported = parse_time(packet["exported_at"], "exported_at")
        sealed = parse_time(packet["home"]["sealed_at"], "home.sealed_at") if "home" in packet else None
    except PacketError as exc:                    # check_packet_v2 refused these already; kept a refusal all the same
        raise ImportRefused("invalid", str(exc)) from None
    if world_id is not None:
        if target["world_id"] != world_id:
            raise ImportRefused("wrong_target", f"the packet is for world {target['world_id']}, not {world_id}")
        if "deployment_id" in target and target["deployment_id"] != deployment_id:
            raise ImportRefused("wrong_target", f"the packet is for deployment {target['deployment_id']} of world "
                                                f"{target['world_id']}, " + (f"not {deployment_id}" if deployment_id
                                                                             else "and this deployment's id was not "
                                                                                  "given"))
    if expires <= moment:
        raise ImportRefused("expired", f"the packet expired at {packet['expires_at']}")
    if exported > moment + FUTURE_SKEW:
        raise ImportRefused("future", f"the packet says it was exported at {packet['exported_at']}, in the future")
    if sealed is not None and sealed > moment + FUTURE_SKEW:
        raise ImportRefused("future", f"the home block says it was sealed at {packet['home']['sealed_at']}, in the "
                                      "future")
    return Verified(packet, level, {"schema": SCHEMA_V2, "trust": level, "packet_id": packet["packet_id"],
                                    "origin": dict(packet["origin"]), "target": dict(target),
                                    "target_checked": world_id is not None,
                                    "integrity": packet["integrity"], "exported_at": packet["exported_at"],
                                    "expires_at": packet["expires_at"]})


# ------------------------------------------------------------------------------------------------ import

@dataclass
class ImportResult:
    character: dict              # the avatar as the target world's player layer takes it
    suspended: dict              # = character["suspended_skills"]
    report: dict


def _ratio(value: int, ratio: float, cap: int) -> int:
    """`value` times `ratio`, rounded half up to an integer, at most `cap`: computed in `DECIMAL_CONTEXT`, so whatever
    precision or rounding the caller set for its own `decimal` work changes nothing here."""
    scaled = DECIMAL_CONTEXT.multiply(Decimal(value), Decimal(str(ratio)))
    return min(cap, int(scaled.quantize(Decimal(1), rounding=ROUND_HALF_UP, context=DECIMAL_CONTEXT)))


def _clamp(value, low: float, high: float):
    clamped = min(max(value, low), high)
    return normalise(clamped)


def returned_value(carried: int, ratio: float, cap: int) -> int:
    """What a domain carried home at `carried` (canonical, 0-1000) is worth as the home world's native skill: the same
    conversion every import makes, in the same direction: `carried` times the home profile's ratio for the domain,
    rounded half up to an integer, at most the profile's cap. Never divided by the ratio: that would inflate."""
    return _ratio(carried, ratio, cap)


def partnership(world: World, origin: dict, signed: bool) -> dict:
    """Whether `world` (an avatar's home) and the world that signed the packet bringing it home (`origin`, the packet's)
    declare each other partners: the home in its world pack (`World.partners`), the other inside the signed packet
    (`origin.partners`). New skills come home only when both do and the packet is signed by a trusted key."""
    other = origin["world_id"]
    home_declares = other in world.partners
    origin_declares = world.world_id in origin.get("partners", [])
    mutual = signed and home_declares and origin_declares
    if mutual:
        why = f"{world.world_id} and {other} declare each other partners: new skills come home"
    elif not signed:
        why = "the packet is not signed: no new skill comes home"
    elif home_declares:
        why = (f"this world declares {other} a partner, but the packet {other} signed does not declare this world "
               "(origin.partners): no new skill comes home")
    elif origin_declares:
        why = (f"{other} declares this world a partner, but this world does not declare {other} "
               "(nexus_compatibility.partners): no new skill comes home")
    else:
        why = f"{world.world_id} and {other} are not partners: no new skill comes home"
    return {"origin_world": other, "home_declares": home_declares, "origin_declares": origin_declares,
            "mutual": mutual, "note": why}


def _restore_home(home: dict, view: dict, world: World, signed: bool) -> tuple[dict, dict, dict]:
    """The native skills and suspended domains an avatar is restored with at home, and the report of each.

    Each native skill takes max(its sealed value, `returned_value` of its domain as the packet carries it back
    active), when the home profile lets that domain return (`returns`, default true) and still maps it to that skill;
    the cap bounds only what comes back, never the sealed value. A native skill with no domain, a domain the packet
    carries suspended or not at all, and every domain suspended at home keep their sealed value: a suspended skill
    did not grow while away.

    A domain the avatar took up away but has no native skill for is added only between partners (`partnership`):
    at `returned_value`, when the home profile knows the domain, does not suspend it, maps it to a skill the snapshot
    does not hold and lets it return, while the skills stand for at most `MAX_DOMAINS` domains (a packet's most).
    Every other one is listed in `not_taken` with the reason, and so is every domain the packet carries back suspended
    that is no native skill's (a suspended skill comes home as no new one)."""
    profile = world.profile
    extra = world.extra_suspended_categories()
    carried = view["skills"]
    skills: dict[str, int] = {}
    rows: dict[str, dict] = {}
    used: set[str] = set()
    for local, sealed in sorted(home["native_skills"].items()):
        domain = profile.domain_of(local)
        row: dict[str, Any] = {"domain": domain, "snapshot": sealed, "converted": None, "adopted": sealed}
        if domain is None:
            row["note"] = "no canonical domain: restored as sealed"
        elif domain not in carried:
            row["note"] = "not carried back active (suspended or absent): restored as sealed"
        elif profile.suspends(domain, extra):
            used.add(domain)                    # named here, so not in `not_taken` as well
            row["note"] = "suspended in this world: restored as sealed"
        elif profile.local_for(domain) is None or profile.local_for(domain)[0] != local:
            row["note"] = "this world's profile no longer maps the domain to this skill: restored as sealed"
        elif not profile.returns(domain):
            used.add(domain)
            row["note"] = "this world's profile takes no progress back in this domain (returns: false)"
        else:
            used.add(domain)
            row["converted"] = returned_value(carried[domain], profile.local_for(domain)[1], profile.cap)
            row["adopted"] = max(sealed, row["converted"])
        skills[local] = row["adopted"]
        rows[local] = row
    suspended = {d: {"snapshot": v, "adopted": v, "note": "suspended at home: restored as sealed"}
                 for d, v in sorted(home["native_suspended"].items())}
    partners = partnership(world, view["origin"], signed)
    added: dict[str, dict] = {}
    not_taken: dict[str, dict] = {}
    domains = {d for d in (profile.domain_of(local) for local in skills) if d is not None}
    natives = {row["domain"] for row in rows.values()}       # their rows say already that they stayed as sealed
    for domain, value in sorted(view.get("suspended_skills", {}).items()):
        if domain not in home["native_suspended"] and domain not in carried and domain not in natives:
            not_taken[domain] = {"carried": value, "note": "carried back suspended (the world that signed the packet "
                                                             "holds it suspended): a suspended skill does not come "
                                                             "home as a new one"}
    for domain, value in sorted(carried.items()):
        if domain in used:
            continue
        target = profile.local_for(domain)
        if not partners["mutual"]:
            why = partners["note"]
        elif domain in home["native_suspended"]:
            why = "held suspended at home: a suspended skill does not grow away"
        elif profile.domains is not None and domain not in profile.domains.domains:
            why = "not a domain this world's profile knows"
        elif profile.suspends(domain, extra):
            why = "suspended in this world"
        elif target is None:
            why = "no skill of this world takes it"
        elif not profile.returns(domain):
            why = "this world's profile takes no progress back in this domain (returns: false)"
        elif target[0] in skills:
            why = f"this world's skill {target[0]} comes back from the snapshot (its own domain), not from this one"
        elif len(skills) >= MAX_NATIVE:
            why = f"the avatar already holds {MAX_NATIVE} skills, the most a character may hold"
        elif profile.domain_of(target[0]) not in domains | {None} and len(domains) >= MAX_DOMAINS:
            why = (f"the avatar's skills already stand for {MAX_DOMAINS} domains, the most a packet carries: added, "
                   "it could not leave again")
        else:
            local, ratio = target
            domains |= {profile.domain_of(local)} - {None}
            skills[local] = returned_value(value, ratio, profile.cap)
            added[local] = {"domain": domain, "carried": value, "converted": skills[local], "adopted": skills[local]}
            continue
        not_taken[domain] = {"carried": value, "note": why}
    report = {"skills": rows, "suspended": suspended, "added": added, "not_taken": not_taken, "partners": partners}
    return skills, dict(home["native_suspended"]), report


def _home_restorable(packet: dict, world: World, trust: TrustList | None, ledger: Ledger,
                     level: str, deployment_id: str) -> tuple[bool, str]:
    home = packet.get("home")
    if home is None:
        return False, "no home block"
    if home["world_id"] != world.world_id:
        return False, f"home is {home['world_id']}"
    if home["deployment_id"] != deployment_id:
        return False, (f"home is deployment {home['deployment_id']} of this world, not this deployment "
                       f"({deployment_id}): only the deployment that sealed the snapshot restores it")
    if level != "signed":
        return False, "the packet is not signed, so the home snapshot is not used"
    try:
        verify_home_seal(home, trust)
    except TrustRefused as exc:
        return False, f"the home snapshot is not used: {exc}"
    latest = ledger.latest_home(home["avatar_id"])
    if latest is None:
        return False, ("the home snapshot is not used: this ledger has no record of sealing a snapshot for this avatar "
                       "(another deployment sealed it, or its record is gone)")
    kind = record_kind(latest)                      # sealed, released, or restored (an import): `_home_event`
    if latest["home_snapshot_id" if kind == RESTORED else "snapshot_id"] != home["snapshot_id"]:
        return False, ("the home snapshot is not used: it is not the latest one this world sealed for the avatar (an "
                       "older snapshot is never restored)")
    if kind == "home_released":
        return False, ("the home snapshot was released by this world's operator (seed nexus release); it is not used "
                       "(the domains are converted)")
    if kind != "home_sealed":
        return False, "the home snapshot was already restored once; it is not used again"
    if any(latest[k] != home[k] for k in ("sealed_at", "deployment_id", "key_id")):
        return False, "the home snapshot is not used: it does not match this world's record of it"
    return True, "restored from the home snapshot"


def _home_is_here(home: dict | None, world: World, deployment_id: str) -> bool:
    """Whether the avatar's home is this deployment: a home block of this world and of this deployment. An avatar whose
    home is another deployment of the same world is a visitor here."""
    return home is not None and home["world_id"] == world.world_id and home["deployment_id"] == deployment_id


def _leaves_again(character: dict, world: World) -> None:
    """NexusError when the next export of `character` (checked) from `world` could not be made: its skills standing for
    more domains than a packet carries, or more suspended domains than that (a home snapshot keeps them all)."""
    domains = {d for d in (world.profile.domain_of(local) for local in character.get("skills", {})) if d is not None}
    if len(domains) > MAX_DOMAINS:
        raise NexusError(f"its skills stand for {len(domains)} domains, and a packet carries at most {MAX_DOMAINS}")
    suspended = character.get("suspended_skills", {})
    if len(suspended) > MAX_DOMAINS:
        raise NexusError(f"it holds {len(suspended)} suspended domains, and a packet (and the home snapshot it "
                         f"seals) carries at most {MAX_DOMAINS}")


def import_avatar(packet: Any, world: World, trust: TrustList | None, ledger: Ledger, *,
                  deployment_id: str | None = None, allow_unsigned: bool = False, as_visitor: bool = False,
                  now: datetime | None = None,
                  deliver: Callable[[ImportResult], None] | None = None) -> ImportResult:
    """The avatar of `packet` as `world` takes it (see the module docstring), recorded in `ledger`. `deployment_id`
    (required: NexusError without it) is this deployment's id, the one its key was made for: a packet that names the
    deployment it is for is compared with it, and a home block is this deployment's only when it names it (a ledger
    several deployments share holds the others' snapshots too, so it is never guessed from the ledger).
    ImportRefused (with a reason) when it is refused; nothing is recorded then.

    An avatar whose home is this deployment and whose snapshot cannot be restored (an older one, one already restored
    or released, an unsigned packet, a seal that does not verify...) is refused (`home_not_restorable`): the save layer
    keeps that avatar already, and the packet would replace it with a copy this world cannot vouch for. With
    `as_visitor` (the operator's explicit choice) it is imported like any visitor instead: its domains converted,
    `report["imported_as_visitor"]` true, and the character marked `imported_as_visitor` (its next export leaves as a
    visitor and never seals a snapshot over the avatar this world keeps). Only a result with
    `report["returned_home"]` true may overwrite the avatar this world keeps. `report["still_away"]` says whether the
    avatar is still away (from whichever deployment sealed its latest snapshot in this ledger) after the import (a
    visitor import of an away avatar leaves it away).

    A visitor the next export would refuse (more suspended domains than a packet carries...) is refused
    (`unexportable`) before anything is delivered or recorded. An avatar restored at home never is: it is home, and
    the restore stands; when its next export would be refused (its home's profile maps more of its skills now than
    when it left, say), `report["warnings"]` says so, and that export is refused (`unexportable`) until it can be
    made. `report["warnings"]` is a list, empty when there is nothing to warn of.

    The record of the import names this deployment (`deployment_id`): a visitor's arrival is this deployment's, and
    ends only a departure this deployment recorded.

    `deliver`, when given, is called with the result inside the ledger's transaction, before the import is recorded:
    the caller hands the character over there (writes it out, stores it). If `deliver` raises, nothing is recorded, so
    the same packet can be imported again once what failed is fixed; the import is recorded only after a delivery that
    worked. (If the record itself then fails, the error is raised after the delivery: the caller must undo it.)"""
    moment = _now(now)
    deployment_id = _deployment_id(deployment_id, "an import")
    verified = verify_packet(packet, trust, allow_unsigned=allow_unsigned, world_id=world.world_id,
                             deployment_id=deployment_id, now=moment)
    if verified.packet.get("schema") == SCHEMA_V1 and packet["target_world"] not in (world.world_id,
                                                                                    world.profile.profile_id):
        raise ImportRefused("wrong_target", f"the v1 packet is for {packet['target_world']}, not world "
                                            f"{world.world_id} (conversion profile {world.profile.profile_id})")
    if not world.accepts_inbound:
        raise ImportRefused("closed", f"world {world.world_id} takes no avatars in "
                                      "(nexus_compatibility.accepts_inbound_avatars)")
    view, level = verified.packet, verified.trust
    profile = world.profile
    with ledger.transaction():
        ledger.prune(moment)
        origin = (view["origin"]["world_id"], view["origin"].get("deployment_id"))
        if "packet_id" in view and ledger.seen_from("packet_id", *origin, view["packet_id"]):
            raise ImportRefused("replay", f"packet {view['packet_id']} was already imported")
        if "nonce" in view and ledger.seen_from("nonce", *origin, view["nonce"]):
            raise ImportRefused("replay", "this packet's nonce was already seen: a replayed packet")
        if view.get("schema") == SCHEMA_V1 and ledger.seen("legacy_integrity", packet["integrity_hash"]):
            raise ImportRefused("replay", "this v1 packet was already imported")

        at_home, home_note = _home_restorable(view, world, trust, ledger, level, deployment_id)
        visitor_at_home = False
        if not at_home and _home_is_here(view.get("home"), world, deployment_id):
            if not as_visitor:
                raise ImportRefused("home_not_restorable",
                                    f"avatar {view['avatar_id']} is at home in this deployment, but {home_note}: "
                                    "imported, it would replace the avatar this world keeps with a copy it cannot "
                                    "vouch for, so it is refused. Import it as a visitor (as_visitor, --as-visitor) "
                                    "only if that is what you want; never over the avatar this world keeps")
            visitor_at_home = True
            home_note += "; imported as a visitor at the operator's request (as_visitor): never over the avatar " \
                         "this world keeps"
        converted: dict[str, dict] = {}
        newly_suspended: dict[str, str] = {}
        returned: dict | None = None
        if at_home:
            skills, suspended, returned = _restore_home(view["home"], view, world, level == "signed")
        else:
            skills, suspended = {}, {}
            extra = world.extra_suspended_categories()
            domains = {**view["suspended_skills"], **view["skills"]}
            for domain in sorted(domains):
                value = domains[domain]
                if profile.suspends(domain, extra):
                    suspended[domain] = value
                    newly_suspended[domain] = "suspended by this world's rules"
                    continue
                target = profile.local_for(domain)
                if target is None:
                    suspended[domain] = value
                    newly_suspended[domain] = ("not a known domain" if profile.domains is not None
                                               and domain not in profile.domains.domains
                                               else "no skill of this world takes it")
                    continue
                local, ratio = target
                skills[local] = max(skills.get(local, 0), _ratio(value, ratio, profile.cap))
                converted[domain] = {"local": local, "from": value, "to": skills[local]}

        appearance = dict(view["appearance"])
        clamped: dict[str, Any] = {}
        low, high = profile.height_cm
        height = _clamp(appearance["height_cm"], low, high)
        if height != appearance["height_cm"]:
            clamped["height_cm"] = {"original": appearance["height_cm"], "applied": height}
        low, high = profile.proportions
        proportions = {}
        for name, ratio in sorted(appearance.get("proportions", {}).items()):
            proportions[name] = _clamp(ratio, low, high)
            if proportions[name] != ratio:
                clamped.setdefault("proportions", {})[name] = {"original": ratio, "applied": proportions[name]}
        out_appearance = {"height_cm": height, "proportions": proportions}
        if "appearance_ref" in appearance:
            out_appearance["appearance_ref"] = appearance["appearance_ref"]

        character: dict[str, Any] = {
            "avatar_id": view["avatar_id"],
            "display_name": view["display_name"],
            "titles": list(view["titles"]),
            "appearance": out_appearance,
            "skills": skills,
            "suspended_skills": suspended,
        }
        original: dict[str, Any] = {}
        if "height_cm" in clamped:
            original["height_cm"] = clamped["height_cm"]["original"]
        if "proportions" in clamped:
            original["proportions"] = {n: c["original"] for n, c in clamped["proportions"].items()}
        if original:
            character["appearance_original"] = original
        if not at_home and "home" in view:
            character["home"] = view["home"]          # carried unread to the next world
        if visitor_at_home:
            character[VISITOR_COPY] = True            # never sealed over the avatar this world keeps
        warnings: list[str] = []
        try:
            check_character(character)
        except NexusError as exc:
            if at_home:                               # no packet that verified can make this: said as it is
                raise ImportRefused("unexportable", f"restored from its snapshot, avatar {view['avatar_id']} would "
                                                    f"not be a valid character ({exc}), so it is not taken; it stays "
                                                    "away") from None
            raise ImportRefused("unexportable", f"imported here, avatar {view['avatar_id']} could never leave "
                                                f"again ({exc}), so it is not taken") from None
        if not at_home:                               # a restore is never refused for what a later export needs
            try:
                _leaves_again(character, world)
            except NexusError as exc:
                raise ImportRefused("unexportable", f"imported here, avatar {view['avatar_id']} could never leave "
                                                    f"again ({exc}), so it is not taken") from None
        if at_home:
            try:
                _leaves_again(character, world)
            except NexusError as exc:
                warnings.append(f"restored at home, but avatar {view['avatar_id']} cannot leave again as it is "
                                f"({exc}): its next export is refused (unexportable) until fewer of its skills map "
                                "to domains")

        vault = {"origin_vault_ref": view["origin_vault_ref"]}
        if at_home:                                   # elsewhere the home block is carried, not read
            vault["home_vault_ref"] = view["home"]["origin_vault_ref"]
        still_away = not at_home and _away(ledger.latest_home(view["avatar_id"])) is not None
        report = {**verified.report, "target_world": world.world_id, "profile": profile.profile_id,
                  "returned_home": at_home, "home": home_note, "imported_as_visitor": visitor_at_home,
                  "still_away": still_away, "warnings": warnings, "converted": converted,
                  **({"returned": returned} if returned is not None else {}),
                  "suspended": newly_suspended, "appearance_clamped": clamped, "vault": vault,
                  "not_transferred": list(NOT_TRANSFERRED), "imported_at": utc_text(moment)}

        entry = {"imported_at": utc_text(moment), "avatar_id": view["avatar_id"],
                 "origin_world": view["origin"]["world_id"], "trust": level,
                 "deployment_id": deployment_id}     # the deployment it arrived at: its visit, its departure next
        if "packet_id" in view:
            entry.update(packet_id=view["packet_id"], nonce=view["nonce"],
                         origin_deployment=view["origin"]["deployment_id"], expires_at=view["expires_at"])
        else:
            entry["legacy_integrity"] = packet["integrity_hash"]
        if at_home:                                   # archived, never dropped (`split_entries`): who used it
            entry.update(home_snapshot_id=view["home"]["snapshot_id"], origin_key_id=view["origin"]["key_id"],
                         home_sealed_at=view["home"]["sealed_at"],
                         home_deployment_id=view["home"]["deployment_id"])
        _checked_for_writing(entry)                   # before anything is delivered: a record it could not write
        room_for = getattr(ledger, "room_for", None)
        if room_for is not None:
            room_for(entry)                           # and a ledger with no room for it: nothing delivered either
        result = ImportResult(character, suspended, report)
        if deliver is not None:
            deliver(result)                           # raises: nothing recorded, the packet can come again
        ledger.record(entry)
    return result


__all__ = ["DECIMAL_CONTEXT", "DEFAULT_LIFETIME", "ExportRefused", "ImportRefused", "ImportResult", "Ledger",
           "LedgerIndex", "MemoryLedger", "NexusError", "Verified", "World", "away_status", "check_character",
           "check_record", "record_kind",
           "check_partners", "export_avatar", "import_avatar", "is_away", "packet_still_valid", "partnership",
           "pending_export", "prune_entries", "release_avatar", "split_entries", "verify_packet",
           "world_from_manifest"]
