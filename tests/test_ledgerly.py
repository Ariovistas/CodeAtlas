"""The Ledgerly sample repository used by the demo and the evaluation lab."""

import subprocess

from codeatlas.fixtures import ledgerly


def test_fixture_is_three_reproducible_commits(tmp_path):
    a = ledgerly.make(tmp_path / "a")
    b = ledgerly.make(tmp_path / "b")
    log = lambda p: subprocess.run(["git", "-C", str(p), "log", "--format=%H %ad", "--date=short"],  # noqa: E731
                                   capture_output=True, text=True, check=True).stdout.split("\n")
    assert len([x for x in log(a) if x]) == 3
    assert log(a) == log(b)  # fixed dates and authors give identical commit ids


def test_snapshots_differ_as_designed(ledgerly_ws):
    ws, old, new = ledgerly_ws
    diff = ws.compare(old["snapshot_id"], new["snapshot_id"])
    assert "SCRATCH.md" in diff["deleted"]
    assert "ledgerly/fx.py" in diff["added"]
    renamed = diff.get("renamed") or []
    assert any("money.ts" in (r if isinstance(r, str) else r.get("to", "")) for r in renamed) or \
        "web/src/utils/money.ts" in diff["added"]


def test_sample_contains_only_placeholder_secrets(tmp_path):
    repo = ledgerly.make(tmp_path / "r")
    text = "\n".join(p.read_text(errors="ignore") for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts)
    for marker in ("AKIA", "ghp_", "sk-", "BEGIN PRIVATE KEY"):
        assert marker not in text


def test_branch_import_is_tracked_but_relative_ref_is_not(ws, ledgerly_repo):
    ws.import_repo(ledgerly_repo, "HEAD~2")
    assert ws.repos()[0]["tracked_ref"] == "HEAD"
    ws.import_repo(ledgerly_repo, "main")
    assert ws.repos()[0]["tracked_ref"] == "main"
