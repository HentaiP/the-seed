"""A program as deploy_files.py and serve.py read it: its strings, and what it asks for by them. Python standard library only.

Programs are not read as forgivingly as a browser reads them. They are read in the one plain way ours are written, and what
is not written that way is refused, harmless or not: whoever tries finds one more thing a browser does otherwise.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple


class Refused(Exception):
    """Said to whoever runs this, in one line."""


class Unread(Refused):
    """Something that is not written in the plain way: where, and how it would be."""

    def __init__(self, at: int, why: str):
        super().__init__(f"{why} (browsers and this tool have to read it the same way)")
        self.at = at


#: one piece of a program, but for templates and regular expressions: those depend on what is before them
JS_STRING = r""""(?:[^"\\\n]|\\[\s\S])*"|'(?:[^'\\\n]|\\[\s\S])*'"""
JS_PIECE = re.compile(rf"""(?P<comment>//[^\n\u2028\u2029]*|/\*[\s\S]*?\*/)|(?P<space>[\s\ufeff]+)|(?P<string>{JS_STRING})|(?P<word>\d\w*(?:\.\w*)?|[\w$]+)|(?P<mark>(?!<!--|-->|\#!)(?:\.\.\.|\?\.(?!\d)|\+\+|--|[-+*%&|^!~?:;,.=<>(){{}}\[\]@\#]))""")
JS_TEMPLATE = re.compile(r"[`}]((?:[^`\\$]|\\[\s\S]|\$(?!\{))*)(`|\$\{)")
JS_REGEX = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/\w*")
JS_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|u\{([0-9a-fA-F]+)\}|([0-3][0-7]{0,2}|[4-7][0-7]?)|([\s\S]))")
JS_MEANS = {**dict.fromkeys("\n\r\u2028\u2029", ""), **dict(zip("nrtbfv", "\n\r\t\b\f\v"))}
#: what is told apart by the string it is given, also as a property (window.fetch); and all that asks for a file or a module
JS_CALLS = {"fetch", "importScripts", "sendBeacon", "Request", "URL"}
JS_ASKS = {"from", "import", "import("} | {f"{name}(" for name in JS_CALLS}
MODULE = ("from", "import", "import(")
#: what a / after it divides, but for the words of JS_BEFORE
JS_VALUE = re.compile(r"[\w$]+|\)|\]")
#: words an expression follows, so that a / after them begins a regular expression
JS_BEFORE = set("return typeof case do else in instanceof new delete void throw default extends".split())


class Said(NamedTuple):
    """A string of a program (a template, up to what is put into it)."""
    at: int
    end: int
    value: str
    plain: bool                                  # nothing in it is escaped
    whole: bool                                  # nothing is put into it
    how: str                                     # one of JS_ASKS, or ""
    begin: int                                   # of `import` or `fetch`
    first: bool                                  # nothing is before it: no other part of its template, no +


