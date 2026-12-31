"""Conversion profiles: the data that says how a world takes avatars in (`seed/profiles/<id>.yaml`).

A world pack names its profile in `nexus_compatibility.conversion_profile`; `load_profile(id)` reads it, checked whole
against the format below, with the canonical skill domains of `domains.yaml` (`load_domains`). Nothing about a world is
written in code. The three demonstration worlds of the v1 converter have v2 profiles like any other (`legacy_v1: true`);
the v1 converter itself keeps main's frozen table (`theseed.nexus.convert`), which these profiles agree with.

    nexus_profile: 1                    # the format version
    profile_id: standard_melee_v1       # the file's own name, [a-z0-9_]{1,64}
    display_name: ...
    status: stable | provisional | demo
    legacy_v1: false                    # true: the v2 profile of a v1 converter target (same id, same mapped skills)
    skills:
      cap: 1000                         # no converted proficiency exceeds it
      default_ratio: 0.85               # a domain the map does not list keeps its name at this ratio; null: suspended
      map: {one_handed_sword: {local: melee_blade, ratio: 0.95}, ...}     # ratios in (0, 1]: never inflation
                                        # returns: false on an entry: progress made elsewhere in that domain is not
                                        # taken back home (default true; see exchange.import_avatar)
      suspend: {categories: [magic], domains: []}                          # kept whole, never converted
    appearance:
      height_cm: {min: 140, max: 210}   # a height outside is clamped into it (the original is kept)
      proportions: {min: 0.8, max: 1.25}
    transfer:                           # fixed: neither ever leaves its world
      currency: stays_in_origin
      world_exclusive_items: stays_in_origin
    currency: {...}                     # optional, informational
    notes: ...                          # optional, informational

The files are read through `theseed.fs` (a pinned directory, no link followed, a bounded read) and parsed by the Seed
YAML loader (a SafeLoader: no tags that build objects, no anchors or aliases, no repeated key). A profile id is checked
against `PROFILE_ID_RE` before any path is made from it, so no id names a file outside the profiles directory.

The profiles directory is the one this package ships (`default_dir()`, a copy of the repository's `seed/profiles/*.yaml`
that the tests hold equal to it) unless a directory is given.
"""

from __future__ import annotations

import errno
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from theseed.core.errors import BudgetSpent
from theseed.core.limits import ValidationLimits
from theseed.core.text import bounded_repr
from theseed.fs import PackRoot
from theseed.pack.yaml_loader import load_yaml

PROFILE_ID_RE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
DOMAIN_RE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
LOCAL_SKILL_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
FORMAT_VERSION = 1
STATUSES = ("stable", "provisional", "demo")
STAYS = "stays_in_origin"
MAX_FILE_BYTES = 65_536
MAX_PROFILES = 256                   # profiles one directory may hold
HEIGHT_LIMITS = (50.0, 300.0)        # what a packet may carry at all (cm)
PROPORTION_LIMITS = (0.5, 2.0)
PROFILE_KEYS = {"nexus_profile", "profile_id", "display_name", "status", "legacy_v1", "revision", "skills",
                "appearance", "transfer", "currency", "notes"}
REQUIRED_KEYS = ("nexus_profile", "profile_id", "display_name", "status", "skills", "appearance", "transfer")


class ProfileError(ValueError):
    """A profile (or the domain list) that is missing or does not follow the format; `missing` tells which."""

    def __init__(self, message: str, *, missing: bool = False):
        super().__init__(message)
        self.missing = missing


@dataclass(frozen=True)
class Domains:
    """The canonical skill domains: name -> category, and the categories."""

    categories: tuple[str, ...]
    domains: dict[str, str]

    def category(self, domain: str) -> str | None:
        return self.domains.get(domain)


