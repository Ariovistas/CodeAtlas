import { useState } from "react";
import { get, post, qs, type Answer, type AnswerRow } from "../api";
import { useApp } from "../context";
import { useAction, useApi } from "../hooks";
import { Badge, Card, Code, Empty, ErrorNote, Link, PageHead, short, StatusBadge, when } from "../ui";

export default function Ask() {
  const { snapshotId, repo } = useApp();
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const act = useAction();
  const history = useApi<AnswerRow[]>(repo ? `/api/answers${qs({ repo: repo.name })}` : null);

  const ask = async (text: string) => {
    if (!snapshotId || !text.trim()) return;
    const res = await act.run(() => post<Answer>(`/api/snapshots/${snapshotId}/ask`, { question: text.trim() }));
    if (res) {
      setAnswer(res);
      history.reload();
    }
  };
  const open = async (id: number) => {
    const res = await act.run(() => get<Answer>(`/api/answers/${id}`));
    if (res) setAnswer(res);
  };

  if (!snapshotId) return <Empty>Import a repository first.</Empty>;
  return (
    <>
      <PageHead
        title="Ask"
        sub="Questions are answered only from retrieved source. Every claim cites evidence that is re-checked against the stored bytes; if the source does not cover the question, CodeAtlas says so instead of guessing."
      />
      <div className="split split-right">
        <div className="stack">
          <Card>
            <form className="search-form" onSubmit={(e) => { e.preventDefault(); ask(question); }}>
              <input className="big" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="How is a paid invoice refunded?" aria-label="Question" />
              <button className="primary" disabled={act.busy}>{act.busy ? "Thinking…" : "Ask"}</button>
            </form>
            <div className="inline" style={{ marginTop: 10 }}>
              {["How is a paid invoice refunded?", "Where are overdue reminders sent?", "How does CSV export avoid formula injection?", "Which Kubernetes operator deploys this?"].map((s) => (
                <button key={s} className="chip" onClick={() => { setQuestion(s); ask(s); }}>{s}</button>
              ))}
            </div>
          </Card>
          <ErrorNote error={act.error} />
          {answer && <AnswerView a={answer} />}
        </div>
        <Card title="Earlier answers">
          {(history.data ?? []).length === 0 ? <Empty>None yet.</Empty> : (
            <ul className="history">
              {history.data!.map((h) => (
                <li key={h.answer_id}>
                  <button className="link" onClick={() => open(h.answer_id)}>{h.question}</button>
                  <div className="tiny muted"><StatusBadge state={h.status} /> {h.asked_by} · {when(h.created_at)}</div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}

function AnswerView({ a }: { a: Answer }) {
  const byId = new Map(a.evidence.map((e) => [e.id, e]));
  return (
    <>
      <Card
        title={<>Answer <StatusBadge state={a.status} /></>}
        actions={<span className="tiny muted">{a.model ?? "evidence only"}{a.elapsed_ms ? ` · ${a.elapsed_ms} ms` : ""}</span>}
      >
        {a.claims.length === 0 ? (
          <div className="note note-warn">
            {a.status === "evidence_only"
              ? "No answer model is configured, so here is the verified evidence on its own."
              : "Not enough evidence in this commit to answer. Nothing was made up."}
          </div>
        ) : (
          <ol className="claims">
            {a.claims.map((c, i) => (
              <li key={i}>
                <span>{c.text}</span>{" "}
                {c.evidence_ids.map((id) => (
                  <a key={id} href={`#ev-${id}`} className="cite" title={byId.get(id)?.path}>{id}</a>
                ))}
              </li>
            ))}
          </ol>
        )}
        {a.limitations && <p className="tiny muted limitations">{a.limitations}</p>}
      </Card>
      <Card title={`Evidence (${a.evidence.length})`}>
        {a.evidence.map((e) => (
          <div key={e.id} id={`ev-${e.id}`} className="evidence">
            <div className="inline">
              <b className="cite">{e.id}</b>
              <Link to={`/explore${qs({ path: e.path, line: e.start_line, end: e.end_line })}`}><span className="mono">{e.path}:{e.start_line}–{e.end_line}</span></Link>
              <span className="mono tiny muted">@ {short(e.commit, 8)}</span>
              {e.verified ? <Badge tone="good" title="excerpt bytes match the stored blob">verified</Badge> : <Badge tone="bad">{e.verification ?? "unverified"}</Badge>}
              {e.permalink && <a href={e.permalink} target="_blank" rel="noreferrer noopener" className="tiny">GitHub</a>}
            </div>
            <Code text={e.excerpt} startLine={e.start_line} />
          </div>
        ))}
      </Card>
    </>
  );
}