@lru_cache(maxsize=None)
def program(code: str) -> tuple[str, tuple[Said, ...]]:
    """A program without its comments, character for character, and its strings."""
    out, said, open_, at = [], [], [], 0
    last = [("", 0)] * 3                         # the last three words or marks; "x" for whatever a / after it divides
    while at < len(code):
        kind, before, char = "mark", last[-1][0], code[at]
        if char == "`" or (char == "}" and open_[-1:] == ["${"]):
            piece, kind = JS_TEMPLATE.match(code, at), "string"
            if char == "}":
                open_.pop()
        elif char == "/" and code[at + 1:at + 2] not in ("/", "*"):
            of = last[-2][0] if before in ("++", "--") else before         # (what a ++ behind it counts up, on its line)
            if of in ("}", "yield", "await") or of != before and (of in JS_BEFORE | {"of"} or not JS_VALUE.fullmatch(of) or re.search(r"[\n\u2028\u2029]", code[last[-2][1]:last[-1][1]])) or (before == "of" and open_[-1:] == ["if("]):
                raise Unread(at, f"a / after {before}: put what it divides, or the regular expression, in brackets")
            divides = JS_VALUE.fullmatch(of) and of not in JS_BEFORE
            piece, kind = (re.compile("/").match(code, at), "mark") if divides else (JS_REGEX.match(code, at), "regex")
        elif piece := JS_PIECE.match(code, at):
            kind = piece.lastgroup
        if not piece:
            raise Unread(at, f"{code[at:at + 30]!r} in a program: end every comment, string, template and regular expression; no <!--, --> or #!, and \\ in those only")
        now = piece[0]
        if kind == "string":
            first, begin = last[-1] if before != "(" else (last[-2][0] + "(", last[-2][1])
            inner = piece[1] if char in "`}" else now[1:-1]
            if any(int(m[3], 16) > 0x10FFFF for m in JS_ESCAPE.finditer(inner) if m[3]):
                raise Unread(at, f"{now[:30]!r}: no character has such a number")
            whole = char in "\"'" or (char == "`" and piece[2] == "`")
            how = first if char != "}" and first in JS_ASKS and (first[-1] == "(" or char != "`") else ""
            value = JS_ESCAPE.sub(lambda m: chr(int(m[1] or m[2] or m[3], 16)) if m[1] or m[2] or m[3] else chr(int(m[4], 8)) if m[4] else JS_MEANS.get(m[5], m[5]), inner)
            said.append(Said(at, piece.end(), value, value == inner, whole, how, begin, char != "}" and before != "+"))
            if char in "`}" and piece[2] == "${":
                open_.append("${")
                now = "("                        # (an expression begins)
        elif kind == "mark" and now in "([{":
            if now == "(" and before == "?.":    # (`fetch?.(` asks as `fetch(` does)
                last = [last[0], *last[:2]]
                before = last[-1][0]
            open_.append("if(" if now == "(" and (before in ("if", "while", "for", "with") or before == "await" and last[-2][0] == "for") else now)
        elif kind == "mark" and now in ")]}":
            if not open_ or open_[-1][-1] + now not in ("()", "[]", "{}"):
                raise Unread(at, f"a {now} that closes nothing")
            if open_.pop() == "if(":
                now = ";"                        # (a statement begins)
        if kind == "word" and before == "." and last[-2][0] == "import" and now != "meta":
            raise Unread(at, f"import.{now}: write import … from or import(…)")
        if kind == "word" and (before in (".", "?.", "#") and now not in JS_CALLS or now[0].isdigit()) or kind == "regex" or (kind == "string" and now != "("):
            now = "x"
        if kind not in ("comment", "space") and (now != "(" or before != "(" or kind == "string"):      # (`fetch((` is `fetch(`)
            last = [*last[1:], (now, at)]
        out.append(re.sub(r"[^\n]", " ", piece[0]) if kind == "comment" else piece[0])
        at = piece.end()
    if open_:
        raise Unread(len(code), f"a {open_[-1]} that is not closed")
    return "".join(out), tuple(said)


#: what the import map of a page says of three, as we write it: no part of the path is empty or begins with a dot
THREE_NAME = re.compile(r"three(?:/addons((?:/[\w@+-][\w.@+-]*)+))?", re.A)


def is_bare(name: str) -> bool:
    """Whether the name of a module is no path: only an import map could say where it is."""
    return not name.startswith(("./", "../", "/"))


def alone(clean: str, said: Said) -> bool:
    """Whether the name in an import() is all of it: 'a' + b is another one."""
    return said.how != "import(" or bool(re.compile(r"\s*[,)]").match(clean, said.end))


def rewrite_imports(code: str, three: str) -> str:
    """The imports of `three` and `three/addons/…` as paths below `three`. Any other string, and a comment, stay as they are."""
    clean, strings = program(code)
    for said in reversed(strings):               # (what is before a change stays where it is)
        if said.whole and said.how in MODULE and (name := THREE_NAME.fullmatch(said.value)) and alone(clean, said):
            quote = code[said.at] if code[said.at] in "'\"" else "'"
            code = code[:said.at] + quote + three + (f"/examples/jsm{name[1]}" if name[1] else "/build/three.module.js") + quote + code[said.end:]
    return code
