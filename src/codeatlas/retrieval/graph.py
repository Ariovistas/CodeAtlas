"""Bounded graph expansion over the call/import graph (plan C012).

Breadth-first from up to 10 seed symbols, depth <= 2, at most 100 visited
nodes and 20 neighbours per node, with a visited set keyed by symbol. Resolved
edges are always followed; candidate edges only when the caller asks for them,
and they stay labelled as candidates. Unresolved and external edges have no
target inside the snapshot, so they can never become part of a proven path.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from dataclasses import asdict, dataclass, field

MAX_SEEDS = 10
MAX_DEPTH = 2
MAX_NODES = 100
MAX_NEIGHBORS = 20


@dataclass
class GraphNode:
    symbol_id: int
    qualname: str
    kind: str
    path: str
    start_line: int
    end_line: int
    depth: int
    via: list[dict] = field(default_factory=list)  # path from a seed: [{from, rel, edge_type, status}]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Expansion:
    nodes: list[GraphNode]
    edges: list[dict]
    truncated: list[str]

    def to_dict(self) -> dict:
        return {"nodes": [n.to_dict() for n in self.nodes], "edges": self.edges, "truncated": self.truncated}


def _symbol(conn: sqlite3.Connection, sid: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT s.symbol_id, s.qualname, s.kind, s.start_line, s.end_line, f.path FROM symbols s
           JOIN files f USING (file_id) WHERE s.symbol_id=?""",
        (sid,),
    ).fetchone()


def _neighbors(conn: sqlite3.Connection, snapshot_id: int, sid: int, statuses: tuple[str, ...], edge_types: tuple[str, ...]):
    ph_s = ",".join("?" * len(statuses))
    ph_t = ",".join("?" * len(edge_types))
    out = conn.execute(
        f"""SELECT 'out' AS dir, e.edge_type, e.status, e.reason, e.site_line, e.target_symbol_id AS other
            FROM edges e WHERE e.snapshot_id=? AND e.src_symbol_id=? AND e.target_symbol_id IS NOT NULL
            AND e.status IN ({ph_s}) AND e.edge_type IN ({ph_t})
            ORDER BY (e.status='resolved') DESC, e.site_line, e.edge_id""",
        (snapshot_id, sid, *statuses, *edge_types),
    ).fetchall()
    inc = conn.execute(
        f"""SELECT 'in' AS dir, e.edge_type, e.status, e.reason, e.site_line, e.src_symbol_id AS other
            FROM edges e WHERE e.snapshot_id=? AND e.target_symbol_id=? AND e.src_symbol_id IS NOT NULL
            AND e.status IN ({ph_s}) AND e.edge_type IN ({ph_t})
            ORDER BY (e.status='resolved') DESC, e.src_file_id, e.site_line, e.edge_id""",
        (snapshot_id, sid, *statuses, *edge_types),
    ).fetchall()
    return list(out) + list(inc)


def expand_graph(conn: sqlite3.Connection, snapshot_id: int, seeds: list[int], depth: int = MAX_DEPTH,
                 include_candidates: bool = False, edge_types: tuple[str, ...] = ("CALLS",),
                 max_nodes: int = MAX_NODES, max_neighbors: int = MAX_NEIGHBORS) -> Expansion:
    depth = max(0, min(depth, MAX_DEPTH))
    max_nodes = min(max_nodes, MAX_NODES)
    max_neighbors = min(max_neighbors, MAX_NEIGHBORS)
    statuses = ("resolved", "candidate") if include_candidates else ("resolved",)
    truncated: list[str] = []
    if len(seeds) > MAX_SEEDS:
        truncated.append(f"seeds limited to {MAX_SEEDS}")
    nodes: dict[int, GraphNode] = {}
    edges: list[dict] = []
    seen_edges: set[tuple] = set()
    queue: deque[int] = deque()
    for s in dict.fromkeys(seeds[:MAX_SEEDS]):
        row = _symbol(conn, s)
        if row is None:
            continue
        nodes[s] = GraphNode(s, row["qualname"], row["kind"], row["path"], row["start_line"], row["end_line"], 0)
        queue.append(s)
    while queue:
        cur = queue.popleft()
        node = nodes[cur]
        if node.depth >= depth:
            continue
        nbrs = _neighbors(conn, snapshot_id, cur, statuses, edge_types)
        if len(nbrs) > max_neighbors:
            truncated.append(f"{node.qualname}: {len(nbrs)} neighbours, kept {max_neighbors}")
            nbrs = nbrs[:max_neighbors]
        for e in nbrs:
            other = e["other"]
            src, dst = (cur, other) if e["dir"] == "out" else (other, cur)
            key = (src, dst, e["edge_type"], e["site_line"])
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append({"from": src, "to": dst, "edge_type": e["edge_type"], "status": e["status"],
                              "reason": e["reason"], "site_line": e["site_line"]})
            if other in nodes:
                continue
            if len(nodes) >= max_nodes:
                if f"node limit {max_nodes} reached" not in truncated:
                    truncated.append(f"node limit {max_nodes} reached")
                continue
            row = _symbol(conn, other)
            if row is None:
                continue
            rel = "calls" if e["dir"] == "out" else "called by"
            nodes[other] = GraphNode(
                other, row["qualname"], row["kind"], row["path"], row["start_line"], row["end_line"], node.depth + 1,
                node.via + [{"from": node.qualname, "rel": rel, "edge_type": e["edge_type"], "status": e["status"]}],
            )
            queue.append(other)
    # Edges only between kept nodes.
    edges = [e for e in edges if e["from"] in nodes and e["to"] in nodes]
    return Expansion(list(nodes.values()), edges, truncated)
