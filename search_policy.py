"""Opt-in search adapter. Providers receive the query, the policy only counts."""
import re
import time

from policy_engine import healthy


class SearchPolicy:
    def __init__(self, engine, telemetry):
        self.engine = engine
        self.metrics = telemetry

    def evaluate_query(self, query):
        eligible = bool(query.strip()) and len(query) <= 512 and not re.search(
            r"(?i)https?://|password|bearer|api.?key|secret|token\s*[:=]|[\r\n]", query)
        return self.engine.decide("search_route", eligible,
                                  self.metrics.state("web_search", "primary"),
                                  self.metrics.state("web_search", "fallback"))

    def check_results(self, query, results, minimum=2, min_on_topic=1):
        terms = set(re.findall(r"\w{3,}", query.casefold()))
        texts = [(r.get("title", "") + " " + r.get("snippet", "")).casefold() for r in results]
        spam = any(re.search(r"\b(?:porn|xxx|adult videos)\b", t) for t in texts)
        hits = sum(bool(terms.intersection(re.findall(r"\w+", t))) for t in texts)
        return self.engine.decide("search_check", len(results), minimum, spam, hits, min_on_topic)

    def search(self, query, primary, fallback, base):
        lane = self.evaluate_query(query).value
        for name, provider in (("primary", primary), ("fallback", fallback)):
            if lane == "base" or (lane == "fallback" and name == "primary"):
                continue
            if not healthy(self.metrics.state("web_search", name)):
                continue
            start = time.monotonic()
            try:
                results = list(provider(query))
                event = self.check_results(query, results).value
            except Exception:
                event = "failure"
            self.metrics.record("web_search", name, event, round((time.monotonic()-start)*1000))
            if event == "accept" and self.metrics.shadow:
                return base(query)
            if event == "accept":
                return results
        return base(query)
