"""Hybrid retrieval (plans C010-C012).

Lanes: exact identifier, SQLite FTS5 full text, dense vectors, and an optional
bounded graph-expansion lane. Lanes are fused with reciprocal-rank fusion
(score = sum 1/(60 + rank), lane depth 50) so raw scores from different lanes
are never mixed. Exact identifier matches always rank first. Filters by
language, symbol kind and path prefix apply inside every lane, before ranking.
Each hit records the rank it had in every lane that found it.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field

from ..source.coordinates import decode_source
from .terms import query_tokens, split_identifier, stem

RRF_K = 60
LANE_DEPTH = 50
GRAPH_SEEDS = 5
GRAPH_WEIGHT = 0.5


@dataclass
class Hit:
    chunk_id: int
    path: str
    label: str
    kind: str
    start_line: int
    end_line: int
    score: float
    reasons: list[str] = field(default_factory=list)
    preview: str = ""
    lanes: dict[str, int] = field(default_factory=dict)  # lane -> rank inside that lane
    language: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def fts_expression(tokens: list[str]) -> str:
    terms: dict[str, None] = {}
    for tok in tokens:
        for t in [tok.lower(), *split_identifier(tok)]:
            if not t.isalnum() and "_" not in t:
                continue
            terms.setdefault(f'"{stem(t)}"*' if len(t) >= 4 else f'"{t}"', None)
    return " OR ".join(terms)


@dataclass
class SearchOptions:
    mode: str = "hybrid"                 # exact | lexical | dense | hybrid
    language: str | None = None          # python | typescript | javascript | markdown | text ...
    kind: str | None = None              # function | method | class | module | ...
    path_prefix: str | None = None
    graph: bool = False                  # add a bounded graph-expansion lane
    graph_depth: int = 1
    include_candidates: bool = False     # also follow candidate edges (labelled)
    rerank: bool = False
    rerank_budget_ms: float = 150.0
    embedder: object | None = None       # set by the workspace; None disables the dense lane


MODES = ("exact", "lexical", "dense", "hybrid")


def _filter_sql(opts: SearchOptions) -> tuple[str, list]:
    sql, args = [], []
    if opts.language:
        sql.append("f.language = ?")
        args.append(opts.language)
    if opts.kind:
        sql.append("s.kind = ?")
        args.append(opts.kind)
    if opts.path_prefix:
        esc = opts.path_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql.append("f.path LIKE ? ESCAPE '\\'")
        args.append(esc + "%")
    return ("".join(" AND " + x for x in sql), args)


def _exact_lane(conn, snapshot_id: int, tokens: list[str], opts: SearchOptions | None = None) -> list[tuple[int, str]]:
    fsql, fargs = _filter_sql(opts or SearchOptions())
    out: list[tuple[int, str]] = []
    for tok in tokens:
        rows = conn.execute(
            f"""SELECT c.chunk_id, s.name, s.qualname FROM symbols s
               JOIN chunks c ON c.symbol_id = s.symbol_id JOIN files f ON f.file_id = c.file_id
               WHERE s.snapshot_id = ? AND (s.name = ? OR s.qualname = ?) AND s.kind != 'module' {fsql}
               ORDER BY c.chunk_id""",
            (snapshot_id, tok, tok, *fargs),
        ).fetchall()
        seen_sym = set()
        for r in rows:
            if r["qualname"] in seen_sym:
                continue  # first chunk of each symbol only
            seen_sym.add(r["qualname"])
            out.append((r["chunk_id"], f"exact symbol name '{tok}'"))
    return out


def _fts_lane(conn, snapshot_id: int, tokens: list[str], opts: SearchOptions | None = None) -> list[tuple[int, str]]:
    expr = fts_expression(tokens)
    if not expr:
        return []
    fsql, fargs = _filter_sql(opts or SearchOptions())
    try:
        rows = conn.execute(
            f"""SELECT ft.rowid AS chunk_id FROM chunks_fts ft JOIN chunks c ON c.chunk_id = ft.rowid
               JOIN files f ON f.file_id = c.file_id LEFT JOIN symbols s ON s.symbol_id = c.symbol_id
               WHERE chunks_fts MATCH ? AND c.snapshot_id = ? {fsql}
               ORDER BY bm25(chunks_fts, 2.0, 6.0, 2.0, 1.0), ft.rowid LIMIT ?""",
            (expr, snapshot_id, *fargs, LANE_DEPTH),
        ).fetchall()
    except sqlite3.OperationalError:
        return []  # malformed expression: controlled empty result
    return [(r["chunk_id"], "full-text match") for r in rows]


def _allowed_chunks(conn, snapshot_id: int, opts: SearchOptions) -> set[int] | None:
    fsql, fargs = _filter_sql(opts)
    if not fsql:
        return None
    return {
        r[0]
        for r in conn.execute(
            f"""SELECT c.chunk_id FROM chunks c JOIN files f ON f.file_id = c.file_id
                LEFT JOIN symbols s ON s.symbol_id = c.symbol_id WHERE c.snapshot_id = ? {fsql}""",
            (snapshot_id, *fargs),
        )
    }


def _dense_lane(conn, snapshot_id: int, query: str, opts: SearchOptions, notes: list[str]) -> list[tuple[int, str]]:
    from .embeddings import EmbeddingMismatch, HashingEmbedder, dense_search

    embedder = opts.embedder
    if embedder is None:
        # Use the profile this snapshot was embedded with when it needs no service.
        row = conn.execute("SELECT profile FROM embeddings WHERE snapshot_id=? LIMIT 1", (snapshot_id,)).fetchone()
        if row is not None and row[0] == HashingEmbedder.profile:
            embedder = HashingEmbedder()
        else:
            notes.append("dense lane off (no embedding profile for this snapshot)")
            return []
    try:
        hits = dense_search(conn, snapshot_id, embedder, query, LANE_DEPTH, _allowed_chunks(conn, snapshot_id, opts))
    except (EmbeddingMismatch, RuntimeError) as exc:
        notes.append(f"dense lane unavailable, lexical fallback: {exc}")
        return []
    return [(cid, f"semantic match ({embedder.profile}, cos {sim:.2f})") for cid, sim in hits]


def _chunk_rows(conn, chunk_ids: list[int]) -> dict[int, sqlite3.Row]:
    if not chunk_ids:
        return {}
    ph = ",".join("?" * len(chunk_ids))
    return {
        r["chunk_id"]: r
        for r in conn.execute(
            f"""SELECT c.*, f.path, f.language, b.content FROM chunks c JOIN files f USING (file_id)
                JOIN blobs b ON b.blob_oid = f.blob_oid WHERE c.chunk_id IN ({ph})""",
            chunk_ids,
        )
    }


def search_detailed(conn: sqlite3.Connection, snapshot_id: int, query: str, limit: int = 10,
                    opts: SearchOptions | None = None) -> dict:
    """Run the lanes, fuse with RRF (k=60, lane depth 50), optionally expand and rerank."""
    from .graph import expand_graph
    from .rank import Candidate, rerank

    opts = opts or SearchOptions()
    if opts.mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    tokens = query_tokens(query)[:12]
    notes: list[str] = []
    lanes: dict[str, list[tuple[int, str]]] = {}
    if tokens and opts.mode in ("exact", "hybrid", "lexical"):
        lanes["exact"] = _exact_lane(conn, snapshot_id, tokens, opts)
    if tokens and opts.mode in ("lexical", "hybrid"):
        lanes["lexical"] = _fts_lane(conn, snapshot_id, tokens, opts)
    if query.strip() and opts.mode in ("dense", "hybrid"):
        lanes["dense"] = _dense_lane(conn, snapshot_id, query, opts, notes)

    fused: dict[int, float] = {}
    reasons: dict[int, list[str]] = {}
    lane_rank: dict[int, dict[str, int]] = {}

    def add(lane: str, items: list[tuple[int, str]]) -> None:
        for rank, (cid, why) in enumerate(items, start=1):
            fused[cid] = fused.get(cid, 0.0) + 1.0 / (RRF_K + rank)
            reasons.setdefault(cid, [])
            lane_rank.setdefault(cid, {}).setdefault(lane, rank)
            if why not in reasons[cid]:
                reasons[cid].append(why)

    for lane, items in lanes.items():
        add(lane, items)

    truncated: list[str] = []
    if opts.graph and fused:
        # Graph lane: neighbours of the top seeds inherit a damped share of their seed's
        # fused score (half per hop), so an expanded node can rise but never outranks
        # the seed that led to it on graph evidence alone.
        top = sorted(fused, key=lambda c: (-fused[c], c))[:GRAPH_SEEDS]
        seed_rows = _chunk_rows(conn, top)
        allowed = _allowed_chunks(conn, snapshot_id, opts)
        boosts: dict[int, tuple[float, str]] = {}
        for seed in top:
            sym = seed_rows[seed]["symbol_id"] if seed in seed_rows else None
            if not sym:
                continue
            exp = expand_graph(conn, snapshot_id, [sym], depth=opts.graph_depth, include_candidates=opts.include_candidates)
            truncated += [t for t in exp.truncated if t not in truncated]
            for node in exp.nodes:
                if node.depth == 0:
                    continue
                ch = conn.execute(
                    "SELECT chunk_id FROM chunks WHERE symbol_id=? ORDER BY chunk_id LIMIT 1", (node.symbol_id,)
                ).fetchone()
                if not ch or ch[0] == seed or (allowed is not None and ch[0] not in allowed):
                    continue
                gain = GRAPH_WEIGHT * fused[seed] / (2 ** (node.depth - 1))
                step = node.via[-1]
                label = f"graph: {step['from']} {step['rel']} {node.qualname} ({step['status']}, depth {node.depth})"
                if ch[0] not in boosts or boosts[ch[0]][0] < gain:
                    boosts[ch[0]] = (gain, label)
        for rank, (cid, (gain, label)) in enumerate(sorted(boosts.items(), key=lambda kv: (-kv[1][0], kv[0])), start=1):
            fused[cid] = fused.get(cid, 0.0) + gain
            reasons.setdefault(cid, [])
            if label not in reasons[cid]:
                reasons[cid].append(label)
            lane_rank.setdefault(cid, {}).setdefault("graph", rank)

    exact_first = lambda c: (not any(r.startswith("exact") for r in reasons[c]), -fused[c], c)  # noqa: E731
    order = sorted(fused, key=exact_first)
    rows = _chunk_rows(conn, order[: max(limit, 40)])
    rerank_note = None
    if opts.rerank and order:
        cands = []
        for cid in order[:40]:
            r = rows[cid]
            text = decode_source(bytes(r["content"][r["start_byte"] : r["end_byte"]]))
            cands.append(Candidate(cid, fused[cid], r["path"], r["label"], r["kind"], text,
                                   any(x.startswith("exact") for x in reasons[cid])))
        ranked, rerank_note = rerank(tokens or query.split(), cands, opts.rerank_budget_ms)
        order = [c.chunk_id for c in ranked] + order[40:]
        notes.append(rerank_note)

    hits = []
    lowered = [t.lower() for t in tokens]
    for cid in order[:limit]:
        row = rows.get(cid) or _chunk_rows(conn, [cid])[cid]
        text = decode_source(bytes(row["content"][row["start_byte"] : row["end_byte"]]))
        hits.append(
            Hit(cid, row["path"], row["label"], row["kind"], row["start_line"], row["end_line"],
                round(fused[cid], 5), reasons[cid], _preview(text, lowered), lane_rank.get(cid, {}), row["language"])
        )
    return {
        "query": query,
        "mode": opts.mode,
        "hits": hits,
        "lanes": {k: len(v) for k, v in lanes.items()} | ({"graph": len([1 for c in lane_rank.values() if "graph" in c])} if opts.graph else {}),
        "notes": notes,
        "truncated": truncated,
        "filters": {k: v for k, v in (("language", opts.language), ("kind", opts.kind), ("path_prefix", opts.path_prefix)) if v},
    }


def search(conn: sqlite3.Connection, snapshot_id: int, query: str, limit: int = 10,
           opts: SearchOptions | None = None) -> list[Hit]:
    if opts is None:
        opts = SearchOptions(mode="lexical")
    return search_detailed(conn, snapshot_id, query, limit, opts)["hits"]


def _preview(text: str, terms: list[str], lines: int = 3) -> str:
    rows = text.splitlines()
    for i, line in enumerate(rows):
        low = line.lower()
        if any(t in low or stem(t) in low for t in terms):
            return "\n".join(rows[i : i + lines]).rstrip()
    return "\n".join(rows[:lines]).rstrip()


def neighbors(conn: sqlite3.Connection, symbol_id: int, limit: int = 50) -> dict:
    """Outgoing (callees/imports) and incoming (callers/importers) edges with status."""
    def rows(sql, arg):
        return [dict(r) for r in conn.execute(sql, (arg, limit)).fetchall()]

    out = rows(
        """SELECT e.edge_type, e.status, e.reason, e.target_name, e.site_line, e.candidates_json,
                  t.symbol_id AS target_id, t.qualname AS target_qualname, tf.path AS target_path, t.start_line AS target_line
           FROM edges e LEFT JOIN symbols t ON t.symbol_id = e.target_symbol_id
           LEFT JOIN files tf ON tf.file_id = t.file_id
           WHERE e.src_symbol_id = ? ORDER BY e.site_line LIMIT ?""",
        symbol_id,
    )
    inc = rows(
        """SELECT e.edge_type, e.status, e.reason, e.target_name, e.site_line,
                  s.symbol_id AS source_id, s.qualname AS source_qualname, sf.path AS source_path
           FROM edges e JOIN symbols s ON s.symbol_id = e.src_symbol_id
           JOIN files sf ON sf.file_id = e.src_file_id
           WHERE e.target_symbol_id = ? ORDER BY sf.path, e.site_line LIMIT ?""",
        symbol_id,
    )
    for r in out:
        r["candidates"] = json.loads(r.pop("candidates_json") or "[]")
    return {"outgoing": out, "incoming": inc}
