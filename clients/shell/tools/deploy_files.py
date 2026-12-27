#!/usr/bin/env python3
"""What is put on the two sites, and whether it is still what was put there. Python standard library only.

    deploy_files.py scene --docs DOCS --three THREE --files LIST --out DIR
    deploy_files.py shell --site https://PLAY --scenes scenes.json --out DIR
    deploy_files.py check MANIFEST.json DIR | https://…

`scene` copies the files of LIST (one path a line: docs/…, vendor/three/…; # begins a comment) into DIR/<version>/, and
nothing else. What a page needs to run without a server's help is written into the copies: bare `three` imports become
relative paths, the import map (an inline script) goes, every module a page will ask for is named in its head
(modulepreload), and the first things of every page are the scenes' policy,
`noindex` and the storage the shell's frame does not have (kit/scene-storage.js). <version> is made of the contents, so
the address in the shell's list always means the same files. What the policy would stop once it is deployed is refused
here, with the file and the line: inline scripts and handlers, workers, other sites' files (also through entities, srcset,
poster, ping, formaction, meta refresh, SVG href/xlink:href and srcdoc), styles in <style> that load from another site
(escapes and comments read as a browser reads them), other bare imports, and files of a kind that is not on the list
(KINDS): what a browser opens as a page has to be .html, which has the policy in it.
What works differently in the frame is said, and does not stop anything: IndexedDB, caches, cookies, locks.

What LIST does not name but knows of is written `- docs/…  # why`: the page does without it, and an import of it fails there
as it would of a missing file. An import of any other file that is not in LIST is refused.

`shell` copies the text client, the shell page and the modules it uses, with your list of scenes: no test, no development
page, no hostile scene. It prints the policy to send with the shell page. A scene on the site itself, or on a name that
may be a part of it, is refused (scenes.js `kinship` says when, and "separateSite").

Both write DIR/<name>.manifest.json next to what they made: the size and sha256 of every file. `check` reads each file
again, in a directory or as the site gives it out, and fails when one differs, is missing, or (a directory) is too many.
At an address it also reads the headers nobody would miss: Access-Control-Allow-Origin: * with a scene's files (without
it the frame cannot load them); the policy of the shell page (default-src, script-src, style-src, font-src, img-src,
connect-src, worker-src, form-action, base-uri, frame-ancestors, and frame-src where there is an iframe; and nothing
beside them but 'none', as script-src-elem or object-src would go before those),
Referrer-Policy: no-referrer and X-Content-Type-Options: nosniff; and Cache-Control: no-cache with everything of the
shell's site (without it a browser may run an old file beside a new one; a font is kept for good with immutable).
A header sent more than once is said. The addresses players open, / and /clients/shell/, and their index.html are read as well: a site may
give out something else there.
Keep the manifest somewhere the site cannot change it.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import html.parser
import http.client
import json
import posixpath
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

sys.dont_write_bytecode = True
CLIENTS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLIENTS / "bridge3d" / "dev"))
from serve import IMPORT_MAP, SCENE_CSP, SHELL_CSP, rewrite_imports, with_storage  # noqa: E402

STORAGE = CLIENTS / "shell" / "kit" / "scene-storage.js"
STORAGE_AT = "scene-storage.js"
THREE = "vendor/three"
ROBOTS = re.compile(r"""[ \t]*<meta\s+name=["']robots["'][^>]*>\n?""", re.I)
#: another site's address as a browser reads one: a backslash is a slash to it, and `http:name` needs none at all
ELSEWHERE = re.compile(r"(?:https?|wss?|ftp|file):|[/\\]{2}", re.I)
DATA_SCRIPTS = {"application/json", "application/ld+json", "importmap"}
#: elements whose address is loaded, and by which attribute; a link by its rel
LOADS = {"script": "src", "img": "src", "image": "src", "audio": "src", "video": "src", "source": "src", "iframe": "src",
         "embed": "src", "object": "data", "input": "src", "track": "src"}
LINKS = {"stylesheet", "icon", "preload", "modulepreload", "manifest", "apple-touch-icon", "shortcut", "prefetch", "prerender"}
#: SVG elements whose href/xlink:href loads a file (an SVG a's href is an ordinary link, as HTML's)
HREF_LOADS = {"image", "use", "feimage", "script"}
#: the headers of the shell's pages (README clients/shell) and the text client's (README clients/web)
SHELL_REQUIRED = (("default-src", "'none'"), ("script-src", "'self'"), ("style-src", "'self'"), ("font-src", "'self'"),
                  ("img-src", "'self'"), ("connect-src", "'self'"), ("worker-src", "'none'"), ("form-action", "'none'"),
                  ("base-uri", "'none'"), ("frame-ancestors", "'none'"))
CLIENT_REQUIRED = (("default-src", "'none'"), ("script-src", "'self'"), ("style-src", "'self'"), ("img-src", "'self'"),
                   ("connect-src", "'self'"), ("base-uri", "'none'"), ("frame-ancestors", "'none'"))
C0_SPACE = "".join(chr(n) for n in range(0x21))
#: what a scene's own code may not do, as it is usually written. The policy has the last word; this says it in time.
CODE = [
    (re.compile(r"\bnew\s+(?:Shared)?Worker\s*\("), "a worker (the policy has worker-src 'none')"),
    (re.compile(r"\bserviceWorker\s*\.\s*register\b"), "a service worker"),
    (re.compile(r"""\b(?:from|import)\s*\(?\s*['"](?:(?:https?|wss?|ftp|file):|[/\\]{2})"""), "a module of another site"),
    (re.compile(r"""\b(?:fetch|importScripts)\s*\(\s*['"`](?:(?:https?|wss?|ftp|file):|[/\\]{2})"""), "a file of another site"),
    (re.compile(r"""\bnew\s+(?:EventSource|WebSocket)\s*\("""), "a connection to a server"),
    (re.compile(r"RTCPeerConnection\b"), "a WebRTC connection (no other part of the policy stops one where webrtc 'block' is not known)"),
]
IMPORTED = re.compile(r"""(?:^|[;}\s])(?:import|export)\b[^'"`;()]*?\bfrom\s*['"]([^'"]+)['"]|(?:^|[;}\s])import\s*\(?\s*['"]([^'"]+)['"]""", re.M)
#: files a scene may bring. Not .svg, .htm, .xhtml, .xml, .pdf: those open as pages of their own, without our policy
KINDS = {".html", ".js", ".mjs", ".css", ".json", ".glb", ".gltf", ".bin", ".hdr", ".exr", ".ktx2", ".wasm", ".webp", ".png", ".jpg", ".jpeg", ".gif", ".avif",
         ".mp3", ".ogg", ".wav", ".m4a", ".woff2", ".woff", ".ttf", ".txt", ".glsl"}
#: what is there in the frame but not what it is elsewhere
DIFFERENT = [
    (re.compile(r"\bindexedDB\b"), "IndexedDB cannot be opened in the shell: the scene has to go on without"),
    (re.compile(r"\bcaches\s*(?:\?\.|\.)\s*(?:open|match|has|keys|delete)\b"), "Cache storage cannot be opened in the shell"),
    (re.compile(r"\bdocument\s*\.\s*cookie\b"), "document.cookie is an error in the shell"),
    (re.compile(r"\bnavigator\s*(?:\?\.|\.)\s*locks\b"), "locks hold for this page only in the shell"),
]
VERSION = re.compile(r"/(?:[\w.~-]+/)*?[0-9a-f]{16}/")
VERSION_END = re.compile(r"[0-9a-f]{16}/$")
#: a browser asks each time whether what it has is still so (any of them)
FRESH = {"no-cache", "no-store", "max-age=0"}
HOST = re.compile(r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
SAFE = re.compile(r"[\w.@+()\- ]+(?:/[\w.@+()\- ]+)*")
#: what `assets` makes for the shell's site: a font's name is its contents, so it can be kept for good
ASSET = re.compile(r"fonts\.css|fonts/[0-9a-f]{16}\.woff2|covers/[A-Za-z0-9][\w-]*(?:\.[\w-]+)*\.(?:jpg|webp|avif|png)|licenses/[\w-]+\.txt")
FONT_URL = re.compile(r"""url\(\s*["']?([^"')]+)["']?\s*\)""")
KEPT_SECONDS = 30 * 86400
#: of a scene: what runs, or says what runs. Looked at every time by `watch`, the rest once a day
RUNS = (".html", ".js", ".mjs", ".css", ".json", ".wasm")
DAY = 86400


class Refused(Exception):
    """Said to whoever runs this, in one line."""


def safe(path: str) -> str:
    if not SAFE.fullmatch(path) or any(part.startswith(".") for part in path.split("/")):
        raise Refused(f"not a path of a file to deploy: {path!r}")
    return path


def left_out(text: str) -> list[str]:
    """What the list says is not brought along, on purpose."""
    lines = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    return [safe(line[1:].strip()) for line in lines if line.startswith("-")]


def read_list(text: str) -> list[str]:
    lines = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    files = [safe(line) for line in lines if line and not line.startswith("-")]
    if not files:
        raise Refused("the list is empty")
    if len(set(files)) != len(files):
        raise Refused("the list has a file twice")
    return sorted(files)


def line_of(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def blanked(code: str) -> str:
    """JavaScript without its comments, line for line (roughly: a string that looks like one is taken for one)."""
    keep = lambda m: re.sub(r"[^\n]", " ", m.group())  # noqa: E731
    return re.sub(r"(?m)(?<![:'\"`\\])//[^\n]*$", keep, re.sub(r"/\*[\s\S]*?\*/", keep, code))


#: a style sheet from left to right, as far as it takes to know where a comment begins (the one group): not after a backslash, in
#: a string (one that is not closed ends with its line) or in an address without quotes, up to its bracket
CSS_TOKEN = re.compile(r"""(?<![\w\\-])(?:\\?u|\\0{0,4}[57]5\s?)(?:\\?r|\\0{0,4}[57]2\s?)(?:\\?l|\\0{0,4}[46]c\s?)\(\s*(?!["'\s])(?:\\[\s\S]|[^)\\])*"""
                       r"""|\\[\s\S]|"(?:\\[\s\S]|[^"\\\n\r\f])*"?|'(?:\\[\s\S]|[^'\\\n\r\f])*'?|(/\*[\s\S]*?(?:\*/|$))""", re.I)
CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|(\r\n|[\n\r\f])|([\s\S]))")
CSS_REF = re.compile(r"""(?:url\(\s*|@import\s*(?:url\(\s*)?)(?:"([^"]*)"|'([^']*)'|([^)\s"']+))""", re.I)
SRCSET_WS = " \t\n\r\f"


def clean_url(value: str) -> str:
    """A URL as a browser reads it before its scheme: outer C0 controls and spaces gone, tabs and line breaks removed."""
    return re.sub(r"[\t\n\r]", "", value).strip(C0_SPACE)


def is_external(value: str) -> bool:
    return bool(ELSEWHERE.match(clean_url(value)))


def is_script_url(value: str) -> bool:
    return clean_url(value)[:11].lower() == "javascript:"


def css_read(text: str) -> str:
    """A style sheet without its comments and with its escapes, as a browser has it (roughly)."""
    text = CSS_TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m[1]) if m[1] else m[0], text)
    def one(m):
        if m.group(1):
            cp = int(m.group(1), 16)
            return "\ufffd" if cp == 0 or cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF else chr(cp)
        if m.group(2):
            return ""
        return m.group(3)
    return CSS_ESCAPE.sub(one, text)


