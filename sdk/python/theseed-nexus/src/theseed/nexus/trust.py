"""Who may send avatars: ed25519 deployment keys, the target world's trust list, and the signatures on a packet.

A deployment (one running copy of a world) holds a private key (`DeploymentKey`, made by `generate_key`); it signs every
packet it exports (`sign_packet`) and the home block of every avatar whose home it is (`seal_home`). A world that takes
avatars in lists, in its trust list, the public keys it accepts and for which world ids each may speak:

    nexus_trust: 1
    keys:
      - deployment_id: mistweir-main          # [a-z0-9][a-z0-9_.-]{0,63}
        key_id: mw-2026-12
        public_key: <32 bytes, base64>
        world_ids: [mistweir-example]         # what origin.world_id (or home.world_id) this key may sign for

`verify_packet_signature` and `verify_home_seal` raise `TrustRefused` (with a `reason` code) for a key not on the list,
a world id the key may not speak for, or a signature that does not match.

Signing and verifying need the `cryptography` package (`pip install "theseed-nexus[sign]"`). Without it every path that
signs or verifies raises `SigningUnavailable`: it fails closed, it never falls back to accepting a packet unverified.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from typing import Any

from theseed.core.text import bounded_repr, json_nesting_exceeds

from .canonical import _no_constant, _unique_keys
from .packet import ID_RE, home_signing_bytes, signing_bytes

KEY_FORMAT = 1
TRUST_FORMAT = 1
MAX_TRUST_KEYS = 1024
MAX_WORLD_IDS = 256
# 32 bytes in standard base64, the one canonical way: the last character before "=" has 2 bits that must be zero.
B64_32_RE = re.compile(r"\A[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=\Z")
INSTALL_HINT = 'signing and verifying need the "cryptography" package: pip install "theseed-nexus[sign]"'


class NexusTrustError(ValueError):
    """A key file or a trust list that does not follow its format."""


class SigningUnavailable(RuntimeError):
    """The `cryptography` package is not installed: nothing can be signed or verified (fail closed)."""

    def __init__(self, detail: str = ""):
        super().__init__(INSTALL_HINT + (f" ({detail})" if detail else ""))


class TrustRefused(ValueError):
    """A packet (or a home block) whose origin cannot be trusted; `reason` is a short code, the message says why."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _ed25519():
    """The ed25519 module of `cryptography`, imported when needed: SigningUnavailable when it cannot be."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise SigningUnavailable(type(exc).__name__) from None
    return ed25519, InvalidSignature


def signing_available() -> bool:
    try:
        _ed25519()
    except SigningUnavailable:
        return False
    return True


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: Any, size: int, where: str) -> bytes:
    if not isinstance(text, str):
        raise NexusTrustError(f"{where} must be base64 text")
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise NexusTrustError(f"{where} is not valid base64") from None
    if len(raw) != size:
        raise NexusTrustError(f"{where} must hold {size} bytes")
    if b64(raw) != text:
        raise NexusTrustError(f"{where} is not base64 in its canonical form")
    return raw


def _is_format(value: Any, version: int) -> bool:
    """`value` is the format number `version` itself: an int, not `true` (which Python counts as 1) nor `1.0`."""
    return type(value) is int and value == version


@dataclass(frozen=True)
class DeploymentKey:
    """A deployment's signing key. `private` never appears in repr()."""

    deployment_id: str
    key_id: str
    private: bytes = field(repr=False)

    @property
    def public(self) -> bytes:
        ed25519, _ = _ed25519()
        from cryptography.hazmat.primitives import serialization
        return ed25519.Ed25519PrivateKey.from_private_bytes(self.private).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    def sign(self, message: bytes) -> str:
        ed25519, _ = _ed25519()
        return b64(ed25519.Ed25519PrivateKey.from_private_bytes(self.private).sign(message))

    def to_file_bytes(self) -> bytes:
        """The key file: JSON with the private key (keep it 0600) and the public key."""
        return (json.dumps({"nexus_key": KEY_FORMAT, "algorithm": "ed25519", "deployment_id": self.deployment_id,
                            "key_id": self.key_id, "private_key": b64(self.private), "public_key": b64(self.public)},
                           indent=2) + "\n").encode("utf-8")

    def trust_entry(self, world_ids: list[str]) -> dict:
        """The trust-list entry a target world adds to accept this key (public data only)."""
        return {"deployment_id": self.deployment_id, "key_id": self.key_id, "public_key": b64(self.public),
                "world_ids": list(world_ids)}


def _check_id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise NexusTrustError(f"{where} {bounded_repr(value)} must match [a-z0-9][a-z0-9_.-]{{0,63}}")
    return value


def generate_key(deployment_id: str, key_id: str) -> DeploymentKey:
    """A new random ed25519 key for `deployment_id` (SigningUnavailable without `cryptography`)."""
    _check_id(deployment_id, "deployment_id")
    _check_id(key_id, "key_id")
    ed25519, _ = _ed25519()
    from cryptography.hazmat.primitives import serialization
    private = ed25519.Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return DeploymentKey(deployment_id, key_id, private)


def key_from_file_bytes(data: bytes) -> DeploymentKey:
    """A key file read back, checked (its public key must be the private key's), or NexusTrustError."""
    try:
        text = data.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("nesting is too deep")
        doc = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise NexusTrustError("the key file is not JSON") from None
    if not isinstance(doc, dict) or not _is_format(doc.get("nexus_key"), KEY_FORMAT) or doc.get("algorithm") != "ed25519" \
            or set(doc) != {"nexus_key", "algorithm", "deployment_id", "key_id", "private_key", "public_key"}:
        raise NexusTrustError(f"the key file must be a nexus_key: {KEY_FORMAT} ed25519 key")
    key = DeploymentKey(_check_id(doc["deployment_id"], "deployment_id"), _check_id(doc["key_id"], "key_id"),
                        unb64(doc["private_key"], 32, "private_key"))
    if b64(key.public) != doc["public_key"]:
        raise NexusTrustError("the key file's public_key is not the public half of its private_key")
    return key


