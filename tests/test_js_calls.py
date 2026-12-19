"""JS/TS call extraction and resolution details found by the evaluation lab."""

from conftest import make_repo


def _edges(ws, sid, src):
    return ws.conn.execute(
        """SELECT e.target_name, e.status, e.reason, t.qualname AS target FROM edges e
           JOIN symbols s ON s.symbol_id = e.src_symbol_id LEFT JOIN symbols t ON t.symbol_id = e.target_symbol_id
           WHERE e.snapshot_id=? AND s.qualname=? AND e.edge_type='CALLS'""", (sid, src)).fetchall()


def test_spread_call_is_extracted(ledgerly_ws):
    ws, _, new = ledgerly_ws
    targets = {r["target"] for r in _edges(ws, new["snapshot_id"], "ApiClient.payInvoice")}
    assert "ApiClient.headers" in targets


def test_method_call_on_field_becomes_candidate(ledgerly_ws):
    ws, _, new = ledgerly_ws
    rows = _edges(ws, new["snapshot_id"], "SessionState.signIn")
    hit = [r for r in rows if r["target"] == "ApiClient.login"]
    assert hit and hit[0]["status"] in ("resolved", "candidate")
    if hit[0]["status"] == "candidate":
        assert "this.api" in hit[0]["reason"]


def test_import_binding_resolves_across_files(tmp_path, ws):
    repo = make_repo(tmp_path / "r", {
        "src/util.ts": "export function slugify(s: string) { return s.toLowerCase(); }\n",
        "src/page.ts": "import { slugify } from './util';\nexport function title(t: string) { return slugify(t); }\n",
    })
    sid = ws.import_repo(repo)["snapshot_id"]
    rows = _edges(ws, sid, "title")
    assert any(r["target"] == "slugify" and r["status"] == "resolved" for r in rows)


def test_local_shadowing_blocks_wrong_resolution(tmp_path, ws):
    repo = make_repo(tmp_path / "r", {
        "a.ts": "export function fmt(x: number) { return String(x); }\n",
        "b.ts": "export function show(fmt: (n: number) => string) { return fmt(3); }\n",
    })
    sid = ws.import_repo(repo)["snapshot_id"]
    rows = _edges(ws, sid, "show")
    assert not any(r["target"] == "fmt" and r["status"] == "resolved" for r in rows)
