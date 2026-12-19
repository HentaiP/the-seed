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
                                USER_AGENT, OpenAICompatible, check_endpoint_url, check_user_agent, endpoint_origin,
                                error_category, parse_extra_body, parse_header_options, resolve_api_key)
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
                    help=f"the variable that holds the key of every capability whose host an option or {ENV_BASE_URL} "
                         f"gives (default: {KEY_VARIABLE}); with a models file, needed for every such host it does not "
                         "give: a host the file gives takes the key the file names for it")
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
    """The errors a zone kept, and how many more were found than kept (a bounded validation counts every one)."""
    print("zone does not match the Seed formats" + (f"; {consequence}" if consequence else "") + ":", file=sys.stderr)
    for err in zone.errors:
        print(f"  - {safe_line(err)}", file=sys.stderr)
    print_unlisted(zone)


def print_unlisted(zone) -> None:
    """One line for the errors a zone counted but kept no message of, when there are any."""
    unlisted = zone.error_total - len(zone.errors)
    if unlisted > 0:
        more = " more" if zone.errors else ""
        print(f"  - … {unlisted}{more} {'error is' if unlisted == 1 else 'errors are'} not listed", file=sys.stderr)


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


def _origin(url) -> tuple | None:
    return endpoint_origin(url) if isinstance(url, str) else None


def _destination(section: dict, default) -> str | None:
    """Where a section sends its requests, as ModelSet builds it: its endpoint (the whole URL), else its base_url, else
    `default` (the top-level base_url)."""
    if "endpoint" in section:
        return section["endpoint"]
    return section.get("base_url", default)


def check_models_file(config: dict) -> None:
    """What a models file says about where requests go, checked before an option or the environment is put together
    with it (ValueError, whose message quotes no value): every base_url and endpoint it gives is an http(s) URL with a
    host (`check_endpoint_url`; null is not one: leave the key out to take the default), every api_key_env names a
    SEED_<NAME> variable, and a decision answered by the text model gives neither headers nor an endpoint of its own. So
    the host the file gives a capability is exactly the one it wrote, never one put in its place afterwards."""
    places = [("", config, ("base_url",))]
    places += [(f"{name}: ", config[name], ("base_url", "endpoint") if name in ENDPOINT_CAPABILITIES else ("base_url",))
               for name in CAPABILITIES if isinstance(config.get(name), dict)]
    for label, place, keys in places:
        for key in keys:
            if key not in place:
                continue
            if not isinstance(place[key], str):
                raise ValueError(f"{label}{key} must be text (leave it out to take the default)")
            problem = None
            try:
                check_endpoint_url(place[key])
            except ValueError as e:
                problem = str(e)
            if problem is not None:     # raised here, outside the handler: nothing of the parser's is kept
                raise ValueError(f"{label}{problem}")
        variable = place.get("api_key_env", KEY_VARIABLE)
        if not isinstance(variable, str) or not KEY_VARIABLE_RE.match(variable):
            raise ValueError(f"{label}{BAD_KEY_VARIABLE}")
    decision = config.get("decision")
    if isinstance(decision, dict) and decision.get("via") == "text":
        for key in ("headers", "endpoint"):
            if key in decision:
                raise ValueError(f"decision: via text and {key} do not go together (it sends what the text model sends)")


def _file_keys(top: dict, filed: dict) -> list[tuple]:
    """(origin, key variable) for every host a models file gives: the top-level base_url with the top-level api_key_env,
    and each section's own host (its endpoint or base_url, else the top-level base_url it inherits) with its own
    api_key_env, else the top level's (SEED_LLM_API_KEY when neither names one). A decision answered by the text model
    sends nothing of its own."""
    default = top.get("api_key_env", KEY_VARIABLE)
    found = [(_origin(top["base_url"]), default)] if "base_url" in top else []
    for section in filed.values():
        where = _destination(section, top.get("base_url"))
        if where is not None and section.get("via") != "text":
            found.append((_origin(where), section.get("api_key_env", default)))
    return found


