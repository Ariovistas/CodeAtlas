// Thin typed client for the CodeAtlas HTTP API. The CSRF token from /api/auth/me is sent
// on every state-changing request; the session itself lives in an HttpOnly cookie.

let csrf = "";
export function setCsrf(token: string) {
  csrf = token;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
  const res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: "same-origin" });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const detail = data && typeof data.detail === "string" ? data.detail : res.statusText;
    throw new ApiError(res.status, detail);
  }
  return data as T;
}

export const get = <T,>(url: string) => request<T>("GET", url);
export const post = <T,>(url: string, body: unknown = {}) => request<T>("POST", url, body);
export const del = <T,>(url: string) => request<T>("DELETE", url);

export function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "" && v !== false) p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}

// ---------------------------------------------------------------- types
export interface Me { authenticated: boolean; username?: string; is_admin?: boolean; csrf?: string; mode: "local" | "sign-in" | "token" }
export interface SnapshotRef { snapshot_id: number; commit_oid: string; ref: string; state: string; created_at: string }
export interface Repo {
  repo_id: number; name: string; active_snapshot_id: number | null; tracked_ref: string; provider: string | null;
  provider_owner: string | null; provider_name: string | null; webhook: boolean; active_commit: string | null; role: string;
  snapshots: SnapshotRef[];
}
export interface SnapshotInfo {
  snapshot_id: number; repo_id: number; repo: string; commit_oid: string; ref: string; state: string; created_at: string;
  stats: Record<string, number | string | Record<string, number>>;
}
export interface FileRow { file_id: number; path: string; language: string | null; size: number; eligible: number; skip_reason: string | null; diagnostics: string | null }
export interface SymbolRow { symbol_id: number; kind: string; qualname: string; path: string; start_line: number; end_line: number }
export interface Source {
  path: string; commit: string; language: string | null; sha256: string; diagnostics: string | null; text: string;
  symbols: SymbolRow[]; permalink?: string | null;
}
export interface Hit {
  chunk_id: number; path: string; label: string; kind: string; start_line: number; end_line: number; score: number;
  reasons: string[]; preview: string; lanes: Record<string, number>; language: string | null;
}
export interface SearchResult { query: string; mode: string; hits: Hit[]; lanes: Record<string, number>; notes: string[]; truncated?: string[] }
export interface Edge {
  edge_type: string; status: string; reason: string; target_name?: string; site_line: number;
  target_id?: number | null; target_qualname?: string | null; target_path?: string | null; target_line?: number | null;
  source_id?: number; source_qualname?: string; source_path?: string; candidates?: number[];
}
export interface GraphNode { symbol_id: number; qualname: string; kind: string; path: string; start_line: number; end_line: number; depth: number; via: { from: string; rel: string; edge_type: string; status: string }[] }
export interface GraphView {
  symbol: SymbolRow; outgoing: Edge[]; incoming: Edge[];
  expansion: { nodes: GraphNode[]; edges: { from: number; to: number; edge_type: string; status: string; reason?: string }[]; truncated: string[] };
}
export interface Evidence {
  id: string; path: string; label: string; start_line: number; end_line: number; commit: string; excerpt: string;
  verified: boolean; verification?: string; permalink?: string | null; sha256: string;
}
export interface Claim { text: string; evidence_ids: string[] }
export interface Answer {
  answer_id?: number; question: string; status: string; model: string | null; claims: Claim[]; evidence: Evidence[];
  limitations?: string; prompt_version?: string; elapsed_ms?: number;
}
export interface AnswerRow { answer_id: number; repo: string; snapshot_id: number; question: string; status: string; model: string; asked_by: string; created_at: string }
export interface Compare {
  from_commit: string; to_commit: string; added: string[]; deleted: string[]; modified: string[];
  renamed: { from: string; to: string }[]; symbol_changes: { path: string; symbol: string; change: string; line: number }[];
}
export interface Job {
  job_id: number; kind: string; repo_id: number | null; state: string; stage: string; progress: number; error: string | null;
  requested_by: string; created_at: number; started_at: number | null; finished_at: number | null; params: Record<string, unknown>;
}
export interface SplitMetrics { "recall@1": number; "recall@5": number; "recall@10": number; mrr: number; "ndcg@10": number; n: number; mrr_ci95: [number, number] }
export interface EvalReport {
  job_id?: number; dataset: string; snapshot_id: number; commit: string; eval_version: string; elapsed_s: number;
  splits: Record<string, { count: number; sha256: string }>;
  variants: Record<string, { dev: SplitMetrics; holdout: SplitMetrics; all: SplitMetrics; latency_ms: { p50: number; p95: number } }>;
  graph: { labelled_calls: number; precision_resolved: number | null; coverage_resolved: number; coverage_any: number; wrong_resolved: unknown[]; missed: unknown[] };
  answers: Record<string, number | string | null>;
}
export interface Health { status: string; problems: string[]; version: string; schema_version: number; database?: string; disk_free_mib?: number;
  jobs?: Record<string, number>; index?: Record<string, unknown>; answer_mode: string; repos?: number; auth: string; embedding_profile: string }
export interface User { user_id: number; username: string; is_admin: number | boolean; disabled: number | boolean; created_at: string }
export interface AuditRow { audit_id: number; at: string; actor: string; action: string; outcome: string; repo: string | null; detail: Record<string, unknown> }
export interface Grant { username: string; role: string; created_at: string }
