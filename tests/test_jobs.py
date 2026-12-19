"""Durable jobs: queue, dedup, progress, cancel, stale recovery (plan C008)."""

import threading

from codeatlas import jobs


def test_import_runs_as_a_job_with_progress(ws, ledgerly_repo):
    sub = ws.submit_import(str(ledgerly_repo))
    assert not sub["deduplicated"]
    assert ws.submit_import(str(ledgerly_repo))["job_id"] == sub["job_id"]  # same request coalesces
    assert ws.job(sub["job_id"])["state"] == "queued"
    done = ws.run_jobs()
    assert [j["state"] for j in done] == ["succeeded"]
    j = ws.job(sub["job_id"])
    assert j["progress"] == 1 and j["result"]["repo"] == "ledgerly"
    assert ws.repos()[0]["active_snapshot_id"] == j["result"]["snapshot_id"]


def test_failed_job_records_error_and_keeps_previous_snapshot(ws, ledgerly_repo):
    first = ws.import_repo(ledgerly_repo, "HEAD~1")
    jid = ws.submit_import(str(ledgerly_repo), ref="no-such-branch")["job_id"]
    ws.run_jobs()
    j = ws.job(jid)
    assert j["state"] == "failed" and j["error"]
    assert ws.repos()[0]["active_snapshot_id"] == first["snapshot_id"]


def test_cancel_queued_job(ws, ledgerly_repo):
    jid = ws.submit_import(str(ledgerly_repo))["job_id"]
    assert ws.cancel_job(jid)["state"] == "cancelled"
    assert ws.run_jobs() == []
    assert ws.repos() == []


def test_cancel_running_job_stops_at_next_stage_and_leaves_no_snapshot(ws, ledgerly_repo):
    jid = ws.submit_import(str(ledgerly_repo))["job_id"]
    handlers = ws.handlers(ws.conn)
    real = handlers["import"]

    def import_then_cancel(params, progress):
        def spy(stage, frac):
            if stage.startswith("chunking"):
                jobs.request_cancel(ws.conn, jid)
            progress(stage, frac)
        return real(params, spy)

    handlers["import"] = import_then_cancel
    done = jobs.run_next(ws.conn, handlers)
    assert done["state"] == "cancelled" and "cancelled during" in done["error"]
    assert ws.conn.execute("SELECT COUNT(*) FROM snapshots WHERE state='READY'").fetchone()[0] == 0


def test_stale_running_jobs_fail_on_restart(ws):
    jid, _ = jobs.submit(ws.conn, "import", {"path": "/nowhere"})
    with ws.conn:
        ws.conn.execute("UPDATE jobs SET state='running' WHERE job_id=?", (jid,))
    assert jobs.recover_stale(ws.conn) == 1
    j = jobs.get(ws.conn, jid)
    assert j["state"] == "failed" and "previous snapshot kept" in j["error"]


def test_unknown_job_kind_fails_cleanly(ws):
    jid, _ = jobs.submit(ws.conn, "mystery", {})
    j = jobs.run_next(ws.conn, {})
    assert j["job_id"] == jid and j["state"] == "failed" and "unknown job kind" in j["error"]


def test_background_worker_thread_runs_jobs(tmp_path, settings, ledgerly_repo):
    from codeatlas import db
    from codeatlas.workspace import Workspace

    ws = Workspace(settings, llm=None)  # file-backed database, shared with the worker's own connection
    jid = ws.submit_import(str(ledgerly_repo))["job_id"]
    finished = threading.Event()

    def handlers_factory(conn):
        hs = ws.handlers(conn)
        real = hs["import"]

        def wrapped(params, progress):
            try:
                return real(params, progress)
            finally:
                finished.set()
        hs["import"] = wrapped
        return hs

    w = jobs.Worker(lambda: db.connect(settings.db_path), handlers_factory, poll_s=0.05)
    w.start()
    assert finished.wait(30)
    w.stop()
    w.join(5)
    for _ in range(100):
        if ws.job(jid)["state"] == "succeeded":
            break
        threading.Event().wait(0.05)
    assert ws.job(jid)["state"] == "succeeded"
