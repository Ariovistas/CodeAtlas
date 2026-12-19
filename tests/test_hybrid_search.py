"""Hybrid retrieval: lanes, RRF fusion, filters, embeddings, rerank (plan C010-C012)."""

import numpy as np
import pytest

from codeatlas.retrieval import embeddings
from codeatlas.retrieval.embeddings import EmbeddingMismatch, HashingEmbedder
from codeatlas.retrieval.rank import Candidate, rerank
from codeatlas.retrieval.search import RRF_K, SearchOptions, search_detailed


def test_hashing_embedder_is_deterministic_and_normalised():
    e = HashingEmbedder()
    a, b = e.embed(["refund a paid invoice"]), e.embed(["refund a paid invoice"])
    assert a.shape == (1, e.dim) and np.allclose(a, b)
    assert abs(float(np.linalg.norm(a[0])) - 1.0) < 1e-5


def test_dense_lane_returns_session_code_for_a_paraphrase(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    # The hashing embedder is a lexical-ish baseline: it matches sub-word pieces, not meaning.
    dense = ws.search_detailed(sid, "end a login session", 10, mode="dense")
    assert dense["lanes"]["dense"] > 0
    labels = [h["label"] for h in dense["hits"]]
    assert "SessionStore.revoke" in labels
    assert all("dense" in h["lanes"] for h in dense["hits"])


def test_hybrid_records_rank_in_every_lane_and_fuses_with_rrf(ledgerly_ws):
    ws, _, new = ledgerly_ws
    res = ws.search_detailed(new["snapshot_id"], "refund a paid invoice", 10, mode="hybrid")
    top = res["hits"][0]
    assert set(top["lanes"]) >= {"lexical", "dense"}
    expected = sum(1 / (RRF_K + r) for r in top["lanes"].values())
    assert top["score"] == pytest.approx(expected, abs=1e-4)


def test_exact_identifier_always_ranks_first(ledgerly_ws):
    ws, _, new = ledgerly_ws
    hits = ws.search(new["snapshot_id"], "outstanding_balance")
    assert hits[0]["label"] == "outstanding_balance" and "exact" in hits[0]["lanes"]


def test_filters_apply_inside_every_lane(ledgerly_ws):
    ws, _, new = ledgerly_ws
    sid = new["snapshot_id"]
    ts = ws.search(sid, "format money amount", 10, language="typescript")
    assert ts and all(h["path"].endswith(".ts") for h in ts)
    pref = ws.search(sid, "invoice", 10, path_prefix="ledgerly/billing/")
    assert pref and all(h["path"].startswith("ledgerly/billing/") for h in pref)
    kinds = ws.search(sid, "invoice", 10, kind="class")
    assert kinds and all(h["kind"] == "class" for h in kinds)


def test_graph_lane_adds_labelled_neighbours(ledgerly_ws):
    ws, _, new = ledgerly_ws
    res = ws.search_detailed(new["snapshot_id"], "send overdue reminders", 15, graph=True)
    graph_hits = [h for h in res["hits"] if "graph" in h["lanes"]]
    assert graph_hits
    assert any(r.startswith("graph: send_overdue_reminders calls") for h in graph_hits for r in h["reasons"])
    # A neighbour never outranks the seed that led to it on graph evidence alone.
    labels = [h["label"] for h in res["hits"]]
    assert labels.index("send_overdue_reminders") < labels.index("render_template")


def test_rerank_respects_its_time_budget():
    cands = [Candidate(i, 1.0 / (i + 1), "a.py", f"f{i}", "function", "def f(): pass", False) for i in range(40)]
    ordered, note = rerank(["anything"], cands, budget_ms=0)
    assert "budget" in note and [c.chunk_id for c in ordered] == list(range(40))


def test_rerank_note_is_reported(ledgerly_ws):
    ws, _, new = ledgerly_ws
    res = ws.search_detailed(new["snapshot_id"], "refund invoice", 5, rerank=True)
    assert any(n.startswith("rerank features-v1") for n in res["notes"])


def test_embedding_profile_mismatch_falls_back_to_lexical(ledgerly_ws):
    ws, _, new = ledgerly_ws

    class Other(HashingEmbedder):
        version = "hash-v9"

    with pytest.raises(EmbeddingMismatch):
        embeddings.check_profile(ws.conn, Other())
    res = search_detailed(ws.conn, new["snapshot_id"], "refund invoice", 5, SearchOptions(mode="hybrid", embedder=Other()))
    assert res["hits"] and any("lexical fallback" in n for n in res["notes"])


def test_bad_mode_is_rejected(ledgerly_ws):
    ws, _, new = ledgerly_ws
    with pytest.raises(ValueError):
        ws.search(new["snapshot_id"], "x", mode="psychic")
