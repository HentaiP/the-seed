#!/usr/bin/env python3
"""The character-name rule of the play API (RFC-0004 §2.4) on its own: the server's case file, the same decisions on
every interpreter available, and that deciding a name never asks `unicodedata` what a letter is.

    python server/seed-server/tests/test_play_names.py
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted((REPO / "sdk" / "python").glob("*/src"))] + [str(HERE.parent / "src")]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed_server import play_names  # noqa: E402
from theseed_server.play_names import (ACTION_LINES, ACTION_MAX, APPEARANCE_MAX, MESSAGE_MAX,  # noqa: E402
                                       name_problem, normal_name, plain_text)

CASES = HERE / "name-cases.json"
TEXT_CASES = HERE / "text-cases.json"
WEB = REPO / "clients" / "web" / "tests"
#: What play.py takes of each kind of plain text: appearance is optional and one line; an action has a line limit;
#: a support message has neither.
TEXT_RULES = {
    "appearance": lambda text: not text.strip() or plain_text(text, max_chars=APPEARANCE_MAX, newlines=False) is not None,
    "action": lambda text: plain_text(text, max_chars=ACTION_MAX, max_lines=ACTION_LINES) is not None,
    "support": lambda text: plain_text(text, max_chars=MESSAGE_MAX) is not None,
}
SOURCE = HERE.parent / "src"

# Run by each interpreter in a subprocess. -E ignores PYTHONPATH, so the source directory comes as argv[1]; the
# probe prints one JSON line: which file it imported, its versions, and the SHA-256 of every decision.
PROBE = """
import hashlib, json, sys, unicodedata
sys.path.insert(0, sys.argv[1])
import theseed_server.play_names as pn
cases = json.load(open(sys.argv[2], encoding="utf-8"))
h = hashlib.sha256()
for kind in ("accept", "reject"):
    for case in cases[kind]:
        h.update(b"A" if pn.name_problem(pn.normal_name(case["name"])) is None else b".")
    h.update(b"|")
bits = bytearray()
for cp in range(0x110000):
    if 0xD800 <= cp <= 0xDFFF:
        continue
    ch = chr(cp)
    bits.append(49 if pn.name_problem(pn.normal_name(ch + ch)) is None else 48)
h.update(bytes(bits))
print(json.dumps({"file": pn.__file__, "python": "%d.%d" % sys.version_info[:2],
                  "version": "%d.%d.%d" % sys.version_info[:3], "unicode": unicodedata.unidata_version,
                  "digest": h.hexdigest()}))
"""


def load_cases() -> dict:
    return json.loads(CASES.read_text(encoding="utf-8"))


def interpreters() -> list[str]:
    """python3.11, python3.14 and this interpreter when present, plus any path in SEED_NAME_PYTHONS
    (os.pathsep-separated); the same binary reached by different names counts once."""
    candidates = [path for path in (shutil.which("python3.11"), shutil.which("python3.14"), sys.executable) if path]
    candidates += [part for part in os.environ.get("SEED_NAME_PYTHONS", "").split(os.pathsep) if part]
    found: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        path = shutil.which(candidate) if candidate else None
        if not path:
            continue
        real = os.path.realpath(path)
        if not os.path.isfile(real) or not os.access(real, os.X_OK) or real in seen:
            continue
        seen.add(real)
        found.append(real)
    return found


class NameCasesTests(unittest.TestCase):
    def test_every_accept_case_is_accepted(self):
        for case in load_cases()["accept"]:
            with self.subTest(name=case["name"]):
                self.assertIsNone(name_problem(normal_name(case["name"])), case.get("why"))

    def test_every_reject_case_is_refused(self):
        for case in load_cases()["reject"]:
            with self.subTest(name=case["name"]):
                self.assertIsNotNone(name_problem(normal_name(case["name"])), case.get("why"))

    def test_the_case_files_are_the_same_bytes_on_both_sides(self):
        for name in ("name-cases.json", "text-cases.json"):
            with self.subTest(name=name):
                self.assertEqual((WEB / name).read_bytes(), (HERE / name).read_bytes(), name)

    def test_documented_choices_hold(self):
        for name in ("ﾕｰﾘ", "締〆", "ゝゞヽヾ", "A・B", "A·B", "A B", "A-B", "ゟヿ", "\U0002ebf0\U00031350"):
            with self.subTest(accept=name):
                self.assertIsNone(name_problem(normal_name(name)))
        for name in ("A\u3000B", "A\u2010B", "A･B", "Aµ", "A×B", "A÷B", "Aₐ", "Aʰ", "Aª", "Aº", "ₐb"):
            with self.subTest(refuse=name):
                self.assertEqual(name_problem(normal_name(name)), "character")

    def test_the_decision_never_asks_unicodedata_for_a_name_or_category(self):
        def refuse(*args, **kwargs):
            raise AssertionError("the name rule consulted unicodedata.name or unicodedata.category")

        with mock.patch.object(play_names.unicodedata, "name", refuse), \
                mock.patch.object(play_names.unicodedata, "category", refuse):
            for kind in ("accept", "reject"):
                for case in load_cases()[kind]:
                    with self.subTest(kind=kind, name=case["name"]):
                        verdict = name_problem(normal_name(case["name"]))
                        self.assertEqual(verdict is None, kind == "accept", case.get("why"))

    def test_every_interpreter_makes_the_same_decisions(self):
        results = []
        for interpreter in interpreters():
            with self.subTest(interpreter=interpreter):
                done = subprocess.run([interpreter, "-E", "-c", PROBE, str(SOURCE), str(CASES)],
                                      capture_output=True, text=True, timeout=600)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                result = json.loads(done.stdout)
                self.assertEqual(Path(result["file"]).resolve(),
                                 (SOURCE / "theseed_server" / "play_names.py").resolve())
                results.append(result)
        versions = {result["version"] for result in results}
        if len(versions) < 2:
            self.skipTest(f"fewer than two distinct Python versions available: {sorted(versions) or 'none'}")
        digests = {result["digest"] for result in results}
        self.assertEqual(len(digests), 1, [(r["python"], r["version"], r["unicode"], r["digest"]) for r in results])


class TextCasesTests(unittest.TestCase):
    def test_each_kind_takes_what_the_shared_cases_accept_and_refuses_what_they_refuse(self):
        cases = json.loads(TEXT_CASES.read_text(encoding="utf-8"))
        for kind, rule in TEXT_RULES.items():
            for side, wanted in (("accept", True), ("reject", False)):
                for case in cases[kind][side]:
                    with self.subTest(kind=kind, side=side, text=case["text"]):
                        self.assertEqual(rule(case["text"]), wanted, case.get("why"))


if __name__ == "__main__":
    unittest.main()
