"""HTTP surface with sign-in on: cookies, CSRF, throttling, roles, jobs, webhooks."""

import json

import pytest
from fastapi.testclient import TestClient

from codeatlas.api.app import create_app
from codeatlas.sync.webhook import sign

PW = "correct-horse-battery"  # test-only password


@pytest.fixture
def app_ws(ledgerly_ws):
    ws, old, new = ledgerly_ws
    ws.settings.secure_cookies = False  # TestClient speaks plain http
    ws.add_user("admin", PW, is_admin=True)
    ws.add_user("rita", PW)
    return ws, old, new


def _login(c, user="admin"):
    r = c.post("/api/auth/login", json={"username": user, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["csrf"]


def test_sign_in_is_required_once_users_exist(app_ws):
    ws, *_ = app_ws
    c = TestClient(create_app(ws))
    assert c.get("/api/auth/me").json() == {"authenticated": False, "mode": "sign-in"}
    assert c.get("/api/repos").status_code == 401
    assert c.get("/api/health").status_code == 200  # health stays open, but filtered
    assert "db_bytes" not in c.get("/api/health").json()


def test_cookie_session_and_csrf(app_ws):
    ws, _, new = app_ws
    c = TestClient(create_app(ws))
    csrf = _login(c)
    cookie = c.cookies.get("codeatlas_session")
    assert cookie and ws.conn.execute("SELECT COUNT(*) FROM sessions WHERE token_hash=?", (cookie,)).fetchone()[0] == 0
    me = c.get("/api/auth/me").json()
    assert me["authenticated"] and me["username"] == "admin" and me["csrf"] == csrf
    sid = new["snapshot_id"]
    assert c.post(f"/api/snapshots/{sid}/ask", json={"question": "refund"}).status_code == 403  # no CSRF header
    ok = c.post(f"/api/snapshots/{sid}/ask", json={"question": "refund"}, headers={"X-CSRF-Token": csrf})
    assert ok.status_code == 200
    assert c.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert c.get("/api/repos").status_code == 401


def test_wrong_password_then_throttle(app_ws):
    ws, *_ = app_ws
    c = TestClient(create_app(ws))
    codes = [c.post("/api/auth/login", json={"username": "rita", "password": "nope-nope-nope"}).status_code
             for _ in range(6)]
    assert codes[0] == 401 and codes[-1] == 429
    assert c.post("/api/auth/login", json={"username": "rita", "password": PW}).status_code == 429


def test_reader_sees_only_granted_repos_and_cannot_delete(app_ws):
    ws, _, new = app_ws
    c = TestClient(create_app(ws))
    _login(c, "rita")
    assert c.get("/api/repos").json() == []
    assert c.get(f"/api/snapshots/{new['snapshot_id']}/files").status_code == 404
    ws.grant("ledgerly", "rita", "reader")
    assert [r["name"] for r in c.get("/api/repos").json()] == ["ledgerly"]
    csrf = c.get("/api/auth/me").json()["csrf"]
    assert c.delete("/api/repos/ledgerly", headers={"X-CSRF-Token": csrf}).status_code == 403
    assert c.get("/api/users").status_code == 403


def test_bearer_token_still_works_for_automation(app_ws):
    ws, *_ = app_ws
    ws.settings.api_token = "test-token-not-secret"
    c = TestClient(create_app(ws))
    assert c.get("/api/repos", headers={"Authorization": "Bearer test-token-not-secret"}).status_code == 200
    assert c.get("/api/repos", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_jobs_and_import_endpoints(app_ws, ledgerly_repo):
    ws, *_ = app_ws
    c = TestClient(create_app(ws))
    h = {"X-CSRF-Token": _login(c)}
    r = c.post("/api/import", json={"path": str(ledgerly_repo), "ref": "HEAD~1", "name": "ledgerly-old"}, headers=h)
    assert r.status_code == 202
    jid = r.json()["job_id"]
    assert c.get(f"/api/jobs/{jid}").json()["state"] == "queued"
    assert c.post(f"/api/jobs/{jid}/cancel", headers=h).json()["state"] == "cancelled"
    r = c.post("/api/import?wait=true", json={"path": str(ledgerly_repo), "ref": "HEAD~1", "name": "ledgerly-old"},
               headers=h)
    assert r.status_code == 202 and r.json()["repo"] == "ledgerly-old" and r.json()["snapshot_id"]
    assert any(j["job_id"] == jid for j in c.get("/api/jobs").json())


def test_webhook_endpoint_needs_no_session_but_a_signature(app_ws):
    ws, *_ = app_ws
    secret = ws.rotate_webhook_secret("ledgerly")["secret"]
    c = TestClient(create_app(ws))
    body = json.dumps({"ref": "refs/heads/main", "repository": {"full_name": "example/ledgerly"}}).encode()
    hdr = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "abc", "Content-Type": "application/json"}
    assert c.post("/api/webhooks/github/ledgerly", content=body, headers=hdr).status_code == 401
    hdr["X-Hub-Signature-256"] = sign(secret, body)
    r = c.post("/api/webhooks/github/ledgerly", content=body, headers=hdr)
    assert r.status_code == 202, r.text
    assert r.json()["queued"]


def test_search_endpoint_reports_lanes_and_filters(app_ws):
    ws, _, new = app_ws
    c = TestClient(create_app(ws))
    _login(c)
    res = c.get(f"/api/snapshots/{new['snapshot_id']}/search",
                params={"q": "refund invoice", "mode": "hybrid", "lang": "python", "rerank": "true"}).json()
    assert res["hits"] and res["lanes"]["lexical"] > 0
    assert all(h["path"].endswith(".py") for h in res["hits"])
    assert c.get(f"/api/snapshots/{new['snapshot_id']}/search", params={"q": "x", "mode": "bogus"}).status_code in (400, 422)


def test_audit_log_and_users_for_admin(app_ws):
    ws, *_ = app_ws
    c = TestClient(create_app(ws))
    h = {"X-CSRF-Token": _login(c)}
    assert {u["username"] for u in c.get("/api/users").json()} == {"admin", "rita"}
    assert c.post("/api/users/rita/disable", headers=h).status_code == 200
    actions = [a["action"] for a in c.get("/api/audit").json()]
    assert "auth.login" in actions and "user.disable" in actions
    blob = json.dumps(c.get("/api/audit").json())
    assert PW not in blob


def test_unknown_api_path_is_404_not_the_app(app_ws):
    ws, *_ = app_ws
    c = TestClient(create_app(ws))
    assert c.get("/api/does-not-exist").status_code in (401, 404)
    assert c.get("/some/client/route").status_code == 200
