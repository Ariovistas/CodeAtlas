"""Workspace lifecycle: delete, export, backup/restore, re-index, garbage collection
and health (plan C017).

Deletion is two-phase. The tombstone is written first, which removes the
repository from every query and grant check immediately and cancels its queued
jobs; the purge then removes canonical and derived data (snapshots, files,
symbols, edges, chunks, full-text rows, vectors, answers) and garbage-collects
blobs no other snapshot uses. A purge that fails can be re-run safely.

Backups use SQLite's online backup API (a consistent copy while the server is
running) plus a manifest with the schema version and a SHA-256 of the copy.
Restore verifies the digest, the schema version and `PRAGMA integrity_check`
on an isolated copy before an atomic switch, then checks the derived indexes
and rebuilds them if needed. Physical erasure from SSDs or old backups is not
guaranteed; see SECURITY.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from .. import __version__, db
from ..logs import log
from ..retrieval.embeddings import Embedder, store_vectors
from ..retrieval.terms import index_terms
from ..source.coordinates import decode_source

BACKUP_FORMAT = "codeatlas-backup-1"


class BackupError(RuntimeError):
    pass


# ---------------------------------------------------------------- delete
def tombstone(conn: sqlite3.Connection, repo_id: int) -> dict:
    with conn:
        n = conn.execute(
            "UPDATE repos SET deleted_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), webhook_secret=NULL WHERE repo_id=? AND deleted_at IS NULL",
            (repo_id,),
        ).rowcount
        conn.execute("DELETE FROM grants WHERE repo_id=?", (repo_id,))
        cancelled = conn.execute(
            "UPDATE jobs SET state='cancelled', stage='cancelled', error='repository deleted', finished_at=? WHERE repo_id=? AND state='queued'",
            (time.time(), repo_id),
        ).rowcount
    if not n:
        raise LookupError("repository not found or already deleted")
    log("repo.tombstoned", repo_id=repo_id, jobs_cancelled=cancelled)
    return {"tombstoned": True, "jobs_cancelled": cancelled}


def purge(conn: sqlite3.Connection, repo_id: int) -> dict:
    row = conn.execute("SELECT deleted_at FROM repos WHERE repo_id=?", (repo_id,)).fetchone()
    if row is None:
        return {"purged": True, "already": True}
    if row["deleted_at"] is None:
        raise RuntimeError("tombstone the repository before purging it")
    running = conn.execute("SELECT COUNT(*) FROM jobs WHERE repo_id=? AND state='running' AND kind != 'purge'", (repo_id,)).fetchone()[0]
    if running:
        raise RuntimeError("a job for this repository is still running; delete again once it finishes")
    counts = {}
    with conn:
        sids = [r[0] for r in conn.execute("SELECT snapshot_id FROM snapshots WHERE repo_id=?", (repo_id,))]
        for sid in sids:
            conn.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT chunk_id FROM chunks WHERE snapshot_id=?)", (sid,))
        counts["answers"] = conn.execute("DELETE FROM answers WHERE repo_id=?", (repo_id,)).rowcount
        conn.execute("UPDATE repos SET active_snapshot_id=NULL WHERE repo_id=?", (repo_id,))
        for table in ("embeddings", "edges", "chunks", "symbols", "files"):
            counts[table] = conn.execute(
                f"DELETE FROM {table} WHERE snapshot_id IN (SELECT snapshot_id FROM snapshots WHERE repo_id=?)", (repo_id,)
            ).rowcount
        counts["snapshots"] = conn.execute("DELETE FROM snapshots WHERE repo_id=?", (repo_id,)).rowcount
        conn.execute("DELETE FROM webhook_deliveries WHERE repo_id=?", (repo_id,))
        conn.execute("DELETE FROM repos WHERE repo_id=?", (repo_id,))
    counts.update(gc(conn))
    log("repo.purged", repo_id=repo_id, **{k: v for k, v in counts.items() if isinstance(v, int)})
    return {"purged": True, **counts}


def gc(conn: sqlite3.Connection) -> dict:
    """Remove blobs and cached analyses no snapshot references, failed stagings and expired sessions."""
    with conn:
        failed = [r[0] for r in conn.execute("SELECT snapshot_id FROM snapshots WHERE state IN ('FAILED','STAGING')")]
        for sid in failed:
            conn.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT chunk_id FROM chunks WHERE snapshot_id=?)", (sid,))
            conn.execute("DELETE FROM snapshots WHERE snapshot_id=?", (sid,))
        blobs = conn.execute("DELETE FROM blobs WHERE blob_oid NOT IN (SELECT blob_oid FROM files WHERE blob_oid IS NOT NULL)").rowcount
        cache = conn.execute("DELETE FROM analysis_cache WHERE blob_oid NOT IN (SELECT blob_oid FROM blobs)").rowcount
        sessions = conn.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),)).rowcount
    return {"blobs_removed": blobs, "cache_removed": cache, "stale_snapshots_removed": len(failed), "sessions_removed": sessions}


# ---------------------------------------------------------------- export
def export_repo(conn: sqlite3.Connection, repo_id: int, include_source: bool = False) -> dict:
    """Metadata export: snapshots, manifests, symbols and graph edges. Source only on request."""
    repo = conn.execute(
        "SELECT repo_id, name, tracked_ref, provider, provider_owner, provider_name, created_at FROM repos WHERE repo_id=? AND deleted_at IS NULL",
        (repo_id,),
    ).fetchone()
    if repo is None:
        raise LookupError("repository not found")
    out = {"format": "codeatlas-export-1", "codeatlas_version": __version__, "repo": dict(repo), "snapshots": []}
    for s in conn.execute("SELECT * FROM snapshots WHERE repo_id=? AND state='READY' ORDER BY snapshot_id", (repo_id,)):
        files = []
        for f in conn.execute(
            """SELECT f.path, f.mode, f.blob_oid, f.size, f.language, f.eligible, f.skip_reason, b.sha256, b.content
               FROM files f LEFT JOIN blobs b ON b.blob_oid=f.blob_oid WHERE f.snapshot_id=? ORDER BY f.path""",
            (s["snapshot_id"],),
        ):
            d = {k: f[k] for k in ("path", "mode", "blob_oid", "size", "language", "eligible", "skip_reason", "sha256")}
            if include_source and f["content"] is not None:
                d["text"] = decode_source(bytes(f["content"]))
            files.append(d)
        symbols = [dict(r) for r in conn.execute(
            """SELECT s.symbol_id, s.kind, s.qualname, f.path, s.start_line, s.end_line FROM symbols s
               JOIN files f USING (file_id) WHERE s.snapshot_id=? ORDER BY f.path, s.start_byte""", (s["snapshot_id"],))]
        edges = [dict(r) for r in conn.execute(
            """SELECT e.edge_type, e.status, e.reason, e.site_line, sf.path AS src_path, e.src_symbol_id,
                      e.target_symbol_id, e.target_name FROM edges e JOIN files sf ON sf.file_id=e.src_file_id
               WHERE e.snapshot_id=? ORDER BY e.edge_id""", (s["snapshot_id"],))]
        out["snapshots"].append({
            "snapshot_id": s["snapshot_id"], "commit": s["commit_oid"], "ref": s["ref"],
            "manifest_sha256": s["manifest_sha256"], "stats": json.loads(s["stats_json"]),
            "files": files, "symbols": symbols, "edges": edges,
        })
    return out


# ---------------------------------------------------------------- re-index
def reindex(conn: sqlite3.Connection, snapshot_id: int, embedder: Embedder | None) -> dict:
    """Rebuild derived indexes (full text and vectors) of one snapshot from chunks + blobs."""
    rows = conn.execute(
        """SELECT c.chunk_id, c.label, c.start_byte, c.end_byte, f.path, b.content FROM chunks c
           JOIN files f USING (file_id) JOIN blobs b ON b.blob_oid=f.blob_oid WHERE c.snapshot_id=? ORDER BY c.chunk_id""",
        (snapshot_id,),
    ).fetchall()
    items = []
    with conn:
        conn.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT chunk_id FROM chunks WHERE snapshot_id=?)", (snapshot_id,))
        for r in rows:
            body = decode_source(bytes(r["content"][r["start_byte"]:r["end_byte"]]))
            conn.execute("INSERT INTO chunks_fts (rowid, path, label, terms, body) VALUES (?,?,?,?,?)",
                         (r["chunk_id"], r["path"], r["label"], index_terms(f"{r['path']} {r['label']} {body}"), body))
            items.append((r["chunk_id"], f"{r['path']}\n{r['label']}\n{body}"))
        vectors = 0
        if embedder is not None:
            conn.execute("DELETE FROM embeddings WHERE snapshot_id=? AND profile=?", (snapshot_id, embedder.profile))
            conn.execute("DELETE FROM embedding_profiles WHERE profile=? AND profile NOT IN (SELECT DISTINCT profile FROM embeddings)",
                         (embedder.profile,))
            vectors = store_vectors(conn, snapshot_id, embedder, items)
    log("index.rebuilt", snapshot_id=snapshot_id, chunks=len(rows), vectors=vectors)
    return {"snapshot_id": snapshot_id, "fts_rows": len(rows), "vectors": vectors}


def index_status(conn: sqlite3.Connection) -> dict:
    chunks = conn.execute("SELECT COUNT(*) FROM chunks c JOIN snapshots s USING (snapshot_id) WHERE s.state='READY'").fetchone()[0]
    fts = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    vectors = {r["profile"]: r["n"] for r in conn.execute("SELECT profile, COUNT(*) AS n FROM embeddings GROUP BY profile")}
    profiles = [dict(r) for r in conn.execute("SELECT profile, model, dim, version FROM embedding_profiles")]
    return {"chunks": chunks, "fts_rows": fts, "vectors": vectors, "profiles": profiles, "fts_in_sync": fts == chunks}


# ---------------------------------------------------------------- backup / restore
def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backup(conn: sqlite3.Connection, dest: Path) -> dict:
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise BackupError(f"{dest} is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / "codeatlas.db"
    out = sqlite3.connect(str(target))
    try:
        conn.backup(out)  # consistent online copy
    finally:
        out.close()
    schema = sqlite3.connect(str(target)).execute("SELECT version FROM schema_version").fetchone()[0]
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("repos", "snapshots", "blobs", "chunks", "answers")}
    manifest = {
        "format": BACKUP_FORMAT,
        "codeatlas_version": __version__,
        "schema_version": schema,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": {"codeatlas.db": {"sha256": _sha256_file(target), "bytes": target.stat().st_size}},
        "counts": counts,
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2))
    log("backup.created", schema_version=schema, bytes=manifest["files"]["codeatlas.db"]["bytes"], **counts)
    return manifest


def verify_backup(src: Path) -> dict:
    src = Path(src)
    try:
        manifest = json.loads((src / "manifest.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError("manifest.json is missing or unreadable") from exc
    if manifest.get("format") != BACKUP_FORMAT:
        raise BackupError("unknown backup format")
    entry = manifest.get("files", {}).get("codeatlas.db")
    dbf = src / "codeatlas.db"
    if not entry or not dbf.exists():
        raise BackupError("database file missing from backup")
    if _sha256_file(dbf) != entry["sha256"]:
        raise BackupError("database digest does not match the manifest (corrupt or modified backup)")
    if manifest["schema_version"] > db.SCHEMA_VERSION:
        raise BackupError(f"backup schema v{manifest['schema_version']} is newer than this CodeAtlas (v{db.SCHEMA_VERSION})")
    return manifest


def restore(src: Path, home: Path) -> dict:
    """Verify, restore into an isolated copy, check it, then atomically switch."""
    manifest = verify_backup(src)
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    staging = home / f".restore-{os.getpid()}-{int(time.time())}.db"
    shutil.copyfile(Path(src) / "codeatlas.db", staging)
    try:
        conn = db.connect(staging)  # runs pending migrations on the copy only
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise BackupError(f"integrity check failed: {ok}")
        status = index_status(conn)
        rebuilt = []
        if not status["fts_in_sync"]:
            for (sid,) in conn.execute("SELECT snapshot_id FROM snapshots WHERE state='READY'").fetchall():
                reindex(conn, sid, None)
                rebuilt.append(sid)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    except Exception:
        staging.unlink(missing_ok=True)
        raise
    target = home / "codeatlas.db"
    for suffix in ("-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    os.replace(staging, target)  # atomic switch
    log("backup.restored", schema_version=manifest["schema_version"], rebuilt_snapshots=len(rebuilt))
    return {"restored": True, "manifest": manifest, "rebuilt_fts_for": rebuilt}


# ---------------------------------------------------------------- health
def health(conn: sqlite3.Connection, home: Path, model_name: str | None) -> dict:
    from .. import jobs

    problems = []
    try:
        integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        integrity = f"error: {exc}"
    if integrity != "ok":
        problems.append(f"database check: {integrity}")
    try:
        usage = shutil.disk_usage(home if Path(home).exists() else Path.cwd())
        free_mb = usage.free // (1024 * 1024)
    except OSError:
        free_mb = None
    if free_mb is not None and free_mb < 200:
        problems.append(f"low disk space: {free_mb} MiB free")
    job_counts = jobs.counts(conn)
    recent_failed = [
        {"job_id": r["job_id"], "kind": r["kind"], "error": r["error"]}
        for r in conn.execute("SELECT job_id, kind, error FROM jobs WHERE state='failed' ORDER BY job_id DESC LIMIT 3")
    ]
    idx = index_status(conn)
    if not idx["fts_in_sync"]:
        problems.append("full-text index is out of sync; run `codeatlas reindex`")
    tomb = conn.execute("SELECT COUNT(*) FROM repos WHERE deleted_at IS NOT NULL").fetchone()[0]
    if tomb:
        problems.append(f"{tomb} deleted repository(ies) waiting for purge")
    return {
        "status": "ok" if not problems else "degraded",
        "problems": problems,
        "version": __version__,
        "schema_version": db.SCHEMA_VERSION,
        "database": integrity,
        "disk_free_mib": free_mb,
        "jobs": job_counts,
        "recent_failures": recent_failed,
        "index": idx,
        "answer_mode": model_name or "evidence only",
        "repos": conn.execute("SELECT COUNT(*) FROM repos WHERE deleted_at IS NULL").fetchone()[0],
    }