@dataclass(frozen=True)
class Profile:
    profile_id: str
    display_name: str
    status: str
    legacy_v1: bool
    cap: int
    default_ratio: float | None
    skill_map: dict[str, tuple[str, float]]            # canonical domain -> (local skill, ratio)
    suspend_categories: frozenset[str]
    suspend_domains: frozenset[str]
    height_cm: tuple[float, float]
    proportions: tuple[float, float]
    domains: Domains = field(repr=False, compare=False, default=None)  # type: ignore[assignment]
    no_return: frozenset[str] = frozenset()             # mapped domains marked `returns: false`

    def returns(self, domain: str) -> bool:
        """Whether progress made elsewhere in `domain` is taken back when an avatar of this world comes home."""
        return domain not in self.no_return

    def suspends(self, domain: str, extra_categories: frozenset[str] = frozenset()) -> bool:
        """Whether this profile (with `extra_categories`, what the world's ruleset adds) holds `domain` suspended."""
        if domain in self.suspend_domains:
            return True
        category = self.domains.category(domain) if self.domains is not None else None
        return category is not None and category in (self.suspend_categories | extra_categories)

    def local_for(self, domain: str) -> tuple[str, float] | None:
        """The local skill and ratio a canonical domain becomes here, None when it has none (it is then suspended).
        A domain this profile suspends keeps no name by `default_ratio`: it has no local skill here."""
        if domain in self.skill_map:
            return self.skill_map[domain]
        if self.default_ratio is not None and self.domains is not None and domain in self.domains.domains \
                and not self.suspends(domain):
            return domain, self.default_ratio
        return None

    def domain_of(self, local: str) -> str | None:
        """The canonical domain a local skill of this world stands for (the reverse of `local_for`), or None."""
        for domain, (name, _) in self.skill_map.items():
            if name == local:
                return domain
        if self.default_ratio is not None and self.domains is not None and local in self.domains.domains \
                and local not in self.skill_map and not self.suspends(local):
            return local                # a local skill named as a domain suspended here stands for no domain
        return None


def default_dir() -> Path:
    """The profiles this package ships."""
    return Path(__file__).resolve().parent / "profiles"


def check_profile_id(value: Any) -> str:
    """`value` when it is a profile id ([a-z0-9_]{1,64}), else ProfileError. Checked before any path is made from it."""
    if not isinstance(value, str) or not PROFILE_ID_RE.match(value):
        raise ProfileError(f"profile id {bounded_repr(value)} must match [a-z0-9_]{{1,64}}")
    return value


def _decode_yaml(raw: bytes, what: str) -> Any:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ProfileError(f"{what}: not UTF-8") from None
    try:
        return load_yaml(text, ValidationLimits())
    except yaml.YAMLError as exc:
        raise ProfileError(f"{what}: does not parse ({str(exc).splitlines()[0][:160]})") from None


def _read_at(root: PackRoot, name: str, what: str) -> Any:
    """The YAML file `name` of the open profiles directory `root`, parsed (ProfileError)."""
    try:
        raw = root.read_bytes(name, limit=MAX_FILE_BYTES)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise ProfileError(f"{what}: not found", missing=True) from None
        if exc.errno == errno.EFBIG:
            raise ProfileError(f"{what}: larger than {MAX_FILE_BYTES // 1024} KiB") from None
        raise ProfileError(f"{what}: cannot be read ({exc.strerror or type(exc).__name__})") from None
    return _decode_yaml(raw, what)


def _open_dir(directory: Path | None) -> PackRoot:
    base = Path(directory) if directory is not None else default_dir()
    try:
        return PackRoot.open(base)
    except OSError as exc:
        raise ProfileError(f"the profiles directory cannot be opened ({exc.strerror or type(exc).__name__})",
                           missing=True) from None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value \
        and value not in (float("inf"), float("-inf"))


def _is_format(value: Any) -> bool:
    """`value` is the format number itself: an int, not `true` (which Python counts as 1) nor `1.0`."""
    return type(value) is int and value == FORMAT_VERSION


def _range(value: Any, where: str, limits: tuple[float, float]) -> tuple[float, float]:
    low, high = limits
    if not isinstance(value, dict) or set(value) != {"min", "max"} or not all(_number(v) for v in value.values()):
        raise ProfileError(f"{where} must be {{min: number, max: number}}")
    lo, hi = float(value["min"]), float(value["max"])
    if not low <= lo <= hi <= high:
        raise ProfileError(f"{where} must satisfy {low:g} <= min <= max <= {high:g}")
    return lo, hi


def load_domains(directory: Path | None = None) -> Domains:
    """The canonical skill domains (`domains.yaml`), checked, or ProfileError."""
    with _open_dir(directory) as root:
        return load_domains_at(root)


def load_domains_at(root: PackRoot) -> Domains:
    return parse_domains(_read_at(root, "domains.yaml", "domains.yaml"))


