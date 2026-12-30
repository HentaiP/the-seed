"""How memories are ranked: keywords, time and importance (the first lane), and the optional vectors (the second).

Tokens (`tokens`) are ASCII words plus every pair of neighbouring characters of any other run of letters, all in lower
case, so Chinese text, written without spaces, still shares tokens with a query. A query token that is one CJK character
(a run of one: 「燈」, 「霧 船」) has no pair to match, so it is matched as a unigram instead: against `unigrams`, every
CJK character of a memory (`keyword_scores`). The keyword score is BM25 exactly as SQLite FTS5's `bm25()` computes it
(k1 = 1.2, b = 0.75, an IDF that is never below 1e-6), over the pairs for the other query tokens plus, the same way, over
the characters for the one-character ones; a query without such a token scores exactly as the pairs alone. The SQLite
store asks FTS5 (one table of pairs, one of characters), the in-memory store and the LIKE fallback compute it here, and
the three agree. A memory's final score is

    keyword relevance x 0.5 ** (age in world minutes / half life) x importance / 10

and with an Embedding the relevance becomes kw / (1 + kw) + max(0, cosine similarity).
"""

from __future__ import annotations

import math
import re

from theseed.core.said import same_said, statements
from theseed.core.text import report_text

_RUN_RE = re.compile(r"[A-Za-z0-9]+|[^\W\d_A-Za-z]+")
K1, B, IDF_FLOOR = 1.2, 0.75, 1e-6
#: The code points a one-character query token is matched as a unigram in: CJK ideographs (with their radicals,
#: extensions and compatibility forms), kana, bopomofo and hangul.
CJK_RANGES = ((0x1100, 0x11FF), (0x2E80, 0x2FDF), (0x3005, 0x3007), (0x3021, 0x3029), (0x3031, 0x3035),
              (0x3038, 0x303C), (0x3040, 0x30FF), (0x3100, 0x318F), (0x31A0, 0x31BF), (0x31F0, 0x31FF),
              (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xA960, 0xA97F), (0xAC00, 0xD7FF), (0xF900, 0xFAFF),
              (0xFF66, 0xFFDC), (0x1B000, 0x1B16F), (0x20000, 0x2FA1F), (0x30000, 0x323AF))
ECHO_MIN_CHARS = 8          # what is shorter is said again by chance, not from a recall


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


def is_cjk(character: str) -> bool:
    """Whether `character` (one code point) lies in CJK_RANGES."""
    point = ord(character)
    return any(low <= point <= high for low, high in CJK_RANGES)


def unigrams(text: str) -> list[str]:
    """Every CJK character of `text`'s runs of letters, in order, repeats kept: what a one-character query token is
    matched against."""
    return [ch for run in _RUN_RE.findall(report_text(text).lower()) if not run.isascii() for ch in run if is_cjk(ch)]


def single_character(token: str) -> bool:
    """Whether a query token is one CJK character, matched as a unigram."""
    return len(token) == 1 and is_cjk(token)


def split_query(query: list[str]) -> tuple[list[str], list[str]]:
    """(tokens matched against the pairs, one-character tokens matched against the characters), order kept."""
    return [t for t in query if not single_character(t)], [t for t in query if single_character(t)]


def combine(*parts: dict[str, float]) -> dict[str, float]:
    """The sum, per document, of keyword scores computed over the pairs and over the characters."""
    out: dict[str, float] = {}
    for part in parts:
        for key, score in part.items():
            out[key] = out.get(key, 0.0) + score
    return out


def keyword_scores(query: list[str], texts: dict[str, str]) -> dict[str, float]:
    """The keyword score of every document (id -> its text) for `query` (distinct tokens): BM25 over the pairs for the
    tokens that are not one CJK character, plus BM25 over the characters (`unigrams`) for those that are. Only documents
    that hold a query token get a score."""
    words, singles = split_query(query)
    pairs = bm25(words, {key: tokens(text) for key, text in texts.items()}) if words else {}
    chars = bm25(singles, {key: unigrams(text) for key, text in texts.items()}) if singles else {}
    return combine(pairs, chars)


def bm25(query: list[str], documents: dict[str, list[str]], *, count: int | None = None,
         total: int | None = None) -> dict[str, float]:
    """BM25 of every document (id -> its tokens) for `query` (distinct tokens), as FTS5's bm25() but positive (FTS5 gives
    the negative): only documents that hold a query token get a score. A caller that hands over only the documents
    holding a query token says how many there are in all (`count`) and how many tokens they hold together (`total`)."""
    count = len(documents) if count is None else count
    if not count or not query:
        return {}
    average = (sum(len(d) for d in documents.values()) if total is None else total) / count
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
    # Scale each vector independently before multiplying: even finite components can overflow or underflow
    # when squared. Each nonzero finite vector now has a squared norm between 1 and its dimension.
    left, right = max(map(abs, a), default=0.0), max(map(abs, b), default=0.0)
    if not left or not right:
        return 0.0
    a = [x / left for x in a]
    b = [y / right for y in b]
    norm = math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))
    if not math.isfinite(norm):  # a non-finite component must not put NaN in the recall ordering
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    return max(-1.0, min(1.0, dot / norm))


def is_echo(text: str, recalled: list[str]) -> bool:
    """Whether `text` says again what was recalled, and nothing else (`theseed.core.said.same_said`): then it came back from a
    recall ("小芮說：…" repeated without its speaker, a line said again) and is not a new memory. One that says anything
    more, a word or a sign, is a memory of its own; and what is shorter than ECHO_MIN_CHARS is said by chance."""
    if sum(map(len, statements(text))) < ECHO_MIN_CHARS:
        return False
    return any(same_said(text, other) for other in recalled)