def css_remote(text: str) -> list[int]:
    """Where in `text` a style loads from another site (an index into its text with comments blanked and escapes read)."""
    read = css_read(text)
    found = []
    for m in CSS_REF.finditer(read):
        target = next((group for group in m.groups() if group is not None), "")
        if is_external(target):
            found.append(m.start())
    return found


def srcset_urls(value: str) -> list[str]:
    """The URLs of a srcset, as HTML reads them: a comma inside a URL (data:…) is part of it, not a separator."""
    urls, i, n = [], 0, len(value)
    while i < n:
        while i < n and (value[i] in SRCSET_WS or value[i] == ","):
            i += 1
        if i >= n:
            break
        j = i
        while j < n and value[j] not in SRCSET_WS:
            j += 1
        url, i = value[i:j], j
        trailing = url.endswith(",")
        while url.endswith(","):
            url = url[:-1]
        if url:
            urls.append(url)
        if trailing:
            continue
        depth = 0
        while i < n:
            ch = value[i]
            if ch == "(":
                depth += 1
            elif ch == ")" and depth:
                depth -= 1
            elif ch == "," and depth == 0:
                i += 1
                break
            i += 1
    return urls


#: the elements whose text is no markup in HTML, and those that have no end there
RAW = ("script", "style")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
#: what begins SVG and MathML, and what in them holds HTML again
FOREIGN = ("svg", "math")
HTML_WITHIN = {"foreignobject", "desc", "title", "annotation-xml", "mi", "mo", "mn", "ms", "mtext"}
#: in HTML, where a tag may be text, or nothing
NO_TAGS = ("title", "textarea", "noscript", "select", "xmp", "iframe", "noembed", "noframes", "plaintext")
#: comments and sections that do not end at one place for every reader (HTML's own, SVG's, Python's of one version or another)
ODD = re.compile(r"<!---?>|--!>|<!\[")
ODD_END = "a reader may take another end for it, and what is behind would not be looked at"


