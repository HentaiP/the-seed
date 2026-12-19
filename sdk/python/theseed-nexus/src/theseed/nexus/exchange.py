"""Export and import: an avatar leaves one world as a signed packet and enters another through its profile.

    world = world_from_manifest(manifest)                              # a world pack's world-pack.yaml, parsed
    packet = export_avatar(character, world, key, target_world="mistweir-example", ledger=ledger)   # signed v2 packet
    report = verify_packet(packet, trust)                              # who signed it, and that it is intact
    result = import_avatar(packet, target_world, trust, ledger)        # result.character, result.suspended, result.report

`character` is the avatar as the player layer of a save holds it (a dict, read, never changed):

    avatar_id, display_name, titles
    appearance: {height_cm, proportions: {name: ratio}, appearance_ref}
    appearance_original: {height_cm, proportions: {...}}   # what a world clamped, kept so the next world sees the original
    skills: {local skill: proficiency}                      # this world's own skills
    suspended_skills: {domain: proficiency}                 # domains this world holds suspended (kept whole)
    home: {...}                                             # the sealed home block it arrived with, carried as it is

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
- The home block: when an avatar leaves the world that is its home, that world seals (signs) a snapshot of its native
  skills and suspended domains with its vault reference, and records it in its own ledger (`home_sealed`): a later
  export of the same avatar records a newer snapshot, which supersedes every older one. Other worlds carry the block
  unread. Back home, the snapshot is restored (skills and suspended domains as they were when it left) instead of
  converting the domains only when the home world's trust list accepts the seal for that world id and the ledger's
  latest record for the avatar is that very snapshot, sealed by the same deployment and key at the same time, and not
  yet restored; restoring records it, so it is used once. An older snapshot, one this ledger never sealed, or one
  already restored is not used (the domains are converted, and the report says why): playing an older packet cannot
  roll the avatar back.
- Away: from a signed export from its home until that snapshot is restored there, or the home's operator releases it
  (`release_avatar`: the snapshot is given up, never restored), the avatar is away (`is_away`, `away_status`) and its
  home refuses to export it again (`ExportRefused`, reason `away`), so it never has two snapshots out at once.
- Progress comes home: restored, each native skill takes max(its sealed value, `returned_value` of its domain as the
  packet carries it back: times the home profile's ratio, rounded half up, at most the cap). The home profile may close
  a domain to it (`returns: false`); a domain suspended at home, or carried back suspended, keeps its sealed value. The
  world that signed the packet coming home computed that progress: a home that trusts a key takes what the key's
  world says the avatar learned, within its own profile's ratios and cap. The report lists, for every skill, the
  snapshot, the converted and the adopted value (`report["returned"]`).
- Refused: a packet outside the schema, damaged (integrity), unsigned (unless `allow_unsigned`: development only), signed
  by a key not on the trust list or not for its world id, with a signature that does not match, for another world or
  deployment, expired, exported in the future, already imported (its packet_id or its nonce in the ledger), or into a
  world that takes no avatars in.
- The ledger forgets what can no longer matter (`prune_entries`): an import whose packet expired more than
  `PRUNE_GRACE` ago (that packet is refused as expired anyway), and a home snapshot a newer one superseded.
"""

from __future__ import annotations

import base64
import contextlib
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol

from .canonical import CanonicalError, normalise
from .packet import (AVATAR_ID_RE, DISPLAY_NAME_MAX, EARLIEST, ID_RE, LATEST, LOCAL_SKILL_RE, MAX_DOMAINS,
                     MAX_LIFETIME, MAX_NATIVE,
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
                  "suspended_skills", "home"}
NOT_TRANSFERRED = ["currency", "world_exclusive_items"]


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
    profile = load_profile(nexus["conversion_profile"], profiles_dir)
    ruleset = manifest.get("ruleset") if isinstance(manifest.get("ruleset"), dict) else {}
    return World(world_id, profile, ruleset.get("magic_system") == "none",
                 nexus.get("accepts_inbound_avatars") is not False, nexus.get("exports_outbound_avatars") is not False)


