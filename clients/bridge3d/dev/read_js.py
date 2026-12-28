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


def text_of(body: bytes) -> str:
    """A file as a browser reads it, whatever is in it: utf-8, and without the mark an editor may put at its beginning."""
    try:
        return body.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError as failure:
        raise Unread(failure.start, "not utf-8") from None


#: one piece of a program, but for templates and regular expressions: those depend on what is before them. A line ends as a browser has it
JS_STRING = r""""(?:[^"\\\r\n]|\\(?:\r\n|[\s\S]))*"|'(?:[^'\\\r\n]|\\(?:\r\n|[\s\S]))*'"""
JS_PIECE = re.compile(rf"""(?P<comment>//[^\r\n\u2028\u2029]*|/\*[\s\S]*?\*/)|(?P<space>[\s\ufeff]+)|(?P<string>{JS_STRING})|(?P<word>\.\d\w*|\d\w*(?:\.\w*)?|[\w$]+)|(?P<mark>(?!<!--|-->|\#!)(?:\.\.\.|\?\.(?!\d)|\+\+|--|[-+*%&|^!~?:;,.=<>(){{}}\[\]@\#]))""")
JS_TEMPLATE = re.compile(r"[`}]((?:[^`\\$]|\\[\s\S]|\$(?!\{))*)(`|\$\{)")
JS_REGEX = re.compile(r"/(?:[^/\\\[\r\n\u2028\u2029]|\\[^\r\n\u2028\u2029]|\[(?:[^\]\\\r\n\u2028\u2029]|\\[^\r\n\u2028\u2029])*\])+/\w*")
JS_DIVIDES = re.compile("/")
JS_LINE_END = re.compile(r"[\r\n\u2028\u2029]")
JS_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|u\{([0-9a-fA-F]+)\}|([0-3][0-7]{0,2}|[4-7][0-7]?)|(\r\n|[\s\S]))")
JS_MEANS = {**dict.fromkeys(("\r\n", "\n", "\r", "\u2028", "\u2029"), ""), **dict(zip("nrtbfv", "\n\r\t\b\f\v"))}
#: what is told apart by the string it is given, also as a property (window.fetch)
JS_CALLS = {"fetch", "importScripts", "sendBeacon", "Request", "URL"}
#: how a string says the name of a module
MODULE = ("from", "import", "import(")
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
    here: bool = False                           # of a new URL(…): it is relative to import.meta.url


class Token(NamedTuple):
    kind: str                                    # word, string, regex or mark
    text: str
    at: int
    end: int
    depth: int                                   # how many brackets are open before it
    said: int = -1                               # which string it is
    name: bool = False                           # a word that is no number and no property: a variable, a label, or a word of the language


def program(code: str) -> tuple[str, tuple[Said, ...]]:
    """A program without its comments, character for character, and its strings."""
    clean, tokens, strings = pieces(code)
    asked_by(tokens, strings)
    return clean, tuple(strings)


def divides(code: str, at: int, tokens: list[Token], statement: bool, loop: bool) -> bool:
    """Whether the / at `at` divides what is before it; else it begins a regular expression. Only a parser knows that everywhere, and what is
    taken for the other one hides whatever is in it. So: what is certain by the word or mark before it, and anything else is refused.
    `statement`: before it is the ) of an if, a while, a for. `loop`: it is in the brackets of one."""
    if not tokens:
        return False
    last = tokens[-1]
    behind = lambda token, end: JS_LINE_END.search(code, token.end, end) is not None  # noqa: E731
    unsure = Unread(at, f"a / after {last.text[:20]}: put what it divides, or the regular expression, in brackets, or end the line before with a ;")
    if last.text in ("++", "--"):                # a++ / b, and ++/a/.lastIndex: the first only behind a name on its line, or a ] or a member
        if len(tokens) < 2 or behind(tokens[-2], last.at) or tokens[-2].text in JS_BEFORE | {"of", "yield", "await"} and tokens[-2].name \
                or not (tokens[-2].kind == "word" or tokens[-2].text == "]" or tokens[-2].text == ")" and not statement):
            raise unsure
        return True
    if last.kind in ("string", "regex"):
        return not last.text.endswith("${")
    if last.kind == "mark":
        if last.text == "}":                     # of a block, or of an object
            raise unsure
        return last.text == "]" or (last.text == ")" and not statement)
    if not last.name:                            # a.b, a?.b, #b, 1
        return True
    if last.text in JS_BEFORE:
        return False
    # A name. At the end of a line it may be the end of `let a`, of `break` or `continue a`, of `debugger`: then a ; is put there
    if last.text in ("yield", "await") or (last.text == "of" and loop) or behind(last, at):
        raise unsure
    return True


