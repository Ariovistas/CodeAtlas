import { useEffect, useMemo, useState } from "react";
import { qs, type FileRow, type Source } from "../api";
import { useApp } from "../context";
import { useApi } from "../hooks";
import { setQuery, useQuery } from "../router";
import { Badge, Card, Code, Empty, ErrorNote, Link, PageHead, short } from "../ui";

export default function Explore() {
  const { snapshotId } = useApp();
  const q = useQuery();
  const path = q.get("path") ?? "";
  const line = Number(q.get("line") ?? 0);
  const end = Number(q.get("end") ?? line);
  const [filter, setFilter] = useState("");
  const files = useApi<FileRow[]>(snapshotId ? `/api/snapshots/${snapshotId}/files` : null);
  const source = useApi<Source>(snapshotId && path ? `/api/snapshots/${snapshotId}/source${qs({ path })}` : null);

  useEffect(() => {
    if (!line || !source.data) return;
    document.getElementById(`L${line}`)?.scrollIntoView({ block: "center" });
  }, [line, source.data]);

  const shown = useMemo(() => {
    const f = filter.toLowerCase();
    return (files.data ?? []).filter((r) => r.path.toLowerCase().includes(f));
  }, [files.data, filter]);
  const skipped = (files.data ?? []).filter((f) => !f.eligible);

  if (!snapshotId) return <Empty>Import a repository first.</Empty>;
  return (
    <>
      <PageHead title="Explore" sub="Browse the files of the selected commit exactly as Git stored them, with the symbols CodeAtlas found in each." />
      <div className="split">
        <Card title={`Files (${files.data?.length ?? 0})`}>
          <input className="full" placeholder="Filter paths…" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter files" />
          <ul className="file-list">
            {shown.map((f) => (
              <li key={f.file_id}>
                <button
                  className={`file ${f.path === path ? "active" : ""} ${f.eligible ? "" : "skipped"}`}
                  onClick={() => setQuery({ path: f.path, line: null, end: null }, false)}
                  title={f.skip_reason ?? f.language ?? ""}
                >
                  <span className="mono">{f.path}</span>
                  {!f.eligible && <Badge tone="muted">skipped</Badge>}
                </button>
              </li>
            ))}
          </ul>
          {skipped.length > 0 && <p className="tiny muted">{skipped.length} file(s) skipped by policy (binary, too large, generated or secret-like).</p>}
        </Card>
        <div className="stack">
          {!path && <Card><Empty>Pick a file on the left.</Empty></Card>}
          <ErrorNote error={source.error} />
          {source.data && (
            <>
              <Card
                title={<><span className="mono">{source.data.path}</span> <Badge tone="info">{source.data.language ?? "text"}</Badge></>}
                actions={
                  <>
                    <span className="tiny muted mono">@ {short(source.data.commit)}</span>
                    {source.data.permalink && <a className="button" href={source.data.permalink} target="_blank" rel="noreferrer noopener">GitHub permalink</a>}
                  </>
                }
              >
                {source.data.diagnostics && <div className="note note-warn">{source.data.diagnostics}</div>}
                <Code text={source.data.text} highlight={line ? [line, end || line] : null} />
              </Card>
              <Card title={`Symbols in this file (${source.data.symbols.length})`}>
                {source.data.symbols.length === 0 ? <Empty>No functions or classes here.</Empty> : (
                  <table className="table">
                    <thead><tr><th>Symbol</th><th>Kind</th><th>Lines</th><th /></tr></thead>
                    <tbody>
                      {source.data.symbols.map((s) => (
                        <tr key={s.symbol_id}>
                          <td><button className="link mono" onClick={() => setQuery({ line: s.start_line, end: s.end_line })}>{s.qualname}</button></td>
                          <td>{s.kind}</td>
                          <td className="mono">{s.start_line}–{s.end_line}</td>
                          <td><Link to={`/graph${qs({ symbol: s.symbol_id })}`}>call graph</Link></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>
            </>
          )}
        </div>
      </div>
    </>
  );
}
