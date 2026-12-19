"""Identifier-aware term extraction shared by indexing and querying."""

from __future__ import annotations

import re

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

STOPWORDS = frozenset(
    """a an and are as at be by can code do does find for from how i in is it its me of on or
    show tell that the this to was what when where which who why with file files function functions
    implemented implement defined define handled handle happens used use""".split()
)


def split_identifier(ident: str) -> list[str]:
    parts: list[str] = []
    for piece in ident.split("_"):
        parts.extend(p.lower() for p in _CAMEL.findall(piece))
    return [p for p in parts if p]


def index_terms(text: str) -> str:
    """Extra searchable terms: sub-words of camelCase / snake_case identifiers."""
    seen: dict[str, None] = {}
    for ident in _IDENT.findall(text):
        parts = split_identifier(ident)
        if len(parts) > 1:
            for p in parts:
                seen.setdefault(p, None)
    return " ".join(seen)


def query_tokens(query: str) -> list[str]:
    """Identifiers from a user query, with natural-language stopwords removed."""
    out: dict[str, None] = {}
    for ident in _IDENT.findall(query):
        if ident.lower() in STOPWORDS:
            continue
        out.setdefault(ident, None)
    return list(out)


def stem(word: str) -> str:
    """Tiny plural/verb-form stemmer so 'discounts' finds 'discount'."""
    w = word.lower()
    for suffix in ("ing", "ed", "es", "s"):
        if len(w) > len(suffix) + 3 and w.endswith(suffix):
            return w[: -len(suffix)]
    return w