# ------------------------------------------------------------------------------------------------ the import ledger

class Ledger(Protocol):
    """Where a deployment remembers what it imported (packet ids, nonces, restored home snapshots) and the home snapshots
    it sealed. `seen`, `latest_home`, `prune` and `record` are used inside `transaction()`, which makes them one atomic
    step against every other import or export of the same ledger."""

    def transaction(self) -> contextlib.AbstractContextManager[Any]: ...
    def seen(self, kind: str, value: str) -> bool: ...
    def latest_home(self, avatar_id: str) -> dict | None: ...
    def prune(self, moment: datetime) -> None: ...
    def record(self, entry: dict) -> None: ...


SEEN_KEYS = ("packet_id", "nonce", "legacy_integrity")


def _home_event(entry: dict) -> bool:
    """An entry that says what became of an avatar's home snapshot: sealed here, restored here, or released here."""
    return isinstance(entry.get("avatar_id"), str) and (entry.get("event") in ("home_sealed", "home_released")
                                                         or isinstance(entry.get("home_snapshot_id"), str))


def _away(latest: dict | None) -> dict | None:
    """The `home_sealed` record that makes an avatar away (its latest home event, neither restored nor released)."""
    return latest if latest is not None and latest.get("event") == "home_sealed" else None


def _kept_for_good(entry: dict) -> bool:
    """A record the ledger never forgets: an import that restored a home snapshot, or a release. They say who used
    or gave up each snapshot (the evidence an operator needs if another trusted world used one up first), they are
    as few as the avatars' trips, and no outside packet can add one."""
    return isinstance(entry.get("home_snapshot_id"), str) or entry.get("event") == "home_released"


def _expired_long_ago(entry: dict, moment: datetime) -> bool:
    value = entry.get("expires_at")
    if not isinstance(value, str):
        return False                          # a legacy v1 import (development mode) carries no expiry: kept
    try:
        return parse_time(value, "expires_at") + PRUNE_GRACE < moment
    except PacketError:
        return False


def prune_entries(entries: list[dict], moment: datetime) -> list[dict]:
    """`entries` without what can no longer change a decision at `moment`: an import whose packet expired more than
    `PRUNE_GRACE` ago (verify refuses that packet as expired before the ledger is looked at), and a sealed snapshot a
    newer home event of the same avatar superseded. The latest home event of every avatar is always kept, so a
    restored snapshot stays restored and the newest sealed one stays the only one restorable; so is every restore and
    every release (`_kept_for_good`), whatever came after it."""
    latest: dict[str, int] = {}
    for number, entry in enumerate(entries):
        if _home_event(entry):
            latest[entry["avatar_id"]] = number
    keep = set(latest.values())
    out = []
    for number, entry in enumerate(entries):
        if number in keep or _kept_for_good(entry):
            out.append(entry)
        elif entry.get("event") == "home_sealed" or _expired_long_ago(entry, moment):
            continue
        else:
            out.append(entry)
    return out


class LedgerIndex:
    """The entries of a ledger, indexed: `seen` looks a packet id, a nonce or a v1 digest up in a set, and
    `latest_home` gives an avatar's latest home event (a `home_sealed` entry, or an import that restored a snapshot)."""

    def __init__(self, entries: list[dict]):
        self.entries: list[dict] = []
        self._seen: dict[str, set[str]] = {kind: set() for kind in SEEN_KEYS}
        self._home: dict[str, dict] = {}
        for entry in entries:
            self.add(entry)

    def add(self, entry: dict) -> None:
        self.entries.append(entry)
        for kind in SEEN_KEYS:
            if isinstance(entry.get(kind), str):
                self._seen[kind].add(entry[kind])
        if _home_event(entry):
            self._home[entry["avatar_id"]] = entry

    def seen(self, kind: str, value: str) -> bool:
        if kind in self._seen:
            return value in self._seen[kind]
        return any(e.get(kind) == value for e in self.entries)

    def latest_home(self, avatar_id: str) -> dict | None:
        return self._home.get(avatar_id)


