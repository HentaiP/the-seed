"""A program as deploy_files.py and serve.py read it: its strings, and what it asks for by them. Python standard library only.

Programs are not read as forgivingly as a browser reads them. They are read in the one plain way ours are written, and what
is not written that way is refused, harmless or not: whoever tries finds one more thing a browser does otherwise.
"""

from __future__ import annotations

import re
from typing import NamedTuple


class Refused(Exception):
    """Said to whoever runs this, in one line."""


class Unread(Refused):
    """Something that is not written in the plain way: where, and how it would be."""

    def __init__(self, at: int, why: str):
        super().__init__(f"{why} (browsers and this tool have to read it the same way)")
        self.at = at


#: one piece of a program, but for templates and regular expressions: those depend on what is before them. A line ends as a browser has it
JS_STRING = r""""(?:[^"\\\r\n]|\\(?:\r\n|[\s\S]))*"|'(?:[^'\\\r\n]|\\(?:\r\n|[\s\S]))*'"""
JS_PIECE = re.compile(rf"""(?P<comment>//[^\r\n\u2028\u2029]*|/\*[\s\S]*?\*/)|(?P<space>[\s\ufeff]+)|(?P<string>{JS_STRING})|(?P<word>\d\w*(?:\.\w*)?|[\w$]+)|(?P<mark>(?!<!--|-->|\#!)(?:\.\.\.|\?\.(?!\d)|\+\+|--|[-+*%&|^!~?:;,.=<>(){{}}\[\]@\#]))""")
JS_TEMPLATE = re.compile(r"[`}]((?:[^`\\$]|\\[\s\S]|\$(?!\{))*)(`|\$\{)")
JS_REGEX = re.compile(r"/(?:[^/\\\[\r\n]|\\[^\r\n]|\[(?:[^\]\\\r\n]|\\[^\r\n])*\])+/\w*")
JS_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|u\{([0-9a-fA-F]+)\}|([0-3][0-7]{0,2}|[4-7][0-7]?)|(\r\n|[\s\S]))")
JS_MEANS = {**dict.fromkeys(("\r\n", "\n", "\r", "\u2028", "\u2029"), ""), **dict(zip("nrtbfv", "\n\r\t\b\f\v"))}
#: what is told apart by the string it is given, also as a property (window.fetch)
JS_CALLS = {"fetch", "importScripts", "sendBeacon", "Request", "URL"}
#: how a string says the name of a module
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
    first: bool                                  # nothing is before it: no other part of its template, no +
    how: str = ""                                # one of MODULE, or the name of JS_CALLS and "(": it is what that is given first
    alone: bool = True                           # it is all of that: 'a' + b is another name
    begin: int = 0                               # of the `import` or the call, and where that ends when nothing else is in it (else 0)
    close: int = 0


class Token(NamedTuple):
    kind: str                                    # word, string, regex or mark
    text: str
    at: int
    end: int
    depth: int                                   # how many brackets are open before it
    said: int = -1                               # which string it is


def program(code: str) -> tuple[str, tuple[Said, ...]]:
    """A program without its comments, character for character, and its strings."""
    clean, tokens, strings = pieces(code)
    asked_by(tokens, strings)
    return clean, tuple(strings)


def pieces(code: str) -> tuple[str, list[Token], list[Said]]:
    out, tokens, said, open_, at = [], [], [], [], 0
    last = [("", 0)] * 2                         # the last two words or marks; "x" for whatever a / after it divides
    while at < len(code):
        kind, before, char, depth = "mark", last[-1][0], code[at], len(open_)
        if char == "`" or (char == "}" and open_[-1:] == ["${"]):
            piece, kind = JS_TEMPLATE.match(code, at), "string"
            if char == "}":
                open_.pop()
        elif char == "/" and code[at + 1:at + 2] not in ("/", "*"):
            of = last[-2][0] if before in ("++", "--") else before         # (what a ++ behind it counts up, on its line)
            if of in ("}", "yield", "await") or of != before and (of in JS_BEFORE | {"of"} or not JS_VALUE.fullmatch(of) or re.search(r"[\r\n\u2028\u2029]", code[last[-2][1]:last[-1][1]])) or (before == "of" and open_[-1:] == ["if("]):
                raise Unread(at, f"a / after {before}: put what it divides, or the regular expression, in brackets")
            divides = JS_VALUE.fullmatch(of) and of not in JS_BEFORE
            piece, kind = (re.compile("/").match(code, at), "mark") if divides else (JS_REGEX.match(code, at), "regex")
        elif piece := JS_PIECE.match(code, at):
            kind = piece.lastgroup
        if not piece:
            raise Unread(at, f"{code[at:at + 30]!r} in a program: end every comment, string, template and regular expression; no <!--, --> or #!, and \\ in those only")
        now = text = piece[0]
        if kind == "string":
            inner = re.sub("\r\n?", "\n", piece[1]) if char in "`}" else now[1:-1]
            if any(int(m[3], 16) > 0x10FFFF for m in JS_ESCAPE.finditer(inner) if m[3]):
                raise Unread(at, f"{now[:30]!r}: no character has such a number")
            value = JS_ESCAPE.sub(lambda m: chr(int(m[1] or m[2] or m[3], 16)) if m[1] or m[2] or m[3] else chr(int(m[4], 8)) if m[4] else JS_MEANS.get(m[5], m[5]), inner)
            said.append(Said(at, piece.end(), value, value == inner, char in "\"'" or (char == "`" and piece[2] == "`"), char != "}" and before != "+"))
            now = "x"
            if char in "`}" and piece[2] == "${":
                open_.append("${")
                now = "("                        # (an expression begins)
        elif kind == "mark" and now in "([{":
            open_.append("if(" if now == "(" and (before in ("if", "while", "for", "with") or before == "await" and last[-2][0] == "for") else now)
        elif kind == "mark" and now in ")]}":
            if not open_ or open_[-1][-1] + now not in ("()", "[]", "{}"):
                raise Unread(at, f"a {now} that closes nothing")
            if open_.pop() == "if(":
                now = ";"                        # (a statement begins)
        elif kind == "regex" or (kind == "word" and (before in (".", "?.", "#") or now[0].isdigit())):
            now = "x"
        if kind not in ("comment", "space"):
            last = [last[-1], (now, at)]
            tokens.append(Token(kind, text, at, piece.end(), depth, len(said) - 1 if kind == "string" else -1))
        out.append(re.sub(r"[^\r\n]", " ", text) if kind == "comment" else text)
        at = piece.end()
    if open_:
        raise Unread(len(code), f"a {open_[-1]} that is not closed")
    return "".join(out), tokens, said


