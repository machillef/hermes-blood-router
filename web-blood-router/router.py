"""Narrow, opt-in Markdown fast path. No listener, cloud, redirect or model call."""

import asyncio
import fcntl
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit

from agent.web_search_provider import WebSearchProvider
from hermes_constants import get_hermes_home
from tools.context import is_interrupted
from tools.website_policy import check_website_access
from utils.url_safety import is_safe_url

from . import metrics
from .fetch import bounded_fetch
from .sandbox import isolated

BASE = "firecrawl"
APP = get_hermes_home() / "apps/blood-router"
DIGEST = "f4d067758f9349d96ba23b2f5e7ed0e4d8ec27d97313439eebbefcf288015954"
DOWNLOAD_SECONDS = 4.0
SLOT = threading.BoundedSemaphore(2)
LOG = logging.getLogger(__name__)


def runtime():
    # Named profiles own metrics and fallback settings; share only qualified artifacts.
    shared = APP / "runtime"
    return shared if shared.is_symlink() else APP


def mode():
    try:
        return (APP / "mode").read_text().strip()
    except (OSError, UnicodeError):
        return "off"


def refusal(url):
    try:
        rule = check_website_access(url)
        if rule is not None:
            return {
                "url": url,
                "error": rule.get("message") or "Blocked by website policy",
                "blocked_by_policy": {
                    k: rule.get(k) for k in ("host", "rule", "source")
                },
            }
        if is_safe_url(url):
            return None
    except Exception as exc:  # noqa: BLE001 - policy errors must fail closed
        LOG.debug("Policy unavailable: %s", type(exc).__name__)
    return {"url": url, "error": "Unsafe URL or policy verification failed"}


def sec_identity():
    value = os.getenv("BLOOD_ROUTER_SEC_AGENT", "")
    return (
        value
        if re.fullmatch(
            r"[ -~]{2,90} [\w.+-]+@[\w.-]+\.[a-zA-Z]{2,24}", value, re.ASCII
        )
        else None
    )


