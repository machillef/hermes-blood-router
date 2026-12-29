import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import refresh
from memory_policy import Evidence, MemoryPolicy, Signals, classify, validate
from policy_engine import PolicyEngine
from policy_telemetry import MEMORY, Telemetry
from search_policy import SearchPolicy

SAMPLE = json.dumps(dict(schema_version=1, needs_memory=True, kind="history",
                         lanes=["wiki", "mnimi"], confidence=.9))
ASK = classify("What did we decide about the old build?", owned=True)
GRAY = classify("What about it?", owned=True)


class Policies(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.metrics = Telemetry(self.root)
        self.engine = PolicyEngine(python=True)
        self.policy = MemoryPolicy(self.engine, self.metrics)

    def test_shadow(self):
        lane = ("wiki", "auto")
        shadow = Telemetry(self.root, shadow=True)
        with patch("policy_telemetry.time.time", return_value=100):
            for event in ["accept"] * 9 + ["failure"] * 3:
                self.metrics.record(*lane, event)
        with patch("policy_telemetry.time.time", return_value=699):
            shadow.record(*lane, "accept")
            self.metrics.record(*lane, "shadow")
            self.assertEqual(self.metrics.state(*lane), "window:1:1:1:1:1:0:0:0")
            self.assertEqual(self.policy.route("", ASK).lanes, ("mnimi", "hindsight"))
        with patch("policy_telemetry.time.time", return_value=700):
            self.assertEqual(self.metrics.state(*lane), "ready")
            self.metrics.record(*lane, "accept")
            self.assertEqual(self.metrics.state(*lane), "window:1")
        with closing(sqlite3.connect(self.metrics.path)) as db:
            self.assertEqual(db.execute("SELECT n FROM stats WHERE event='shadow'").fetchone(), (2,))
        self.assertFalse((self.root/"counts.db").exists())

    def test_allowlist(self):
        for i in range(4):
            args = ["wiki", "auto", "accept", 12]
            args[i] = "untrusted"
            with self.assertRaises(ValueError):
                self.metrics.record(*args)
        self.assertNotIn(b"untrusted", self.metrics.path.read_bytes())
        engine = PolicyEngine(Path(__file__), "test")
        with patch("policy_engine.isolated", return_value="none") as run:
            for request in [("route", "https://user@example.org/x", "ready"),
                            ("route", "https://github.com/a/b?query", "ready"),
                            ("route", "https://unknown.example/page", "ready"),
                            ("memory_check", "private request", "wiki", 1, 1, 1, 1, 0, 1, 1),
                            ("search_route", 1, "ready\nraw", "ready"),
                            ("search_check", 3, 1, 0, -1, 0)]:
                with self.assertRaises(ValueError):
                    engine.decide(*request)
            run.assert_not_called()
            MemoryPolicy(engine, self.metrics).route("untrusted", ASK)
            self.assertNotIn(b"untrusted", run.call_args.args[2])
            run.side_effect = ValueError("bad digest")
            with self.assertRaises(ValueError):
                engine.decide("search_route", 1, "ready", "ready")

    def test_anchor(self):
        tie = Mock(return_value=SAMPLE)
        policy = MemoryPolicy(self.engine, self.metrics, tie)
        for q in ["Ideas for a new game?", "Explain this in general", "What is in this code?",
                  "What did we choose for the password?", "OK"]:
            self.assertEqual(policy.route(q, classify(q, owned=True)).value, "none")
        self.assertEqual(policy.route("", classify("What did we select?", owned=False)).value, "none")
        tie.assert_not_called()
        # Personal creative brainstorm or generic personal ask without past/project must go ambiguous, not explicit recall.
        garden = "What are some ideas for my garden?"
        self.assertEqual(self.policy.route(garden, classify(garden, owned=True)).value, "none")
        self.assertEqual(self.engine.decide("memory_route", *vars(classify(garden, owned=True)).values(),
                                            "ready", "ready", "ready").value, "ambiguous")
        opinion = "What do you honestly think of my plan?"
        self.assertEqual(self.policy.route(opinion, classify(opinion, owned=True)).value, "none")
        self.assertEqual(self.engine.decide("memory_route", *vars(classify(opinion, owned=True)).values(),
                                            "ready", "ready", "ready").value, "ambiguous")
        self.assertEqual(self.engine.decide("memory_check", "creative", "wiki", 1, 900, 0, 1, 0, 20, 100).value,
                         "anchor_reject")

    def test_order_and_cooldown(self):
        calls = []
        def tie(q):
            calls.append("tie")
            return SAMPLE
        def fetch(source):
            calls.append(source)
            return []
        for _ in range(3):
            self.metrics.record("wiki", "auto", "failure")
        policy = MemoryPolicy(self.engine, self.metrics, tie)
        self.assertEqual(policy.route("", ASK).lanes, ("mnimi", "hindsight"))
        policy.collect(policy.route("", GRAY), fetch, set())
        self.assertEqual(calls, ["tie", "mnimi"])
        for _ in range(3):
            self.metrics.record("mnimi", "auto", "empty")
        # Legitimate non-matches (empty/weak_score) count in stats without cooling down memory lanes.
        self.assertEqual(policy.route("", ASK).lanes, ("mnimi", "hindsight"))
        for _ in range(3):
            self.metrics.record("mnimi", "auto", "failure")
        self.assertEqual(policy.route("", ASK).lanes, ("hindsight",))

    def test_timeout_cap_allows_subtwo_second_classifier(self):
        self.assertEqual(MemoryPolicy(self.engine, self.metrics, timeout=1.5).timeout, 1.5)
        self.assertEqual(MemoryPolicy(self.engine, self.metrics, timeout=9.0).timeout, 2.0)

    def test_failure_timeout(self):
        def stall(q):
            time.sleep(.4)
            return SAMPLE
        tie = Mock(side_effect=stall)
        start = time.monotonic()
        self.assertEqual(MemoryPolicy(self.engine, self.metrics, tie, .02).route("", GRAY).value, "none")
        self.assertLess(time.monotonic()-start, .25)
        self.assertEqual(MemoryPolicy(self.engine, self.metrics, tie).route("", GRAY).value, "none")
        tie.assert_called_once()
        os.utime(self.root/"tie.pause", (1, 1))
        self.assertEqual(MemoryPolicy(self.engine, self.metrics, lambda _: "bad").route("", GRAY).value, "none")

    def test_schema(self):
        for bad in [dict(schema_version=True), dict(needs_memory=1), dict(kind="none"),
                    dict(lanes=[]), dict(lanes=["wiki", "wiki"]), dict(lanes=["web"]),
                    dict(confidence=float("nan")), dict(confidence=True), dict(extra="")]:
            with self.assertRaises(ValueError):
                validate(json.dumps(json.loads(SAMPLE) | bad))
        with self.assertRaises(ValueError):
            validate('{"schema_version":1,' + SAMPLE[1:])

    def test_combined_budget_and_floor(self):
        items = [
            Evidence("wiki", "off-project", 1000, False, True),
            Evidence("wiki", "old decision", 1000, True, True, True),
            Evidence("mnimi", "m"*3800, 1000, True, True),
            Evidence("hindsight", "weak", 399, True, True),
            Evidence("hindsight", "zero-overlap", 900, True, False),
            Evidence("hindsight", "at floor", 400, True, True),
            Evidence("hindsight", "x"*3800, 900, True, True)]
        def fetch(source):
            return [i for i in items if i.source == source]
        seen = set()
        decision = self.policy.route("", ASK)
        text = self.policy.collect(decision, fetch, seen, cap=15000)
        self.assertLessEqual(len(text), 7500)
        self.assertIn("[historical - verify against current repo] old decision", text)
        self.assertIn("at floor", text)
        self.assertIn("m"*3800, text)
        for absent in ("weak", "off-project", "zero-overlap", "x"*3800):
            self.assertNotIn(absent, text)
        self.assertEqual(len(seen), 3)
        self.assertNotIn("old decision", self.policy.collect(decision, fetch, seen))

    def test_search(self):
        search = SearchPolicy(self.engine, self.metrics)
        good = [{"title": "Python guide"}, {"title": "other"}]
        primary, fallback, base = Mock(return_value=[]), Mock(return_value=good), Mock(return_value=["base"])
        for _ in range(4):
            self.assertEqual(search.search("Python", primary, fallback, base), good)
        self.assertEqual(primary.call_count, 3)
        self.assertEqual(search.check_results("Python", [{"title": "xxx"}]).value, "spam")
        self.assertEqual(search.check_results("otherterm", good).value, "offtopic")
        fallback.side_effect = TimeoutError()
        for _ in range(3):
            self.assertEqual(search.search("Python", primary, fallback, base), ["base"])
        self.assertEqual(search.evaluate_query("Python").value, "base")
        self.assertEqual(search.evaluate_query("token=x").value, "base")
        # Short technical terms (Go, AI, C++) match topical results; single-char queries bypass cleanly.
        self.assertEqual(search.check_results("Go", [{"title": "Go language"}, {"title": "docs"}]).value, "accept")
        self.assertEqual(search.check_results("AI", [{"title": "AI models"}, {"title": "guide"}]).value, "accept")
        self.assertEqual(search.check_results("C++", [{"title": "C++ reference"}, {"title": "book"}]).value, "accept")
        self.assertEqual(search.evaluate_query("x").value, "base")

    def test_qualification(self):
        self.assertEqual(PolicyEngine.qualified(self.root).decide("route", "https://github.com/a/b", "ready").value,
                         "base")
        (self.root/"active.json").write_text(json.dumps(dict(sha="0"*64, source="unapproved")))
        with self.assertRaises(ValueError):
            PolicyEngine.qualified(self.root)
        # Staged runtime qualifies against its own engine/ and approved-source.
        staged = self.root / "staged"
        (staged / "engine").mkdir(parents=True)
        (staged / "engine/main.blood").write_text("namespace engine\n")
        src_hash = refresh.source_id(staged / "engine")
        (staged / "approved-source").write_text(src_hash + "\n")
        sha = "a" * 64
        (staged / ("policy-" + sha)).write_bytes(b"bin")
        (staged / "active.json").write_text(json.dumps(dict(sha=sha, source=src_hash)))
        qualified = PolicyEngine.qualified(staged)
        self.assertEqual(qualified.binary, staged / ("policy-" + sha))
        self.assertEqual(qualified.digest, sha)

    def test_extraction(self):
        engine = PolicyEngine(Path(__file__), "test")
        candidate = Mock(return_value=(["public"]*9, "content"))
        base = Mock(return_value="baseline")
        url = "https://github.com/a/b"
        with patch("policy_engine.isolated", side_effect=["try", "accept", "try", "table"]) as run:
            for unsupported in ("https://example.org/a", "https://example.org/b", "https://github.com/a/b?q=1"):
                self.assertEqual(engine.extract(unsupported, candidate, base, self.metrics), "baseline")
            self.assertEqual(self.metrics.state("web_extract", "direct"), "ready")
            self.assertEqual(engine.extract(url, candidate, base, self.metrics), "content")
            self.assertEqual(engine.extract(url, candidate, base, self.metrics), "baseline")
            self.assertEqual(run.call_count, 4)
        self.assertEqual(self.metrics.state("web_extract", "direct"), "window:1:0")

    def test_native_contract(self):
        if "POLICY_BINARY" not in os.environ:
            self.skipTest("set POLICY_BINARY after release build")
        binary = Path(os.environ["POLICY_BINARY"])
        engine = PolicyEngine(binary, refresh.digest(binary))
        refresh.verify(binary, engine.digest)
        for signals in [ASK, GRAY, Signals(True, False, False, False, 0, False, False, True, False, True, 4)]:
            for states in [("ready",)*3, ("window:0:0:0", "ready", "cooldown"), ("ready", "cooldown", "ready")]:
                payload = ("memory_route", *vars(signals).values(), *states)
                self.assertEqual(engine.decide(*payload).value, self.engine.decide(*payload).value)
        for source in MEMORY:
            for n in (399, 400, 1000):
                payload = ("memory_check", "history", source, 1, n, 400, 1, 0, 300, 400)
                self.assertEqual(engine.decide(*payload).value, self.engine.decide(*payload).value)
