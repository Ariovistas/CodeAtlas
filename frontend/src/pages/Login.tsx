import { useState } from "react";
import { post } from "../api";
import { useAction } from "../hooks";
import { ErrorNote } from "../ui";

export default function Login({ onSignedIn }: { onSignedIn: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await run(() => post("/api/auth/login", { username, password }));
    if (ok) onSignedIn();
  };
  return (
    <div className="login">
      <form className="card login-card" onSubmit={submit}>
        <div className="brand dark">
          <img src="/favicon.svg" alt="" width={30} height={30} />
          <span>Code<b>Atlas</b></span>
        </div>
        <p className="muted">Sign in to search, explore and ask questions about the repositories you have access to.</p>
        <label className="field">
          <span>Username</span>
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
        </label>
        <label className="field">
          <span>Password</span>
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        </label>
        <ErrorNote error={error} />
        <button className="primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        <p className="tiny muted">Five wrong passwords in 15 minutes pause sign-in for that account.</p>
      </form>
    </div>
  );
}