def pieces(code: str) -> tuple[str, list[Token], list[Said]]:
    out, tokens, said, open_, at = [], [], [], [], 0
    statement = False                            # the last ) was of an if, a while, a for
    while at < len(code):
        kind, char, depth, before = "mark", code[at], len(open_), tokens[-1] if tokens else None
        if char == "`" or (char == "}" and open_[-1:] == ["${"]):
            piece, kind = JS_TEMPLATE.match(code, at), "string"
            if char == "}":
                open_.pop()
        elif char == "/" and code[at + 1:at + 2] not in ("/", "*"):
            if divides(code, at, tokens, statement, open_[-1:] == ["if("]):
                piece = JS_DIVIDES.match(code, at)
            else:
                piece, kind = JS_REGEX.match(code, at), "regex"
        elif piece := JS_PIECE.match(code, at):
            kind = piece.lastgroup
        if not piece:
            raise Unread(at, f"{code[at:at + 30]!r} in a program: end every comment, string, template and regular expression; no <!--, --> or #!, and \\ in those only")
        text = piece[0]
        if kind == "string":
            inner = re.sub("\r\n?", "\n", piece[1]) if char in "`}" else text[1:-1]
            if any(int(m[3], 16) > 0x10FFFF for m in JS_ESCAPE.finditer(inner) if m[3]):
                raise Unread(at, f"{text[:30]!r}: no character has such a number")
            value = JS_ESCAPE.sub(lambda m: chr(int(m[1] or m[2] or m[3], 16)) if m[1] or m[2] or m[3] else chr(int(m[4], 8)) if m[4] else JS_MEANS.get(m[5], m[5]), inner)
            said.append(Said(at, piece.end(), value, value == inner, char in "\"'" or (char == "`" and piece[2] == "`"), char != "}" and not (before and before.text == "+")))
            if char in "`}" and piece[2] == "${":
                open_.append("${")
        elif kind == "mark" and text in "([{":
            of = before.text if before and before.name else ""
            open_.append("if(" if text == "(" and (of in ("if", "while", "for", "with") or of == "await" and len(tokens) > 1 and tokens[-2].text == "for" and tokens[-2].name) else text)
        elif kind == "mark" and text in ")]}":
            if not open_ or open_[-1][-1] + text not in ("()", "[]", "{}"):
                raise Unread(at, f"a {text} that closes nothing")
            statement = open_.pop() == "if("
        if kind not in ("comment", "space"):
            name = kind == "word" and text[0] not in ".0123456789" and not (before and before.text in (".", "?.", "#"))
            tokens.append(Token(kind, text, at, piece.end(), depth, len(said) - 1 if kind == "string" else -1, name))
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
    called(tokens, get, strings)
    for i, token in enumerate(tokens):
        if not token.name or token.text not in ("import", "export"):
            continue
        if token.text == "import" and get(i + 1).text == "." and get(i + 2).text != "meta":
            raise Unread(token.at, f"import.{get(i + 2).text}: write import … from or import(…)")
        if token.depth == 0 and (token.text == "export" or get(i + 1).text not in ("(", ".")):      # (below a bracket it is the name of a member)
            if (name := declared(token, i, get)) is not None:
                said = get(name).said
                strings[said] = strings[said]._replace(how="import" if name == i + 1 else "from", begin=token.at)
                if get(name + 1).text == "/":    # (it was taken for one that divides, and a browser takes it for a regular expression)
                    raise Unread(get(name + 1).at, f"a / after an {token.text}: end the {token.text} with a ;")


class Call:
    """A call of JS_CALLS or an import(), while its first argument is read."""

    def __init__(self, token: Token, opened: int):
        self.token, self.opened, self.first, self.said = token, opened, True, []          # `said`: which strings its first argument may be


