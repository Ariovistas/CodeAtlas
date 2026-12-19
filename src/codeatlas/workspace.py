"""One object the CLI, the HTTP API and the background worker all use.

Every repository-scoped call takes a `principal` and checks the caller's role
on that repository first (plan C001/C002). Local single-user mode uses
LOCAL_ADMIN, so the CLI behaves exactly as before until users exist.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path

from . import auth, db, jobs
from .auth import LOCAL_ADMIN, AuthError, Principal
from .config import Settings, get_settings
from .eval.runner import load_dataset, run_eval, save_report
from .index.indexer import import_repository
from .ops import lifecycle
from .qa.answer import answer_question, load_answer
from .qa.citations import github_permalink, parse_github_remote
from .qa.llm import LLM, choose_llm
from .retrieval.embeddings import make_embedder
from .retrieval.graph import expand_graph
from .retrieval.search import SearchOptions, neighbors, search_detailed
from .source.coordinates import decode_source
from .source.snapshot import check_approved, origin_url
from .sync import webhook as webhooks
from .sync.compare import compare_snapshots
from .sync.service import plan_sync


class NotFound(LookupError):
    pass


class Workspace:
    def __init__(self, settings: Settings | None = None, conn: sqlite3.Connection | None = None,
                 llm: LLM | None | str = "auto"):
        self.settings = settings or get_settings()
        self.conn = conn or db.connect(self.settings.db_path)
        self._llm = llm
        self._embedder = None
        # One SQLite connection is shared by the API's worker threads; this lock keeps
        # their transactions from interleaving. The job worker uses its own connection.
        self.lock = threading.RLock()

    # ------------------------------------------------------------ helpers
    @property
    def llm(self) -> LLM | None:
        if self._llm == "auto":
            self._llm = choose_llm(self.settings)
        return self._llm  # type: ignore[return-value]

    @property
    def embedder(self):
        if self._embedder is None:
            self._embedder = make_embedder(self.settings.embedding_profile, self.settings.ollama_host)
        return self._embedder

    @property
    def auth_enabled(self) -> bool:
        return self.settings.auth_mode != "off" and auth.users_exist(self.conn)

    def _repo(self, name: str | None, p: Principal, need: str = "reader") -> sqlite3.Row:
        if name:
            row = self.conn.execute("SELECT * FROM repos WHERE name=? AND deleted_at IS NULL", (name,)).fetchone()
        else:
            visible = auth.visible_repo_ids(self.conn, p)
            rows = self.conn.execute(
                "SELECT * FROM repos WHERE deleted_at IS NULL AND active_snapshot_id IS NOT NULL ORDER BY repo_id DESC"
            ).fetchall()
            row = next((r for r in rows if r["repo_id"] in visible), None)
        if row is None:
            raise NotFound("repository not found" if name else "no indexed repository yet: run `codeatlas import <path>` first")
        try:
            auth.require(self.conn, p, row["repo_id"], need)
        except AuthError as exc:
            # A reader asking for an owner action learns it is forbidden; anyone else
            # gets the same answer whether the repository exists or not.
            if need == "owner" and auth.role_for(self.conn, p, row["repo_id"]) == "reader":
                raise AuthError("owner role required") from exc
            raise NotFound("repository not found") from exc
        return row

    def _repo_of_snapshot(self, snapshot_id: int) -> int | None:
        row = self.conn.execute("SELECT repo_id FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        return row[0] if row else None

    def check_snapshot(self, snapshot_id: int, p: Principal = LOCAL_ADMIN, need: str = "reader") -> int:
        row = self.conn.execute(
            """SELECT s.snapshot_id, s.repo_id FROM snapshots s JOIN repos r USING (repo_id)
               WHERE s.snapshot_id=? AND s.state='READY' AND r.deleted_at IS NULL""",
            (snapshot_id,),
        ).fetchone()
        if not row:
            raise NotFound(f"snapshot {snapshot_id} not found")
        try:
            auth.require(self.conn, p, row["repo_id"], need)
        except AuthError as exc:
            raise NotFound(f"snapshot {snapshot_id} not found") from exc
        return row["snapshot_id"]

    def _opts(self, **kw) -> SearchOptions:
        opts = SearchOptions(**{k: v for k, v in kw.items() if v is not None})
        if opts.mode in ("dense", "hybrid"):
            opts.embedder = self.embedder
        return opts

    # ------------------------------------------------------------ repositories
    def detect_provider(self, path: Path) -> dict | None:
        try:
            return parse_github_remote(origin_url(path, self.settings) or "")
        except Exception:  # noqa: BLE001 - provider metadata is optional
            return None

    def import_repo(self, path: str | Path, ref: str = "HEAD", name: str | None = None,
                    p: Principal = LOCAL_ADMIN, progress=None) -> dict:
        if not p.is_admin:
            existing = self.conn.execute(
                "SELECT repo_id FROM repos WHERE name=? AND deleted_at IS NULL", (name,)).fetchone() if name else None
            if existing is None:
                raise AuthError("only an administrator can add a repository")
            auth.require(self.conn, p, existing[0], "owner")
        repo_path = check_approved(Path(path), self.settings)
        kwargs = {"embedder": self.embedder, "provider": self.detect_provider(repo_path)}
        if progress:
            kwargs["progress"] = progress
        result = import_repository(self.conn, repo_path, ref, self.settings, name, **kwargs)
        repo_id = self.conn.execute("SELECT repo_id FROM repos WHERE name=?", (result["repo"],)).fetchone()[0]
        # A branch name becomes the tracked ref on first import. Relative refs (HEAD~2) and
        # commit ids are point-in-time imports, so sync keeps following the default branch.
        if ref != "HEAD" and not re.search(r"[~^@:]", ref) and not re.fullmatch(r"[0-9a-f]{7,64}", ref):
            with self.conn:
                self.conn.execute("UPDATE repos SET tracked_ref=? WHERE repo_id=? AND tracked_ref='HEAD'", (ref, repo_id))
        if p.user_id is not None and not self.conn.execute(
                "SELECT 1 FROM grants WHERE repo_id=? AND user_id=?", (repo_id, p.user_id)).fetchone():
            auth.grant(self.conn, repo_id, p.username, "owner")
        auth.audit(self.conn, p.label, "repo.import", "ok", repo_id, commit=result["commit"], snapshot_id=result["snapshot_id"])
        return result

    def submit_import(self, path: str, ref: str = "HEAD", name: str | None = None, p: Principal = LOCAL_ADMIN) -> dict:
        if not p.is_admin and not name:
            raise AuthError("only an administrator can add a repository")
        check_approved(Path(path), self.settings)  # fail fast, before queueing
        job_id, dup = jobs.submit(
            self.conn, "import",
            {"path": str(path), "ref": ref, "name": name, "as": p.username, "user_id": p.user_id, "admin": p.is_admin},
            requested_by=p.label, dedup_key=f"import:{Path(path).resolve()}:{ref}")
        return {"job_id": job_id, "deduplicated": dup}

    def repos(self, p: Principal = LOCAL_ADMIN) -> list[dict]:
        visible = auth.visible_repo_ids(self.conn, p)
        rows = self.conn.execute(
            """SELECT r.repo_id, r.name, r.active_snapshot_id, r.tracked_ref, r.provider, r.provider_owner, r.provider_name,
                      (r.webhook_secret IS NOT NULL) AS webhook, s.commit_oid AS active_commit
               FROM repos r LEFT JOIN snapshots s ON s.snapshot_id = r.active_snapshot_id
               WHERE r.deleted_at IS NULL ORDER BY r.name"""
        ).fetchall()
        out = []
        for r in rows:
            if r["repo_id"] not in visible:
                continue
            d = dict(r)
            d["webhook"] = bool(d["webhook"])
            d["role"] = auth.role_for(self.conn, p, r["repo_id"])
            d["snapshots"] = [
                dict(s) for s in self.conn.execute(
                    "SELECT snapshot_id, commit_oid, ref, state, created_at FROM snapshots WHERE repo_id=? AND state='READY' ORDER BY snapshot_id",
                    (r["repo_id"],),
                )
            ]
            out.append(d)
        return out

    def resolve_snapshot(self, repo: str | None = None, snapshot_id: int | None = None, p: Principal = LOCAL_ADMIN) -> int:
        if snapshot_id is not None:
            return self.check_snapshot(snapshot_id, p)
        row = self._repo(repo, p)
        if row["active_snapshot_id"] is None:
            raise NotFound("repository has no ready snapshot")
        return row["active_snapshot_id"]

    def snapshot_for_commit(self, repo: str | None, commit_prefix: str, p: Principal = LOCAL_ADMIN) -> int:
        repo_clause = "AND r.name = ?" if repo else ""
        args = [commit_prefix + "%"] + ([repo] if repo else [])
        visible = auth.visible_repo_ids(self.conn, p)
        rows = [r for r in self.conn.execute(
            f"""SELECT s.snapshot_id, s.repo_id FROM snapshots s JOIN repos r USING (repo_id)
                WHERE s.commit_oid LIKE ? AND s.state='READY' AND r.deleted_at IS NULL {repo_clause}""",
            args,
        ).fetchall() if r["repo_id"] in visible]
        if len(rows) != 1:
            raise NotFound(f"commit '{commit_prefix}' matches {len(rows)} indexed snapshots")
        return rows[0][0]

    def snapshot_info(self, snapshot_id: int, p: Principal = LOCAL_ADMIN) -> dict:
        self.check_snapshot(snapshot_id, p)
        row = self.conn.execute(
            "SELECT s.*, r.name AS repo FROM snapshots s JOIN repos r USING (repo_id) WHERE snapshot_id=?", (snapshot_id,)
        ).fetchone()
        d = dict(row)
        d["stats"] = json.loads(d.pop("stats_json"))
        return d

    # ------------------------------------------------------------ browsing
    def files(self, snapshot_id: int, p: Principal = LOCAL_ADMIN) -> list[dict]:
        self.check_snapshot(snapshot_id, p)
        return [
            dict(r) for r in self.conn.execute(
                "SELECT file_id, path, language, size, eligible, skip_reason, diagnostics FROM files WHERE snapshot_id=? ORDER BY path",
                (snapshot_id,),
            )
        ]

    def source(self, snapshot_id: int, path: str, p: Principal = LOCAL_ADMIN) -> dict:
        self.check_snapshot(snapshot_id, p)
        row = self.conn.execute(
            """SELECT f.file_id, f.path, f.language, f.diagnostics, b.content, b.sha256, s.commit_oid,
                      r.provider, r.provider_owner, r.provider_name
               FROM files f JOIN blobs b ON b.blob_oid = f.blob_oid JOIN snapshots s USING (snapshot_id)
               JOIN repos r ON r.repo_id = s.repo_id WHERE f.snapshot_id=? AND f.path=?""",
            (snapshot_id, path),
        ).fetchone()
        if not row:
            raise NotFound(f"{path} is not an indexed file in this snapshot")
        syms = [
            dict(s) for s in self.conn.execute(
                "SELECT symbol_id, kind, name, qualname, start_line, end_line FROM symbols WHERE file_id=? AND kind != 'module' ORDER BY start_byte",
                (row["file_id"],),
            )
        ]
        permalink = None
        if row["provider"] == "github":
            try:
                permalink = github_permalink(row["provider_owner"], row["provider_name"], row["commit_oid"],
                                             row["path"], 1, 1).rsplit("#", 1)[0]
            except ValueError:
                permalink = None
        return {
            "path": row["path"], "commit": row["commit_oid"], "language": row["language"], "sha256": row["sha256"],
            "diagnostics": row["diagnostics"], "text": decode_source(bytes(row["content"])), "symbols": syms,
            "permalink": permalink,
        }

    def symbols(self, snapshot_id: int, query: str = "", limit: int = 50, p: Principal = LOCAL_ADMIN) -> list[dict]:
        self.check_snapshot(snapshot_id, p)
        like = f"%{query}%"
        return [
            dict(r) for r in self.conn.execute(
                """SELECT s.symbol_id, s.kind, s.qualname, f.path, s.start_line, s.end_line FROM symbols s
                   JOIN files f USING (file_id) WHERE s.snapshot_id=? AND s.kind != 'module' AND s.qualname LIKE ?
                   ORDER BY (s.name = ?) DESC, length(s.qualname), s.qualname LIMIT ?""",
                (snapshot_id, like, query, limit),
            )
        ]

    def graph(self, snapshot_id: int, symbol_id: int, depth: int = 1, include_candidates: bool = False,
              p: Principal = LOCAL_ADMIN) -> dict:
        self.check_snapshot(snapshot_id, p)
        sym = self.conn.execute(
            """SELECT s.symbol_id, s.kind, s.qualname, f.path, s.start_line, s.end_line FROM symbols s
               JOIN files f USING (file_id) WHERE s.symbol_id=? AND s.snapshot_id=?""",
            (symbol_id, snapshot_id),
        ).fetchone()
        if not sym:
            raise NotFound("symbol not in this snapshot")
        exp = expand_graph(self.conn, snapshot_id, [symbol_id], depth=depth, include_candidates=include_candidates)
        return {"symbol": dict(sym), **neighbors(self.conn, symbol_id), "expansion": exp.to_dict()}

    # ------------------------------------------------------------ search, ask, compare
    def search_detailed(self, snapshot_id: int, query: str, limit: int = 10, p: Principal = LOCAL_ADMIN, **opts) -> dict:
        self.check_snapshot(snapshot_id, p)
        res = search_detailed(self.conn, snapshot_id, query, limit, self._opts(**opts))
        res["hits"] = [h.to_dict() for h in res["hits"]]
        return res

    def search(self, snapshot_id: int, query: str, limit: int = 10, p: Principal = LOCAL_ADMIN, **opts) -> list[dict]:
        opts.setdefault("mode", "hybrid")
        return self.search_detailed(snapshot_id, query, limit, p, **opts)["hits"]

    def ask(self, snapshot_id: int, question: str, p: Principal = LOCAL_ADMIN, store: bool = False) -> dict:
        self.check_snapshot(snapshot_id, p)
        res = answer_question(self.conn, snapshot_id, question, self.llm, self._opts(mode="hybrid"),
                              store=store, asked_by=p.label)
        auth.audit(self.conn, p.label, "qa.ask", res["status"], self._repo_of_snapshot(snapshot_id),
                   snapshot_id=snapshot_id, evidence=len(res["evidence"]))
        return res

    def answers(self, repo: str | None = None, p: Principal = LOCAL_ADMIN, limit: int = 50) -> list[dict]:
        visible = auth.visible_repo_ids(self.conn, p)
        rows = self.conn.execute(
            """SELECT a.answer_id, a.repo_id, r.name AS repo, a.snapshot_id, a.question, a.status, a.model, a.asked_by, a.created_at
               FROM answers a JOIN repos r USING (repo_id) WHERE r.deleted_at IS NULL ORDER BY a.answer_id DESC LIMIT ?""",
            (limit * 4,),
        ).fetchall()
        out = [dict(r) for r in rows if r["repo_id"] in visible and (repo is None or r["repo"] == repo)]
        if not p.is_admin:  # readers see their own history; owners see everyone's on their repositories
            out = [a for a in out if a["asked_by"] == p.label or auth.role_for(self.conn, p, a["repo_id"]) == "owner"]
        return out[:limit]

    def answer(self, answer_id: int, p: Principal = LOCAL_ADMIN) -> dict:
        row = self.conn.execute("SELECT repo_id, asked_by FROM answers WHERE answer_id=?", (answer_id,)).fetchone()
        if not row or auth.role_for(self.conn, p, row["repo_id"]) is None:
            raise NotFound("answer not found")
        if not p.is_admin and row["asked_by"] != p.label and auth.role_for(self.conn, p, row["repo_id"]) != "owner":
            raise NotFound("answer not found")
        res = load_answer(self.conn, answer_id)
        if res is None:
            raise NotFound("answer not found")
        return res

    def compare(self, old_snapshot: int, new_snapshot: int, p: Principal = LOCAL_ADMIN) -> dict:
        self.check_snapshot(old_snapshot, p)
        self.check_snapshot(new_snapshot, p)
        if self._repo_of_snapshot(old_snapshot) != self._repo_of_snapshot(new_snapshot):
            raise NotFound("both snapshots must belong to the same repository")
        return compare_snapshots(self.conn, old_snapshot, new_snapshot)

    # ------------------------------------------------------------ sync and webhooks
    def track(self, repo: str, ref: str, p: Principal = LOCAL_ADMIN) -> dict:
        row = self._repo(repo, p, "owner")
        if not ref or ref.startswith("-") or any(c.isspace() for c in ref) or len(ref) > 200:
            raise ValueError("not a valid ref")
        with self.conn:
            self.conn.execute("UPDATE repos SET tracked_ref=? WHERE repo_id=?", (ref, row["repo_id"]))
        auth.audit(self.conn, p.label, "repo.track", "ok", row["repo_id"], ref=ref)
        return {"repo": repo, "tracked_ref": ref}

    def rotate_webhook_secret(self, repo: str, p: Principal = LOCAL_ADMIN) -> dict:
        row = self._repo(repo, p, "owner")
        secret = webhooks.new_secret()
        with self.conn:
            self.conn.execute("UPDATE repos SET webhook_secret=? WHERE repo_id=?", (secret, row["repo_id"]))
        auth.audit(self.conn, p.label, "webhook.rotate", "ok", row["repo_id"])
        return {"repo": repo, "secret": secret, "url_path": f"/api/webhooks/github/{repo}",
                "note": "Shown once. Paste it into the GitHub webhook settings (content type application/json)."}

    def sync_status(self, repo: str, p: Principal = LOCAL_ADMIN) -> dict:
        row = self._repo(repo, p)
        return plan_sync(self.conn, row["repo_id"], self.settings)

    def submit_sync(self, repo: str, p: Principal = LOCAL_ADMIN, reason: str = "manual") -> dict:
        row = self._repo(repo, p, "owner")
        job_id, dup = jobs.submit(self.conn, "sync", {"repo_id": row["repo_id"], "reason": reason}, row["repo_id"],
                                  requested_by=p.label, dedup_key=f"sync:{row['repo_id']}")
        return {"job_id": job_id, "deduplicated": dup}

    def handle_webhook(self, repo_name: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict]:
        try:
            d = webhooks.verify_delivery(self.conn, repo_name, body, headers, self.settings.webhook_max_bytes)
        except webhooks.WebhookRejected as exc:
            row = self.conn.execute("SELECT repo_id FROM repos WHERE name=?", (repo_name,)).fetchone()
            if row and exc.status in (401, 403):
                auth.audit(self.conn, "webhook", "webhook.reject", str(exc.status), row[0], reason=exc.reason)
            return exc.status, {"detail": exc.reason}
        job_id, dup = jobs.submit(self.conn, "sync", {"repo_id": d.repo_id, "reason": "webhook", "delivery": d.delivery_id},
                                  d.repo_id, requested_by="webhook", dedup_key=f"sync:{d.repo_id}")
        auth.audit(self.conn, "webhook", "webhook.accept", "queued", d.repo_id, delivery=d.delivery_id, job_id=job_id)
        return 202, {"queued": True, "job_id": job_id, "coalesced": dup}

    # ------------------------------------------------------------ jobs
    def jobs(self, p: Principal = LOCAL_ADMIN, limit: int = 50) -> list[dict]:
        return jobs.list_jobs(self.conn, limit, None if p.is_admin else auth.visible_repo_ids(self.conn, p))

    def job(self, job_id: int, p: Principal = LOCAL_ADMIN) -> dict:
        j = jobs.get(self.conn, job_id)
        if j is None or (not p.is_admin and (j["repo_id"] is None or auth.role_for(self.conn, p, j["repo_id"]) is None)):
            raise NotFound("job not found")
        return j

    def cancel_job(self, job_id: int, p: Principal = LOCAL_ADMIN) -> dict:
        j = self.job(job_id, p)
        if not p.is_admin and auth.role_for(self.conn, p, j["repo_id"]) != "owner":
            raise AuthError("owner role required")
        state = jobs.request_cancel(self.conn, job_id)
        auth.audit(self.conn, p.label, "job.cancel", state, j["repo_id"], job_id=job_id)
        return {"job_id": job_id, "state": state}

    def handlers(self, conn: sqlite3.Connection) -> dict:
        """Job handlers bound to a connection (the worker's own, or this one for inline runs)."""
        worker_ws = self if conn is self.conn else Workspace(self.settings, conn, llm=self._llm)
        worker_ws._embedder = self._embedder

        def do_import(params, progress):
            p = Principal(params.get("as") or "local", params.get("user_id"), bool(params.get("admin", True)), "job")
            return worker_ws.import_repo(params["path"], params.get("ref", "HEAD"), params.get("name"), p, progress)

        def do_sync(params, progress):
            plan = plan_sync(conn, params["repo_id"], worker_ws.settings)
            if plan["up_to_date"]:
                return {**plan, "changed": False}
            progress("importing new commit", 0.05)
            res = worker_ws.import_repo(plan["origin_path"], plan["tracked_ref"], plan["repo"], LOCAL_ADMIN, progress)
            if params.get("delivery"):
                with conn:
                    conn.execute("UPDATE webhook_deliveries SET outcome='indexed' WHERE delivery_id=?", (params["delivery"],))
            return {**plan, "changed": True, "snapshot_id": res["snapshot_id"], "commit": res["commit"]}

        def do_eval(params, progress):
            data = load_dataset(params["dataset"])
            rep = run_eval(conn, params["snapshot_id"], data, params.get("variants"), progress=progress)
            out = Path(params["out_dir"]) if params.get("out_dir") else worker_ws.settings.home / "eval" / f"snapshot-{params['snapshot_id']}"
            files = save_report(rep, out)
            return {"report": rep.to_dict(), "files": {k: str(v) for k, v in files.items()}}

        def do_reindex(params, progress):
            return lifecycle.reindex(conn, params["snapshot_id"], worker_ws.embedder)

        def do_purge(params, progress):
            return lifecycle.purge(conn, params["repo_id"])

        return {"import": do_import, "sync": do_sync, "eval": do_eval, "reindex": do_reindex, "purge": do_purge}

    def run_jobs(self, max_jobs: int = 100) -> list[dict]:
        """Run queued jobs inline (CLI `worker --once`, tests, the demo)."""
        handlers = self.handlers(self.conn)
        done = []
        while len(done) < max_jobs:
            j = jobs.run_next(self.conn, handlers)
            if j is None:
                break
            done.append(j)
        return done

    # ------------------------------------------------------------ evaluation
    def submit_eval(self, snapshot_id: int, dataset: str = "ledgerly-v1", p: Principal = LOCAL_ADMIN,
                    variants: list[str] | None = None, out_dir: str | None = None) -> dict:
        self.check_snapshot(snapshot_id, p)
        load_dataset(dataset)  # validate before queueing
        job_id, dup = jobs.submit(
            self.conn, "eval", {"snapshot_id": snapshot_id, "dataset": dataset, "variants": variants, "out_dir": out_dir},
            self._repo_of_snapshot(snapshot_id), requested_by=p.label, dedup_key=f"eval:{snapshot_id}:{dataset}")
        return {"job_id": job_id, "deduplicated": dup}

    def latest_eval(self, snapshot_id: int | None = None, p: Principal = LOCAL_ADMIN) -> dict | None:
        visible = None if p.is_admin else auth.visible_repo_ids(self.conn, p)
        for row in self.conn.execute("SELECT * FROM jobs WHERE kind='eval' AND state='succeeded' ORDER BY job_id DESC"):
            if visible is not None and row["repo_id"] not in visible:
                continue
            params = json.loads(row["params_json"])
            if snapshot_id is not None and params["snapshot_id"] != snapshot_id:
                continue
            if self.conn.execute("SELECT 1 FROM snapshots WHERE snapshot_id=?", (params["snapshot_id"],)).fetchone() is None:
                continue
            return {"job_id": row["job_id"], **json.loads(row["result_json"])["report"]}
        return None

    # ------------------------------------------------------------ users, grants, audit
    def _admin(self, p: Principal) -> None:
        if not p.is_admin:
            raise AuthError("administrator only")

    def add_user(self, username: str, password: str, is_admin: bool = False, p: Principal = LOCAL_ADMIN) -> dict:
        self._admin(p)
        uid = auth.create_user(self.conn, username, password, is_admin)
        auth.audit(self.conn, p.label, "user.create", "ok", None, user=username, admin=is_admin)
        return {"user_id": uid, "username": username.strip().lower(), "is_admin": is_admin}

    def users(self, p: Principal = LOCAL_ADMIN) -> list[dict]:
        self._admin(p)
        return auth.list_users(self.conn)

    def set_user_disabled(self, username: str, disabled: bool, p: Principal = LOCAL_ADMIN) -> dict:
        self._admin(p)
        auth.set_disabled(self.conn, username, disabled)
        auth.audit(self.conn, p.label, "user.disable" if disabled else "user.enable", "ok", None, user=username)
        return {"username": username, "disabled": disabled}

    def grant(self, repo: str, username: str, role: str, p: Principal = LOCAL_ADMIN) -> dict:
        row = self._repo(repo, p, "owner")
        auth.grant(self.conn, row["repo_id"], username, role)
        auth.audit(self.conn, p.label, "grant.add", "ok", row["repo_id"], user=username, role=role)
        return {"repo": repo, "username": username, "role": role}

    def revoke(self, repo: str, username: str, p: Principal = LOCAL_ADMIN) -> dict:
        row = self._repo(repo, p, "owner")
        auth.revoke(self.conn, row["repo_id"], username)
        auth.audit(self.conn, p.label, "grant.remove", "ok", row["repo_id"], user=username)
        return {"repo": repo, "username": username, "revoked": True}

    def grants(self, repo: str, p: Principal = LOCAL_ADMIN) -> list[dict]:
        row = self._repo(repo, p, "owner")
        return auth.list_grants(self.conn, row["repo_id"])

    def audit_log(self, p: Principal = LOCAL_ADMIN, limit: int = 100) -> list[dict]:
        self._admin(p)
        return auth.audit_tail(self.conn, limit)

    # ------------------------------------------------------------ lifecycle
    def delete_repo(self, repo: str, p: Principal = LOCAL_ADMIN, purge_now: bool = False) -> dict:
        row = self._repo(repo, p, "owner")
        res = lifecycle.tombstone(self.conn, row["repo_id"])
        auth.audit(self.conn, p.label, "repo.delete", "tombstoned", row["repo_id"])
        if purge_now:
            res.update(lifecycle.purge(self.conn, row["repo_id"]))
        else:
            job_id, _ = jobs.submit(self.conn, "purge", {"repo_id": row["repo_id"]}, row["repo_id"],
                                    requested_by=p.label, dedup_key=f"purge:{row['repo_id']}")
            res["purge_job_id"] = job_id
        return res

    def export_repo(self, repo: str, include_source: bool = False, p: Principal = LOCAL_ADMIN) -> dict:
        row = self._repo(repo, p, "owner")
        auth.audit(self.conn, p.label, "repo.export", "ok", row["repo_id"], include_source=include_source)
        return lifecycle.export_repo(self.conn, row["repo_id"], include_source)

    def backup(self, dest: Path, p: Principal = LOCAL_ADMIN) -> dict:
        self._admin(p)
        return lifecycle.backup(self.conn, dest)

    def health(self) -> dict:
        llm = self.llm
        h = lifecycle.health(self.conn, self.settings.home, llm.name if llm else None)
        h["auth"] = "sign-in required" if self.auth_enabled else ("token" if self.settings.api_token else "local (single user)")
        h["embedding_profile"] = self.settings.embedding_profile
        h["answer_mode"] = llm.name if llm else "evidence-only (no model configured)"
        return h

    def gc(self, p: Principal = LOCAL_ADMIN) -> dict:
        self._admin(p)
        return lifecycle.gc(self.conn)

    def reindex(self, snapshot_id: int, p: Principal = LOCAL_ADMIN) -> dict:
        self._admin(p)
        self.check_snapshot(snapshot_id, p)
        return lifecycle.reindex(self.conn, snapshot_id, self.embedder)
