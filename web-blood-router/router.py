"""Narrow, opt-in Markdown fast path. No listener, cloud, redirect or model call."""

import asyncio
import fcntl
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
from functools import lru_cache
from urllib.parse import urlsplit

import urllib3
from agent.web_search_provider import WebSearchProvider
from hermes_constants import get_hermes_home
from tools.context import is_interrupted
from tools.website_policy import check_website_access
from utils.url_safety import is_safe_url

from . import metrics
from .sandbox import isolated

BASE = "firecrawl"
APP = get_hermes_home() / "apps/blood-router"
DIGEST = "f4d067758f9349d96ba23b2f5e7ed0e4d8ec27d97313439eebbefcf288015954"
LIMIT = 2 * 1024 * 1024
SLOT = threading.BoundedSemaphore(2)
LOG = logging.getLogger(__name__)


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
    except Exception:
        pass
    return {"url": url, "error": "Unsafe URL or policy verification failed"}


@lru_cache(maxsize=8)
def pool_for(ip: str, hostname: str) -> urllib3.HTTPSConnectionPool:
    return urllib3.HTTPSConnectionPool(
        str(ip),
        port=443,
        server_hostname=hostname,
        assert_hostname=hostname,
        cert_reqs="CERT_REQUIRED",
    )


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
    with (APP / "sec.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock.seek(0)
        now = time.time()
        if now - float(lock.read() or 0) < 1:
            return False
        lock.seek(0)
        lock.truncate()
        lock.write(str(now))
        lock.flush()
        return True


def download(url):
    target = urlsplit(url)
    if target.scheme != "https" or target.netloc not in metrics.HOSTS:
        raise PermissionError
    agent = "Hermes public documentation reader/1.0"
    if target.hostname == "www.sec.gov":
        agent = sec_identity()
        if not agent or not sec_slot():
            raise PermissionError
    addresses = [
        ipaddress.ip_address(x[4][0])
        for x in socket.getaddrinfo(target.hostname, 443, type=socket.SOCK_STREAM)
    ]
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise PermissionError
    ip = min(addresses, key=lambda addr: addr.version)
    pool = pool_for(str(ip), target.hostname)
    with pool.urlopen(
        "GET",
        target.path,
        headers={
            "Host": target.hostname,
            "Accept-Encoding": "identity",
            "User-Agent": agent,
        },
        preload_content=False,
        redirect=False,
        retries=False,
        timeout=urllib3.Timeout(connect=1.5, read=2.5),
    ) as r:
        if r.status in (401, 403, 429):
            raise PermissionError
        if (
            r.status != 200
            or r.headers.get("Content-Type", "").split(";")[0].lower() != "text/html"
        ):
            return None
        if r.headers.get("Content-Encoding", "identity") != "identity":
            return None
        body = r.read(LIMIT + 1, decode_content=False)
        return body if 0 < len(body) <= LIMIT else None


def native(fields: list[str]) -> str:
    release = json.loads((APP / "active.json").read_text())
    sha = release["sha"]
    if not re.fullmatch("[a-f0-9]{64}", sha):
        raise ValueError("invalid manifest")
    return isolated(APP / ("policy-" + sha), sha, "\n".join(fields).encode())


def convert(body: bytes, url: str) -> str:
    return isolated(APP / "fcb", DIGEST, body, "file", "/page", url)


def words(s: str) -> str:
    return " ".join(re.findall(r"\w+", s.casefold().replace("\\_", "_")))


def quality(html: bytes, md: str, host: str = "") -> str | None:
    from selectolax.lexbor import LexborHTMLParser

    doc = LexborHTMLParser(html.decode("utf8"))
    main = doc.css_first("article, main, [role=main], div.body")
    if host == "github.com":
        main = doc.css_first("article.markdown-body")
    elif host == "en.wikipedia.org":
        main = doc.css_first("#mw-content-text, .mw-parser-output")
    elif host == "www.federalreserve.gov":
        main = doc.css_first("#article")
    elif host == "www.sec.gov":
        main = doc.css_first("body")
    elif host == "www.apple.com":
        main = doc.css_first("article")
    title = doc.css_first("title")
    if main is None or title is None:
        return None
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
    label = " ".join(title.text().split())
    heading = main.css_first("h1")
    if (
        host in {"www.federalreserve.gov", "en.wikipedia.org", "www.sec.gov"}
        and heading is None
    ):
        heading = doc.css_first("h1, h2, .title")
    if host == "www.federalreserve.gov":
        heading = doc.css_first("h2")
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


def attempt(url: str) -> dict | None:
    if not SLOT.acquire(False):
        return None
    try:
        body = download(url)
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
    denied = refusal(url)
    if denied:
        return denied, "refused"
    state = metrics.state(APP, host)
    if native(["route", url, state]) != "try":
        return None, "cooldown" if state.startswith("window:") else "base"
    if is_interrupted():
        return {"url": url, "error": "Interrupted"}, "refused"
    result = attempt(url)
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
            return (await base.extract([url], **kwargs))[0]
        start = time.monotonic()
        try:
            result, event = await asyncio.wait_for(
                asyncio.to_thread(candidate, url, host), timeout=5
            )
        except Exception as exc:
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

    async def extract(self, urls, **kwargs):
        base = self.baseline()
        current = mode()
        if (
            current not in ("on", "shadow")
            or kwargs.get("format") not in (None, "markdown")
            or not any(map(eligible, urls))
        ):
            return await base.extract(urls, **kwargs)
        results = []
        for url in urls:
            if is_interrupted():
                results.append({"url": url, "error": "Interrupted"})
            else:
                results.append(await self.one(base, url, kwargs, current))
        return results
