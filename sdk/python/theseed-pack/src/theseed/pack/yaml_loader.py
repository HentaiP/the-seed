"""The restricted YAML loader of the Seed formats.

SafeLoader plus what a validator must refuse whatever the budgets: duplicate keys, anchors and aliases, a malformed value
of an explicit tag, and text that is not valid Unicode. With ValidationLimits it also refuses explicit tags outside an
allowlist, deep nesting, too many nodes and over-long numbers, and charges every document to the run's meter.
"""

from __future__ import annotations

import yaml

from theseed.core.errors import BudgetSpent
from theseed.core.limits import Meter, ValidationLimits
from theseed.core.text import _show, decoded_strings, format_characters, has_unpaired_surrogate


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader for Seed files. On top of what SafeLoader does it refuses three things a validator must not expand
    or trip over: duplicate mapping keys (the last one would silently win), YAML anchors and aliases (an alias is a
    reference, so a few hundred bytes of them can stand for a structure of astronomical size, and no Seed file needs
    one), and an explicit tag whose value is malformed (`!!bool nope`), which would otherwise surface as whichever
    exception that tag's constructor happens to raise."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.events.AliasEvent):
            raise yaml.composer.ComposerError(None, None, "YAML aliases (*name) are not allowed in Seed files",
                                              event.start_mark)
        if getattr(event, "anchor", None) is not None:
            raise yaml.composer.ComposerError(None, None, "YAML anchors (&name) are not allowed in Seed files",
                                              event.start_mark)
        return super().compose_node(parent, index)

    def construct_object(self, node, deep=False):
        try:
            return super().construct_object(node, deep=deep)
        except (yaml.YAMLError, RecursionError, MemoryError):
            raise
        except Exception:       # a tag constructor failed on its value: KeyError, IndexError, AttributeError, ValueError...
            tag = node.tag.replace("tag:yaml.org,2002:", "!!") if isinstance(node.tag, str) else "?"
            raise yaml.constructor.ConstructorError(
                None, None, f"the value is not valid for its explicit tag {_show(tag)}", node.start_mark) from None


def _construct_unique_mapping(loader, node, deep=False):
    if not isinstance(node, yaml.MappingNode):      # `!!map [a]`: the stock constructor says what is wrong with it
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)
    seen: set = set()        # a set: a list scan makes a long flat mapping quadratic
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in seen
            seen.add(key)
        except TypeError:    # an unhashable key: construct_mapping below reports it
            continue
        if duplicate:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {_show(key)}", key_node.start_mark)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)
# Timestamps stay strings: every value the runtime uses is a str, number, bool, list or mapping.
_UniqueKeyLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}


#: Explicit YAML tags the guarded loader accepts: the ones whose Python value is exactly what the
#: Seed formats can hold. Anything else (`!!timestamp`, `!!binary`, `!!set`, `!!omap`, `!!pairs`,
#: local tags) is refused: timestamps stay strings on purpose, and the rest have no place in a zone.
_YAML_CORE = "tag:yaml.org,2002:"
_ALLOWED_EXPLICIT_TAGS = frozenset(_YAML_CORE + name for name in ("str", "int", "float", "bool", "null", "seq", "map"))
#: Numbers are held to `ValidationLimits.yaml_number_chars`. An integer is the one scalar whose cost is not
#: linear in its text: a sexagesimal one (`1:1:1:...`) is built by repeated big-integer multiplication, so
#: a single node can cost minutes, and a decimal one is quadratic before Python 3.10.7 (no digit limit). A
#: float is cut short by an overflow anyway but is held to the same length; no Seed field needs more than a
#: few digits. The other constructors (`!!timestamp`, `!!binary`, `!!set`, `!!omap`) are linear, and refused by tag.
_NUMBER_TAGS = frozenset(_YAML_CORE + name for name in ("int", "float"))


