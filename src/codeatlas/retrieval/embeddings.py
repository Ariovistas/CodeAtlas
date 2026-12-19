"""Dense lane: local embeddings, a model manifest and exact cosine search (plan C011).

Two embedding profiles:

hash-v1 (default, built in)
    A deterministic feature-hashing embedder. Each identifier is split into
    sub-words (camelCase / snake_case), lightly stemmed and expanded with a
    small table of programming synonyms (remove ~ delete, login ~ authenticate,
    ...), plus character trigrams. Features are hashed into 384 signed buckets,
    TF-weighted and L2-normalised. No model download and fully reproducible,
    but it captures sub-word and synonym overlap, not deep meaning.

ollama:<model>
    Any local Ollama embedding model (for example `nomic-embed-text`). Opt-in.

Every vector is stored with the profile name. The profile's model, dimension
and version are recorded once in `embedding_profiles`; a query embedded with
a different model, dimension or version is rejected instead of being compared
against incompatible vectors, and search falls back to the lexical lanes with a
visible label. Search is an exact cosine scan filtered by snapshot first, so
deleted or stale snapshots can never return vectors.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import urllib.error
import urllib.request
from typing import Protocol

import numpy as np

from .terms import split_identifier, stem

HASH_DIM = 384
HASH_VERSION = "hash-v1.0"
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Small, hand-written synonym groups for code vocabulary. Each word maps to a
# shared concept feature, which is what lets "remove a user" reach `delete_account`.
_SYNONYM_GROUPS = [
    "delete remove drop purge erase destroy unlink",
    "create add new insert make register",
    "update change modify edit patch set",
    "get fetch read load retrieve find lookup",
    "save store persist write put",
    "login signin authenticate auth credential session password",
    "logout signout",
    "user account member customer person profile",
    "money price amount cost total sum fee charge",
    "pay payment charge bill billing invoice",
    "discount coupon promo voucher",
    "tax vat gst",
    "error exception fail failure raise throw",
    "check validate verify ensure assert",
    "parse decode deserialize read",
    "format render serialize encode display",
    "send email mail notify notification message",
    "list all many collection items",
    "count number total size length",
    "config setting settings option options env",
    "cache memo memoize",
    "time date clock timestamp schedule",
    "limit quota throttle rate",
    "permission role grant access allow",
    "start begin open init initialize",
    "stop end close shutdown finish",
    "report summary export statement",
    "convert currency exchange rate",
]
_SYNONYM = {w: f"~{i}" for i, group in enumerate(_SYNONYM_GROUPS) for w in group.split()}


class EmbeddingMismatch(RuntimeError):
    """The stored index was built with a different model, dimension or version."""


class Embedder(Protocol):
    profile: str
    model: str
    dim: int
    version: str

    def embed(self, texts: list[str]) -> np.ndarray: ...


def _features(text: str) -> dict[str, float]:
    feats: dict[str, float] = {}

    def add(key: str, w: float) -> None:
        feats[key] = feats.get(key, 0.0) + w

    for ident in _WORD.findall(text):
        for part in split_identifier(ident) or [ident.lower()]:
            if len(part) < 2:
                continue
            s = stem(part)
            add("w:" + s, 1.0)
            if part in _SYNONYM or s in _SYNONYM:
                add("c:" + _SYNONYM.get(part, _SYNONYM.get(s, "")), 0.8)
            padded = f"#{s}#"
            for i in range(len(padded) - 2):
                add("t:" + padded[i : i + 3], 0.25)
    return feats


def _bucket(key: str) -> tuple[int, float]:
    h = hashlib.blake2b(key.encode(), digest_size=8).digest()
    n = int.from_bytes(h, "little")
    return n % HASH_DIM, (1.0 if (n >> 63) & 1 else -1.0)


class HashingEmbedder:
    profile = "hash-v1"
    model = "codeatlas-feature-hashing"
    dim = HASH_DIM
    version = HASH_VERSION

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for key, tf in _features(text).items():
                idx, sign = _bucket(key)
                out[row, idx] += sign * (1.0 + math.log(tf)) if tf >= 1 else sign * tf
            norm = float(np.linalg.norm(out[row]))
            if norm > 0:
                out[row] /= norm
        return out


class OllamaEmbedder:
    def __init__(self, host: str, model: str, timeout: float = 60.0):
        self.host, self.model, self.timeout = host.rstrip("/"), model, timeout
        self.profile = f"ollama:{model}"
        self.version = "ollama-embed-1"
        self.dim = 0  # learned from the first response

    def embed(self, texts: list[str]) -> np.ndarray:
        req = urllib.request.Request(
            f"{self.host}/api/embed",
            data=json.dumps({"model": self.model, "input": texts}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - configured local endpoint
                data = json.loads(resp.read().decode())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"embedding request failed: {exc}") from exc
        arr = np.asarray(data.get("embeddings") or [], dtype=np.float32)
        if arr.ndim != 2 or arr.shape[0] != len(texts):
            raise RuntimeError("embedding response has the wrong shape")
        self.dim = arr.shape[1]
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        return arr / np.where(norms == 0, 1, norms)


def make_embedder(profile: str, ollama_host: str = "http://127.0.0.1:11434") -> Embedder:
    if profile == HashingEmbedder.profile:
        return HashingEmbedder()
    if profile.startswith("ollama:"):
        return OllamaEmbedder(ollama_host, profile.split(":", 1)[1])
    raise ValueError(f"unknown embedding profile '{profile}'")


# ---------------------------------------------------------------- storage
def register_profile(conn: sqlite3.Connection, emb: Embedder) -> None:
    row = conn.execute("SELECT model, dim, version FROM embedding_profiles WHERE profile=?", (emb.profile,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO embedding_profiles (profile, model, dim, version) VALUES (?,?,?,?)",
            (emb.profile, emb.model, emb.dim, emb.version),
        )
        return
    check_profile(conn, emb)


def check_profile(conn: sqlite3.Connection, emb: Embedder) -> None:
    row = conn.execute("SELECT model, dim, version FROM embedding_profiles WHERE profile=?", (emb.profile,)).fetchone()
    if row is None:
        raise EmbeddingMismatch(f"no vectors have been built for profile '{emb.profile}'")
    if (row["model"], row["dim"], row["version"]) != (emb.model, emb.dim, emb.version):
        raise EmbeddingMismatch(
            f"index for '{emb.profile}' was built with {row['model']} dim={row['dim']} {row['version']}, "
            f"query uses {emb.model} dim={emb.dim} {emb.version}; run `codeatlas reindex` to rebuild"
        )


def store_vectors(conn: sqlite3.Connection, snapshot_id: int, emb: Embedder, items: list[tuple[int, str]], batch: int = 64) -> int:
    n = 0
    for i in range(0, len(items), batch):
        part = items[i : i + batch]
        vecs = emb.embed([t for _, t in part])
        if i == 0:
            register_profile(conn, emb)
        conn.executemany(
            "INSERT OR REPLACE INTO embeddings (chunk_id, snapshot_id, profile, vector) VALUES (?,?,?,?)",
            [(cid, snapshot_id, emb.profile, v.astype(np.float32).tobytes()) for (cid, _), v in zip(part, vecs)],
        )
        n += len(part)
    return n


def dense_search(conn: sqlite3.Connection, snapshot_id: int, emb: Embedder, query: str, depth: int = 50,
                 allowed_chunks: set[int] | None = None) -> list[tuple[int, float]]:
    """Exact cosine scan over this snapshot's vectors; filters apply before ranking."""
    check_profile(conn, emb)
    rows = conn.execute(
        "SELECT chunk_id, vector FROM embeddings WHERE snapshot_id=? AND profile=?", (snapshot_id, emb.profile)
    ).fetchall()
    if allowed_chunks is not None:
        rows = [r for r in rows if r["chunk_id"] in allowed_chunks]
    if not rows:
        return []
    q = emb.embed([query])[0]
    mat = np.frombuffer(b"".join(bytes(r["vector"]) for r in rows), dtype=np.float32).reshape(len(rows), -1)
    if mat.shape[1] != q.shape[0]:
        raise EmbeddingMismatch("stored vector dimension differs from the query embedder")
    scores = mat @ q
    ids = np.array([r["chunk_id"] for r in rows])
    # Stable ordering: score descending, then chunk id ascending.
    order = np.lexsort((ids, -scores))[:depth]
    return [(int(ids[i]), float(scores[i])) for i in order if scores[i] > 0]
