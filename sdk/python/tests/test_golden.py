#!/usr/bin/env python3
"""The golden turns are the same whatever model configuration the caller's environment holds.

    python sdk/python/tests/test_golden.py

The scenarios that run a command (`seed preview`, and the probe's dry run in `probe_ferry_girl`) are run in this process
with a table of SEED_ variables set, the ones a shell set up for playing has (an endpoint, a model, a key) and ones that
would stop a command before it printed anything (an endpoint that is no URL, another scheme, credentials in the URL):
what they record is byte for byte their fixture each time, and the environment is as it was afterwards.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
GOLDEN = REPO / "tests" / "golden"
if str(GOLDEN) not in sys.path:
    sys.path.insert(0, str(GOLDEN))
sys.dont_write_bytecode = True

import adapter  # noqa: E402
import run_golden  # noqa: E402
import scenarios  # noqa: E402

#: SEED_ variables a caller may have set; each case is set on its own over an environment without any.
ENVIRONMENTS = (
    ("none", {}),
    ("an endpoint that is no URL, and a model", {"SEED_LLM_BASE_URL": "not-a-url", "SEED_LLM_MODEL": "m"}),
    ("an endpoint of another scheme, and a model", {"SEED_LLM_BASE_URL": "ftp://example.invalid/v1", "SEED_LLM_MODEL": "m"}),
    ("credentials in the endpoint, and a model", {"SEED_LLM_BASE_URL": "http://user:secret@example.invalid/v1",
                                                  "SEED_LLM_MODEL": "m"}),
    ("a working endpoint, a model and a key", {"SEED_LLM_BASE_URL": "http://127.0.0.1:9/v1", "SEED_LLM_MODEL": "m",
                                               "SEED_LLM_API_KEY": "k"}),
    ("a model alone", {"SEED_LLM_MODEL": "m"}),
    ("a key of another name", {"SEED_OTHER_KEY": "k", "SEED_LLM_BASE_URL": "not-a-url"}),
)


def fixture(name: str) -> str:
    return (GOLDEN / "mistweir" / f"{name}.json").read_text(encoding="utf-8")


class CallerEnvironmentTests(unittest.TestCase):
    def test_a_command_scenario_records_its_fixture_whatever_the_callers_model_environment(self):
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("SEED_")}
        probe_dry_run = json.loads(fixture("probe_ferry_girl"))["dry_run"]
        for label, variables in ENVIRONMENTS:
            with self.subTest(label), mock.patch.dict(os.environ, {**clean, **variables}, clear=True):
                before = dict(os.environ)
                self.assertEqual(run_golden.encode(scenarios.SCENARIOS["preview"]()), fixture("preview"))
                self.assertEqual(json.loads(run_golden.encode(adapter.probe_dry_run(probe_dry_run["argv"]))),
                                 probe_dry_run)
                self.assertEqual(dict(os.environ), before)        # the caller's environment is left as it was


if __name__ == "__main__":
    unittest.main()
