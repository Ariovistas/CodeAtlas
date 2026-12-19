import { useCallback, useEffect, useMemo, useState } from "react";
import { get, post, setCsrf, type Health, type Me, type Repo } from "./api";
import { AppCtx, type AppState } from "./context";
import { useApi } from "./hooks";
import { navigate, useLocation } from "./router";
import { Link, short, Spinner } from "./ui";
import Overview from "./pages/Overview";
import Explore from "./pages/Explore";
import Search from "./pages/Search";
import Graph from "./pages/Graph";
import Ask from "./pages/Ask";
import Compare from "./pages/Compare";
import Evaluation from "./pages/Evaluation";
import Admin from "./pages/Admin";
import Login from "./pages/Login";

const NAV = [
  { to: "/", label: "Overview", icon: "◎" },
  { to: "/explore", label: "Explore", icon: "▤" },
  { to: "/search", label: "Search", icon: "⌕" },
  { to: "/graph", label: "Call graph", icon: "⌘" },
  { to: "/ask", label: "Ask", icon: "?" },
  { to: "/compare", label: "Compare", icon: "⇄" },
  { to: "/eval", label: "Evaluation", icon: "▥" },
  { to: "/admin", label: "Admin", icon: "⚙" },
];

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [meError, setMeError] = useState<string | null>(null);
  const loadMe = useCallback(() => {
    get<Me>("/api/auth/me")
      .then((m) => {
        setCsrf(m.csrf ?? "");
        setMe(m);
      })
      .catch((e) => setMeError(String(e)));
  }, []);
  useEffect(loadMe, [loadMe]);

  if (meError) return <div className="center-note">CodeAtlas could not reach its API: {meError}</div>;
  if (!me) return <div className="center-note"><Spinner /></div>;
  if (!me.authenticated && me.mode === "sign-in") return <Login onSignedIn={loadMe} />;
  if (!me.authenticated)
    return (
      <div className="center-note">
        This server is protected by an API token. Use the CLI or the API with <code>Authorization: Bearer …</code>, or ask the
        administrator to create a sign-in user with <code>codeatlas user add</code>.
      </div>
    );
  return <Shell me={me} onSignOut={loadMe} />;
}

function Shell({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  const { path } = useLocation();
  const repos = useApi<Repo[]>("/api/repos");
  const health = useApi<Health>("/api/health", 30000);
  const [repoName, setRepoName] = useState<string>(() => localStorage.getItem("codeatlas.repo") ?? "");
  const [snapshotId, setSnapshotId] = useState<number | null>(null);

  const list = repos.data ?? [];
  const repo = useMemo(() => list.find((r) => r.name === repoName) ?? list[0] ?? null, [list, repoName]);
  useEffect(() => {
    if (!repo) return setSnapshotId(null);
    const stored = Number(sessionStorage.getItem(`codeatlas.snap.${repo.name}`));
    const valid = repo.snapshots.some((s) => s.snapshot_id === stored);
    setSnapshotId(valid ? stored : repo.active_snapshot_id);
  }, [repo]);

  const state: AppState = {
    me,
    repos: list,
    repo,
    snapshotId,
    setRepo: (name) => {
      localStorage.setItem("codeatlas.repo", name);
      setRepoName(name);
    },
    setSnapshot: (id) => {
      if (repo) sessionStorage.setItem(`codeatlas.snap.${repo.name}`, String(id));
      setSnapshotId(id);
    },
    refreshRepos: repos.reload,
  };

  const page = path.replace(/\/+$/, "") || "/";
  let body;
  switch (page) {
    case "/": body = <Overview />; break;
    case "/explore": body = <Explore />; break;
    case "/search": body = <Search />; break;
    case "/graph": body = <Graph />; break;
    case "/ask": body = <Ask />; break;
    case "/compare": body = <Compare />; break;
    case "/eval": body = <Evaluation />; break;
    case "/admin": body = <Admin />; break;
    default: body = <div className="empty">No page here. <Link to="/">Go to the overview</Link>.</div>;
  }

  const signOut = async () => {
    await post("/api/auth/logout").catch(() => undefined);
    setCsrf("");
    onSignOut();
    navigate("/");
  };

  return (
    <AppCtx.Provider value={state}>
      <div className="shell">
        <aside className="sidebar">
          <Link to="/" className="brand">
            <img src="/favicon.svg" alt="" width={26} height={26} />
            <span>Code<b>Atlas</b></span>
          </Link>
          <div className="picker">
            <label htmlFor="repo-pick">Repository</label>
            <select id="repo-pick" value={repo?.name ?? ""} onChange={(e) => state.setRepo(e.target.value)} disabled={!list.length}>
              {!list.length && <option value="">none yet</option>}
              {list.map((r) => <option key={r.repo_id} value={r.name}>{r.name}</option>)}
            </select>
            <label htmlFor="snap-pick">Commit</label>
            <select id="snap-pick" value={snapshotId ?? ""} onChange={(e) => state.setSnapshot(Number(e.target.value))} disabled={!repo}>
              {repo?.snapshots.filter((s) => s.state === "READY").slice().reverse().map((s) => (
                <option key={s.snapshot_id} value={s.snapshot_id}>
                  {short(s.commit_oid, 8)} · {s.ref}{s.snapshot_id === repo.active_snapshot_id ? " (active)" : ""}
                </option>
              ))}
            </select>
          </div>
          <nav>
            {NAV.map((n) => (
              <Link key={n.to} to={n.to} className={`nav ${page === n.to ? "active" : ""}`}>
                <span className="nav-icon" aria-hidden>{n.icon}</span>
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="sidebar-foot">
            <div className="inline">
              <span className={`dot ${health.data?.status === "ok" ? "dot-good" : "dot-bad"}`} />
              <span>{health.data ? `v${health.data.version} · ${health.data.embedding_profile}` : "checking…"}</span>
            </div>
            <div className="inline">
              <span>{me.username}{me.is_admin ? " (admin)" : ""}</span>
              {me.mode === "sign-in" && <button className="link" onClick={signOut}>Sign out</button>}
            </div>
          </div>
        </aside>
        <main className="main">{body}</main>
      </div>
    </AppCtx.Provider>
  );
}
