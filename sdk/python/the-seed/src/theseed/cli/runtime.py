"""The runtime's command line: `seed_runtime.py --audit … | --zone … [--dry-run]`, and what `seed audit`, `seed validate`,
`seed play` and `seed preview` share with it.

A zone is validated before anything runs (under the default budgets, `ValidationLimits()`); a zone with any error is
listed and nothing runs. Play reads actions from the terminal or a script; the dry run prints the requests a first turn
would send and calls no model. `seed play` alone also saves and remembers: `--save DIR` keeps `world.json` there (a new
save, or the one it resumes), `--memory DIR` keeps NPC memory there as well (and saves there too), and the models beyond
the text model come from `--models FILE` and the per-capability options. `seed preview` takes the same `--save` and
`--memory` and only reads them: it shows the request the next turn of that save would send, memory blocks included, and
writes, records and consolidates nothing.
"""

from __future__ import annotations

import argparse
import errno
import json
import math
import os
import sys
from pathlib import Path

from theseed.core.limits import ValidationLimits
from theseed.core.text import display_text, safe_line
from theseed.fs.access import PackRoot, read_named
from theseed.fs.saves import SaveRoot
from theseed.llm.client import (BAD_KEY_VARIABLE, KEY_VARIABLE, KEY_VARIABLE_RE, MAX_HEADERS, RESERVED_BODY_KEYS,
                                USER_AGENT, OpenAICompatible, check_user_agent, endpoint_origin, error_category,
                                parse_extra_body, parse_header_options, resolve_api_key)
from theseed.llm.contracts import is_configured
from theseed.llm.models import CAPABILITIES, MAX_CONFIG_BYTES, ModelSet, parse_config
from theseed.memory import InMemoryStore, SqliteStore
from theseed.pack.auditing import run_audit
from theseed.pack.loader import load_zone_at
from theseed.session.engine import Session
from theseed.session.prompts import quest_board
from theseed.session.save import PackChanged, SaveError, SaveGame, pack_lock
from theseed.world.state import World, npc_gates, routine_now

from . import streams

HELP = "指令：/look（不耗時） /wait 分鐘 /time /flags /npcs /quests /quit；其他輸入都是行動，每回合推進 {m} 分鐘。"
FIRST_ACTION = "我剛抵達這裡，先看看四周。"
MAX_SCRIPT_BYTES = 1 << 20      # a --script file: one action a line, read whole before play starts