class MemoryLedger:
    """A ledger held in memory (tests, one process). `entries` are what `record` was given, less what `prune` dropped.
    `transaction()` holds a lock, so threads sharing it check and record as one step."""

    def __init__(self, entries: list[dict] | None = None):
        self.entries: list[dict] = list(entries or [])
        self._lock = threading.Lock()
        self._index: LedgerIndex | None = None

    @contextlib.contextmanager
    def transaction(self) -> Iterator["MemoryLedger"]:
        with self._lock:
            self._index = LedgerIndex(self.entries)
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

    def latest_home(self, avatar_id: str) -> dict | None:
        return self._live().latest_home(avatar_id)

    def prune(self, moment: datetime) -> None:
        self._live()
        self.entries[:] = prune_entries(self.entries, moment)
        self._index = LedgerIndex(self.entries)

    def record(self, entry: dict) -> None:
        index = self._live()
        self.entries.append(dict(entry))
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


def check_character(character: Any) -> dict:
    """The Nexus fields of a player-layer character, checked (NexusError); everything else in it is ignored."""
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
        _int_map(character.get("suspended_skills", {}), "character.suspended_skills", DOMAIN_RE, MAX_DOMAINS,
                 SKILL_RANGE)
        if "home" in character:
            check_home(character["home"])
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

    The packet expires `expires_in` after now (`DEFAULT_LIFETIME` when None; at most `MAX_LIFETIME`). When `world` is
    the avatar's home, the new snapshot it seals is recorded in `ledger`, this deployment's ledger (the one its imports
    use), which a signed export of that kind needs: only the latest snapshot recorded there is ever restored.

    `vault_ref` is this world's reference to where the avatar's currency and world-exclusive items stay (opaque, at
    most 256 characters; default `<world_id>:<avatar_id>`)."""
    character = check_character(character)
    if not world.exports_outbound:
        raise NexusError(f"world {world.world_id} does not export avatars (nexus_compatibility.exports_outbound_avatars)")
    if key is None and not unsigned:
        raise NexusError("a deployment key is needed to sign the packet (unsigned packets are for development only)")
    target: dict[str, str] = {"world_id": _target_id(target_world, "target_world")}
    if target_deployment is not None:
        target["deployment_id"] = _target_id(target_deployment, "target_deployment")
    lifetime = DEFAULT_LIFETIME if expires_in is None else expires_in
    if not isinstance(lifetime, timedelta) or lifetime <= timedelta(0) or lifetime > MAX_LIFETIME:
        raise NexusError(f"expires_in must be more than 0 and at most {MAX_LIFETIME.days} days")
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
    sealed_here = home is None or home["world_id"] == world.world_id
    if sealed_here and key is not None and ledger is None:
        raise NexusError(f"world {world.world_id} is this avatar's home: the snapshot it seals must be recorded in this "
                         "deployment's ledger (the one its imports use), or it could never be restored")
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
        "origin": {"world_id": world.world_id, "deployment_id": deployment, "key_id": key_id},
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
    if sealed_here and ledger is not None:
        with ledger.transaction():     # checked and recorded as one step, before the packet is handed out
            ledger.prune(moment)
            away = _away(ledger.latest_home(avatar_id))
            if away is not None:
                raise ExportRefused("away", f"avatar {avatar_id} is away: it left at {away.get('sealed_at')} for "
                                            f"{away.get('target_world')} and has not come back; it leaves again once "
                                            "it is home (its snapshot restored), or once this world's operator "
                                            "releases it (seed nexus release), which gives that snapshot up")
            if key is not None:        # an unsigned packet carries no seal: nothing to restore, nothing to record
                ledger.record({"event": "home_sealed", "recorded_at": utc_text(moment), "avatar_id": avatar_id,
                               "snapshot_id": home["snapshot_id"], "sealed_at": home["sealed_at"],
                               "deployment_id": home["deployment_id"], "key_id": home["key_id"],
                               "exported_packet_id": packet["packet_id"], "target_world": target["world_id"]})
    return packet


# ------------------------------------------------------------------------------------------------ away and release

def away_status(ledger: Ledger, avatar_id: str) -> dict | None:
    """Whether `avatar_id`, at home in the world of `ledger`, is away: None when it is not, else what its home world
    recorded when it left (`snapshot_id`, `sealed_at`, `target_world`, `exported_packet_id`...). The avatar is away
    from a signed export from home until its snapshot is restored here or the operator releases it. The save layer
    asks this to keep an away avatar out of play."""
    with ledger.transaction():
        away = _away(ledger.latest_home(avatar_id))
        return dict(away) if away is not None else None


def is_away(ledger: Ledger, avatar_id: str) -> bool:
    """`away_status(ledger, avatar_id) is not None`."""
    return away_status(ledger, avatar_id) is not None


def release_avatar(ledger: Ledger, avatar_id: str, *, now: datetime | None = None) -> dict:
    """Give up the snapshot an away avatar left with (the home world's operator, explicitly): recorded as
    `home_released`, after which that snapshot is never restored and the avatar may leave again (a new snapshot).
    NexusError when the avatar is not away. Returns the record."""
    moment = _now(now)
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        raise NexusError("avatar_id must match [a-z0-9_-]{3,40}")
    with ledger.transaction():
        ledger.prune(moment)
        away = _away(ledger.latest_home(avatar_id))
        if away is None:
            raise NexusError(f"avatar {avatar_id} is not away in this ledger: nothing to release")
        entry = {"event": "home_released", "released_at": utc_text(moment), "avatar_id": avatar_id,
                 "snapshot_id": away.get("snapshot_id"), "sealed_at": away.get("sealed_at"),
                 "deployment_id": away.get("deployment_id"), "key_id": away.get("key_id"),
                 "exported_packet_id": away.get("exported_packet_id"), "target_world": away.get("target_world")}
        ledger.record(entry)
    return entry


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
    scaled = (Decimal(value) * Decimal(str(ratio))).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return min(cap, int(scaled))


def _clamp(value, low: float, high: float):
    clamped = min(max(value, low), high)
    return normalise(clamped)


def returned_value(carried: int, ratio: float, cap: int) -> int:
    """What a domain carried home at `carried` (canonical, 0-1000) is worth as the home world's native skill: the same
    conversion every import makes, in the same direction: `carried` times the home profile's ratio for the domain,
    rounded half up to an integer, at most the profile's cap. Never divided by the ratio: that would inflate."""
    return _ratio(carried, ratio, cap)


def _restore_home(home: dict, view: dict, world: World) -> tuple[dict, dict, dict]:
    """The native skills and suspended domains an avatar is restored with at home, and the report of each.

    Each native skill takes max(its sealed value, `returned_value` of its domain as the packet carries it back
    active), when the home profile lets that domain return (`returns`, default true) and still maps it to that skill;
    the cap bounds only what comes back, never the sealed value. A native skill with no domain, a domain the packet
    carries suspended or not at all, and every domain suspended at home keep their sealed value: a suspended skill
    did not grow while away. A domain the avatar took up away but has no native skill for is not added; the report
    lists it (`not_taken`)."""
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
    not_taken = {d: v for d, v in sorted(carried.items()) if d not in used}
    report = {"skills": rows, "suspended": suspended, "not_taken": not_taken}
    return skills, dict(home["native_suspended"]), report


def _home_restorable(packet: dict, world: World, trust: TrustList | None, ledger: Ledger,
                     level: str) -> tuple[bool, str]:
    home = packet.get("home")
    if home is None:
        return False, "no home block"
    if home["world_id"] != world.world_id:
        return False, f"home is {home['world_id']}"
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
    if latest.get("snapshot_id", latest.get("home_snapshot_id")) != home["snapshot_id"]:
        return False, ("the home snapshot is not used: it is not the latest one this world sealed for the avatar (an "
                       "older snapshot is never restored)")
    if latest.get("event") == "home_released":
        return False, ("the home snapshot was released by this world's operator (seed nexus release); it is not used "
                       "(the domains are converted)")
    if latest.get("event") != "home_sealed":
        return False, "the home snapshot was already restored once; it is not used again"
    if any(latest.get(k) != home[k] for k in ("sealed_at", "deployment_id", "key_id")):
        return False, "the home snapshot is not used: it does not match this world's record of it"
    return True, "restored from the home snapshot"


def import_avatar(packet: Any, world: World, trust: TrustList | None, ledger: Ledger, *,
                  deployment_id: str | None = None, allow_unsigned: bool = False, now: datetime | None = None,
                  deliver: Callable[[ImportResult], None] | None = None) -> ImportResult:
    """The avatar of `packet` as `world` takes it (see the module docstring), recorded in `ledger`. `deployment_id` is
    this deployment's id, needed for a packet that names the deployment it is for. ImportRefused (with a reason) when it
    is refused; nothing is recorded then.

    `deliver`, when given, is called with the result inside the ledger's transaction, before the import is recorded:
    the caller hands the character over there (writes it out, stores it). If `deliver` raises, nothing is recorded, so
    the same packet can be imported again once what failed is fixed; the import is recorded only after a delivery that
    worked. (If the record itself then fails, the error is raised after the delivery: the caller must undo it.)"""
    moment = _now(now)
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
        if "packet_id" in view and ledger.seen("packet_id", view["packet_id"]):
            raise ImportRefused("replay", f"packet {view['packet_id']} was already imported")
        if "nonce" in view and ledger.seen("nonce", view["nonce"]):
            raise ImportRefused("replay", "this packet's nonce was already seen: a replayed packet")
        if view.get("schema") == SCHEMA_V1 and ledger.seen("legacy_integrity", packet["integrity_hash"]):
            raise ImportRefused("replay", "this v1 packet was already imported")

        at_home, home_note = _home_restorable(view, world, trust, ledger, level)
        converted: dict[str, dict] = {}
        newly_suspended: dict[str, str] = {}
        returned: dict | None = None
        if at_home:
            skills, suspended, returned = _restore_home(view["home"], view, world)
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

        vault = {"origin_vault_ref": view["origin_vault_ref"]}
        if at_home:                                   # elsewhere the home block is carried, not read
            vault["home_vault_ref"] = view["home"]["origin_vault_ref"]
        report = {**verified.report, "target_world": world.world_id, "profile": profile.profile_id,
                  "returned_home": at_home, "home": home_note, "converted": converted,
                  **({"returned": returned} if returned is not None else {}),
                  "suspended": newly_suspended, "appearance_clamped": clamped, "vault": vault,
                  "not_transferred": list(NOT_TRANSFERRED), "imported_at": utc_text(moment)}

        entry = {"imported_at": utc_text(moment), "avatar_id": view["avatar_id"],
                 "origin_world": view["origin"]["world_id"], "trust": level}
        if "packet_id" in view:
            entry.update(packet_id=view["packet_id"], nonce=view["nonce"],
                         origin_deployment=view["origin"]["deployment_id"], expires_at=view["expires_at"])
        else:
            entry["legacy_integrity"] = packet["integrity_hash"]
        if at_home:                                   # kept for good (`_kept_for_good`): who used the snapshot
            entry.update(home_snapshot_id=view["home"]["snapshot_id"], origin_key_id=view["origin"]["key_id"],
                         home_sealed_at=view["home"]["sealed_at"])
        result = ImportResult(character, suspended, report)
        if deliver is not None:
            deliver(result)                           # raises: nothing recorded, the packet can come again
        ledger.record(entry)
    return result


__all__ = ["DEFAULT_LIFETIME", "ExportRefused", "ImportRefused", "ImportResult", "Ledger", "LedgerIndex",
           "MemoryLedger", "NexusError", "Verified", "World", "away_status", "check_character", "export_avatar",
           "import_avatar", "is_away", "prune_entries", "release_avatar", "verify_packet", "world_from_manifest"]
