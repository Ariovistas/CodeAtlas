# Evaluation

CodeAtlas ships an evaluation lab (plan capability C016) so that a change to search, the graph or the
answerer is measured instead of guessed.

## Dataset

`src/codeatlas/eval/datasets/ledgerly-v1.json` runs against the synthetic **Ledgerly** repository, which
`codeatlas.fixtures.ledgerly` builds the same way every time (fixed authors, dates and content, so the
commit IDs are reproducible).

- **48 questions** in families (auth, invoices, payments, money, tax, fx, storage, notify, reports, frontend). Each answerable
  question lists the file and symbol that should be retrieved.
- **Splits by family**: 32 dev, 10 holdout (the reports and frontend families, held out whole, so a paraphrase never leaks across and they are never used to tune weights),
  and 6 questions the code cannot answer (QuickBooks sync, a card gateway, two-factor sign-in, PDF rendering, tenant isolation, Kubernetes).
  Each split has a SHA-256 fingerprint in the report, so a silently edited split is visible.
- **37 labelled call edges** (`graph_truth`) for measuring the call graph.

Example question:

```json
{"id": "q01", "family": "auth",
 "question": "How are user passwords hashed before they are stored?",
 "expected": [{"path": "ledgerly/auth/passwords.py", "symbol": "hash_password"}]}
```

## Metrics

| Metric | Meaning |
|---|---|
| Recall@1, @5, @10 | Share of questions with an expected hit in the top k |
| MRR | Mean reciprocal rank of the first expected hit, with a 95% bootstrap interval (1,000 resamples, fixed seed) |
| nDCG@10 | Rank-weighted gain over all expected hits |
| p50 / p95 latency | Search time per question in milliseconds |
| Graph precision | Of resolved edges that touch a labelled call site, the share pointing at the right target |
| Graph coverage | Share of labelled calls found by resolved edges, and by resolved or candidate edges |
| Answered / declined | Answerable questions that got claims; unanswerable questions that got `insufficient_evidence` |
| Citation validity | Share of cited evidence that passed the digest re-check |

## Running it

```bash
codeatlas eval --repo ledgerly                       # all variants, report in eval-report/
codeatlas eval --repo ledgerly --variant hybrid --variant lexical --no-answers
codeatlas eval --list                                # built-in datasets
```

Or press **Run evaluation** on the Evaluation page: it queues a job and draws the charts when the job
finishes. Each run writes `report.json`, `report.md` and two SVG charts.

## Results at Ledgerly HEAD

See [eval/report.md](eval/report.md) for the full per-split table. Summary:

| Variant | dev R@5 | dev MRR (95% CI) | holdout MRR |
|---|---|---|---|
| exact | 0.06 | 0.06 (0.00–0.16) | 0.00 |
| lexical | 1.00 | 0.86 (0.77–0.94) | 0.60 |
| dense (`hash-v1`) | 0.94 | 0.73 (0.62–0.84) | 0.62 |
| hybrid | 1.00 | 0.80 (0.69–0.89) | 0.65 |
| hybrid + rerank | 0.97 | 0.74 (0.62–0.84) | 0.71 |
| hybrid + graph | 0.88 | 0.62 (0.49–0.75) | 0.56 |
| hybrid + graph + rerank | 0.94 | 0.73 (0.61–0.84) | 0.64 |

![MRR by variant](eval/mrr-by-variant.svg)
![Recall@5 by variant](eval/recall5-by-variant.svg)

Call graph: precision 1.00 on resolved edges; coverage 0.65 with resolved edges and 1.00 with candidates.
Answers (extractive answerer): 41 of 42 answered, 4 of 6 unanswerable declined, citation validity 1.00.

## Reading the results honestly

- The exact lane only wins on questions that name an identifier, which few natural questions do. It is
  still worth having: it puts `outstanding_balance` first when you type `outstanding_balance`.
- Lexical search leads on dev MRR, and hybrid keeps the same recall. The intervals overlap, so this set is
  too small to call a winner. Hybrid stays the default because it is steadier on paraphrases.
- `hash-v1` embeddings are a lexical-ish baseline. The dense lane exists so a neural profile can be dropped
  in and measured against the same splits.
- Call-graph expansion lowers MRR here: neighbours push the right answer down. It is opt-in.
- The extractive answerer declines only when retrieval finds nothing close. Two unanswerable questions
  still found loosely related code and were answered from it (with valid citations to real code).

## Adding a dataset

Put a JSON file with the same shape in `src/codeatlas/eval/datasets/`, point `fixture` at a builder in
`codeatlas.fixtures` (or index your own repository and run against its snapshot), and choose holdout
families before you look at any results.
