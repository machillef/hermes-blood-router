import fcntl
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from agent.web_search_registry import get_provider
from hermes_cli.plugins import _ensure_plugins_discovered

_ensure_plugins_discovered()
router = get_provider("blood-router")
r = sys.modules[type(router).__module__]
u = "https://docs.python.org/3/library/typing.html"


class SecContention(unittest.IsolatedAsyncioTestCase):
    async def test_busy_lock_refuses_without_fetch_or_fallback(self):
        url = "https://www.sec.gov/Archives/edgar/data/1/000000000000000001/test.htm"
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(r, "APP", Path(temp)))
        self.enterContext(
            patch.dict(
                os.environ, BLOOD_ROUTER_SEC_AGENT="Research contact@example.org"
            )
        )
        self.enterContext(patch.object(r, "mode", return_value="on"))
        self.enterContext(patch.object(r, "refusal", return_value=None))
        self.enterContext(patch.object(r, "native", return_value="try"))
        fetch = self.enterContext(patch.object(r, "bounded_fetch"))
        base = AsyncMock()
        base.extract.return_value = [{"url": url, "content": "baseline"}]
        self.enterContext(patch.object(router, "baseline", return_value=base))
        with (Path(temp) / "sec.lock").open("a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = (await router.extract([url]))[0]
        base.extract.assert_not_called()
        fetch.assert_not_called()
        self.assertIn("refused", result["error"])
        self.assertTrue(r.sec_slot())
        self.assertFalse(r.sec_slot())


class Routing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(r.metrics, "record"))
        self.enterContext(patch.object(r.metrics, "state", return_value="ready"))
        self.base = AsyncMock()
        self.base.extract.side_effect = lambda urls, **kw: [
            {"url": url, "content": "baseline"} for url in urls
        ]
        for name, val in [
            ("mode", "on"),
            ("refusal", None),
            ("attempt", {"url": u, "content": "candidate"}),
            ("is_interrupted", False),
        ]:
            f = patch.object(r, name, return_value=val)
            setattr(self, name, f.start())
            self.addCleanup(f.stop)
        f = patch.object(router, "baseline", return_value=self.base)
        f.start()
        self.addCleanup(f.stop)

    async def test_mixed(self):
        a = [
            u,
            "https://www.apple.com/newsroom/",
            u + "?id=1",
            u + "#a",
            "https://example.com/x.pdf",
            u,
        ]
        z = await router.extract(a)
        self.assertEqual([x["url"] for x in z], a)
        self.assertEqual(self.attempt.call_count, 2)

    async def test_bypass_accounting(self):
        other = "https://example.org/page?private=1"
        await router.extract([other, other])
        await router.extract([other, u])
        calls = r.metrics.record.call_args_list
        self.assertEqual(sum(c.args[2] == "bypass" for c in calls), 3)
        self.assertNotIn("example.org", repr(calls))
        self.assertEqual(self.attempt.call_count, 1)

    async def test_policy(self):
        self.refusal.return_value = {
            "url": u,
            "error": "blocked",
            "blocked_by_policy": {"host": "docs.python.org"},
        }
        self.assertIn("blocked_by_policy", (await router.extract([u]))[0])
        self.base.extract.assert_not_called()
        self.attempt.assert_not_called()

    async def test_interrupt(self):
        self.is_interrupted.return_value = True
        self.assertEqual((await router.extract([u]))[0]["error"], "Interrupted")
        self.base.extract.assert_not_called()
        self.attempt.assert_not_called()

    async def test_shadow(self):
        self.mode.return_value = "shadow"
        self.assertEqual((await router.extract([u]))[0]["content"], "baseline")
        self.attempt.assert_called_once()

    async def test_html(self):
        await router.extract([u], format="html")
        self.attempt.assert_not_called()

    async def test_failure(self):
        self.attempt.return_value = None
        self.assertEqual((await router.extract([u]))[0]["content"], "baseline")

    async def test_off(self):
        self.mode.return_value = "off"
        self.assertEqual((await router.extract([u]))[0]["content"], "baseline")
        self.attempt.assert_not_called()

    async def test_missing_table(self):
        para = "one two three four five six seven eight nine ten eleven twelve " * 20
        html = (
            "<title>demo</title><main><h1>x</h1>"
            + ("<p>" + para + "</p>") * 3
            + "<table><tr><td>revenue</td><td>12345</td></tr></table></main>"
        ).encode()
        self.assertIsNone(r.quality(html, para * 3))
        self.assertEqual(r.quality(html, para * 3 + "\n| revenue | 12345 |"), "demo")

    def test_guardian(self):
        prefix = "https://www.theguardian.com/business/"
        self.assertIsNone(r.eligible(prefix + "housingmarket"))
        self.assertEqual(r.eligible(prefix + "2026/dec/25/news"), "www.theguardian.com")

    def test_scope(self):
        for u in [
            "https://github.com/python/cpython/issues",
            "https://github.com.evil.example/python/cpython",
            "https://github.com/a/b?token=1",
            "https://en.wikipedia.org/wiki/Special:Login",
        ]:
            self.assertIsNone(r.eligible(u))
        with patch.dict(os.environ, BLOOD_ROUTER_SEC_AGENT=""):
            self.assertIsNone(
                r.eligible(
                    "https://www.sec.gov/Archives/edgar/data/1/000000000000000001/test.htm"
                )
            )
        with patch.dict(
            os.environ, BLOOD_ROUTER_SEC_AGENT="Research contact@example.org"
        ):
            self.assertEqual(
                r.eligible(
                    "https://www.sec.gov/Archives/edgar/data/1/000000000000000001/test.htm"
                ),
                "www.sec.gov",
            )

    async def test_adaptive(self):
        r.metrics.state.return_value = "window:1:0:1:0:0"
        self.assertEqual((await router.extract([u]))[0]["content"], "baseline")
        self.attempt.assert_not_called()
        r.metrics.state.return_value = "ready"
        self.assertEqual((await router.extract([u]))[0]["content"], "candidate")

    async def test_digest(self):
        with patch.object(r, "DIGEST", "wrong"), self.assertRaises(ValueError):
            r.convert(b"example", u)


if __name__ == "__main__":
    unittest.main()
