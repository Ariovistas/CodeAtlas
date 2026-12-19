import { useEffect, useState } from "react";
import { qs, type SearchResult } from "../api";
import { useApp } from "../context";
import { useApi } from "../hooks";
import { setQuery, useQuery } from "../router";
import { Badge, Card, Empty, ErrorNote, LaneBadges, Link, PageHead } from "../ui";

const MODES = [
  { id: "hybrid", label: "Hybrid", hint: "exact + full text + embeddings, fused with reciprocal rank fusion" },
  { id: "lexical", label: "Full text", hint: "SQLite FTS5 with identifier-aware tokens" },
  { id: "dense", label: "Embeddings", hint: "vector similarity on the snapshot's embedding profile" },
  { id: "exact", label: "Exact", hint: "identifier and path matches only" },
];

export default function Search() {
  const { snapshotId } = useApp();
  const q = useQuery();
  const term = q.get("q") ?? "";
  const mode = q.get("mode") ?? "hybrid";
  const lang = q.get("lang") ?? "";
  const kind = q.get("kind") ?? "";
  const prefix = q.get("path") ?? "";
  const graph = q.get("graph") === "1";
  const rerank = q.get("rerank") === "1";
  const [draft, setDraft] = useState(term);
  useEffect(() => setDraft(term), [term]);

  const url = snapshotId && term
    ? `/api/snapshots/${snapshotId}/search${qs({ q: term, mode, lang, kind, path: prefix, graph, rerank, limit: 15 })}`
    : null;
  const res = useApi<SearchResult>(url);

  if (!snapshotId) return <Empty>Import a repository first.</Empty>;
  return (
    <>
      <PageHead title="Search" sub="Find code by name, by words in it, or by what it does. Each result shows which search lanes found it and why." />
      <Card>
        <form className="search-form" onSubmit={(e) => { e.preventDefault(); setQuery({ q: draft.trim() }, false); }}>
          <input className="big" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="e.g. refund a paid invoice, SessionStore, rate limit" aria-label="Search query" autoFocus />
          <button className="primary">Search</button>
        </form>
        <div className="row filters">
          <div className="seg" role="radiogroup" aria-label="Search mode">
            {MODES.map((m) => (
              <button key={m.id} type="button" role="radio" aria-checked={mode === m.id} className={mode === m.id ? "on" : ""} title={m.hint} onClick={() => setQuery({ mode: m.id })}>
                {m.label}
              </button>
            ))}
          </div>
          <select value={lang} onChange={(e) => setQuery({ lang: e.target.value })} aria-label="Language">
            <option value="">any language</option>
            {["python", "typescript", "javascript", "markdown"].map((l) => <option key={l}>{l}</option>)}
          </select>
          <select value={kind} onChange={(e) => setQuery({ kind: e.target.value })} aria-label="Symbol kind">
            <option value="">any kind</option>
            {["function", "method", "class", "doc", "text"].map((k) => <option key={k}>{k}</option>)}
          </select>
          <input value={prefix} onChange={(e) => setQuery({ path: e.target.value })} placeholder="path prefix" aria-label="Path prefix" />
          <label className="check"><input type="checkbox" checked={graph} onChange={(e) => setQuery({ graph: e.target.checked ? 1 : null })} /> add call-graph neighbours</label>
          <label className="check"><input type="checkbox" checked={rerank} onChange={(e) => setQuery({ rerank: e.target.checked ? 1 : null })} /> rerank top 40</label>
        </div>
      </Card>

      <ErrorNote error={res.error} />
      {res.data && (
        <>
          <div className="lane-summary">
            {Object.entries(res.data.lanes).map(([lane, n]) => <span key={lane}><b>{n}</b> {lane}</span>)}
            {res.data.notes.map((n) => <Badge key={n} tone="muted">{n}</Badge>)}
          </div>
          {res.data.hits.length === 0 && <Card><Empty>Nothing matched. Try other words or switch to Hybrid.</Empty></Card>}
          <div className="stack">
            {res.data.hits.map((h, i) => (
              <article key={h.chunk_id} className="card hit">
                <div className="hit-head">
                  <span className="rank">{i + 1}</span>
                  <Link to={`/explore${qs({ path: h.path, line: h.start_line, end: h.end_line })}`}>
                    <b className="mono">{h.label}</b>
                  </Link>
                  <span className="mono muted small">{h.path}:{h.start_line}–{h.end_line}</span>
                  <Badge>{h.kind}</Badge>
                  <span className="grow" />
                  <LaneBadges lanes={h.lanes} />
                  <span className="score" title="fused score">{h.score.toFixed(4)}</span>
                </div>
                <pre className="preview">{h.preview}</pre>
                <div className="tiny muted">{h.reasons.join(" · ")}</div>
              </article>
            ))}
          </div>
        </>
      )}
      {!term && (
        <Card title="Try these on the Ledgerly sample">
          <div className="inline">
            {["refund a paid invoice", "outstanding_balance", "csv formula injection", "end a login session", "how are reminders sent"].map((s) => (
              <button key={s} className="chip" onClick={() => setQuery({ q: s }, false)}>{s}</button>
            ))}
          </div>
        </Card>
      )}
    </>
  );
}