@dataclass(frozen=True)
class TrustedKey:
    deployment_id: str
    key_id: str
    public: bytes = field(repr=False)
    world_ids: frozenset[str]


@dataclass(frozen=True)
class TrustList:
    keys: dict[tuple[str, str], TrustedKey]

    def find(self, deployment_id: str, key_id: str) -> TrustedKey | None:
        return self.keys.get((deployment_id, key_id))


def parse_trust_list(data: Any) -> TrustList:
    """A trust list (parsed YAML or JSON) checked against its format, or NexusTrustError."""
    if not isinstance(data, dict) or not _is_format(data.get("nexus_trust"), TRUST_FORMAT) \
            or set(data) - {"nexus_trust", "keys"}:
        raise NexusTrustError(f"the trust list must be a mapping with nexus_trust: {TRUST_FORMAT} and keys")
    entries = data.get("keys")
    if not isinstance(entries, list) or len(entries) > MAX_TRUST_KEYS:     # missing, null, false, {} or "" too
        raise NexusTrustError(f"keys must be a list of at most {MAX_TRUST_KEYS} entries, each {{deployment_id, "
                              "key_id, public_key, world_ids}} (keys: [] trusts no key)")
    keys: dict[tuple[str, str], TrustedKey] = {}
    for i, entry in enumerate(entries):
        where = f"keys[{i}]"
        if not isinstance(entry, dict) or set(entry) != {"deployment_id", "key_id", "public_key", "world_ids"}:
            raise NexusTrustError(f"{where} must be {{deployment_id, key_id, public_key, world_ids}}")
        deployment = _check_id(entry["deployment_id"], f"{where}.deployment_id")
        key_id = _check_id(entry["key_id"], f"{where}.key_id")
        if not isinstance(entry["public_key"], str) or not B64_32_RE.match(entry["public_key"]):
            raise NexusTrustError(f"{where}.public_key must be 32 bytes in base64")
        worlds = entry["world_ids"]
        if not isinstance(worlds, list) or not worlds or len(worlds) > MAX_WORLD_IDS:
            raise NexusTrustError(f"{where}.world_ids must be a non-empty list of world ids")
        for w in worlds:
            _check_id(w, f"{where}.world_ids")
        if (deployment, key_id) in keys:
            raise NexusTrustError(f"{where}: {deployment}/{key_id} is listed twice")
        keys[(deployment, key_id)] = TrustedKey(deployment, key_id, unb64(entry["public_key"], 32, f"{where}.public_key"),
                                                frozenset(worlds))
    return TrustList(keys)


def _verify(trust: TrustList | None, world_id: str, deployment_id: str, key_id: str, signature: dict,
            message: bytes, what: str) -> TrustedKey:
    ed25519, invalid = _ed25519()           # first: without the package nothing is verified (fail closed)
    if trust is None:
        raise TrustRefused("no_trust_list", f"{what}: no trust list was given, so no signature can be trusted")
    entry = trust.find(deployment_id, key_id)
    if entry is None:
        raise TrustRefused("untrusted_key", f"{what}: the key {deployment_id}/{key_id} is not in the trust list")
    if world_id not in entry.world_ids:
        raise TrustRefused("world_not_allowed", f"{what}: the key {deployment_id}/{key_id} is trusted, but not for "
                                                f"world {world_id} (it may sign for {', '.join(sorted(entry.world_ids))})")
    try:
        raw = unb64(signature["value"], 64, f"{what} signature")
    except NexusTrustError as exc:
        raise TrustRefused("bad_signature", f"{what}: {exc}") from None
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(entry.public).verify(raw, message)
    except invalid:
        raise TrustRefused("bad_signature", f"{what}: the signature does not match (the content was changed, or "
                                            f"another key signed it)") from None
    return entry


def sign_packet(packet: dict, key: DeploymentKey) -> dict:
    """`packet` with its signature (by `key`, over `signing_bytes`: the packet prefix and the canonical packet)."""
    body = {k: v for k, v in packet.items() if k != "signature"}
    return {**body, "signature": {"alg": "ed25519", "value": key.sign(signing_bytes(body))}}


def seal_home(home: dict, key: DeploymentKey) -> dict:
    """`home` with its seal (by `key`, over `home_signing_bytes`: the home-seal prefix and the canonical block)."""
    body = {k: v for k, v in home.items() if k != "seal"}
    return {**body, "seal": {"alg": "ed25519", "value": key.sign(home_signing_bytes(body))}}


def verify_packet_signature(packet: dict, trust: TrustList | None) -> TrustedKey:
    """The trusted key that signed `packet` (a checked v2 packet with a signature), or TrustRefused /
    SigningUnavailable."""
    origin = packet["origin"]
    return _verify(trust, origin["world_id"], origin["deployment_id"], origin["key_id"], packet["signature"],
                   signing_bytes(packet), "packet")


def verify_home_seal(home: dict, trust: TrustList | None) -> TrustedKey:
    """The trusted key that sealed `home` for its world, or TrustRefused / SigningUnavailable."""
    if "seal" not in home:
        raise TrustRefused("home_unsealed", "home block: it carries no seal")
    return _verify(trust, home["world_id"], home["deployment_id"], home["key_id"], home["seal"],
                   home_signing_bytes(home), "home block")
