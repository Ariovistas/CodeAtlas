import { useState } from "react";
import { del, post, type AuditRow, type Grant, type Health, type Job, type User } from "../api";
import { useApp } from "../context";
import { useAction, useApi } from "../hooks";
import { Badge, Card, Empty, ErrorNote, PageHead, StatusBadge, when } from "../ui";
import { JobsTable } from "./Overview";

export default function Admin() {
  const { me, repo, refreshRepos } = useApp();
  const health = useApi<Health>(me.is_admin ? "/api/admin/health" : "/api/health", 15000);
  const jobs = useApi<Job[]>("/api/jobs", 4000);
  const canOwn = !!repo && (repo.role === "owner" || !!me.is_admin);
  return (
    <>
      <PageHead title="Admin" sub="Health, people and access, repository sync settings, and the audit trail." />
      <div className="grid-2">
        <HealthCard h={health.data} error={health.error} />
        {me.is_admin ? <UsersCard /> : <Card title="Users"><Empty>Only administrators manage users.</Empty></Card>}
      </div>
      {repo && canOwn && (
        <div className="grid-2">
          <GrantsCard repoName={repo.name} />
          <SyncCard repoName={repo.name} trackedRef={repo.tracked_ref} webhook={repo.webhook} onChange={refreshRepos} />
        </div>
      )}
      <Card title="Jobs"><JobsTable jobs={jobs.data ?? []} onChange={jobs.reload} /></Card>
      {me.is_admin && <AuditCard />}
    </>
  );
}

function HealthCard({ h, error }: { h: Health | null; error: string | null }) {
  return (
    <Card title={<>Health {h && <StatusBadge state={h.status} />}</>}>
      <ErrorNote error={error} />
      {h && (
        <dl className="kv">
          <dt>Version</dt><dd>{h.version} (schema v{h.schema_version})</dd>
          <dt>Sign-in</dt><dd>{h.auth}</dd>
          <dt>Answers</dt><dd>{h.answer_mode}</dd>
          <dt>Embeddings</dt><dd>{h.embedding_profile}</dd>
          {h.database && <><dt>Database</dt><dd>{h.database}</dd></>}
          {h.disk_free_mib !== undefined && <><dt>Disk free</dt><dd>{(h.disk_free_mib / 1024).toFixed(1)} GiB</dd></>}
          {h.index && <><dt>Full-text index</dt><dd>{h.index.fts_in_sync ? <Badge tone="good">in sync</Badge> : <Badge tone="bad">needs reindex</Badge>}</dd></>}
          {h.jobs && <><dt>Jobs</dt><dd>{Object.entries(h.jobs).map(([k, v]) => `${v} ${k}`).join(", ") || "none"}</dd></>}
        </dl>
      )}
      {h && h.problems.length > 0 && <div className="note note-warn">{h.problems.join("; ")}</div>}
    </Card>
  );
}