def finite_number(text: str) -> float:
    """An argparse type: a number that JSON can carry (`nan`, `inf` and `1e999` would put invalid JSON on the wire)."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("must be a finite number")
    return value


def whole_minutes(text: str) -> int:
    """An argparse type: a whole number of minutes that is not negative (the clock, a save and a memory event all
    refuse a minute below zero)."""
    try:
        value = int(text)
    except ValueError:
        value = -1
    if value < 0:
        raise argparse.ArgumentTypeError("must be a whole number that is not negative")
    return value


def handle_command(s: Session, line: str) -> str | None:
    w = s.world
    cmd, _, arg = line.partition(" ")
    if cmd == "/time":
        return f"{w.clock_text()}｜天氣 {w.weather() or '—'}｜{w.temperature()}°C"
    if cmd == "/wait":
        try:
            minutes = int(arg or 30)
        except ValueError:
            return "用法：/wait 分鐘（正整數）"
        if minutes <= 0:
            return "用法：/wait 分鐘（正整數）"
        notes = s.advance(minutes)
        return f"……時間流逝。{w.clock_text()}｜天氣 {w.weather() or '—'}" + "".join("\n" + note for note in notes)
    if cmd == "/flags":
        return ("已成立：" + (", ".join(sorted(w.flags)) or "（無）")
                + "\n目前可成立：" + (", ".join(sorted(w.settable_flags())) or "（無）"))
    if cmd == "/npcs":
        ph = w.active_phases()
        return "\n".join(f"- {safe_line(n.name)}（{safe_line(n.role)}）：{safe_line(routine_now(n, ph) or '—')}"
                         + ("（未登場）" if npc_gates(n, w) else "") for n in w.npcs) or "（無 NPC）"
    if cmd == "/quests":
        return "\n".join(f"- {safe_line(q['任務'])}" for q in quest_board(w)) or "（無任務）"
    if cmd == "/help":
        return HELP.format(m=s.minutes_per_turn)
    return None


# --------------------------------------------------------------------------- options

def add_pack_root(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--pack-root", type=Path, default=None,
                    help="trusted directory that contains the world pack (default: current directory)")


def add_script(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--script", type=Path, help="read actions line by line (non-interactive)")


ENV_BASE_URL, ENV_MODEL = "SEED_LLM_BASE_URL", "SEED_LLM_MODEL"     # the environment's defaults of the text model
DEFAULT_TEMPERATURE = 0.8


def add_model_options(ap: argparse.ArgumentParser) -> None:
    """The text model's options. None of them has a default of its own: an option is what was given on the command line,
    so it can win over a models file, and the environment's defaults (SEED_LLM_BASE_URL, SEED_LLM_MODEL) come after
    both (`text_model_options`, `capability_config`)."""
    ap.add_argument("--base-url", default=None, help=f"the text model's endpoint (default: {ENV_BASE_URL}, after a models "
                                                     "file's)")
    ap.add_argument("--model", default=None, help=f"the text model (default: {ENV_MODEL}, after a models file's)")
    ap.add_argument("--api-key-env", metavar="SEED_NAME", default=None,
                    help=f"the variable that holds the key of every capability whose endpoint an option gives (of the "
                         f"text model when no option gives one; default: {KEY_VARIABLE}, or what a models file names); "
                         "needed when such an option sends a capability to another host than the models file gives it")
    ap.add_argument("--extra-body", default=None, help="extra request JSON object, e.g. '{\"top_p\":0.9}' (may not set "
                         + ", ".join(RESERVED_BODY_KEYS) + ")")
    ap.add_argument("--temperature", type=finite_number, default=None,
                    help=f"the text model's temperature (default: {DEFAULT_TEMPERATURE:g}, or a models file's)")
    ap.add_argument("--user-agent", metavar="TEXT", default=None,
                    help=f"the User-Agent every model request sends (default: {USER_AGENT}; printable ASCII, at most 256)")
    ap.add_argument("--header", action="append", metavar="NAME=VALUE", default=None,
                    help=f"an extra header of the text model's requests (repeatable, at most {MAX_HEADERS}); {{session}} "
                         "in VALUE becomes an id made once per session; values are never printed")


SIDE_CAPABILITIES = ("decision", "embedding", "speech", "transcription")
ENDPOINT_CAPABILITIES = ("decision", "embedding")    # those that can be given as one whole URL (--<capability>-endpoint)


def add_capability_options(ap: argparse.ArgumentParser) -> None:
    """The models beyond the text model (`seed play`): a configuration file and per-capability overrides."""
    group = ap.add_argument_group("model capabilities (optional; keys come from SEED_* environment variables only)")
    group.add_argument("--models", type=Path, metavar="FILE",
                       help="a JSON configuration of the capabilities (theseed.llm.models); the options below override it")
    for capability in SIDE_CAPABILITIES:
        unused = " (configured, but seed play does not use it yet)" if capability in ("speech", "transcription") else ""
        group.add_argument(f"--{capability}-model", metavar="NAME", help=f"the {capability} model{unused}")
        group.add_argument(f"--{capability}-base-url", metavar="URL",
                           help=f"the {capability} endpoint (default: --base-url)")
    group.add_argument("--decision-endpoint", metavar="URL",
                       help="a typed-questions decision service at exactly this URL (with --decision-model)")
    group.add_argument("--decision-via-text", action="store_true",
                       help="answer decisions with the text model (memory recall filtering)")
    group.add_argument("--embedding-endpoint", metavar="URL",
                       help="the embedding endpoint as one whole URL, nothing appended (instead of --embedding-base-url)")
    group.add_argument("--embedding-dimensions", type=int, metavar="N", help="the vector size to ask for")


def add_save_options(ap: argparse.ArgumentParser) -> None:
    """Where `seed play` saves and remembers."""
    ap.add_argument("--save", type=Path, metavar="DIR", help="save the world to DIR/world.json (resumed when it exists)")
    ap.add_argument("--memory", type=Path, metavar="DIR",
                    help="keep NPC memory in DIR/memory/ (and save there too: --memory implies --save DIR)")
    ap.add_argument("--accept-pack-change", action="store_true",
                    help="resume a save although the world pack changed since it was written")


def add_preview_save_options(ap: argparse.ArgumentParser) -> None:
    """What `seed preview` reads (and never writes): the save it would resume and the memory it would recall from."""
    ap.add_argument("--save", type=Path, metavar="DIR",
                    help="preview the next turn of the save in DIR (its world.json is resumed; nothing is written)")
    ap.add_argument("--memory", type=Path, metavar="DIR",
                    help="show what the NPCs would recall from DIR/memory/ (and resume DIR's save); read only")
    ap.add_argument("--accept-pack-change", action="store_true",
                    help="preview a save although the world pack changed since it was written")


def add_world_options(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--seed", type=int, default=0,
                    help="seeds the engine's weather only; it is not sent to the model, whose replies vary from run to run")
    ap.add_argument("--start-minute", type=whole_minutes, default=0)
    ap.add_argument("--minutes-per-turn", type=whole_minutes, default=5)
    ap.add_argument("--no-plan", action="store_true", help="skip the planning call (the writer proposes flags)")


def build_parser() -> argparse.ArgumentParser:
    """The command line of `seed_runtime.py`."""
    ap = argparse.ArgumentParser(description="The Seed kernel runtime (narrative layer reference implementation)")
    ap.add_argument("--zone", type=Path, help="zone directory (README.md / environment.yaml / npcs/ / quests/)")
    add_pack_root(ap)
    ap.add_argument("--audit", type=Path, metavar="ROOT", help="validate every zone under ROOT (no LLM)")
    ap.add_argument("--strict", action="store_true", help="with --audit: exit 1 if any zone fails or none is found")
    ap.add_argument("--dry-run", action="store_true", help="print the planner and writer requests, no LLM")
    add_script(ap)
    add_model_options(ap)
    add_world_options(ap)
    return ap


def main(argv: list[str] | None = None) -> int:
    streams.utf8_output()
    ap = build_parser()
    return run(ap.parse_args(argv), ap)


# --------------------------------------------------------------------------- what the options do

def print_zone_errors(zone, consequence: str | None = "nothing will run") -> None:
    print("zone does not match the Seed formats" + (f"; {consequence}" if consequence else "") + ":", file=sys.stderr)
    for err in zone.errors:
        print(f"  - {safe_line(err)}", file=sys.stderr)


def print_preview(preview: dict) -> None:
    """The dry run as printed: the planner's request and schema, the note, the writer's request and schema."""
    if preview["planner"] is not None:
        for m in preview["planner"]["messages"]:
            print(f"===== planner/{m['role']} =====\n{display_text(m['content'])}\n")
        print("===== planner response_format =====\n"
              + display_text(json.dumps(preview["planner"]["schema"], ensure_ascii=False, indent=1)))
    if preview["note"]:
        print(preview["note"] + "\n")
    for m in preview["writer"]["messages"]:    # what is printed is escaped for the terminal; the messages are not touched
        print(f"===== writer/{m['role']} =====\n{display_text(m['content'])}\n")
    print("===== writer response_format（cast = 全部可登場 NPC；實際遊玩時為驗證後的登場名單）=====\n"
          + display_text(json.dumps(preview["writer"]["schema"], ensure_ascii=False, indent=1)))


def text_model_options(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """(base URL, model) of the text model without a models file: an option given on the command line, else the
    environment's default (SEED_LLM_BASE_URL, SEED_LLM_MODEL)."""
    return (args.base_url or os.environ.get(ENV_BASE_URL) or None, args.model or os.environ.get(ENV_MODEL) or None)


