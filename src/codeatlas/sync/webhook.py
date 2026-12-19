"""Signed GitHub push deliveries (plan C015).

The delivery is only a hint that the tracked branch may have moved. It is
never trusted as a commit id or as authorization: a valid delivery just
queues the normal sync job, which reads the enrolled origin itself.

Checks, in order: body size limit, HMAC-SHA256 over the raw body with a
constant-time comparison, event type, repository identity, tracked ref, and
delivery-id de-duplication. Any failure is rejected without doing work.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass


class WebhookRejected(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


@dataclass
class Delivery:
    repo_id: int
    repo_name: str
    delivery_id: str
    ref: str


def new_secret() -> str:
    return secrets.token_hex(24)


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _branch(ref: str) -> str:
    return ref.removeprefix("refs/heads/")


def verify_delivery(conn: sqlite3.Connection, repo_name: str, body: bytes, headers: dict[str, str],
                    max_bytes: int) -> Delivery:
    h = {k.lower(): v for k, v in headers.items()}
    if len(body) > max_bytes:
        raise WebhookRejected(413, "body too large")
    repo = conn.execute(
        "SELECT repo_id, name, webhook_secret, tracked_ref, provider_owner, provider_name, deleted_at FROM repos WHERE name=?",
        (repo_name,),
    ).fetchone()
    if repo is None or repo["deleted_at"] is not None or not repo["webhook_secret"]:
        raise WebhookRejected(404, "no webhook configured for this repository")
    given = h.get("x-hub-signature-256", "")
    if not given or not hmac.compare_digest(given.encode(), sign(repo["webhook_secret"], body).encode()):
        raise WebhookRejected(401, "bad or missing signature")
    event = h.get("x-github-event", "")
    if event == "ping":
        raise WebhookRejected(202, "ping accepted, nothing to do")
    if event != "push":
        raise WebhookRejected(400, f"event '{event}' is not handled")
    delivery_id = h.get("x-github-delivery", "")
    if not delivery_id or len(delivery_id) > 100:
        raise WebhookRejected(400, "missing delivery id")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise WebhookRejected(400, "body is not JSON") from exc
    full_name = ((payload.get("repository") or {}).get("full_name") or "")
    if repo["provider_owner"] and full_name.lower() != f"{repo['provider_owner']}/{repo['provider_name']}".lower():
        raise WebhookRejected(403, "delivery is for a different repository")
    ref = payload.get("ref") or ""
    tracked = repo["tracked_ref"]
    if tracked not in ("HEAD", "") and _branch(ref) != _branch(tracked):
        raise WebhookRejected(202, f"push to {ref or '?'} ignored; tracking {tracked}")
    with conn:
        dup = conn.execute("SELECT 1 FROM webhook_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
        if dup:
            raise WebhookRejected(200, "duplicate delivery ignored")
        conn.execute(
            "INSERT INTO webhook_deliveries (delivery_id, repo_id, received_at, outcome) VALUES (?,?,?, 'queued')",
            (delivery_id, repo["repo_id"], time.time()),
        )
    return Delivery(repo["repo_id"], repo["name"], delivery_id, ref)
