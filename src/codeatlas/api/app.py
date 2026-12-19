"""FastAPI gateway: same-origin REST API plus the React web app.

Authentication (plan C001):
  * local mode (no users yet, or CODEATLAS_AUTH=off): every request acts as the local admin,
    unless CODEATLAS_API_TOKEN is set, in which case a bearer token is required;
  * sign-in mode (once a user exists): an HttpOnly, SameSite=Strict session cookie, with a
    CSRF header required on every state-changing request. A bearer API token still works
    for automation and acts as an administrator.
Webhook deliveries are authenticated by their HMAC signature instead.
"""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__, auth, db, jobs
from ..auth import LOCAL_ADMIN, TOKEN_ADMIN, AuthError, Principal, Throttled
from ..eval.runner import DatasetError, builtin_datasets
from ..retrieval.embeddings import EmbeddingMismatch
from ..source.snapshot import SnapshotError
from ..workspace import NotFound, Workspace

STATIC = Path(__file__).parent / "static"
COOKIE = "codeatlas_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_only(value: str) -> str:
    """'127.0.0.1:8765' -> '127.0.0.1', '[::1]:8765' -> '::1', 'http://x:1' -> 'x'."""
    value = value.strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1].split("/", 1)[0]
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class ImportRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    ref: str = Field("HEAD", max_length=200)
    name: str | None = Field(None, max_length=100)


class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserRequest(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=8, max_length=256)
    is_admin: bool = False


