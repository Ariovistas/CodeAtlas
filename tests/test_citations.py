"""Remote parsing and commit-pinned permalinks (plan C013)."""

import pytest

from codeatlas.qa.citations import github_permalink, parse_github_remote

SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize("url", [
    "https://github.com/acme/widgets.git",
    "https://github.com/acme/widgets",
    "git@github.com:acme/widgets.git",
    "ssh://git@github.com/acme/widgets.git",
])
def test_parses_github_remotes(url):
    assert parse_github_remote(url) == {"provider": "github", "owner": "acme", "name": "widgets"}


@pytest.mark.parametrize("url", [
    "https://user:not-a-real-token@github.com/acme/widgets.git",
    "https://gitlab.com/acme/widgets.git",
    "https://github.com/acme/../etc",
    "file:///tmp/repo",
    "",
])
def test_rejects_credentials_and_other_hosts(url):
    assert parse_github_remote(url) is None


def test_permalink_is_pinned_and_encoded():
    link = github_permalink("acme", "widgets", SHA, "docs/a b#c?.md", 3, 7)
    assert link == f"https://github.com/acme/widgets/blob/{SHA}/docs/a%20b%23c%3F.md#L3-L7"
    assert github_permalink("acme", "widgets", SHA, "x.py", 5, 5).endswith("#L5")


@pytest.mark.parametrize("args", [
    ("acme", "widgets", "main", "x.py", 1, 1),
    ("acme", "widgets", SHA[:12], "x.py", 1, 1),
    ("ac/me", "widgets", SHA, "x.py", 1, 1),
    ("acme", "widgets", SHA, "x.py", 5, 2),
    ("acme", "widgets", SHA, "x.py", 0, 2),
])
def test_permalink_rejects_bad_input(args):
    with pytest.raises(ValueError):
        github_permalink(*args)


def test_source_view_has_permalink_for_github_remote(tmp_path, ws):
    import subprocess

    from conftest import make_repo

    repo = make_repo(tmp_path / "r", {"pkg/m.py": "def f():\n    return 1\n"})
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/acme/widgets.git"], check=True)
    sid = ws.import_repo(repo)["snapshot_id"]
    src = ws.source(sid, "pkg/m.py")
    assert src["permalink"].startswith("https://github.com/acme/widgets/blob/")
    assert len(src["permalink"].split("/blob/")[1].split("/")[0]) == 40