def _named_key(view: dict) -> bool:
    """Whether a section, seen with the file's top-level defaults, names a key variable of its own choosing."""
    return view.get("api_key_env", KEY_VARIABLE) != KEY_VARIABLE


def _destination(section: dict, default) -> str | None:
    """Where a section sends its requests, as ModelSet builds it: its endpoint (the whole URL), else its base_url, else
    `default` (the top-level base_url)."""
    if "endpoint" in section:
        return section["endpoint"]
    return section.get("base_url", default)


def _origin(url) -> tuple | None:
    return endpoint_origin(url) if isinstance(url, str) else None


def capability_config(args: argparse.Namespace, ap: argparse.ArgumentParser, extra: dict | None,
                      headers: tuple = ()) -> dict | None:
    """The configuration object `--models` and the options describe (None when neither a file nor a capability option
    is given). For every value: an option given on the command line, else the file's, else the environment's default
    (SEED_LLM_BASE_URL and SEED_LLM_MODEL, for the text model and as the default endpoint). `extra` is the parsed
    --extra-body, None when it was not given; `headers` (from --header) go to the text model, replacing the file's
    headers of the same names.

    A key variable and the file's headers go only where they were meant to. For each of the five capabilities, present
    in the file or not, the file alone gives it a host (scheme, host, port): its own endpoint or base_url, else the
    top-level base_url it would inherit. Its key variable (the one the file names, or the default SEED_LLM_API_KEY) and
    the file's headers of that capability go to that host only. When an option sends it to another host, the variable
    that holds the key for that host must be named, by --api-key-env or by the file's own entry for that host, and the
    file's headers of that capability stay behind (ap.error otherwise). When the file gives it no host at all, an option
    may give one (the user's choice: the file's key variable and headers go there), but the environment's default may
    not take a key variable the file names (only the default one) nor headers the file gives. --api-key-env names the
    key variable of every capability whose endpoint an option gives, and of the text model alone when no option gives
    an endpoint: never of a capability it was not given for."""
    given = [c for c in SIDE_CAPABILITIES if getattr(args, f"{c}_model", None) or getattr(args, f"{c}_base_url", None)
             or getattr(args, f"{c}_endpoint", None)]
    if not (getattr(args, "models", None) or given or getattr(args, "decision_via_text", False)
            or getattr(args, "embedding_dimensions", None) is not None):
        return None
    config: dict = {}
    if args.models is not None:
        try:
            config = parse_config(read_named(args.models, limit=MAX_CONFIG_BYTES).decode("utf-8"))
        except OSError as e:
            if e.errno == errno.EFBIG:
                ap.error(f"--models: the models file is larger than {MAX_CONFIG_BYTES // 1024} KiB")
            ap.error(f"--models: cannot be read ({e.strerror or type(e).__name__})")
        except UnicodeDecodeError as e:
            ap.error(f"--models: cannot be read ({type(e).__name__})")
        except ValueError as e:
            ap.error(f"--models: {e}")
    top = {k: config[k] for k in ("base_url", "api_key_env", "timeout", "user_agent") if k in config}
    filed = {name: dict(config[name]) for name in CAPABILITIES if isinstance(config.get(name), dict)}
    sections = {name: dict(section) for name, section in filed.items()}      # what the options make of them
    env_url, env_model = os.environ.get(ENV_BASE_URL) or None, os.environ.get(ENV_MODEL) or None
    key_option = getattr(args, "api_key_env", None)
    moved = {c for c in SIDE_CAPABILITIES if getattr(args, f"{c}_base_url", None) or getattr(args, f"{c}_endpoint", None)}
    moved |= {"text"} if args.base_url else set()
    keyed = moved or {"text"}                              # what --api-key-env names the key variable of

    # ---- the options, over the file, over the environment's defaults
    text_view = {**top, **sections.get("text", {})}
    model, url = args.model or text_view.get("model") or env_model, args.base_url or text_view.get("base_url") or env_url
    if model and url:
        text = sections.setdefault("text", {})
        if args.base_url:
            text["base_url"] = args.base_url
        elif not text_view.get("base_url"):              # the environment's default gives the host
            text["base_url"] = env_url
        text["model"] = model
        if args.temperature is not None:
            text["temperature"] = args.temperature
        if extra is not None:
            text["extra_body"] = extra
    if "base_url" not in top and (args.base_url or env_url):     # the default endpoint of a capability that gives none
        config["base_url"] = args.base_url or env_url
    for capability in SIDE_CAPABILITIES:
        model, url = getattr(args, f"{capability}_model", None), getattr(args, f"{capability}_base_url", None)
        if url:
            sections.setdefault(capability, {})["base_url"] = url
        if model:
            sections.setdefault(capability, {})["model"] = model
    for capability in ENDPOINT_CAPABILITIES:     # a service configured by its whole URL, instead of a base URL
        endpoint = getattr(args, f"{capability}_endpoint", None)
        if endpoint:
            if getattr(args, f"{capability}_base_url", None):
                ap.error(f"--{capability}-endpoint and --{capability}-base-url do not go together")
            section = sections.setdefault(capability, {})
            for key in ("base_url", "via"):
                section.pop(key, None)
            section["endpoint"] = endpoint
    if args.decision_via_text:
        if args.decision_endpoint:
            ap.error("--decision-via-text and --decision-endpoint do not go together")
        sections["decision"] = {"via": "text"}
    if args.embedding_dimensions is not None:
        sections.setdefault("embedding", {})["dimensions"] = args.embedding_dimensions
    if args.user_agent is not None:         # the option replaces every User-Agent the file sets
        config["user_agent"] = args.user_agent
        for section in sections.values():
            section.pop("user_agent", None)

    # ---- where each capability's key and the file's headers may go
    def key_for(origin) -> str | None:                     # the key variable the file names for a host it gives
        for view in (top, *({**top, **s} for s in filed.values())):
            where = _destination(view, None)
            if origin is not None and _origin(where) == origin:
                return view.get("api_key_env", KEY_VARIABLE)
        return None

    def chosen_by(name: str) -> str | None:                # who gave the capability the host it ends up with
        own = filed.get(name, {})
        if name in moved:
            return "option"
        if "endpoint" in own or "base_url" in own or "base_url" in top:
            return "file"
        if name != "text" and args.base_url:
            return "option"                                # --base-url, the default endpoint of the others
        return "environment" if env_url else None

    for name, section in sections.items():
        if "model" not in section or section.get("via") == "text":
            continue                                       # not built, or answered by the text model and its key
        before = _origin(_destination(filed.get(name, {}), top.get("base_url")))
        after = _origin(_destination(section, config.get("base_url")))
        named = key_option if name in keyed else None
        option = {"text": "--base-url"}.get(name) or (f"--{name}-endpoint" if "endpoint" in section and name in moved
                                                      else f"--{name}-base-url")
        if before is not None and after != before:         # an option sends it to another host than the file gives it
            key = named or key_for(after)
            if key is None:
                ap.error(f"{option} sends the {name} requests to another host than the models file gives them; name the "
                         "variable that holds the key for that host with --api-key-env SEED_<NAME>, or give that host in "
                         "the models file")
            section["api_key_env"] = key
            section.pop("headers", None)                   # the file's headers were for its host
            continue
        if before is None and chosen_by(name) == "environment":
            if _named_key({**top, **filed.get(name, {})}) and not named:
                ap.error(f"the models file names api_key_env for the {name} model but no base_url (or endpoint) for it: "
                         f"give one in the file or as an option ({ENV_BASE_URL} never decides where a key the file names "
                         "is sent)")
            if "headers" in filed.get(name, {}):
                ap.error(f"the models file gives headers for the {name} model but no base_url (or endpoint) for it: give "
                         f"one in the file or as an option ({ENV_BASE_URL} never decides where headers the file gives "
                         "are sent)")
        if named:
            section["api_key_env"] = named
    filed_headers = sections["text"].get("headers", {}) if "text" in sections else None
    if headers and isinstance(filed_headers, dict):     # --header: the text model's, over the file's of the same name
        names = {name.lower() for name, _ in headers}
        kept = {k: v for k, v in filed_headers.items() if k.lower() not in names}
        sections["text"]["headers"] = {**kept, **dict(headers)}
    config.update(sections)
    return config