def _put_together(args: argparse.Namespace, ap: argparse.ArgumentParser, top: dict, sections: dict, extra: dict | None,
                  env_url: str | None, env_model: str | None) -> dict:
    """Where every capability's requests go, put together from the options, the models file and the environment's
    defaults as one operation: `sections` (the file's, copied) are changed in place, and the result says who gave each
    capability its host: {name: (source, option)}, source "option", "file" or "environment", or None when nothing gives
    one (or a decision is answered by the text model); option the one that gave it, for messages.

    An option for a capability's destination replaces everything the file says about it: --<capability>-base-url a
    whole endpoint and `via: text` too, --<capability>-endpoint a base_url and `via: text`, --decision-model `via: text`
    (a model of its own is a decision service), --decision-via-text the whole decision section; options that contradict
    each other stop here (ap.error). Without an option, a capability takes the file's own host, else the file's
    top-level base_url, else --base-url (the default host of the others), else SEED_LLM_BASE_URL."""
    decision = (("--decision-model", getattr(args, "decision_model", None)),
                ("--decision-base-url", getattr(args, "decision_base_url", None)),
                ("--decision-endpoint", getattr(args, "decision_endpoint", None)))
    clash = [option for option, value in decision if value]
    if getattr(args, "decision_via_text", False) and clash:
        ap.error(f"--decision-via-text and {clash[0]} do not go together")
    for capability in ENDPOINT_CAPABILITIES:
        if getattr(args, f"{capability}_endpoint", None) and getattr(args, f"{capability}_base_url", None):
            ap.error(f"--{capability}-endpoint and --{capability}-base-url do not go together")
    if getattr(args, "decision_via_text", False):
        sections["decision"] = {"via": "text"}
    routes: dict = {}
    for capability in SIDE_CAPABILITIES:
        url, endpoint = getattr(args, f"{capability}_base_url", None), getattr(args, f"{capability}_endpoint", None)
        model = getattr(args, f"{capability}_model", None)
        if url or endpoint:
            section = sections.setdefault(capability, {})
            for key in ("base_url", "endpoint", "via"):
                section.pop(key, None)
            section["endpoint" if endpoint else "base_url"] = endpoint or url
            routes[capability] = ("option", f"--{capability}-endpoint" if endpoint else f"--{capability}-base-url")
        if model:
            section = sections.setdefault(capability, {})
            section.pop("via", None)
            section["model"] = model
    if getattr(args, "embedding_dimensions", None) is not None:
        sections.setdefault("embedding", {})["dimensions"] = args.embedding_dimensions

    text_view = {**top, **sections.get("text", {})}
    model = args.model or text_view.get("model") or env_model
    if args.base_url:
        url, routes["text"] = args.base_url, ("option", "--base-url")
    elif "base_url" in text_view:
        url, routes["text"] = text_view["base_url"], ("file", None)
    else:
        url, routes["text"] = env_url, ("environment" if env_url else None, None)
    if model and url:
        text = sections.setdefault("text", {})
        if routes["text"][0] != "file":
            text["base_url"] = url
        text["model"] = model
        if args.temperature is not None:
            text["temperature"] = args.temperature
        if extra is not None:
            text["extra_body"] = extra
    for capability in SIDE_CAPABILITIES:
        section = sections.get(capability)
        if capability in routes or section is None:
            continue
        if section.get("via") == "text":
            routes[capability] = (None, None)                  # answered by the text model: its host, its key
        elif "endpoint" in section or "base_url" in section or "base_url" in top:
            routes[capability] = ("file", None)                # its own host, else the top-level one it inherits
        elif args.base_url:
            section["base_url"], routes[capability] = args.base_url, ("option", "--base-url")
        elif env_url:
            section["base_url"], routes[capability] = env_url, ("environment", None)
        else:
            routes[capability] = (None, None)
    return routes