class PageCheck(html.parser.HTMLParser):
    """What in a page the scenes' policy would stop, with its line: read as a browser reads it (tags, attributes and
    entities in any case or order; inline styles including escapes and comments; srcset, meta refresh, SVG links, srcdoc)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[int, str]] = []
        self.script = None
        self.style = None
        self.within: list[str] = []               # what of FOREIGN or NO_TAGS is open, and what is open in it
        self.raw: list[tuple[int, int]] = []      # where the text of a script or a style is
        self.lines = [0]                          # where each line begins

    def feed(self, data):
        self.lines += [m.end() for m in re.finditer("\n", data)]
        super().feed(data)

    def at(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def say(self, line: int, why: str):
        self.out.append((line, why))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = [(key.lower(), value or "") for key, value in attrs]
        line = self.getpos()[0]
        if (self.within or tag in FOREIGN or tag in NO_TAGS) and tag not in VOID:
            self.within.append(tag)
        rels = set()
        for key, value in attrs:
            if key == "rel":
                rels.update(value.lower().split())
        for key, value in attrs:
            if re.fullmatch(r"on[a-z]+", key):
                self.say(line, f"{key}=: use addEventListener in a script file")
            if is_script_url(value):
                self.say(line, f'{key}="javascript:…"')
            if key == "srcdoc":
                self.say(line, "srcdoc=: an inline page")
            if key == "style":
                if css_remote(value):
                    self.say(line, "a style loads from another site")
            if name_loads(tag, key):
                if is_external(value):
                    self.say(line, f"<{tag}> loads from another site: {clean_url(value)[:80]}")
            if tag == "link" and key == "href" and LINKS & rels:
                if is_external(value):
                    self.say(line, f"<link> loads from another site: {clean_url(value)[:80]}")
            if (tag in ("img", "source") and key == "srcset") or (tag == "link" and key == "imagesrcset"):
                for url in srcset_urls(value):
                    if is_external(url):
                        self.say(line, f"<{tag}> loads from another site: {clean_url(url)[:80]}")
                        break
            if tag == "video" and key == "poster":
                if is_external(value):
                    self.say(line, f"<{tag}> loads from another site: {clean_url(value)[:80]}")
            if tag in ("a", "area") and key == "ping":
                if any(is_external(part) for part in value.split()):
                    self.say(line, f"<{tag}> loads from another site: {clean_url(value)[:80]}")
            if tag in ("button", "input") and key == "formaction":
                if is_external(value):
                    self.say(line, f"<{tag}> loads from another site: {clean_url(value)[:80]}")
            if tag in HREF_LOADS and key in ("href", "xlink:href"):
                if is_external(value):
                    self.say(line, f"<{tag}> loads from another site: {clean_url(value)[:80]}")
            if key == "background" and is_external(value):
                self.say(line, f"<{tag}> loads from another site: {clean_url(value)[:80]}")
        if {"dns-prefetch", "preconnect"} & rels:
            self.say(line, '<link rel="dns-prefetch|preconnect">: it tells another site\'s server something, and no policy stops it')
        if tag == "meta" and any(key == "http-equiv" and value.strip().lower() == "refresh" for key, value in attrs):
            self.say(line, "a meta refresh (<meta http-equiv=\"refresh\">): it can go where the policy does not stop it")
        if tag in ("form", "iframe", "base"):
            self.say(line, f"<{tag}>: the policy does not allow it")
        if tag == "script":
            kind = next((value.strip().lower() for key, value in attrs if key == "type"), "")
            self.script = {"line": line, "at": self.at() + len(self.get_starttag_text()), "foreign": len(self.within) > 1, "src": any(key == "src" for key, _ in attrs), "type": kind, "text": []}
        elif tag == "style":
            self.style = {"line": line, "at": self.at() + len(self.get_starttag_text()), "foreign": len(self.within) > 1, "text": []}

    def handle_startendtag(self, tag, attrs):
        """`<script/>` closes nothing in HTML, where what follows is the script still, and is closed in SVG: nobody has to guess."""
        if tag.lower() in RAW:
            self.say(self.getpos()[0], f"<{tag.lower()}/>: write its end as a tag of its own, </{tag.lower()}>")
        self.handle_starttag(tag, attrs)
        if tag.lower() not in NO_TAGS or set(FOREIGN).intersection(self.within):
            self.handle_endtag(tag)

    def set_cdata_mode(self, elem, *args, **more):
        """Only what these two hold is no markup. (Python takes more for text, a title too; in SVG that one holds tags.)"""
        if elem.lower() in RAW:
            super().set_cdata_mode(elem, *args, **more)

    def handle_endtag(self, tag):
        tag = tag.lower()
        self.leave(tag)
        if tag == "script" and self.script is not None:
            script, self.script = self.script, None
            self.odd(script)
            if not script["src"] and script["type"] not in DATA_SCRIPTS and "".join(script["text"]).strip():
                self.say(script["line"], "an inline script: put it in a file of its own")
        elif tag == "style" and self.style is not None:
            style, self.style = self.style, None
            self.odd(style)
            text = "".join(style["text"])
            read = css_read(text)
            for at in css_remote(text):
                self.say(style["line"] + read[:at].count("\n"), "a style loads from another site")

    def leave(self, tag: str):
        """An end tag, in what is open. In SVG and MathML a browser passes over one that does not fit while HTML is open in there; so
        does this, and is still inside then: rather too long than too short."""
        if self.within and self.within[-1] == tag:
            self.within.pop()
        elif tag in FOREIGN and tag in self.within:
            last = len(self.within) - 1 - self.within[::-1].index(tag)
            if not HTML_WITHIN.intersection(self.within[last:]):
                del self.within[last:]
        elif tag in NO_TAGS and tag in self.within and not set(FOREIGN).intersection(self.within[:self.within.index(tag)]):
            del self.within[self.within.index(tag):]

    def odd(self, element: dict):
        """In SVG a script and a style hold tags, and in a title there is none: there what looks like a tag is not left to be read in
        two ways."""
        self.raw.append((element["at"], self.at()))
        if element["foreign"] and re.search(r"<[a-z!/?]", "".join(element["text"]), re.I):
            self.say(element["line"], f"markup in a script or a style ({ODD_END})")

    def handle_data(self, data):
        if self.script is not None:
            self.script["text"].append(data)
        elif self.style is not None:
            self.style["text"].append(data)

    def close(self):
        super().close()
        if self.script is not None:
            self.handle_endtag("script")
        if self.style is not None:
            self.handle_endtag("style")


def name_loads(tag: str, key: str) -> bool:
    return LOADS.get(tag) == key


def page_troubles(text: str) -> list[tuple[int, str]]:
    """What in a page the scenes' policy would stop, with its line."""
    check = PageCheck()
    check.feed(text)
    check.close()
    out = check.out
    for m in ODD.finditer(text):
        if not any(begin <= m.start() < end for begin, end in check.raw):        # (there it is text, or was looked at: `odd`)
            out.append((line_of(text, m.start()), f"{m[0]} ({ODD_END})"))
    return out


