"""Command line interface: `codeatlas <command>`."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import textwrap
from pathlib import Path

from . import __version__
from .auth import AuthError
from .eval.runner import DatasetError, builtin_datasets, load_dataset, run_eval, save_report, to_markdown
from .ops import lifecycle
from .source.snapshot import SnapshotError
from .workspace import NotFound, Workspace


def _snapshot(ws: Workspace, args) -> int:
    if getattr(args, "commit", None):
        return ws.snapshot_for_commit(args.repo, args.commit)
    return ws.resolve_snapshot(args.repo)


def cmd_import(ws: Workspace, args) -> None:
    r = ws.import_repo(args.path, args.ref, args.name)
    if args.json:
        print(json.dumps(r, indent=2))
        return
    verb = "Already indexed" if r.get("already_indexed") else "Indexed"
    print(f"{verb} {r['repo']} @ {r['commit'][:12]} (snapshot {r['snapshot_id']})")
    print(f"  files: {r['files_indexed']} indexed of {r['files_total']}, symbols: {r['symbols']}, chunks: {r['chunks']}")
    if r.get("edges"):
        print("  graph edges: " + ", ".join(f"{k}={v}" for k, v in sorted(r["edges"].items())))
    if r.get("files_skipped"):
        print("  skipped: " + ", ".join(f"{v} {k}" for k, v in r["files_skipped"].items()))
    if not r.get("already_indexed"):
        print(f"  reused cached analysis for {r['analysis_reused']} unchanged files, took {r['elapsed_s']}s")


def cmd_repos(ws: Workspace, args) -> None:
    repos = ws.repos()
    if not repos:
        print("No repositories yet. Run: codeatlas import <path>")
    for r in repos:
        print(f"{r['name']}  (active {r['active_commit'][:12] if r['active_commit'] else '-'})")
        for s in r["snapshots"]:
            mark = "*" if s["snapshot_id"] == r["active_snapshot_id"] else " "
            print(f"  {mark} snapshot {s['snapshot_id']}: {s['commit_oid'][:12]}  {s['ref']}  {s['state']}")


def cmd_search(ws: Workspace, args) -> None:
    res = ws.search_detailed(_snapshot(ws, args), args.query, args.limit, mode=args.mode, language=args.lang,
                             kind=args.kind, path_prefix=args.path, graph=args.graph, rerank=args.rerank)
    if args.json:
        print(json.dumps(res, indent=2))
        return
    hits = res["hits"]
    if not hits:
        print("No matches.")
    for i, h in enumerate(hits, 1):
        lanes = ", ".join(f"{k} #{v}" for k, v in h["lanes"].items())
        print(f"{i}. {h['path']}:{h['start_line']}-{h['end_line']}  {h['label']}  [{lanes}]")
        print(textwrap.indent(h["preview"], "     | "))
    for note in res["notes"] + res["truncated"]:
        print(f"note: {note}")


def cmd_ask(ws: Workspace, args) -> None:
    r = ws.ask(_snapshot(ws, args), args.question, store=True)
    if args.json:
        print(json.dumps({k: v for k, v in r.items()}, indent=2))
        return
    print(f"Status: {r['status']}" + (f"  (model: {r['model']})" if r["model"] else ""))
    for c in r["claims"]:
        print(textwrap.fill(f"- {c['text']} [{', '.join(c['evidence_ids'])}]", 100, subsequent_indent="  "))
    if r.get("limitations"):
        print(textwrap.fill(f"Limitations: {r['limitations']}", 100))
    print("\nEvidence (commit-bound, digest-checked):")
    for ev in r["evidence"]:
        ok = "verified" if ev["verified"] else f"FAILED: {ev['verification']}"
        print(f"  {ev['id']}  {ev['path']}:{ev['start_line']}-{ev['end_line']}  @ {ev['commit'][:10]}  {ev['label']}  ({ok})")
        if ev.get("permalink"):
            print(f"        {ev['permalink']}")


def cmd_graph(ws: Workspace, args) -> None:
    sid = _snapshot(ws, args)
    matches = ws.symbols(sid, args.symbol, 10)
    exact = [m for m in matches if m["qualname"] == args.symbol or m["qualname"].endswith("." + args.symbol)]
    if not (exact or matches):
        raise NotFound(f"no symbol matching '{args.symbol}'")
    sym = (exact or matches)[0]
    g = ws.graph(sid, sym["symbol_id"])
    if args.json:
        print(json.dumps(g, indent=2))
        return
    s = g["symbol"]
    print(f"{s['kind']} {s['qualname']}  ({s['path']}:{s['start_line']}-{s['end_line']})")
    print("\n  Calls / imports:")
    for e in g["outgoing"]:
        target = e.get("target_qualname") or e["target_name"]
        print(f"    line {e['site_line']:<4} {e['edge_type']:<8} {target:<30} {e['status']:<11} {e['reason']}")
    if not g["outgoing"]:
        print("    (none found)")
    print("\n  Called / imported by:")
    for e in g["incoming"]:
        print(f"    {e['source_qualname'] or e['source_path']:<30} {e['source_path']}:{e['site_line']}  {e['status']}")
    if not g["incoming"]:
        print("    (none found)")


def cmd_compare(ws: Workspace, args) -> None:
    a = ws.snapshot_for_commit(args.repo, args.old)
    b = ws.snapshot_for_commit(args.repo, args.new) if args.new else ws.resolve_snapshot(args.repo)
    d = ws.compare(a, b)
    if args.json:
        print(json.dumps(d, indent=2))
        return
    print(f"{d['from_commit'][:12]} -> {d['to_commit'][:12]}")
    for key in ("added", "modified", "deleted"):
        for p in d[key]:
            print(f"  {key:<9}{p}")
    for r in d["renamed"]:
        print(f"  renamed  {r['from']} -> {r['to']}")
    if d["symbol_changes"]:
        print("\n  Symbols:")
        for s in d["symbol_changes"]:
            print(f"    {s['change']:<8} {s['symbol']}  ({s['path']}:{s['line']})")


def cmd_serve(ws: Workspace, args) -> None:
    import uvicorn

    from .api.app import create_app

    if args.host not in ("127.0.0.1", "localhost") and not (ws.settings.api_token or ws.auth_enabled):
        sys.exit("Refusing to listen beyond localhost until a user exists (codeatlas user add) or CODEATLAS_API_TOKEN is set.")
    print(f"CodeAtlas {__version__} on http://{args.host}:{args.port}  ({ws.health()['auth']})")
    uvicorn.run(create_app(ws, start_worker=ws.settings.run_worker), host=args.host, port=args.port, log_level="warning")


def _print(obj, as_json=True) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_user(ws: Workspace, args) -> None:
    if args.action == "add":
        password = os.environ.get("CODEATLAS_NEW_PASSWORD") or getpass.getpass(f"Password for {args.username}: ")
        _print(ws.add_user(args.username, password, args.admin))
    elif args.action == "list":
        for u in ws.users():
            flags = " ".join(f for f, on in (("admin", u["is_admin"]), ("disabled", u["disabled"])) if on)
            print(f"{u['username']:<20} {flags}")
    else:
        _print(ws.set_user_disabled(args.username, args.action == "disable"))


def cmd_grant(ws: Workspace, args) -> None:
    _print(ws.grant(args.repo, args.username, args.role))


def cmd_revoke(ws: Workspace, args) -> None:
    _print(ws.revoke(args.repo, args.username))


def cmd_track(ws: Workspace, args) -> None:
    _print(ws.track(args.repo, args.ref))


def cmd_webhook_secret(ws: Workspace, args) -> None:
    r = ws.rotate_webhook_secret(args.repo)
    print(f"Webhook URL path: {r['url_path']}\nSecret (shown once): {r['secret']}\n{r['note']}")


def cmd_sync(ws: Workspace, args) -> None:
    status = ws.sync_status(args.repo)
    if status["up_to_date"]:
        print(f"{args.repo} is up to date at {status['origin_commit'][:12]} ({status['tracked_ref']})")
        return
    job = ws.submit_sync(args.repo)
    print(f"Queued sync job {job['job_id']}: {(status['active_commit'] or '-')[:12]} -> {status['origin_commit'][:12]}")
    if not args.queue_only:
        for j in ws.run_jobs():
            print(f"  job {j['job_id']} {j['kind']}: {j['state']}" + (f" ({j['error']})" if j["error"] else ""))


def cmd_jobs(ws: Workspace, args) -> None:
    if args.cancel:
        _print(ws.cancel_job(args.cancel))
        return
    for j in ws.jobs():
        print(f"{j['job_id']:>4} {j['kind']:<8} {j['state']:<10} {j['stage'] or '':<28} {j['progress'] or 0:>4.0%}  {j['error'] or ''}")


def cmd_worker(ws: Workspace, args) -> None:
    from . import jobs as jobmod

    jobmod.recover_stale(ws.conn)
    if args.once:
        for j in ws.run_jobs():
            print(f"job {j['job_id']} {j['kind']}: {j['state']}" + (f" ({j['error']})" if j["error"] else ""))
        return
    print("Worker running; Ctrl+C to stop.")
    w = jobmod.Worker(lambda: ws.conn, ws.handlers)
    w.start()
    try:
        w.join()
    except KeyboardInterrupt:
        w.stop()


def cmd_eval(ws: Workspace, args) -> None:
    if args.list:
        print("\n".join(builtin_datasets()))
        return
    sid = _snapshot(ws, args)
    rep = run_eval(ws.conn, sid, load_dataset(args.dataset), args.variant or None, answers=not args.no_answers)
    files = save_report(rep, Path(args.out))
    if args.json:
        _print(rep.to_dict())
    else:
        print(to_markdown(rep.to_dict()))
        print("Wrote " + ", ".join(str(f) for f in files.values()))


def cmd_delete(ws: Workspace, args) -> None:
    _print(ws.delete_repo(args.repo, purge_now=args.purge_now))
    if not args.purge_now:
        ws.run_jobs()


def cmd_export(ws: Workspace, args) -> None:
    data = ws.export_repo(args.repo, args.include_source)
    text = json.dumps(data, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print(text)


def cmd_backup(ws: Workspace, args) -> None:
    m = ws.backup(Path(args.dest))
    print(f"Backup written to {args.dest} (schema v{m['schema_version']}, sha256 {m['files']['codeatlas.db']['sha256'][:12]})")


def cmd_verify_backup(ws: Workspace, args) -> None:
    m = lifecycle.verify_backup(Path(args.src))
    print(f"Backup OK: schema v{m['schema_version']}, created {m['created_at']}")


def cmd_restore(ws: Workspace, args) -> None:
    ws.conn.close()
    r = lifecycle.restore(Path(args.src), ws.settings.home)
    print("Restored." + (f" Rebuilt full-text index for snapshots {r['rebuilt_fts_for']}." if r["rebuilt_fts_for"] else ""))


def cmd_reindex(ws: Workspace, args) -> None:
    _print(ws.reindex(_snapshot(ws, args)))


def cmd_gc(ws: Workspace, args) -> None:
    _print(ws.gc())


def cmd_health(ws: Workspace, args) -> None:
    h = ws.health()
    if args.json:
        _print(h)
        return
    print(f"status: {h['status']}  version {h['version']}  schema v{h['schema_version']}  auth: {h['auth']}")
    print(f"answers: {h['answer_mode']}  embeddings: {h['embedding_profile']}  disk free: {h['disk_free_mib']} MiB")
    for p in h["problems"]:
        print(f"  problem: {p}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="codeatlas", description="Local repository intelligence with commit-bound citations.")
    p.add_argument("--version", action="version", version=f"codeatlas {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, commit=True):
        sp.add_argument("--repo", help="repository name (default: most recently added)")
        if commit:
            sp.add_argument("--commit", help="use this indexed commit instead of the active one")
        sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("import", help="index a local Git repository at a commit")
    sp.add_argument("path")
    sp.add_argument("--ref", default="HEAD")
    sp.add_argument("--name")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_import)

    sp = sub.add_parser("repos", help="list repositories and snapshots")
    sp.set_defaults(fn=cmd_repos)

    sp = sub.add_parser("search", help="hybrid search: exact identifiers, full text and embeddings, fused")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=8)
    sp.add_argument("--mode", choices=["exact", "lexical", "dense", "hybrid"], default="hybrid")
    sp.add_argument("--lang", help="only this language (python, typescript, javascript, markdown ...)")
    sp.add_argument("--kind", help="only this symbol kind (function, method, class ...)")
    sp.add_argument("--path", help="only paths under this prefix")
    sp.add_argument("--graph", action="store_true", help="add neighbours from the call graph")
    sp.add_argument("--rerank", action="store_true", help="rerank the top 40 within a time budget")
    common(sp)
    sp.set_defaults(fn=cmd_search)

    sp = sub.add_parser("ask", help="answer a question with verified citations")
    sp.add_argument("question")
    common(sp)
    sp.set_defaults(fn=cmd_ask)

    sp = sub.add_parser("graph", help="show calls and callers of a symbol")
    sp.add_argument("symbol")
    common(sp)
    sp.set_defaults(fn=cmd_graph)

    sp = sub.add_parser("compare", help="compare two indexed commits")
    sp.add_argument("old", help="old commit (prefix)")
    sp.add_argument("new", nargs="?", help="new commit (default: active)")
    common(sp, commit=False)
    sp.set_defaults(fn=cmd_compare)

    sp = sub.add_parser("user", help="manage sign-in users (admin)")
    sp.add_argument("action", choices=["add", "list", "disable", "enable"])
    sp.add_argument("username", nargs="?")
    sp.add_argument("--admin", action="store_true")
    sp.set_defaults(fn=cmd_user)

    sp = sub.add_parser("grant", help="give a user owner or reader access to a repository")
    sp.add_argument("repo")
    sp.add_argument("username")
    sp.add_argument("role", choices=["owner", "reader"])
    sp.set_defaults(fn=cmd_grant)

    sp = sub.add_parser("revoke", help="remove a user's access to a repository")
    sp.add_argument("repo")
    sp.add_argument("username")
    sp.set_defaults(fn=cmd_revoke)

    sp = sub.add_parser("track", help="set the branch or ref a repository follows")
    sp.add_argument("repo")
    sp.add_argument("ref")
    sp.set_defaults(fn=cmd_track)

    sp = sub.add_parser("webhook-secret", help="create or rotate a repository's GitHub webhook secret")
    sp.add_argument("repo")
    sp.set_defaults(fn=cmd_webhook_secret)

    sp = sub.add_parser("sync", help="index the tracked ref's newest commit if it moved")
    sp.add_argument("repo")
    sp.add_argument("--queue-only", action="store_true", help="queue the job for a running worker")
    sp.set_defaults(fn=cmd_sync)

    sp = sub.add_parser("jobs", help="list background jobs")
    sp.add_argument("--cancel", type=int, metavar="JOB_ID")
    sp.set_defaults(fn=cmd_jobs)

    sp = sub.add_parser("worker", help="run queued jobs")
    sp.add_argument("--once", action="store_true", help="drain the queue and exit")
    sp.set_defaults(fn=cmd_worker)

    sp = sub.add_parser("eval", help="score retrieval, graph and answers on a labelled dataset")
    sp.add_argument("--dataset", default="ledgerly-v1")
    sp.add_argument("--variant", action="append", help="only these variants (repeatable)")
    sp.add_argument("--out", default="eval-report")
    sp.add_argument("--no-answers", action="store_true")
    sp.add_argument("--list", action="store_true", help="list built-in datasets")
    common(sp)
    sp.set_defaults(fn=cmd_eval)

    sp = sub.add_parser("delete", help="delete a repository (tombstone, then purge)")
    sp.add_argument("repo")
    sp.add_argument("--purge-now", action="store_true")
    sp.set_defaults(fn=cmd_delete)

    sp = sub.add_parser("export", help="export a repository's index metadata as JSON")
    sp.add_argument("repo")
    sp.add_argument("--include-source", action="store_true")
    sp.add_argument("--out")
    sp.set_defaults(fn=cmd_export)

    sp = sub.add_parser("backup", help="consistent online backup with a checksummed manifest")
    sp.add_argument("dest")
    sp.set_defaults(fn=cmd_backup)

    sp = sub.add_parser("verify-backup", help="check a backup's manifest and digest")
    sp.add_argument("src")
    sp.set_defaults(fn=cmd_verify_backup)

    sp = sub.add_parser("restore", help="verify a backup and switch to it atomically")
    sp.add_argument("src")
    sp.set_defaults(fn=cmd_restore)

    sp = sub.add_parser("reindex", help="rebuild the full-text and vector index of a snapshot")
    common(sp)
    sp.set_defaults(fn=cmd_reindex)

    sp = sub.add_parser("gc", help="remove unreferenced blobs, failed stagings and expired sessions")
    sp.set_defaults(fn=cmd_gc)

    sp = sub.add_parser("health", help="database, disk, jobs and index status")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_health)

    sp = sub.add_parser("serve", help="start the web app, API and background worker")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.set_defaults(fn=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    ws = Workspace()
    try:
        args.fn(ws, args)
    except (NotFound, SnapshotError, AuthError, DatasetError, ValueError, lifecycle.BackupError) as exc:
        sys.exit(f"error: {exc}")
    except LookupError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()
