"""Accounts, sessions, roles and audit (plan C001-C002, T001-T006)."""

import pytest

from codeatlas import auth
from codeatlas.auth import AuthError, Principal, Throttled

PW = "correct-horse-battery"  # test-only password


def test_password_hash_is_salted_and_verifies():
    a, b = auth.hash_password(PW), auth.hash_password(PW)
    assert a != b and a.startswith("scrypt$")
    assert auth.verify_password(PW, a) and not auth.verify_password("wrong-password", a)
    assert not auth.verify_password(PW, "garbage")


def test_short_passwords_and_bad_usernames_are_rejected(ws):
    with pytest.raises(ValueError):
        auth.create_user(ws.conn, "alice", "short")
    with pytest.raises(ValueError):
        auth.create_user(ws.conn, "Bad Name!", PW)


def test_login_session_and_logout(ws):
    auth.create_user(ws.conn, "alice", PW)
    p = auth.authenticate(ws.conn, "Alice", PW)
    assert p.username == "alice" and not p.is_admin
    token, csrf = auth.create_session(ws.conn, p, ttl_s=60)
    got, got_csrf = auth.session_principal(ws.conn, token)
    assert got.username == "alice" and got_csrf == csrf
    # Only a hash of the token is stored.
    assert token not in [r[0] for r in ws.conn.execute("SELECT token_hash FROM sessions")]
    auth.end_session(ws.conn, token)
    with pytest.raises(AuthError):
        auth.session_principal(ws.conn, token)


def test_expired_session_is_refused(ws):
    auth.create_user(ws.conn, "alice", PW)
    p = auth.authenticate(ws.conn, "alice", PW)
    token, _ = auth.create_session(ws.conn, p, ttl_s=10, now=1000.0)
    with pytest.raises(AuthError):
        auth.session_principal(ws.conn, token, now=1011.0)


def test_failed_logins_are_throttled(ws):
    auth.create_user(ws.conn, "alice", PW)
    for _ in range(auth.MAX_FAILURES):
        with pytest.raises(AuthError):
            auth.authenticate(ws.conn, "alice", "wrong-password")
    with pytest.raises(Throttled):
        auth.authenticate(ws.conn, "alice", PW)  # even the right password waits


def test_disabled_user_cannot_sign_in_and_sessions_end(ws):
    auth.create_user(ws.conn, "alice", PW)
    token, _ = auth.create_session(ws.conn, auth.authenticate(ws.conn, "alice", PW), 60)
    auth.set_disabled(ws.conn, "alice", True)
    with pytest.raises(AuthError):
        auth.authenticate(ws.conn, "alice", PW)
    with pytest.raises(AuthError):
        auth.session_principal(ws.conn, token)


def test_roles_hide_repositories_from_strangers(indexed):
    ws, _, new = indexed
    auth.create_user(ws.conn, "alice", PW)
    auth.create_user(ws.conn, "bob", PW)
    repo_id = ws.conn.execute("SELECT repo_id FROM repos").fetchone()[0]
    auth.grant(ws.conn, repo_id, "alice", "reader")
    alice = auth.authenticate(ws.conn, "alice", PW)
    bob = auth.authenticate(ws.conn, "bob", PW)
    assert auth.role_for(ws.conn, alice, repo_id) == "reader"
    assert auth.role_for(ws.conn, bob, repo_id) is None
    assert ws.repos(bob) == [] and len(ws.repos(alice)) == 1
    # Not found and forbidden look the same to someone without access.
    from codeatlas.workspace import NotFound

    with pytest.raises(NotFound, match="not found"):
        ws.search(new["snapshot_id"], "discount", p=bob)
    with pytest.raises(NotFound, match="not found"):
        ws.search(999, "discount", p=bob)
    # A reader can read but not administer.
    assert ws.search(new["snapshot_id"], "discount", p=alice)
    with pytest.raises(AuthError):
        ws.grant("tinyshop", "bob", "reader", p=alice)


def test_owner_can_grant_and_revoke(indexed):
    ws, _, _ = indexed
    auth.create_user(ws.conn, "olivia", PW)
    auth.create_user(ws.conn, "bob", PW)
    ws.grant("tinyshop", "olivia", "owner")
    olivia = auth.authenticate(ws.conn, "olivia", PW)
    ws.grant("tinyshop", "bob", "reader", p=olivia)
    assert {g["username"] for g in ws.grants("tinyshop", p=olivia)} == {"olivia", "bob"}
    ws.revoke("tinyshop", "bob", p=olivia)
    bob = auth.authenticate(ws.conn, "bob", PW)
    assert ws.repos(bob) == []


def test_only_admins_add_repositories(ws, demo_repo):
    auth.create_user(ws.conn, "alice", PW)
    alice = auth.authenticate(ws.conn, "alice", PW)
    with pytest.raises(AuthError):
        ws.import_repo(demo_repo, p=alice)
    admin_id = auth.create_user(ws.conn, "root", PW, is_admin=True)
    root = Principal("root", admin_id, True, "session")
    ws.import_repo(demo_repo, p=root)
    # The admin who imported becomes an owner.
    assert ws.repos(root)[0]["role"] == "owner"


def test_audit_log_never_stores_source_or_secrets(indexed):
    ws, _, new = indexed
    ws.ask(new["snapshot_id"], "where is the discount applied?")
    auth.audit(ws.conn, "local", "test.event", "ok", None, password="hunter2-test", text="secret source", kept="yes")
    rows = ws.audit_log()
    assert any(r["action"] == "qa.ask" for r in rows)
    blob = repr(rows)
    assert "hunter2-test" not in blob and "secret source" not in blob and "discount applied" not in blob
    assert any(r.get("detail", {}).get("kept") == "yes" for r in rows)
