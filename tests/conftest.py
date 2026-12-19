import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

from codeatlas import db
from codeatlas.config import Settings
from codeatlas.workspace import Workspace

# Starlette's TestClient sends "Host: testserver"; let local mode treat it as this machine.
os.environ.setdefault("CODEATLAS_LOCAL_HOSTS", "testserver")

ROOT = Path(__file__).resolve().parents[1]


def _load_demo():
    spec = importlib.util.spec_from_file_location("make_demo_repo", ROOT / "scripts" / "make_demo_repo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def settings(tmp_path):
    return Settings(home=tmp_path / "ws", roots=[tmp_path], llm_backend="none")


@pytest.fixture
def demo_repo(tmp_path):
    return _load_demo().make(tmp_path / "tinyshop")


@pytest.fixture
def ws(settings):
    return Workspace(settings, conn=db.connect(":memory:"), llm=None)


@pytest.fixture
def indexed(ws, demo_repo):
    old = ws.import_repo(demo_repo, "HEAD~1")
    new = ws.import_repo(demo_repo, "HEAD")
    return ws, old, new


def make_repo(path: Path, files: dict[str, bytes | str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    env_args = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    for rel, content in files.items():
        p = path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            content = content.encode()
        p.write_bytes(content)
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), *env_args, "commit", "-q", "-m", "fixture"], check=True)
    return path


@pytest.fixture
def ledgerly_repo(tmp_path):
    from codeatlas.fixtures import ledgerly

    return ledgerly.make(tmp_path / "ledgerly")


@pytest.fixture
def ledgerly_ws(ws, ledgerly_repo):
    """Workspace with Ledgerly's first and last commits indexed: (ws, old, new)."""
    old = ws.import_repo(ledgerly_repo, "HEAD~2")
    new = ws.import_repo(ledgerly_repo, "HEAD")
    return ws, old, new


def commit_file(repo: Path, rel: str, text: str, message: str = "change") -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    env_args = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), *env_args, "commit", "-q", "-m", message], check=True)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
