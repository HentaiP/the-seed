#!/usr/bin/env python3
"""What is put on the two sites, and whether it is still what was put there. Python standard library only.

    deploy_files.py scene --docs DOCS --three THREE --files LIST [--site https://SCENES/…/] --out DIR
    deploy_files.py shell --site https://PLAY --scenes scenes.json [--look NAME=SHEET.css] [--before OLD.manifest.json] --out DIR
    deploy_files.py both --pages OLD.manifest.json --also NEW.manifest.json --out DIR
    deploy_files.py check MANIFEST.json DIR | https://…

`scene` copies the files of LIST (one path a line: docs/…, vendor/three/…; # begins a comment) into DIR/<version>/, and
nothing else. What a page needs to run without a server's help is written into the copies: bare `three` imports become
relative paths, the import map (an inline script) goes, every module a page will ask for is named in its head
(modulepreload), and the first things of every page are the scenes' policy,
`noindex` and the storage the shell's frame does not have (kit/scene-storage.js). <version> is made of the contents, so
the address in the shell's list always means the same files. What the policy would stop once it is deployed is refused
here, with the file and the line: inline scripts and handlers, workers, other sites' files, other bare imports, and files of
a kind that is not on the list (KINDS): what a browser opens as a page has to be .html, which has the policy in it.
So is a path that leads out of <version>/ (/x.js, or more ../ than there are directories), in a page, a style, a program,
JSON or a model: to the policy the whole site is 'self', and what lies beside the scene there is nothing anybody looked at.
Pages, styles and programs have to be written in one plain way: whatever a browser could read otherwise than this tool is
refused, harmless or not, and the line says how to write it (HTML, SVG and ISLANDS are the elements; <!-- in a script, a
/> on anything but <br/> and its like or a shape of an SVG, a \\ in a style outside a string are examples). What is
written out is read once more, and not changed after that.
What works differently in the frame is said, and does not stop anything: IndexedDB, caches, cookies, locks.
`--site` is the address the versions will be below. It is written into the policy, since WebKit does not take 'self' for the
scene's own site in the shell's frame: without it no model, sky or sound that is read with fetch comes on an iPhone.

What LIST does not name but knows of is written `- docs/…  # why`: the page does without it, and an import of it fails there
as it would of a missing file. An import of any other file that is not in LIST is refused, of three's own files as well, and
so is what a page or a style sheet loads.

`shell` copies the text client, the shell page and the modules it uses, with your list of scenes: no test, no development
page, no hostile scene. The programs and styles go into v/<build>/, a directory named by their contents, and a page asks for
nothing outside its own: so while the site is being replaced nobody gets half of each. But a page may be of one build and the
machine that is asked for its programs still, or again, have the other: both have to be there on either side. `--before`
brings along what the pages of the build before ask for (its manifest, with the files beside it), and `both` makes the other
half: the pages of before with the programs of now as well. That goes up first, then the new one; and it is what one goes back
to. Nothing of a third build is in either. It prints the policy to send with the shell page. A scene on the site itself, or on a name that
may be a part of it, is refused (scenes.js `kinship` says when, and "separateSite").

`--look` brings along a look of a world's own (src/look.js), which a scene of the list asks for by its name: a style sheet, and what that
imports and shows, all of it below its directory. It is of the build, like the page's own styles. What it may not do is refused: a rule
that is not of the parts the page gives it (the class `look`), so that the door, what is asked about the player's data and the words about a sign-in
stay as they are; an address of another site; a font; a variable of the page's; a picture that is more than shapes.

Both write DIR/<name>.manifest.json next to what they made: the size and sha256 of every file. `check` reads each file
again, in a directory or as the site gives it out, and fails when one differs, is missing, or (a directory) is too many. It
follows what they ask for, too: files that are all as listed do not open when the list was short of one.
At an address it also reads the headers nobody would miss: Access-Control-Allow-Origin: * with a scene's files (without
it the frame cannot load them); the policy of the shell page (default-src, script-src, style-src, font-src, img-src,
connect-src, worker-src, form-action, base-uri, frame-ancestors, and frame-src where there is an iframe; and nothing
beside them but 'none', as script-src-elem or object-src would go before those),
Referrer-Policy: no-referrer and X-Content-Type-Options: nosniff; and Cache-Control: no-cache with everything of the
shell's site that keeps its address (without it a browser may open the page of before), so not below v/ (a font is kept
for good, with immutable). A header sent more than once is said. The addresses players open, / and /clients/shell/, are
read as well: a site may give out something else there.
Keep the manifest somewhere the site cannot change it.
"""

from __future__ import annotations

from contextlib import contextmanager
import argparse
import concurrent.futures
import hashlib
import html
import html.parser
import http.client
import ipaddress
import json
import posixpath
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from bisect import bisect_left
from decimal import Decimal, InvalidOperation
from functools import lru_cache, partial
from pathlib import Path, PurePosixPath
from typing import NamedTuple
from urllib.parse import quote, unquote, urlsplit

sys.dont_write_bytecode = True
CLIENTS = Path(__file__).resolve().parents[2]
for package in ("theseed-core", "theseed-fs"):
    sys.path.insert(0, str(CLIENTS.parent / "sdk" / "python" / package / "src"))
sys.path.insert(0, str(CLIENTS / "bridge3d" / "dev"))
from read_js import MODULE, THREE_NAME, Refused, Unread, is_bare, replaced, rewrite_imports  # noqa: E402
from read_js import text_of as read_text  # noqa: E402
from read_js import program as read_program  # noqa: E402
from serve import SCENE_CSP, SHELL_CSP, scene_csp, with_storage  # noqa: E402

#: each file is looked at several times, one after another
program = lru_cache(maxsize=1024)(partial(read_program, join_paths=True))
STORAGE = CLIENTS / "shell" / "kit" / "scene-storage.js"
STORAGE_AT = "scene-storage.js"
THREE = "vendor/three"
#: another site's address as a browser reads one: a backslash is a slash to it, and `http:name` needs none at all
ELSEWHERE = re.compile(r"(?:(?:https?|wss?|ftp|file):[/\\]*|[/\\]{2,})[^\s/\\]", re.I)
#: an address that is its own contents, or of something the page made itself
OWN = re.compile(r"(?:data|blob):", re.I)
DATA_SCRIPTS = {"application/json", "application/ld+json", "importmap"}
#: attributes that are the address of something loaded or sent to, on whatever element (an a's href is not), and those with several
ADDRESS = {"src", "href", "xlink:href", "poster", "background", "formaction"}
ADDRESSES = {"srcset", "imagesrcset", "ping", "attributionsrc"}
#: what a link may be: what only says something, and what loads a file
LINKS_SAY = {"canonical", "alternate", "author", "license", "describedby"}
LINKS = LINKS_SAY | {"stylesheet", "icon", "shortcut", "apple-touch-icon", "manifest", "preload", "modulepreload", "prefetch", "prerender"}
#: the headers of the shell's pages (README clients/shell) and the text client's (README clients/web)
SHELL_REQUIRED = (("default-src", "'none'"), ("script-src", "'self'"), ("style-src", "'self'"), ("font-src", "'self'"),
                  ("img-src", "'self'"), ("connect-src", "'self'"), ("worker-src", "'none'"), ("form-action", "'none'"),
                  ("base-uri", "'none'"), ("frame-ancestors", "'none'"))
CLIENT_REQUIRED = (("default-src", "'none'"), ("script-src", "'self'"), ("style-src", "'self'"), ("img-src", "'self'"),
                   ("connect-src", "'self'"), ("base-uri", "'none'"), ("frame-ancestors", "'none'"))
C0_SPACE = "".join(chr(n) for n in range(0x21))
#: what a scene's own code may not do, as it is usually written. The policy has the last word; this says it in time.
CODE = [
    (re.compile(r"\bnew\s+(?:[\w$]+\s*\.\s*)*(?:Shared)?Worker\s*\("), "a worker (the policy has worker-src 'none')"),
    (re.compile(r"\bserviceWorker\s*(?:\?\.|\.)\s*register\b"), "a service worker"),
    (re.compile(r"\bnew\s+(?:[\w$]+\s*\.\s*)*(?:EventSource|WebSocket)\s*\("), "a connection to a server"),
    (re.compile(r"RTCPeerConnection\b"), "a WebRTC connection (no other part of the policy stops one where webrtc 'block' is not known)"),
]
#: files a scene may bring. Not .svg, .htm, .xhtml, .xml, .pdf: those open as pages of their own, without our policy
KINDS = {".html", ".js", ".mjs", ".css", ".json", ".glb", ".gltf", ".bin", ".kit", ".motion", ".hdr", ".exr", ".ktx2", ".wasm", ".webp", ".png", ".jpg", ".jpeg", ".gif", ".avif",
         ".mp3", ".ogg", ".wav", ".m4a", ".woff2", ".woff", ".ttf", ".txt", ".glsl"}
#: what is there in the frame but not what it is elsewhere
DIFFERENT = [
    (re.compile(r"\bindexedDB\b"), "IndexedDB cannot be opened in the shell: the scene has to go on without"),
    (re.compile(r"\bcaches\s*(?:\?\.|\.)\s*(?:open|match|has|keys|delete)\b"), "Cache storage cannot be opened in the shell"),
    (re.compile(r"\bdocument\s*\.\s*cookie\b"), "document.cookie is an error in the shell"),
    (re.compile(r"\bnavigator\s*(?:\?\.|\.)\s*locks\b"), "locks hold for this page only in the shell"),
]
VERSION = re.compile(r"/(?!.*(?:\\|%2[fF]|%5[cC]))(?!(?:.*/)?(?:\.|%2[eE]){1,2}(?:/|$))(?:[\w.~-]+/)*?[0-9a-f]{16}/", re.A)
VERSION_END = re.compile(r"[0-9a-f]{16}/$")
#: a browser asks each time whether what it has is still so (any of them)
FRESH = {"no-cache", "no-store", "max-age=0"}
HOST = re.compile(r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
SAFE = re.compile(r"[\w.@+()\- ]+(?:/[\w.@+()\- ]+)*")
#: what `assets` makes for the shell's site: a font's name is its contents, so it can be kept for good
ASSET = re.compile(r"fonts\.css|fonts/[0-9a-f]{16}\.woff2|covers/[A-Za-z0-9][\w-]*(?:\.[\w-]+)*\.(?:jpg|webp|avif|png)|licenses/[\w-]+\.txt")
FONT_URL = re.compile(r"""url\(\s*["']?([^\s"'()](?:[^"'()]*[^\s"'()])?)["']?\s*\)""")
KEPT_SECONDS = 30 * 86400
#: of a scene: what runs, or says what runs. Looked at every time by `watch`, the rest once a day
RUNS = (".html", ".js", ".mjs", ".css", ".json", ".wasm")
DAY = 86400
#: scenes.json and the `spots` in it, as the server reads them (theseed_server.play_scenes)
LIST_BYTES = 1024 * 1024
SPOT, NPC, SPOTS, SPOT_CHARS = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}"), re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}"), 32, 60
#: the pages of the shell's site, and where what they ask for lies in the checkout; its list of scenes; and a license as the shell names it
PAGES = {"index.html": "clients/web", "clients/shell/index.html": "clients/shell", "clients/shell/signed-in.html": "clients/shell"}
SCENES_AT = "clients/shell/scenes.json"
LICENSE = re.compile(r"\blicenses/[\w-]+\.txt")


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


