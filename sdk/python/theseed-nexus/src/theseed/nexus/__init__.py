"""The Seed SDK Seed Nexus: cross-world avatar exchange.

    world = read_world("path/to/pack")                         # world-pack.yaml and its conversion profile
    packet = export_avatar(character, world, read_key("keys/k1.key"),  # a signed the-seed/nexus-avatar/v2 packet
                           target_world="winged-realm", ledger=FileLedger("state/"))  # this deployment's ledger
    result = import_avatar(packet, target, read_trust("trust.yaml"), FileLedger("state/"), deployment_id="mw-main")

Conversion is data: `seed/profiles/domains.yaml` lists the canonical skill domains and `seed/profiles/<id>.yaml` how a
world maps, scales and suspends them (`theseed.nexus.profiles`). A v2 packet (`theseed.nexus.packet`) is signed with the
exporting deployment's ed25519 key and accepted only from keys on the target's trust list (`theseed.nexus.trust`; needs
the `sign` extra, fails closed without it); its SHA-256 `integrity` shows damage, not origin. Currency and
world-exclusive items never travel: the packet names the vault that keeps them. An avatar going home is restored from the
snapshot its home world sealed when it left, with what it learned away taken back where the home profile allows
(`theseed.nexus.exchange`); a skill it took up away comes home too when the two worlds declare each other partners.
While it is away its home world will not export it again (`is_away`, `release_avatar`).

The v1 converter stays for the commands and tools that print v1 packets (legacy, unsigned):

    packet = convert_checked(avatar, "winged_fantasy_realm")    # avatar and target checked, then converted, then the packet
    packet = convert_avatar(avatar, "winged_fantasy_realm")     # the conversion alone, for an avatar already checked

`WORLD_PROFILES` (its three targets) is main's table, frozen: v1 prints what main printed and reads no profile.
`check_avatar`, `check_packet` and `check_target` are its input and output rules (nexus/character-conversion.schema.json),
each refusal an `AvatarError`.
"""

from .convert import WORLD_PROFILES, compute_integrity_hash, convert_avatar, main, run_self_tests, world_profiles
from .exchange import (DEFAULT_LIFETIME, ExportRefused, ImportRefused, ImportResult, MemoryLedger, NexusError, Verified,
                       World, away_status, check_character, export_avatar, import_avatar, is_away, packet_still_valid,
                       partnership, pending_export, release_avatar, returned_value, verify_packet, world_from_manifest)
from .packet import MAX_LIFETIME, SCHEMA_V1, SCHEMA_V2, PacketError, check_packet_v2, integrity_of
from .profiles import Profile, ProfileError, audit_problem, list_profiles, load_domains, load_profile
from .rules import AvatarError, check_avatar, check_packet, check_target, convert_checked
from .store import FileLedger, read_key, read_packet, read_trust, read_world, write_key
from .trust import (DeploymentKey, SigningUnavailable, TrustList, TrustRefused, generate_key, parse_trust_list,
                    signing_available)

__all__ = ["AvatarError", "DEFAULT_LIFETIME", "DeploymentKey", "ExportRefused", "FileLedger", "ImportRefused",
           "ImportResult", "MAX_LIFETIME", "MemoryLedger", "NexusError", "PacketError", "Profile",
           "ProfileError", "SCHEMA_V1", "SCHEMA_V2", "SigningUnavailable", "TrustList", "TrustRefused",
           "Verified", "WORLD_PROFILES", "World", "audit_problem", "away_status", "check_avatar", "check_character",
           "check_packet", "check_packet_v2", "check_target", "compute_integrity_hash", "convert_avatar",
           "convert_checked", "export_avatar", "generate_key", "import_avatar", "integrity_of", "is_away",
           "list_profiles", "load_domains", "load_profile", "main", "packet_still_valid", "parse_trust_list", "partnership",
           "pending_export",
           "read_key",
           "read_packet", "read_trust", "read_world", "release_avatar", "returned_value", "run_self_tests",
           "signing_available",
           "verify_packet", "world_from_manifest", "world_profiles", "write_key"]
