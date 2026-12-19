from conftest import make_repo

from codeatlas.analysis.js_analyzer import analyze_js
from codeatlas.analysis.python_analyzer import analyze_python

PY = b'''import os
from .helpers import helper

def top():
    return 1

class Shop:
    @staticmethod
    def top():
        return 2

    def run(self, top):
        top()
        self.save()
        helper()
        os.path.join("a")
        len([])
        missing()
        return inner()

    def save(self):
        def inner():
            return top()
        return inner()
'''


def test_nested_and_shadowed_symbols_get_distinct_qualnames():
    res = analyze_python(PY)
    q = [s["qualname"] for s in res["symbols"][1:]]
    assert q == ["top", "Shop", "Shop.top", "Shop.run", "Shop.save", "Shop.save.inner"]
    shop_top = next(s for s in res["symbols"] if s["qualname"] == "Shop.top")
    assert PY[shop_top["start"]:shop_top["end"]].startswith(b"@staticmethod")


def test_syntax_error_is_reported_not_hidden():
    res = analyze_python(b"def broken(:\n    pass\n")
    assert res["diagnostics"] and "syntax error" in res["diagnostics"][0]
    assert res["symbols"][0]["kind"] == "module"


def _edges(ws, snapshot_id, src):
    rows = ws.conn.execute(
        """SELECT e.target_name, e.status, e.reason, t.qualname AS target FROM edges e
           JOIN symbols s ON s.symbol_id = e.src_symbol_id LEFT JOIN symbols t ON t.symbol_id = e.target_symbol_id
           WHERE e.snapshot_id=? AND s.qualname=? AND e.edge_type='CALLS' ORDER BY e.site_start_byte""",
        (snapshot_id, src),
    ).fetchall()
    return {r["target_name"]: (r["status"], r["target"], r["reason"]) for r in rows}


def test_call_resolution_is_conservative(tmp_path, ws):
    repo = make_repo(tmp_path / "r", {"pkg/__init__.py": "", "pkg/helpers.py": "def helper():\n    pass\n", "pkg/shop.py": PY})
    sid = ws.import_repo(repo)["snapshot_id"]
    run = _edges(ws, sid, "Shop.run")
    assert run["top"][0] == "unresolved"              # shadowed by the parameter
    assert run["self.save"][:2] == ("candidate", "Shop.save")  # dispatch may differ at runtime
    assert run["helper"][:2] == ("resolved", "helper")  # relative import alias
    assert run["os.path.join"][0] == "external"
    assert run["len"][0] == "external"
    assert run["missing"][0] == "unresolved"
    assert run["inner"][0] == "unresolved"  # inner() lives inside save(), not visible here
    inner = _edges(ws, sid, "Shop.save.inner")
    # Class bodies are not visible from methods: top() means the module-level function.
    assert inner["top"][:2] == ("resolved", "top")
    assert _edges(ws, sid, "Shop.save")["inner"][:2] == ("resolved", "Shop.save.inner")


def test_imports_distinguish_local_and_external(tmp_path, ws):
    repo = make_repo(tmp_path / "r", {"pkg/__init__.py": "", "pkg/helpers.py": "def helper():\n    pass\n", "pkg/shop.py": PY})
    sid = ws.import_repo(repo)["snapshot_id"]
    rows = dict(ws.conn.execute("SELECT target_name, status FROM edges WHERE snapshot_id=? AND edge_type='IMPORTS'", (sid,)).fetchall())
    assert rows == {"os": "external", ".helpers.helper": "resolved"}


JS = b'''import { formatPrice } from "./money";
import React from "react";
const lib = require("./lib/index");

export const total = (a: number, b: number) => a + b;

export class Cart {
  private items: string[] = [];

  add(sku: string): void {
    if (sku) { this.items.push(sku); }
  }

  get size(): number {
    return this.items.length;
  }
}

export default function render(): string {
  return `{${formatPrice(1)}}`;
}
'''


def test_js_adapter_finds_definitions_methods_and_imports():
    res = analyze_js(JS)
    q = {s["qualname"]: s["kind"] for s in res["symbols"][1:]}
    assert q == {"total": "function", "Cart": "class", "Cart.add": "method", "Cart.size": "method", "render": "function"}
    render = next(s for s in res["symbols"] if s["name"] == "render")
    assert JS[render["start"]:render["end"]].rstrip().endswith(b"}")  # template literal braces skipped
    assert [i["module"] for i in res["imports"]] == ["./money", "react", "./lib/index"]


def test_js_relative_imports_resolve_with_extensions(tmp_path, ws):
    repo = make_repo(tmp_path / "r", {"web/app.ts": JS, "web/money.ts": "export function formatPrice(n){return n}\n",
                                       "web/lib/index.js": "module.exports = {}\n"})
    sid = ws.import_repo(repo)["snapshot_id"]
    rows = dict(ws.conn.execute("SELECT target_name, status FROM edges WHERE snapshot_id=? AND edge_type='IMPORTS'", (sid,)).fetchall())
    assert rows == {"./money": "resolved", "react": "external", "./lib/index": "resolved"}
