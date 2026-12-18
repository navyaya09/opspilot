"""Runbook retrieval with a small, dependency-free BM25 index over markdown files."""

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_TOKEN = re.compile(r"[a-z0-9_]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "if", "in", "is",
    "it", "of", "on", "or", "that", "the", "this", "to", "was", "were", "when", "with",
    # HTTP verbs from request logs say nothing about the cause, but "get" matches "kubectl get".
    "get", "post", "put", "patch", "delete", "head",
}  # fmt: skip


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]


@dataclass(frozen=True)
class Runbook:
    name: str  # file name, e.g. "database-unavailable.md"
    title: str
    text: str


class RunbookIndex:
    def __init__(self, runbooks: list[Runbook], k1: float = 1.5, b: float = 0.75) -> None:
        self.runbooks = runbooks
        self.k1, self.b = k1, b
        self.term_freqs = [Counter(tokenize(rb.title + " " + rb.text)) for rb in runbooks]
        self.lengths = [sum(tf.values()) for tf in self.term_freqs]
        self.avg_length = sum(self.lengths) / len(self.lengths) if runbooks else 0
        doc_freq = Counter(term for tf in self.term_freqs for term in tf)
        n = len(runbooks)
        self.idf = {t: math.log(1 + (n - df + 0.5) / (df + 0.5)) for t, df in doc_freq.items()}

    @classmethod
    def from_directory(cls, path: Path) -> "RunbookIndex":
        runbooks = []
        for file in sorted(path.glob("*.md")):
            text = file.read_text()
            title = next((l.lstrip("# ").strip() for l in text.splitlines() if l.startswith("#")), file.stem)
            runbooks.append(Runbook(name=file.name, title=title, text=text))
        return cls(runbooks)

    def score(self, query: dict[str, float] | list[str], i: int) -> float:
        """BM25 score of runbook i. `query` maps each distinct term to its weight (a plain list of
        terms counts each distinct term once, with weight 1)."""
        weights = query if isinstance(query, dict) else dict.fromkeys(query, 1.0)
        tf, length = self.term_freqs[i], self.lengths[i]
        total = 0.0
        for term, weight in weights.items():
            if term not in tf:
                continue
            f = tf[term]
            norm = f + self.k1 * (1 - self.b + self.b * length / self.avg_length)
            total += weight * self.idf[term] * f * (self.k1 + 1) / norm
        return total

    def search(self, query: str | list[tuple[str, float]], top_k: int = 2) -> list[tuple[Runbook, float]]:
        """Rank runbooks for a query string, or for weighted query fields [(text, weight), ...].

        Each distinct query term counts once, with the highest weight of the fields it appears
        in. Repetition in the evidence (twenty "Container started" events) must not outvote a
        single strong signal such as the alert name or an exception type.
        """
        fields = [(query, 1.0)] if isinstance(query, str) else query
        weights: dict[str, float] = {}
        for text, weight in fields:
            for term in tokenize(text):
                weights[term] = max(weights.get(term, 0.0), weight)
        scored = [(rb, self.score(weights, i)) for i, rb in enumerate(self.runbooks)]
        scored = [(rb, s) for rb, s in scored if s > 0]
        return sorted(scored, key=lambda pair: pair[1], reverse=True)[:top_k]
