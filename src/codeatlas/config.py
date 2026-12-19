"""Settings, read from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _roots_from_env() -> list[Path]:
    raw = os.environ.get("CODEATLAS_ROOTS", "")
    if raw.strip():
        return [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]
    return [Path.cwd().resolve()]


@dataclass
class Settings:
    # Where the SQLite workspace lives.
    home: Path = field(default_factory=lambda: Path(os.environ.get("CODEATLAS_HOME", ".codeatlas")).expanduser())
    # Only repositories under these folders may be imported.
    roots: list[Path] = field(default_factory=_roots_from_env)
    # Optional bearer token for the HTTP API. Empty means local, no token.
    api_token: str = field(default_factory=lambda: os.environ.get("CODEATLAS_API_TOKEN", ""))
    # Answer backend: "auto" (try Ollama, else evidence-only), "ollama", "openai", "none".
    llm_backend: str = field(default_factory=lambda: os.environ.get("CODEATLAS_LLM", "auto"))
    ollama_host: str = field(default_factory=lambda: os.environ.get("CODEATLAS_OLLAMA_HOST", "http://127.0.0.1:11434"))
    model: str = field(default_factory=lambda: os.environ.get("CODEATLAS_MODEL", "qwen2.5-coder:1.5b"))
    # Optional OpenAI-compatible endpoint, used only when you set a key.
    openai_base_url: str = field(default_factory=lambda: os.environ.get("CODEATLAS_OPENAI_BASE_URL", "https://api.openai.com/v1"))
    openai_api_key: str = field(default_factory=lambda: os.environ.get("CODEATLAS_OPENAI_API_KEY", ""))
    openai_model: str = field(default_factory=lambda: os.environ.get("CODEATLAS_OPENAI_MODEL", "gpt-4o-mini"))
    llm_timeout_s: float = field(default_factory=lambda: float(os.environ.get("CODEATLAS_LLM_TIMEOUT", "90")))

    # Login: "auto" turns on sign-in as soon as a user exists; "off" keeps single-user local mode.
    auth_mode: str = field(default_factory=lambda: os.environ.get("CODEATLAS_AUTH", "auto"))
    session_ttl_s: int = field(default_factory=lambda: int(os.environ.get("CODEATLAS_SESSION_TTL", str(12 * 3600))))
    # Set to 1 when served over HTTPS so the session cookie is marked Secure.
    secure_cookies: bool = field(default_factory=lambda: os.environ.get("CODEATLAS_SECURE_COOKIES", "0") == "1")
    # Dense lane: "hash-v1" (built in, no download) or "ollama:<embedding model>".
    embedding_profile: str = field(default_factory=lambda: os.environ.get("CODEATLAS_EMBEDDINGS", "hash-v1"))
    # Background worker for import/sync jobs inside `codeatlas serve`.
    run_worker: bool = field(default_factory=lambda: os.environ.get("CODEATLAS_WORKER", "1") == "1")
    # Largest webhook body accepted (bytes).
    webhook_max_bytes: int = 64 * 1024
    # Structured JSON logs (job ids, stages, counts, timings; never source text).
    # Extra host names that count as "this machine" in local single-user mode (comma-separated).
    local_hosts: tuple[str, ...] = field(default_factory=lambda: tuple(
        h.strip().lower() for h in os.environ.get("CODEATLAS_LOCAL_HOSTS", "").split(",") if h.strip()))
    log_level: str = field(default_factory=lambda: os.environ.get("CODEATLAS_LOG_LEVEL", "INFO"))

    # Snapshot limits from the plan (S00 target environment).
    max_file_bytes: int = 1024 * 1024
    max_files: int = 50_000

    @property
    def db_path(self) -> Path:
        return self.home / "codeatlas.db"


def get_settings() -> Settings:
    return Settings()
