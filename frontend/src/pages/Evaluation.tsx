import { useState } from "react";
import { post, qs, type EvalReport, type Job } from "../api";
import { GroupedBars, Meter } from "../charts";
import { useApp } from "../context";
import { useAction, useApi } from "../hooks";
import { Card, Empty, ErrorNote, PageHead, short, StatusBadge } from "../ui";

const ORDER = ["exact", "lexical", "dense", "hybrid", "hybrid+rerank", "hybrid+graph", "hybrid+graph+rerank"];

export default function Evaluation() {
  const { snapshotId } = useApp();
  const datasets = useApi<string[]>("/api/eval/datasets");
  const [dataset, setDataset] = useState("ledgerly-v1");
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useApi<Job>(jobId ? `/api/jobs/${jobId}` : null, jobId ? 1000 : 0);
  const running = job.data && (job.data.state === "queued" || job.data.state === "running");
  const report = useApi<EvalReport | null>(snapshotId ? `/api/eval${qs({ snapshot_id: snapshotId, j: job.data?.state === "succeeded" ? jobId : "" })}` : null);
  const act = useAction();

  if (!snapshotId) return <Empty>Import a repository first.</Empty>;
  const r = report.data;
  const variants = r ? ORDER.filter((v) => v in r.variants) : [];
  return (
    <>
      <PageHead
        title="Evaluation lab"
        sub="Score every search variant, the call graph and the answers on a labelled question set with a held-out split, so a change is measured instead of guessed."
        actions={
          <>
            <select value={dataset} onChange={(e) => setDataset(e.target.value)} aria-label="Dataset">
              {(datasets.data ?? ["ledgerly-v1"]).map((d) => <option key={d}>{d}</option>)}
            </select>
            <button
              className="primary"
              disabled={act.busy || !!running}
              onClick={async () => {
                const res = await act.run(() => post<{ job_id: number }>(`/api/snapshots/${snapshotId}/eval`, { dataset }));
                if (res) setJobId(res.job_id);
              }}
            >{running ? "Running…" : "Run evaluation"}</button>
          </>
        }
      />
      <ErrorNote error={act.error} />
      {job.data && (
        <Card>
          <div className="inline">
            Job {job.data.job_id} <StatusBadge state={job.data.state} /> <span className="small">{job.data.stage}</span>
            <div className="bar wide"><div style={{ width: `${Math.round(job.data.progress * 100)}%` }} /></div>
          </div>
          {job.data.error && <div className="note note-bad">{job.data.error}</div>}
        </Card>
      )}
      {!r && <Card><Empty>No evaluation for this commit yet. The built-in Ledgerly dataset matches the sample repository from the demo; press “Run evaluation”.</Empty></Card>}
      {r && (
        <>
          <p className="tiny muted">
            Dataset <b>{r.dataset}</b> at commit <span className="mono">{short(r.commit)}</span> · {r.eval_version} · {r.elapsed_s}s ·
            dev {r.splits.dev?.count} / holdout {r.splits.holdout?.count} / unanswerable {r.splits.unanswerable?.count} questions
            (split fingerprint <span className="mono">{r.splits.dev?.sha256}</span>)
          </p>
          <div className="grid-2">
            <Card title="MRR by variant (bars: dev and holdout, whiskers: 95% bootstrap CI)">
              <GroupedBars
                series={[{ name: "dev", color: "#2563eb" }, { name: "holdout", color: "#f59e0b" }]}
                groups={variants.map((v) => ({
                  label: v,
                  values: [r.variants[v].dev.mrr, r.variants[v].holdout.mrr],
                  ci: [r.variants[v].dev.mrr_ci95, r.variants[v].holdout.mrr_ci95],
                }))}
              />
            </Card>
            <Card title="Recall@5 by variant">
              <GroupedBars
                series={[{ name: "dev", color: "#0d9488" }, { name: "holdout", color: "#a855f7" }]}
                groups={variants.map((v) => ({ label: v, values: [r.variants[v].dev["recall@5"], r.variants[v].holdout["recall@5"]] }))}
              />
            </Card>
          </div>
          <Card title="All metrics (dev split)">
            <table className="table num">
              <thead><tr><th>Variant</th><th>R@1</th><th>R@5</th><th>R@10</th><th>MRR</th><th>MRR 95% CI</th><th>nDCG@10</th><th>Holdout MRR</th><th>p50 ms</th><th>p95 ms</th></tr></thead>
              <tbody>
                {variants.map((v) => {
                  const m = r.variants[v];
                  return (
                    <tr key={v}>
                      <td className="mono">{v}</td>
                      <td>{m.dev["recall@1"].toFixed(2)}</td><td>{m.dev["recall@5"].toFixed(2)}</td><td>{m.dev["recall@10"].toFixed(2)}</td>
                      <td><b>{m.dev.mrr.toFixed(2)}</b></td><td className="muted">{m.dev.mrr_ci95[0].toFixed(2)}–{m.dev.mrr_ci95[1].toFixed(2)}</td>
                      <td>{m.dev["ndcg@10"].toFixed(2)}</td><td>{m.holdout.mrr.toFixed(2)}</td>
                      <td>{m.latency_ms.p50}</td><td>{m.latency_ms.p95}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </Card>
          <div className="grid-2">
            <Card title="Call graph quality">
              <Meter label="Precision of resolved edges" value={r.graph.precision_resolved} />
              <Meter label="Labelled calls found as resolved edges" value={r.graph.coverage_resolved} />
              <Meter label="Labelled calls found as resolved or candidate edges" value={r.graph.coverage_any} />
              <p className="tiny muted">{r.graph.labelled_calls} hand-labelled calls in the sample repository.</p>
            </Card>
            <Card title="Answers (built-in extractive answerer)">
              <Meter label="Answerable questions answered" value={r.answers.answer_rate_answerable as number} />
              <Meter label="Unanswerable questions declined" value={r.answers.abstention_rate_unanswerable as number} />
              <Meter label="Citations that verify against the stored bytes" value={r.answers.citation_validity as number} />
              <p className="tiny muted">{String(r.answers.citations)} citations checked.</p>
            </Card>
          </div>
        </>
      )}
    </>
  );
}
