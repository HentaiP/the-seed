"""Export and import: an avatar leaves one world as a signed packet and enters another through its profile.

    world = world_from_manifest(manifest)                              # a world pack's world-pack.yaml, parsed
    packet = export_avatar(character, world, key)                      # signed v2 packet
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
- The home block: when an avatar leaves the world that is its home, that world seals (signs) a snapshot of its native
  skills and suspended domains with its vault reference. Other worlds carry it unread. Back home, when the home world's
  trust list accepts the seal for that world id, the snapshot is restored (skills and suspended domains as they were
  when it left) instead of converting the domains; a snapshot is restored once (the import ledger records it).
- Refused: a packet outside the schema, damaged (integrity), unsigned (unless `allow_unsigned`: development only), signed
  by a key not on the trust list or not for its world id, with a signature that does not match, expired, exported in the
  future, already imported (its packet_id or its nonce in the ledger), or into a world that takes no avatars in.
"""

from __future__ import annotations

import base64
import contextlib
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Iterator, Protocol

from .canonical import CanonicalError, normalise
from .packet import (AVATAR_ID_RE, DISPLAY_NAME_MAX, LOCAL_SKILL_RE, MAX_DOMAINS, MAX_NATIVE,
                     MAX_REF_CHARS, MAX_TITLE_CHARS, MAX_TITLES, NATIVE_RANGE, SCHEMA_V1, SCHEMA_V2,
                     SKILL_RANGE, DOMAIN_RE, PacketError, _clean_text, _int_map, check_appearance, check_home,
                     check_packet_v2, integrity_of, legacy_view, parse_time, utc_text)
from .profiles import Profile, ProfileError, load_profile
from .trust import (DeploymentKey, TrustList, TrustRefused, seal_home, sign_packet, verify_home_seal,
                    verify_packet_signature)

FUTURE_SKEW = timedelta(minutes=5)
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
    from .packet import ID_RE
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
    """Where a target world remembers what it imported: packet ids, nonces and restored home snapshots."""

    def transaction(self) -> contextlib.AbstractContextManager[Any]: ...
    def seen(self, kind: str, value: str) -> bool: ...
    def record(self, entry: dict) -> None: ...


class MemoryLedger:
    """A ledger held in memory (tests, one process). `entries` are what `record` was given."""

    def __init__(self, entries: list[dict] | None = None):
        self.entries: list[dict] = list(entries or [])

    @contextlib.contextmanager
    def transaction(self) -> Iterator["MemoryLedger"]:
        yield self

    def seen(self, kind: str, value: str) -> bool:
        return any(e.get(kind) == value for e in self.entries)

    def record(self, entry: dict) -> None:
        self.entries.append(dict(entry))


# ------------------------------------------------------------------------------------------------ the character

def _now(now: datetime | None) -> datetime:
    moment = now if now is not None else datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0)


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

def export_avatar(character: Any, world: World, key: DeploymentKey | None, *, vault_ref: str | None = None,
                  expires_in: timedelta | None = None, now: datetime | None = None,
                  unsigned: bool = False) -> dict:
    """The v2 packet of `character` leaving `world`, signed by `key` (the deployment's). `unsigned=True` (development
    only) makes a packet without signature or seal, which a target accepts only in development mode.

    `vault_ref` is this world's reference to where the avatar's currency and world-exclusive items stay (opaque, at
    most 256 characters; default `<world_id>:<avatar_id>`)."""
    character = check_character(character)
    if not world.exports_outbound:
        raise NexusError(f"world {world.world_id} does not export avatars (nexus_compatibility.exports_outbound_avatars)")
    if key is None and not unsigned:
        raise NexusError("a deployment key is needed to sign the packet (unsigned packets are for development only)")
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
    if home is None or home["world_id"] == world.world_id:      # this world is the avatar's home: a new snapshot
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
        "origin": {"world_id": world.world_id, "deployment_id": deployment, "key_id": key_id},
        "avatar_id": avatar_id,
        "display_name": character["display_name"],
        "titles": list(character.get("titles", [])),
        "appearance": _appearance_out(character),
        "skills": skills,
        "suspended_skills": suspended,
        "origin_vault_ref": vault,
        "home": home,
    }
    if expires_in is not None:
        if expires_in <= timedelta(0):
            raise NexusError("expires_in must be positive")
        packet["expires_at"] = utc_text(moment + expires_in)
    packet = normalise(packet)
    packet["integrity"] = integrity_of(packet)
    if key is not None:
        packet = sign_packet(packet, key)
    try:
        return check_packet_v2(packet, require_signature=key is not None)
    except PacketError as exc:
        raise NexusError(f"the packet would be invalid: {exc}") from None


# ------------------------------------------------------------------------------------------------ verify

