"""Immutable Git snapshot acquisition (plan C001/C002).

Reads committed objects only: no checkout, no hooks, no working tree, no
execution of repository content. Paths are kept as Git paths and never
materialized on the host.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..config import Settings
from .coordinates import EncodingError, decode_source, sha256_hex

LANGUAGES = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".toml": "text",
    ".json": "text",
    ".yaml": "text",
    ".yml": "text",
    ".cfg": "text",
    ".ini": "text",
}


class SnapshotError(RuntimeError):
    pass


@dataclass
class ManifestEntry:
    path: str
    mode: str
    oid: str | None
    size: int
    language: str | None
    eligible: bool
    reason: str | None = None
    sha256: str | None = None
    content: bytes | None = None


@dataclass
class Snapshot:
    commit_oid: str
    ref: str
    entries: list[ManifestEntry]

    @property
    def manifest_sha256(self) -> str:
        lines = "".join(
            f"{e.path}\0{e.mode}\0{e.oid or ''}\0{e.size}\n" for e in sorted(self.entries, key=lambda e: e.path)
        )
        return sha256_hex(lines.encode("utf-8", "surrogateescape"))


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_REPLACE_OBJECTS="1",
        LC_ALL="C",
    )
    return env


# Neutralize repo-config features that could run commands or rewrite objects.
_SAFE_CFG = [
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.sshCommand=false",
    "-c", "protocol.allow=never",
]


def _git(repo: Path, *args: str, input_bytes: bytes | None = None, timeout: float = 60) -> bytes:
    cmd = ["git", *_SAFE_CFG, "-C", str(repo), *args]
    try:
        proc = subprocess.run(
            cmd, input=input_bytes, capture_output=True, env=_git_env(), timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise SnapshotError(f"git {args[0]} timed out") from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SnapshotError(f"git {args[0]} failed: {msg[-1] if msg else proc.returncode}")
    return proc.stdout


def check_approved(path: Path, settings: Settings) -> Path:
    resolved = path.expanduser().resolve()
    for root in settings.roots:
        if resolved == root or root in resolved.parents:
            return resolved
    roots = ", ".join(str(r) for r in settings.roots)
    raise SnapshotError(f"{resolved} is outside the approved roots ({roots}). Set CODEATLAS_ROOTS to allow it.")


def _path_problem(path: str) -> str | None:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return "control characters in path"
    if "\\" in path:
        return "backslash in path"
    if any(part in ("", ".", "..") for part in PurePosixPath(path).parts) or path.startswith("/"):
        return "unsafe path segment"
    return None


def resolve_commit(repo: Path, ref: str, settings: Settings) -> str:
    """Resolve a ref to one commit id. Everything after this reads that commit only,
    so a branch that moves during an import cannot mix two commits."""
    repo = check_approved(repo, settings)
    if not repo.is_dir():
        raise SnapshotError(f"{repo} is not a directory")
    if ref.startswith("-") or any(ord(c) < 33 for c in ref) or len(ref) > 200:
        raise SnapshotError("invalid ref")
    return _git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()


def origin_url(repo: Path, settings: Settings) -> str | None:
    """The configured `origin` URL, read as data (no hooks or helpers run)."""
    repo = check_approved(repo, settings)
    try:
        return _git(repo, "config", "--get", "remote.origin.url").decode().strip() or None
    except SnapshotError:
        return None


def read_snapshot(repo: Path, ref: str, settings: Settings) -> Snapshot:
    commit = resolve_commit(repo, ref, settings)
    repo = check_approved(repo, settings)

    raw = _git(repo, "ls-tree", "-r", "-z", "-l", "--full-tree", commit)
    entries: list[ManifestEntry] = []
    wanted: list[ManifestEntry] = []
    seen_lower: dict[str, str] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, _, path_b = record.partition(b"\t")
        mode, otype, oid, size_s = meta.decode().split()
        path = path_b.decode("utf-8", "surrogateescape")
        size = int(size_s) if size_s != "-" else 0
        ext = PurePosixPath(path).suffix.lower()
        lang = LANGUAGES.get(ext)
        entry = ManifestEntry(path=path, mode=mode, oid=oid, size=size, language=lang, eligible=False)
        if otype == "commit":
            entry.reason = "submodule (not followed)"
        elif mode == "120000":
            entry.reason = "symlink (not dereferenced)"
        elif problem := _path_problem(path):
            entry.reason = problem
        elif path.lower() in seen_lower:
            entry.reason = f"case collision with {seen_lower[path.lower()]}"
        elif lang is None:
            entry.reason = "unsupported file type"
        elif size > settings.max_file_bytes:
            entry.reason = "larger than 1 MiB limit"
        elif len(wanted) >= settings.max_files:
            entry.reason = "file count limit reached"
        else:
            entry.eligible = True
            wanted.append(entry)
        seen_lower.setdefault(path.lower(), path)
        entries.append(entry)

    _read_blobs(repo, wanted)
    return Snapshot(commit_oid=commit, ref=ref, entries=entries)


def _read_blobs(repo: Path, wanted: list[ManifestEntry]) -> None:
    """Read eligible blobs in one bounded `git cat-file --batch` call."""
    if not wanted:
        return
    request = "".join(f"{e.oid}\n" for e in wanted).encode()
    out = _git(repo, "cat-file", "--batch", input_bytes=request, timeout=300)
    pos = 0
    for entry in wanted:
        header_end = out.index(b"\n", pos)
        oid, otype, size_s = out[pos:header_end].decode().split()
        size = int(size_s)
        if oid != entry.oid or otype != "blob":
            raise SnapshotError(f"unexpected object for {entry.path}")
        start = header_end + 1
        data = out[start : start + size]
        pos = start + size + 1
        entry.sha256 = sha256_hex(data)
        if b"\0" in data[:8000]:
            entry.eligible, entry.reason = False, "binary content"
            continue
        try:
            decode_source(data)
        except EncodingError as exc:
            entry.eligible, entry.reason = False, f"encoding: {exc}"
            continue
        entry.content = data
