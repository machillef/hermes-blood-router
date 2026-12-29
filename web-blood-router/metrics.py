"""Fixed-cardinality aggregate counters. No page identifiers or response content."""

import os
import sqlite3
import threading
import time
from contextlib import closing
from functools import lru_cache
from pathlib import Path

HOSTS = {
    "www.theguardian.com",
    "www.gov.uk",
    "www.bankofengland.co.uk",
    "www.gilead.com",
    "www.biospace.com",
    "ir.veratx.com",
    "www.stocktargetadvisor.com",
    "github.com",
    "en.wikipedia.org",
    "www.apple.com",
    "www.federalreserve.gov",
    "www.sec.gov",
    "docs.python.org",
    "kubernetes.io",
    "doc.rust-lang.org",
}
EVENTS = {
    "bypass",
    "base",
    "accept",
    "quality",
    "failure",
    "cooldown",
    "refused",
    "shadow",
    "fallback",
    "fallback_error",
    "base_error",
}


_lock = threading.Lock()


@lru_cache(maxsize=1)
def writer(root: Path, pid: int) -> sqlite3.Connection:
    # One connection per process. Serialize writes, keep checkpoints small.
    db = sqlite3.connect(root / "counts.db", timeout=0.04, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA wal_autocheckpoint=8")
    db.execute("PRAGMA journal_size_limit=65536")
    db.execute("PRAGMA max_page_count=32")
    return db


def record(root: Path, host: str, event: str, ms: int = 0) -> None:
    if event == "bypass":
        host = "other"
    elif host not in HOSTS or event not in EVENTS:
        return
    now = int(time.time())
    try:
        with _lock, writer(root, os.getpid()) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS stats(host,event,n,ms,PRIMARY KEY(host,event))"
            )

            db.execute(
                "INSERT INTO stats VALUES(?,?,1,?) ON CONFLICT(host,event) DO UPDATE SET n=n+1,ms=ms+excluded.ms",
                (host, event, ms),
            )
            if event not in {"accept", "shadow", "failure", "quality", "refused"}:
                return
            db.execute(
                "CREATE TABLE IF NOT EXISTS samples(host TEXT PRIMARY KEY, bits TEXT, updated INTEGER)"
            )
            bit = "1" if event in {"accept", "shadow"} else "0"
            db.execute(
                """INSERT INTO samples VALUES(?,?,?) ON CONFLICT(host) DO UPDATE SET
                bits=substr((CASE WHEN excluded.updated-updated >= 600 THEN '' ELSE bits END) || excluded.bits,-8),
                updated=excluded.updated""",
                (host, bit, now),
            )
    except sqlite3.Error:
        return


def state(root: Path, host: str) -> str:
    try:
        with closing(
            sqlite3.connect(f"file:{root}/counts.db?mode=ro", uri=True, timeout=0.04)
        ) as db:
            row = db.execute(
                "SELECT bits,updated FROM samples WHERE host=?", (host,)
            ).fetchone()
            if row and 0 <= time.time() - row[1] < 600:
                return "window:" + ":".join(row[0])
    except sqlite3.Error:
        pass
    return "ready"
