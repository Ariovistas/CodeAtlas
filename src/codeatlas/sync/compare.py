"""Commit comparison between two indexed snapshots (light version of plan C015)."""

from __future__ import annotations

import sqlite3
from collections import Counter


def compare_snapshots(conn: sqlite3.Connection, old_id: int, new_id: int) -> dict:
    def manifest(sid):
        return {
            r["path"]: r["blob_oid"]
            for r in conn.execute("SELECT path, blob_oid FROM files WHERE snapshot_id=? AND eligible=1", (sid,))
        }

    old, new = manifest(old_id), manifest(new_id)
    added = sorted(set(new) - set(old))
    deleted = sorted(set(old) - set(new))
    modified = sorted(p for p in set(old) & set(new) if old[p] != new[p])

    # Exact same-blob rename, only when the blob is unique on both sides.
    old_counts = Counter(old[p] for p in deleted)
    new_counts = Counter(new[p] for p in added)
    renamed = []
    for d in list(deleted):
        blob = old[d]
        if old_counts[blob] == 1 and new_counts[blob] == 1:
            target = next(a for a in added if new[a] == blob)
            renamed.append({"from": d, "to": target})
            deleted.remove(d)
            added.remove(target)

    def symbols(sid, path):
        return {
            r["qualname"]: (r["kind"], r["start_line"])
            for r in conn.execute(
                """SELECT s.qualname, s.kind, s.start_line FROM symbols s JOIN files f USING (file_id)
                   WHERE s.snapshot_id=? AND f.path=? AND s.kind != 'module'""",
                (sid, path),
            )
        }

    def body_digest(sid, path):
        return {
            r["label"]: r["excerpt_sha256"]
            for r in conn.execute(
                "SELECT c.label, c.excerpt_sha256 FROM chunks c JOIN files f USING (file_id) WHERE c.snapshot_id=? AND f.path=?",
                (sid, path),
            )
        }

    symbol_changes = []
    for path in modified:
        a, b = symbols(old_id, path), symbols(new_id, path)
        da, db = body_digest(old_id, path), body_digest(new_id, path)
        for q in sorted(set(b) - set(a)):
            symbol_changes.append({"path": path, "symbol": q, "change": "added", "line": b[q][1]})
        for q in sorted(set(a) - set(b)):
            symbol_changes.append({"path": path, "symbol": q, "change": "removed", "line": a[q][1]})
        for q in sorted(set(a) & set(b)):
            if q in da and q in db and da[q] != db[q]:
                symbol_changes.append({"path": path, "symbol": q, "change": "changed", "line": b[q][1]})
    for path in added:
        for q, (_kind, line) in sorted(symbols(new_id, path).items()):
            symbol_changes.append({"path": path, "symbol": q, "change": "added", "line": line})

    commits = {
        r["snapshot_id"]: r["commit_oid"]
        for r in conn.execute("SELECT snapshot_id, commit_oid FROM snapshots WHERE snapshot_id IN (?,?)", (old_id, new_id))
    }
    return {
        "from_commit": commits.get(old_id),
        "to_commit": commits.get(new_id),
        "added": added,
        "deleted": deleted,
        "modified": modified,
        "renamed": renamed,
        "symbol_changes": symbol_changes,
    }