@dataclass
class Verified:
    packet: dict                 # a v2 packet, or the v2 fields of a v1 one (`legacy_view`)
    trust: str                   # "signed", "unsigned (development mode)" or "legacy v1 (development mode)"
    report: dict = field(default_factory=dict)


def verify_packet(packet: Any, trust: TrustList | None, *, allow_unsigned: bool = False,
                  now: datetime | None = None) -> Verified:
    """Check a packet from outside: its format, its integrity, its signature against `trust`, its times. ImportRefused
    when it cannot be trusted; SigningUnavailable when a signature needs checking and `cryptography` is missing."""
    moment = _now(now)
    if isinstance(packet, dict) and packet.get("schema") == SCHEMA_V1:
        if not allow_unsigned:
            raise ImportRefused("legacy_unsigned", "a v1 packet carries no signature: it is accepted only in "
                                                   "development mode (--allow-unsigned)")
        try:
            view = legacy_view(packet)
        except PacketError as exc:
            raise ImportRefused("invalid", str(exc)) from None
        return Verified(view, "legacy v1 (development mode)",
                        {"schema": SCHEMA_V1, "trust": "legacy v1 (development mode)", "origin": view["origin"]})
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
    if "expires_at" in packet and parse_time(packet["expires_at"], "expires_at") <= moment:
        raise ImportRefused("expired", f"the packet expired at {packet['expires_at']}")
    if parse_time(packet["exported_at"], "exported_at") > moment + FUTURE_SKEW:
        raise ImportRefused("future", f"the packet says it was exported at {packet['exported_at']}, in the future")
    return Verified(packet, level, {"schema": SCHEMA_V2, "trust": level, "packet_id": packet["packet_id"],
                                    "origin": dict(packet["origin"]), "integrity": packet["integrity"],
                                    "exported_at": packet["exported_at"],
                                    **({"expires_at": packet["expires_at"]} if "expires_at" in packet else {})})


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
    if ledger.seen("home_snapshot_id", home["snapshot_id"]):
        return False, "the home snapshot was already restored once; it is not used again"
    return True, "restored from the home snapshot"


def import_avatar(packet: Any, world: World, trust: TrustList | None, ledger: Ledger, *,
                  allow_unsigned: bool = False, now: datetime | None = None) -> ImportResult:
    """The avatar of `packet` as `world` takes it (see the module docstring), recorded in `ledger`. ImportRefused (with
    a reason) when it is refused; nothing is recorded then."""
    moment = _now(now)
    verified = verify_packet(packet, trust, allow_unsigned=allow_unsigned, now=moment)
    if not world.accepts_inbound:
        raise ImportRefused("closed", f"world {world.world_id} takes no avatars in "
                                      "(nexus_compatibility.accepts_inbound_avatars)")
    view, level = verified.packet, verified.trust
    profile = world.profile
    with ledger.transaction():
        if "packet_id" in view and ledger.seen("packet_id", view["packet_id"]):
            raise ImportRefused("replay", f"packet {view['packet_id']} was already imported")
        if "nonce" in view and ledger.seen("nonce", view["nonce"]):
            raise ImportRefused("replay", "this packet's nonce was already seen: a replayed packet")
        if view.get("schema") == SCHEMA_V1 and ledger.seen("legacy_integrity", packet["integrity_hash"]):
            raise ImportRefused("replay", "this v1 packet was already imported")

        at_home, home_note = _home_restorable(view, world, trust, ledger, level)
        converted: dict[str, dict] = {}
        newly_suspended: dict[str, str] = {}
        if at_home:
            home = view["home"]
            skills = dict(home["native_skills"])
            suspended = dict(home["native_suspended"])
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
        if "home" in view:
            vault["home_vault_ref"] = view["home"]["origin_vault_ref"]
        report = {**verified.report, "target_world": world.world_id, "profile": profile.profile_id,
                  "returned_home": at_home, "home": home_note, "converted": converted,
                  "suspended": newly_suspended, "appearance_clamped": clamped, "vault": vault,
                  "not_transferred": list(NOT_TRANSFERRED), "imported_at": utc_text(moment)}

        entry = {"imported_at": utc_text(moment), "avatar_id": view["avatar_id"],
                 "origin_world": view["origin"]["world_id"], "trust": level}
        if "packet_id" in view:
            entry.update(packet_id=view["packet_id"], nonce=view["nonce"],
                         origin_deployment=view["origin"]["deployment_id"])
        else:
            entry["legacy_integrity"] = packet["integrity_hash"]
        if at_home:
            entry["home_snapshot_id"] = view["home"]["snapshot_id"]
        ledger.record(entry)
    return ImportResult(character, suspended, report)


__all__ = ["ImportRefused", "ImportResult", "Ledger", "MemoryLedger", "NexusError", "Verified", "World",
           "check_character", "export_avatar", "import_avatar", "verify_packet", "world_from_manifest"]
