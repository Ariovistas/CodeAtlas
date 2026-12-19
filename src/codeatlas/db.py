"""SQLite canonical store with numbered migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 2

MIGRATIONS: dict[int, str] = {
    1: """
    CREATE TABLE repos (
        repo_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        origin_path TEXT NOT NULL,
        active_snapshot_id INTEGER REFERENCES snapshots(snapshot_id),
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE TABLE snapshots (
        snapshot_id INTEGER PRIMARY KEY,
        repo_id INTEGER NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
        commit_oid TEXT NOT NULL,
        ref TEXT NOT NULL,
        manifest_sha256 TEXT NOT NULL,
        state TEXT NOT NULL,               -- STAGING | READY | FAILED
        stats_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (repo_id, commit_oid)
    );
    -- Content-addressed blob store: unchanged files are stored once.
    CREATE TABLE blobs (
        blob_oid TEXT PRIMARY KEY,
        sha256 TEXT NOT NULL,
        size INTEGER NOT NULL,
        content BLOB NOT NULL
    );
    CREATE TABLE files (
        file_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        path TEXT NOT NULL,
        mode TEXT NOT NULL,
        blob_oid TEXT,
        size INTEGER NOT NULL,
        language TEXT,
        eligible INTEGER NOT NULL,
        skip_reason TEXT,
        diagnostics TEXT,
        UNIQUE (snapshot_id, path)
    );
    CREATE TABLE symbols (
        symbol_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
        parent_id INTEGER REFERENCES symbols(symbol_id),
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        qualname TEXT NOT NULL,
        start_byte INTEGER NOT NULL,
        end_byte INTEGER NOT NULL,
        start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL,
        CHECK (start_byte >= 0 AND end_byte >= start_byte)
    );
    CREATE INDEX symbols_name ON symbols(snapshot_id, name);
    CREATE TABLE edges (
        edge_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        edge_type TEXT NOT NULL,            -- IMPORTS | CALLS
        src_symbol_id INTEGER REFERENCES symbols(symbol_id),
        src_file_id INTEGER NOT NULL REFERENCES files(file_id),
        site_start_byte INTEGER NOT NULL,
        site_end_byte INTEGER NOT NULL,
        site_line INTEGER NOT NULL,
        target_name TEXT NOT NULL,
        target_symbol_id INTEGER REFERENCES symbols(symbol_id),
        candidates_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL,               -- resolved | candidate | external | unresolved
        reason TEXT NOT NULL,
        rule_version TEXT NOT NULL
    );
    CREATE INDEX edges_src ON edges(snapshot_id, src_symbol_id);
    CREATE INDEX edges_tgt ON edges(snapshot_id, target_symbol_id);
    CREATE TABLE chunks (
        chunk_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
        symbol_id INTEGER REFERENCES symbols(symbol_id),
        kind TEXT NOT NULL,
        label TEXT NOT NULL,
        start_byte INTEGER NOT NULL,
        end_byte INTEGER NOT NULL,
        start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL,
        excerpt_sha256 TEXT NOT NULL
    );
    CREATE INDEX chunks_snapshot ON chunks(snapshot_id);
    -- Derived full-text index; rowid = chunk_id. Rebuildable from chunks + blobs.
    CREATE VIRTUAL TABLE chunks_fts USING fts5(path, label, terms, body, tokenize = 'unicode61');
    -- Per-blob analysis cache so unchanged files are not re-parsed between commits.
    CREATE TABLE analysis_cache (
        blob_oid TEXT NOT NULL,
        language TEXT NOT NULL,
        analyzer_version TEXT NOT NULL,
        result_json TEXT NOT NULL,
        PRIMARY KEY (blob_oid, language, analyzer_version)
    );
    """,
    2: """
    -- C001: users, per-repository grants, opaque sessions, audit log (never source text).
    CREATE TABLE users (
        user_id INTEGER PRIMARY KEY,
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        is_admin INTEGER NOT NULL DEFAULT 0,
        disabled INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE TABLE grants (
        repo_id INTEGER NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('owner', 'reader')),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (repo_id, user_id)
    );
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        csrf_token TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE TABLE login_failures (
        username TEXT NOT NULL,
        at REAL NOT NULL
    );
    CREATE TABLE audit_log (
        audit_id INTEGER PRIMARY KEY,
        at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        repo_id INTEGER,
        outcome TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}'
    );
    -- C014/C015: provider metadata for permalinks and the tracked ref for sync.
    ALTER TABLE repos ADD COLUMN tracked_ref TEXT NOT NULL DEFAULT 'HEAD';
    ALTER TABLE repos ADD COLUMN provider TEXT;
    ALTER TABLE repos ADD COLUMN provider_owner TEXT;
    ALTER TABLE repos ADD COLUMN provider_name TEXT;
    ALTER TABLE repos ADD COLUMN webhook_secret TEXT;
    -- C017: tombstone first, purge after.
    ALTER TABLE repos ADD COLUMN deleted_at TEXT;
    -- C009: durable jobs with stages, progress and cancellation.
    CREATE TABLE jobs (
        job_id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        repo_id INTEGER,
        params_json TEXT NOT NULL DEFAULT '{}',
        state TEXT NOT NULL DEFAULT 'queued',   -- queued | running | succeeded | failed | cancelled
        stage TEXT NOT NULL DEFAULT 'queued',
        progress REAL NOT NULL DEFAULT 0,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        result_json TEXT,
        requested_by TEXT NOT NULL DEFAULT 'local',
        dedup_key TEXT,
        created_at REAL NOT NULL,
        started_at REAL,
        finished_at REAL
    );
    CREATE INDEX jobs_state ON jobs(state, job_id);
    -- C011: embedding profiles (model manifest) and vectors keyed by chunk.
    CREATE TABLE embedding_profiles (
        profile TEXT PRIMARY KEY,
        model TEXT NOT NULL,
        dim INTEGER NOT NULL,
        version TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE TABLE embeddings (
        chunk_id INTEGER NOT NULL REFERENCES chunks(chunk_id) ON DELETE CASCADE,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        profile TEXT NOT NULL REFERENCES embedding_profiles(profile),
        vector BLOB NOT NULL,
        PRIMARY KEY (chunk_id, profile)
    );
    CREATE INDEX embeddings_snapshot ON embeddings(snapshot_id, profile);
    -- C014: stored answers pin their snapshot; citations stay checkable.
    CREATE TABLE answers (
        answer_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER REFERENCES snapshots(snapshot_id) ON DELETE SET NULL,
        repo_id INTEGER REFERENCES repos(repo_id) ON DELETE CASCADE,
        question TEXT NOT NULL,
        status TEXT NOT NULL,
        model TEXT,
        result_json TEXT NOT NULL,
        asked_by TEXT NOT NULL DEFAULT 'local',
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    -- C015: webhook delivery de-duplication.
    CREATE TABLE webhook_deliveries (
        delivery_id TEXT PRIMARY KEY,
        repo_id INTEGER,
        received_at REAL NOT NULL,
        outcome TEXT NOT NULL
    );
    """,
}


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    current = row[0] if row else 0
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"Workspace schema v{current} is newer than this CodeAtlas (v{SCHEMA_VERSION}); refusing to open."
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        conn.executescript(MIGRATIONS[version])
        with conn:
            conn.execute("DELETE FROM schema_version")
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