def _same_directory(a: Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def run(args: argparse.Namespace, ap: argparse.ArgumentParser) -> int:
    """The runtime command on parsed arguments (see `build_parser`); `ap.error` reports a usage error."""
    if args.audit:
        report, code = run_audit(args.audit, args.strict, limits=ValidationLimits())
        print(report, file=sys.stderr if code == 2 else sys.stdout)
        return code
    if not args.zone:
        ap.error("--zone or --audit is required")
    memory_dir, save_dir = getattr(args, "memory", None), getattr(args, "save", None)
    if memory_dir is not None and save_dir is not None and not _same_directory(memory_dir, save_dir):
        ap.error("--memory keeps memory and the save in one directory: give it alone, or --save the same directory")
    save_dir = memory_dir if memory_dir is not None else save_dir
    lock = None
    if save_dir is None:
        zone = load_zone_at(args.zone, args.pack_root, limits=ValidationLimits())
    else:                       # the pack root is opened here, so the files the load reads can be locked to the save
        try:
            pack = PackRoot.open(args.pack_root if args.pack_root is not None else os.getcwd())
        except OSError as e:
            ap.error(f"--pack-root cannot be opened ({e.strerror or type(e).__name__})")
        with pack:
            pack.record_reads()
            zone = load_zone_at(args.zone, pack, limits=ValidationLimits())
            lock = pack_lock(pack.reads)
    if zone.errors:
        print_zone_errors(zone)
        return 2
    try:
        extra = parse_extra_body(args.extra_body) if args.extra_body is not None else None
    except ValueError as e:
        ap.error(f"--extra-body: {e}")
    key_variable = getattr(args, "api_key_env", None)
    if key_variable is not None and not KEY_VARIABLE_RE.match(key_variable):
        ap.error(f"--api-key-env: {BAD_KEY_VARIABLE}")
    if args.user_agent is not None:
        try:
            check_user_agent(args.user_agent)
        except ValueError as e:     # the message never quotes the value
            ap.error(f"--user-agent: {e}")
    try:
        headers = parse_header_options(args.header)
    except ValueError as e:         # nor does this one quote a name or a value
        ap.error(f"--header: {e}")
    world = World(zone, seed=args.seed, start_minute=args.start_minute)
    config = capability_config(args, ap, extra, headers)
    try:
        if config is None:
            base_url, model = text_model_options(args)
            temperature = args.temperature if args.temperature is not None else DEFAULT_TEMPERATURE
            models = OpenAICompatible(base_url, model, resolve_api_key(key_variable or KEY_VARIABLE), temperature,
                                      extra=extra or {}, user_agent=args.user_agent,
                                      headers=headers) if base_url and model else None
        else:
            models = ModelSet.from_config(config)
    except ValueError as e:     # the messages of these constructors never quote the value that was wrong
        ap.error(str(e))
    if save_dir is None:
        session = Session(world, models, plan=not args.no_plan, minutes_per_turn=args.minutes_per_turn)
        return play(args, session, zone)
    if args.dry_run:
        return preview_save(args, world, models, save_dir, lock, memory=memory_dir is not None)
    try:
        root = SaveRoot.open(save_dir, create=True)
    except OSError as e:
        print(f"the save directory cannot be used ({e.strerror or type(e).__name__})", file=sys.stderr)
        return 2
    with root:
        store = SqliteStore(root) if memory_dir is not None else None
        try:
            session = Session(world, models, memory=store, plan=not args.no_plan, minutes_per_turn=args.minutes_per_turn)
            game = SaveGame(root)
            resumed = False
            if game.exists():
                if not resume_or_report(game, session, lock, args.accept_pack_change):
                    return 2
                resumed = True
            return play(args, session, zone, game=game, lock=lock, resumed=resumed)
        finally:
            if store is not None:
                store.close()


def resume_or_report(game: SaveGame, session: Session, lock: dict | None, accept: bool) -> bool:
    """Resume `session` from `game` as `seed play` does; False (the reason printed) when it cannot be resumed."""
    try:
        warnings = game.resume(session, lock, accept_pack_change=accept)
    except PackChanged as changed:
        print("the world pack changed since this save was written:", file=sys.stderr)
        for change in changed.changes:
            print(f"  - {safe_line(change)}", file=sys.stderr)
        print("resume it anyway with --accept-pack-change, or start a new save elsewhere", file=sys.stderr)
        return False
    except SaveError as e:
        print(f"the save cannot be resumed: {safe_line(e)}", file=sys.stderr)
        return False
    for warning in warnings:
        print(f"warning: {safe_line(warning)}", file=sys.stderr)
    return True


def preview_save(args: argparse.Namespace, world: World, models, save_dir: Path, lock: dict | None, *,
                 memory: bool) -> int:
    """`seed preview --save DIR | --memory DIR`: the requests the next turn of that save would send, read only. The save
    is resumed as `seed play` resumes it (a changed pack stops it the same way), the memory is recalled through a
    read-only store (its index built in memory), and nothing in DIR is made, written, recorded or consolidated; a DIR
    that is not there is a new save, with nothing to resume and nothing remembered yet."""
    try:
        root = SaveRoot.open(save_dir)
    except FileNotFoundError:
        root = None
    except OSError as e:
        print(f"the save directory cannot be used ({e.strerror or type(e).__name__})", file=sys.stderr)
        return 2
    store = None
    try:
        if memory:
            store = SqliteStore(root, read_only=True) if root is not None else InMemoryStore()
        session = Session(world, models, memory=store, plan=not args.no_plan, minutes_per_turn=args.minutes_per_turn)
        if root is not None:
            game = SaveGame(root)
            if game.exists() and not resume_or_report(game, session, lock, args.accept_pack_change):
                return 2
        print_preview(session.preview(FIRST_ACTION))
        return 0
    finally:
        if store is not None and root is not None:
            store.close()
        if root is not None:
            root.close()


def save_now(game: SaveGame | None, session: Session, lock: dict | None) -> None:
    """Write the save after a turn or a command; a failure is said and play goes on (the last save stays whole)."""
    if game is None:
        return
    try:
        game.write(session, lock)
    except SaveError as e:          # a save that could not be read back: its own words, which quote no content
        print(f"（存檔失敗：{safe_line(e)}）", file=sys.stderr)
    except OSError as e:
        print(f"（存檔失敗：{error_category(e)}）", file=sys.stderr)


def play(args: argparse.Namespace, session: Session, zone, *, game: SaveGame | None = None, lock: dict | None = None,
         resumed: bool = False) -> int:
    """The dry run, or the play loop (with a save: written after every line, and a resumed one starts where it was)."""
    first = FIRST_ACTION
    if args.dry_run:
        print_preview(session.preview(first))
        return 0
    if not is_configured(session.llm):
        # say so before the banner, without a traceback: `seed play` has no --dry-run, `seed preview` is its dry run
        command, hint = (("seed play", "`seed preview` shows the prompts") if getattr(args, "parser", None) is not None
                         else ("seed_runtime.py", "--dry-run shows the prompts"))
        print(f"{command}: --base-url and --model are required to play; {hint}", file=sys.stderr)
        return 2

    lines = None
    if args.script:
        try:
            lines = read_named(args.script, limit=MAX_SCRIPT_BYTES).decode("utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as e:
            command = "seed play" if getattr(args, "parser", None) is not None else "seed_runtime.py"
            if isinstance(e, UnicodeDecodeError):
                what = "it is not UTF-8 text"
            elif e.errno == errno.EFBIG:
                what = f"it is larger than {MAX_SCRIPT_BYTES // 1024} KiB"
            else:
                what = e.strerror or type(e).__name__
            print(f"{command}: --script cannot be read ({what})", file=sys.stderr)
            return 2

    print(f"⚡ {safe_line(zone.world_name)} — {safe_line(zone.name)}\n{HELP.format(m=args.minutes_per_turn)}\n")
    if resumed:
        print(f"（讀取存檔：已進行 {session.turn} 回合｜{session.world.clock_text()}）\n")
    pending = [] if resumed else [first]
    while True:
        if pending:
            line = pending.pop(0)
        elif lines is not None:
            if not lines:
                break
            line = lines.pop(0).strip()
            if not line:
                continue
        else:
            try:
                line = input("\n> ").strip()
            except EOFError:
                break
        if lines is not None or line == first:
            print(f"\n> {display_text(line)}")
        if line in ("/quit", "/exit"):
            break
        if line == "/look":
            print("\n" + display_text(session.act("我停下來，仔細觀察周圍的環境。", advance=False).render()))
            save_now(game, session, lock)
            continue
        out = handle_command(session, line) if line.startswith("/") else None
        print(display_text(out) if out is not None else "\n" + display_text(session.act(line).render()))
        save_now(game, session, lock)
    return 0


def validate(args: argparse.Namespace) -> int:
    """`seed validate`: the zone's errors as the runtime lists them (status 2), or one line that it validates."""
    zone = load_zone_at(args.zone, args.pack_root, limits=ValidationLimits())
    if zone.errors:
        print_zone_errors(zone, None)
        return 2
    root = Path(os.path.realpath(args.pack_root if args.pack_root is not None else os.getcwd()))
    try:
        label = zone.path.relative_to(root).as_posix() or "."
    except ValueError:
        label = zone.path.name
    print(f"✓ {safe_line(zone.name)}（{safe_line(label)}）: matches the Seed formats")
    return 0
