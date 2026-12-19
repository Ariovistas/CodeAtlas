"""Refresh a repository from its enrolled origin (plan C015).

A sync re-reads the enrolled local origin at the tracked ref. The ref and the
origin are fixed at enrollment; a sync request cannot point anywhere else. A
failed read or import leaves the previous snapshot active.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..source.snapshot import resolve_commit


def plan_sync(conn: sqlite3.Connection, repo_id: int, settings) -> dict:
    repo = conn.execute(
        """SELECT r.name, r.origin_path, r.tracked_ref, s.commit_oid AS active_commit
           FROM repos r LEFT JOIN snapshots s ON s.snapshot_id = r.active_snapshot_id WHERE r.repo_id=?""",
        (repo_id,),
    ).fetchone()
    if repo is None:
        raise LookupError("repository not found")
    commit = resolve_commit(Path(repo["origin_path"]), repo["tracked_ref"], settings)
    return {
        "repo": repo["name"],
        "origin_path": repo["origin_path"],
        "tracked_ref": repo["tracked_ref"],
        "active_commit": repo["active_commit"],
        "origin_commit": commit,
        "up_to_date": commit == repo["active_commit"],
    }
