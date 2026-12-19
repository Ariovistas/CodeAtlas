"""Bounded graph expansion (plan C012): depth, node and neighbour limits, statuses."""

from codeatlas.retrieval.graph import MAX_DEPTH, MAX_NODES, MAX_SEEDS, expand_graph


def _sid(ws, snapshot_id, qualname):
    return ws.conn.execute("SELECT symbol_id FROM symbols WHERE snapshot_id=? AND qualname=?",
                           (snapshot_id, qualname)).fetchone()[0]


def test_depth_one_reaches_direct_callees_only(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    seed = _sid(ws, sid, "send_overdue_reminders")
    exp = expand_graph(ws.conn, sid, [seed], depth=1)
    assert all(n.depth <= 1 for n in exp.nodes)
    names = {n.qualname for n in exp.nodes}
    assert "render_template" in names
    for n in exp.nodes:
        if n.depth == 1:
            assert n.via and n.via[0]["from"] == "send_overdue_reminders"


def test_depth_is_clamped_to_the_maximum(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    seed = _sid(ws, sid, "handle_login")
    exp = expand_graph(ws.conn, sid, [seed], depth=99)
    assert max(n.depth for n in exp.nodes) <= MAX_DEPTH


def test_node_and_neighbour_limits_are_reported(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    seeds = [r[0] for r in ws.conn.execute("SELECT symbol_id FROM symbols WHERE snapshot_id=?", (sid,))]
    exp = expand_graph(ws.conn, sid, seeds, depth=2, max_nodes=3, max_neighbors=1)
    assert any("seeds limited" in t for t in exp.truncated)
    assert len(exp.nodes) <= max(3, MAX_SEEDS) <= MAX_NODES


def test_unresolved_edges_are_never_traversed_and_candidates_need_the_flag(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    seeds = [r[0] for r in ws.conn.execute("SELECT symbol_id FROM symbols WHERE snapshot_id=?", (sid,))][:MAX_SEEDS]
    plain = expand_graph(ws.conn, sid, seeds, depth=1)
    assert {e["status"] for e in plain.edges} <= {"resolved"}
    wide = expand_graph(ws.conn, sid, seeds, depth=1, include_candidates=True)
    assert {e["status"] for e in wide.edges} <= {"resolved", "candidate"}
    assert len(wide.edges) >= len(plain.edges)


def test_unknown_seed_is_ignored(ledgerly_ws):
    ws, _, new = ledgerly_ws
    exp = expand_graph(ws.conn, new["snapshot_id"], [10**9], depth=2)
    assert exp.nodes == [] and exp.edges == []


def test_workspace_graph_view_includes_expansion(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    g = ws.graph(sid, _sid(ws, sid, "refund_payment"), depth=2, include_candidates=True)
    assert g["symbol"]["qualname"] == "refund_payment"
    assert "expansion" in g and g["expansion"]["nodes"]
