"""Source links for citations (plan C014).

The local viewer is always the authority. A GitHub permalink is only built
when the repository has verified provider metadata (owner/name that passed
validation), and it always pins the answer's commit, never a branch, so the
link keeps showing the cited revision after the branch moves on.
"""

from __future__ import annotations

import re
from urllib.parse import quote

_SEGMENT = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,99})$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
_REMOTE = [
    re.compile(r"^https://github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"),
    re.compile(r"^git@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?$"),
    re.compile(r"^ssh://git@github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?$"),
]


def parse_github_remote(url: str) -> dict | None:
    """Owner and name from a GitHub remote URL, or None if it is anything else."""
    url = (url or "").strip()
    if "@" in url.split("github.com")[0] and not url.startswith(("git@", "ssh://git@")):
        return None  # embedded credentials: refuse rather than store them
    for pat in _REMOTE:
        m = pat.match(url)
        if m and _SEGMENT.match(m.group(1)) and _SEGMENT.match(m.group(2)) and m.group(2) not in (".", ".."):
            return {"provider": "github", "owner": m.group(1), "name": m.group(2)}
    return None


def github_permalink(owner: str, name: str, commit: str, path: str, start_line: int, end_line: int) -> str:
    if not (_SEGMENT.match(owner or "") and _SEGMENT.match(name or "")):
        raise ValueError("unverified provider metadata")
    if not _COMMIT.match(commit or ""):
        raise ValueError("permalinks need a full commit id")
    if start_line < 1 or end_line < start_line:
        raise ValueError("bad line range")
    encoded = quote(path, safe="/")  # spaces, '#', '?' and unicode are percent-encoded
    frag = f"L{start_line}" if start_line == end_line else f"L{start_line}-L{end_line}"
    return f"https://github.com/{quote(owner)}/{quote(name)}/blob/{commit}/{encoded}#{frag}"
