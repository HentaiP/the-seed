"""The avatar packet `the-seed/nexus-avatar/v2` (nexus/nexus-avatar-v2.schema.json as code), and v1 packets read as
legacy.

`check_packet_v2(packet)` refuses anything the schema would refuse, and more the schema cannot say: keys are exactly the
schema's (`additionalProperties: false` at every level), every value is in its range, the active and the suspended
skills share no domain, the whole has a canonical form (`canonical.normalise`), and the home block stays under
`MAX_HOME_BYTES`, `expires_at` comes after `exported_at` and at most `MAX_LIFETIME` later, a home block was sealed no
later than the packet carrying it was exported, and a text field holds nothing a reader cannot see (`_clean_text`).
`integrity_of(packet)` is the SHA-256 of the canonical packet without `integrity` and `signature`: a check that the bytes
were not damaged, never a proof of where they came from (anyone can recompute it); the proof is the signature
(`theseed.nexus.trust`). `signing_bytes(packet)` is what the signature covers: `PACKET_SIGNING_PREFIX` and the canonical
packet without `signature`. `home_signing_bytes(home)` is what the home seal covers: `HOME_SIGNING_PREFIX` and the
canonical home block without `seal`. The two prefixes differ, so a signature made for one can never verify as the other
(domain separation), whatever keys the two documents come to share.

`legacy_view(packet)` reads a v1 packet (`the-seed/nexus-avatar/v1`, checked by `rules.check_packet`, its
`integrity_hash` recomputed) into the fields of a v2 one; it carries no signature, so it is unsigned by nature.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

from theseed.core.text import ALLOWED_FORMAT, bounded_repr, has_visible_text, visible_form

from .canonical import CanonicalError, canonical_bytes, normalise
from .rules import AVATAR_ID_RE, DISPLAY_NAME_MAX, MAX_TITLE_CHARS, MAX_TITLES, AvatarError, check_packet

SCHEMA_V2 = "the-seed/nexus-avatar/v2"
SCHEMA_V1 = "the-seed/nexus-avatar/v1"
ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_.-]{0,63}\Z")              # world, deployment and key ids
UUID4_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
NONCE_RE = re.compile(r"\A[A-Za-z0-9_-]{22,86}\Z")                  # base64url, 16 to 64 bytes
TIME_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")   # ASCII digits only
DOMAIN_RE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
LOCAL_SKILL_RE = re.compile(r"\A[A-Za-z0-9_.:-]{1,64}\Z")
PROPORTION_RE = re.compile(r"\A[a-z][a-z0-9_]{0,31}\Z")
INTEGRITY_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
# 64 bytes in standard base64, written the one canonical way: the last character before "==" carries 2 bits of the
# signature and 4 bits that must be zero, so it is one of A, Q, g, w.
SIG_VALUE_RE = re.compile(r"\A[A-Za-z0-9+/]{85}[AQgw]==\Z")
SKILL_RANGE = (0, 1000)
NATIVE_RANGE = (0, 1_000_000)
HEIGHT_CM = (50, 300)
PROPORTION = (0.5, 2.0)
MAX_DOMAINS = 256
MAX_NATIVE = 512
MAX_PROPORTIONS = 32
MAX_REF_CHARS = 256
MAX_PARTNERS = 64                                                    # worlds one world may declare partners
MAX_HOME_BYTES = 65_536
MAX_LIFETIME = timedelta(days=30)                                   # expires_at - exported_at, at most
SEAL_SKEW = timedelta(minutes=5)                                     # home.sealed_at may be this much after exported_at
EARLIEST = datetime(2000, 1, 1, tzinfo=timezone.utc)                # the times a packet may hold, both ends included
LATEST = datetime(9000, 12, 31, 23, 59, 59, tzinfo=timezone.utc)    # (years away from datetime's 9999 limit)
MAX_MARK_RUN = 8                                                     # combining marks one character may carry in a row
PACKET_SIGNING_PREFIX = b"the-seed/nexus-avatar/v2 packet\x00"
HOME_SIGNING_PREFIX = b"the-seed/nexus-avatar/v2 home-seal\x00"

PACKET_KEYS = {"schema", "packet_id", "exported_at", "expires_at", "nonce", "origin", "target", "avatar_id",
               "display_name", "titles", "appearance", "skills", "suspended_skills", "origin_vault_ref", "home",
               "integrity", "signature"}
PACKET_REQUIRED = PACKET_KEYS - {"home", "signature"}
ORIGIN_KEYS = {"world_id", "deployment_id", "key_id", "partners"}
ORIGIN_REQUIRED = ORIGIN_KEYS - {"partners"}
TARGET_KEYS = {"world_id", "deployment_id"}
APPEARANCE_KEYS = {"height_cm", "proportions", "appearance_ref"}
HOME_KEYS = {"world_id", "deployment_id", "key_id", "avatar_id", "snapshot_id", "sealed_at", "origin_vault_ref",
             "native_skills", "native_suspended", "seal"}
SIG_KEYS = {"alg", "value"}


class PacketError(ValueError):
    """A packet outside the-seed/nexus-avatar/v2 (or a v1 packet outside its schema); the message names the field."""


def utc_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: Any, where: str) -> datetime:
    """A packet time, `YYYY-MM-DDTHH:MM:SSZ`, between `EARLIEST` and `LATEST` (PacketError otherwise): every sum a
    check makes with it (a lifetime, a skew, the ledger's grace) then stays inside what a datetime can hold."""
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise PacketError(f"{where} must be a UTC time YYYY-MM-DDTHH:MM:SSZ")
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise PacketError(f"{where} is not a valid time") from None
    if not EARLIEST <= moment <= LATEST:
        raise PacketError(f"{where} must lie between {utc_text(EARLIEST)} and {utc_text(LATEST)}")
    return moment


def _hidden(ch: str) -> bool:
    """A code point a packet's text may not hold: a control character (C0, DEL, C1), a line or paragraph separator
    (U+2028, U+2029), a format character (bidi overrides and isolates, zero-width spaces, the BOM, soft hyphen...: category
    Cf), a private-use code point (Co: it looks like whatever a font makes of it), an unassigned code point or a
    noncharacter such as U+FFFF (Cn, by the Unicode version of the running Python), or another code point that renders as
    nothing (`theseed.core.text.visible_form`). The two joiners (ZWNJ, ZWJ), which emoji sequences and several scripts
    need, are the exception the whole SDK makes (`ALLOWED_FORMAT`)."""
    if ch.isascii():
        return ord(ch) < 0x20 or ch == "\x7f"
    if ch in ALLOWED_FORMAT:
        return False
    return unicodedata.category(ch) in ("Cc", "Zl", "Zp", "Co", "Cn") or not visible_form(ch)


def _longest_mark_run(value: str) -> int:
    longest = run = 0
    for ch in value:
        run = run + 1 if unicodedata.category(ch) in ("Mn", "Me") else 0
        longest = max(longest, run)
    return longest


def _clean_text(value: Any, where: str, limit: int, *, allow_empty: bool = False) -> str:
    """`value` when it is a text a reader sees as it is: no hidden code point (`_hidden`), no white space at either end
    ("Alice" and "Alice " would look the same), and at most `MAX_MARK_RUN` combining marks in a row (marks stacked
    without end draw over the text around them); else PacketError."""
    if not isinstance(value, str) or (not allow_empty and not has_visible_text(value)):
        raise PacketError(f"{where} must be a non-empty text")
    if len(value) > limit:
        raise PacketError(f"{where} must be at most {limit} characters")
    bad = sorted({f"U+{ord(ch):04X}" for ch in value if _hidden(ch)})
    if bad:
        raise PacketError(f"{where} must hold no control, bidi, zero-width, private-use, unassigned or other invisible "
                          f"characters ({', '.join(bad[:4])})")
    if value != value.strip():
        raise PacketError(f"{where} must not begin or end with white space")
    if _longest_mark_run(value) > MAX_MARK_RUN:
        raise PacketError(f"{where} must not stack more than {MAX_MARK_RUN} combining marks on one character")
    return value


def _id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise PacketError(f"{where} must match [a-z0-9][a-z0-9_.-]{{0,63}}")
    return value


def _int_map(value: Any, where: str, key_re: re.Pattern, limit: int, value_range: tuple[int, int]) -> dict:
    if not isinstance(value, dict):
        raise PacketError(f"{where} must be an object")
    if len(value) > limit:
        raise PacketError(f"{where} must have at most {limit} entries")
    low, high = value_range
    for key, val in value.items():
        if not isinstance(key, str) or not key_re.match(key):
            raise PacketError(f"{where} key {bounded_repr(key)} must match {key_re.pattern[2:-2]}")
        if isinstance(val, bool) or not isinstance(val, int) or not low <= val <= high:
            raise PacketError(f"{where}[{bounded_repr(key)}] must be an integer in {low}..{high}")
    return value


def _exact_keys(value: Any, where: str, allowed: set[str], required: set[str]) -> dict:
    if not isinstance(value, dict):
        raise PacketError(f"{where} must be an object")
    extra = set(value) - allowed
    if extra:
        raise PacketError(f"{where} has unknown keys {', '.join(sorted(bounded_repr(k) for k in extra)[:5])}")
    missing = required - set(value)
    if missing:
        raise PacketError(f"{where} is missing {', '.join(sorted(missing))}")
    return value


def _signature(value: Any, where: str) -> dict:
    _exact_keys(value, where, SIG_KEYS, SIG_KEYS)
    if value["alg"] != "ed25519":
        raise PacketError(f"{where}.alg must be ed25519")
    if not isinstance(value["value"], str) or not SIG_VALUE_RE.match(value["value"]):
        raise PacketError(f"{where}.value must be 64 bytes in base64")
    return value


def _number(value: Any, where: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise PacketError(f"{where} must be a number in [{low:g}, {high:g}]")
    return value


def check_appearance(value: Any, where: str = "appearance") -> dict:
    _exact_keys(value, where, APPEARANCE_KEYS, {"height_cm", "proportions"})
    _number(value["height_cm"], f"{where}.height_cm", *HEIGHT_CM)
    proportions = value["proportions"]
    if not isinstance(proportions, dict) or len(proportions) > MAX_PROPORTIONS:
        raise PacketError(f"{where}.proportions must be an object of at most {MAX_PROPORTIONS} named ratios")
    for name, ratio in proportions.items():
        if not isinstance(name, str) or not PROPORTION_RE.match(name):
            raise PacketError(f"{where}.proportions key {bounded_repr(name)} must match [a-z][a-z0-9_]{{0,31}}")
        _number(ratio, f"{where}.proportions.{name}", *PROPORTION)
    if "appearance_ref" in value:
        _clean_text(value["appearance_ref"], f"{where}.appearance_ref", MAX_REF_CHARS)
    return value


def check_partner_list(value: Any, world_id: str, where: str) -> list:
    """The worlds the exporting world declares partners (its `nexus_compatibility.partners`): a non-empty list of at
    most `MAX_PARTNERS` world ids, sorted, none twice, not the world itself."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PARTNERS:
        raise PacketError(f"{where} must be a list of 1 to {MAX_PARTNERS} world ids")
    for i, item in enumerate(value):
        _id(item, f"{where}[{i}]")
    if value != sorted(set(value)):
        raise PacketError(f"{where} must be sorted, each world once")
    if world_id in value:
        raise PacketError(f"{where} must not name the exporting world itself")
    return value


def check_target(value: Any, where: str = "target") -> dict:
    """The world (and, when named, the deployment) a packet is for."""
    _exact_keys(value, where, TARGET_KEYS, {"world_id"})
    _id(value["world_id"], f"{where}.world_id")
    if "deployment_id" in value:
        _id(value["deployment_id"], f"{where}.deployment_id")
    return value


def check_home(value: Any, *, require_seal: bool = False) -> dict:
    """A home block: its keys, values and size (what the seal covers is checked by `theseed.nexus.trust`)."""
    required = HOME_KEYS - {"seal"} | ({"seal"} if require_seal else set())
    _exact_keys(value, "home", HOME_KEYS, required)
    _id(value["world_id"], "home.world_id")
    _id(value["deployment_id"], "home.deployment_id")
    _id(value["key_id"], "home.key_id")
    if not isinstance(value["avatar_id"], str) or not AVATAR_ID_RE.match(value["avatar_id"]):
        raise PacketError("home.avatar_id must match [a-z0-9_-]{3,40}")
    if not isinstance(value["snapshot_id"], str) or not UUID4_RE.match(value["snapshot_id"]):
        raise PacketError("home.snapshot_id must be a lowercase UUID4")
    parse_time(value["sealed_at"], "home.sealed_at")
    _clean_text(value["origin_vault_ref"], "home.origin_vault_ref", MAX_REF_CHARS)
    _int_map(value["native_skills"], "home.native_skills", LOCAL_SKILL_RE, MAX_NATIVE, NATIVE_RANGE)
    _int_map(value["native_suspended"], "home.native_suspended", DOMAIN_RE, MAX_DOMAINS, SKILL_RANGE)
    if "seal" in value:
        _signature(value["seal"], "home.seal")
    try:
        size = len(canonical_bytes(value))
    except CanonicalError as exc:
        raise PacketError(f"home: {exc}") from None
    if size > MAX_HOME_BYTES:
        raise PacketError(f"home must be at most {MAX_HOME_BYTES // 1024} KiB as canonical JSON")
    return value


def check_packet_v2(packet: Any, *, require_signature: bool = False) -> dict:
    """`packet` with its numbers in canonical form when it is a valid v2 packet, else PacketError."""
    try:
        packet = normalise(packet)
    except CanonicalError as exc:
        raise PacketError(str(exc)) from None
    _exact_keys(packet, "packet", PACKET_KEYS, PACKET_REQUIRED | ({"signature"} if require_signature else set()))
    if packet["schema"] != SCHEMA_V2:
        raise PacketError(f"schema must be {SCHEMA_V2}")
    if not isinstance(packet["packet_id"], str) or not UUID4_RE.match(packet["packet_id"]):
        raise PacketError("packet_id must be a lowercase UUID4")
    exported = parse_time(packet["exported_at"], "exported_at")     # bounded: the sums below cannot overflow
    expires = parse_time(packet["expires_at"], "expires_at")
    if expires <= exported:
        raise PacketError("expires_at must come after exported_at")
    if expires - exported > MAX_LIFETIME:
        raise PacketError(f"expires_at must be at most {MAX_LIFETIME.days} days after exported_at")
    if not isinstance(packet["nonce"], str) or not NONCE_RE.match(packet["nonce"]):
        raise PacketError("nonce must be 16 to 64 random bytes in base64url (no padding)")
    origin = _exact_keys(packet["origin"], "origin", ORIGIN_KEYS, ORIGIN_REQUIRED)
    for key in sorted(ORIGIN_REQUIRED):
        _id(origin[key], f"origin.{key}")
    if "partners" in origin:
        check_partner_list(origin["partners"], origin["world_id"], "origin.partners")
    check_target(packet["target"])
    if not isinstance(packet["avatar_id"], str) or not AVATAR_ID_RE.match(packet["avatar_id"]):
        raise PacketError("avatar_id must match [a-z0-9_-]{3,40}")
    _clean_text(packet["display_name"], "display_name", DISPLAY_NAME_MAX)
    titles = packet["titles"]
    if not isinstance(titles, list) or len(titles) > MAX_TITLES:
        raise PacketError(f"titles must be a list of at most {MAX_TITLES} texts")
    for i, title in enumerate(titles):
        _clean_text(title, f"titles[{i}]", MAX_TITLE_CHARS)
    check_appearance(packet["appearance"])
    skills = _int_map(packet["skills"], "skills", DOMAIN_RE, MAX_DOMAINS, SKILL_RANGE)
    suspended = _int_map(packet["suspended_skills"], "suspended_skills", DOMAIN_RE, MAX_DOMAINS, SKILL_RANGE)
    both = set(skills) & set(suspended)
    if both:
        raise PacketError(f"skills and suspended_skills share domains: {', '.join(sorted(both)[:5])}")
    _clean_text(packet["origin_vault_ref"], "origin_vault_ref", MAX_REF_CHARS)
    if "home" in packet:
        home = check_home(packet["home"])
        if home["avatar_id"] != packet["avatar_id"]:
            raise PacketError("home.avatar_id must be the packet's avatar_id")
        if parse_time(home["sealed_at"], "home.sealed_at") > exported + SEAL_SKEW:
            raise PacketError("home.sealed_at must not come after exported_at: a home block is sealed before the "
                              "packet carrying it is made")
    if not isinstance(packet["integrity"], str) or not INTEGRITY_RE.match(packet["integrity"]):
        raise PacketError("integrity must be sha256:<64 hex digits>")
    if "signature" in packet:
        _signature(packet["signature"], "signature")
    return packet


def integrity_of(packet: dict) -> str:
    """SHA-256 of the canonical packet without `integrity` and `signature`: damage shows, origin does not."""
    body = {k: v for k, v in packet.items() if k not in ("integrity", "signature")}
    return "sha256:" + hashlib.sha256(canonical_bytes(body)).hexdigest()


def signing_bytes(packet: dict) -> bytes:
    """What the packet signature covers: its prefix, then the canonical packet without `signature` (`integrity`
    included)."""
    return PACKET_SIGNING_PREFIX + canonical_bytes({k: v for k, v in packet.items() if k != "signature"})


def home_signing_bytes(home: dict) -> bytes:
    """What the home seal covers: its prefix (not the packet's), then the canonical home block without `seal`."""
    return HOME_SIGNING_PREFIX + canonical_bytes({k: v for k, v in home.items() if k != "seal"})


def legacy_view(packet: Any) -> dict:
    """A v1 packet, checked and its integrity_hash recomputed, as the fields of a v2 one (no home, no signature)."""
    from .convert import compute_integrity_hash
    try:
        check_packet(packet)
    except AvatarError as exc:
        raise PacketError(f"v1 packet: {exc}") from None
    extra = set(packet) - {"schema", "avatar_id", "display_name", "origin_world", "target_world", "height_m",
                           "combat_level_normalized", "skills", "suspended_skills", "titles",
                           "vaulted_origin_assets", "integrity_hash"}
    if extra:
        raise PacketError("v1 packet has unknown keys")
    if compute_integrity_hash(packet) != packet["integrity_hash"]:
        raise PacketError("v1 packet: integrity_hash does not match its content (damaged or edited)")
    origin = packet.get("origin_world")
    if not isinstance(origin, str) or not ID_RE.match(origin):
        raise PacketError("v1 packet: origin_world must match [a-z0-9][a-z0-9_.-]{0,63}")
    skills = _int_map(packet.get("skills", {}), "v1 skills", DOMAIN_RE, MAX_DOMAINS, SKILL_RANGE)
    suspended = {k: v for k, v in _int_map(packet.get("suspended_skills", {}), "v1 suspended_skills", DOMAIN_RE,
                                             MAX_DOMAINS, SKILL_RANGE).items() if k not in skills}
    titles = list(packet.get("titles", []))
    if len(titles) > MAX_TITLES:                # what import refuses, verify refuses too
        raise PacketError(f"v1 titles must be a list of at most {MAX_TITLES} texts")
    for i, title in enumerate(titles):
        _clean_text(title, f"v1 titles[{i}]", MAX_TITLE_CHARS)
    return {
        "schema": SCHEMA_V1,
        "origin": {"world_id": origin},
        "avatar_id": packet["avatar_id"],
        "display_name": _clean_text(packet["display_name"], "v1 display_name", DISPLAY_NAME_MAX),
        "titles": titles,
        "appearance": {"height_cm": normalise(round(packet["height_m"] * 100, 1)), "proportions": {}},
        "skills": dict(skills),
        "suspended_skills": suspended,
        "origin_vault_ref": f"v1:{origin}:{packet['avatar_id']}",
    }
