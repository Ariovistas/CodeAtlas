"""Signed GitHub push webhooks and repository sync (plan C015)."""

import json

import pytest
from conftest import commit_file

from codeatlas.sync.webhook import sign


def _push(ws, repo="ledgerly", secret=None, ref="refs/heads/main", delivery="d-1", event="push", body=None,
          full_name=None):
    payload = {"ref": ref, "repository": {"full_name": full_name or "example/ledgerly"}}
    raw = body if body is not None else json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery}
    if secret is not None:
        headers["X-Hub-Signature-256"] = sign(secret, raw)
    return ws.handle_webhook(repo, raw, headers)


@pytest.fixture
def hooked(ws, ledgerly_repo):
    ws.import_repo(ledgerly_repo)
    secret = ws.rotate_webhook_secret("ledgerly")["secret"]
    return ws, ledgerly_repo, secret


def test_signed_push_queues_one_sync(hooked):
    ws, _, secret = hooked
    status, body = _push(ws, secret=secret)
    assert status == 202 and body["queued"]
    assert ws.job(body["job_id"])["kind"] == "sync"


def test_bad_or_missing_signature_is_rejected_and_audited(hooked):
    ws, _, secret = hooked
    assert _push(ws, secret="0" * 48)[0] == 401
    assert _push(ws, secret=None)[0] == 401
    assert any(a["action"] == "webhook.reject" for a in ws.audit_log())


def test_oversized_body_is_rejected_before_parsing(hooked):
    ws, _, secret = hooked
    big = b"{" + b" " * (ws.settings.webhook_max_bytes + 1) + b"}"
    assert _push(ws, secret=secret, body=big)[0] == 413


def test_ping_and_other_events(hooked):
    ws, _, secret = hooked
    assert _push(ws, secret=secret, event="ping")[0] == 202
    assert _push(ws, secret=secret, event="issues")[0] == 400


def test_duplicate_delivery_is_ignored(hooked):
    ws, _, secret = hooked
    assert _push(ws, secret=secret, delivery="same")[0] == 202
    status, body = _push(ws, secret=secret, delivery="same")
    assert status == 200 and "duplicate" in body["detail"]


def test_other_branch_is_ignored_when_tracking_a_branch(hooked):
    ws, _, secret = hooked
    ws.track("ledgerly", "main")
    status, body = _push(ws, secret=secret, ref="refs/heads/feature-x")
    assert status == 202 and "ignored" in body["detail"]


def test_delivery_for_another_github_repo_is_refused(hooked):
    ws, _, secret = hooked
    with ws.conn:
        ws.conn.execute("UPDATE repos SET provider='github', provider_owner='example', provider_name='ledgerly'")
    assert _push(ws, secret=secret, full_name="someone-else/ledgerly")[0] == 403
    assert _push(ws, secret=secret, full_name="Example/Ledgerly", delivery="d-2")[0] == 202


def test_unknown_repo_or_no_secret_is_404(ws, ledgerly_repo):
    assert _push(ws, repo="nope", secret="x")[0] == 404
    ws.import_repo(ledgerly_repo)
    assert _push(ws, secret="x")[0] == 404  # no webhook enrolled yet


def test_sync_after_new_commit_creates_a_new_snapshot(hooked):
    ws, repo, secret = hooked
    before = ws.repos()[0]["active_snapshot_id"]
    assert ws.sync_status("ledgerly")["up_to_date"]
    commit_file(repo, "ledgerly/discounts.py", 'def loyalty_discount(total):\n    """Five percent off."""\n'
                                               "    return total * 0.95\n", "add discounts")
    st = ws.sync_status("ledgerly")
    assert not st["up_to_date"]
    status, body = _push(ws, secret=secret, delivery="d-new")
    assert status == 202
    ws.run_jobs()
    after = ws.repos()[0]["active_snapshot_id"]
    assert after != before
    assert ws.search(after, "loyalty_discount")[0]["label"] == "loyalty_discount"
    assert ws.sync_status("ledgerly")["up_to_date"]


def test_sync_with_nothing_new_keeps_the_snapshot(hooked):
    ws, _, _ = hooked
    before = ws.repos()[0]["active_snapshot_id"]
    ws.submit_sync("ledgerly")
    ws.run_jobs()
    assert ws.repos()[0]["active_snapshot_id"] == before


def test_track_rejects_option_like_refs(hooked):
    ws, _, _ = hooked
    for bad in ("--upload-pack=x", "a b", ""):
        with pytest.raises(ValueError):
            ws.track("ledgerly", bad)
