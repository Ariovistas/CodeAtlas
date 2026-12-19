"""Second-stage reranking with a time budget (plan C012).

The plan proposes a pinned cross-encoder. This build ships a small,
deterministic feature reranker instead (no model download), and keeps the
same contract: it rescores the top 40 fused candidates, stops when its time
budget runs out and returns the remaining candidates in fused order with a
visible label. It can be switched off, and the evaluation lab measures it
against the plain fused ranking rather than assuming it helps.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .terms import split_identifier, stem

RERANK_VERSION = "features-v1"
TOP_N = 40


@dataclass
class Candidate:
    chunk_id: int
    fused: float
    path: str
    label: str
    kind: str
    text: str
    exact: bool


def _terms(text: str) -> set[str]:
    out = set()
    for word in text.replace(".", " ").replace("/", " ").split():
        for part in split_identifier(word) or [word.lower()]:
            if len(part) > 1:
                out.add(stem(part))
    return out


def score(query_terms: set[str], c: Candidate) -> float:
    if not query_terms:
        return c.fused
    label_t = _terms(c.label)
    path_t = _terms(c.path)
    body_t = _terms(c.text[:4000])
    cover_label = len(query_terms & label_t) / len(query_terms)
    cover_path = len(query_terms & path_t) / len(query_terms)
    cover_body = len(query_terms & body_t) / len(query_terms)
    kind_bonus = 0.05 if c.kind in ("function", "method") else 0.0
    doc_penalty = -0.05 if c.path.endswith((".md", ".txt", ".rst")) else 0.0
    return (
        (1.0 if c.exact else 0.0)
        + 0.45 * cover_label
        + 0.15 * cover_path
        + 0.30 * cover_body
        + 8.0 * c.fused
        + kind_bonus
        + doc_penalty
    )


def rerank(query_tokens: list[str], candidates: list[Candidate], budget_ms: float = 150.0) -> tuple[list[Candidate], str]:
    q = set()
    for tok in query_tokens:
        q |= _terms(tok)
    head, tail = candidates[:TOP_N], candidates[TOP_N:]
    deadline = time.monotonic() + budget_ms / 1000.0
    scored: list[tuple[float, int, Candidate]] = []
    for i, c in enumerate(head):
        if time.monotonic() > deadline:
            rest = head[i:]
            ordered = [c for _, _, c in sorted(scored, key=lambda t: (-t[0], t[1]))]
            return ordered + rest + tail, f"rerank {RERANK_VERSION} stopped at its {budget_ms:.0f} ms budget after {i} of {len(head)}; rest in fused order"
        scored.append((score(q, c), i, c))
    ordered = [c for _, _, c in sorted(scored, key=lambda t: (-t[0], t[1]))]
    return ordered + tail, f"rerank {RERANK_VERSION} over top {len(head)}"
