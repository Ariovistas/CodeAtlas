"""Users, per-repository grants, sessions and the audit log (plan C001).

Roles
  admin   - global: may enroll repositories and manage users
  owner   - per repository: sync, export, delete and manage that repository's grants
  reader  - per repository: browse, search and ask

Passwords use scrypt from the Python standard library (the plan names Argon2id;
scrypt is the memory-hard stdlib alternative so the project has no native
dependency). Session tokens are opaque random values; only their SHA-256 is
stored. Every state-changing request also needs the per-session CSRF token.

When no user exists and CODEATLAS_AUTH=auto, CodeAtlas runs in single-user local
mode: every request acts as the local administrator. Adding the first user turns
sign-in on.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
MAX_FAILURES = 5
FAILURE_WINDOW_S = 15 * 60
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,31}$")
ROLES = ("owner", "reader")


class AuthError(PermissionError):
    """Wrong credentials, missing session or missing permission."""


class Throttled(AuthError):
    pass


@dataclass(frozen=True)
class Principal:
    username: str
    user_id: int | None
    is_admin: bool
    via: str  # "local" | "session" | "token"

    @property
    def label(self) -> str:
        return self.username


LOCAL_ADMIN = Principal("local", None, True, "local")
TOKEN_ADMIN = Principal("api-token", None, True, "token")


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc, base64.b64decode(digest))


# ---------------------------------------------------------------- users
def users_exist(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM users WHERE disabled = 0 LIMIT 1").fetchone() is not None


def create_user(conn: sqlite3.Connection, username: str, password: str, is_admin: bool = False) -> int:
    username = username.strip().lower()
    if not USERNAME_RE.match(username):
        raise ValueError("username: 2-32 chars, lowercase letters, digits, '_', '.', '-'; start with a letter")
    with conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, is_admin) VALUES (?,?,?)",
                (username, hash_password(password), int(is_admin)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"user '{username}' already exists") from exc
    return cur.lastrowid


def list_users(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute("SELECT user_id, username, is_admin, disabled, created_at FROM users ORDER BY username")
    ]


def set_disabled(conn: sqlite3.Connection, username: str, disabled: bool) -> None:
    with conn:
        n = conn.execute("UPDATE users SET disabled=? WHERE username=?", (int(disabled), username)).rowcount
        if disabled:
            conn.execute(
                "DELETE FROM sessions WHERE user_id = (SELECT user_id FROM users WHERE username=?)", (username,)
            )
    if not n:
        raise LookupError(f"no user '{username}'")


def _user(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE username=?", (username.strip().lower(),)).fetchone()


def authenticate(conn: sqlite3.Connection, username: str, password: str, now: float | None = None) -> Principal:
    now = time.time() if now is None else now
    uname = username.strip().lower()
    recent = conn.execute(
        "SELECT COUNT(*) FROM login_failures WHERE username=? AND at > ?", (uname, now - FAILURE_WINDOW_S)
    ).fetchone()[0]
    if recent >= MAX_FAILURES:
        raise Throttled("too many failed sign-ins; try again in 15 minutes")
    row = _user(conn, uname)
    # Always run scrypt so a missing user costs the same time as a wrong password.
    ok = verify_password(password, row["password_hash"] if row else hash_password("timing-equaliser"))
    if not row or not ok or row["disabled"]:
        with conn:
            conn.execute("INSERT INTO login_failures VALUES (?, ?)", (uname, now))
        raise AuthError("wrong username or password")
    with conn:
        conn.execute("DELETE FROM login_failures WHERE username=?", (uname,))
    return Principal(row["username"], row["user_id"], bool(row["is_admin"]), "session")


# ---------------------------------------------------------------- sessions
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn: sqlite3.Connection, principal: Principal, ttl_s: int, now: float | None = None) -> tuple[str, str]:
    now = time.time() if now is None else now
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        conn.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?)", (_token_hash(token), principal.user_id, csrf, now, now + ttl_s)
        )
    return token, csrf


def session_principal(conn: sqlite3.Connection, token: str, now: float | None = None) -> tuple[Principal, str]:
    now = time.time() if now is None else now
    row = conn.execute(
        """SELECT s.csrf_token, s.expires_at, u.user_id, u.username, u.is_admin, u.disabled
           FROM sessions s JOIN users u USING (user_id) WHERE s.token_hash=?""",
        (_token_hash(token),),
    ).fetchone()
    if not row or row["expires_at"] < now or row["disabled"]:
        raise AuthError("not signed in")
    return Principal(row["username"], row["user_id"], bool(row["is_admin"]), "session"), row["csrf_token"]


def end_session(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))


# ---------------------------------------------------------------- grants
def role_for(conn: sqlite3.Connection, principal: Principal, repo_id: int) -> str | None:
    row = conn.execute("SELECT deleted_at FROM repos WHERE repo_id=?", (repo_id,)).fetchone()
    if row is None or row["deleted_at"] is not None:
        return None  # tombstoned repositories are invisible to everyone
    if principal.is_admin:
        return "owner"
    if principal.user_id is None:
        return None
    g = conn.execute("SELECT role FROM grants WHERE repo_id=? AND user_id=?", (repo_id, principal.user_id)).fetchone()
    return g["role"] if g else None


def require(conn: sqlite3.Connection, principal: Principal, repo_id: int, need: str = "reader") -> str:
    role = role_for(conn, principal, repo_id)
    if role is None:
        # Same message whether the repository is missing or just not granted.
        raise AuthError("repository not found")
    if need == "owner" and role != "owner":
        raise AuthError("this needs the owner role on the repository")
    return role


def visible_repo_ids(conn: sqlite3.Connection, principal: Principal) -> set[int]:
    if principal.is_admin:
        return {r[0] for r in conn.execute("SELECT repo_id FROM repos WHERE deleted_at IS NULL")}
    return {
        r[0]
        for r in conn.execute(
            "SELECT g.repo_id FROM grants g JOIN repos r USING (repo_id) WHERE g.user_id=? AND r.deleted_at IS NULL",
            (principal.user_id,),
        )
    }


def grant(conn: sqlite3.Connection, repo_id: int, username: str, role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    row = _user(conn, username)
    if not row:
        raise LookupError(f"no user '{username}'")
    with conn:
        conn.execute(
            "INSERT INTO grants (repo_id, user_id, role) VALUES (?,?,?) ON CONFLICT(repo_id, user_id) DO UPDATE SET role=excluded.role",
            (repo_id, row["user_id"], role),
        )


def revoke(conn: sqlite3.Connection, repo_id: int, username: str) -> None:
    row = _user(conn, username)
    if not row:
        raise LookupError(f"no user '{username}'")
    with conn:
        conn.execute("DELETE FROM grants WHERE repo_id=? AND user_id=?", (repo_id, row["user_id"]))


def list_grants(conn: sqlite3.Connection, repo_id: int) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT u.username, g.role, g.created_at FROM grants g JOIN users u USING (user_id) WHERE g.repo_id=? ORDER BY u.username",
            (repo_id,),
        )
    ]


# ---------------------------------------------------------------- audit
_FORBIDDEN_DETAIL_KEYS = {"text", "excerpt", "content", "body", "password", "token", "question"}


def audit(conn: sqlite3.Connection, actor: str, action: str, outcome: str, repo_id: int | None = None, **detail) -> None:
    """Append an audit record. Source text, questions and secrets are never recorded."""
    clean = {k: v for k, v in detail.items() if k not in _FORBIDDEN_DETAIL_KEYS}
    with conn:
        conn.execute(
            "INSERT INTO audit_log (actor, action, repo_id, outcome, detail_json) VALUES (?,?,?,?,?)",
            (actor, action, repo_id, outcome, json.dumps(clean, sort_keys=True, default=str)),
        )


def audit_tail(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    rows = conn.execute(
        """SELECT a.audit_id, a.at, a.actor, a.action, a.outcome, a.detail_json, r.name AS repo
           FROM audit_log a LEFT JOIN repos r ON r.repo_id = a.repo_id ORDER BY a.audit_id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["detail"] = json.loads(d.pop("detail_json"))
        out.append(d)
    return out
