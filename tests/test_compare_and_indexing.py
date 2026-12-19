import pytest

from codeatlas.index import indexer


def test_compare_reports_files_renames_and_symbols(indexed):
    ws, old, new = indexed
    d = ws.compare(old["snapshot_id"], new["snapshot_id"])
    assert d["renamed"] == [{"from": "web/format.ts", "to": "web/money.ts"}]
    assert d["deleted"] == ["NOTES.txt"] and d["added"] == []
    assert d["modified"] == ["src/tinyshop/cart.py", "src/tinyshop/pricing.py", "web/api.ts"]
    changes = {(s["symbol"], s["change"]) for s in d["symbol_changes"]}
    assert {("apply_discount", "added"), ("Cart.total", "changed"), ("CartClient.applyCoupon", "added")} <= changes
    assert ("Cart.subtotal", "changed") not in changes


def test_unchanged_files_reuse_cached_analysis(indexed):
    _, old, new = indexed
    assert old["analysis_reused"] == 0
    assert new["analysis_reused"] >= 3


def test_reimport_is_idempotent(indexed, demo_repo):
    ws, _, new = indexed
    again = ws.import_repo(demo_repo, "HEAD")
    assert again["already_indexed"] and again["snapshot_id"] == new["snapshot_id"]


def test_failed_import_keeps_previous_snapshot_active(indexed, demo_repo, monkeypatch, tmp_path):
    ws, old, new = indexed
    import subprocess
    (demo_repo / "src/tinyshop/extra.py").write_text("def extra():\n    return 1\n")
    subprocess.run(["git", "-C", str(demo_repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(demo_repo), "-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "extra"], check=True)

    def boom(*a, **k):
        raise indexer.VerificationError("simulated crash before activation")

    monkeypatch.setattr(indexer, "_verify", boom)
    with pytest.raises(indexer.VerificationError):
        ws.import_repo(demo_repo, "HEAD")
    assert ws.resolve_snapshot("tinyshop") == new["snapshot_id"]
    assert ws.conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 2  # nothing staged survives
    assert ws.search(new["snapshot_id"], "apply_discount")

    monkeypatch.undo()
    third = ws.import_repo(demo_repo, "HEAD")
    assert ws.resolve_snapshot("tinyshop") == third["snapshot_id"]


def test_every_chunk_digest_matches_stored_bytes(indexed):
    ws, _, new = indexed
    indexer._verify(ws.conn, new["snapshot_id"], {"chunks": new["chunks"]})
