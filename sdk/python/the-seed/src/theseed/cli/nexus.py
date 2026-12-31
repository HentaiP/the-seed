"""`seed nexus keygen | trust-entry | export | verify | import | status | release`: signed avatar exchange
(the-seed/nexus-avatar/v2) on the command line.

    seed nexus keygen --keys DIR --deployment ID --world WORLD_ID [--world ...] [--key-id ID]
    seed nexus trust-entry --key KEY_FILE --world WORLD_ID [--world ...]
    seed nexus export CHARACTER.json --pack PACK_DIR --target-world WORLD_ID [--target-deployment ID]
                      (--key KEY_FILE --ledger DIR | --unsigned) [--vault-ref REF] [--expires-in HOURS]
    seed nexus verify PACKET.json [--trust TRUST.yaml] [--world WORLD_ID [--deployment ID]] [--allow-unsigned]
    seed nexus import PACKET.json --pack PACK_DIR --ledger DIR --deployment ID [--trust TRUST.yaml] [--allow-unsigned]
                      [--as-visitor]
    seed nexus status AVATAR_ID --ledger DIR
    seed nexus release AVATAR_ID --ledger DIR --deployment ID [--packet PACKET_ID]

`keygen` writes the private key to `DIR/<key_id>.key` (0600, the directory 0700; an existing key is never overwritten,
an existing directory others may use is refused) and prints, on standard output, the trust-list entry a target world
adds (the public key only; the private key is never printed); `trust-entry` prints that entry again from the key
file. `export` prints the signed packet, for the one world (and,
when named, the one deployment) that may import it, valid for `--expires-in` hours (default 168, at most 720); when this
world is the avatar's home, the snapshot it seals is recorded in `--ledger` (this deployment's ledger, the one its
imports use), which only then can restore it, and the avatar is away from then on: its home will not export it again
(refused: `away`) until its snapshot is restored there, or until `release` gives the snapshot up; a visitor exported
with `--ledger` leaves that deployment once per visit (refused: `departed`); a character whose packet could not be made
is refused (`unexportable`). `status` prints whether an avatar is away and whether the packet it left with is still
valid; `release` is the operator's explicit release, of what this deployment (`--deployment`) recorded only (`--packet`
names which export, when a snapshot and a departure are both pending; it says when that packet is still valid).
`status` never changes the ledger or its archive; `release` changes them only when it succeeds (it appends its
record, and like every write may archive what no longer decides anything and rewrite the ledger), and one that is
refused leaves both as they were. For either, a directory that is not there, or holds no ledger, is an error, and
nothing is made in it; on a ledger that is there they take its lock (making the lock file when it is missing). Every
command that reads a ledger refuses it whole (exit status 2, one line naming the line) when a line does not read
strictly (one JSON object, ending with a line feed: a repeated key, bytes that are not UTF-8, nesting too deep, NaN
or Infinity, a vertical tab or any other control character outside JSON's white space, a last line without its line
feed) or is not a record this version writes, exactly: a field missing, of the wrong type or unknown, or an `event`
this version does not know (the message says what to do: a newer version may have written it; an unreleased
development version of v2 did; or the ledger was edited or damaged). A write that would make the ledger larger than it
may be read (64 MiB) is refused (exit status 2, one line saying which lines may move), every file as it was; an import
is refused so before it prints anything. `verify`
prints what was checked; `import` prints the converted character and the report, then records the import in the
ledger directory; `--deployment` (this deployment's id, the one its key was made for) is required. An avatar at home
here whose snapshot cannot be restored is refused (`home_not_restorable`) unless `--as-visitor` (the copy is marked
`imported_as_visitor`: exported again, it leaves as a visitor); a visitor that could not be exported again is refused
(`unexportable`), an avatar restored at home never (a warning says its next export will be). Exit status: 0 done,
1 refused (the packet: not trusted, damaged, for another world, expired, replayed...; or the export: away, departed,
unexportable), 2 anything else that is wrong with the request (bad arguments or files, no `cryptography` to sign or
verify with), 3 a system error (a file that cannot be written, a ledger lock not obtained in time...): one line, no
traceback; try again once it is fixed. A command printed for the operator to run (after a failure) runs as printed: a
path as `--ledger=DIR` (`--key=FILE`), an avatar id that begins with `-` after `--`, quoted for this platform's shell
(POSIX sh, or on Windows the command prompt: double quotes around a space, a quote or `&|<>^()`); a path a printed
line cannot keep as typed (a control character, a tab say; on Windows a double quote or percent sign) stands as `DIR` (`FILE`), and
the message gives the path to type in, as a JSON string (`\\\\` a backslash, `\\t` a tab: no two paths read alike).
`--unsigned` and `--allow-unsigned` are for development only.

The older `seed nexus --test | --demo | --convert` print legacy v1 packets (see `theseed.nexus.convert`).
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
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


# Characters the command prompt reads itself outside double quotes (it runs `a&b` as two commands): an argument
# holding one is quoted, though the Windows argument rules alone would not need it.
CMD_SPECIAL = frozenset('&|<>^()')


def _windows_argument(part: str) -> str:
    """`part` as one argument by the Windows rules (`subprocess.list2cmdline`), in double quotes also when it holds a
    character the command prompt would read (`CMD_SPECIAL`): backslashes before a quote, or before the closing one,
    doubled, a quote escaped."""
    if part and not CMD_SPECIAL.intersection(part):
        return subprocess.list2cmdline([part])
    out, slashes = ['"'], 0
    for ch in part:
        if ch == "\\":
            slashes += 1
            continue
        out.append("\\" * (slashes * 2 + 1) + '"' if ch == '"' else "\\" * slashes + ch)
        slashes = 0
    out.append("\\" * (slashes * 2) + '"')
    return "".join(out)


def command_line(parts, *, windows: bool | None = None) -> str:
    """`parts` as one command the operator can paste into this platform's shell: quoted for POSIX sh (`shlex.join`),
    or, on Windows (`windows` None: `os.name == "nt"`), with the double quotes the command prompt and the Windows
    argument rules take, around every argument with a space, a quote or a character the command prompt reads itself
    (`&|<>^()`), which a POSIX shell's single quotes are not. The command prompt still expands `%NAME%` inside double
    quotes: `paste_command` holds out paths containing `%`."""
    if windows is None:
        windows = os.name == "nt"
    return " ".join(_windows_argument(part) for part in parts) if windows else shlex.join(parts)


# What a path option stands for in a printed command whose path cannot be printed as typed (`paste_command`).
PLACEHOLDERS = {"--ledger": "DIR", "--key": "FILE"}


def _as_typed(part: str, windows: bool) -> bool:
    """Whether `part` goes through a printed command as typed: every character of it printable (a tab or another
    control character is printed escaped, `safe_line`: pasted, that would be another path), and, on Windows, no
    double quote (the command prompt takes it for the end of the quoted argument, whatever backslash is before it,
    and reads what follows it unquoted) or percent sign (even quoted, `%NAME%` expands)."""
    from theseed.core.text import safe_line
    return safe_line(part) == part and not (windows and ('"' in part or "%" in part))


def paste_command(parts, *, windows: bool | None = None) -> str:
    """`parts` as the command a message gives the operator to paste, in backquotes: `command_line(parts)` when every
    part goes through a printed line as typed (`_as_typed`). Otherwise the parts that do not (only a path can: every
    other part is an id of a checked form) are printed as their placeholder (`--ledger=DIR`, `--key=FILE`), and the
    words after the command say which path that is and that it is typed in: a printed command never names another
    path, nor runs part of one as a second command. The path is shown as a JSON string (`_shown_path`), so a tab
    (`\\t`) and a backslash followed by `t` (`\\\\t`) never print alike."""
    if windows is None:
        windows = os.name == "nt"
    shown, held = [], []
    for part in parts:
        if _as_typed(part, windows):
            shown.append(part)
            continue
        option, _, value = part.partition("=")
        word = PLACEHOLDERS.get(option, "VALUE")
        shown.append(f"{option}={word}" if option in PLACEHOLDERS else word)
        held.append(f"{word}: {_shown_path(value if option in PLACEHOLDERS else part)}")
    command = f"`{command_line(shown, windows=windows)}`"
    if not held:
        return command
    why = "a double quote or a control character" if windows else "a control character (a tab, say)"
    if windows and any("%" in item for item in held):
        why = "a percent sign (use a literal argument, not cmd.exe, which expands %NAME% even in quotes)"
    return (f"{command} ({'; '.join(held)}: type that path in yourself; it holds {why}, which a pasted command "
            "would not keep as it is. It is shown as a JSON string: \\t is a tab, \\\\ one backslash)")


def _shown_path(path: str) -> str:
    """`path` as a JSON string, on one line: every backslash doubled and every quote escaped, a tab `\\t`, and any
    other character a line cannot show as it is (`safe_line`) as its JSON escape (`\\uXXXX`). Each path reads one
    way only: what `safe_line` alone prints for a tab is also what it prints for a backslash and a `t`."""
    from theseed.core.text import safe_line
    return "".join(ch if safe_line(ch) == ch else json.dumps(ch)[1:-1]
                   for ch in json.dumps(path, ensure_ascii=False))


def _path_option(option: str, path) -> str:
    """`--option=PATH`, one argument: a path that begins with `-` is never taken for an option when pasted."""
    return f"{option}={path}"


def _release_parts(avatar: str, ledger_dir, deployment: str, packet_id: str) -> list[str]:
    """The release of one export, as arguments: an avatar id that begins with `-` (one may) after `--`, so it is never
    taken for an option."""
    head = ["seed", "nexus", "release"]
    tail = [_path_option("--ledger", ledger_dir), "--deployment", deployment, "--packet", packet_id]
    return [*head, *tail, "--", avatar] if avatar.startswith("-") else [*head, avatar, *tail]


def _hours(value: str) -> float:
    try:
        hours = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of hours") from None
    if not 0 < hours <= MAX_HOURS:                  # NaN fails this too
        raise argparse.ArgumentTypeError(f"must be more than 0 and at most {MAX_HOURS} (30 days)")
    return hours


def add_subcommands(parser: argparse.ArgumentParser) -> None:
    """The v2 subcommands below `seed nexus` (whose own options stay the legacy v1 converter's)."""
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

    p = sub.add_parser("trust-entry", help="print the trust-list entry of a key again (public key only)",
                       description="Print, on standard output, the trust-list entry target worlds add for the key in "
                                   "KEY_FILE (written by keygen): the public key only, never the private one. For a "
                                   "keygen whose printed entry was lost. " + EXIT_HELP)
    p.add_argument("--key", type=Path, required=True, metavar="KEY_FILE", help="the key file keygen wrote")
    p.add_argument("--world", type=_id, action="append", required=True, metavar="WORLD_ID",
                   help="a world id this key signs for (repeat for more)")
    p.set_defaults(nexus_handler=_trust_entry, nexus_parser=p)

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
    p.add_argument("--deployment", type=_id, required=True, metavar="ID",
                   help="this deployment's id, the one its key was made for (keygen --deployment): a packet that "
                        "names its deployment is compared with it, and only a home snapshot sealed by this deployment "
                        "is restored here")
    p.add_argument("--allow-unsigned", action="store_true", help="development only: accept unsigned and v1 packets")
    p.add_argument("--as-visitor", action="store_true",
                   help="an avatar at home here whose snapshot cannot be restored (an older one, one already restored "
                        "or released...) is refused; import it as a visitor instead, converted (never write it over "
                        "the avatar this world keeps)")
    p.add_argument("--profiles", type=Path, metavar="DIR", help=argparse.SUPPRESS)
    p.set_defaults(nexus_handler=_import, nexus_parser=p)

    p = sub.add_parser("status", help="whether an avatar is away from its home world",
                       description="Print whether AVATAR_ID, at home in the world whose ledger is DIR, is away (it "
                                   "left with a home snapshot that has not come back): its home then exports it no "
                                   "more until the snapshot is restored or released. Also which deployment sealed it "
                                   "and when the packet it left with expires. DIR must hold a ledger (nothing is made "
                                   "there; on a ledger, only its lock file when it is missing); the ledger and its "
                                   "archive are never changed. " + EXIT_HELP)
    p.add_argument("avatar_id", metavar="AVATAR_ID")
    p.add_argument("--ledger", type=Path, required=True, metavar="DIR", help="this deployment's ledger directory")
    p.set_defaults(nexus_handler=_status, nexus_parser=p)

    p = sub.add_parser("release", help="give up the snapshot an away avatar left with (operator only)",
                       description="Undo what an export of AVATAR_ID from this deployment (--deployment) left "
                                   "pending, and only that: the snapshot it sealed (given up: never restored after "
                                   "this, and the avatar may be exported again with a new snapshot), or the departure "
                                   "of a visitor it recorded (an export whose packet was never delivered). A record "
                                   "another deployment sharing the ledger wrote is never touched. When both are "
                                   "pending, --packet names the export to undo. While the packet it left with is "
                                   "still valid, a world may still import it: the avatar is then there as well as "
                                   "here (a note says so). Exit 2 when this deployment recorded nothing to release, "
                                   "or DIR holds no ledger (nothing is made there; on a ledger, only its lock file when it "
                                   "is missing), or the ledger has no room for its record (it would be larger than it "
                                   "may be read, 64 MiB). A release that succeeds appends its record to the ledger (and may "
                                   "archive what no longer decides anything); one that is refused changes nothing. "
                                   + EXIT_HELP)
    p.add_argument("avatar_id", metavar="AVATAR_ID")
    p.add_argument("--ledger", type=Path, required=True, metavar="DIR", help="this deployment's ledger directory")
    p.add_argument("--deployment", type=_id, required=True, metavar="ID",
                   help="this deployment's id: only what it recorded is released")
    p.add_argument("--packet", metavar="PACKET_ID",
                   help="the packet_id of the export to undo (needed when a snapshot and a departure are both "
                        "pending)")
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
        _quiet_stdout()
        return EXIT_SYSTEM
    except Exception as exc:            # noqa: BLE001 - a line, not a traceback (and never the "refused" status 1)
        _say(f"{name}: system error: {_system_line(exc)}")
        _quiet_stdout()
        return EXIT_SYSTEM


def _quiet_stdout() -> None:
    """After a failed write, standard output may still hold what it could not write: the interpreter would try again
    when it exits, fail again on a closed pipe, print "Exception ignored ..." and exit 120. Flushed here, or, when that
    fails, pointed at the null device so the exit flush has nowhere to fail: the one line and status 3 stand."""
    from theseed.fs import discard_output
    try:
        sys.stdout.flush()
        return
    except Exception:                   # noqa: BLE001 - the output is gone; whatever it holds is dropped below
        pass
    discard_output(sys.stdout)          # a test's stand-in has no descriptor: nothing to do then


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
    from theseed.nexus.trust import MAX_WORLD_IDS, NexusTrustError
    from theseed.pack.yaml_loader import load_yaml
    if len(world_ids) > MAX_WORLD_IDS:              # a request the trust list could not hold: exit 2, not 3
        raise NexusError(f"a key signs for at most {MAX_WORLD_IDS} worlds; --world was given {len(world_ids)} times")
    document = {"nexus_trust": 1, "keys": [key.trust_entry(list(world_ids))]}
    text = yaml.safe_dump(document, sort_keys=False, default_flow_style=None, allow_unicode=True, width=1000)
    if load_yaml(text, ValidationLimits()) != document:
        raise NexusError("the trust-list entry does not read back as written")      # never expected: checked anyway
    try:
        parse_trust_list(load_yaml(text, ValidationLimits()))
    except NexusTrustError as exc:                  # what the request asked for is not a valid entry: exit 2
        raise NexusError(f"the trust-list entry would not be valid: {exc}") from None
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
    try:
        _write_out(f"# trust-list entry for {key.deployment_id}/{key.key_id} (public key only)\n" + text)
    except Exception as exc:            # noqa: BLE001 - the key is written: say how to get its entry
        command = paste_command(["seed", "nexus", "trust-entry", _path_option("--key", path),
                                 *(part for w in args.world for part in ("--world", w))])
        raise AfterTheFact(exc, f"the private key was written to {safe_line(path)}, but its trust-list entry was not "
                                f"printed: print it with {command}") from None
    print(f"seed nexus keygen: private key written to {safe_line(path)} (0600); keep it secret", file=sys.stderr)
    return 0


def _trust_entry(args, parser) -> int:
    from theseed.nexus import read_key
    key = read_key(args.key)
    _write_out(f"# trust-list entry for {key.deployment_id}/{key.key_id} (public key only)\n"
               + trust_entry_text(key, args.world))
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
        if "signature" in packet and ledger is not None:
            raise AfterTheFact(exc, _undo_export(packet, ledger, args.ledger)) from None
        raise
    return 0


def _undo_export(packet: dict, ledger, ledger_dir) -> str:
    """What the operator must do about a signed export whose packet was not delivered: what its ledger recorded (read
    back: the snapshot it sealed, or the visitor's departure), and the release that undoes exactly that."""
    from theseed.nexus import pending_export
    avatar, packet_id, deployment = packet["avatar_id"], packet["packet_id"], packet["origin"]["deployment_id"]
    try:
        record = pending_export(ledger, avatar, packet_id)
    except Exception:                   # noqa: BLE001 - the ledger cannot be read now: say what is certain
        what = (f"its ledger may hold a record of it (the snapshot sealed, avatar {avatar} away; or a visitor's "
                "departure), which could not be read back now: undo it")
    else:
        if record is None:
            return "the packet was not delivered, and the ledger holds nothing of it to undo: export again"
        what = (f"its home snapshot is recorded and avatar {avatar} is now away: give that snapshot up"
                if record["event"] == "home_sealed"
                else f"avatar {avatar} is recorded as gone from this deployment (a visitor): undo that")
    command = paste_command(_release_parts(avatar, ledger_dir, deployment, packet_id))
    return f"the packet was not delivered, but {what} with {command}, then export again"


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
        result = import_avatar(packet, world, trust, FileLedger(args.ledger), deployment_id=args.deployment,
                               allow_unsigned=args.allow_unsigned, as_visitor=args.as_visitor, deliver=deliver)
    except Exception as exc:            # noqa: BLE001
        if delivered:
            raise AfterTheFact(exc, "the character printed above was NOT recorded: do not use it, and import the "
                                    "packet again once this is fixed") from None
        raise
    report, home = result.report, result.character.get("home")
    for warning in report.get("warnings", []):
        _say(f"seed nexus import: warning: {warning}")
    if (home is not None and home["world_id"] == world.world_id and home["deployment_id"] != args.deployment
            and report.get("still_away")):
        _say(f"seed nexus import: note: avatar {result.character['avatar_id']}'s home is deployment "
             f"{home['deployment_id']} of this world, not {args.deployment}, and it is still away from there: it was "
             f"taken as a visitor. If this deployment is {home['deployment_id']}, --deployment was mistyped: this "
             "packet is now recorded and is not taken again")
    return 0


def _avatar_id(value: str, parser) -> str:
    from theseed.nexus.rules import AVATAR_ID_RE
    if not AVATAR_ID_RE.match(value):
        parser.error("AVATAR_ID must match [a-z0-9_-]{3,40}")
    return value


def _status(args, parser) -> int:
    from theseed.nexus import FileLedger, away_status, packet_still_valid
    avatar_id = _avatar_id(args.avatar_id, parser)
    away = away_status(FileLedger(args.ledger), avatar_id)
    shown = {"avatar_id": avatar_id, "away": away is not None}
    if away is not None:
        shown.update({k: away[k] for k in ("deployment_id", "sealed_at", "target_world", "snapshot_id",
                                           "exported_packet_id")})
        valid = packet_still_valid(away, datetime.now(timezone.utc))
        shown.update(packet_expires_at=away["expires_at"], packet_expired=None if valid is None else not valid)
    _print_json(shown)
    return 0


def _release(args, parser) -> int:
    from theseed.nexus import FileLedger, release_avatar
    entry = release_avatar(FileLedger(args.ledger), _avatar_id(args.avatar_id, parser), deployment_id=args.deployment,
                           packet_id=args.packet)
    shown = {"avatar_id": entry["avatar_id"], "released": True, "what": entry["event"],
             "released_at": entry["released_at"],
             "deployment_id": entry["deployment_id"],
             "exported_packet_id": entry["exported_packet_id"]}
    shown.update({k: entry.get(k) for k in ("snapshot_id", "sealed_at", "departed_at") if k in entry})
    shown.update(target_world=entry["target_world"], packet_expires_at=entry["expires_at"],
                 packet_still_valid=entry["packet_still_valid"])
    warning = ""
    if entry["packet_still_valid"]:
        warning = (f"the packet {entry['avatar_id']} left with is valid until {entry['expires_at']}: "
                   f"if {entry['target_world']} imports it before then, the avatar is there as well as here")
    try:
        _print_json(shown)
    except Exception as exc:            # noqa: BLE001 - the release is already recorded
        effect = ("the snapshot cannot be restored" if entry["event"] == "home_released"
                  else "the visitor's departure was undone")
        note = (f"the release of avatar {entry['avatar_id']} for packet {entry['exported_packet_id']} "
                f"was recorded: {effect}; do not repeat the release")
        raise AfterTheFact(exc, f"{note}; {warning}" if warning else note) from None
    if warning:
        print(f"seed nexus release: note: {warning}", file=sys.stderr)
    return 0
