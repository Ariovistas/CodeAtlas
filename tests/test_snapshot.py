import os
import subprocess

import pytest
from conftest import make_repo

from codeatlas.source.snapshot import SnapshotError, read_snapshot


def test_reads_committed_bytes_not_working_tree(tmp_path, settings):
    repo = make_repo(tmp_path / "r", {"app.py": "def a():\n    return 1\n"})
    (repo / "app.py").write_text("def a():\n    return 'uncommitted'\n")
    (repo / "new.py").write_text("x = 1\n")
    snap = read_snapshot(repo, "HEAD", settings)
    entries = {e.path: e for e in snap.entries}
    assert set(entries) == {"app.py"}
    assert b"uncommitted" not in entries["app.py"].content


def test_unsupported_symlink_binary_and_large_files_are_skipped(tmp_path, settings):
    repo = tmp_path / "r"
    make_repo(repo, {"ok.py": "x = 1\n", "img.png": b"\x89PNG\x00\x01", "bin.txt": b"a\x00b", "big.txt": "a" * (1024 * 1024 + 1)})
    os.symlink("ok.py", repo / "link.py")
    subprocess.run(["git", "-C", str(repo), "add", "link.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "link"], check=True)
    snap = read_snapshot(repo, "HEAD", settings)
    reasons = {e.path: e.reason for e in snap.entries}
    assert reasons["ok.py"] is None
    assert "unsupported" in reasons["img.png"]
    assert reasons["bin.txt"] == "binary content"
    assert "1 MiB" in reasons["big.txt"]
    assert "symlink" in reasons["link.py"]


def test_path_outside_approved_roots_is_rejected(tmp_path):
    from codeatlas.config import Settings

    repo = make_repo(tmp_path / "r", {"a.py": "x=1\n"})
    with pytest.raises(SnapshotError, match="outside the approved roots"):
        read_snapshot(repo, "HEAD", Settings(home=tmp_path / "ws", roots=[tmp_path / "elsewhere"]))


def test_bad_ref_is_a_clean_error(tmp_path, settings):
    repo = make_repo(tmp_path / "r", {"a.py": "x=1\n"})
    with pytest.raises(SnapshotError):
        read_snapshot(repo, "no-such-branch", settings)


def test_manifest_digest_is_stable(demo_repo, settings):
    a = read_snapshot(demo_repo, "HEAD", settings).manifest_sha256
    b = read_snapshot(demo_repo, "HEAD", settings).manifest_sha256
    c = read_snapshot(demo_repo, "HEAD~1", settings).manifest_sha256
    assert a == b != c
