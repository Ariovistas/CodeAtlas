"""Durable job queue for imports, syncs, evaluations and re-indexing (plan C009).

Jobs live in SQLite, so the queue survives restarts. A worker thread (inside
`codeatlas serve`) or `codeatlas worker --once` claims the oldest queued job,
reports stage and progress, and checks for cancellation between stages. A
cancelled or failed import rolls back its staging transaction, so the previous
snapshot stays active. Jobs left "running" by a crashed process are marked
failed on the next start, never reported as a success.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import traceback
from collections.abc import Callable

from .logs import log

TERMINAL = ("succeeded", "failed", "cancelled")

# Live state of jobs running in this process. An import holds one SQLite write
# transaction while it stages, so stage/progress and cancellation travel through
# memory while that transaction is open and are persisted between stages.
_live: dict[int, dict] = {}
_live_lock = threading.Lock()


class Cancelled(Exception):
    pass


def submit(conn: sqlite3.Connection, kind: str, params: dict, repo_id: int | None = None,
           requested_by: str = "local", dedup_key: str | None = None) -> tuple[int, bool]:
    """Queue a job. Returns (job_id, deduplicated)."""
    with conn:
        if dedup_key:
            row = conn.execute(
                "SELECT job_id FROM jobs WHERE dedup_key=? AND state IN ('queued','running')", (dedup_key,)
            ).fetchone()
            if row:
                return row[0], True
        cur = conn.execute(
            "INSERT INTO jobs (kind, repo_id, params_json, requested_by, dedup_key, created_at) VALUES (?,?,?,?,?,?)",
            (kind, repo_id, json.dumps(params), requested_by, dedup_key, time.time()),
        )
    log("job.queued", job_id=cur.lastrowid, kind=kind, repo_id=repo_id)
    return cur.lastrowid, False


def get(conn: sqlite3.Connection, job_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    return _row(row) if row else None


def _row(row: sqlite3.Row) -> dict:
    d = dict(row)
    with _live_lock:
        live = _live.get(d["job_id"])
        if live and d["state"] == "running":
            d["stage"], d["progress"] = live["stage"], live["progress"]
            d["cancel_requested"] = int(live["cancel"].is_set()) or d["cancel_requested"]
    d["params"] = json.loads(d.pop("params_json") or "{}")
    d["result"] = json.loads(d.pop("result_json") or "null")
    return d


def list_jobs(conn: sqlite3.Connection, limit: int = 50, repo_ids: set[int] | None = None) -> list[dict]:
    rows = conn.execute("SELECT * FROM jobs ORDER BY job_id DESC LIMIT ?", (limit * 4,)).fetchall()
    out = [_row(r) for r in rows if repo_ids is None or r["repo_id"] is None or r["repo_id"] in repo_ids]
    return out[:limit]


def request_cancel(conn: sqlite3.Connection, job_id: int) -> str:
    with _live_lock:
        live = _live.get(job_id)
    if live is not None:
        live["cancel"].set()  # the running job sees this at its next stage boundary
        return "cancel requested"
    with conn:
        row = conn.execute("SELECT state FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise LookupError("job not found")
        if row["state"] == "queued":
            conn.execute(
                "UPDATE jobs SET state='cancelled', stage='cancelled', finished_at=? WHERE job_id=?", (time.time(), job_id)
            )
            return "cancelled"
        if row["state"] == "running":
            conn.execute("UPDATE jobs SET cancel_requested=1 WHERE job_id=?", (job_id,))
            return "cancel requested"
        return row["state"]


def recover_stale(conn: sqlite3.Connection) -> int:
    with conn:
        n = conn.execute(
            "UPDATE jobs SET state='failed', stage='interrupted', error='worker stopped before the job finished; previous snapshot kept', "
            "finished_at=? WHERE state='running'",
            (time.time(),),
        ).rowcount
    if n:
        log("job.recovered_stale", count=n)
    return n


def counts(conn: sqlite3.Connection) -> dict:
    return {r["state"]: r["n"] for r in conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state")}


Handler = Callable[[dict, Callable[[str, float], None]], dict]


def run_next(conn: sqlite3.Connection, handlers: dict[str, Handler]) -> dict | None:
    """Claim and run the oldest queued job. Returns the finished job, or None if idle."""
    with conn:
        row = conn.execute("SELECT job_id, kind, params_json FROM jobs WHERE state='queued' ORDER BY job_id LIMIT 1").fetchone()
        if row is None:
            return None
        claimed = conn.execute(
            "UPDATE jobs SET state='running', stage='starting', started_at=? WHERE job_id=? AND state='queued'",
            (time.time(), row["job_id"]),
        ).rowcount
    if not claimed:
        return None
    job_id, kind = row["job_id"], row["kind"]
    params = json.loads(row["params_json"])
    t0 = time.monotonic()
    log("job.started", job_id=job_id, kind=kind)

    live = {"stage": "starting", "progress": 0.0, "cancel": threading.Event()}
    with _live_lock:
        _live[job_id] = live

    def progress(stage: str, fraction: float) -> None:
        live["stage"], live["progress"] = stage, round(min(max(fraction, 0.0), 1.0), 3)
        if not conn.in_transaction:
            with conn:
                conn.execute("UPDATE jobs SET stage=?, progress=? WHERE job_id=?", (stage, live["progress"], job_id))
            if conn.execute("SELECT cancel_requested FROM jobs WHERE job_id=?", (job_id,)).fetchone()[0]:
                live["cancel"].set()
        if live["cancel"].is_set():
            raise Cancelled(f"cancelled during {stage}")

    try:
        handler = handlers.get(kind)
        if handler is None:
            raise ValueError(f"unknown job kind '{kind}'")
        result = handler(params, progress)
        state, stage, err = "succeeded", "done", None
    except Cancelled as exc:
        result, state, stage, err = None, "cancelled", "cancelled", str(exc)
    except Exception as exc:  # noqa: BLE001 - recorded on the job, never swallowed silently
        result, state, stage, err = None, "failed", "failed", f"{type(exc).__name__}: {exc}"
        log("job.error", job_id=job_id, kind=kind, error_type=type(exc).__name__, where=traceback.format_exc(limit=2).splitlines()[-1])
    with _live_lock:
        _live.pop(job_id, None)
    with conn:
        conn.execute(
            "UPDATE jobs SET state=?, stage=?, progress=CASE WHEN ?='succeeded' THEN 1 ELSE progress END, error=?, result_json=?, finished_at=? WHERE job_id=?",
            (state, stage, state, err, json.dumps(result, default=str), time.time(), job_id),
        )
    log("job.finished", job_id=job_id, kind=kind, state=state, elapsed_s=round(time.monotonic() - t0, 3))
    return get(conn, job_id)


class Worker(threading.Thread):
    """Background thread with its own SQLite connection (used for both the job rows and the work)."""

    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], handlers_factory, poll_s: float = 0.5):
        super().__init__(name="codeatlas-worker", daemon=True)
        self._conn_factory, self._handlers_factory, self.poll_s = conn_factory, handlers_factory, poll_s
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        conn = self._conn_factory()
        handlers = self._handlers_factory(conn)
        while not self._stop_event.is_set():
            try:
                done = run_next(conn, handlers)
            except sqlite3.OperationalError as exc:  # e.g. database briefly locked
                log("worker.retry", error=str(exc))
                done = None
            if done is None:
                self._stop_event.wait(self.poll_s)
