import { useMemo, useState } from "react";
import { qs, type Edge, type GraphNode, type GraphView, type SymbolRow } from "../api";
import { useApp } from "../context";
import { useApi } from "../hooks";
import { setQuery, useQuery } from "../router";
import { Badge, Card, Empty, ErrorNote, Link, PageHead } from "../ui";

export default function Graph() {
  const { snapshotId } = useApp();
  const q = useQuery();
  const symbolId = Number(q.get("symbol") ?? 0);
  const depth = Number(q.get("depth") ?? 1);
  const candidates = q.get("candidates") === "1";
  const [filter, setFilter] = useState("");
  const symbols = useApi<SymbolRow[]>(snapshotId ? `/api/snapshots/${snapshotId}/symbols` : null);
  const view = useApi<GraphView>(
    snapshotId && symbolId ? `/api/snapshots/${snapshotId}/graph/${symbolId}${qs({ depth, candidates })}` : null,
  );
  const matches = useMemo(() => {
    const f = filter.toLowerCase();
    return (symbols.data ?? []).filter((s) => s.kind !== "module" && s.qualname.toLowerCase().includes(f)).slice(0, 60);
  }, [symbols.data, filter]);

  if (!snapshotId) return <Empty>Import a repository first.</Empty>;
  return (
    <>
      <PageHead
        title="Call graph"
        sub="Who calls a function and what it calls. Resolved edges are solid; candidates (a guess CodeAtlas could not prove) are dashed and only shown when you ask."
      />
      <div className="split">
        <Card title="Pick a symbol">
          <input className="full" placeholder="Filter symbols…" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter symbols" />
          <ul className="file-list">
            {matches.map((s) => (
              <li key={s.symbol_id}>
                <button className={`file ${s.symbol_id === symbolId ? "active" : ""}`} onClick={() => setQuery({ symbol: s.symbol_id }, false)}>
                  <span className="mono">{s.qualname}</span>
                  <span className="tiny muted">{s.kind}</span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <div className="stack">
          <Card>
            <div className="row filters">
              <div className="seg" role="radiogroup" aria-label="Depth">
                {[1, 2].map((d) => (
                  <button key={d} role="radio" aria-checked={depth === d} className={depth === d ? "on" : ""} onClick={() => setQuery({ depth: d })}>depth {d}</button>
                ))}
              </div>
              <label className="check"><input type="checkbox" checked={candidates} onChange={(e) => setQuery({ candidates: e.target.checked ? 1 : null })} /> include candidate edges</label>
              <span className="tiny muted">Bounded: depth ≤ 2, ≤ 100 nodes, ≤ 20 neighbours per node.</span>
            </div>
          </Card>
          <ErrorNote error={view.error} />
          {!symbolId && <Card><Empty>Pick a function or method to see its neighbourhood.</Empty></Card>}
          {view.data && (
            <>
              <Card
                title={<><span className="mono">{view.data.symbol.qualname}</span> <Badge>{view.data.symbol.kind}</Badge></>}
                actions={<Link to={`/explore${qs({ path: view.data.symbol.path, line: view.data.symbol.start_line, end: view.data.symbol.end_line })}`}>open source</Link>}
              >
                <GraphSvg view={view.data} />
                {view.data.expansion.truncated.length > 0 && <div className="note note-warn">Limited: {view.data.expansion.truncated.join("; ")}</div>}
              </Card>
              <div className="grid-2">
                <EdgeList title="Calls" edges={view.data.outgoing} dir="out" />
                <EdgeList title="Called by" edges={view.data.incoming} dir="in" />
              </div>
            </>
          )}
        </div>
      </div>
    </>
  );
}

function EdgeList({ title, edges, dir }: { title: string; edges: Edge[]; dir: "out" | "in" }) {
  return (
    <Card title={`${title} (${edges.length})`}>
      {edges.length === 0 ? <Empty>None found.</Empty> : (
        <ul className="edge-list">
          {edges.map((e, i) => {
            const id = dir === "out" ? e.target_id : e.source_id;
            const name = dir === "out" ? e.target_qualname ?? e.target_name : e.source_qualname;
            return (
              <li key={i}>
                <Badge tone={e.status === "resolved" ? "good" : e.status === "candidate" ? "warn" : "muted"}>{e.status}</Badge>{" "}
                {id ? <button className="link mono" onClick={() => setQuery({ symbol: id }, false)}>{name}</button> : <span className="mono muted">{e.target_name}</span>}
                <span className="tiny muted"> · line {e.site_line}</span>
                <div className="tiny muted">{e.reason}</div>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/** Layered layout: the seed in the middle, callers to the left, callees to the right, one column per hop. */
function GraphSvg({ view }: { view: GraphView }) {
  const { nodes, edges } = view.expansion;
  const layout = useMemo(() => {
    const col = (n: GraphNode) => (n.depth === 0 ? 0 : (n.via[0]?.rel === "called by" ? -1 : 1) * n.depth);
    const cols = new Map<number, GraphNode[]>();
    for (const n of nodes) {
      const c = col(n);
      cols.set(c, [...(cols.get(c) ?? []), n]);
    }
    const keys = [...cols.keys()].sort((a, b) => a - b);
    const minC = Math.min(0, ...keys);
    const colW = 230;
    const rowH = 46;
    const maxRows = Math.max(1, ...[...cols.values()].map((v) => v.length));
    const height = Math.max(140, maxRows * rowH + 40);
    const pos = new Map<number, { x: number; y: number; n: GraphNode }>();
    for (const k of keys) {
      const list = cols.get(k)!;
      list.forEach((n, i) => {
        const x = 20 + (k - minC) * colW;
        const y = height / 2 - ((list.length - 1) * rowH) / 2 + i * rowH;
        pos.set(n.symbol_id, { x, y, n });
      });
    }
    const width = 40 + (Math.max(0, ...keys) - minC + 1) * colW - 40;
    return { pos, width: Math.max(width, 300), height };
  }, [nodes]);

  if (!nodes.length) return <Empty>No edges.</Empty>;
  const W = 190;
  return (
    <div className="graph-wrap">
      <svg width={layout.width} height={layout.height} role="img" aria-label={`Call graph around ${view.symbol.qualname}`}>
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0 10 5 0 10z" fill="#64748b" />
          </marker>
        </defs>
        {edges.map((e, i) => {
          const a = layout.pos.get(e.from);
          const b = layout.pos.get(e.to);
          if (!a || !b) return null;
          const x1 = a.x + W, y1 = a.y, x2 = b.x, y2 = b.y;
          const back = x2 <= x1;
          const d = back
            ? `M${a.x + W / 2} ${y1 + 16} C ${a.x + W / 2} ${y1 + 60}, ${b.x + W / 2} ${y2 + 60}, ${b.x + W / 2} ${y2 + 16}`
            : `M${x1} ${y1} C ${x1 + 40} ${y1}, ${x2 - 40} ${y2}, ${x2} ${y2}`;
          return <path key={i} d={d} className={`gedge ${e.status}`} markerEnd="url(#arrow)"><title>{e.status}: {e.reason}</title></path>;
        })}
        {[...layout.pos.values()].map(({ x, y, n }) => (
          <g key={n.symbol_id} className={`gnode ${n.depth === 0 ? "seed" : ""}`} transform={`translate(${x},${y - 16})`} onClick={() => setQuery({ symbol: n.symbol_id }, false)} tabIndex={0}
             onKeyDown={(ev) => ev.key === "Enter" && setQuery({ symbol: n.symbol_id }, false)}>
            <rect width={W} height={32} rx={8} />
            <text x={10} y={14} className="gname">{n.qualname.length > 26 ? n.qualname.slice(0, 25) + "…" : n.qualname}</text>
            <text x={10} y={26} className="gpath">{n.path.length > 32 ? "…" + n.path.slice(-31) : n.path}</text>
            <title>{n.qualname} — {n.path}:{n.start_line}</title>
          </g>
        ))}
      </svg>
    </div>
  );
}