def lines_of(text: str):
    """Of a place in the text, its line. (Asked for each thing that is wrong, and that may be many.)"""
    ends = [m.start() for m in re.finditer("\n", text)]
    return lambda at: bisect_left(ends, at) + 1


def clean_url(value: str) -> str:
    """A URL as a browser reads it before its scheme: outer C0 controls and spaces gone, tabs and line breaks removed."""
    return re.sub(r"[\t\n\r]", "", value).strip(C0_SPACE)


def is_external(value: str) -> bool:
    return bool(ELSEWHERE.match(clean_url(value)))


# Pages, styles and programs are not read as forgivingly as a browser reads them: whoever tries finds one more thing it does otherwise.
# They are read in the one plain way ours are written, and what is not written that way is refused, harmless or not.

def text_of(body: bytes) -> str:
    """Every file that is looked into comes in by this: as a browser decodes it, its lines ended in one way."""
    return read_text(body).replace("\r\n", "\n")


def looked(reasons, text: str) -> list[tuple[int, str]]:
    """What `reasons` finds in a text, each with its line, up to where it cannot be read."""
    text, out = text.replace("\r\n", "\n"), []
    line = lines_of(text)
    try:
        if odd := re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
            raise Unread(odd.start(), f"the character U+{ord(odd[0]):04X}: take it out")
        out += ((line(at), why) for at, why in reasons(text))
    except Unread as failure:
        out.append((line(failure.at), str(failure)))
    return out


#: one piece of a style: a comment, a string, an address without quotes (or the beginning of one with), or a character that begins none of them
CSS_PIECE = re.compile(r"""/\*[\s\S]*?\*/|"((?:[^"\\\n\r\f]|\\[^\n\r\f])*)"|'((?:[^'\\\n\r\f]|\\[^\n\r\f])*)'|(?<![-\w#@\x80-\U0010ffff])url\([ \t\n]*(?![ \t\n])(?:(?=["'])|([^\s"'()\\]*)[ \t\n]*\))"""
                       r"""|(?:(?<=[-\w#@\x80-\U0010ffff])u|u(?!rl\()|/(?!\*)|<(?!!--)|[^"'\\/u<\x00-\x08\x0b-\x1f])""", re.I | re.A)
#: what begins with these loads its strings, or gives them to something that may (a variable)
CSS_LOADS = re.compile(r"(?:@import|initial-value)(?![-\w])|--", re.I)
CSS_IMAGE_SET = re.compile(r"(?<![-\w])(?:-webkit-)?image-set$", re.I)
CSS_ESCAPE = re.compile(r"\\(?:([0-9a-f]{1,6})[ \t]?|(.))", re.I)


def style_strings(text: str, *, direct: bool = False):
    """Every address and every string of a style: where, what it says (None: from here on it cannot be read), and whether something may
    be loaded by it: url(), @import, image-set(), src(), and what will be thought of. The string of `content: "/"` or [href="/"] loads nothing."""
    at, begun, open_ = 0, 0, []                  # `begun`: where the declaration or the rule begins that this is in
    images = set()
    previous = ""
    while at < len(text):
        piece = CSS_PIECE.match(text, at)
        if not piece:
            yield at, None, False
            return
        value, last = next((group for group in piece.groups() if group is not None), None), piece[0].rstrip()[-1:]
        if value is not None:
            loads = piece[3] is not None or open_[-1:] == ["("] or CSS_LOADS.match(text, begun)
            if direct:
                loads = piece[3] is not None or previous in ("url(", "@import") or len(open_) in images
            yield at, CSS_ESCAPE.sub(lambda m: chr(min(int(m[1], 16), 0x10FFFF)) if m[1] else m[2], value), bool(loads)
        elif begun == at and (not last or piece[0].startswith("/*")):
            begun = piece.end()                  # (nothing yet of what begins here)
        elif not piece[0].startswith("/*"):
            ends = open_[-1:] == [{")": "(", "]": "[", "}": "{"}.get(last)]       # (one that closes nothing is a part of what it is in)
            if ends:
                images.discard(len(open_))
                open_.pop()
            elif last and last in "([{":
                open_.append(last)
                if last == "(" and CSS_IMAGE_SET.search(text, max(0, at - 20), at):
                    images.add(len(open_))
            if last == "{" or (last == "}" and ends) or (last == ";" and open_[-1:] in ([], ["{"])):
                begun = piece.end()
        if last and not piece[0].startswith("/*"):
            previous = "@import" if text[max(0, piece.end() - 7):piece.end()].lower() == "@import" else piece[0].strip().lower()
        at = piece.end()


def style_reasons(text: str):
    if re.match(r'@charset(?! "utf-8";)', text, re.I):
        yield 0, '@charset: every file is "utf-8"'
    for at, value, _ in style_strings(text):
        if value is None:
            yield at, f"{text[at:at + 30]!r} in a style: end every comment, string (on its line) and url(…); write no <!--, and \\ in strings only"
        elif is_external(value):
            yield at, "a style loads from another site"


#: the elements a page is made of. Not here: what browsers read by rules of its own (template, xmp, iframe, noembed, plaintext, frameset, object, MathML, …)
HTML = set("""a abbr article aside audio b bdi bdo blockquote body br button canvas caption cite code col colgroup dd del details dfn dialog div dl dt em fieldset
    figcaption figure footer form h1 h2 h3 h4 h5 h6 head header hgroup hr html i img input ins kbd label legend li link main mark menu meta meter nav noscript ol output
    p picture pre progress q rp rt ruby s samp script search section select small source span strong style sub summary sup svg table tbody td textarea tfoot th thead
    time title tr track u ul var video wbr""".split())
