"""How memories are ranked: keywords, time and importance (the first lane), and the optional vectors (the second).

Tokens (`tokens`) are ASCII words plus every pair of neighbouring characters of any other run of letters, all in lower
case, so Chinese text, written without spaces, still shares tokens with a query. The keyword score is BM25 exactly as SQLite
FTS5's `bm25()` computes it (k1 = 1.2, b = 0.75, an IDF that is never below 1e-6): the SQLite store asks FTS5, the
in-memory store and the LIKE fallback compute it here, and the three agree. A memory's final score is

    keyword relevance x 0.5 ** (age in world minutes / half life) x importance / 10

and with an Embedding the relevance becomes kw / (1 + kw) + max(0, cosine similarity).
"""

from __future__ import annotations

import difflib
import math
import re

from theseed.core.text import report_text

_RUN_RE = re.compile(r"[A-Za-z0-9]+|[^\W\d_A-Za-z]+")
K1, B, IDF_FLOOR = 1.2, 0.75, 1e-6
ECHO_MIN_CHARS = 8          # a shorter shared piece is a coincidence, not an echo
ECHO_SHARE = 0.5            # ... and so is one shorter than this share of the shorter text


def tokens(text: str) -> list[str]:
    """The tokens of `text` (see the module docstring), in order, repeats kept."""
    out = []
    for run in _RUN_RE.findall(report_text(text).lower()):
        if run.isascii():
            out.append(run)
        elif len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def query_tokens(text: str) -> list[str]:
    """The distinct tokens of a query, in first-seen order."""
    return list(dict.fromkeys(tokens(text)))


def bm25(query: list[str], documents: dict[str, list[str]]) -> dict[str, float]:
    """BM25 of every document (id -> its tokens) for `query` (distinct tokens), as FTS5's bm25() but positive (FTS5 gives
    the negative): only documents that hold a query token get a score."""
    count = len(documents)
    if not count or not query:
        return {}
    average = sum(len(d) for d in documents.values()) / count
    frequency = {t: sum(1 for d in documents.values() if t in d) for t in query}
    idf = {}
    for token, holders in frequency.items():
        value = math.log((count - holders + 0.5) / (holders + 0.5))
        idf[token] = value if value > 0 else IDF_FLOOR
    scores = {}
    for key, document in documents.items():
        total, length = 0.0, len(document)
        for token in query:
            tf = document.count(token)
            if tf:
                total += idf[token] * (tf * (K1 + 1)) / (tf + K1 * (1 - B + B * (length / average if average else 0)))
        if total > 0:
            scores[key] = total
    return scores


def decay(now: int, minute: int, half_life: int) -> float:
    """How much a memory of `minute` still weighs at `now`: 1 now, 0.5 a half life later."""
    return 0.5 ** (max(0, now - minute) / half_life)


def weight(importance: int) -> float:
    return importance / 10


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def compact(text: str) -> str:
    """`text` as a reader sees it, without spaces or punctuation and in lower case: what dedupe and the echo guard
    compare."""
    return "".join(ch for ch in report_text(text).lower() if ch.isalnum())


def is_echo(text: str, recalled: list[str]) -> bool:
    """Whether `text` repeats a recalled memory: the two share one unbroken piece (spaces and punctuation aside) of at
    least ECHO_MIN_CHARS characters that is at least ECHO_SHARE of the shorter of them. Then it came back from a recall
    ("小芮說：…" repeated without its speaker, a line said again) and is not a new memory."""
    mine = compact(text)
    if len(mine) < ECHO_MIN_CHARS:
        return False
    for other in recalled:
        theirs = compact(other)
        if len(theirs) < ECHO_MIN_CHARS:
            continue
        block = difflib.SequenceMatcher(None, mine, theirs, autojunk=False).find_longest_match(0, len(mine), 0, len(theirs))
        if block.size >= ECHO_MIN_CHARS and block.size >= ECHO_SHARE * min(len(mine), len(theirs)):
            return True
    return False