def _no_type_error(where: str, check, *args):
    """`check(*args)`, a TypeError, AttributeError, KeyError, ValueError or OverflowError (a number too large for a
    float, such as 10**400 given as an already parsed int) it meets on a value of the wrong kind made a ProfileError:
    whatever a document holds, it is refused with a ProfileError, never with another exception."""
    try:
        return check(*args)
    except ProfileError:
        raise
    except (TypeError, AttributeError, KeyError, ValueError, OverflowError) as exc:
        raise ProfileError(f"{where}: does not follow the format ({type(exc).__name__})") from None


def parse_domains(data: Any) -> Domains:
    """The domain list (`domains.yaml`, already parsed) checked against its format, or ProfileError."""
    return _no_type_error("domains.yaml", _parse_domains, data)


def _parse_domains(data: Any) -> Domains:
    if not isinstance(data, dict) or not _is_format(data.get("nexus_domains")):
        raise ProfileError(f"domains.yaml: must be a mapping with nexus_domains: {FORMAT_VERSION}")
    if set(data) - {"nexus_domains", "categories", "domains"}:
        raise ProfileError("domains.yaml: only nexus_domains, categories and domains are allowed")
    categories = data.get("categories")
    if not isinstance(categories, dict) or not categories or not all(
            isinstance(c, str) and DOMAIN_RE.match(c) and isinstance(label, str) for c, label in categories.items()):
        raise ProfileError("domains.yaml: categories must map [a-z0-9_] names to labels")
    domains = data.get("domains")
    if not isinstance(domains, dict) or not domains:
        raise ProfileError("domains.yaml: domains must be a non-empty mapping")
    out: dict[str, str] = {}
    for name, entry in domains.items():
        if not isinstance(name, str) or not DOMAIN_RE.match(name):
            raise ProfileError(f"domains.yaml: domain {bounded_repr(name)} must match [a-z0-9_]{{1,64}}")
        if not isinstance(entry, dict) or set(entry) - {"category", "label"} \
                or not isinstance(entry.get("category"), str) or entry["category"] not in categories \
                or not isinstance(entry.get("label", ""), str):
            raise ProfileError(f"domains.yaml: {name} must be {{category: one of categories, label: text}}")
        out[name] = entry["category"]
    return Domains(tuple(categories), out)


def parse_profile(data: Any, profile_id: str, domains: Domains) -> Profile:
    """A profile document (already parsed) checked against the format, or ProfileError naming the first problem: a value
    of the wrong kind anywhere in it is a ProfileError too, never accepted as something else, never a TypeError."""
    return _no_type_error(f"{profile_id}.yaml", _parse_profile, data, profile_id, domains)


def _list_of(value: Any, where: str, known, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v in known for v in value):
        raise ProfileError(f"{where} must list {what} of domains.yaml")
    return value


