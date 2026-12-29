"""Fixed wire contract for the offline policy. No queries enter the binary."""
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from refresh import isolated, source_id
from metrics import HOSTS

ROUTES = {"none", "ambiguous", "wiki", "wiki+mnimi", "wiki+hindsight",
          "mnimi+hindsight", "wiki+mnimi+hindsight"}
# b = bit, n = unsigned integer, s = rolling state. Only legacy extraction
# accepts public content fields, already normalized by the caller.
OPS = {
    "route": ("us", {"try", "base"}),
    "check": ("t"*9, {"structure", "challenge", "coverage", "anchors", "table", "accept"}),
    "search_route": ("bss", {"primary", "fallback", "base"}),
    "search_check": ("nnbnn", {"accept", "spam", "empty", "offtopic"}),
    "memory_route": ("bbbbnbbbbbnsss", ROUTES),
    "memory_check": ("klbnnbbnn", {"accept", "anchor_reject", "stale_downgrade",
                                  "weak_score", "bleed_reject", "over_budget"}),
}
PATTERN = {
    "b": "[01]", "n": r"0|[1-9][0-9]{0,8}", "s": "ready|cooldown|window(?::[01]){1,8}",
    "l": "wiki|mnimi|hindsight", "k": "none|general|creative|history|incident|fact|setting",
    "u": r"https://[a-z.-]+/[A-Za-z0-9_./-]{1,400}", "t": r"[^\r\n]*",
}


@dataclass(frozen=True)
class PolicyDecision:
    value: str
    backend: str
    lanes: tuple = ()
    kind: str = "none"


def healthy(state):
    if state == "ready":
        return True
    bits = state.split(":")[1:]
    return (1 <= len(bits) <= 8 and bits[-3:] != ["0"]*3
            and (len(bits) < 5 or bits.count("0")*2 < len(bits)))


def fallback(op, p):
    # No Python converter qualification. Delegate extraction to the baseline.
    if op == "route":
        return "base"
    if op == "check":
        return "structure"
    if op == "search_route":
        return ("base" if not p[0] else "primary" if healthy(p[1])
                else "fallback" if healthy(p[2]) else "base")
    if op == "search_check":
        n, minimum, spam, hits, needed = p
        return "spam" if spam else "empty" if not n or n < minimum else "offtopic" if hits < needed else "accept"
    if op == "memory_check":
        kind, source, match, score, floor, overlap, conflict, size, cap = p
        if kind in ("general", "creative", "none"):
            return "anchor_reject"
        if not match:
            return "bleed_reject"
        if score < floor or not overlap:
            return "weak_score"
        if size > min(7500, cap):
            return "over_budget"
        return "stale_downgrade" if conflict else "accept"
    owned, secret, trivial, filing, names, past, personal, ask, current, creative, stems, w, m, h = p
    if (not owned or secret or trivial or (filing and not ask)
            or (not past and not personal and (current or (creative and not names)))):
        return "none"
    if creative and not past:
        return "ambiguous"
    if not ((past and stems >= 3) or (names and (ask or past)) or (personal and (names or past))):
        return "ambiguous" if names or past or personal or (ask and stems < 3) else "none"
    if not healthy(w):
        return "mnimi+hindsight" if healthy(m) or healthy(h) else "none"
    return "wiki" + ("+mnimi" if healthy(m) else "") + ("+hindsight" if healthy(h) else "")


class PolicyEngine:
    def __init__(self, binary=None, digest=None, *, python=False):
        self.binary = None if python else binary
        self.digest = digest

    @classmethod
    def qualified(cls, root):
        manifest = root / "active.json"
        if not manifest.is_file():
            return cls()
        data = json.loads(manifest.read_text())
        sha = data["sha"]
        src_dir = root / "engine"
        expected_src = source_id(src_dir) if src_dir.is_dir() else source_id()
        approved_file = root / "approved-source"
        if not approved_file.is_file():
            approved_file = Path(__file__).with_name("approved-source")
        if (not re.fullmatch("[a-f0-9]{64}", sha) or data["source"] != expected_src
                or data["source"] != approved_file.read_text().strip()):
            raise ValueError("unqualified policy")
        return cls(root / ("policy-" + sha), sha)

    def decide(self, op, *values):
        schema, allowed = OPS[op]
        if len(schema) != len(values):
            raise ValueError("arity")
        fields = []
        for code, v in zip(schema, values):
            if type(v) not in (int, str, bool):
                raise ValueError("type")
            text = str(int(v)) if type(v) is bool else str(v)
            if not re.fullmatch(PATTERN[code], text):
                raise ValueError("invalid policy field")
            if code == "u" and (urlsplit(text).netloc not in HOSTS or len(text) > 400
                                or ".." in text or "/./" in text or "//" in text[8:]):
                raise ValueError("invalid policy field")
            fields.append(text)
        if self.binary is None or not self.binary.is_file():
            args = [int(v) if k in "bn" else v for k, v in zip(schema, fields)]
            return PolicyDecision(fallback(op, args), "python")
        value = isolated(self.binary, self.digest, "\n".join([op, *fields]).encode())
        if value not in allowed:
            raise ValueError("unknown decision")
        return PolicyDecision(value, "blood")

    @staticmethod
    def _extract_eligible(url):
        return (type(url) is str and len(url) <= 400
                and bool(re.fullmatch(PATTERN["u"], url))
                and urlsplit(url).netloc in HOSTS
                and ".." not in url and "/./" not in url and "//" not in url[8:])

    def extract(self, url, candidate, base, telemetry):
        """Opt-in adapter. Candidate supplies public DOM check fields and content."""
        if not self._extract_eligible(url):
            telemetry.record("web_extract", "direct", "base")
            return base(url)
        start = time.monotonic()
        event = "base"
        try:
            if self.decide("route", url, telemetry.state("web_extract", "direct")).value == "try":
                fields, content = candidate(url)
                event = "accept" if self.decide("check", *fields).value == "accept" else "quality"
        except Exception:
            event = "failure"
        telemetry.record("web_extract", "direct", event, round((time.monotonic()-start)*1000))
        return content if event == "accept" and not telemetry.shadow else base(url)
