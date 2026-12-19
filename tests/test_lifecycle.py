"""Delete, purge, export, backup and restore (plan C017-C018)."""

import json

import pytest

from codeatlas import db
from codeatlas.ops import lifecycle
from codeatlas.ops.lifecycle import BackupError
from codeatlas.workspace import NotFound


def test_tombstone_hides_then_purge_removes_everything(ledgerly_ws):
    ws, _, new = ledgerly_ws
    ws.ask(new["snapshot_id"], "refund invoice", store=True)
    res = ws.delete_repo("ledgerly")
    assert res["tombstoned"]
    assert ws.repos() == []
    with pytest.raises(NotFound):
        ws.search(new["snapshot_id"], "refund")
    ws.run_jobs()  # the queued purge
    for table in ("snapshots", "files", "symbols", "chunks", "edges", "answers", "embeddings"):
        assert ws.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert ws.conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 0
    assert ws.conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 0


def test_purge_requires_tombstone(ledgerly_ws):
    ws, _, _ = ledgerly_ws
    rid = ws.conn.execute("SELECT repo_id FROM repos").fetchone()[0]
    with pytest.raises(RuntimeError):
        lifecycle.purge(ws.conn, rid)


def test_export_omits_source_unless_asked(ledgerly_ws):
    ws, _, _ = ledgerly_ws
    lean = ws.export_repo("ledgerly")
    blob = json.dumps(lean)
    assert "def refund_payment" not in blob and lean["snapshots"]
    full = ws.export_repo("ledgerly", include_source=True)
    assert "def refund_payment" in json.dumps(full)


def test_backup_verify_restore_round_trip(tmp_path, settings, ledgerly_repo):
    from codeatlas.workspace import Workspace

    ws = Workspace(settings, llm=None)
    ws.import_repo(ledgerly_repo)
    manifest = ws.backup(tmp_path / "bk")
    assert manifest["counts"]["repos"] == 1
    assert lifecycle.verify_backup(tmp_path / "bk")["schema_version"] == db.SCHEMA_VERSION
    home = tmp_path / "restored"
    out = lifecycle.restore(tmp_path / "bk", home)
    assert out["restored"]
    conn = db.connect(home / "codeatlas.db")
    assert conn.execute("SELECT name FROM repos").fetchone()[0] == "ledgerly"


def test_corrupt_or_foreign_backup_is_rejected(tmp_path, ledgerly_ws):
    ws, _, _ = ledgerly_ws
    ws.backup(tmp_path / "bk")
    with open(tmp_path / "bk" / "codeatlas.db", "ab") as f:
        f.write(b"tamper")
    with pytest.raises(BackupError, match="digest"):
        lifecycle.verify_backup(tmp_path / "bk")
    (tmp_path / "x").mkdir()
    with pytest.raises(BackupError):
        lifecycle.verify_backup(tmp_path / "x")
    with pytest.raises(BackupError):
        ws.backup(tmp_path / "bk")  # refuses a non-empty destination


def test_gc_removes_unreferenced_blobs(ledgerly_ws):
    ws, old, _ = ledgerly_ws
    with ws.conn:
        ws.conn.execute("INSERT INTO blobs (blob_oid, content, sha256, size) VALUES ('deadbeef', x'00', 'x', 1)")
    assert ws.gc()["blobs_removed"] >= 1


def test_reindex_rebuilds_fts(ledgerly_ws):
    ws, _, new = ledgerly_ws
    with ws.conn:
        ws.conn.execute("DELETE FROM chunks_fts")
    assert not lifecycle.index_status(ws.conn)["fts_in_sync"]
    ws.reindex(new["snapshot_id"])
    assert ws.search(new["snapshot_id"], "refund_payment")[0]["label"] == "refund_payment"


def test_health_reports_core_facts(ledgerly_ws):
    ws, _, _ = ledgerly_ws
    h = ws.health()
    assert h["schema_version"] == db.SCHEMA_VERSION
    assert {"auth", "embedding_profile", "answer_mode"} <= set(h)