def asked_by(tokens: list[Token], strings: list[Said]) -> None:
    """Mark the strings that are asked for: what an import or an export of the program names, and what a call is given first. `import`
    is one by itself, and `from` only in one: anywhere else it is a name like any other, whatever is behind it."""
    end = Token("", "", 0, 0, 0)
    get = lambda i: tokens[i] if i < len(tokens) else end  # noqa: E731
    for i, token in enumerate(tokens):
        if token.kind != "word" or token.text not in JS_CALLS | {"import", "export"}:
            continue
        begins = i == 0 or tokens[i - 1].text not in (".", "?.", "#")           # (else a property of that name)
        if token.text != "export" and (begins or token.text != "import"):
            called(token, i, get, strings)
        if not begins or token.text not in ("import", "export"):
            continue
        if token.text == "import" and get(i + 1).text == "." and get(i + 2).text != "meta":
            raise Unread(token.at, f"import.{get(i + 2).text}: write import … from or import(…)")
        if token.depth == 0 and (token.text == "export" or get(i + 1).text not in ("(", ".")):      # (below a bracket it is the name of a member)
            if (name := declared(token, i, get)) is not None:
                said = get(name).said
                strings[said] = strings[said]._replace(how="import" if name == i + 1 else "from", begin=token.at)
                if get(name + 1).text == "/":    # (it was taken for one that divides, and a browser takes it for a regular expression)
                    raise Unread(get(name + 1).at, f"a / after an {token.text}: end the {token.text} with a ;")


def called(token: Token, i: int, get, strings: list[Said]) -> None:
    """`import('…')`, `fetch('…', …)`, `fetch?.(('…'))`: the string, whether it is all of the first argument, and where the call ends."""
    j = i + 1 + (token.text != "import" and get(i + 1).text == "?.")
    first = j
    while get(j).text == "(":
        j += 1
    if (brackets := j - first) == 0 or get(j).kind != "string":
        return
    said = get(j).said
    j += 1
    while brackets > 1 and get(j).text == ")":
        j, brackets = j + 1, brackets - 1
    alone = brackets == 1 and strings[said].whole and get(j).text in (",", ")")
    last = get(j + (get(j).text == ",")) if alone else None
    strings[said] = strings[said]._replace(how=f"{token.text}(", alone=alone, begin=token.at, close=last.end if last and last.text == ")" else 0)


def declared(token: Token, i: int, get) -> int | None:
    """Which token is the name of the module in `import … from '…'`, `import '…'`, `export … from '…'`; None: an export of the program's own."""
    j, more = i + 1, True                        # `more`: a * or a { may follow
    if token.text == "import" and get(j).kind == "word":        # import a from, import a, { b } from
        more = get(j + 1).text == ","
        j += 1 + more
    elif token.text == "export" and get(j).text not in ("*", "{"):
        return None
    if more and get(j).text == "*":
        j += 3 if get(j + 1).text == "as" else 1
    elif more and get(j).text == "{":
        j += 1
        while get(j).depth > token.depth:        # (the } too: it is still inside)
            j += 1
        if token.text == "export" and get(j).text != "from":
            return None
    elif more and j > i + 1:                     # (a comma, and nothing of the kind)
        j = -1
    if j != i + 1:
        j = j + 1 if j > 0 and get(j).text == "from" else -1
    if j < 0 or get(j).kind != "string" or get(j).text[0] not in "\"'":
        raise Unread(token.at, f"{token.text}: write {token.text} … from '…'" + (" or import '…'" if token.text == "import" else ""))
    return j


#: what the import map of a page says of three, as we write it: no part of the path is empty or begins with a dot. A ?query stays behind it
THREE_NAME = re.compile(r"three(?:/addons((?:/[\w@+-][\w.@+-]*)+(?:[?#][\w.~!$&()*+,;=:@/?#%\[\]-]*)?))?", re.A)


def is_bare(name: str) -> bool:
    """Whether the name of a module is no path: only an import map could say where it is."""
    return not name.startswith(("./", "../", "/"))


def replaced(code: str, changes: list[tuple[int, int, str]]) -> str:
    """`code` with other text from … to …, in their order: put together once, however many there are."""
    out, at = [], 0
    for begin, end, text in changes:
        out += [code[at:begin], text]
        at = end
    return "".join([*out, code[at:]])


def rewrite_imports(code: str, three: str) -> str:
    """The imports of `three` and `three/addons/…` as paths below `three`. Any other string, and a comment, stay as they are."""
    changes = []
    for said in program(code)[1]:
        if said.whole and said.how in MODULE and said.alone and (name := THREE_NAME.fullmatch(said.value)):
            quote = code[said.at] if code[said.at] in "'\"" else "'"
            changes.append((said.at, said.end, quote + three + (f"/examples/jsm{name[1]}" if name[1] else "/build/three.module.js") + quote))
    return replaced(code, changes)