VOID = {"br", "col", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SVG = set("""circle clippath defs desc ellipse feblend fecolormatrix fecomposite feflood fegaussianblur femerge femergenode feoffset filter g image line lineargradient marker
    mask path pattern polygon polyline radialgradient rect stop symbol text textpath title tspan use""".split())
#: what may be in these, where other tags would be text, or nothing, or the end of it: there every element is closed, in order
ISLANDS = {"svg": SVG, "select": {"option", "optgroup", "hr"}, "noscript": {"a", "b", "br", "code", "div", "em", "h1", "h2", "h3", "i", "li", "ol", "p", "span", "strong", "ul"}}
#: what holds text and no tags (in SVG a title could)
TEXT = {"script", "style", "title", "textarea", "desc"}
DOCTYPE = re.compile(r"\ufeff?\s*<!doctype html[ \t\n]*>", re.I | re.A)
ATTRIBUTE = r"""[ \t\n]+([a-z][\w:.-]*)(?:[ \t\n]*=[ \t\n]*(?:"([^"<]*)"|'([^'<]*)'|([^\s"'=<>`]+)))?"""
HTML_PIECE = re.compile(rf"""[^<]+|(?P<comment><!--(?!-?>)(?:(?!--!?>|<!--)[\s\S])*-->)|</(?P<end>[a-z][\w-]*)[ \t\n]*>|<(?P<name>[a-z][\w-]*)(?P<attributes>(?:{ATTRIBUTE})*)[ \t\n]*(?P<closed>/?)>""", re.I | re.A)


class Tag(NamedTuple):
    at: int
    end: int                                     # of the whole element where it holds only text
    name: str                                    # `/name` for the end of one
    attributes: list[tuple[str, str]]
    text: str = ""
    text_at: int = 0


def tags(page: str):
    """The tags of a page in their order."""
    if not (begin := DOCTYPE.match(page)):
        raise Unread(0, "a page has to begin with <!DOCTYPE html>")
    at, within = begin.end(), []                 # (what of ISLANDS is open, and what is open in it)
    while at < len(page):
        piece = HTML_PIECE.match(page, at)
        if not piece or (piece["comment"] and within[:1] == ["noscript"]):
            raise Unread(at, f"{page[at:at + 40]!r}: write < in a text or a value as &lt;, a space before each attribute, its value in quotes; a comment is <!-- … -->, without -- or another in it, and not in <noscript>")
        name, ended = (piece["name"] or "").lower(), (piece["end"] or "").lower()
        if name or ended:
            if (name or ended) not in (ISLANDS[within[0]] if within else HTML) and not (within and ended == within[-1]):
                raise Unread(at, f"<{'/' if ended else ''}{name or ended}>{f' in <{within[0]}>' if within else ''}: the policy does not allow it, or it is not an element our pages have (HTML, ISLANDS in this tool)")
            if piece["closed"] and name not in VOID and name != "svg" and (within[:1] != ["svg"] or name in TEXT):
                raise Unread(at, f"<{name}/>: write its end as a tag of its own, </{name}>")
        if ended:
            if within and within.pop() != ended:
                raise Unread(at, f"</{ended}>: another element is open, and has to be closed before")
            yield Tag(at, piece.end(), f"/{ended}", [])
        elif name:
            given = [(m[1].lower(), html.unescape(m[2] or m[3] or m[4] or "")) for m in re.finditer(ATTRIBUTE, piece["attributes"], re.I | re.A)]
            if odd := next((key for key, value in given if re.search(r"[\r\f]", value)), None):
                raise Unread(at, f"<{name} {odd}=…>: a &#13; or a &#12; in it: write a space")
            if name in TEXT:
                close = re.compile(rf"</{name}[ \t\n]*>", re.I | re.A).search(page, piece.end())
                text = page[piece.end():close.start()] if close else ""
                if not close or re.search(rf"<!--|</{name}" if name in ("script", "style") else "<", text, re.I | re.A):
                    raise Unread(at, f"<{name}>: end it with </{name}>, and write no <!-- in a script or a style (in JSON: \\u003c!--) and no < in a {name} (&lt;)")
                yield Tag(at, close.end(), name, given, text, piece.end())
                at = close.end()
                continue
            if name not in VOID and not piece["closed"] and (within or name in ISLANDS):
                within.append(name)
            yield Tag(at, piece.end(), name, given)
        at = piece.end()
    if within:
        raise Unread(len(page), f"<{within[-1]}> is not closed")


def rels_of(tag: Tag) -> set[str]:
    return {part for key, value in tag.attributes if key == "rel" for part in value.lower().split()} if tag.name == "link" else set()


#: one picture of a srcset, as a browser takes them apart: its address up to a space (a comma in it is a part of it, one at its end ends
#: it), and what is said of it up to a comma outside brackets
CANDIDATE = re.compile(r"([^ \t\n,][^ \t\n]*)(?:(?<=,)|(?:[^,(]|\([^)]*\)?)*)")


def loaded(tag: Tag, rels: set[str], key: str, value: str) -> list[str]:
    """What an attribute loads, or sends something to."""
    if key in ADDRESSES:
        return re.split(r"[ \t\n]+", value) if key in ("ping", "attributionsrc") else [m[1].rstrip(",") for m in CANDIDATE.finditer(value)]
    return [value] if key in ADDRESS and not (key == "href" and (tag.name == "a" or (rels and rels <= LINKS_SAY))) else []


def page_reasons(page: str):
    """What in a page the scenes' policy would stop, and what no policy stops."""
    for tag in tags(page):
        name, at, given = tag.name, tag.at, dict(reversed(tag.attributes))
        if len(given) < len(tag.attributes):
            yield at, f"<{name}> has an attribute twice"
        rels = rels_of(tag)
        for key, value in tag.attributes:
            if re.fullmatch(r"on[a-z]+", key):
                yield at, f"{key}=: use addEventListener in a script file"
            if clean_url(value)[:11].lower() == "javascript:":
                yield at, f'{key}="javascript:…"'
            if key == "srcdoc":
                yield at, "srcdoc=: an inline page"
            if key == "style" or (name in SVG | {"svg"} and re.search(r"url\(|\\", value, re.I)):
                yield from ((at, why) for _, why in style_reasons(value))
            for url in loaded(tag, rels, key, value):
                if is_external(url):
                    yield at, f"<{name}> loads from another site: {clean_url(url)[:80]}"
        if {"dns-prefetch", "preconnect"} & rels:
            yield at, '<link rel="dns-prefetch|preconnect">: it tells another site\'s server something, and no policy stops it'
        elif name == "link" and not (rels and rels <= LINKS):
            yield at, f"<link rel=\"{' '.join(sorted(rels))}\">: not one of {' '.join(sorted(LINKS))}"
        if given.get("charset", "utf-8").lower() != "utf-8":
            yield at, f'<{name} charset="{given["charset"]}">: every file is utf-8'
        if name == "meta":
            if (does := given.get("http-equiv", "").strip().lower()) == "refresh":
                yield at, "a meta refresh (<meta http-equiv=\"refresh\">): it can go where the policy does not stop it"
            elif "http-equiv" in given and does != "content-security-policy":
                yield at, f'<meta http-equiv="{does}">: only a Content-Security-Policy (for the characters: <meta charset="utf-8">)'
        if name == "form":
            yield at, f"<{name}>: the policy does not allow it"
        if name == "script" and tag.text.strip() and "src" not in given and given.get("type", "").strip().lower() not in DATA_SCRIPTS:
            yield at, "an inline script: put it in a file of its own"
        if name == "style":
            yield from ((tag.text_at + place, why) for place, why in style_reasons(tag.text))


def code_reasons(code: str):
    clean, strings = program(code)
    for pattern, why in CODE:
        yield from ((m.start(), why) for m in pattern.finditer(clean))
    for said in strings:
        asks = said.requested or said.how not in ("", "URL(")                      # (a URL may be made for a link)
        if is_external(said.value + "x" * (asks or not said.whole)):       # (more may be put behind it)
            if asks:
                yield said.at, f"a {'module' if said.how in MODULE else 'file'} of another site"
            elif not (said.plain and re.match("https?://", said.value)):
                yield said.at, f"{clean_url(said.value)[:80]!r}: an address of another site is written out, https://…"
        elif said.how in MODULE:
            if not said.alone:
                yield said.at, f"import({said.value[:80]!r} and more: write the whole name, or one `…${{a}}…`"
            elif said.whole and is_bare(said.value) and not THREE_NAME.fullmatch(said.value):
                yield said.at, f"the bare import '{said.value}': only three and three/addons/… are written as paths"


page_troubles, code_troubles = partial(looked, page_reasons), partial(looked, code_reasons)


def troubles(path: str, body: bytes) -> list[str]:
    """What in a file of a scene would not work in the shell."""
    reasons = {".html": page_reasons, ".js": code_reasons, ".mjs": code_reasons, ".css": style_reasons}.get(PurePosixPath(path).suffix)
    if path.startswith(THREE + "/"):                             # (not ours to judge; what it imports is read)
        reasons = (lambda code: program(code)[1][:0]) if reasons is code_reasons else None
    try:
        return [f"{path}:{line}: {why}" for line, why in sorted(set(looked(reasons, text_of(body))))] if reasons else []
    except Unread as failure:
        return [f"{path}:{body.count(10, 0, failure.at) + 1}: {failure}"]


RUNTIME = "\ud800"  # not in a UTF-8 path


def within(base: str, address: str) -> str | None:
    """Which file of the package an address in its file `base` is, as a browser and a server find it; None: none, it leads out of <version>/."""
    path = re.split(r"[?#]", clean_url(address), maxsplit=1)[0].replace("\\", "/")
    if path.startswith("/") or re.match(r"[a-z][a-z0-9+.-]*:", path, re.I):
        return None
    if not path:
        return base
    there = base.split("/")[:-1]
    for part in path.split("/"):                                 # (not normpath: to a browser a//../b is a/b)
        name = unquote(part)
        if re.search(r"[/\\%\x00-\x1f]", name):
            return None                                          # (some servers read it once more)
        if name == "..":
            if not there:
                return None
            if RUNTIME in there[-1]:     # any number of directories, even after ..
                there[-1] = RUNTIME
            else:
                there.pop()
        elif name != ".":
            there.append(name)
    return "/".join([*there, ""] if name in (".", "..") else there)       # (a directory, as with a / behind it)


class Asked(NamedTuple):
    """An address in a file of the package."""
    at: int
    what: str                                    # how it is asked for
    address: str
    bases: list[str]                             # the files it may be relative to: from none of them it may lead out
    known: set[str] | None = None                # what it has to be one of


#: a string that is a path from the root to a file we give out, whatever it is for
ROOTED = re.compile(r"/[^\s/?#][^\s?#]*(?:[?#]\S*)?")


#: before a string that is only looked for in another one
COMPARED = re.compile(r"(?:[=!]=|\bcase|\.\s*(?:endsWith|startsWith|includes|indexOf|lastIndexOf|split)\s*\()\s*\Z")


def maybe(at: int, value: str, deepest: str, whole: bool = True, near: list[str] | None = None):
    """A string that may be an address: what begins with ../ is one, and a file from the root. Nobody knows what it is relative to: it
    is refused when it leads out from the deepest directory there is; one that names something that runs, when it does from any of `near`."""
    said = clean_url(value).replace("\\", "/")
    ends = re.split("[?#]", said, maxsplit=1)[0].lower()
    if said.startswith("../") or (whole and ends.endswith(tuple(KINDS)) and ROOTED.fullmatch(said)):
        yield Asked(at, "has the path", value, near if near and whole and ends.endswith((".js", ".mjs", ".css")) else [deepest])


def style_asks(text: str, path: str):
    for at, value, loads in style_strings(text):
        if loads and value is not None and not OWN.match(clean_url(value)):
            yield Asked(at, "loads", value, [path])


def bad_constant(value):
    raise ValueError(f"not a JSON number: {value}")


def read_json(text):
    return json.loads(text, parse_constant=bad_constant)


def json_asks(text: str, path: str, deepest: str, files: set[str] | None = None):
    """The paths in JSON; with `files` it is of a model, where a `uri` is a file beside it."""
    try:
        read_json(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError) as failure:
        raise Unread(0, f"not JSON: {str(failure)[:80]}") from None
    key = None
    for m in re.finditer(r'"(?:[^"\\]|\\.)*"(\s*:)?', text):
        value = read_json(m[0].removesuffix(m[1] or ""))
        if files is not None and key == "uri" and not m[1]:
            if not OWN.match(clean_url(value)):
                yield Asked(m.start(), "loads", value, [path], known=files)
        else:
            yield from maybe(m.start(), value, deepest)
        key = value if m[1] else None


def model_json(body: bytes) -> str:
    """The JSON of a .glb. There may be only one: a loader takes the last, whoever reads it the first."""
    size, at, found = int.from_bytes(body[8:12], "little"), 12, []
    if body[:4] != b"glTF" or body[4:8] != b"\2\0\0\0" or size != len(body):
        raise Unread(0, "not a .glb of version 2, or longer or shorter than it says")
    while at < size:
        length = int.from_bytes(body[at:at + 4], "little")
        if at + 8 + length > size:
            raise Unread(0, "a .glb with a part that is longer than the file")
        if length % 4:
            raise Unread(0, "a .glb part is not a multiple of four bytes")
        if body[at + 4:at + 8] == b"JSON":
            found.append(body[at + 8:at + 8 + length])
        at += 8 + length
    if len(found) != 1:
        raise Unread(0, f"a .glb with {len(found)} parts of JSON")
    return text_of(found[0])


def page_asks(page: str, path: str, files: set[str], deepest: str):
    programs, styles = ({file for file in files if file.endswith(ends)} for ends in ((".js", ".mjs"), ".css"))
    for tag in tags(page):
        rels = rels_of(tag)
        here = programs if tag.name == "script" or "modulepreload" in rels else styles if "stylesheet" in rels else None
        for key, value in tag.attributes:
            for url in loaded(tag, rels, key, value):
                if here is not None or not OWN.match(clean_url(url)):
                    yield Asked(tag.at, f"<{tag.name}> loads", url, [path], known=here)
            if key == "style" or (tag.name in SVG | {"svg"} and re.search(r"url\(", value, re.I)):
                yield from (asked._replace(at=tag.at) for asked in style_asks(value, path))
        if tag.name == "style":
            yield from (asked._replace(at=tag.text_at + asked.at) for asked in style_asks(tag.text, path))
        elif tag.name == "script" and tag.text.strip() and not is_script(tag, "importmap"):
            yield from (asked._replace(at=tag.text_at + asked.at) for asked in json_asks(tag.text, path, deepest))


def code_asks(code: str, path: str, files: set[str], deepest: str):
    clean, strings = program(code)
    pages = sorted(file for file in files if file.endswith(".html"))
    modules = files.difference(pages)
    for said in strings:
        if said.how in MODULE:
            if not (said.whole and is_bare(said.value)) or is_external(said.value):      # (of three, it becomes a path and is looked at then; any other is refused)
                yield Asked(said.at, "imports", said.value, [path], known=modules if said.whole else None)
        elif path.startswith(THREE + "/") or OWN.match(clean_url(said.value)) or is_external(said.value):
            continue                                             # (not ours to judge; not a path)
        elif said.how == "resolve(":
            yield Asked(said.at, "resolves", said.value, [path])
        elif said.how == "URL(":
            if said.requested and not said.here:
                yield Asked(said.at, "asks for", said.value, [path, *pages])
            elif said.here or re.match(r"[/\\]", clean_url(said.value)):
                yield Asked(said.at, "makes a URL of", said.value, [path])
            else:
                yield from maybe(said.at, said.value, deepest, said.whole, [path, *pages])
        elif said.how:
            yield Asked(said.at, "asks for", said.value, pages or [path])
        elif said.first and not COMPARED.search(clean, max(0, said.at - 40), said.at):
            yield from maybe(said.at, said.value, deepest, said.whole, [path, *pages])


def asks(path: str, body: bytes, files: set[str], without: set[str]):
    """Every address in a file of the package that can be told to be one."""
    kind, deepest = PurePosixPath(path).suffix, max(files, key=lambda file: (file.count("/"), file))
    if kind == ".glb":
        yield from json_asks(model_json(body), path, deepest, files | without)
    elif kind in (".gltf", ".json"):
        yield from json_asks(text_of(body), path, deepest, files | without if kind == ".gltf" else None)
    elif kind == ".html":
        yield from page_asks(text_of(body), path, files, deepest)
    elif kind == ".css":
        yield from style_asks(text_of(body), path)
    elif kind in (".js", ".mjs"):
        yield from code_asks(text_of(body), path, files, deepest)


def strangers(path: str, body: bytes, files: set[str], without: set[str]) -> list[str]:
    """What a file asks for that is not of the package: what leads out of <version>/, and what has to be there and nobody listed."""
    line = (lambda at: 1) if path.endswith(".glb") else lines_of(body.decode("utf-8", "replace").removeprefix("\ufeff").replace("\r\n", "\n"))
    wrong = []
    try:
        for asked in asks(path, body, files, without):
            there = [within(base, asked.address) for base in asked.bases]
            if None in there:
                wrong.append(f"{path}:{line(asked.at)}: {asked.what} {asked.address[:80]!r}, which leads out of the scene's own directory, to files of the site nobody looked at: "
                             + ("write new URL('…', import.meta.url), or fewer ../" if asked.what == "asks for"
                                else "it is right from this file, and not from every page: write new URL('…', import.meta.url)" if there[0] is not None      # (`near`: the file itself is the first)
                                else "write it relative to this file, with fewer ../"))
            elif asked.known is not None and there[0] not in asked.known:
                wrong.append(f"{path}:{line(asked.at)}: {asked.what} {clean_url(asked.address)[:80]}, which is not in the list (or is left out, and this does not wait for it)")
    except Unread as failure:
        wrong.append(f"{path}:{line(failure.at)}: {failure}")
    return wrong


def differences(path: str, body: bytes) -> list[str]:
    """What in a scene's own code works differently in the shell, to be looked at."""
    if path.startswith(THREE + "/") or not path.endswith((".js", ".mjs")):
        return []
    code = program(text_of(body))[0]
    line = lines_of(code)
    return [f"{path}:{line(m.start())}: {why}" for pattern, why in DIFFERENT for m in pattern.finditer(code)]


SITE = re.compile(r"https://[a-z0-9.-]+(?::\d+)?/(?:[\w.~-]+/)*")


def site_of(address: str | None) -> str | None:
    """Where the versions of a scene are given out, as the policy names it. (No sign in it that would end a directive.)"""
    if address is None:
        return None
    address = address.rstrip("/") + "/"
    if not SITE.fullmatch(address) or VERSION_END.search(address):
        raise Refused(f"--site is the address the versions will be below, https://…/ without the version: {address}")
    return address


def page_ready(text: str, path: str, site: str | None = None) -> str:
    """A scene's page as a static host can give it out: its policy inside, before anything it applies to."""
    policy = scene_csp(site)
    gone = []
    for tag in tags(text):
        begin, end = tag.at, tag.end
        if tag.name == "meta" and dict(tag.attributes).get("name", "").lower() == "robots":       # (its line with it)
            while text[begin - 1] in " \t" and begin > (gone[-1][1] if gone else 0):
                begin -= 1
            end += text[end:end + 1] == "\n"
        elif not is_script(tag, "importmap"):
            continue
        gone.append((begin, end, ""))
    text = replaced(text, gone)
    head = f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n<meta name="robots" content="noindex">\n'
    storage = posixpath.relpath(STORAGE_AT, posixpath.dirname(path) or ".")
    try:
        text = with_storage(text, storage, head)
    except ValueError as failure:
        raise Refused(f"{path}: {failure}") from None
    first = [(tag.name, dict(tag.attributes)) for tag, _ in zip(tags(text), range(3))]
    if first != [("meta", {"http-equiv": "Content-Security-Policy", "content": policy}), ("meta", {"name": "robots", "content": "noindex"}), ("script", {"src": storage})]:
        raise Refused(f"{path}: the scenes' policy would not be the first thing of this page")
    return text


def is_script(tag: Tag, kind: str) -> bool:
    return tag.name == "script" and dict(tag.attributes).get("type", "").strip().lower() == kind


def preloaded(page: str, files: dict[str, bytes]) -> bytes:
    """A page that names every module it will ask for: without that a browser learns of them level by level, a round trip each."""
    text, here = text_of(files[page]), posixpath.dirname(page)
    parts = list(tags(text))
    found: dict[str, None] = {}                                  # as they are asked for, with their ?query, relative to the page
    ahead = [(page, src) for tag in parts if is_script(tag, "module") and (src := dict(tag.attributes).get("src"))]
    while ahead:
        base, name = ahead.pop(0)
        if (path := within(base, name)) not in files:
            continue
        address = posixpath.relpath(path, here or ".") + name[len(re.split("[?#]", name, maxsplit=1)[0]):]
        if address in found:
            continue
        found[address] = None
        ahead += path.endswith((".js", ".mjs")) and [(path, said.value) for said in program(text_of(files[path]))[1] if said.how in ("from", "import")] or []
    links = "".join(f'<link rel="modulepreload" href="{html.escape(a if a.startswith(".") else "./" + a)}">\n' for a in found)
    end = next((tag.at for tag in parts if tag.name == "/head"), None)
    return (text[:end] + links + text[end:] if end and links else text).encode("utf-8")


def prepared(path: str, body: bytes, site: str | None = None) -> bytes:
    if path.endswith((".js", ".mjs")):
        here = posixpath.dirname(path)
        three = posixpath.relpath(THREE, here)
        return rewrite_imports(text_of(body), three if three.startswith(".") else f"./{three}").encode("utf-8")
    if path.endswith(".html"):
        return page_ready(text_of(body), path, site).encode("utf-8")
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


def unwritten(path: str, body: bytes) -> list[str]:
    """What a program still asks for by a name, when no import map is there to say where that is."""
    if not path.endswith((".js", ".mjs")):
        return []
    text = text_of(body)
    line = lines_of(text)
    return [f"{path}:{line(said.at)}: the bare import {said.value!r}: only three and three/addons/… are written as paths"
            for said in program(text)[1] if said.whole and said.how in MODULE and is_bare(said.value)]


def waits(path: str, body: bytes, without: set[str]) -> bytes:
    """A program whose import() of what is left out on purpose fails, as it would of a missing file, without asking for it."""
    if not path.endswith((".js", ".mjs")):
        return body
    text = text_of(body)
    return replaced(text, [(said.begin, said.close, "Promise.reject(new Error('left out of this package'))") for said in program(text)[1]
                           if said.how == "import(" and said.close and within(path, said.value) in without]).encode("utf-8")


def scene_files(docs: Path, three: Path, listed: list[str], without: list[str] = (), site: str | None = None) -> dict[str, bytes]:
    out = {STORAGE_AT: STORAGE.read_bytes()}
    files, left, wrong = {STORAGE_AT, *listed}, set(without), []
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
                if not (found := troubles(path, body)):
                    body = waits(path, body, left)
                    found = strangers(path, body, files, left) or short_of({path: body}, files, warn_candidates=True)
                    out[path] = b"" if found else prepared(path, body, site)
                wrong += found
                break
        else:
            raise Refused(f"neither docs/ nor {THREE}/: {path}")
    if wrong:
        raise Refused("this would not work in the shell:\n  " + "\n  ".join(wrong))
    out = {path: preloaded(path, out) if path.endswith(".html") else body for path, body in out.items()}
    # What was looked at is what goes out, and nothing touches it after this (above it was looked at as it is written, for its lines)
    if wrong := [why for path, body in out.items() for why in troubles(path, body) or unwritten(path, body) + strangers(path, body, files, left)]:
        raise Refused("this would not work in the shell, as it would be written out:\n  " + "\n  ".join(wrong))
    return out


OF_ITSELF = re.compile(r"[a-z][a-z0-9+.-]*:|//|#", re.I)


class DynamicImport(NamedTuple):
    parts: list[str]

    def matches(self, file):
        first, *middle, last = self.parts
        if not file.startswith(first) or not file.endswith(last):
            return False
        at = len(first)
        for part in middle:
            found = file.find(part, at)
            if found < 0:
                return False
            at = found + len(part)
        return at <= len(file) - len(last)


def template_import(path, text, strings, i):
    """Resolve a completed URL once. At runtime only its fixed directory and filename constraints are known."""
    head = strings[i]
    parts, depth = [head.value], 0
    for j in range(i + 1, len(strings)):
        part = strings[j]
        if part.whole:
            continue
        if text[part.at] == "`":
            depth += 1
        elif not depth:
            parts.append(part.value)
        if text[part.end - 1] == "`":
            if not depth:
                break
            depth -= 1
    original = text[head.at + 1:part.end - 1]
    target = within(path, RUNTIME.join(parts))
    if target is None or RUNTIME not in target:
        return original, target, target is None and len(parts) > 1
    # When the relative path itself is chosen at runtime it may start with ../.
    here = within(path, "./")
    if target.startswith(here + RUNTIME):
        target = target[len(here):]
    return original, DynamicImport(target.split(RUNTIME)), True


def _requests(path: str, text: str):
    """Files named by a page, a style or an import, including a pattern for a language chosen at run time."""
    line = lines_of(text)
    def sheet(css, start, attribute=False):
        for at, value, loads in style_strings(css, direct=True):
            if loads and value and not OF_ITSELF.match(clean_url(value)):
                yield line(start if attribute else start + at), value, within(path, value), False

    if path.endswith((".js", ".mjs")):
        clean, strings = program(text)
        for i, said in enumerate(strings):
            if said.how not in MODULE:
                continue
            name = said.value
            if said.whole:
                if name.startswith("."):
                    yield line(said.at), name, within(path, name), False
                elif not path.startswith(THREE + "/") and THREE_NAME.fullmatch(name):
                    target = f"{THREE}/examples/jsm/{name[len('three/addons/'):]}" if "/" in name else f"{THREE}/build/three.module.js"
                    yield line(said.at), name, re.split("[?#]", target, maxsplit=1)[0], False
            elif not name or name.startswith("."):
                yield line(said.at), *template_import(path, clean, strings, i)
    elif path.endswith(".css"):
        yield from sheet(text, 0)
    elif path.endswith(".html"):
        if not DOCTYPE.match(text):      # sites of the shell before v/
            text = "<!DOCTYPE html>" + text
            line = lines_of(text)
        for tag in tags(text):
            rels = rels_of(tag)
            for key, value in tag.attributes:
                for url in loaded(tag, rels, key, value):
                    if url and not OF_ITSELF.match(clean_url(url)):
                        yield line(tag.at), url, within(path, url), key in {"srcset", "imagesrcset"}
                if key == "style" or (tag.name in SVG | {"svg"} and re.search(r"url\(", value, re.I)):
                    yield from sheet(value, tag.at, attribute=True)
            if tag.name == "style":
                yield from sheet(tag.text, tag.text_at)

def asked_for(path: str, text: str):
    for line, name, file, _ in _requests(path, text):
        yield line, name, file

@lru_cache(maxsize=1024)
def _dependencies(path: str, body: bytes):
    return tuple(_requests(path, text_of(body)))


def dependencies(path: str, body: bytes):
    return tuple(row[:3] for row in _dependencies(path, body))

def short_of(bodies: dict[str, bytes], files: set[str], *, warn_candidates=False) -> list[str]:
    """What the files of a site ask for that is not among them."""
    out = []
    for path in sorted(bodies):
        if path.endswith((".js", ".mjs", ".css", ".html")):
            for line, name, file, candidate in _dependencies(path, bodies[path]):
                if not (any(file.matches(f) for f in files) if isinstance(file, DynamicImport) else file in files):
                    message = f"{path}:{line}: {'imports' if path.endswith(('.js', '.mjs')) else 'loads'} {name}, which is not in the list"
                    if candidate and warn_candidates:
                        print(f"warning: {message}", file=sys.stderr)
                    else:
                        out.append(message)
    return out


def short_site(files: dict[str, bytes], listed: set[str]) -> list[str]:
    """What the shell's site needs that is not listed: what its files load, its pages and its list, and what only a word in
    a program or in that list says: the text of the licenses beside the fonts, and the pictures of the scenes."""
    out = short_of(files, listed, warn_candidates=True) + [f"{path}, which every site of the shell has" for path in ("index.html", "clients/shell/index.html", SCENES_AT) if path not in listed]
    # (sites of before had no page for a sign-in to end on, and no program for one)
    if (ends := "clients/shell/signed-in.html") not in listed and any(path.endswith("clients/shell/src/signed-in.js") for path in listed):
        out.append(f"{ends}, whose program is there")
    if any(path.startswith("clients/shell/fonts/") for path in listed):
        texts = {path for path in listed if path.startswith("clients/shell/licenses/")}
        named = [(f"{path}:{lines_of(text)(m.start())}", f"clients/shell/{m.group()}") for path in sorted(files) if path.endswith("clients/shell/src/shell.js")
                 for text in [files[path].decode("utf-8", "replace")] for m in LICENSE.finditer(text)]
        out += [] if texts else ["the text of the license of the fonts"]
        if any(file in texts for _, file in named):              # (another site's fonts come with another text)
            out += [f"{at}: names {file}, which is not in the list" for at, file in named if file not in texts]
    try:
        scenes = scene_list(files[SCENES_AT])
    except (KeyError, Refused):                                  # (not there: said above; not to be read: `shell` does not pack it)
        scenes = {}
    build = BUILD_OF.search(files.get("clients/shell/index.html", b"").decode("utf-8", "replace"))
    for name, scene in scenes.items():
        out.extend(duplicate_npcs(name, scene))
        if build and (look := scene.get("appearance")):
            sheet = f"v/{build[1]}/clients/shell/looks/{look}/look.css"
            if sheet not in listed:
                out.append(f"{SCENES_AT}: {name} needs {sheet}, which is not in the list")
    out += [f"{SCENES_AT}: {name} has the cover {cover}, which is not in the list"
            for name, scene in scenes.items() for cover in scene.get("cover", []) if f"clients/shell/{cover}" not in listed]
    return out


def kinship(a: str, b: str) -> str | None:
    """Whether two host names may be one site to a browser: as `kinship` of scenes.js. Only the last two parts are
    compared: a multi-part public suffix (co.uk, github.io, ts.net) is not in a list here, so play.example.co.uk and
    scenes.example.co.uk look alike though they are one site, and a.co.uk and b.co.uk are two. "separateSite" is the
    operator's word that the names are different sites."""
    x, y = (h.lower().removesuffix(".") for h in (a, b))
    for host in (x, y):
        if not host.isascii() or "%" in host:
            raise Refused("write the ASCII host name as the browser gives it")
        if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", host.split(".")[-1]):
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                raise Refused("write an IPv4 address in dotted decimal") from None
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
            font = (base / m.group(1)).resolve()
            if not font.is_relative_to(base.resolve()) or not font.is_file():
                raise Refused(f"{file}: a font must be a file under {base}")
            body = font.read_bytes()
            path = f"fonts/{hashlib.sha256(body).hexdigest()[:16]}.woff2"
            out[path] = body
            return f"url({path})"
        text = FONT_URL.sub(moved, re.sub(r"/\*[\s\S]*?(?:\*/|\Z)", "", text_of(file.read_bytes())))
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


JS_TRIM = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
JS_SPACE = re.compile(f"[{JS_TRIM}]+")


def duplicate_npcs(name: str, scene: dict):
    """All areas share the scene's cast. Compare names as scenes.js does, shortening before folding spaces."""
    areas = scene.get("areas", {"": scene})
    codes, names = set(), set()
    for area in areas.values() if isinstance(areas, dict) else ():
        npcs = area.get("npcs") if isinstance(area, dict) else None
        if not isinstance(npcs, dict):
            continue
        for code, npc in npcs.items():
            raw = npc.get("name") if isinstance(npc, dict) else None
            text = unicodedata.normalize("NFC", raw) if isinstance(raw, str) else ""
            short = text.strip(JS_TRIM)[:40]
            who = JS_SPACE.sub(" ", short).strip(" ")
            if code in codes or who and who in names:
                yield f"{name}: duplicate npcs.{code} code or name"
            codes.add(code)
            names.add(who)


def checked_spots(name: str, scene: dict) -> None:
    """Where its characters may stand: by the rules the server reads the same list by (theseed_server.play_scenes), which does not
    start with one it cannot use. tests/test_play_round7.py of the server holds the two against each other."""
    areas = scene.get("areas")
    if areas is None:
        checked_part((name,), scene)
        return
    if not isinstance(areas, dict) or not all(isinstance(area, dict) for area in areas.values()):
        raise Refused(f"{name}: areas and each of them are objects")
    for code, area in areas.items():
        checked_part((name, code), area)
    # Whoever stands there or nobody: the shell takes no scene with two of them (scenes.js), though the server would start with it
    zones = [area["zone"].strip() for area in areas.values() if isinstance(area.get("zone"), str)]
    if len(set(zones)) < len(zones):
        raise Refused(f"{name}: two of its areas are the same zone")


def checked_part(codes: tuple[str, ...], scene: dict) -> None:
    """One zone of a scene."""
    name = ".areas.".join(codes)
    npcs = scene.get("npcs", {})
    if not isinstance(npcs, dict):
        raise Refused(f"{name}: npcs is not an object")
    for code, npc in npcs.items():
        if not isinstance(npc, dict) or not isinstance(npc.get("spots", {}), dict):
            raise Refused(f"{name}: {code} and its spots are objects")
    standing = {code: npc for code, npc in npcs.items() if npc.get("spots")}
    if standing and not (all(NPC.fullmatch(code) for code in codes) and one_line(scene.get("zone"), None)):
        raise Refused(f"{name}: a scene whose characters have spots needs a code and a zone")
    for code, npc in standing.items():
        if not NPC.fullmatch(code) or not one_line(npc.get("name"), 40):
            raise Refused(f"{name}: {code} needs a code and a name")
        if len(npc["spots"]) > SPOTS:
            raise Refused(f"{name}: {code} has more than {SPOTS} spots")
        for spot, words in npc["spots"].items():
            if not SPOT.fullmatch(spot) or not one_line(words, SPOT_CHARS):
                raise Refused(f"{name}: the spot {spot} of {code} has to be a short code (a-z, 0-9, - and _) and one line of 1 to {SPOT_CHARS} characters")


def one_line(value, most: int | None) -> bool:
    text = unicodedata.normalize("NFC", value).strip() if isinstance(value, str) else ""
    return bool(text) and (most is None or len(text) <= most) and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") for c in text)


def scene_list(body: bytes) -> dict:
    """The scenes of a scenes.json, which the server reads too (play.scenes_file): what it does not start with is not packed."""
    if len(body) > LIST_BYTES:
        raise Refused(f"scenes.json is larger than {LIST_BYTES} bytes")
    if body.startswith(b"\xef\xbb\xbf"):
        raise Refused("scenes.json begins with a byte order mark, and the server does not read it so: save it as UTF-8 without BOM")
    try:
        scenes = read_json(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        scenes = None
    scenes = scenes.get("scenes") if isinstance(scenes, dict) else None
    if not isinstance(scenes, dict):
        raise Refused("scenes.json is not a list of scenes in JSON (UTF-8)")
    return scenes


def shell_files(scenes: Path, site: str, extra: Path | None = None, looks: dict[str, Path] | None = None) -> tuple[dict[str, bytes], list[str]]:
    """The files of the shell's site, and what its frame may show: the version of each scene, on its site."""
    own = urlsplit(site)
    if own.scheme != "https" or not own.hostname or own.path not in ("", "/"):
        raise Refused("--site is the address the shell is at, https://…")
    body = scenes.read_bytes()
    origins = set()
    for name, scene in scene_list(body).items():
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
        checked_spots(name, scene)
        origins.add(f"https://{url.netloc}{version.group()}")   # only that: not what else is on the scenes' site
    web, bridge, shell = (CLIENTS / d for d in ("web", "bridge3d", "shell"))
    out = {"index.html": web / "index.html", "clients/web/styles.css": web / "styles.css",
           **{f"clients/shell/{name}": shell / name for name in ("index.html", "signed-in.html", "shell.css", "window.css", "fonts.css")}}
    for name, root in (("web", web), ("bridge3d", bridge), ("shell", shell)):
        out.update({f"clients/{name}/src/{file.name}": file for file in sorted((root / "src").glob("*.js"))})
    files = {**{path: file.read_bytes() for path, file in out.items()}, SCENES_AT: body}
    if extra:
        more = checked_assets({PurePosixPath(f.relative_to(extra)).as_posix(): f.read_bytes() for f in extra.rglob("*") if f.is_file()})
        files.update({f"clients/shell/{path}": content for path, content in more.items()})
        # The first piece has the letters of the page itself: asked for with the page, not only when the first word is drawn
        if first := FONT_URL.search(more.get("fonts.css", b"").decode("utf-8")):
            page = files["clients/shell/index.html"].decode("utf-8")
            files["clients/shell/index.html"] = page.replace("</head>", f'  <link rel="preload" href="{first.group(1)}" as="font" type="font/woff2" crossorigin>\n</head>', 1).encode("utf-8")
    for name, scene in scene_list(body).items():
        for cover in scene.get("cover", []):
            if f"clients/shell/{cover}" not in files:
                raise Refused(f"{name}: there is no {cover} (--assets)")
        if (look := scene.get("appearance")) is not None and look not in (looks or {}):
            raise Refused(f"{name}: there is no look {look} (--look)")
    for name, sheet in (looks or {}).items():
        files.update(look_files(name, sheet))
    files = versioned(stamped(files))
    if wrong := short_site(files, set(files)):
        raise Refused("\n".join(wrong))
    return files, sorted(origins)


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


ASKS = re.compile(r"""(<(?:link|script)\b[^>]*?\b(?:href|src)=")([^":]+\.(?:css|js))(")""")
BUILD_OF = re.compile(r'data-build="([0-9a-f]{16})"')


def versioned(files: dict[str, bytes]) -> dict[str, bytes]:
    """The programs and styles below v/<build>/, side by side as they were, and the pages asking for them there."""
    build = BUILD_OF.search(files["clients/shell/index.html"].decode("utf-8")).group(1)
    out = {(f"v/{build}/{path}" if path.endswith((".js", ".css")) or path.startswith("clients/shell/looks/") else path): body for path, body in files.items()}
    sheet = f"v/{build}/clients/shell/fonts.css"                 # (a font has an address of its own, whatever build asks for it)
    out[sheet] = FONT_URL.sub(lambda m: f"url({posixpath.relpath(f'clients/shell/{m.group(1)}', posixpath.dirname(sheet))})", out[sheet].decode("utf-8")).encode("utf-8")
    for page, beside in PAGES.items():
        def there(m, beside=beside, page=page):
            path = f"v/{build}/{beside}/{m.group(2)}"
            if path not in out:
                raise Refused(f"{page} asks for {m.group(2)}, which is not there")
            return f"{m.group(1)}{posixpath.relpath(path, posixpath.dirname(page) or '.')}{m.group(3)}"
        out[page] = ASKS.sub(there, out[page].decode("utf-8")).encode("utf-8")
    return out


def packed(manifest: Path) -> tuple[dict, dict[str, bytes]]:
    """A site as `shell` or `both` made it: its manifest, and its files beside it, each as it was."""
    said, root = read_json(manifest.read_text(encoding="utf-8")), manifest.with_name(manifest.name.removesuffix(".manifest.json"))
    if said.get("kind") != "shell" or root == manifest:
        raise Refused(f"{manifest} is not the manifest that `shell` wrote, with its files beside it")
    if wrong := check(manifest, str(root)):
        raise Refused(f"{root} is not as it was made: {wrong[0]}")
    return said, {path: (root / path).read_bytes() for path in said["files"]}


def closed_list(listed: dict) -> bytes:
    body = (json.dumps(listed, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(body) > LIST_BYTES:
        raise Refused(f"scenes.json is larger than {LIST_BYTES} bytes")
    return body


def open_in_both(mine: bytes, theirs: bytes) -> tuple[bytes, list[str]]:
    """The list of scenes `mine` for what goes up between two builds, whose other list is `theirs`: a scene that is closed there, not there,
    or there as another version, is closed (what was shut or not read for a reason is not opened again by the pages of before). The list,
    and which it closed."""
    listed, there = read_json(mine), read_json(theirs).get("scenes", {})
    shut = [name for name, one in listed.get("scenes", {}).items() if one.get("closed") is not True and (
        name not in there or there[name].get("closed") is True or there[name].get("reviewed") != one.get("reviewed"))]
    for name in shut:
        listed["scenes"][name]["closed"] = True
    return closed_list(listed) if shut else mine, shut


def asked_by_pages(said: dict, files: dict[str, bytes]) -> dict[str, bytes]:
    """What the pages of a site ask for of their own build: its programs and styles, the fonts it names, and with fonts the text of
    their license. Nothing that was brought along from another build."""
    build = BUILD_OF.search(files["clients/shell/index.html"].decode("utf-8"))
    own = {path: body for path, body in files.items() if path not in said.get("brought", [])}
    at = f"v/{build.group(1)}/" if build and f"v/{build.group(1)}/clients/shell/fonts.css" in own else ""         # ('': made before there was v/)
    out = {path: body for path, body in own.items() if path.startswith(at) and (path.endswith((".js", ".css")) or path.startswith(f"{at}clients/shell/looks/"))}
    sheet = f"{at}clients/shell/fonts.css"
    fonts = {posixpath.normpath(posixpath.join(posixpath.dirname(sheet), name)) for name in FONT_URL.findall(out.get(sheet, b"").decode("utf-8"))}
    if fonts:
        out.update({path: own[path] for path in own if path in fonts or path.startswith("clients/shell/licenses/")})
    return out


def with_beside(files: dict[str, bytes], more: dict[str, bytes]) -> tuple[dict[str, bytes], list[str]]:
    """`files`, and `more` of another build beside them: all of it, and the names of what was brought along."""
    out, brought = dict(files), []
    for path, body in more.items():
        if out.get(path, body) != body:
            if not path.startswith("clients/shell/licenses/"):
                raise Refused(f"{path}: another one in each of the two")
            path = f"{path.removesuffix('.txt')}-{hashlib.sha256(body).hexdigest()[:8]}.txt"       # (each font with the text it came with)
        if path not in out:
            out[path] = body
            brought.append(path)
    return out, sorted(brought)


LOOK_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
LOOK_FILES = 64
#: what the pictures of a look are made of: shapes. Opened by itself such a file is a page of the shell's site.
SHAPES = {"svg", "g", "path", "circle", "ellipse", "line", "polyline", "polygon", "rect", "defs", "lineargradient", "radialgradient", "stop", "clippath", "mask", "title", "desc"}
SHAPED = re.compile(r"xmlns|viewbox|d|[xyr][12]?|[cfr][xy]|r|width|height|points|transform|id|offset|opacity|fill|stroke|(?:fill|stroke|stop|clip)-[a-z-]+|clip-path|mask|preserveaspectratio|gradient(?:units|transform)|role|aria-(?:hidden|label)")


class Shapes(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.wrong: str | None = None

    def reasons(self, text):
        if "<!" in text or re.search(r"[\\\x80-\x9f]", text):
            yield 0, "a comment, section, backslash or control character"
            return
        try:
            root = ET.fromstring(text)
        except ET.ParseError as error:
            yield 0, f"invalid XML: {error}"
            return
        # HTMLParser remaps some numeric control references to printable characters.
        if any(re.search(r"[\x7f-\x9f]", value or "") for element in root.iter()
               for value in (*element.attrib.values(), element.text, element.tail)):
            yield 0, "a control character in an attribute or text"
            return
        self.feed(text)
        self.close()
        if self.wrong:
            yield 0, self.wrong

    def handle_starttag(self, tag, attrs):
        if tag not in SHAPES:
            self.wrong = self.wrong or f"<{tag}>"
        for name, value in attrs:
            if name == "xmlns":
                fine = value == "http://www.w3.org/2000/svg"
            else:
                fine = SHAPED.fullmatch(name) and not re.search(r"url\((?!\s*#)|[:\\\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", value or "", re.I)
            self.wrong = self.wrong or (None if fine else f"<{tag}> {name}")

    def handle_decl(self, decl):
        self.wrong = self.wrong or f"<!{decl[:20]}>"

    def handle_pi(self, data):
        self.wrong = self.wrong or f"<?{data[:20]}>"

    unknown_decl = handle_decl


def keyframe_selector(part: str) -> bool:
    part = part.strip(" \t\n\r\f")
    if part.lower() in ("from", "to"):
        return True
    if not re.fullmatch(r"[+-]?(?:[0-9]*\.)?[0-9]+(?:[eE][+-]?[0-9]+)?%", part):
        return False
    try:
        return 0 <= Decimal(part[:-1]) <= 100
    except InvalidOperation:  # exponent outside Decimal's bounds
        return False

def rules_of(css: str, *, nested=False, frames=False) -> list[tuple[str, str]]:
    """A sheet (without comments) as its rules: what stands before each bracket, and what is in it. Rules in @media and @supports are among them."""
    out, at, n = [], 0, len(css)
    tokens = look_tokens(css)
    while at < n:
        end, mark = next(((i, token) for i, token in tokens if token in ("{", "}", ";")), (n, ""))
        head = css[at:end].strip(" \t\n\r\f" if frames else None)
        if mark != "{":
            if mark == "}":
                raise Refused("a bracket too many")
            if head and frames:
                raise Refused("a keyframe needs a block")
            if head and not nested:
                out.append((head, ""))
            at = end + 1
            continue
        if re.match(r"@import\b", head, re.I):
            raise Refused("@import ends with a semicolon, not a block")
        if frames and not all(keyframe_selector(part) for part in head.split(",")):
            raise Refused("a keyframe begins with from, to or a percentage")
        depth = 1
        for close, token in tokens:
            if token == "{":
                if frames:
                    raise Refused("a keyframe has declarations only")
                depth += 1
            elif token == "}":
                depth -= 1
                if not depth:
                    break
        else:
            raise Refused(f"the bracket after {head[:60]} is not closed")
        inside = css[end + 1:close]
        if re.match(r"@(?:media|supports)\b", head, re.I):
            out += rules_of(inside, nested=nested)
        else:
            out.append((head, inside))
        at = close + 1
    return out


def look_tokens(text: str):
    """Read the same comments, strings and addresses as style_strings."""
    i = 0
    while i < len(text):
        piece = CSS_PIECE.match(text, i)
        if not piece:
            raise Refused("cannot read a comment, string, escape or url(…) in the look")
        yield i, piece[0]
        i = piece.end()


def outside(text: str):
    """Positions outside paired brackets; one neutral marker per opaque part."""
    ends = []
    for i, token in look_tokens(text):
        if token == "[" or token.rstrip().endswith("("):       # also the opening of url("…")
            if not ends:
                yield i, ":"
            ends.append("]" if token == "[" else ")")
        elif token in (")", "]"):
            if not ends or ends.pop() != token:
                raise Refused("mismatched brackets in a look")
        elif not ends:
            yield i, token if len(token) == 1 else "_"
    if ends:
        raise Refused("unclosed brackets in a look")


def split_outside(text: str, at: str) -> list[str]:
    """Split only where the separator belongs to the surrounding rule."""
    out, last = [], 0
    for i, ch in outside(text):
        if ch in at:
            out.append(text[last:i])
            last = i + 1
    return [*out, text[last:]]


def look_depth(selector: str, parent: int | None) -> int | None:
    """Minimum depth below .look, or None when the selector may reach outside."""
    bare = "".join(ch for _, ch in outside(selector))
    # Even inside a pseudo-class, a nesting selector cancels the implicit parent.
    if parent is not None and not any(token == "&" for _, token in look_tokens(selector)):
        bare = "& " + bare
    deep = None                                                  # how far below the nearest part with that class, None: in none
    for how, one in re.findall(r"(\s*[>+~]\s*|\s+|^)([^\s>+~]+)", bare.strip()):
        if re.search(r"\.look(?![\w-])", one):
            deep = 0
        elif "&" in one:
            deep = parent
        elif deep is not None:
            deep = (deep or None) if how.strip() in ("+", "~") and how.strip() else deep + 1
    return deep if "\\" not in selector else None


def check_look(head, inside, parent=None, level=0):
    if level > 64:
        raise Refused("too many nested selectors")
    depths = []
    for selector in split_outside(head, ","):
        depth = look_depth(selector, parent)
        if depth is None or head.startswith("@"):
            raise Refused(f"{selector.strip()[:90]}: a rule of a look is about what has the class look, and what is in it")
        depths.append(depth)
    for child, body in rules_of(inside, nested=True):
        check_look(child, body, min(depths), level + 1)


def look_files(name: str, sheet: Path) -> dict[str, bytes]:
    """A look as the page asks for it: looks/<name>/look.css, and beside it what that imports and shows."""
    if not LOOK_NAME.fullmatch(name) or not sheet.is_file():
        raise Refused(f"--look is NAME=SHEET.css, a name of a-z, 0-9 and -: {name}={sheet}")
    sheet = sheet.resolve()
    root = sheet.parent
    own = set(re.findall(r"(--[\w-]+)\s*:", "".join((CLIENTS / "shell" / f).read_text(encoding="utf-8") for f in ("shell.css", "window.css"))))
    out: dict[str, bytes] = {}
    ahead = [(sheet.name, "look.css")]
    while ahead:
        path, put_as = ahead.pop(0)
        if path != sheet.name and put_as == "look.css":
            raise Refused(f"{name}: {path} has the name the sheet itself gets")
        if put_as in out:
            continue
        file = (root / path).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise Refused(f"{name}: no such file below {root.name}/: {path}")
        safe(put_as)
        body = out[put_as] = file.read_bytes()
        if len(out) > LOOK_FILES:
            raise Refused(f"{name}: more than {LOOK_FILES} files")
        text = text_of(body)
        if path.endswith(".svg"):
            if wrong := looked(Shapes().reasons, text.replace("\r", "\n")):
                raise Refused(f"{name}: {path} is more than shapes: {wrong[0][1]}")
            continue
        if not path.endswith(".css"):
            raise Refused(f"{name}: {path}: a look is made of style sheets and .svg")
        # CSS Syntax §3.3, after text_of folded CRLF. Pack exactly what we check.
        text = text.replace("\r", "\n").replace("\f", "\n").replace("\0", "\ufffd")
        out[put_as] = text.encode("utf-8")
        parts = []
        for _, part in look_tokens(text):
            if part.lower().startswith("url(") and re.search(r"/\*|[{};]", part):
                raise Refused(f"{name}: {path}: put quotes around the address in url(…)")
            parts.append(" " if part.startswith("/*") else part)
        plain = "".join(parts)
        syntax = "".join('""' if part.startswith(("'", '"')) else part for _, part in look_tokens(plain))
        if looked(style_reasons, text) or re.search(r"image-set|\bsrc\(|expression|-moz-binding", syntax, re.I):
            raise Refused(f"{name}: {path} loads from another site, or in a way that is not looked at")
        for head, inside in rules_of(plain):
            if re.match(r"@import\s", head, re.I):
                continue
            if re.match(r"@(?:-webkit-)?keyframes\s+look-", head, re.I):
                # Style and address checks cover the whole sheet, including each frame.
                rules_of(inside, frames=True)
                continue
            if head.startswith("@"):
                raise Refused(f"{name}: {path}: {head[:60]}: a look has @import, @media, @supports, and @keyframes whose names begin with look-")
            if head == ":root":
                theirs = [part.split(":", 1)[0].strip() for part in split_outside(inside, ";") if part.strip()]
                if wrong := [one for one in theirs if not one.startswith("--") or one in own]:
                    raise Refused(f"{name}: {path}: :root has variables of the look's own, not {wrong[0]}")
                continue
            try:
                check_look(head, inside)
            except Refused as failure:
                raise Refused(f"{name}: {path}: {failure}") from None
        for _, address, asked in asked_for(path, text):
            if asked is None:
                raise Refused(f"{name}: {path}: {address} leads out of the look")
            ahead.append((asked, asked))
    return {f"clients/shell/looks/{name}/{path}": body for path, body in out.items()}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def needs_check(path: str) -> bool:
    return path.endswith((".js", ".mjs", ".html", ".css")) or path == SCENES_AT


def remote_entry(answer, said: dict, path: str, read=None) -> dict:
    """At most one byte more than promised, without holding a whole model in memory."""
    limit = said["bytes"]
    if type(limit) is not int or limit < 0:
        raise Refused(f"{path}: invalid size")
    digest = hashlib.sha256()
    body = bytearray() if read is not None and needs_check(path) else None
    size = 0
    until = time.monotonic() + LOOK_SECONDS
    while size <= limit and (piece := answer.read(min(65536, limit + 1 - size))):
        digest.update(piece)
        if body is not None:
            body.extend(piece)
        size += len(piece)
        if time.monotonic() > until:
            raise TimeoutError(f"{path}: too slow")
    actual = {"bytes": size, "sha256": digest.hexdigest()}
    if body is not None and actual == said:
        read[path] = bytes(body)
    return actual


def fetch(base: str, path: str, said: dict, scene: bool = False, read=None) -> tuple[dict, object]:
    """The entry and headers of one response. A frame has no origin."""
    request = urllib.request.Request(f"{base.rstrip('/')}/{quote(path)}", headers={"Cache-Control": "no-cache", "Origin": "null"} if scene else {"Cache-Control": "no-cache"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as answer:
        return remote_entry(answer, said, path, read), answer.headers


def checked_response(base, path, said, scene=False, read=None):
    try:
        return fetch(base, path, said, scene, read)
    except urllib.error.HTTPError as failure:
        failure.close()
        return None, None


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
    said_all = read_json(manifest.read_text(encoding="utf-8"))
    files, kind = said_all["files"], said_all.get("kind")
    remote = where.startswith(("https://", "http://"))
    wrong = []
    pages = {}
    read = {}
    if remote and (site := said_all.get('site')) and VERSION_END.sub('', where.rstrip('/') + '/') != site:
        wrong.append(f"the policy in its pages is for {site}, not for this address")
    for path, said in files.items():
        safe(path)
        if remote:
            actual, headers = checked_response(where, path, said, kind == "scene", read)
            if kind == "shell" and path.endswith(".html"):
                pages[path] = headers
            if actual is not None and kind == "scene":
                origins = header_values(headers, "Access-Control-Allow-Origin")
                if len(origins) > 1:
                    wrong.append(f"more than one Access-Control-Allow-Origin header  {path}")
                elif origins != ["*"]:
                    wrong.append(f"no Access-Control-Allow-Origin: *  {path}")
            if actual is not None and kind == "shell":
                controls = header_values(headers, "Cache-Control")
                if len(controls) > 1:
                    wrong.append(f"more than one Cache-Control header  {path}")
                elif path.startswith("clients/shell/fonts/"):
                    if not is_kept(headers):
                        wrong.append(f"no Cache-Control: max-age=31536000, immutable (30 days at the least)  {path}")
                elif not path.startswith("v/") and not stays_fresh(headers):
                    wrong.append(f"no Cache-Control: no-cache  {path}")
        else:
            file = Path(where) / path
            body = file.read_bytes() if file.is_file() and not file.is_symlink() else None
            actual = entry(body) if body is not None else None
            if body is not None and actual == said and needs_check(path):
                read[path] = body
        if actual is None:
            wrong.append(f"missing    {path}")
        elif actual != said:
            wrong.append(f"different  {path}")
    missing = short_site(read, set(files)) if kind == "shell" else short_of(read, set(files), warn_candidates=True)
    wrong += [f"short of   {said}" for said in missing]
    if remote and kind == "shell":
        for page in ("", "index.html", "clients/shell/", "clients/shell/index.html", "clients/shell/signed-in.html"):
            if page.endswith(".html"):
                headers = pages.get(page)
                if headers is None:
                    continue                                     # already reported above
            else:
                expected = files[f"{page}index.html"]
                actual, headers = checked_response(where, page, expected)
                if actual is None:
                    wrong.append(f"missing    /{page}")
                    continue
                if actual != expected:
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


@contextmanager
def scene_lock(scenes: Path):
    from theseed.fs import SaveRoot
    with SaveRoot.open(scenes.parent) as root, root.lock(f".{scenes.name}.lock"):
        yield


def close_scene(scenes: Path, name: str | None, applies=None) -> bool | list[str]:
    """Close one name, or return all names closed at a watched address, in one replacement."""
    with scene_lock(scenes):
        return _close_locked(scenes, name, applies)


def _close_locked(scenes: Path, name: str | None, applies=None) -> bool | list[str]:
    before = read_json(text_of(scenes.read_bytes()))
    closed = [key for key, scene in before["scenes"].items() if scene.get("closed") is not True
              and (applies(scene) if name is None else key == name and (not applies or applies(scene)))]
    if not closed:
        return False if name is not None else []
    after = read_json(json.dumps(before))
    for key in closed:
        after["scenes"][key]["closed"] = True
    handle, other = tempfile.mkstemp(prefix=".scenes-", dir=scenes.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(closed_list(after))
            out.flush()
            os.fsync(out.fileno())
        os.chmod(other, scenes.stat().st_mode & 0o777)
        back = read_json(Path(other).read_text(encoding="utf-8"))
        if back != after:
            raise Refused("the list would have changed in more than that")
        os.replace(other, scenes)
    except BaseException:
        Path(other).unlink(missing_ok=True)
        raise
    return True if name is not None else closed


AT_ONCE = 6                                                    # (files of a scene that are looked at side by side)
GONE = "missing"
LOOK_SECONDS = 60                                                # for one file
ALL_SECONDS = 480                                                # and for all of them: the next look of a timer begins soon after
UNREAD = 3


class Unreachable(Exception):
    """The scenes' site does not answer: that says nothing about what is there."""


def look(base: str, path: str, said: dict) -> str | None:
    """What is wrong with one file of a scene where it is given out, or None."""
    try:
        actual, headers = fetch(base, path, said, True)
    except urllib.error.HTTPError as failure:
        failure.close()
        if failure.code in (404, 410):
            return f"{GONE}    {path}"
        if 300 <= failure.code < 400:
            return f"elsewhere  {path}"
        raise Unreachable(f"{path}: {failure.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as failure:
        raise Unreachable(f"{path}: {type(failure).__name__}") from None
    if actual != said:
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
    wrong with it closes the scene that is in the list, as whoever can change the one can change the other. But where all that is wrong
    with it is that files are gone, or that nobody answers for it, it is said (1) and nothing is changed: that is no word of what is shown,
    which has a look of its own, and may be another scene beside it."""
    scenes = scenes.resolve()                                    # (a link: the list is replaced where it leads, in the directory of whoever runs this)
    try:                                                         # (else that is found out on the day it matters)
        handle, trial = tempfile.mkstemp(prefix=".scenes-", dir=scenes.parent)
        os.close(handle)
        os.unlink(trial)
        with scene_lock(scenes):                                 # (the lock can be had here, too)
            pass
    except OSError as failure:
        raise Refused(f"{scenes.parent} cannot be written to: the scene could not be closed ({failure})") from None
    said_all = read_json(manifest.read_text(encoding="utf-8"))
    if said_all.get("kind") != "scene":
        raise Refused("this is not the manifest of a scene")
    version = said_all["version"]

    def address(scene):
        url = urlsplit(scene["url"])
        at = VERSION.match(url.path)
        if not at:
            return None
        here = f"{url.scheme}://{url.netloc}{at.group()}"
        if beside is None:
            return here if here.endswith(f"/{version}/") else None
        if beside.endswith(f"/{version}/") and VERSION_END.sub("", beside) == VERSION_END.sub("", here):
            return beside
        return None

    copies = dict.fromkeys(base for scene in read_json(text_of(scenes.read_bytes()))["scenes"].values() if (base := address(scene)))
    if not copies:
        raise Refused(f"no scene of the list is version {version}" if beside is None else f"--beside is the address of version {version}, …/{version}/, beside a scene of the list: {beside}")
    result, messages = 0, []
    for base in copies:
        single = len(copies) == 1
        try:
            code, lines = watch_copy(base, address, said_all["files"], scenes, state, single, everything, pause, now, beside)
        except OSError as failure:
            code, lines = 2, [f"cannot check {base}: {failure}"]
        if code == 1 or result == 0 or (result == 3 and code == 2):
            result = code
        if not single:
            messages.append(base)
        messages.extend(lines)
    return result, messages


def copy_record(state, base, single):
    """Reserve the plain path for one address only. Never inherit an old count of unknown origin."""
    owner = state.with_name(state.name + ".base")
    hashed = state.with_name(state.name + "." + hashlib.sha256(base.encode()).hexdigest()[:16])
    with scene_lock(state):
        if not owner.exists():
            plain = single and not state.exists() and not hashed.exists()
            owner.write_text(base if plain else "-", encoding="utf-8")
        return state if owner.read_text(encoding="utf-8") == base else hashed


def read_state(state):
    try:
        last, _, unread = state.read_text().strip().partition(" ")
        return float(last), int(unread or 0)
    except (FileNotFoundError, ValueError):
        return 0.0, 0


def record_visit(state, whole, silent, now):
    # The network may take longer than the interval between visits. Count them in completion order.
    with scene_lock(state):
        last, unread = read_state(state)
        if not silent and not whole and not unread:
            return 0
        unread = unread + 1 if silent else 0
        handle, other = tempfile.mkstemp(prefix=".watch-", dir=state.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(f"{last} {unread}" if silent else str(now() if whole else last))
            os.replace(other, state)
        finally:
            Path(other).unlink(missing_ok=True)
        return unread


def watch_copy(base, address, listed, scenes, state, single, everything, pause, now, beside):
    """One address has its own count of missed checks, even when the files are identical elsewhere."""
    trouble = None
    try:
        state = copy_record(state, base, single).resolve()
        last, _ = read_state(state)
        whole = everything or not 0 <= now() - last < DAY
    except OSError as failure:
        trouble = f"cannot read watch state: {failure}"
        whole = True
    files = {safe(path): said for path, said in listed.items() if whole or path.endswith(RUNS)}

    def round_of(paths):
        wrong, silent, late, until = {}, {}, None, time.monotonic() + ALL_SECONDS

        def one(path):
            if time.monotonic() > until:
                return path, None, None
            try:
                return path, look(base, path, files[path]), ""
            except Unreachable as failure:
                return path, None, f"no answer: {failure}"

        with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
            for path, why, quiet in pool.map(one, paths):        # (in the order of the list, whichever answers first)
                if why:
                    wrong[path] = why
                elif quiet:
                    silent[path] = quiet
                elif quiet is None:
                    # Every skipped retry matters, but report the deadline just once.
                    silent[path] = "" if late else f"no time left for {path} and what comes after it"
                    late = path
        return wrong, silent

    wrong, silent = round_of(files)
    unconfirmed = set()
    if wrong:
        time.sleep(pause)
        again, more = round_of(wrong)
        confirmed = {}
        for path, why in wrong.items():
            if path in more:
                unconfirmed.add(path)
                confirmed[path] = why
            elif path in again:
                confirmed[path] = why if again[path].startswith(GONE) else again[path]
        wrong = confirmed
    said = [f"unconfirmed: {why} (and not to be read a second time)" if path in unconfirmed else why for path, why in wrong.items()]
    said.extend(filter(None, silent.values()))
    if trouble:
        said.append(trouble)
        if not wrong:
            return 2, said
    if not wrong:
        unread = record_visit(state, whole, silent, now)
        if not silent:
            return 0, [f"as listed: {len(files)} of {len(listed)} files"]
        if unread < UNREAD:
            return 3, [*said, f"nothing was changed ({unread} times after one another)"]
        said.append(f"not to be read {unread} times after one another")
        if beside is not None:
            return 1, [*said, "nothing was changed: of a version of before nobody answers. The one that is shown is looked at by itself"]
    if beside is not None and wrong and all(why.startswith(GONE) for why in wrong.values()):
        return 1, [*said, "nothing was changed: files of a version of before are gone. Was it taken away? Then look at it no longer"]
    try:
        def origin(url):
            parts = urlsplit(url)
            return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)

        def affected(scene):
            if beside is not None:
                return origin(scene["url"]) == origin(base)
            return address(scene) == base

        closed = close_scene(scenes, None, affected)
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
    one.add_argument("--site", metavar="URL", help="https://…/ the versions will be below: iPhones load no model without it")
    one.add_argument("--out", type=Path, required=True)
    one = sub.add_parser("shell", help="copy the shell's site")
    one.add_argument("--site", required=True, help="where the shell will be, https://…")
    one.add_argument("--scenes", type=Path, required=True)
    one.add_argument("--assets", type=Path, help="what `assets` made")
    one.add_argument("--look", action="append", default=[], metavar="NAME=SHEET.css", help="a look a scene of the list asks for (`appearance`): its style sheet, what that loads beside it")
    one.add_argument("--before", type=Path, metavar="MANIFEST", help="shell.manifest.json of the build that is there now, its files beside it: what its pages ask for comes along")
    one.add_argument("--out", type=Path, required=True)
    one = sub.add_parser("both", help="the pages of one build of the shell's site, with what the pages of another ask for beside it: goes up before that other one, and is what one goes back to")
    one.add_argument("--pages", type=Path, required=True, metavar="MANIFEST", help="shell.manifest.json of the build whose pages are shown")
    one.add_argument("--also", type=Path, required=True, metavar="MANIFEST", help="shell.manifest.json of the other")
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
            said_all = read_json(args.manifest.read_text(encoding="utf-8"))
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
        if args.do == "both":
            said, files = packed(args.pages)
            files = {path: body for path, body in files.items() if path not in said.get("brought", [])}        # (two builds in a package, not one more with every replacement)
            other = packed(args.also)
            files, brought = with_beside(files, asked_by_pages(*other))
            shut = []
            if SCENES_AT in files:                    # (a site of before there were scenes has none to close)
                files[SCENES_AT], shut = open_in_both(files[SCENES_AT], other[1].get(SCENES_AT, b'{"scenes": {}}'))
            for name in shut:
                print(f"note: {name} is closed in what goes up between: the other build has it closed, not at all, or in another version", file=sys.stderr)
            target, manifest = put(args.out, "shell", files, kind="shell", frame_src=said["frame_src"], brought=brought)
        elif args.do == "scene":
            text = text_of(args.files.read_bytes())
            site = site_of(args.site)
            files = scene_files(args.docs, args.three, read_list(text), left_out(text), site)
            target, manifest = put(args.out, None, files, kind="scene", **({"site": site} if site else {}))
            if not site:
                print("warning: without --site no file that is read with fetch comes in WebKit (every browser of an iPhone)", file=sys.stderr)
            for said in (d for path, body in files.items() if path != STORAGE_AT for d in differences(path, body)):
                print(f"note: {said}", file=sys.stderr)
        else:
            files, origins = shell_files(args.scenes, args.site, args.assets, {name: Path(sheet) for name, _, sheet in (one.partition("=") for one in args.look)})
            files, brought = with_beside(files, asked_by_pages(*packed(args.before)) if args.before else {})
            target, manifest = put(args.out, "shell", files, kind="shell", frame_src=origins, brought=brought)
            for name in (name for name, scene in read_json(files[SCENES_AT])["scenes"].items() if not scene.get("reviewed")):
                print(f"note: {name} is not reviewed: the page does not open it before \"reviewed\" is its version", file=sys.stderr)
            print("Content-Security-Policy of /clients/shell/:\n  " + SHELL_CSP.format(scenes=" ".join(origins)))
    except (Refused, OSError, ValueError, KeyError, AttributeError, TypeError) as failure:
        print(f"{type(failure).__name__}: {failure}" if not isinstance(failure, Refused) else failure, file=sys.stderr)
        return 2
    print(f"{target}: {len(files)} files, {sum(map(len, files.values())) / 1e6:.1f} MB\n{manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