def sec_slot():
    # Bound direct EDGAR requests across workers on this installation.
    with (runtime() / "sec.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        lock.seek(0)
        now = time.time()
        if now - float(lock.read() or 0) < 1:
            return False
        lock.seek(0)
        lock.truncate()
        lock.write(str(now))
        lock.flush()
        return True


def download(url, deadline: float):
    target = urlsplit(url)
    if target.scheme != "https" or target.netloc not in metrics.HOSTS:
        raise PermissionError
    agent = "Hermes public documentation reader/1.0"
    if target.hostname == "www.sec.gov":
        agent = sec_identity()
        if not agent or not sec_slot():
            raise PermissionError
    return bounded_fetch(url, agent, deadline)


def native(fields: list[str]) -> str:
    release = json.loads((runtime() / "active.json").read_text())
    sha = release["sha"]
    if not re.fullmatch("[a-f0-9]{64}", sha):
        raise ValueError("invalid manifest")
    return isolated(runtime() / ("policy-" + sha), sha, "\n".join(fields).encode())


def convert(body: bytes, url: str) -> str:
    return isolated(runtime() / "fcb", DIGEST, body, "file", "/page", url)


def words(s: str) -> str:
    return " ".join(re.findall(r"\w+", s.casefold().replace("\\_", "_")))


def clean_source(main, host: str) -> None:
    if host in {"www.apple.com", "www.federalreserve.gov", "en.wikipedia.org"}:
        for node in main.css("style, script, noscript, template, nav"):
            node.decompose()
    if host == "en.wikipedia.org":
        for node in main.css(".navbox"):
            node.decompose()
    if host == "www.federalreserve.gov":
        for node in main.css("p"):
            if node.text().strip().startswith("For media inquiries, please email"):
                node.decompose()


def source_heading(doc, main, host: str):
    heading = main.css_first("h1")
    if (
        host in {"www.federalreserve.gov", "en.wikipedia.org", "www.sec.gov"}
        and heading is None
    ):
        heading = doc.css_first("h1, h2, .title")
    if host == "www.federalreserve.gov":
        heading = doc.css_first("h2")
    return heading


def quality(html: bytes, md: str, host: str = "") -> str | None:
    from selectolax.lexbor import LexborHTMLParser

    doc = LexborHTMLParser(html.decode("utf8"))
    selector = {
        "github.com": "article.markdown-body",
        "en.wikipedia.org": "#mw-content-text, .mw-parser-output",
        "www.federalreserve.gov": "#article",
        "www.sec.gov": "body",
        "www.apple.com": "article",
    }.get(host, "article, main, [role=main], div.body")
    main = doc.css_first(selector)
    title = doc.css_first("title")
    if main is None or title is None:
        return None
    clean_source(main, host)
    label = " ".join(title.text().split())
    heading = source_heading(doc, main, host)
    raw = " ".join(md.splitlines())
    fields = [
        "check",
        label,
        words(heading.text()) if heading else "",
        raw,
        raw[:1200].casefold(),
        words(main.text(separator=" ")),
        words(re.sub(r"\[([^\]\n]+)\]\([^\n)]*\)", r"\1", md)),
        "\t".join(words(p.text(separator=" ")) for p in main.css("p")),
        "\t".join(words(row.text(separator=" ")) for row in main.css("table tr")),
        "\t".join(
            words(re.sub(r"\[([^\]\n]+)\]\([^\n)]*\)", r"\1", line))
            for line in md.splitlines()
            if "|" in line
        ),
    ]
    return label if native(fields) == "accept" else None


def eligible(url: str) -> str | None:
    # Credential/host boundary before native dispatch. No raw user URLs in argv or metrics.
    if len(url) > 400 or not re.fullmatch(r"https://[a-z.-]+/[a-zA-Z0-9_./-]+", url):
        return None
    host = urlsplit(url).netloc
    if host not in metrics.HOSTS or ".." in url or "/./" in url or "//" in url[8:]:
        return None
    path = urlsplit(url).path
    patterns = {
        "www.theguardian.com": r"/(business|society)/20[0-9]{2}/[a-z]{3}/[0-9]{2}/[a-z0-9-]+",
        "github.com": r"/[A-Za-z0-9-]+/[\w.-]+",
        "en.wikipedia.org": r"/wiki/[A-Za-z0-9_-]+",
        "www.apple.com": r"/newsroom/20\d\d/\d\d/[a-z0-9-]+/",
        "www.federalreserve.gov": r"/newsevents/pressreleases/[a-z]+\d{8}[a-z]?\.htm",
        "www.sec.gov": r"/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.htm",
    }
    if host in patterns and not re.fullmatch(patterns[host], path):
        return None
    if host == "www.sec.gov" and not sec_identity():
        return None
    return host


def attempt(url: str, deadline: float) -> dict | None:
    if not SLOT.acquire(False):
        return None
    try:
        body = download(url, deadline)
        if not body:
            return None
        # Newsroom puts substantive forward-looking statements in an aside.
        source = body
        if urlsplit(url).hostname == "www.apple.com":
            source = re.sub(rb"<(/?)aside(?=[ >])", rb"<\1section", body)
        md = convert(source, url)
        title = quality(body, md, urlsplit(url).hostname)
        if not title:
            return None
        return {
            "url": url,
            "title": title,
            "content": md,
            "raw_content": md,
            "metadata": {
                "sourceURL": url,
                "url": url,
                "statusCode": 200,
                "title": title,
                "extractor": "blood-offline",
            },
        }
    except PermissionError:
        return {"url": url, "error": "Public documentation request refused"}
    finally:
        SLOT.release()


def candidate(url: str, host: str) -> tuple[dict | None, str]:
    deadline = time.monotonic() + DOWNLOAD_SECONDS
    denied = refusal(url)
    if denied:
        return denied, "refused"
    state = metrics.state(APP, host)
    if native(["route", url, state]) != "try":
        return None, "cooldown" if state.startswith("window:") else "base"
    if is_interrupted():
        return {"url": url, "error": "Interrupted"}, "refused"
    result = attempt(url, deadline)
    if not result:
        return None, "quality"
    return result, ("refused" if result.get("error") else "accept")


class BloodRouter(WebSearchProvider):
    name = "blood-router"
    display_name = "Blood docs / layered Firecrawl"

    def baseline(self):
        from agent.web_search_registry import get_provider

        try:
            name = (APP / "fallback-provider").read_text().strip()
        except FileNotFoundError:
            name = BASE
        if not re.fullmatch(r"[a-z0-9_-]{1,80}", name) or name == self.name:
            raise ValueError("invalid fallback provider")
        return get_provider(name)

    def supports_search(self):
        return False

    def supports_extract(self):
        return True

    def is_available(self):
        base = self.baseline()
        return bool(base and base.is_available())

    async def one(self, base, url, kwargs, current):
        host = eligible(url)
        if not host:
            return (await self.bypass(base, [url], kwargs))[0]
        start = time.monotonic()
        try:
            result, event = await asyncio.wait_for(
                asyncio.to_thread(candidate, url, host), timeout=5
            )
        except Exception as exc:  # noqa: BLE001 - provider boundary
            LOG.debug("Blood unavailable: %s", type(exc).__name__)
            result, event = None, "failure"
        if event == "accept" and (current != "on" or mode() != "on"):
            result, event = None, "shadow"
        await asyncio.to_thread(
            metrics.record, APP, host, event, round((time.monotonic() - start) * 1000)
        )
        if is_interrupted():
            return {"url": url, "error": "Interrupted"}
        if result is not None:
            return result
        start = time.monotonic()
        result = (await base.extract([url], **kwargs))[0]
        status = "fallback" if event in ("quality", "failure") else "base"
        if result.get("error"):
            status += "_error"
        if status != "base":
            await asyncio.to_thread(
                metrics.record,
                APP,
                host,
                status,
                round((time.monotonic() - start) * 1000),
            )
        return result

    async def bypass(self, base, urls, kwargs):
        for _ in urls:
            await asyncio.to_thread(metrics.record, APP, "other", "bypass")
        return await base.extract(urls, **kwargs)

    async def extract(self, urls, **kwargs):
        base = self.baseline()
        current = mode()
        if (
            current not in ("on", "shadow")
            or kwargs.get("format") not in (None, "markdown")
            or not any(map(eligible, urls))
        ):
            return await self.bypass(base, urls, kwargs)
        results = []
        for url in urls:
            if is_interrupted():
                results.append({"url": url, "error": "Interrupted"})
            else:
                results.append(await self.one(base, url, kwargs, current))
        return results
