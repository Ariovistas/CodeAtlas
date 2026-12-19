import type { ReactNode } from "react";
import { navigate } from "./router";

export function Link({ to, children, className }: { to: string; children: ReactNode; className?: string }) {
  return (
    <a
      href={to}
      className={className}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
        e.preventDefault();
        navigate(to);
      }}
    >
      {children}
    </a>
  );
}

export function PageHead({ title, sub, actions }: { title: string; sub?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {sub && <p className="muted">{sub}</p>}
      </div>
      {actions && <div className="head-actions">{actions}</div>}
    </div>
  );
}

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className ?? ""}`}>
      {(title || actions) && (
        <div className="card-head">
          {title && <h3>{title}</h3>}
          {actions && <div className="card-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Badge({ tone = "muted", children, title }: { tone?: "good" | "warn" | "bad" | "info" | "muted" | "accent"; children: ReactNode; title?: string }) {
  return <span className={`badge badge-${tone}`} title={title}>{children}</span>;
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="stat">
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="note note-bad" role="alert">{error}</div>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Spinner() {
  return <span className="spinner" aria-label="loading" />;
}

export function short(sha: string | null | undefined, n = 10): string {
  return sha ? sha.slice(0, n) : "—";
}

export function pct(v: number | null | undefined, digits = 0): string {
  return v === null || v === undefined ? "—" : `${(v * 100).toFixed(digits)}%`;
}

export function when(ts: number | string | null | undefined): string {
  if (ts === null || ts === undefined) return "—";
  const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts.includes("T") ? ts : ts.replace(" ", "T") + "Z");
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

const LANE_TONE: Record<string, "good" | "info" | "accent" | "warn" | "muted"> = {
  exact: "good", lexical: "info", dense: "accent", graph: "warn",
};

export function LaneBadges({ lanes }: { lanes: Record<string, number> }) {
  return (
    <span className="inline">
      {Object.entries(lanes).map(([lane, rank]) => (
        <Badge key={lane} tone={LANE_TONE[lane] ?? "muted"} title={`rank ${rank} in the ${lane} lane`}>
          {lane} #{rank}
        </Badge>
      ))}
    </span>
  );
}

export function StatusBadge({ state }: { state: string }) {
  const tone = state === "succeeded" || state === "READY" || state === "ok" || state === "answered" || state === "resolved"
    ? "good"
    : state === "failed" || state === "FAILED" || state === "error"
      ? "bad"
      : state === "running" || state === "candidate" || state === "degraded"
        ? "warn"
        : state === "queued"
          ? "info"
          : "muted";
  return <Badge tone={tone}>{state.replace(/_/g, " ")}</Badge>;
}

export function Code({ text, startLine = 1, highlight }: { text: string; startLine?: number; highlight?: [number, number] | null }) {
  const lines = text.replace(/\n$/, "").split("\n");
  return (
    <pre className="code">
      {lines.map((l, i) => {
        const n = startLine + i;
        const on = highlight && n >= highlight[0] && n <= highlight[1];
        return (
          <div key={n} id={`L${n}`} className={on ? "code-line hl" : "code-line"}>
            <span className="ln">{n}</span>
            <span className="lc">{l || " "}</span>
          </div>
        );
      })}
    </pre>
  );
}
