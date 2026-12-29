#!/usr/bin/env python3
"""Offline recovery checks, lock lifetime and limits on live play."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PlayCase  # noqa: E402
from theseed.fs import SaveRoot, saves  # noqa: E402
from theseed_server import play, play_admin  # noqa: E402
from theseed_server.play_names import plain_text  # noqa: E402
from theseed_server.play_store import Files, StoreError  # noqa: E402


class PlayChecks(PlayCase):
    @unittest.skipUnless(os.name == "nt", "Windows lock handle")
    def test_deleted_lock_is_not_a_lock(self):
        with SaveRoot.open(self.base) as root:
            with mock.patch.object(saves._windows, "deleted", return_value=True):
                with self.assertRaises(FileNotFoundError), root.lock("server.lock"):
                    self.fail("using a deleted file")
            with root.lock("server.lock", timeout=0):
                pass

    def test_the_server_lock_must_have_one_name(self):
        with SaveRoot.open(self.base) as root:
            other = self.base / "other"
            other.touch()
            os.link(other, self.base / "server.lock")
            with self.assertRaises(OSError):
                play_admin.hold_server_lock(root).release()

    def test_world_recovery_is_unfinished(self):
        with SaveRoot.open(self.base) as root:
            files = Files(root)
            root.write_atomic("players.json", b'{"players":{}}')
            for name in ("world/import.json", "world/memory/.return", "world/pack-change/backup"):
                with self.subTest(name=name):
                    root.write_atomic(name, b"x")
                    with self.assertRaisesRegex(StoreError, "unfinished"):
                        play.unfinished_on_disk(files)
                    root.remove(name)
            self.assertEqual(play.unfinished_on_disk(files), [])

    def test_consent_window_expires(self):
        service = self.start()
        service.consent_changes.take("player", self.now() - 61)
        service._expire_sessions(self.now())
        self.assertFalse(service.consent_changes.events)

    def test_invisible_text_is_not_an_action(self):
        for text in ("\u3164", "\u2800", "\ufe0f", "a\U000e0100"):
            with self.subTest(text=text):
                self.assertIsNone(plain_text(text, max_chars=10))
        self.assertEqual(plain_text("☀️", max_chars=10), "☀️")


if __name__ == "__main__":
    unittest.main()
