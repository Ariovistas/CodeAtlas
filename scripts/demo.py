"""End-to-end CodeAtlas demo on the bundled sample repositories.

Builds two synthetic repositories, indexes several commits, and walks through hybrid search,
the call graph, cited answers, commit comparison, a signed GitHub webhook that triggers a sync,
and the evaluation lab. Everything runs locally with no model and no network.

    python scripts/demo.py                 # full walk-through, workspace in .codeatlas-demo/
    python scripts/demo.py --with-users    # also turn sign-in on with two demo-only users
    python scripts/demo.py --quick         # skip the evaluation lab (CI smoke test)

Then open the web app:  CODEATLAS_HOME=.codeatlas-demo codeatlas serve
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Demo-only credentials. They exist so the sign-in screen can be tried; never reuse them.
DEMO_USERS = [("admin", "demo-admin-password", True), ("reader", "demo-reader-password", False)]


def banner(text: str) -> None:
    print(f"\n\033[1m== {text} ==\033[0m")


def git(repo: Path, *args: str) -> str:
    env_args = ["-c", "user.name=Demo", "-c", "user.email=demo@example.invalid"]
    return subprocess.run(["git", "-C", str(repo), *env_args, *args], check=True, capture_output=True, text=True).stdout.strip()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--home", default=os.environ.get("CODEATLAS_HOME", str(ROOT / ".codeatlas-demo")))
    ap.add_argument("--data", default=os.environ.get("CODEATLAS_DEMO_DATA", str(ROOT / "demo-data")), help="where the sample repositories are built")
    ap.add_argument("--with-users", action="store_true", help="create two demo-only sign-in users")
    ap.add_argument("--quick", action="store_true", help="skip the evaluation lab")
    ap.add_argument("--write-docs", action="store_true", help="copy the evaluation report and charts into docs/")
    args = ap.parse_args()

    home = Path(args.home).resolve()
    DEMO_DATA = Path(args.data).resolve()
    shutil.rmtree(home, ignore_errors=True)
    shutil.rmtree(DEMO_DATA, ignore_errors=True)
    os.environ["CODEATLAS_HOME"] = str(home)
    os.environ["CODEATLAS_ROOTS"] = str(DEMO_DATA)
    os.environ.setdefault("CODEATLAS_LLM", "extractive")

    from codeatlas.fixtures import ledgerly, tinyshop
    from codeatlas.sync.webhook import sign
    from codeatlas.workspace import Workspace

    banner("Build the sample repositories")
    ledger = ledgerly.make(DEMO_DATA / "ledgerly")
    shop = tinyshop.make(DEMO_DATA / "tinyshop")
    print(f"ledgerly: {git(ledger, 'rev-list', '--count', 'HEAD')} commits · tinyshop: {git(shop, 'rev-list', '--count', 'HEAD')} commits")

    ws = Workspace()
    banner("Index three commits of Ledgerly and one of TinyShop (as background jobs)")
    for ref in ("HEAD~2", "HEAD~1", "HEAD"):
        ws.submit_import(str(ledger), ref=ref, name="ledgerly")
        ws.run_jobs()
    ws.submit_import(str(shop), name="tinyshop")
    for job in ws.run_jobs():
        print(f"job {job['job_id']} {job['kind']}: {job['state']}")
    for repo in ws.repos():
        print(f"{repo['name']:9} active {repo['active_commit'][:10]} · {len(repo['snapshots'])} snapshot(s)")
    sid = next(r for r in ws.repos() if r["name"] == "ledgerly")["active_snapshot_id"]
    snap = ws.snapshot_info(sid)["stats"]
    print(f"ledgerly HEAD: {snap['files_indexed']} files, {snap['symbols']} symbols, {snap['edges']} edges, "
          f"{snap['chunks']} chunks, {snap['vectors']} vectors ({snap['embedding_profile']})")

    banner("Hybrid search: each hit shows the lanes that found it")
    for q in ("refund a paid invoice", "outstanding_balance", "csv formula injection"):
        res = ws.search_detailed(sid, q, 3, mode="hybrid")
        print(f"\n  “{q}”")
        for i, h in enumerate(res["hits"], 1):
            lanes = ", ".join(f"{k}#{v}" for k, v in h["lanes"].items())
            print(f"   {i}. {h['label']:32} {h['path']}:{h['start_line']}  [{lanes}]")

    banner("Call graph around refund_payment (depth 2, candidates included)")
    sym = next(s for s in ws.symbols(sid) if s["qualname"] == "refund_payment")
    g = ws.graph(sid, sym["symbol_id"], depth=2, include_candidates=True)
    for e in g["outgoing"]:
        print(f"   calls  {e['target_qualname'] or e['target_name']:34} {e['status']:10} line {e['site_line']}")
    for e in g["incoming"]:
        print(f"   called by {e['source_qualname']:31} {e['status']}")
    print(f"   expansion: {len(g['expansion']['nodes'])} nodes, {len(g['expansion']['edges'])} edges")

    banner("Ask: answers cite source, and every citation is re-verified")
    for q in ("How is a paid invoice refunded?", "Which Kubernetes operator deploys this service?"):
        a = ws.ask(sid, q, store=True)
        print(f"\n  Q: {q}\n  status: {a['status']}")
        for c in a["claims"][:2]:
            print("   - " + textwrap.shorten(c["text"], 150) + "  " + " ".join(f"[{i}]" for i in c["evidence_ids"]))
        verified = sum(1 for e in a["evidence"] if e["verified"])
        print(f"   evidence: {verified}/{len(a['evidence'])} verified")

    banner("Compare the first and last Ledgerly commits")
    snaps = next(r for r in ws.repos() if r["name"] == "ledgerly")["snapshots"]
    d = ws.compare(snaps[0]["snapshot_id"], snaps[-1]["snapshot_id"])
    print(f"   added {d['added']}\n   deleted {d['deleted']}\n   renamed {d['renamed']}")
    print(f"   {len(d['symbol_changes'])} symbol changes, e.g. " +
          ", ".join(f"{c['change']} {c['symbol']}" for c in d["symbol_changes"][:4]))

    banner("Signed GitHub webhook -> sync job -> new snapshot")
    ws.track("ledgerly", "main")
    secret = ws.rotate_webhook_secret("ledgerly")["secret"]
    (ledger / "ledgerly" / "discounts.py").write_text(
        'def loyalty_discount(total):\n    """Five percent off for returning customers."""\n    return total * 0.95\n')
    git(ledger, "add", "-A")
    git(ledger, "commit", "-qm", "Add loyalty discount")
    body = json.dumps({"ref": "refs/heads/main", "repository": {"full_name": "example/ledgerly"}}).encode()
    headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "demo-delivery-1", "X-Hub-Signature-256": sign(secret, body)}
    print(f"   bad signature  -> {ws.handle_webhook('ledgerly', body, {**headers, 'X-Hub-Signature-256': 'sha256=' + '0' * 64})[0]}")
    status, payload = ws.handle_webhook("ledgerly", body, headers)
    print(f"   good signature -> {status} {payload}")
    print(f"   same delivery  -> {ws.handle_webhook('ledgerly', body, headers)[0]} (duplicate ignored)")
    ws.run_jobs()
    new_sid = next(r for r in ws.repos() if r["name"] == "ledgerly")["active_snapshot_id"]
    print(f"   active snapshot {sid} -> {new_sid}; search finds: {ws.search(new_sid, 'loyalty_discount', 1)[0]['label']}")

    if not args.quick:
        banner("Evaluation lab: 48 labelled questions, dev/holdout split")
        out = home / "eval"
        job = ws.submit_eval(new_sid, out_dir=str(out))
        ws.run_jobs()
        rep = ws.latest_eval(new_sid)
        print(f"   job {job['job_id']} · split fingerprint {rep['splits']['dev']['sha256']}")
        print(f"   {'variant':22} {'dev MRR':>8} {'95% CI':>13} {'dev R@5':>8} {'holdout MRR':>12}")
        for name, m in rep["variants"].items():
            ci = m["dev"]["mrr_ci95"]
            print(f"   {name:22} {m['dev']['mrr']:8.2f} {ci[0]:6.2f}–{ci[1]:<6.2f} {m['dev']['recall@5']:8.2f} {m['holdout']['mrr']:12.2f}")
        gq, aq = rep["graph"], rep["answers"]
        print(f"   graph: precision {gq['precision_resolved']:.2f}, coverage {gq['coverage_resolved']:.2f} resolved / {gq['coverage_any']:.2f} with candidates")
        print(f"   answers: {aq['answered']}/{aq['answerable']} answered, {aq['abstained']}/{aq['unanswerable']} declined, "
              f"citation validity {aq['citation_validity']:.2f}")
        print(f"   report: {out / 'report.md'}")
        if args.write_docs:
            docs = ROOT / "docs" / "eval"
            docs.mkdir(parents=True, exist_ok=True)
            for f in ("report.md", "mrr-by-variant.svg", "recall5-by-variant.svg"):
                shutil.copy(out / f, docs / f)
            print(f"   copied to {docs}")

    if args.with_users:
        banner("Turn sign-in on with demo-only users")
        for name, pw, admin in DEMO_USERS:
            ws.add_user(name, pw, is_admin=admin)
        ws.grant("ledgerly", "reader", "reader")
        print("   admin / demo-admin-password   (administrator)")
        print("   reader / demo-reader-password (can read ledgerly only)")
        print("   These are demo values for a local trial. Create your own users for anything real.")

    banner("Done")
    print(f"Open the web app:  CODEATLAS_HOME={home} codeatlas serve   then visit http://127.0.0.1:8765")
    return 0


if __name__ == "__main__":
    sys.exit(main())