def code_troubles(text: str) -> list[tuple[int, str]]:
    code = re.sub(r"\\([\\/])", r"\1", blanked(text))        # (a string's `\/` is a slash, and `\\` one backslash)
    out = [(line_of(code, m.start()), why) for pattern, why in CODE for m in pattern.finditer(code)]
    for m in IMPORTED.finditer(code):
        name = m.group(1) or m.group(2)
        if not name.startswith((".", "/")) and not ELSEWHERE.match(name) and name != "three" and not name.startswith("three/addons/"):
            out.append((line_of(code, m.start(1) if m.group(1) else m.start(2)), f"the bare import '{name}': only three and three/addons/… are written as paths"))
    return out


def troubles(path: str, body: bytes) -> list[str]:
    """What in a file of a scene would not work in the shell."""
    if path.startswith(THREE + "/"):
        return []
    if path.endswith(".html"):
        found = page_troubles(body.decode("utf-8"))
    elif path.endswith((".js", ".mjs")):
        found = code_troubles(body.decode("utf-8"))
    elif path.endswith(".css"):
        text = body.decode("utf-8")
        read = css_read(text)
        found = [(line_of(read, at), "a style loads from another site") for at in css_remote(text)]
    else:
        return []
    return [f"{path}:{line}: {why}" for line, why in sorted(set(found))]


def differences(path: str, body: bytes) -> list[str]:
    """What in a scene's own code works differently in the shell, to be looked at."""
    if path.startswith(THREE + "/") or not path.endswith((".js", ".mjs")):
        return []
    code = blanked(body.decode("utf-8"))
    return [f"{path}:{line_of(code, m.start())}: {why}" for pattern, why in DIFFERENT for m in pattern.finditer(code)]


def page_ready(text: str, path: str) -> str:
    """A scene's page as a static host can give it out: its policy inside, before anything it applies to."""
    text = ROBOTS.sub("", IMPORT_MAP.sub("", text))
    head = f'<meta http-equiv="Content-Security-Policy" content="{SCENE_CSP}">\n<meta name="robots" content="noindex">\n'
    storage = posixpath.relpath(STORAGE_AT, posixpath.dirname(path) or ".")
    try:
        text = with_storage(text, storage, head)
    except ValueError as failure:
        raise Refused(f"{path}: {failure}") from None
    first = First()
    first.feed(text)
    if first.seen[:3] != [("meta", {"http-equiv": "Content-Security-Policy", "content": SCENE_CSP}), ("meta", {"name": "robots", "content": "noindex"}),
                          ("script", {"src": storage})]:
        raise Refused(f"{path}: the scenes' policy would not be the first thing of this page")
    return text


class First(html.parser.HTMLParser):
    """The elements of a page in the order a browser meets them (comments are none)."""

    def __init__(self):
        super().__init__()
        self.seen: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        self.seen.append((tag, dict(attrs)))


MODULE = re.compile(r'''<script\b(?=[^>]*\btype\s*=\s*["']?module)[^>]*\bsrc\s*=\s*["']([^"']+)["']''', re.I)
STATIC = re.compile(r"""(?:^|[;}\n])\s*(?:import|export)\b[^'"`;()]*?\bfrom\s*['"]([^'"]+)['"]|(?:^|[;}\n])\s*import\s*['"]([^'"]+)['"]""")


def preloaded(page: str, files: dict[str, bytes]) -> bytes:
    """A page that names every module it will ask for: without that a browser learns of them level by level, a round trip each."""
    text, here = files[page].decode("utf-8"), posixpath.dirname(page)
    found: dict[str, None] = {}                                  # as they are asked for, with their ?query, relative to the page
    ahead = [(here, m.group(1)) for m in MODULE.finditer(text)]
    while ahead:
        base, name = ahead.pop(0)
        path = posixpath.normpath(posixpath.join(base, name.partition("?")[0]))
        address = posixpath.relpath(path, here or ".") + name[len(name.partition("?")[0]):]
        if path not in files or address in found:
            continue
        found[address] = None
        code = blanked(files[path].decode("utf-8"))
        ahead += [(posixpath.dirname(path), m.group(1) or m.group(2)) for m in STATIC.finditer(code)]
    links = "".join(f'<link rel="modulepreload" href="{html.escape(a if a.startswith(".") else "./" + a)}">\n' for a in found)
    end = re.search(r"</head\s*>", text, re.I)
    return (text[:end.start()] + links + text[end.start():] if end and links else text).encode("utf-8")


def prepared(path: str, body: bytes) -> bytes:
    if path.endswith((".js", ".mjs")):
        here = posixpath.dirname(path)
        three = posixpath.relpath(THREE, here)
        return rewrite_imports(body.decode("utf-8"), three if three.startswith(".") else f"./{three}").encode("utf-8")
    if path.endswith(".html"):
        return page_ready(body.decode("utf-8"), path).encode("utf-8")
    return body


def entry(body: bytes) -> dict:
    return {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}


