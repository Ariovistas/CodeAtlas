import { qs, type Compare as CompareResult } from "../api";
import { useApp } from "../context";
import { useApi } from "../hooks";
import { setQuery, useQuery } from "../router";
import { Badge, Card, Empty, ErrorNote, Link, PageHead, short } from "../ui";

export default function Compare() {
  const { repo } = useApp();
  const q = useQuery();
  const ready = (repo?.snapshots ?? []).filter((s) => s.state === "READY");
  const from = Number(q.get("from") ?? ready[0]?.snapshot_id ?? 0);
  const to = Number(q.get("to") ?? ready[ready.length - 1]?.snapshot_id ?? 0);
  const res = useApi<CompareResult>(from && to && from !== to ? `/api/compare${qs({ from, to })}` : null);

  if (!repo) return <Empty>Import a repository first.</Empty>;
  if (ready.length < 2) return (
    <>
      <PageHead title="Compare" />
      <Card><Empty>Index a second commit of <b>{repo.name}</b> to compare them (for example <code>codeatlas import path --ref HEAD~1</code>, or sync after a new commit).</Empty></Card>
    </>
  );
  const pick = (key: "from" | "to", value: number) => (
    <select value={value} onChange={(e) => setQuery({ [key]: e.target.value })} aria-label={key}>
      {ready.map((s) => <option key={s.snapshot_id} value={s.snapshot_id}>{short(s.commit_oid, 8)} · {s.ref} · {s.created_at}</option>)}
    </select>
  );
  const d = res.data;
  return (
    <>
      <PageHead title="Compare" sub="What changed between two indexed commits: files added, deleted, modified or renamed, and the symbols inside them." />
      <Card>
        <div className="row filters">
          <span>From</span>{pick("from", from)}<span>to</span>{pick("to", to)}
        </div>
      </Card>
      <ErrorNote error={res.error} />
      {d && (
        <>
          <div className="stats-row">
            <div className="stat"><div className="stat-value good-text">+{d.added.length}</div><div className="stat-label">added</div></div>
            <div className="stat"><div className="stat-value bad-text">−{d.deleted.length}</div><div className="stat-label">deleted</div></div>
            <div className="stat"><div className="stat-value">{d.modified.length}</div><div className="stat-label">modified</div></div>
            <div className="stat"><div className="stat-value">{d.renamed.length}</div><div className="stat-label">renamed</div></div>
            <div className="stat"><div className="stat-value">{d.symbol_changes.length}</div><div className="stat-label">symbol changes</div></div>
          </div>
          <div className="grid-2">
            <Card title="Files">
              <ul className="diff-list">
                {d.added.map((p) => <li key={"a" + p}><Badge tone="good">added</Badge> <span className="mono">{p}</span></li>)}
                {d.deleted.map((p) => <li key={"d" + p}><Badge tone="bad">deleted</Badge> <span className="mono">{p}</span></li>)}
                {d.modified.map((p) => <li key={"m" + p}><Badge tone="info">modified</Badge> <span className="mono">{p}</span></li>)}
                {d.renamed.map((r) => <li key={"r" + r.to}><Badge tone="accent">renamed</Badge> <span className="mono">{r.from} → {r.to}</span></li>)}
              </ul>
            </Card>
            <Card title="Symbols">
              {d.symbol_changes.length === 0 ? <Empty>No symbol-level changes.</Empty> : (
                <table className="table">
                  <thead><tr><th>Change</th><th>Symbol</th><th>File</th></tr></thead>
                  <tbody>
                    {d.symbol_changes.map((c, i) => (
                      <tr key={i}>
                        <td><Badge tone={c.change === "added" ? "good" : c.change === "removed" ? "bad" : "info"}>{c.change}</Badge></td>
                        <td className="mono">
                          {c.change === "removed" ? c.symbol : <Link to={`/explore${qs({ path: c.path, line: c.line })}`}>{c.symbol}</Link>}
                        </td>
                        <td className="mono small">{c.path}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <p className="tiny muted">Links open the newer commit; switch the commit on the left to browse the older one.</p>
            </Card>
          </div>
        </>
      )}
    </>
  );
}
