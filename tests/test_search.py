from codeatlas.retrieval.terms import index_terms, split_identifier


def test_identifier_splitting():
    assert split_identifier("applyDiscount_code") == ["apply", "discount", "code"]
    assert split_identifier("HTTPServerError") == ["http", "server", "error"]
    assert "discount" in index_terms("def apply_discount(): pass").split()


def test_exact_rare_identifier_ranks_first(indexed):
    ws, _, new = indexed
    hits = ws.search(new["snapshot_id"], "round_money")
    assert hits[0]["label"] == "round_money"
    assert any(r.startswith("exact") for r in hits[0]["reasons"])


def test_natural_language_query_finds_code(indexed):
    ws, _, new = indexed
    labels = [h["label"] for h in ws.search(new["snapshot_id"], "where are discounts applied?", 3)]
    assert "apply_discount" in labels and "Cart.total" in labels


def test_search_is_bound_to_the_snapshot(indexed):
    ws, old, new = indexed
    # apply_discount only exists in the newer commit; the old snapshot has no such symbol.
    assert "apply_discount" not in [h["label"] for h in ws.search(old["snapshot_id"], "apply_discount")]
    assert ws.search(new["snapshot_id"], "apply_discount")[0]["label"] == "apply_discount"


def test_hostile_query_text_is_controlled(indexed):
    ws, _, new = indexed
    for q in ['"(((', "NEAR(a b", "*", "a OR", "'; DROP TABLE chunks; --", "😀", ""]:
        assert isinstance(ws.search(new["snapshot_id"], q), list)
    assert ws.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] > 0


def test_results_carry_exact_anchors(indexed):
    ws, _, new = indexed
    hit = ws.search(new["snapshot_id"], "apply_discount")[0]
    src = ws.source(new["snapshot_id"], hit["path"])["text"].split("\n")
    assert src[hit["start_line"] - 1].startswith("def apply_discount")