def put(out: Path, name: str | None, files: dict[str, bytes], **more) -> tuple[Path, Path]:
    """Write `files` below out/<name> (their version, when there is no name) and the manifest beside it."""
    listed = {path: entry(files[path]) for path in sorted(files)}
    version = hashlib.sha256(json.dumps(listed, sort_keys=True).encode()).hexdigest()[:16]
    target = out / (name or version)
    if target.exists():
        raise Refused(f"{target} is there already")
    for path, body in files.items():
        file = target / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(body)
    manifest = out / f"{target.name}.manifest.json"
    manifest.write_text(json.dumps({"version": version, **more, "files": listed}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return target, manifest


DYNAMIC = re.compile(r"""\bimport\s*\(\s*(['"])([^'"]+)\1\s*\)""")


def strangers(path: str, body: bytes, files: set[str], without: set[str]) -> tuple[bytes, list[str]]:
    """A program without the imports of what is left out on purpose, and what it asks for that nobody listed."""
    if path.startswith(THREE + "/") or not path.endswith((".js", ".mjs")):
        return body, []
    text = body.decode("utf-8")
    at = lambda name: posixpath.normpath(posixpath.join(posixpath.dirname(path), name.partition("?")[0]))
    code = blanked(text)
    for m in reversed(list(DYNAMIC.finditer(code))):
        if m.group(2).startswith(".") and at(m.group(2)) in without:
            text = text[:m.start()] + "Promise.reject(new Error('left out of this package'))" + text[m.end():]
    code = blanked(text)
    wrong = [f"{path}:{line_of(code, m.start())}: imports {m.group(1) or m.group(2)}, which is not in the list (or is left out, and this does not wait for it)"
             for m in IMPORTED.finditer(code) if (m.group(1) or m.group(2)).startswith(".") and at(m.group(1) or m.group(2)) not in files]
    return text.encode("utf-8"), wrong


def scene_files(docs: Path, three: Path, listed: list[str], without: list[str] = ()) -> dict[str, bytes]:
    out = {STORAGE_AT: STORAGE.read_bytes()}
    wrong = []
    for path in listed:
        for prefix, root in (("docs/", docs), (THREE + "/", three)):
            if path.startswith(prefix):
                file = (root / path[len(prefix):]).resolve()
                if not file.is_relative_to(root.resolve()) or not file.is_file():
                    raise Refused(f"no such file: {path}")
                body = file.read_bytes()
                if PurePosixPath(path).suffix not in KINDS:       # (as it is written: x.HTML would be a page nobody looked into)
                    wrong.append(f"{path}: a file of this kind can be opened as a page, without the policy, or its ending is not in small letters; not one of {' '.join(sorted(KINDS))}")
                    break
                body, unknown = strangers(path, body, set(listed), set(without))
                wrong += troubles(path, body) + unknown
                out[path] = prepared(path, body)
                break
        else:
            raise Refused(f"neither docs/ nor {THREE}/: {path}")
    if wrong:
        raise Refused("this would not work in the shell:\n  " + "\n  ".join(wrong))
    return {path: preloaded(path, out) if path.endswith(".html") else body for path, body in out.items()}


def kinship(a: str, b: str) -> str | None:
    """Whether two host names may be one site to a browser: as `kinship` of scenes.js. Only the last two parts are
    compared: a multi-part public suffix (co.uk, github.io, ts.net) is not in a list here, so play.example.co.uk and
    scenes.example.co.uk look alike though they are one site, and a.co.uk and b.co.uk are two. "separateSite" is the
    operator's word that the names are different sites."""
    x, y = (h.lower().removesuffix(".") for h in (a, b))
    if x == y or x.endswith("." + y) or y.endswith("." + x):
        return "same"
    if any(re.fullmatch(r"[\d.]+", h) or ":" in h or "." not in h for h in (x, y)):
        return None
    return "alike" if x.split(".")[-2:] == y.split(".")[-2:] else None


def assets(css: list[Path], licenses: Path, covers: Path | None, names: dict[str, str]) -> dict[str, bytes]:
    """Fonts under names that are their contents, the texts of their licenses, and the doors' pictures. `names`: the families
    of the style sheets → what the shell calls them."""
    out: dict[str, bytes] = {}
    sheet = []
    for file in css:
        def moved(m, base=file.parent):
            body = (base / m.group(1)).read_bytes()
            path = f"fonts/{hashlib.sha256(body).hexdigest()[:16]}.woff2"
            out[path] = body
            return f"url({path})"
        text = FONT_URL.sub(moved, re.sub(r"/\*[\s\S]*?\*/", "", file.read_text(encoding="utf-8")))
        for old, new in names.items():
            text = re.sub(rf"""(font-family:\s*)["']?{re.escape(old)}["']?(?=[;}}])""", rf'\1"{new}"', text)
        sheet.append(text.strip())
    out["fonts.css"] = ("\n".join(sheet) + "\n").encode("utf-8")
    out.update({f"licenses/{file.name}": file.read_bytes() for file in sorted(licenses.glob("*.txt"))})
    if covers:
        out.update({f"covers/{file.name}": file.read_bytes() for file in sorted(covers.iterdir())})
    return checked_assets(out)


def checked_assets(files: dict[str, bytes]) -> dict[str, bytes]:
    for path, body in files.items():
        if not ASSET.fullmatch(path):
            raise Refused(f"not one of the shell's assets: {path}")
        if path.startswith("fonts/") and hashlib.sha256(body).hexdigest()[:16] != path[6:22]:
            raise Refused(f"{path}: its name is not its contents")
    asked = set(FONT_URL.findall(files.get("fonts.css", b"").decode("utf-8")))
    if missing := asked - set(files):
        raise Refused(f"fonts.css asks for a file that is not there: {min(missing)}")
    if asked and not any(path.startswith("licenses/") for path in files):
        raise Refused("fonts are given out with the text of their license")
    return files


def shell_files(scenes: Path, site: str, extra: Path | None = None) -> tuple[dict[str, bytes], list[str]]:
    """The files of the shell's site, and what its frame may show: the version of each scene, on its site."""
    own = urlsplit(site)
    if own.scheme != "https" or not own.hostname or own.path not in ("", "/"):
        raise Refused("--site is the address the shell is at, https://…")
    body = scenes.read_bytes()
    origins = set()
    for name, scene in json.loads(body)["scenes"].items():
        url = urlsplit(scene["url"])
        # (this goes into a policy as it is written: a plain name and a port, nothing else)
        if url.scheme != "https" or not re.fullmatch(HOST.pattern + r"(?::[0-9]{1,5})?", url.netloc):
            raise Refused(f"{name}: its url has to be https:// and a plain host name")
        kin = kinship(url.hostname, own.hostname)
        if kin == "same":
            raise Refused(f"{name}: {url.hostname} is a part of {own.hostname}. Somebody else's program needs a domain of its own")
        if kin == "alike" and scene.get("separateSite") is not True:
            raise Refused(f"{name}: {url.hostname} and {own.hostname} end alike. If names below that ending belong to different people (the public suffix "
                          'list has it: github.io, ts.net; or a.co.uk and b.co.uk), say "separateSite": true for this scene; if both are the same name below '
                          'a multi-part suffix (play.example.co.uk and scenes.example.co.uk are one site), do not; else give scenes a domain of their own')
        version = VERSION.match(url.path)
        if not version:
            raise Refused(f"{name}: its url has to be of one version, as `scene` made it (…/<16 letters and digits>/…)")
        if scene.get("reviewed") not in (None, "", version.group().rstrip("/").rsplit("/", 1)[1]):
            raise Refused(f"{name}: \"reviewed\" is another version than the one in its url: somebody has to have read this one (README)")
        origins.add(f"https://{url.netloc}{version.group()}")   # only that: not what else is on the scenes' site
    web, bridge, shell = (CLIENTS / d for d in ("web", "bridge3d", "shell"))
    out = {"index.html": web / "index.html", "styles.css": web / "styles.css", "clients/web/styles.css": web / "styles.css",
           **{f"clients/shell/{name}": shell / name for name in ("index.html", "signed-in.html", "shell.css", "fonts.css")}}
    for file in sorted((web / "src").glob("*.js")):
        out[f"src/{file.name}"] = out[f"clients/web/src/{file.name}"] = file
    for name, root in (("bridge3d", bridge), ("shell", shell)):
        out.update({f"clients/{name}/src/{file.name}": file for file in sorted((root / "src").glob("*.js"))})
    files = {**{path: file.read_bytes() for path, file in out.items()}, "clients/shell/scenes.json": body}
    if extra:
        more = checked_assets({PurePosixPath(f.relative_to(extra)).as_posix(): f.read_bytes() for f in extra.rglob("*") if f.is_file()})
        files.update({f"clients/shell/{path}": content for path, content in more.items()})
        # The first piece has the letters of the page itself: asked for with the page, not only when the first word is drawn
        if first := FONT_URL.search(more.get("fonts.css", b"").decode("utf-8")):
            page = files["clients/shell/index.html"].decode("utf-8")
            files["clients/shell/index.html"] = page.replace("</head>", f'  <link rel="preload" href="{first.group(1)}" as="font" type="font/woff2" crossorigin>\n</head>', 1).encode("utf-8")
    for name, scene in json.loads(body)["scenes"].items():
        for cover in scene.get("cover", []):
            if f"clients/shell/{cover}" not in files:
                raise Refused(f"{name}: there is no {cover} (--assets)")
    return stamped(files), sorted(origins)


def stamped(files: dict[str, bytes]) -> dict[str, bytes]:
    """With one name for all of it, in the page, its style and its two entries: main.js compares them before anything runs."""
    build = hashlib.sha256(b"".join(f"{path} {hashlib.sha256(files[path]).hexdigest()}\n".encode() for path in sorted(files) if not path.endswith("scenes.json"))).hexdigest()[:16]
    for path, before, after in (("index.html", b'data-build=""', f'data-build="{build}"'), ("shell.css", b'--build: "";', f'--build: "{build}";'),
                                ("src/main.js", b"const BUILD = '';", f"const BUILD = '{build}';"), ("src/start.js", b"const BUILD = '';", f"const BUILD = '{build}';")):
        body = files[f"clients/shell/{path}"]
        if body.count(before) != 1:
            raise Refused(f"clients/shell/{path}: no place for the build")
        files[f"clients/shell/{path}"] = body.replace(before, after.encode())
    return files


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(base: str, path: str, scene: bool = False) -> tuple[bytes, object] | None:
    """What is at an address: the body and the headers. `scene`: asked for as the frame does, which has no origin."""
    request = urllib.request.Request(f"{base.rstrip('/')}/{quote(path)}", headers={"Cache-Control": "no-cache", "Origin": "null"} if scene else {"Cache-Control": "no-cache"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as answer:
            return answer.read(), answer.headers
    except urllib.error.HTTPError:
        return None


def header_values(headers, name: str) -> list[str]:
    """Every value of one header, in order: a proxy may send it more than once and `get` shows only the first."""
    return list(headers.get_all(name) or [])


def cache_control(headers) -> list[str]:
    return [part.strip().lower() for value in header_values(headers, "Cache-Control") for part in value.split(",") if part.strip()]


def is_kept(headers) -> bool:
    parts = cache_control(headers)
    if any(part in ("no-cache", "no-store") for part in parts):
        return False
    ages = [int(m.group(1)) for part in parts if (m := re.fullmatch(r"max-age=(\d+)", part))]
    return "immutable" in parts and bool(ages) and min(ages) >= KEPT_SECONDS


def stays_fresh(headers) -> bool:
    return bool(FRESH & set(cache_control(headers)))


def policies(headers) -> list[list[tuple[str, str]]]:
    """Every Content-Security-Policy sent, in headers of their own or with commas between them in one: its directives in order."""
    sent = [one for value in header_values(headers, "Content-Security-Policy") for one in value.split(",") if one.strip()]
    return [[(name.lower(), " ".join(rest)) for name, *rest in (part.split() for part in one.split(";") if part.strip())] for one in sent]


def policy_of(headers) -> dict[str, str]:
    """The directives of a Content-Security-Policy, when there is exactly one: of two of one name the first, as a browser has it."""
    sent = policies(headers)
    return dict(reversed(sent[0])) if len(sent) == 1 else {}


def policy_troubles(headers) -> list[str]:
    """What makes a policy another than it reads."""
    sent = policies(headers)
    if len(sent) > 1:
        return ["more than one Content-Security-Policy header"]
    names = [name for name, _ in (sent[0] if sent else ())]
    return [f"the Content-Security-Policy names {name} more than once" for name in sorted({n for n in names if names.count(n) > 1})]


def allowed(said_all: dict, beside: list[str]) -> list[str]:
    """What the frame may show: the scenes of the manifest, and `beside` them the versions of before, while pages with those are open."""
    # Nothing but another version of what is there: the same site and the same place, no query and no fragment
    places = {VERSION_END.sub("", said) for said in said_all["frame_src"]}
    for url in beside:
        if not VERSION_END.search(url) or VERSION_END.sub("", url) not in places:
            raise Refused(f"--beside is another version of a scene of the manifest, {' or '.join(sorted(places))}<16 letters and digits>/ : {url}")
    return sorted({*said_all["frame_src"], *beside})


def check(manifest: Path, where: str, beside: list[str] = ()) -> list[str]:
    """What is not as the manifest says. `beside`: versions of before that are allowed too, for now."""
    said_all = json.loads(manifest.read_text(encoding="utf-8"))
    files, kind = said_all["files"], said_all.get("kind")
    remote = where.startswith(("https://", "http://"))
    wrong = []
    for path, said in files.items():
        safe(path)
        if remote:
            fetched = fetch(where, path, kind == "scene")
            body, headers = fetched if fetched is not None else (None, None)
            if body is not None and kind == "scene":
                origins = header_values(headers, "Access-Control-Allow-Origin")
                if len(origins) > 1:
                    wrong.append(f"more than one Access-Control-Allow-Origin header  {path}")
                elif origins != ["*"]:
                    wrong.append(f"no Access-Control-Allow-Origin: *  {path}")
            if body is not None and kind == "shell":
                controls = header_values(headers, "Cache-Control")
                if len(controls) > 1:
                    wrong.append(f"more than one Cache-Control header  {path}")
                elif path.startswith("clients/shell/fonts/"):
                    if not is_kept(headers):
                        wrong.append(f"no Cache-Control: max-age=31536000, immutable (30 days at the least)  {path}")
                elif not stays_fresh(headers):
                    wrong.append(f"no Cache-Control: no-cache  {path}")
        else:
            file = Path(where) / path
            body = file.read_bytes() if file.is_file() and not file.is_symlink() else None
        if body is None:
            wrong.append(f"missing    {path}")
        elif entry(body) != said:
            wrong.append(f"different  {path}")
    if remote and kind == "shell":
        for page in ("", "index.html", "clients/shell/", "clients/shell/index.html", "clients/shell/signed-in.html"):
            found = fetch(where, page)
            if found is None:
                if not page.endswith(".html"):                    # (those were said above)
                    wrong.append(f"missing    /{page}")
                continue
            body, headers = found
            if not page.endswith(".html"):
                if entry(body) != files.get(f"{page}index.html"):
                    wrong.append(f"different  /{page} is not {page}index.html")
                controls = header_values(headers, "Cache-Control")
                if len(controls) > 1:
                    wrong.append(f"more than one Cache-Control header  /{page}")
                elif not stays_fresh(headers):
                    wrong.append(f"no Cache-Control: no-cache  /{page}")
            kinds = header_values(headers, "X-Content-Type-Options")
            if len(kinds) > 1:
                wrong.append(f"more than one X-Content-Type-Options header  /{page}")
            elif not kinds or kinds[0].strip().lower() != "nosniff":
                wrong.append(f"no X-Content-Type-Options: nosniff  /{page}")
            referrer = header_values(headers, "Referrer-Policy")
            if len(referrer) > 1:
                wrong.append(f"more than one Referrer-Policy header  /{page}")
            elif not referrer or referrer[0].strip().lower() != "no-referrer":
                wrong.append(f"no Referrer-Policy: no-referrer  /{page}")
            wrong += [f"{why}  /{page}" for why in policy_troubles(headers)]
            policy = policy_of(headers)
            shell_page = page.startswith("clients/shell/")
            required = list(SHELL_REQUIRED if shell_page else CLIENT_REQUIRED)
            if shell_page and (page != "clients/shell/signed-in.html" or policy.get("frame-src", "'none'") != "'none'"):      # (it has no frame)
                required.append(("frame-src", " ".join(allowed(said_all, beside))))
            for directive, value in required:
                if " ".join(sorted((policy.get(directive) or "").split())) != " ".join(sorted(value.split())):
                    wrong.append(f"the header of /{page} has {directive} {policy.get(directive, '(none)')}, not {value}")
            # One beside those can loosen them, as script-src-elem goes before script-src: only what we send ourselves, and a 'none'
            known = {*(() if shell_page else (*SHELL_REQUIRED, ("form-action", "'self'"), ("frame-src", " ".join(allowed(said_all, beside))))), ("upgrade-insecure-requests", "")}
            for directive, value in policy.items():
                if directive not in dict(required) and value != "'none'" and (directive, " ".join(sorted(value.split()))) not in known:
                    wrong.append(f"the header of /{page} has {directive} {value}, which is not in the policy it should have")
    if not remote:
        there = {PurePosixPath(f.relative_to(where)).as_posix() for f in Path(where).rglob("*") if f.is_symlink() or not f.is_dir()}
        wrong += [f"not listed {path}" for path in sorted(there - set(files))]
    return wrong


def close_scene(scenes: Path, name: str) -> bool:
    """Say `"closed": true` for one scene, and change nothing else. Written beside it, then put in its place."""
    before = json.loads(scenes.read_text(encoding="utf-8"))
    if before["scenes"][name].get("closed") is True:
        return False
    after = json.loads(json.dumps(before))
    after["scenes"][name]["closed"] = True
    handle, other = tempfile.mkstemp(prefix=".scenes-", dir=scenes.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(after, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(other, scenes.stat().st_mode & 0o777)
        back = json.loads(Path(other).read_text(encoding="utf-8"))
        if back["scenes"][name].pop("closed") is not True or back != {**before, "scenes": {**before["scenes"], name: {k: v for k, v in before["scenes"][name].items() if k != "closed"}}}:
            raise Refused("the list would have changed in more than that")
        os.replace(other, scenes)
    except BaseException:
        Path(other).unlink(missing_ok=True)
        raise
    return True


LOOK_SECONDS = 60                                                # for one file
ALL_SECONDS = 480                                                # and for all of them: the next look of a timer begins soon after
UNREAD = 3


class Unreachable(Exception):
    """The scenes' site does not answer: that says nothing about what is there."""


def look(base: str, path: str, said: dict) -> str | None:
    """What is wrong with one file of a scene where it is given out, or None."""
    request = urllib.request.Request(f"{base.rstrip('/')}/{quote(path)}", headers={"Cache-Control": "no-cache", "Origin": "null"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as answer:
            body, headers, until = b"", answer.headers, time.monotonic() + LOOK_SECONDS
            while len(body) <= said["bytes"] and (piece := answer.read(min(65536, said["bytes"] + 1 - len(body)))):      # (no more than it should be, and not for ever)
                body += piece
                if time.monotonic() > until:
                    raise Unreachable(f"{path}: too slow")
    except urllib.error.HTTPError as failure:
        if failure.code in (404, 410) or 300 <= failure.code < 400:
            return f"missing    {path}"
        raise Unreachable(f"{path}: {failure.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as failure:
        raise Unreachable(f"{path}: {type(failure).__name__}") from None
    if entry(body) != said:
        return f"different  {path}"
    origins = header_values(headers, "Access-Control-Allow-Origin")
    if len(origins) > 1:
        return f"more than one Access-Control-Allow-Origin header  {path}"
    return None if origins == ["*"] else f"no Access-Control-Allow-Origin: *  {path}"


def watch(manifest: Path, scenes: Path, state: Path, *, beside: str | None = None, everything: bool = False, pause: float = 20, now=time.time) -> tuple[int, list[str]]:
    """Compare a scene that is open with its manifest, for a timer. (0: as listed; 1: it is not, and the scene is closed, or could not be:
    that is said; 3: some of it could not be read and the rest is as listed, nothing was changed), and what to say. Each file counts by
    itself, and one that is wrong is looked at again before anything is done: that it cannot be read then does not make it right. `UNREAD` times 3 after one another is 1: nobody knows any
    more what is there. `beside`: the manifest is of a version of before, at this address, that pages still open may go to; what is
    wrong with it closes the scene that is in the list, as whoever can change the one can change the other."""
    scenes = scenes.resolve()                                    # (a link: the list is replaced where it leads, in the directory of whoever runs this)
    try:                                                         # (else that is found out on the day it matters)
        handle, trial = tempfile.mkstemp(prefix=".scenes-", dir=scenes.parent)
        os.close(handle)
        os.unlink(trial)
    except OSError as failure:
        raise Refused(f"{scenes.parent} cannot be written to: the scene could not be closed ({failure})") from None
    said_all = json.loads(manifest.read_text(encoding="utf-8"))
    if said_all.get("kind") != "scene":
        raise Refused("this is not the manifest of a scene")
    version = said_all["version"]
    found = {}
    for name, scene in json.loads(scenes.read_text(encoding="utf-8"))["scenes"].items():
        at = VERSION.match(urlsplit(scene["url"]).path)
        if not at:
            continue
        url = urlsplit(scene["url"])
        here = f"{url.scheme}://{url.netloc}{at.group()}"
        if beside is None and here.endswith(f"/{version}/"):
            found[name] = here
        elif beside is not None and beside.endswith(f"/{version}/") and VERSION_END.sub("", beside) == VERSION_END.sub("", here):
            found[name] = beside
    if not found:
        raise Refused(f"no scene of the list is version {version}" if beside is None else f"--beside is the address of version {version}, …/{version}/, beside a scene of the list: {beside}")
    try:
        last, _, unread = state.read_text().strip().partition(" ")
        last, unread = float(last), int(unread or 0)
    except (OSError, ValueError):
        last = unread = 0
    whole = everything or not 0 <= now() - last < DAY
    files = {safe(path): said for path, said in said_all["files"].items() if whole or path.endswith(RUNS)}
    base = next(iter(found.values()))

    def round_of(paths):
        wrong, silent, until = {}, {}, time.monotonic() + ALL_SECONDS
        for path in paths:
            if time.monotonic() > until:
                silent[path] = f"no time left for {path} and what comes after it"
                break
            try:
                if why := look(base, path, files[path]):
                    wrong[path] = why
            except Unreachable as failure:
                silent[path] = f"no answer: {failure}"
        return wrong, silent

    wrong, silent = round_of(files)
    if wrong:
        time.sleep(pause)
        again, more = round_of(wrong)
        wrong = {path: again.get(path) or f"{why} (and not to be read a second time)" for path, why in wrong.items() if path in again or path in more}
    said = [*wrong.values(), *silent.values()]
    if not wrong and silent:
        unread += 1
        state.write_text(f"{last} {unread}")
        if unread < UNREAD:
            return 3, [*said, f"nothing was changed ({unread} times after one another)"]
        said.append(f"not to be read {unread} times after one another")
    elif not wrong:
        if whole or unread:
            state.write_text(str(now() if whole else last))
        return 0, [f"as listed: {len(files)} of {len(said_all['files'])} files"]
    try:
        closed = [name for name in found if close_scene(scenes, name)]
    except (OSError, Refused) as failure:
        return 1, [*said, f"NOT CLOSED, do it by hand: {failure}"]
    return 1, [*said, f"closed: {', '.join(closed) or '(it was already)'}"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Make the files of the two sites, and check them where they are.")
    sub = ap.add_subparsers(dest="do", required=True)
    one = sub.add_parser("scene", help="copy a scene's listed files, ready for a static host")
    one.add_argument("--docs", type=Path, required=True)
    one.add_argument("--three", type=Path, required=True, help="an unpacked three package")
    one.add_argument("--files", type=Path, required=True)
    one.add_argument("--out", type=Path, required=True)
    one = sub.add_parser("shell", help="copy the shell's site")
    one.add_argument("--site", required=True, help="where the shell will be, https://…")
    one.add_argument("--scenes", type=Path, required=True)
    one.add_argument("--assets", type=Path, help="what `assets` made")
    one.add_argument("--out", type=Path, required=True)
    one = sub.add_parser("assets", help="fonts, their licenses and the doors' pictures, for the shell's site")
    one.add_argument("--css", type=Path, action="append", required=True, help="a style sheet with @font-face rules, its fonts beside it")
    one.add_argument("--family", action="append", default=[], metavar="OLD=NEW", help="what the shell calls a family of it ('Shell Text', 'Shell More')")
    one.add_argument("--licenses", type=Path, required=True, help="a directory of .txt files")
    one.add_argument("--covers", type=Path, help="a directory of pictures")
    one.add_argument("--out", type=Path, required=True)
    one = sub.add_parser("watch", help="for a timer: compare an open scene with its manifest, and close it when it is another")
    one.add_argument("manifest", type=Path)
    one.add_argument("--scenes", type=Path, required=True, help="the list the site gives out; only `closed` is ever changed")
    one.add_argument("--state", type=Path, required=True, help="where it keeps when it last looked at every file, and how often it had no answer; one for each manifest")
    one.add_argument("--beside", metavar="URL", help="the manifest is of a version of before, still at https://…/<version>/ : what is wrong there closes the scene of the list too")
    one.add_argument("--all", action="store_true", help="look at every file now")
    one = sub.add_parser("check", help="compare what is there with a manifest")
    one.add_argument("manifest", type=Path)
    one.add_argument("where", help="a directory, or the address it is given out at")
    one.add_argument("--beside", action="append", default=[], metavar="URL", help="https://…/<version>/ of a scene of before that may still be shown: until nobody has it open")
    args = ap.parse_args(argv)
    try:
        if args.do == "check":
            wrong = check(args.manifest, args.where, args.beside)
            print("\n".join(wrong) if wrong else "as listed")
            said_all = json.loads(args.manifest.read_text(encoding="utf-8"))
            if said_all.get("kind") == "shell" and (args.beside or any(" frame-src " in line for line in wrong)):
                print("Content-Security-Policy: " + SHELL_CSP.format(scenes=" ".join(allowed(said_all, args.beside))))
            return 1 if wrong else 0
        if args.do == "watch":
            code, said = watch(args.manifest, args.scenes, args.state, beside=args.beside, everything=args.all)
            print("\n".join(said))
            return code
        if args.do == "assets":
            if args.out.exists():
                raise Refused(f"{args.out} is there already")
            made = assets(args.css, args.licenses, args.covers, dict(f.split("=", 1) for f in args.family))
            for path, body in made.items():
                (args.out / path).parent.mkdir(parents=True, exist_ok=True)
                (args.out / path).write_bytes(body)
            print(f"{args.out}: {len(made)} files, {sum(map(len, made.values())) / 1e6:.1f} MB")
            return 0
        if args.do == "scene":
            text = args.files.read_text(encoding="utf-8")
            files = scene_files(args.docs, args.three, read_list(text), left_out(text))
            target, manifest = put(args.out, None, files, kind="scene")
            for said in (d for path, body in files.items() if path != STORAGE_AT for d in differences(path, body)):
                print(f"note: {said}", file=sys.stderr)
        else:
            files, origins = shell_files(args.scenes, args.site, args.assets)
            target, manifest = put(args.out, "shell", files, kind="shell", frame_src=origins)
            for name in (name for name, scene in json.loads(files["clients/shell/scenes.json"])["scenes"].items() if not scene.get("reviewed")):
                print(f"note: {name} is not reviewed: the page does not open it before \"reviewed\" is its version", file=sys.stderr)
            print("Content-Security-Policy of /clients/shell/:\n  " + SHELL_CSP.format(scenes=" ".join(origins)))
    except (Refused, OSError, ValueError, KeyError, AttributeError, TypeError) as failure:
        print(f"{type(failure).__name__}: {failure}" if not isinstance(failure, Refused) else failure, file=sys.stderr)
        return 2
    print(f"{target}: {len(files)} files, {sum(map(len, files.values())) / 1e6:.1f} MB\n{manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