def _bind_keys(args: argparse.Namespace, ap: argparse.ArgumentParser, top: dict, filed: dict | None, sections: dict,
               routes: dict) -> None:
    """The key variable and the headers of every capability that sends requests of its own, once `_put_together` has
    decided where they go: the one place that decides where a key and a header may go. `filed` is the models file's
    sections as written (None without a file).

    With a models file, the key variable it gives a capability (its own api_key_env, else the top level's, else
    SEED_LLM_API_KEY) and the headers it gives it are bound to the host the file gives that capability (its own
    endpoint or base_url, else the top-level base_url): they stay only when the capability's requests end up at that
    host (scheme, host and port). Every other capability - its host from an option or SEED_LLM_BASE_URL, or one the
    file gives no host - loses the file's headers and takes the key variable --api-key-env names, else the one the file
    itself gives that very host (when it gives exactly one), else seed play stops (ap.error). --api-key-env names the key
    of those capabilities, and of one an option sends to the file's own host; never of one whose URL the file gives, and
    naming it where it binds nothing is an error. Without a models file there is no key or header of a file to keep:
    --api-key-env, else SEED_LLM_API_KEY."""
    key_option = getattr(args, "api_key_env", None)
    bindings = _file_keys(top, filed) if filed is not None else []
    taken = False
    for name, section in sections.items():
        source, option = routes.get(name, (None, None))
        if "model" not in section or section.get("via") == "text" or source is None:
            continue        # not built; answered by the text model (its key, its headers); or no host (ModelSet says so)
        final = _origin(_destination(section, top.get("base_url")))
        bound = _origin(_destination(filed.get(name, {}), top.get("base_url"))) if filed is not None else None
        if bound is not None and final == bound:           # the host the file gives it: the file's key and headers
            if source == "option" and key_option:
                section["api_key_env"], taken = key_option, True
            continue
        section.pop("headers", None)                       # the file's headers were for the file's host only
        if key_option:
            section["api_key_env"], taken = key_option, True
            continue
        if filed is None:
            continue                                       # no file: SEED_LLM_API_KEY
        keys = {key for origin, key in bindings if origin == final}
        if len(keys) != 1:
            ap.error(f"{option or ENV_BASE_URL} sends the {name} requests to a host the models file does not give them; "
                     "name the variable that holds the key for that host with --api-key-env SEED_<NAME>, or give that "
                     "host in the models file")
        section["api_key_env"] = keys.pop()
    if key_option and not taken:
        ap.error(f"--api-key-env names the key for a host an option or {ENV_BASE_URL} gives, and no capability is sent to "
                 "one: a host the models file gives takes the key the file names for it (api_key_env)")


def capability_config(args: argparse.Namespace, ap: argparse.ArgumentParser, extra: dict | None,
                      headers: tuple = ()) -> dict | None:
    """The configuration object `--models` and the options describe (None when neither a file nor a capability option
    is given). For every value: an option given on the command line, else the file's, else the environment's default
    (SEED_LLM_BASE_URL and SEED_LLM_MODEL, for the text model and as the default host). `extra` is the parsed
    --extra-body, None when it was not given; `headers` (from --header) go to the text model, replacing the file's
    headers of the same names.

    The file is checked first (`check_models_file`); then where each capability's requests go is put together as one
    operation (`_put_together`), and only then is it decided which key and which headers go with them (`_bind_keys`): a
    key variable and a header of the file go only to the host the file gives that capability, and any other host needs
    its key named by --api-key-env. Usage errors go through ap.error."""
    given = [c for c in SIDE_CAPABILITIES if getattr(args, f"{c}_model", None) or getattr(args, f"{c}_base_url", None)
             or getattr(args, f"{c}_endpoint", None)]
    if not (getattr(args, "models", None) or given or getattr(args, "decision_via_text", False)
            or getattr(args, "embedding_dimensions", None) is not None):
        return None
    config: dict = {}
    if args.models is not None:
        try:
            config = parse_config(read_named(args.models, limit=MAX_CONFIG_BYTES).decode("utf-8"))
            check_models_file(config)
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
    routes = _put_together(args, ap, top, sections, extra, env_url, env_model)
    _bind_keys(args, ap, top, filed if args.models is not None else None, sections, routes)
    if args.user_agent is not None:         # the option replaces every User-Agent the file sets
        config["user_agent"] = args.user_agent
        for section in sections.values():
            section.pop("user_agent", None)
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
        from theseed.nexus.profiles import audit_problem       # each world pack's conversion_profile, checked too
        report, code = run_audit(args.audit, args.strict, limits=ValidationLimits(), profile_check=audit_problem)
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
    if not zone.valid:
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
    lines = None
    if not args.dry_run:        # before a save is opened, made or resumed: a refused command changes nothing
        code, lines = ready_to_play(args, models)
        if code is not None:
            return code
    if save_dir is None:
        session = Session(world, models, plan=not args.no_plan, minutes_per_turn=args.minutes_per_turn)
        return play(args, session, zone, lines=lines)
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
            else:                       # a new save: what its memory holds of a turn its world never saved goes
                for note in game.start(session):
                    print(f"warning: {safe_line(note)}", file=sys.stderr)
            return play(args, session, zone, game=game, lock=lock, resumed=resumed, lines=lines)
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
    read-only store (its index built in memory) as the resumed play holds it, nothing of a turn later than the save
    (or than turn 0, without world.json) shown, and nothing in DIR is made, written, recorded or consolidated; a DIR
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
            if game.exists():
                if not resume_or_report(game, session, lock, args.accept_pack_change):
                    return 2
            else:                       # shown as the new save `seed play` would begin
                game.start(session)
        print_preview(session.preview(FIRST_ACTION))
        return 0
    finally:
        if store is not None and root is not None:
            store.close()
        if root is not None:
            root.close()