class _GuardedLoader(_UniqueKeyLoader):
    """The Seed loader (duplicate keys, no anchors or aliases) plus the budgets of ValidationLimits: explicit tags,
    nesting depth, node count and number length."""

    def __init__(self, stream, limits, meter=None):
        super().__init__(stream)
        self._limits = limits
        self._meter = meter
        self._depth = 0
        self._nodes = 0

    def construct_object(self, node, deep=False):
        if (node.tag in _NUMBER_TAGS and isinstance(node, yaml.ScalarNode)
                and len(node.value) > self._limits.yaml_number_chars):
            raise yaml.constructor.ConstructorError(
                None, None, f"a number is longer than {self._limits.yaml_number_chars} characters", node.start_mark)
        return super().construct_object(node, deep=deep)

    def compose_node(self, parent, index):
        event = self.peek_event()
        tag = getattr(event, "tag", None)           # only an explicit tag is on the event; `!` is the non-specific one
        if tag is not None and tag != "!" and tag not in _ALLOWED_EXPLICIT_TAGS:
            raise yaml.composer.ComposerError(
                None, None, f"YAML tag {_show(tag)} is not accepted here (explicit tags allowed: "
                            "!!str !!int !!float !!bool !!null !!seq !!map)", event.start_mark)
        self._depth += 1
        try:
            if self._depth > self._limits.yaml_depth:
                raise yaml.composer.ComposerError(
                    None, None, f"YAML nesting is deeper than {self._limits.yaml_depth} levels",
                    event.start_mark)
            node = super().compose_node(parent, index)
        finally:
            self._depth -= 1
        self._nodes += 1
        if self._nodes > self._limits.yaml_nodes:
            raise yaml.composer.ComposerError(
                None, None, f"YAML document has more than {self._limits.yaml_nodes} nodes",
                getattr(node, "start_mark", None))
        if self._meter is not None:
            self._meter.node()
        return node


def load_yaml(text: str, limits: "ValidationLimits | None" = None, meter: "Meter | None" = None,
              refuse_escaped_format: bool = False):
    """Parse one Seed YAML document. Whatever is wrong with the text comes out as a `yaml.YAMLError`, which the caller
    turns into that file's validation error: no exception type of a tag constructor, and no nesting depth, escapes
    to abort a whole validation run. Duplicate keys, anchors and aliases are always refused.

    With `limits` the document is also bounded before it can cost anything: explicit tags, nesting depth, node count
    and the length of a number literal. With a `meter` the work is charged to the run it belongs to (BudgetSpent
    when that budget is spent, which ends the run and is not this file's error).

    The decoded strings are checked as well as the source, because a YAML escape can produce text the source never
    shows: an unpaired surrogate (a double-quoted `\\ud800`), which no UTF-8 report, request or terminal can carry, is
    always refused; with `refuse_escaped_format` a format character that the source only spells as an escape (a
    double-quoted `\\u200b`) is refused too, as the raw-file check refuses the character itself."""
    if meter is not None:
        meter.begin(text)
    loader = _UniqueKeyLoader if limits is None else (lambda stream: _GuardedLoader(stream, limits, meter))
    try:
        data = yaml.load(text, Loader=loader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError:
        raise
    except RecursionError as e:     # a document nested past the interpreter's limit is invalid input, not a crash
        raise yaml.YAMLError("nesting is too deep") from e
    except (MemoryError, BudgetSpent):
        raise
    except Exception as e:          # a constructor failed outside the per-node guard: still this file's error
        raise yaml.YAMLError(f"the document cannot be constructed ({type(e).__name__})") from None
    problem = decoded_text_problem(data, text if refuse_escaped_format else None)
    if problem:
        raise yaml.YAMLError(problem)
    return data


def decoded_text_problem(data, source: str | None = None) -> str | None:
    """Why the strings in `data` (a decoded YAML document) cannot be accepted, or None. Surrogate code points are never
    valid text. With `source` (the YAML text `data` came from) a format character (category Cf) that does not occur in
    `source` itself was written as an escape: the raw-file check cannot see those."""
    surrogate, found = False, set()
    for s in decoded_strings(data):
        if s.isascii():
            continue
        surrogate = surrogate or has_unpaired_surrogate(s)
        if source is not None:
            found.update(format_characters(s))
    if surrogate:
        return "an escape produced text that is not valid Unicode (an unpaired surrogate)"
    if source is not None:
        escaped = sorted(found - set(format_characters(source)))
        if escaped:
            return (f"a YAML escape produces invisible format characters ({', '.join(escaped[:4])}{', ...' if len(escaped) > 4 else ''}); "
                    "zero-width, bidi and similar characters are refused")
    return None
