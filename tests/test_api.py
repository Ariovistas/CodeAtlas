from fastapi.testclient import TestClient

from codeatlas.api.app import create_app


def test_api_end_to_end(indexed):
    ws, old, new = indexed
    c = TestClient(create_app(ws))
    sid = new["snapshot_id"]
    assert c.get("/api/health").json()["answer_mode"].startswith("evidence-only")
    repos = c.get("/api/repos").json()
    assert repos[0]["name"] == "tinyshop" and repos[0]["active_snapshot_id"] == sid
    hits = c.get(f"/api/snapshots/{sid}/search", params={"q": "apply_discount"}).json()["hits"]
    assert hits[0]["label"] == "apply_discount"
    src = c.get(f"/api/snapshots/{sid}/source", params={"path": "src/tinyshop/cart.py"}).json()
    assert src["commit"] == new["commit"] and "Cart.total" in [s["qualname"] for s in src["symbols"]]
    total = next(s for s in src["symbols"] if s["qualname"] == "Cart.total")
    graph = c.get(f"/api/snapshots/{sid}/graph/{total['symbol_id']}").json()
    assert {e["target_qualname"] for e in graph["outgoing"]} >= {"apply_discount", "apply_tax"}
    ans = c.post(f"/api/snapshots/{sid}/ask", json={"question": "where is the discount applied?"}).json()
    assert ans["status"] == "evidence_only" and all(e["verified"] for e in ans["evidence"])
    diff = c.get("/api/compare", params={"from": old["snapshot_id"], "to": sid}).json()
    assert diff["deleted"] == ["NOTES.txt"]
    assert c.get(f"/api/snapshots/{sid}/source", params={"path": "nope.py"}).status_code == 404
    assert c.get("/api/snapshots/999/files").status_code == 404


def test_web_page_and_security_headers(indexed):
    ws, *_ = indexed
    c = TestClient(create_app(ws))
    page = c.get("/")
    assert page.status_code == 200 and "CodeAtlas" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert 'id="root"' in page.text
    asset = page.text.split('src="')[1].split('"')[0]
    js = c.get(asset)
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert c.get("/favicon.svg").status_code == 200
    assert 'id="root"' in c.get("/search?q=x").text  # client-side routes fall back to the app
    for probe in ("/../pyproject.toml", "/..%2f..%2fpyproject.toml", "/%2e%2e/%2e%2e/pyproject.toml"):
        assert "build-system" not in c.get(probe).text  # no path traversal out of the static folder


def test_api_token_is_enforced_when_set(indexed):
    ws, *_ = indexed
    ws.settings.api_token = "s3cret"
    c = TestClient(create_app(ws))
    assert c.get("/api/repos").status_code == 401
    assert c.get("/api/repos", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/api/repos", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_local_mode_refuses_rebinding_and_cross_site_writes(indexed):
    ws, *_ = indexed
    c = TestClient(create_app(ws))
    # A page on another domain that resolves to 127.0.0.1 (DNS rebinding) sends its own Host header.
    assert c.get("/api/repos", headers={"host": "evil.example"}).status_code == 403
    assert c.get("/api/repos", headers={"host": "127.0.0.1:8765"}).status_code == 200
    assert c.get("/api/repos", headers={"host": "[::1]:8765"}).status_code == 200
    # A cross-site form or fetch carries the attacker's Origin on a write.
    r = c.post("/api/import", json={"path": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    same = c.post("/api/jobs/9999/cancel", headers={"origin": "http://127.0.0.1:8765", "host": "127.0.0.1:8765"})
    assert same.status_code != 403
    # The health check stays public.
    assert c.get("/api/health", headers={"host": "evil.example"}).status_code == 200


def test_webhook_refuses_oversized_body_over_http(indexed):
    ws, *_ = indexed
    ws.rotate_webhook_secret("tinyshop")
    c = TestClient(create_app(ws))
    big = b"{" + b" " * (ws.settings.webhook_max_bytes + 10) + b"}"
    r = c.post("/api/webhooks/github/tinyshop", content=big, headers={"x-github-event": "push"})
    assert r.status_code == 413
