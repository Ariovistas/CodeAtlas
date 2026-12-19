"""Model adapters. No tools, no network beyond the configured endpoint.

- Ollama (default, local, free): http://127.0.0.1:11434
- Any OpenAI-compatible endpoint, only if you set your own API key.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Protocol

from ..config import Settings

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "insufficient_evidence"]},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "evidence_ids"],
            },
        },
        "limitations": {"type": "string"},
    },
    "required": ["status", "claims", "limitations"],
}


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    name: str

    def complete(self, system: str, user: str) -> str: ...


def _post(url: str, payload: dict, timeout: float, headers: dict | None = None) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - configured endpoint only
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise LLMError(f"model request failed: {exc}") from exc


class OllamaLLM:
    def __init__(self, host: str, model: str, timeout: float):
        self.host, self.model, self.timeout = host.rstrip("/"), model, timeout
        self.name = f"ollama:{model}"

    def complete(self, system: str, user: str) -> str:
        data = _post(
            f"{self.host}/api/chat",
            {
                "model": self.model,
                "stream": False,
                "format": ANSWER_SCHEMA,
                "options": {"temperature": 0, "num_predict": 700},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
            self.timeout,
        )
        return data.get("message", {}).get("content", "")

    def available(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.host}/api/tags", timeout=1.5) as resp:  # noqa: S310
                tags = json.loads(resp.read().decode())
        except Exception:
            return False
        names = {m.get("name", "") for m in tags.get("models", [])}
        return self.model in names or f"{self.model}:latest" in names


class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float):
        self.base_url, self.api_key, self.model, self.timeout = base_url.rstrip("/"), api_key, model, timeout
        self.name = f"openai-compatible:{model}"

    def complete(self, system: str, user: str) -> str:
        data = _post(
            f"{self.base_url}/chat/completions",
            {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
            self.timeout,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise LLMError("unexpected response shape") from exc


def choose_llm(settings: Settings) -> LLM | None:
    """auto: an OpenAI-compatible endpoint if you set a key, else a local Ollama model if it is
    running, else the built-in extractive answerer. `none` returns verified evidence only."""
    from .extractive import ExtractiveAnswerer

    backend = settings.llm_backend.lower()
    if backend == "none":
        return None
    if backend == "extractive":
        return ExtractiveAnswerer()
    if backend == "openai" or (backend == "auto" and settings.openai_api_key):
        if not settings.openai_api_key:
            raise LLMError("CODEATLAS_LLM=openai needs CODEATLAS_OPENAI_API_KEY")
        return OpenAICompatLLM(settings.openai_base_url, settings.openai_api_key, settings.openai_model, settings.llm_timeout_s)
    ollama = OllamaLLM(settings.ollama_host, settings.model, settings.llm_timeout_s)
    if backend == "ollama":
        return ollama
    return ollama if ollama.available() else ExtractiveAnswerer()
