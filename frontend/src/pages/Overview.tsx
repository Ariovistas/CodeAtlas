import { useState } from "react";
import { del, post, type Job, type SnapshotInfo } from "../api";
import { useApp } from "../context";
import { useAction, useApi } from "../hooks";
import { Badge, Card, Empty, ErrorNote, Link, PageHead, short, Stat, StatusBadge, when } from "../ui";

export default function Overview() {
  const { repos, repo, snapshotId, refreshRepos, me } = useApp();
  const snap = useApi<SnapshotInfo>(snapshotId ? `/api/snapshots/${snapshotId}` : null);
  const jobs = useApi<Job[]>("/api/jobs", 2500);
  const s = snap.data?.stats ?? {};
  const edgeCounts = (s.edges && typeof s.edges === "object" ? s.edges : {}) as Record<string, number>;
  const callEdges = Object.entries(edgeCounts).filter(([k]) => k.startsWith("CALLS:"));
  const resolvedCalls = edgeCounts["CALLS:resolved"] ?? 0;
  const sk = s.files_skipped;
  const skipped = typeof sk === "number" ? sk : sk && typeof sk === "object" ? Object.values(sk).reduce((n, x) => n + x, 0) : 0;
  const v = (k: string): string | number => {
    const x = s[k];
    return typeof x === "number" || typeof x === "string" ? x : "—";
  };

  return (
    <>
      <PageHead
        title="Overview"
        sub="Every answer in CodeAtlas is tied to one exact commit. Pick a repository and commit on the left, then explore, search or ask."
      />
      {repo && snap.data ? (
        <div className="stats-row">
          <Stat label="files indexed" value={v("files_indexed")} hint={`${skipped} skipped by policy`} />
          <Stat label="symbols" value={v("symbols")} />
          <Stat
            label="call edges"
            value={callEdges.length ? callEdges.reduce((n, [, v]) => n + v, 0) : "—"}
            hint={callEdges.length ? `${resolvedCalls} resolved` : undefined}
          />
          <Stat label="search chunks" value={v("chunks")} />
          <Stat label="vectors" value={v("vectors")} hint={String(v("embedding_profile"))} />
          <Stat label="index time" value={s.elapsed_s !== undefined ? `${v("elapsed_s")}s` : "—"} />
        </div>
      ) : null}

      <div className="grid-2">
        <Card title="Repositories">
          {repos.length === 0 ? (
            <Empty>No repositories yet. Import one on the right, or run <code>python scripts/demo.py</code> for the sample data.</Empty>
          ) : (
            <table className="table">
              <thead>
                <tr><th>Name</th><th>Active commit</th><th>Tracks</th><th>Snapshots</th><th>Your role</th></tr>
              </thead>
              <tbody>
                {repos.map((r) => (
                  <tr key={r.repo_id} className={r.name === repo?.name ? "selected" : ""}>
                    <td><b>{r.name}</b>{r.provider === "github" && <div className="tiny muted">{r.provider_owner}/{r.provider_name}</div>}</td>
                    <td className="mono">{short(r.active_commit)}</td>
                    <td className="mono">{r.tracked_ref}{r.webhook && <Badge tone="info" title="GitHub webhook enrolled">webhook</Badge>}</td>
                    <td>{r.snapshots.length}</td>
                    <td><Badge tone={r.role === "owner" ? "accent" : "muted"}>{r.role}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {repo && <RepoActions name={repo.name} canOwn={repo.role === "owner" || !!me.is_admin} onChange={refreshRepos} />}
        </Card>
        <ImportCard onQueued={() => { jobs.reload(); }} disabled={!me.is_admin} />
      </div>

      <Card title="Background jobs" actions={<span className="tiny muted">imports, syncs, evaluations and purges run here</span>}>
        <JobsTable jobs={jobs.data ?? []} onChange={() => { jobs.reload(); refreshRepos(); }} />
      </Card>
    </>
  );
}

function RepoActions({ name, canOwn, onChange }: { name: string; canOwn: boolean; onChange: () => void }) {
  const sync = useApi<{ up_to_date: boolean; tracked_ref: string; origin_commit: string; active_commit: string }>(`/api/repos/${encodeURIComponent(name)}/sync`);
  const act = useAction();
  const [msg, setMsg] = useState<string | null>(null);
  if (!canOwn) return null;
  return (
    <div className="repo-actions">
      <div className="inline">
        <span className="tiny muted">Sync status for <b>{name}</b>:</span>
        {sync.data ? (
          sync.data.up_to_date ? <Badge tone="good">up to date</Badge> : <Badge tone="warn">new commit {short(sync.data.origin_commit, 8)} on {sync.data.tracked_ref}</Badge>
        ) : sync.error ? <Badge tone="bad">{sync.error}</Badge> : <span className="tiny">…</span>}
      </div>
      <div className="inline">
        <button
          disabled={act.busy}
          onClick={async () => {
            const r = await act.run(() => post<{ job_id: number }>(`/api/repos/${encodeURIComponent(name)}/sync`));
            if (r) setMsg(`Sync queued as job ${r.job_id}.`);
            onChange();
          }}
        >Sync now</button>
        <a className="button" href={`/api/repos/${encodeURIComponent(name)}/export`} download={`${name}-export.json`}>Export metadata</a>
        <button
          className="danger"
          disabled={act.busy}
          onClick={async () => {
            if (!confirm(`Delete ${name}? It disappears at once and its index, answers and source copies are purged in the background.`)) return;
            const r = await act.run(() => del(`/api/repos/${encodeURIComponent(name)}`));
            if (r) setMsg(`${name} deleted; purge queued.`);
            onChange();
          }}
        >Delete</button>
      </div>
      {msg && <div className="note note-good">{msg}</div>}
      <ErrorNote error={act.error} />
    </div>
  );
}

function ImportCard({ onQueued, disabled }: { onQueued: () => void; disabled: boolean }) {
  const [path, setPath] = useState("");
  const [ref, setRef] = useState("HEAD");
  const [name, setName] = useState("");
  const act = useAction();
  const [queued, setQueued] = useState<number | null>(null);
  return (
    <Card title="Import a repository">
      <p className="muted small">
        Point at a local Git repository under one of the approved roots (<code>CODEATLAS_ROOTS</code>). CodeAtlas reads the commit
        straight from Git, never the working tree, so uncommitted edits and ignored files are left out.
      </p>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          const r = await act.run(() => post<{ job_id: number }>("/api/import", { path, ref, name: name || null }));
          if (r) {
            setQueued(r.job_id);
            onQueued();
          }
        }}
      >
        <label className="field"><span>Path</span><input value={path} onChange={(e) => setPath(e.target.value)} placeholder="/repos/my-project" required disabled={disabled} /></label>
        <div className="row">
          <label className="field"><span>Ref</span><input value={ref} onChange={(e) => setRef(e.target.value)} disabled={disabled} /></label>
          <label className="field"><span>Name (optional)</span><input value={name} onChange={(e) => setName(e.target.value)} disabled={disabled} /></label>
        </div>
        <button className="primary" disabled={act.busy || disabled}>Queue import</button>
        {disabled && <span className="tiny muted"> Only administrators add repositories.</span>}
      </form>
      {queued && <div className="note note-good">Import queued as job {queued}. Progress shows below.</div>}
      <ErrorNote error={act.error} />
    </Card>
  );
}

export function JobsTable({ jobs, onChange }: { jobs: Job[]; onChange: () => void }) {
  const act = useAction();
  if (!jobs.length) return <Empty>No jobs yet.</Empty>;
  return (
    <>
      <table className="table">
        <thead><tr><th>#</th><th>Kind</th><th>State</th><th>Stage</th><th>Progress</th><th>Requested</th><th /></tr></thead>
        <tbody>
          {jobs.slice(0, 12).map((j) => (
            <tr key={j.job_id}>
              <td className="mono">{j.job_id}</td>
              <td>{j.kind}</td>
              <td><StatusBadge state={j.state} /></td>
              <td className="small">{j.error ? <span className="bad-text">{j.error}</span> : j.stage}</td>
              <td><div className="bar"><div style={{ width: `${Math.round(j.progress * 100)}%` }} /></div></td>
              <td className="small">{j.requested_by} · {when(j.created_at)}</td>
              <td>
                {(j.state === "queued" || j.state === "running") && (
                  <button className="small-btn" onClick={() => act.run(() => post(`/api/jobs/${j.job_id}/cancel`)).then(onChange)}>Cancel</button>
                )}
                {j.kind === "eval" && j.state === "succeeded" && <Link to="/eval">report</Link>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <ErrorNote error={act.error} />
    </>
  );
}
