"""`seed nexus keygen | export | verify | import | status | release`: signed avatar exchange (the-seed/nexus-avatar/v2)
on the command line.

    seed nexus keygen --keys DIR --deployment ID --world WORLD_ID [--world ...] [--key-id ID]
    seed nexus export CHARACTER.json --pack PACK_DIR --target-world WORLD_ID [--target-deployment ID]
                      (--key KEY_FILE --ledger DIR | --unsigned) [--vault-ref REF] [--expires-in HOURS]
    seed nexus verify PACKET.json [--trust TRUST.yaml] [--world WORLD_ID [--deployment ID]] [--allow-unsigned]
    seed nexus import PACKET.json --pack PACK_DIR --ledger DIR [--deployment ID] [--trust TRUST.yaml] [--allow-unsigned]
    seed nexus status AVATAR_ID --ledger DIR
    seed nexus release AVATAR_ID --ledger DIR

`keygen` writes the private key to `DIR/<key_id>.key` (0600, the directory 0700; an existing key is never overwritten,
an existing directory others may use is refused) and prints, on standard output, the trust-list entry a target world
adds (the public key only; the private key is never printed). `export` prints the signed packet, for the one world (and,
when named, the one deployment) that may import it, valid for `--expires-in` hours (default 168, at most 720); when this
world is the avatar's home, the snapshot it seals is recorded in `--ledger` (this deployment's ledger, the one its
imports use), which only then can restore it, and the avatar is away from then on: its home will not export it again
(refused: `away`) until its snapshot is restored there, or until `release` gives the snapshot up. `status` prints
whether an avatar is away; `release` is the operator's explicit release. `verify` prints what was checked; `import`
prints the converted character and the report, then records the import in the ledger directory. Exit status: 0 done,
1 refused (the packet: not trusted, damaged, for another world, expired, replayed...; or the export: away), 2 anything else that is wrong with the request (bad
arguments or files, no `cryptography` to sign or verify with), 3 a system error (a file that cannot be written, a ledger
lock not obtained in time...): one line, no traceback; try again once it is fixed. `--unsigned` and `--allow-unsigned`
are for development only.

The older `seed nexus --test | --demo | --convert` print legacy v1 packets (see `theseed.nexus.convert`).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _id(value: str) -> str:
    from theseed.nexus.packet import ID_RE
    if not ID_RE.match(value):
        raise argparse.ArgumentTypeError("must match [a-z0-9][a-z0-9_.-]{0,63}")
    return value


MAX_HOURS = 24 * 30
DEFAULT_HOURS = 24 * 7
EXIT_SYSTEM = 3
EXIT_HELP = ("Exit status: 0 done, 1 refused (the packet or the request: see the reason code), 2 a bad request or file, "
             "or no cryptography to sign or verify with, 3 a system error (a file that cannot be written, a lock not "
             "obtained in time...): one line, no traceback.")


def _hours(value: str) -> float:
    try:
        hours = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of hours") from None
    if not 0 < hours <= MAX_HOURS:                  # NaN fails this too
        raise argparse.ArgumentTypeError(f"must be more than 0 and at most {MAX_HOURS} (30 days)")
    return hours


def add_subcommands(parser: argparse.ArgumentParser) -> None:
    """The four v2 subcommands below `seed nexus` (whose own options stay the legacy v1 converter's)."""
    sub = parser.add_subparsers(dest="nexus_action", metavar="ACTION")
    p = sub.add_parser("keygen", help="make a deployment signing key (ed25519)",
                       description="Make a deployment's ed25519 signing key: the private key goes to DIR/<key_id>.key "
                                   "(0600); the trust-list entry for target worlds is printed (public key only). "
                                   + EXIT_HELP)
    p.add_argument("--keys", type=Path, required=True, metavar="DIR", help="private directory for the key (made 0700)")
    p.add_argument("--deployment", type=_id, required=True, metavar="ID", help="this deployment's id")
    p.add_argument("--key-id", type=_id, metavar="ID", help="the key's id (default: k<UTC time>)")
    p.add_argument("--world", type=_id, action="append", required=True, metavar="WORLD_ID",
                   help="a world id this key signs for (repeat for more)")
    p.set_defaults(nexus_handler=_keygen, nexus_parser=p)

    p = sub.add_parser("export", help="export a character as a signed v2 packet",
                       description="Export the character (a player-layer JSON object) leaving PACK as a signed "
                                   "the-seed/nexus-avatar/v2 packet, printed on standard output. Give exactly one of "
                                   "--key (signed) and --unsigned (development only). A signed export from the "
                                   "avatar's home world also needs --ledger: the home snapshot it seals is recorded "
                                   "there (and the avatar marked away), or it could never be restored. "
                                   + EXIT_HELP)
    p.add_argument("character", type=Path, metavar="CHARACTER_JSON")
    p.add_argument("--pack", type=Path, required=True, metavar="DIR", help="the world pack it leaves")
    p.add_argument("--target-world", type=_id, required=True, metavar="WORLD_ID",
                   help="the one world that may import the packet")
    p.add_argument("--target-deployment", type=_id, metavar="ID",
                   help="the one deployment of that world that may import it (default: any of its deployments)")
    p.add_argument("--key", type=Path, metavar="KEY_FILE", help="this deployment's key (from keygen)")
    p.add_argument("--ledger", type=Path, metavar="DIR",
                   help="this deployment's ledger directory (the one import uses): where a home snapshot is recorded")
    p.add_argument("--unsigned", action="store_true", help="development only: no signature")
    p.add_argument("--vault-ref", metavar="REF", help="where this world keeps the avatar's currency and items")
    p.add_argument("--expires-in", type=_hours, default=DEFAULT_HOURS, metavar="HOURS",
                   help=f"the packet is refused after this many hours (default {DEFAULT_HOURS}, at most {MAX_HOURS})")
    p.add_argument("--profiles", type=Path, metavar="DIR", help=argparse.SUPPRESS)
    p.set_defaults(nexus_handler=_export, nexus_parser=p)

    p = sub.add_parser("verify", help="check a packet's format, integrity, signature and times",
                       description="Check a packet without importing it: format, integrity, the signature against the "
                                   "trust list, expiry, and, with --world, that it is for this world. Without --world "
                                   "the target is not compared (the report says so). " + EXIT_HELP)
    p.add_argument("packet", type=Path, metavar="PACKET_JSON")
    p.add_argument("--trust", type=Path, metavar="TRUST_YAML", help="the trust list (public keys and their worlds)")
    p.add_argument("--world", type=_id, metavar="WORLD_ID", help="refuse the packet unless it is for this world")
    p.add_argument("--deployment", type=_id, metavar="ID",
                   help="with --world: this deployment's id, for a packet that names its deployment")
    p.add_argument("--allow-unsigned", action="store_true", help="development only: accept unsigned and v1 packets")
    p.set_defaults(nexus_handler=_verify, nexus_parser=p)

    p = sub.add_parser("import", help="import a packet into a world",
                       description="Verify the packet, convert it through PACK's conversion profile, print the "
                                   "character and the report, then record the import in the ledger (replays are "
                                   "refused). " + EXIT_HELP)
    p.add_argument("packet", type=Path, metavar="PACKET_JSON")
    p.add_argument("--pack", type=Path, required=True, metavar="DIR", help="the world pack it enters")
    p.add_argument("--trust", type=Path, metavar="TRUST_YAML", help="the trust list (public keys and their worlds)")
    p.add_argument("--ledger", type=Path, required=True, metavar="DIR",
                   help="private directory of this deployment's ledger (made 0700)")
    p.add_argument("--deployment", type=_id, metavar="ID",
                   help="this deployment's id (needed for a packet that names the deployment it is for)")
    p.add_argument("--allow-unsigned", action="store_true", help="development only: accept unsigned and v1 packets")
    p.add_argument("--profiles", type=Path, metavar="DIR", help=argparse.SUPPRESS)
    p.set_defaults(nexus_handler=_import, nexus_parser=p)

    p = sub.add_parser("status", help="whether an avatar is away from its home world",
                       description="Print whether AVATAR_ID, at home in the world whose ledger is DIR, is away (it "
                                   "left with a home snapshot that has not come back): its home then exports it no "
                                   "more until the snapshot is restored or released. " + EXIT_HELP)
    p.add_argument("avatar_id", metavar="AVATAR_ID")
    p.add_argument("--ledger", type=Path, required=True, metavar="DIR", help="this deployment's ledger directory")
    p.set_defaults(nexus_handler=_status, nexus_parser=p)

    p = sub.add_parser("release", help="give up the snapshot an away avatar left with (operator only)",
                       description="The home world's operator gives up the snapshot AVATAR_ID left with: it is never "
                                   "restored after this, and the avatar may be exported again (with a new snapshot). "
                                   "Exit 2 when the avatar is not away. " + EXIT_HELP)
    p.add_argument("avatar_id", metavar="AVATAR_ID")
    p.add_argument("--ledger", type=Path, required=True, metavar="DIR", help="this deployment's ledger directory")
    p.set_defaults(nexus_handler=_release, nexus_parser=p)


class AfterTheFact(Exception):
    """A system error that came after something was already done or printed: `note` says what the operator must do."""

    def __init__(self, cause: BaseException, note: str):
        super().__init__(str(cause))
        self.cause, self.note = cause, note


def _system_line(exc: BaseException) -> str:
    from theseed.core.text import safe_line
    if isinstance(exc, OSError):
        where = f"{safe_line(exc.filename)}: " if getattr(exc, "filename", None) else ""
        return where + safe_line(exc.strerror or str(exc) or type(exc).__name__)
    return safe_line(f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__)


def run(args, parser) -> int:
    """Run the chosen subcommand: its errors become one line on standard error and an exit status. Whatever else goes
    wrong (a lock not obtained, a full disk, a closed output, an output that cannot hold the text, anything unforeseen)
    is a system error: one line, exit 3, never a traceback."""
    from theseed.core.text import safe_line
    from theseed.nexus import ExportRefused, ImportRefused, NexusError, ProfileError, SigningUnavailable
    name = f"seed nexus {args.nexus_action}"
    try:
        return args.nexus_handler(args, args.nexus_parser)
    except (ImportRefused, ExportRefused) as exc:
        print(f"{name}: refused ({exc.reason}): {safe_line(exc)}", file=sys.stderr)
        return 1
    except SigningUnavailable as exc:
        print(f"{name}: {safe_line(exc)}", file=sys.stderr)
        return 2
    except (NexusError, ProfileError) as exc:
        print(f"{name}: {safe_line(exc)}", file=sys.stderr)
        return 2
    except AfterTheFact as exc:
        _say(f"{name}: system error: {_system_line(exc.cause)}; {exc.note}")
        return EXIT_SYSTEM
    except Exception as exc:            # noqa: BLE001 - a line, not a traceback (and never the "refused" status 1)
        _say(f"{name}: system error: {_system_line(exc)}")
        return EXIT_SYSTEM


def _say(line: str) -> None:
    """One line on standard error, if it can still be written."""
    try:
        print(line, file=sys.stderr)
    except Exception:                   # noqa: BLE001 - nowhere left to say it
        pass


def _json_text(value) -> str:
    """`value` as the commands print it, already encoded-checked for standard output: an output that cannot hold a
    character fails here, before anything is printed or recorded."""
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    text.encode(encoding)               # UnicodeEncodeError: a system error, nothing written
    return text


def _write_out(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def _print_json(value) -> None:
    _write_out(_json_text(value))


def trust_entry_text(key, world_ids) -> str:
    """The trust-list document a target world adds for `key` (public key only), written by the YAML serializer so that
    every id reads back as the same text (an id such as 123, yes or 2026-12-19 is quoted), then read back to be sure."""
    import yaml

    from theseed.core.limits import ValidationLimits
    from theseed.nexus import NexusError, parse_trust_list
    from theseed.pack.yaml_loader import load_yaml
    document = {"nexus_trust": 1, "keys": [key.trust_entry(list(world_ids))]}
    text = yaml.safe_dump(document, sort_keys=False, default_flow_style=None, allow_unicode=True, width=1000)
    if load_yaml(text, ValidationLimits()) != document:
        raise NexusError("the trust-list entry does not read back as written")      # never expected: checked anyway
    parse_trust_list(load_yaml(text, ValidationLimits()))
    return text


def _keygen(args, parser) -> int:
    from theseed.core.text import safe_line
    from theseed.nexus import generate_key, write_key
    key_id = args.key_id or datetime.now(timezone.utc).strftime("k%Y%m%d%H%M%S")
    key = generate_key(args.deployment, key_id)
    text = trust_entry_text(key, args.world)                 # made before the key is written: nothing half done
    try:
        path = write_key(args.keys, key)
    except FileExistsError:
        print(f"seed nexus keygen: a key {key_id} is already in {safe_line(args.keys)}; it is not overwritten",
              file=sys.stderr)
        return 2
    # any other OSError (a full disk, a directory that cannot be made) is a system error: run() prints it, exit 3
    sys.stdout.write(f"# trust-list entry for {key.deployment_id}/{key.key_id} (public key only)\n" + text)
    sys.stdout.flush()
    print(f"seed nexus keygen: private key written to {safe_line(path)} (0600); keep it secret", file=sys.stderr)
    return 0


def _export(args, parser) -> int:
    from theseed.nexus import FileLedger, export_avatar, read_key, read_world
    from theseed.nexus.store import read_json_object
    if (args.key is None) == (not args.unsigned):
        parser.error("export needs exactly one of --key and --unsigned")
    world = read_world(args.pack, args.profiles)
    character = read_json_object(args.character, "the character")
    key = read_key(args.key) if args.key is not None else None
    ledger = FileLedger(args.ledger) if args.ledger is not None else None
    packet = export_avatar(character, world, key, target_world=args.target_world,
                           target_deployment=args.target_deployment, ledger=ledger, vault_ref=args.vault_ref,
                           expires_in=timedelta(hours=args.expires_in), unsigned=args.unsigned)
    try:
        _write_out(_json_text(packet))
    except Exception as exc:            # noqa: BLE001
        if "home" in packet and packet["home"].get("world_id") == world.world_id and "signature" in packet:
            raise AfterTheFact(exc, f"the packet was not delivered, but its home snapshot is recorded and avatar "
                                    f"{packet['avatar_id']} is now away: give that snapshot up with `seed nexus "
                                    f"release {packet['avatar_id']} --ledger DIR`, then export again") from None
        raise
    return 0


def _verify(args, parser) -> int:
    from theseed.nexus import read_packet, read_trust, verify_packet
    packet = read_packet(args.packet)
    trust = read_trust(args.trust) if args.trust is not None else None
    if args.deployment is not None and args.world is None:
        parser.error("--deployment needs --world")
    report = verify_packet(packet, trust, allow_unsigned=args.allow_unsigned, world_id=args.world,
                           deployment_id=args.deployment).report
    _print_json(report)
    if not report.get("target_checked", False):
        print("seed nexus verify: note: the target was not compared with any world (give --world to compare it)",
              file=sys.stderr)
    return 0


def _import(args, parser) -> int:
    from theseed.nexus import FileLedger, import_avatar, read_packet, read_trust, read_world
    world = read_world(args.pack, args.profiles)
    packet = read_packet(args.packet)
    trust = read_trust(args.trust) if args.trust is not None else None
    delivered = []

    def deliver(result) -> None:        # printed first; recorded only once it was (exchange.import_avatar)
        _write_out(_json_text({"character": result.character, "report": result.report}))
        delivered.append(True)

    try:
        import_avatar(packet, world, trust, FileLedger(args.ledger), deployment_id=args.deployment,
                      allow_unsigned=args.allow_unsigned, deliver=deliver)
    except Exception as exc:            # noqa: BLE001
        if delivered:
            raise AfterTheFact(exc, "the character printed above was NOT recorded: do not use it, and import the "
                                    "packet again once this is fixed") from None
        raise
    return 0


def _avatar_id(value: str, parser) -> str:
    from theseed.nexus.rules import AVATAR_ID_RE
    if not AVATAR_ID_RE.match(value):
        parser.error("AVATAR_ID must match [a-z0-9_-]{3,40}")
    return value


def _status(args, parser) -> int:
    from theseed.nexus import FileLedger, away_status
    avatar_id = _avatar_id(args.avatar_id, parser)
    away = away_status(FileLedger(args.ledger), avatar_id)
    shown = {"avatar_id": avatar_id, "away": away is not None}
    if away is not None:
        shown.update({k: away.get(k) for k in ("sealed_at", "target_world", "snapshot_id", "exported_packet_id")})
    _print_json(shown)
    return 0


def _release(args, parser) -> int:
    from theseed.nexus import FileLedger, release_avatar
    entry = release_avatar(FileLedger(args.ledger), _avatar_id(args.avatar_id, parser))
    _print_json({"avatar_id": entry["avatar_id"], "released": True, "released_at": entry["released_at"],
                 "snapshot_id": entry["snapshot_id"], "sealed_at": entry["sealed_at"],
                 "target_world": entry["target_world"]})
    return 0
