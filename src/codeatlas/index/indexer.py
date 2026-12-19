"""Snapshot import pipeline: acquire -> parse -> resolve -> chunk -> verify -> activate (plan C009)."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from pathlib import Path

from ..analysis.js_analyzer import ANALYZER_VERSION as JS_VERSION
from ..analysis.js_analyzer import analyze_js
from ..analysis.python_analyzer import ANALYZER_VERSION as PY_VERSION
from ..analysis.python_analyzer import analyze_python
from ..analysis.resolve import FileAnalysis, Resolver
from ..config import Settings
from ..retrieval.embeddings import Embedder, HashingEmbedder, store_vectors
from ..retrieval.terms import index_terms
from ..source.coordinates import decode_source, sha256_hex
from ..source.snapshot import Snapshot, read_snapshot
from .chunks import CHUNKER_VERSION, build_chunks

ANALYZERS = {
    "python": (PY_VERSION, analyze_python),
    "javascript": (JS_VERSION, analyze_js),
    "typescript": (JS_VERSION, analyze_js),
}


class VerificationError(RuntimeError):
    pass


def _analyze(conn: sqlite3.Connection, oid: str, language: str, data: bytes) -> tuple[dict, bool]:
    if language not in ANALYZERS:
        return {"symbols": [], "imports": [], "calls": [], "diagnostics": []}, False
    version, fn = ANALYZERS[language]
    row = conn.execute(
        "SELECT result_json FROM analysis_cache WHERE blob_oid=? AND language=? AND analyzer_version=?",
        (oid, language, version),
    ).fetchone()
    if row:
        return json.loads(row[0]), True
    result = fn(data)
    conn.execute(
        "INSERT OR REPLACE INTO analysis_cache VALUES (?,?,?,?)", (oid, language, version, json.dumps(result))
    )
    return result, False


def _no_progress(stage: str, fraction: float) -> None:
    return None


def import_repository(conn: sqlite3.Connection, repo_path: Path, ref: str, settings: Settings, name: str | None = None,
                      progress=_no_progress, embedder: Embedder | None = None, provider: dict | None = None) -> dict:
    """Import one commit. `progress(stage, fraction)` may raise to cancel; staging then rolls back."""
    t0 = time.monotonic()
    progress("reading git objects", 0.02)
    snap = read_snapshot(Path(repo_path), ref, settings)
    embedder = embedder or HashingEmbedder()
    repo_name = name or Path(repo_path).expanduser().resolve().name
    with conn:
        conn.execute(
            "INSERT INTO repos (name, origin_path) VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
            (repo_name, str(Path(repo_path).expanduser().resolve())),
        )
    repo = conn.execute("SELECT repo_id, deleted_at FROM repos WHERE name=?", (repo_name,)).fetchone()
    if repo["deleted_at"] is not None:
        raise VerificationError(f"repository '{repo_name}' is being deleted; wait for the purge to finish")
    repo_id = repo["repo_id"]
    if provider:
        with conn:
            conn.execute(
                "UPDATE repos SET provider=?, provider_owner=?, provider_name=? WHERE repo_id=?",
                (provider["provider"], provider["owner"], provider["name"], repo_id),
            )

    existing = conn.execute(
        "SELECT snapshot_id, state, stats_json FROM snapshots WHERE repo_id=? AND commit_oid=?",
        (repo_id, snap.commit_oid),
    ).fetchone()
    if existing and existing["state"] == "READY":
        with conn:
            conn.execute("UPDATE repos SET active_snapshot_id=? WHERE repo_id=?", (existing["snapshot_id"], repo_id))
        stats = json.loads(existing["stats_json"])
        stats["already_indexed"] = True
        return {"repo": repo_name, "snapshot_id": existing["snapshot_id"], "commit": snap.commit_oid, **stats}
    if existing:  # a failed earlier attempt; start clean
        with conn:
            conn.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT chunk_id FROM chunks WHERE snapshot_id=?)", (existing["snapshot_id"],))
            conn.execute("DELETE FROM snapshots WHERE snapshot_id=?", (existing["snapshot_id"],))

    with conn:  # one staging transaction: a crash here leaves nothing behind
        snapshot_id, stats = _stage(conn, repo_id, snap, progress, embedder)
        progress("verifying", 0.95)
        _verify(conn, snapshot_id, stats)
    stats["elapsed_s"] = round(time.monotonic() - t0, 3)
    progress("activating", 0.99)
    with conn:  # atomic activation: the old snapshot stays active until this commits
        conn.execute(
            "UPDATE snapshots SET state='READY', stats_json=? WHERE snapshot_id=?", (json.dumps(stats), snapshot_id)
        )
        conn.execute("UPDATE repos SET active_snapshot_id=? WHERE repo_id=?", (snapshot_id, repo_id))
    return {"repo": repo_name, "snapshot_id": snapshot_id, "commit": snap.commit_oid, **stats}


def _stage(conn: sqlite3.Connection, repo_id: int, snap: Snapshot, progress=_no_progress,
           embedder: Embedder | None = None) -> tuple[int, dict]:
    cur = conn.execute(
        "INSERT INTO snapshots (repo_id, commit_oid, ref, manifest_sha256, state) VALUES (?,?,?,?, 'STAGING')",
        (repo_id, snap.commit_oid, snap.ref, snap.manifest_sha256),
    )
    snapshot_id = cur.lastrowid
    analyses: list[FileAnalysis] = []
    contents: dict[int, bytes] = {}
    reused = 0
    skipped = Counter()
    total = max(len(snap.entries), 1)
    for n_entry, e in enumerate(snap.entries):
        if n_entry % 25 == 0:
            progress("parsing and extracting symbols", 0.05 + 0.5 * n_entry / total)
        if e.content is not None:
            conn.execute(
                "INSERT OR IGNORE INTO blobs (blob_oid, sha256, size, content) VALUES (?,?,?,?)",
                (e.oid, e.sha256, len(e.content), e.content),
            )
        else:
            skipped[e.reason or "not eligible"] += 1
        file_id = conn.execute(
            "INSERT INTO files (snapshot_id, path, mode, blob_oid, size, language, eligible, skip_reason) VALUES (?,?,?,?,?,?,?,?)",
            (snapshot_id, e.path, e.mode, e.oid if e.content is not None else None, e.size, e.language, int(e.eligible), e.reason),
        ).lastrowid
        if e.content is None:
            continue
        contents[file_id] = e.content
        result, hit = _analyze(conn, e.oid, e.language, e.content)
        reused += hit
        if result["diagnostics"]:
            conn.execute("UPDATE files SET diagnostics=? WHERE file_id=?", ("; ".join(result["diagnostics"]), file_id))
        fa = FileAnalysis(file_id=file_id, path=e.path, language=e.language, result=result)
        for sym in result["symbols"]:
            parent_id = fa.symbol_ids[sym["parent"]] if sym["parent"] is not None else None
            fa.symbol_ids.append(
                conn.execute(
                    "INSERT INTO symbols (snapshot_id, file_id, parent_id, kind, name, qualname, start_byte, end_byte, start_line, end_line) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (snapshot_id, file_id, parent_id, sym["kind"], sym["name"] or e.path, sym["qualname"] or e.path,
                     sym["start"], sym["end"], sym["start_line"], sym["end_line"]),
                ).lastrowid
            )
        if not result["symbols"]:
            # Non-code files still get a module-level symbol so they are browsable.
            fa.symbol_ids.append(
                conn.execute(
                    "INSERT INTO symbols (snapshot_id, file_id, parent_id, kind, name, qualname, start_byte, end_byte, start_line, end_line) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (snapshot_id, file_id, None, "module", e.path, e.path, 0, len(e.content), 1, max(e.content.count(b"\n"), 1)),
                ).lastrowid
            )
        analyses.append(fa)

    progress("resolving imports and calls", 0.58)
    edges = Resolver(analyses).edges()
    for edge in edges:
        conn.execute(
            """INSERT INTO edges (snapshot_id, edge_type, src_symbol_id, src_file_id, site_start_byte, site_end_byte,
               site_line, target_name, target_symbol_id, candidates_json, status, reason, rule_version)
               VALUES (:sid, :edge_type, :src_symbol_id, :src_file_id, :site_start_byte, :site_end_byte, :site_line,
               :target_name, :target_symbol_id, :candidates_json, :status, :reason, :rule_version)""",
            {"sid": snapshot_id, **edge},
        )

    progress("chunking and full-text indexing", 0.65)
    n_chunks = 0
    to_embed: list[tuple[int, str]] = []
    for fa in analyses:
        data = contents[fa.file_id]
        symbols = fa.result["symbols"] or [{"kind": "module", "parent": None}]
        for ch in build_chunks(fa.path, fa.language, data, symbols):
            excerpt = data[ch.start : ch.end]
            sym_id = fa.symbol_ids[ch.symbol_index] if ch.symbol_index is not None else fa.symbol_ids[0]
            start_line = data.count(b"\n", 0, ch.start) + 1
            end_line = data.count(b"\n", 0, ch.end - 1) + 1
            chunk_id = conn.execute(
                "INSERT INTO chunks (snapshot_id, file_id, symbol_id, kind, label, start_byte, end_byte, start_line, end_line, excerpt_sha256) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, fa.file_id, sym_id, ch.kind, ch.label, ch.start, ch.end, start_line, end_line, sha256_hex(excerpt)),
            ).lastrowid
            body = decode_source(excerpt)
            conn.execute(
                "INSERT INTO chunks_fts (rowid, path, label, terms, body) VALUES (?,?,?,?,?)",
                (chunk_id, fa.path, ch.label, index_terms(f"{fa.path} {ch.label} {body}"), body),
            )
            to_embed.append((chunk_id, f"{fa.path}\n{ch.label}\n{body}"))
            n_chunks += 1

    progress("embedding chunks", 0.8)
    n_vectors = store_vectors(conn, snapshot_id, embedder, to_embed) if embedder is not None else 0

    status_counts = Counter(f"{e['edge_type']}:{e['status']}" for e in edges)
    stats = {
        "files_total": len(snap.entries),
        "files_indexed": len(analyses),
        "files_skipped": dict(skipped),
        "symbols": sum(len(fa.symbol_ids) for fa in analyses),
        "edges": dict(status_counts),
        "chunks": n_chunks,
        "vectors": n_vectors,
        "embedding_profile": embedder.profile if embedder is not None else None,
        "analysis_reused": reused,
        "chunker": CHUNKER_VERSION,
    }
    return snapshot_id, stats


def _verify(conn: sqlite3.Connection, snapshot_id: int, stats: dict) -> None:
    """Checks before activation: counts, span bounds, excerpt digests, graph endpoints."""
    n = conn.execute("SELECT COUNT(*) FROM chunks WHERE snapshot_id=?", (snapshot_id,)).fetchone()[0]
    if n != stats["chunks"]:
        raise VerificationError("chunk count mismatch")
    bad = conn.execute(
        """SELECT COUNT(*) FROM chunks c JOIN files f USING (file_id) JOIN blobs b ON b.blob_oid = f.blob_oid
           WHERE c.snapshot_id=? AND (c.end_byte > b.size OR c.start_byte < 0 OR c.end_byte <= c.start_byte)""",
        (snapshot_id,),
    ).fetchone()[0]
    if bad:
        raise VerificationError(f"{bad} chunk spans out of bounds")
    for row in conn.execute(
        """SELECT c.chunk_id, c.start_byte, c.end_byte, c.excerpt_sha256, b.content FROM chunks c
           JOIN files f USING (file_id) JOIN blobs b ON b.blob_oid = f.blob_oid WHERE c.snapshot_id=?""",
        (snapshot_id,),
    ):
        if sha256_hex(bytes(row["content"][row["start_byte"] : row["end_byte"]])) != row["excerpt_sha256"]:
            raise VerificationError(f"excerpt digest mismatch for chunk {row['chunk_id']}")
    cross = conn.execute(
        """SELECT COUNT(*) FROM edges e JOIN symbols s ON s.symbol_id = e.target_symbol_id
           WHERE e.snapshot_id=? AND s.snapshot_id != e.snapshot_id""",
        (snapshot_id,),
    ).fetchone()[0]
    if cross:
        raise VerificationError("graph edge crosses snapshots")