def _parse_profile(data: Any, profile_id: str, domains: Domains) -> Profile:
    where = f"{profile_id}.yaml"
    if not isinstance(data, dict):
        raise ProfileError(f"{where}: must be a mapping")
    unknown = sorted(str(k) for k in set(data) - PROFILE_KEYS)
    if unknown:
        raise ProfileError(f"{where}: unknown keys {', '.join(bounded_repr(k) for k in unknown[:5])}")
    for key in REQUIRED_KEYS:
        if key not in data:
            raise ProfileError(f"{where}: {key} is required")
    if not _is_format(data["nexus_profile"]):
        raise ProfileError(f"{where}: nexus_profile must be {FORMAT_VERSION}")
    if data["profile_id"] != profile_id:
        raise ProfileError(f"{where}: profile_id must be the file's name ({profile_id})")
    name = data["display_name"]
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ProfileError(f"{where}: display_name must be a non-empty text of at most 80 characters")
    if data["status"] not in STATUSES:
        raise ProfileError(f"{where}: status must be one of {', '.join(STATUSES)}")
    legacy = data.get("legacy_v1", False)
    if not isinstance(legacy, bool):
        raise ProfileError(f"{where}: legacy_v1 must be true or false")
    if "revision" in data and (isinstance(data["revision"], bool) or not isinstance(data["revision"], int)
                               or data["revision"] < 1):
        raise ProfileError(f"{where}: revision must be a positive integer")
    if "notes" in data and not isinstance(data["notes"], str):
        raise ProfileError(f"{where}: notes must be text")
    if "currency" in data and not isinstance(data["currency"], dict):
        raise ProfileError(f"{where}: currency must be a mapping")

    skills = data["skills"]
    if not isinstance(skills, dict) or set(skills) - {"cap", "default_ratio", "map", "suspend"} or "cap" not in skills:
        raise ProfileError(f"{where}: skills must be {{cap, default_ratio, map, suspend}}")
    cap = skills["cap"]
    if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= 1000:
        raise ProfileError(f"{where}: skills.cap must be an integer in 1..1000")
    default_ratio = skills.get("default_ratio")
    if default_ratio is not None and (not _number(default_ratio) or not 0 < default_ratio <= 1):
        raise ProfileError(f"{where}: skills.default_ratio must be a number in (0, 1] or null")
    mapping = skills.get("map", {})               # absent: none; present: a mapping (null, false or a list is no map)
    if not isinstance(mapping, dict):
        raise ProfileError(f"{where}: skills.map must be a mapping")
    skill_map: dict[str, tuple[str, float]] = {}
    no_return: set[str] = set()
    locals_seen: set[str] = set()
    for domain, entry in mapping.items():
        if not isinstance(domain, str) or domain not in domains.domains:
            raise ProfileError(f"{where}: skills.map: {bounded_repr(domain)} is not a domain of domains.yaml")
        if not isinstance(entry, dict) or not {"local", "ratio"} <= set(entry) <= {"local", "ratio", "returns"}:
            raise ProfileError(f"{where}: skills.map.{domain} must be {{local: name, ratio: number, "
                               "returns: true|false (optional)}}")
        if not isinstance(entry.get("returns", True), bool):
            raise ProfileError(f"{where}: skills.map.{domain}.returns must be true or false")
        if entry.get("returns", True) is False:
            no_return.add(domain)
        local, ratio = entry["local"], entry["ratio"]
        if not isinstance(local, str) or not LOCAL_SKILL_RE.match(local):
            raise ProfileError(f"{where}: skills.map.{domain}.local must match [a-z][a-z0-9_]{{0,63}}")
        if not _number(ratio) or not 0 < ratio <= 1:
            raise ProfileError(f"{where}: skills.map.{domain}.ratio must be a number in (0, 1] (no inflation)")
        if local in locals_seen:
            raise ProfileError(f"{where}: skills.map: two domains become the local skill {local}")
        locals_seen.add(local)
        skill_map[domain] = (local, ratio)
    suspend = skills.get("suspend", {})
    if not isinstance(suspend, dict) or set(suspend) - {"categories", "domains"}:
        raise ProfileError(f"{where}: skills.suspend must be {{categories: [...], domains: [...]}}")
    categories = _list_of(suspend.get("categories", []), f"{where}: skills.suspend.categories", domains.categories,
                          "categories")
    suspended = _list_of(suspend.get("domains", []), f"{where}: skills.suspend.domains", domains.domains, "domains")
    for domain in skill_map:
        if domain in suspended or domains.category(domain) in categories:
            raise ProfileError(f"{where}: {domain} is both mapped and suspended")
    if default_ratio is not None:
        # A domain the map does not list keeps its own name (at default_ratio) unless suspended: a map entry may not
        # take that name for another domain, or two domains would become one local skill (and leave as the wrong one).
        for domain, (local, _) in skill_map.items():
            if local in domains.domains and local not in skill_map and local not in suspended \
                    and domains.category(local) not in categories:
                raise ProfileError(f"{where}: skills.map.{domain}.local is {local}, the name the domain {local} keeps "
                                   f"by default_ratio: two domains would become the local skill {local} (map or "
                                   f"suspend {local} too, or give {domain} another name)")

    appearance = data["appearance"]
    if not isinstance(appearance, dict) or set(appearance) != {"height_cm", "proportions"}:
        raise ProfileError(f"{where}: appearance must be {{height_cm: {{min, max}}, proportions: {{min, max}}}}")
    height = _range(appearance["height_cm"], f"{where}: appearance.height_cm", HEIGHT_LIMITS)
    proportions = _range(appearance["proportions"], f"{where}: appearance.proportions", PROPORTION_LIMITS)

    transfer = data["transfer"]
    if transfer != {"currency": STAYS, "world_exclusive_items": STAYS}:
        raise ProfileError(f"{where}: transfer must be {{currency: {STAYS}, world_exclusive_items: {STAYS}}}: "
                           "currency and world-exclusive items never leave their world")
    return Profile(profile_id, name, data["status"], legacy, cap, default_ratio, skill_map, frozenset(categories),
                   frozenset(suspended), height, proportions, domains, frozenset(no_return))