def called(tokens: list[Token], get, strings: list[Said]) -> None:
    """`import('…')`, `fetch('…', …)`, `fetch?.(('…'))`, `new URL(a ? '…' : '…', import.meta.url)`: the strings that may be the first argument. Of an
    import() it is every string anywhere in it: a name that is put together or chosen there is one nobody can follow."""
    open_: list[Call | None] = []                # of each bracket: the call whose first argument this is, or is a part of (in brackets of its own)
    behind: list[bool] = []                      # of each bracket: what it holds comes behind a +, so it is the end of something
    imports: list[Call] = []                     # the import() calls whose first argument this is in, however deep
    for i, token in enumerate(tokens):
        call = open_[-1] if open_ else None
        if token.kind == "string":
            if behind[-1:] == [True]:
                strings[token.said] = strings[token.said]._replace(first=False)
            if token.text[0] == "}":
                open_.pop()
                behind.pop()
                call = open_[-1] if open_ else None
            elif imports:
                alone, close = whole_argument(imports[-1], i, tokens, get) if call is imports[-1] else (False, 0)
                strings[token.said] = strings[token.said]._replace(how="import(", alone=alone, begin=imports[-1].token.at, close=close)
            elif call and call.first and tokens[i - 1].text in ("(", "?", ":", "|", "&", ","):
                call.said.append(token.said)
                strings[token.said] = strings[token.said]._replace(how=f"{call.token.text}(", begin=call.token.at)
            if token.text.endswith("${") and token.text[0] in "`}":
                open_.append(None)
                behind.append(False)
        elif token.kind != "mark":
            continue
        elif token.text in "([{":
            before = tokens[i - 1] if i else None
            of = tokens[i - 2] if before and before.text == "?." and i > 1 else before
            if token.text == "(" and of and of.kind == "word" and (of.text in JS_CALLS or (of.text == "import" and of.name)):
                open_.append(Call(of, len(open_)))
                behind.append(False)
                if of.text == "import":
                    imports.append(open_[-1])
            else:                                # (brackets that only hold together what is in them, or a call, a member, a list)
                holds = token.text == "(" and before and (before.kind == "mark" and before.text not in (")", "]", "}", "?.") or before.name and before.text in JS_BEFORE)
                behind.append(bool(holds) and (before.text == "+" or behind[-1:] == [True]))
                open_.append(call if holds and not behind[-1] else None)
        elif token.text in ")]}":
            behind.pop()
            if open_.pop() and call.opened == len(open_) and imports[-1:] == [call]:
                imports.pop()
        elif token.text == "," and call and call.first and call.opened == len(open_) - 1:
            call.first = False
            if imports[-1:] == [call]:
                imports.pop()
            j = i + 1
            while get(j).text == "(":
                j += 1
            if [get(k).text for k in range(j, j + 5)] == ["import", ".", "meta", ".", "url"] and get(j + 5).text in (",", ")"):
                for said in call.said:
                    strings[said] = strings[said]._replace(here=True)


def whole_argument(call: Call, i: int, tokens: list[Token], get) -> tuple[bool, int]:
    """Whether the string that is token `i` is all of the first argument, and where the call ends when nothing is behind that."""
    first = i
    while first and tokens[first - 1].text == "(":
        first -= 1
    if tokens[first - 1] is not call.token and not (tokens[first - 1].text == "?." and tokens[first - 2] is call.token):
        return False, 0
    brackets, j, depth = i - first, i + 1, tokens[i].depth
    if tokens[i].text.endswith("${") and tokens[i].text[0] == "`":                       # (a template with something in it: up to its end)
        while get(j).depth > depth and not (get(j).text[0] == "}" and get(j).kind == "string" and get(j).depth == depth + 1 and get(j).text.endswith("`")):
            j += 1
        j += 1
    while brackets > 1 and get(j).text == ")":
        j, brackets = j + 1, brackets - 1
    if brackets != 1 or get(j).text not in (",", ")"):
        return False, 0
    last = get(j + (get(j).text == ","))
    return True, last.end if last.text == ")" else 0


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