class GrantRequest(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    role: str = Field(pattern="^(owner|reader)$")


class TrackRequest(BaseModel):
    ref: str = Field(min_length=1, max_length=200)


class EvalRequest(BaseModel):
    dataset: str = Field("ledgerly-v1", max_length=100)
    variants: list[str] | None = None


def create_app(workspace: Workspace | None = None, start_worker: bool = False) -> FastAPI:
    ws = workspace or Workspace()
    state: dict = {"worker": None}

    @asynccontextmanager
    async def lifespan(app):
        if start_worker:
            jobs.recover_stale(ws.conn)
            worker = jobs.Worker(lambda: db.connect(ws.settings.db_path), ws.handlers)
            worker.start()
            state["worker"] = worker
        yield
        if state["worker"]:
            state["worker"].stop()

    app = FastAPI(title="CodeAtlas", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        if request.url.path in ("/docs", "/redoc", "/openapi.json"):
            return response  # FastAPI's docs page loads its own assets
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # ------------------------------------------------------------ identity
    def principal(request: Request) -> Principal:
        header = request.headers.get("authorization", "")
        token = ws.settings.api_token
        if header.startswith("Bearer "):
            if token and hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), token.encode()):
                return TOKEN_ADMIN
            raise HTTPException(401, "missing or wrong API token")
        cookie = request.cookies.get(COOKIE)
        if cookie:
            with ws.lock:
                try:
                    p, csrf = auth.session_principal(ws.conn, cookie)
                except AuthError:
                    p = None
            if p is not None:
                if request.method not in SAFE_METHODS:
                    given = request.headers.get("x-csrf-token", "")
                    if not given or not hmac.compare_digest(given.encode(), csrf.encode()):
                        raise HTTPException(403, "missing or wrong CSRF token")
                return p
        with ws.lock:
            signin = ws.auth_enabled
        if signin:
            raise HTTPException(401, "sign in required")
        if token:
            raise HTTPException(401, "missing or wrong API token")
        # Local mode has no sign-in, so only answer requests addressed to this machine. This blocks
        # DNS-rebinding pages, and a cross-site Origin on a write is refused as well.
        allowed = LOOPBACK_HOSTS | set(ws.settings.local_hosts)
        if _host_only(request.headers.get("host", "")) not in allowed:
            raise HTTPException(403, "local mode only answers requests addressed to localhost")
        origin = request.headers.get("origin")
        if request.method not in SAFE_METHODS and origin and _host_only(origin) not in allowed:
            raise HTTPException(403, "cross-site request refused")
        return LOCAL_ADMIN

    who = Depends(principal)

    def call(fn, *args, **kwargs):
        with ws.lock:
            try:
                return fn(*args, **kwargs)
            except NotFound as exc:
                raise HTTPException(404, str(exc)) from exc
            except Throttled as exc:
                raise HTTPException(429, str(exc)) from exc
            except AuthError as exc:
                raise HTTPException(403, str(exc)) from exc
            except (SnapshotError, DatasetError, EmbeddingMismatch, ValueError) as exc:
                raise HTTPException(400, str(exc)) from exc
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc

    # ------------------------------------------------------------ session endpoints
    @app.post("/api/auth/login")
    def login(req: LoginRequest, response: Response):
        try:
            with ws.lock:
                p = auth.authenticate(ws.conn, req.username, req.password)
                token, csrf = auth.create_session(ws.conn, p, ws.settings.session_ttl_s)
                auth.audit(ws.conn, p.label, "auth.login", "ok")
        except Throttled as exc:
            raise HTTPException(429, "too many failed attempts; try again later") from exc
        except AuthError as exc:
            with ws.lock:
                auth.audit(ws.conn, req.username.strip().lower()[:32], "auth.login", "denied")
            raise HTTPException(401, "wrong username or password") from exc
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=ws.settings.secure_cookies,
                            max_age=ws.settings.session_ttl_s, path="/")
        return {"username": p.username, "is_admin": p.is_admin, "csrf": csrf}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, p: Principal = who):
        cookie = request.cookies.get(COOKIE)
        if cookie:
            call(auth.end_session, ws.conn, cookie)
            call(auth.audit, ws.conn, p.label, "auth.logout", "ok")
        response.delete_cookie(COOKIE, path="/")
        return {"signed_out": True}

    @app.get("/api/auth/me")
    def me(request: Request):
        cookie = request.cookies.get(COOKIE)
        with ws.lock:
            signin = ws.auth_enabled
            if cookie:
                try:
                    p, csrf = auth.session_principal(ws.conn, cookie)
                    return {"authenticated": True, "username": p.username, "is_admin": p.is_admin,
                            "csrf": csrf, "mode": "sign-in"}
                except AuthError:
                    pass
        if signin:
            return {"authenticated": False, "mode": "sign-in"}
        if ws.settings.api_token:
            return {"authenticated": False, "mode": "token"}
        return {"authenticated": True, "username": "local", "is_admin": True, "csrf": "", "mode": "local"}

    # ------------------------------------------------------------ health
    @app.get("/api/health")
    def health():
        h = call(ws.health)
        keep = ("status", "version", "schema_version", "auth", "answer_mode", "embedding_profile")
        return {k: h[k] for k in keep if k in h}

    @app.get("/api/admin/health")
    def admin_health(p: Principal = who):
        if not p.is_admin:
            raise HTTPException(403, "administrator only")
        return call(ws.health)

    # ------------------------------------------------------------ repositories
    @app.get("/api/repos")
    def repos(p: Principal = who):
        return call(ws.repos, p)

    @app.post("/api/import", status_code=202)
    def import_repo(req: ImportRequest, wait: bool = False, p: Principal = who):
        if wait:
            return call(ws.import_repo, req.path, req.ref, req.name, p)
        return call(ws.submit_import, req.path, req.ref, req.name, p)

    @app.delete("/api/repos/{name}")
    def delete_repo(name: str, p: Principal = who):
        return call(ws.delete_repo, name, p)

    @app.get("/api/repos/{name}/export")
    def export_repo(name: str, include_source: bool = False, p: Principal = who):
        return call(ws.export_repo, name, include_source, p)

    @app.get("/api/repos/{name}/sync")
    def sync_status(name: str, p: Principal = who):
        return call(ws.sync_status, name, p)

    @app.post("/api/repos/{name}/sync", status_code=202)
    def sync(name: str, p: Principal = who):
        return call(ws.submit_sync, name, p)

    @app.post("/api/repos/{name}/track")
    def track(name: str, req: TrackRequest, p: Principal = who):
        return call(ws.track, name, req.ref, p)

    @app.post("/api/repos/{name}/webhook-secret")
    def webhook_secret(name: str, p: Principal = who):
        return call(ws.rotate_webhook_secret, name, p)

    @app.get("/api/repos/{name}/grants")
    def grants(name: str, p: Principal = who):
        return call(ws.grants, name, p)

    @app.post("/api/repos/{name}/grants")
    def add_grant(name: str, req: GrantRequest, p: Principal = who):
        return call(ws.grant, name, req.username, req.role, p)

    @app.delete("/api/repos/{name}/grants/{username}")
    def remove_grant(name: str, username: str, p: Principal = who):
        return call(ws.revoke, name, username, p)

    @app.post("/api/webhooks/github/{name}")
    async def github_webhook(name: str, request: Request):
        # Read at most one byte past the limit, so an oversized body is refused without buffering it all.
        limit = ws.settings.webhook_max_bytes
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            return JSONResponse({"detail": "body too large"}, status_code=413)
        chunks, size = [], 0
        async for part in request.stream():
            chunks.append(part)
            size += len(part)
            if size > limit:
                return JSONResponse({"detail": "body too large"}, status_code=413)
        body = b"".join(chunks)
        status, payload = call(ws.handle_webhook, name, body, dict(request.headers))
        return JSONResponse(payload, status_code=status)

    # ------------------------------------------------------------ snapshots
    @app.get("/api/snapshots/{sid}")
    def snapshot(sid: int, p: Principal = who):
        return call(ws.snapshot_info, sid, p)

    @app.get("/api/snapshots/{sid}/files")
    def files(sid: int, p: Principal = who):
        return call(ws.files, sid, p)

    @app.get("/api/snapshots/{sid}/source")
    def source(sid: int, path: str = Query(min_length=1, max_length=1000), p: Principal = who):
        return call(ws.source, sid, path, p)

    @app.get("/api/snapshots/{sid}/symbols")
    def symbols(sid: int, q: str = Query("", max_length=200), limit: int = Query(50, ge=1, le=200), p: Principal = who):
        return call(ws.symbols, sid, q, limit, p)

    @app.get("/api/snapshots/{sid}/graph/{symbol_id}")
    def graph(sid: int, symbol_id: int, depth: int = Query(1, ge=0, le=2), candidates: bool = False, p: Principal = who):
        return call(ws.graph, sid, symbol_id, depth, candidates, p)

    @app.get("/api/snapshots/{sid}/search")
    def search(sid: int, q: str = Query(min_length=1, max_length=300), limit: int = Query(10, ge=1, le=50),
               mode: str = Query("hybrid", pattern="^(exact|lexical|dense|hybrid)$"),
               lang: str | None = Query(None, max_length=30), kind: str | None = Query(None, max_length=30),
               path: str | None = Query(None, max_length=300), graph: bool = False, rerank: bool = False,
               p: Principal = who):
        return call(ws.search_detailed, sid, q, limit, p, mode=mode, language=lang, kind=kind, path_prefix=path,
                    graph=graph, rerank=rerank)

    @app.post("/api/snapshots/{sid}/ask")
    def ask(sid: int, req: AskRequest, p: Principal = who):
        return call(ws.ask, sid, req.question, p, store=True)

    @app.post("/api/snapshots/{sid}/eval", status_code=202)
    def evaluate(sid: int, req: EvalRequest, p: Principal = who):
        return call(ws.submit_eval, sid, req.dataset, p, req.variants)

    @app.get("/api/answers")
    def answers(repo: str | None = None, p: Principal = who):
        return call(ws.answers, repo, p)

    @app.get("/api/answers/{answer_id}")
    def answer(answer_id: int, p: Principal = who):
        return call(ws.answer, answer_id, p)

    @app.get("/api/compare")
    def compare(from_id: int = Query(alias="from"), to_id: int = Query(alias="to"), p: Principal = who):
        return call(ws.compare, from_id, to_id, p)

    @app.get("/api/eval")
    def latest_eval(snapshot_id: int | None = None, p: Principal = who):
        return call(ws.latest_eval, snapshot_id, p)

    @app.get("/api/eval/datasets")
    def datasets(p: Principal = who):
        return builtin_datasets()

    # ------------------------------------------------------------ jobs
    @app.get("/api/jobs")
    def list_jobs(p: Principal = who):
        return call(ws.jobs, p)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: int, p: Principal = who):
        return call(ws.job, job_id, p)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: int, p: Principal = who):
        return call(ws.cancel_job, job_id, p)

    # ------------------------------------------------------------ administration
    @app.get("/api/users")
    def users(p: Principal = who):
        return call(ws.users, p)

    @app.post("/api/users", status_code=201)
    def add_user(req: UserRequest, p: Principal = who):
        return call(ws.add_user, req.username, req.password, req.is_admin, p)

    @app.post("/api/users/{username}/disable")
    def disable_user(username: str, p: Principal = who):
        return call(ws.set_user_disabled, username, True, p)

    @app.post("/api/users/{username}/enable")
    def enable_user(username: str, p: Principal = who):
        return call(ws.set_user_disabled, username, False, p)

    @app.get("/api/audit")
    def audit_log(limit: int = Query(100, ge=1, le=500), p: Principal = who):
        return call(ws.audit_log, p, limit)

    # ------------------------------------------------------------ web app
    if (STATIC / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/{page:path}", include_in_schema=False)
    def spa(page: str):
        if page.startswith("api/"):
            raise HTTPException(404, "not found")
        target = (STATIC / page).resolve()
        if page and target.is_file() and STATIC.resolve() in target.parents:
            return FileResponse(target)
        return FileResponse(STATIC / "index.html")

    return app
