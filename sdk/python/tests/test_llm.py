#!/usr/bin/env python3
"""Offline tests for the theseed.llm contracts (the client's network rules are covered by kernel/runtime's suites).

    python sdk/python/tests/test_llm.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.llm import (Capability, NotConfigured, OpenAICompatible, TextGeneration, UnconfiguredText,  # noqa: E402
                         is_configured)


class Scripted:
    """A stand-in that only answers: no capabilities() of its own."""

    def chat_json(self, messages, schema, name, temperature=None):
        return {"ok": True}


class ContractTests(unittest.TestCase):
    def test_the_unconfigured_text_model_says_so_and_refuses_a_call(self):
        model = UnconfiguredText()
        self.assertIsInstance(model, TextGeneration)
        self.assertEqual(model.capabilities(), Capability(configured=False))
        with self.assertRaises(NotConfigured):
            model.chat_json([], {}, "turn")
        self.assertFalse(is_configured(model))
        self.assertFalse(is_configured(None))

    def test_the_http_client_is_a_text_model_and_states_it_is_configured(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            client = OpenAICompatible("http://127.0.0.1:9/v1", "m")
        self.assertIsInstance(client, TextGeneration)
        self.assertTrue(client.capabilities().configured)
        self.assertTrue(is_configured(client))
        self.assertEqual(client.url, "http://127.0.0.1:9/v1/chat/completions")

    def test_a_scripted_stand_in_without_capabilities_counts_as_configured(self):
        self.assertTrue(is_configured(Scripted()))
        self.assertFalse(isinstance(Scripted(), TextGeneration))       # it does not claim the whole contract

    def test_a_capability_is_plain_immutable_data(self):
        cap = Capability(languages=("zh-Hant", "en"), streaming=True, flags=(("json_schema", True),))
        self.assertEqual((cap.configured, cap.languages, cap.streaming), (True, ("zh-Hant", "en"), True))
        with self.assertRaises(Exception):
            cap.configured = False                                    # frozen


if __name__ == "__main__":
    unittest.main()
