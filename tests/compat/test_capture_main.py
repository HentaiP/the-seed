"""Recapture in a disposable checkout, never over the checked-in baselines."""
import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capture_main  # noqa: E402
from capture_main import cases  # noqa: E402


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        checkout = Path(tmp.name) / "checkout"
        shutil.copytree(cases.PACK, checkout / "kernel/runtime/examples/mistweir")
        root = Path(tmp.name) / "main"
        root.mkdir()
        self.baseline = root / "nexus_convert.py.txt"
        self.baseline.write_bytes(b"independent")
        self.source = root / "SOURCE"
        self.source.write_bytes(b"old")
        self.enterContext(mock.patch.multiple(cases, FIXTURES=root, PACK=root / "mistweir", INVALID=root / "mistweir-invalid"))
        self.enterContext(mock.patch.object(sys, "argv", ["capture_main.py", str(checkout)]))
        self.enterContext(mock.patch.object(capture_main.subprocess, "run", return_value=mock.Mock(stdout="new")))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_independent_baseline_survives_capture(self):
        with mock.patch.object(cases, "run", return_value=(b"output", b"", 0)) as run:
            self.assertEqual(capture_main.main(), 0)
        self.assertEqual(run.call_count, len(cases.CASES))
        self.assertEqual(self.source.read_bytes(), b"new\n")
        self.assertEqual(self.baseline.read_bytes(), b"independent")
        for case in cases.CASES:
            self.assertEqual((cases.FIXTURES / f"{case.name}.stdout").read_bytes(), b"output")

    def test_interruption_does_not_publish_partial_capture(self):
        with mock.patch.object(cases, "run", side_effect=[(b"output", b"", 0), RuntimeError("interrupted")]):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                capture_main.main()
        self.assertEqual(self.source.read_bytes(), b"old")
        self.assertEqual(self.baseline.read_bytes(), b"independent")
        self.assertFalse(list(cases.FIXTURES.glob("*.stdout")))


if __name__ == "__main__":
    unittest.main()
