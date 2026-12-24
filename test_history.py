import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "web-blood-router"))
import metrics  # noqa: E402


class History(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.host = "github.com"

    def test_window(self):
        for event in ["accept"] * 9 + [
            "quality",
            "fallback",
            "failure",
            "base",
            "refused",
        ]:
            metrics.record(self.root, self.host, event)
        self.assertEqual(metrics.state(self.root, self.host), "window:1:1:1:1:1:0:0:0")
        self.assertEqual(metrics.state(self.root, "en.wikipedia.org"), "ready")

    def test_recover(self):
        with patch.object(metrics.time, "time", return_value=10):
            for _ in range(3):
                metrics.record(self.root, self.host, "quality")
        with patch.object(metrics.time, "time", return_value=610):
            self.assertEqual(metrics.state(self.root, self.host), "ready")
            metrics.record(self.root, self.host, "accept")
            self.assertEqual(metrics.state(self.root, self.host), "window:1")

    def test_unknown(self):
        metrics.record(self.root, "other.example", "accept")
        self.assertFalse((self.root / "counts.db").exists())
