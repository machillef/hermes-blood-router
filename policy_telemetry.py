"""Bounded aggregate evidence for opt-in policies. Never open the plugin database."""
import sqlite3
import time
from contextlib import closing

MEMORY = ("wiki", "mnimi", "hindsight")
LANES = {"web_extract": {"direct"}, "web_search": {"primary", "fallback"},
         **{source: {"auto"} for source in MEMORY}, "none": {"gate", "tiebreaker"}}
OUTCOMES = {"accept", "failure", "empty", "spam", "offtopic", "quality", "weak_score",
            "anchor_reject", "bleed_reject", "stale_downgrade"}
EVENTS = OUTCOMES | {"base", "cooldown", "shadow", "abstain", "over_budget", "routed"}


class Telemetry:
    def __init__(self, directory, shadow=False):
        self.path = directory / "policy-telemetry.db"
        self.shadow = shadow
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=.04)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS stats(policy,lane,event,n,ms,PRIMARY KEY(policy,lane,event));
                CREATE TABLE IF NOT EXISTS samples(policy,lane,bits,updated,PRIMARY KEY(policy,lane));
            """)

    def record(self, policy, lane, event, ms=0):
        if (any(type(v) is not str for v in (policy, lane, event))
                or lane not in LANES.get(policy, ()) or event not in EVENTS
                or type(ms) is not int or not 0 <= ms <= 3_600_000):
            raise ValueError("invalid policy metric")
        if self.shadow:
            event = "shadow"
        try:
            with closing(sqlite3.connect(self.path, timeout=.04)) as db, db:
                db.execute("""INSERT INTO stats VALUES(?,?,?,1,?) ON CONFLICT DO UPDATE SET
                              n=n+1,ms=ms+excluded.ms""", (policy, lane, event, ms))
                if event in OUTCOMES and policy != "none":
                    if policy in MEMORY and event not in ("accept", "stale_downgrade", "failure"):
                        return
                    bit = "1" if event in ("accept", "stale_downgrade") else "0"
                    db.execute("""INSERT INTO samples VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET
                        bits=substr((CASE WHEN excluded.updated-updated BETWEEN 0 AND 599
                        THEN bits ELSE '' END) || excluded.bits,-8),updated=excluded.updated""",
                               (policy, lane, bit, int(time.time())))
        except sqlite3.Error:
            pass

    def state(self, policy, lane):
        if lane not in LANES.get(policy, ()):
            raise ValueError("invalid lane")
        try:
            with closing(sqlite3.connect(self.path, timeout=.04)) as db:
                row = db.execute("SELECT bits,updated FROM samples WHERE policy=? AND lane=?",
                                 (policy, lane)).fetchone()
                if row and 0 <= time.time() - row[1] < 600:
                    return "window:" + ":".join(row[0])
        except sqlite3.Error:
            pass
        return "ready"
