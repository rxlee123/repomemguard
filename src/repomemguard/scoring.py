"""Deterministic lexical ranking (BM25), confidence decay, and dead-end similarity.

This is used by the offline backend and to re-rank results that come back from
Meko's hybrid search, so both backends produce comparable scores.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .records import HALF_LIFE_DAYS

STOPWORDS = frozenset(
    "a an and are as at be but by for from has have in into is it its of on or that the this to was "
    "were will with we our you your i my me do does did not no so if then than via per"
    # generic verbs/fillers that say nothing about *which* fix was attempted
    " add adding added only just use using make try tried trying result still should would could"
    " time times again also".split()
)

# Map engineering phrasings onto one canonical token, so that "bump the timeout"
# and "increase timeout" register as the same attempted fix.
SYNONYMS = {
    "bump": "increase", "raise": "increase", "raised": "increase", "raising": "increase",
    "increased": "increase", "increasing": "increase", "extend": "increase", "extended": "increase",
    "longer": "increase", "higher": "increase", "more": "increase",
    "retries": "retry", "retrying": "retry", "rerun": "retry", "reruns": "retry", "rerunning": "retry",
    "retried": "retry", "flaky": "flake", "flakiness": "flake", "flake": "flake", "intermittent": "flake",
    "sleep": "wait", "delay": "wait", "waiting": "wait", "timeouts": "timeout", "seconds": "sec",
    "secs": "sec", "s": "sec", "tz": "timezone", "utc": "timezone", "pin": "lock", "pinned": "lock",
    "downgrade": "lock", "upgrade": "upgrade", "disable": "skip", "skipped": "skip", "xfail": "skip",
}

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^a-z0-9]+")


def _stem(tok: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(tok) > len(suf) + 3 and tok.endswith(suf):
            return tok[: -len(suf)]
    return tok


def tokenize(text: str) -> list[str]:
    text = _CAMEL.sub(" ", text or "").lower()
    out = []
    for raw in _SPLIT.split(text):
        if not raw or raw in STOPWORDS:
            continue
        if raw.isdigit():
            continue  # numeric literals ("60" vs "30" seconds) must not decide similarity
        tok = SYNONYMS.get(raw)
        if tok is None:
            tok = _stem(raw)
            tok = SYNONYMS.get(tok, tok)
        if len(tok) >= 2:
            out.append(tok)
    return out


class Bm25:
    """Small BM25 index over an in-memory corpus. The corpus is a list of token lists."""

    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75):
        self.docs = docs
        self.k1, self.b = k1, b
        self.n = len(docs)
        self.avgdl = (sum(len(d) for d in docs) / self.n) if self.n else 0.0
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        self.idf = {t: math.log(1 + (self.n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in docs]

    def idf_of(self, tok: str) -> float:
        # Unseen tokens weigh like a df=1 token: rare, but not more informative than any rare word.
        return self.idf.get(tok, math.log(1 + (self.n - 0.5) / 1.5) if self.n else 1.0)

    def score(self, query: list[str], i: int) -> float:
        tf, dl = self.tf[i], len(self.docs[i])
        s = 0.0
        for t in set(query):
            f = tf.get(t, 0)
            if not f:
                continue
            denom = f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1.0))
            s += self.idf_of(t) * f * (self.k1 + 1) / denom
        return s

    def weighted_coverage(self, query: list[str], i: int) -> float:
        """Share of the query's IDF mass that appears in doc i (0..1)."""
        q = set(query)
        if not q:
            return 0.0
        total = sum(self.idf_of(t) for t in q)
        hit = sum(self.idf_of(t) for t in q if t in self.tf[i])
        return hit / total if total else 0.0


def decayed_confidence(confidence: float, kind: str, age_days: float) -> float:
    half = HALF_LIFE_DAYS.get(kind, 180.0)
    age = max(0.0, age_days)
    return float(confidence) * (0.5 ** (age / half))


def estimate_tokens(text: str) -> int:
    """Rough token count (~4 chars per token), the same heuristic for both sides of a comparison."""
    return max(1, math.ceil(len(text or "") / 4)) if text else 0