def load_profile(profile_id: Any, directory: Path | None = None, domains: Domains | None = None) -> Profile:
    """The profile `profile_id` from `directory` (default: the shipped profiles), checked, or ProfileError
    (`missing` set when there is no such file)."""
    check_profile_id(profile_id)
    with _open_dir(directory) as root:
        if domains is None:
            domains = load_domains_at(root)
        data = _read_at(root, f"{profile_id}.yaml", f"conversion profile {profile_id}")
    return parse_profile(data, profile_id, domains)


def _list_at(root: PackRoot) -> list[str]:
    """The profile ids of the open directory `root`; ProfileError when it cannot be listed (no permission, more
    entries than the listing's budget, any other OSError), never another exception."""
    try:
        names = [entry.name for entry in root.listdir(".", limit=MAX_PROFILES + 16)]
    except BudgetSpent:
        raise ProfileError(f"the profiles directory holds more than {MAX_PROFILES + 16} entries, so it is not "
                           "listed") from None
    except OSError as exc:
        raise ProfileError(f"the profiles directory cannot be listed ({exc.strerror or type(exc).__name__})") \
            from None
    return sorted(n[:-5] for n in names
                  if n.endswith(".yaml") and n != "domains.yaml" and PROFILE_ID_RE.match(n[:-5]))


def list_profiles(directory: Path | None = None) -> list[str]:
    """The ids of the profiles in `directory` (every `<id>.yaml` but domains.yaml), sorted. Not checked."""
    with _open_dir(directory) as root:
        return _list_at(root)


def _problem(profile_id: Any, exc: ProfileError) -> str:
    if exc.missing:
        return f"conversion_profile {bounded_repr(profile_id)} is not a known profile ({exc})"
    return f"conversion_profile {bounded_repr(profile_id)}: {exc}"


class ProfileCatalog:
    """Every profile of a directory, read once (`load`): what a long-running server holds, so a request checks or
    converts without touching the file system. `get(id)` is the profile or the ProfileError loading it gave."""

    def __init__(self, profiles: dict[str, Profile], errors: dict[str, ProfileError], domains: Domains | None,
                 domains_error: ProfileError | None = None):
        self.profiles, self.errors, self.domains, self.domains_error = profiles, errors, domains, domains_error

    @classmethod
    def load(cls, directory: Path | None = None) -> "ProfileCatalog":
        """Read the directory once; never raises: a directory that cannot be opened or listed, or a domain list that
        cannot be read, makes every `get` raise that error (a ProfileError), so a server built on the catalog still
        starts and serves what needs no profile."""
        profiles: dict[str, Profile] = {}
        errors: dict[str, ProfileError] = {}
        try:
            opened = _open_dir(directory)
        except ProfileError as exc:            # every check then says why: nothing is taken as valid
            return cls({}, {}, None, exc)
        with opened as root:
            try:
                domains = load_domains_at(root)
            except ProfileError as exc:
                return cls({}, {}, None, exc)
            try:
                listed = _list_at(root)[:MAX_PROFILES]
            except ProfileError as exc:
                return cls({}, {}, None, exc)
            for profile_id in listed:
                try:
                    profiles[profile_id] = parse_profile(
                        _read_at(root, f"{profile_id}.yaml", f"conversion profile {profile_id}"), profile_id, domains)
                except ProfileError as exc:
                    errors[profile_id] = exc
        return cls(profiles, errors, domains)

    def ids(self) -> list[str]:
        return sorted(self.profiles)

    def get(self, profile_id: Any) -> Profile:
        check_profile_id(profile_id)
        error = self.domains_error or self.errors.get(profile_id)
        if error is not None:
            # Raising the cached instance would retain every caller in its traceback.
            raise ProfileError(str(error), missing=error.missing)
        if profile_id not in self.profiles:
            raise ProfileError(f"conversion profile {profile_id}: not found", missing=True)
        return self.profiles[profile_id]

    def audit_problem(self, profile_id: Any) -> str | None:
        try:
            self.get(profile_id)
        except ProfileError as exc:
            return _problem(profile_id, exc)
        return None


def audit_problem(profile_id: Any, directory: Path | None = None) -> str | None:
    """What `seed audit` says of a world pack's `conversion_profile`: None when it loads, else why not."""
    try:
        load_profile(profile_id, directory)
    except ProfileError as exc:
        return _problem(profile_id, exc)
    return None
