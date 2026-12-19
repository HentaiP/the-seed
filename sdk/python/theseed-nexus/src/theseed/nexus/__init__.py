"""The Seed SDK Seed Nexus: cross-world avatar exchange.

    world = read_world("path/to/pack")                         # world-pack.yaml and its conversion profile
    packet = export_avatar(character, world, read_key("keys/k1.key"))   # a signed the-seed/nexus-avatar/v2 packet
    result = import_avatar(packet, target, read_trust("trust.yaml"), FileLedger("state/"))

Conversion is data: `seed/profiles/domains.yaml` lists the canonical skill domains and `seed/profiles/<id>.yaml` how a
world maps, scales and suspends them (`theseed.nexus.profiles`). A v2 packet (`theseed.nexus.packet`) is signed with the
exporting deployment's ed25519 key and accepted only from keys on the target's trust list (`theseed.nexus.trust`; needs
the `sign` extra, fails closed without it); its SHA-256 `integrity` shows damage, not origin. Currency and
world-exclusive items never travel: the packet names the vault that keeps them. An avatar going home is restored from the
snapshot its home world sealed when it left (`theseed.nexus.exchange`).

The v1 converter stays for the commands and tools that print v1 packets (legacy, unsigned):

    packet = convert_checked(avatar, "winged_fantasy_realm")    # avatar and target checked, then converted, then the packet
    packet = convert_avatar(avatar, "winged_fantasy_realm")     # the conversion alone, for an avatar already checked

`WORLD_PROFILES` (its targets) is built from the profiles marked `legacy_v1`; `check_avatar`, `check_packet` and
`check_target` are its input and output rules (nexus/character-conversion.schema.json), each refusal an `AvatarError`.
"""

from typing import Any

from .convert import compute_integrity_hash, convert_avatar, main, run_self_tests, world_profiles
from .exchange import (DEFAULT_LIFETIME, ImportRefused, ImportResult, MemoryLedger, NexusError, Verified, World,
                       check_character, export_avatar, import_avatar, verify_packet, world_from_manifest)
from .packet import MAX_LIFETIME, SCHEMA_V1, SCHEMA_V2, PacketError, check_packet_v2, integrity_of
from .profiles import Profile, ProfileError, audit_problem, list_profiles, load_domains, load_profile
from .rules import AvatarError, check_avatar, check_packet, check_target, convert_checked
from .store import FileLedger, read_key, read_packet, read_trust, read_world, write_key
from .trust import (DeploymentKey, SigningUnavailable, TrustList, TrustRefused, generate_key, parse_trust_list,
                    signing_available)



def __getattr__(name: str) -> Any:
    """`WORLD_PROFILES`, built on first use (`convert.world_profiles`): importing the package reads no profile."""
    if name == "WORLD_PROFILES":
        return world_profiles()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["AvatarError", "DEFAULT_LIFETIME", "DeploymentKey", "FileLedger", "ImportRefused",
           "ImportResult", "MAX_LIFETIME", "MemoryLedger", "NexusError", "PacketError", "Profile",
           "ProfileError", "SCHEMA_V1", "SCHEMA_V2", "SigningUnavailable", "TrustList", "TrustRefused",
           "Verified", "WORLD_PROFILES", "World", "audit_problem", "check_avatar", "check_character",
           "check_packet", "check_packet_v2", "check_target", "compute_integrity_hash", "convert_avatar",
           "convert_checked", "export_avatar", "generate_key", "import_avatar", "integrity_of",
           "list_profiles", "load_domains", "load_profile", "main", "parse_trust_list", "read_key",
           "read_packet", "read_trust", "read_world", "run_self_tests", "signing_available",
           "verify_packet", "world_from_manifest", "world_profiles", "write_key"]