def save_now(game: SaveGame | None, session: Session, lock: dict | None) -> None:
    """Write the save after a turn or a command; a failure is said and play goes on (the last save stays whole, and the
    memory of the turns it does not hold is discarded: `SaveGame.write`, whose notes are said too)."""
    if game is None:
        return
    try:
        game.write(session, lock)
    except SaveError as e:          # a save that could not be read back: its own words, which quote no content
        print(f"（存檔失敗：{safe_line(e)}）", file=sys.stderr)
        for note in getattr(e, "__notes__", ()):
            print(safe_line(note), file=sys.stderr)
    except OSError as e:
        print(f"（存檔失敗：{error_category(e)}）", file=sys.stderr)
        for note in getattr(e, "__notes__", ()):
            print(safe_line(note), file=sys.stderr)


def ready_to_play(args: argparse.Namespace, models) -> tuple[int | None, list[str] | None]:
    """What play needs, checked before anything is opened for writing: (None, the lines of --script, or None without
    one) when it can play; (2, None), the reason printed, when it cannot: no configured text model, or a --script that
    cannot be read (missing, not UTF-8, larger than MAX_SCRIPT_BYTES). `run` asks it before a save is opened, made or
    resumed, so a command it refuses makes no directory, writes nothing and brings no memory back to a save."""
    command = "seed play" if getattr(args, "parser", None) is not None else "seed_runtime.py"
    llm = models if models is None or hasattr(models, "chat_json") else getattr(models, "text", None)
    if not is_configured(llm):
        # said without a traceback: `seed play` has no --dry-run, `seed preview` is its dry run
        hint = "`seed preview` shows the prompts" if command == "seed play" else "--dry-run shows the prompts"
        print(f"{command}: --base-url and --model are required to play; {hint}", file=sys.stderr)
        return 2, None
    if not args.script:
        return None, None
    try:
        return None, read_named(args.script, limit=MAX_SCRIPT_BYTES).decode("utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        if isinstance(e, UnicodeDecodeError):
            what = "it is not UTF-8 text"
        elif e.errno == errno.EFBIG:
            what = f"it is larger than {MAX_SCRIPT_BYTES // 1024} KiB"
        else:
            what = e.strerror or type(e).__name__
    print(f"{command}: --script cannot be read ({what})", file=sys.stderr)
    return 2, None


def play(args: argparse.Namespace, session: Session, zone, *, game: SaveGame | None = None, lock: dict | None = None,
         resumed: bool = False, lines: list[str] | None = None) -> int:
    """The dry run, or the play loop (with a save: written after every line, and a resumed one starts where it was) on
    the lines of --script (`ready_to_play` read them before the save was opened), or on the terminal without them."""
    first = FIRST_ACTION
    if args.dry_run:
        print_preview(session.preview(first))
        return 0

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
    if not zone.valid:
        print_zone_errors(zone, None)
        return 2
    root = Path(os.path.realpath(args.pack_root if args.pack_root is not None else os.getcwd()))
    try:
        label = zone.path.relative_to(root).as_posix() or "."
    except ValueError:
        label = zone.path.name
    print(f"✓ {safe_line(zone.name)}（{safe_line(label)}）: matches the Seed formats")
    return 0