function UsersCard() {
  const users = useApi<User[]>("/api/users");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [admin, setAdmin] = useState(false);
  const act = useAction();
  return (
    <Card title="Users">
      {(users.data ?? []).length === 0 ? (
        <Empty>No users: CodeAtlas runs in single-user local mode. Adding the first user turns sign-in on.</Empty>
      ) : (
        <table className="table">
          <thead><tr><th>User</th><th>Role</th><th>Status</th><th /></tr></thead>
          <tbody>
            {users.data!.map((u) => (
              <tr key={u.user_id}>
                <td>{u.username}</td>
                <td>{u.is_admin ? <Badge tone="accent">admin</Badge> : "user"}</td>
                <td>{u.disabled ? <Badge tone="bad">disabled</Badge> : <Badge tone="good">active</Badge>}</td>
                <td>
                  <button className="small-btn" onClick={() => act.run(() => post(`/api/users/${u.username}/${u.disabled ? "enable" : "disable"}`)).then(users.reload)}>
                    {u.disabled ? "Enable" : "Disable"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form
        className="row"
        onSubmit={async (e) => {
          e.preventDefault();
          const ok = await act.run(() => post("/api/users", { username, password, is_admin: admin }));
          if (ok) {
            setUsername("");
            setPassword("");
            users.reload();
          }
        }}
      >
        <input placeholder="username" value={username} onChange={(e) => setUsername(e.target.value)} aria-label="New username" required />
        <input placeholder="password (8+ characters)" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} aria-label="New password" required />
        <label className="check"><input type="checkbox" checked={admin} onChange={(e) => setAdmin(e.target.checked)} /> admin</label>
        <button>Add user</button>
      </form>
      <ErrorNote error={act.error} />
    </Card>
  );
}

function GrantsCard({ repoName }: { repoName: string }) {
  const grants = useApi<Grant[]>(`/api/repos/${encodeURIComponent(repoName)}/grants`);
  const [username, setUsername] = useState("");
  const [role, setRole] = useState("reader");
  const act = useAction();
  return (
    <Card title={`Access to ${repoName}`}>
      <p className="tiny muted">People without a grant cannot tell the repository exists: every lookup answers “not found”.</p>
      {(grants.data ?? []).length === 0 ? <Empty>No grants.</Empty> : (
        <table className="table">
          <tbody>
            {grants.data!.map((g) => (
              <tr key={g.username}>
                <td>{g.username}</td><td><Badge tone={g.role === "owner" ? "accent" : "muted"}>{g.role}</Badge></td>
                <td><button className="small-btn" onClick={() => act.run(() => del(`/api/repos/${encodeURIComponent(repoName)}/grants/${g.username}`)).then(grants.reload)}>Remove</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form className="row" onSubmit={async (e) => { e.preventDefault(); if (await act.run(() => post(`/api/repos/${encodeURIComponent(repoName)}/grants`, { username, role }))) { setUsername(""); grants.reload(); } }}>
        <input placeholder="username" value={username} onChange={(e) => setUsername(e.target.value)} aria-label="Username to grant" required />
        <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role"><option>reader</option><option>owner</option></select>
        <button>Grant</button>
      </form>
      <ErrorNote error={act.error} />
    </Card>
  );
}

function SyncCard({ repoName, trackedRef, webhook, onChange }: { repoName: string; trackedRef: string; webhook: boolean; onChange: () => void }) {
  const [ref, setRef] = useState(trackedRef);
  const [secret, setSecret] = useState<{ secret: string; url_path: string } | null>(null);
  const act = useAction();
  return (
    <Card title="Sync and webhook">
      <form className="row" onSubmit={async (e) => { e.preventDefault(); if (await act.run(() => post(`/api/repos/${encodeURIComponent(repoName)}/track`, { ref }))) onChange(); }}>
        <label className="field"><span>Tracked branch</span><input value={ref} onChange={(e) => setRef(e.target.value)} /></label>
        <button>Save</button>
      </form>
      <p className="small">
        GitHub webhook: {webhook ? <Badge tone="info">enrolled</Badge> : <Badge>not set</Badge>}. A signed push to the tracked branch queues one
        sync; duplicates and other branches are ignored.
      </p>
      <button
        onClick={async () => {
          if (webhook && !confirm("Rotate the secret? The old one stops working at once.")) return;
          const r = await act.run(() => post<{ secret: string; url_path: string }>(`/api/repos/${encodeURIComponent(repoName)}/webhook-secret`));
          if (r) { setSecret(r); onChange(); }
        }}
      >{webhook ? "Rotate secret" : "Create webhook secret"}</button>
      {secret && (
        <div className="note note-warn">
          Shown once. Payload URL: <code>{location.origin}{secret.url_path}</code>, content type <code>application/json</code>, secret:
          <pre className="secret">{secret.secret}</pre>
        </div>
      )}
      <ErrorNote error={act.error} />
    </Card>
  );
}

function AuditCard() {
  const audit = useApi<AuditRow[]>("/api/audit", 10000);
  return (
    <Card title="Audit log" actions={<span className="tiny muted">who did what; never passwords, tokens or source</span>}>
      {(audit.data ?? []).length === 0 ? <Empty>Nothing yet.</Empty> : (
        <table className="table">
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Outcome</th><th>Repo</th><th>Detail</th></tr></thead>
          <tbody>
            {audit.data!.slice(0, 40).map((a) => (
              <tr key={a.audit_id}>
                <td className="small">{when(a.at)}</td><td>{a.actor}</td><td className="mono small">{a.action}</td>
                <td><StatusBadge state={a.outcome} /></td><td>{a.repo ?? "—"}</td>
                <td className="mono tiny">{Object.entries(a.detail ?? {}).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}
