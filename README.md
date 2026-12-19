# CodeAtlas

[![CI](https://img.shields.io/badge/CI-GitHub_Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![React + TypeScript](https://img.shields.io/badge/UI-React_%2B_TypeScript-61DAFB?logo=react&logoColor=black)
![SQLite](https://img.shields.io/badge/store-SQLite_FTS5-003B57?logo=sqlite&logoColor=white)
![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)

**Ask questions about a codebase and get answers that point to the exact lines, at the exact commit.**

CodeAtlas indexes Git repositories commit by commit. It extracts symbols and a call graph that labels
every edge it cannot prove, searches with four lanes fused together (exact names, full text,
embeddings and the call graph), and answers plain-English questions with citations that are
re-checked against the stored bytes before you see them. When the code does not answer the question,
it says so. It runs on your machine, needs no model to be useful, and keeps every indexed commit so
you can compare them.

![Search: each hit shows which lanes found it](docs/screenshots/search.png)

---

## Contents

- [Highlights](#highlights)
- [Quick start](#quick-start)
- [The demo](#the-demo)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Evaluation](#evaluation)
- [Using it on your own code](#using-it-on-your-own-code)
- [Sign-in, roles and webhooks](#sign-in-roles-and-webhooks)
- [CLI and API](#cli-and-api)
- [Plan coverage](#plan-coverage)
- [Development](#development)
- [Limits](#limits)

## Highlights

| | |
|---|---|
| **Commit-bound index** | Reads committed Git objects only: no checkout, no hooks, no repository code is ever run. Each import is staged, verified and then activated in one pointer swap, so a failed import leaves the previous commit live. |
| **Honest call graph** | Python (via `ast`) and TypeScript/JavaScript. Every import and call edge is `resolved`, `candidate`, `external` or `unresolved`, with the reason. Measured precision of resolved edges on the labelled set: **1.00**. |
| **Hybrid search** | Exact identifier lane, SQLite FTS5 with camelCase/snake_case splitting, a dense lane (local, deterministic `hash-v1` embeddings by default) and optional call-graph neighbours, fused with reciprocal-rank fusion. Every hit shows which lanes found it and why. |
| **Cited answers** | Answers are built only from retrieved evidence. Each claim must cite evidence IDs, unknown IDs are rejected, and every citation's commit, byte span and SHA-256 is re-verified. Works with Ollama, any OpenAI-compatible endpoint, or the built-in extractive answerer (no model at all). |
| **Commit comparison** | Files added, deleted, modified and renamed, and the symbols that changed inside them. |
| **GitHub sync** | Signed `push` webhooks (HMAC-SHA256, constant-time check, replay protection by delivery ID) queue a sync for the tracked branch only. |
| **Evaluation lab** | 48 labelled questions over a synthetic repository, a frozen dev/holdout split, Recall@k, MRR with 95% bootstrap intervals, nDCG, latency, call-graph precision and coverage, and answer abstention. |
| **Team-ready** | Optional sign-in (scrypt hashes, server-side sessions, CSRF tokens, throttling), owner/reader grants per repository, an audit trail, durable background jobs with cancel and retry, backup and restore with a checksummed manifest. |
| **Three front doors** | React + TypeScript web app, REST API (OpenAPI at `/docs`) and a CLI, all on the same workspace. |

## Quick start

Requirements: **Python 3.10+** and **Git**. Node 22 is only needed if you change the web app (a built copy ships in the package).

```bash
git clone https://github.com/Ariovistas/CodeAtlas.git && cd CodeAtlas
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"

python scripts/demo.py                                  # about 3 seconds, no network, no model
CODEATLAS_HOME=.codeatlas-demo codeatlas serve          # open http://127.0.0.1:8765
```

Or with Docker (builds the web app too, then loads the demo on first start):

```bash
docker compose up --build                               # open http://127.0.0.1:8000
```

The container turns sign-in on with two **demo-only** users, `admin` / `demo-admin-password` and
`reader` / `demo-reader-password`. They exist so the sign-in screen can be tried locally, and the port is
published on `127.0.0.1` only. Create your own users for anything real
(`docker compose exec codeatlas codeatlas user add <name> --admin`).

## The demo

`scripts/demo.py` builds two small synthetic repositories (**Ledgerly**, a Python + TypeScript invoicing
app with a planned history of commits, and **TinyShop**), then walks through every feature. Trimmed output:

```text
== Index three commits of Ledgerly and one of TinyShop (as background jobs) ==
ledgerly  active 0058fc0805 · 3 snapshot(s)
ledgerly HEAD: 29 files, 108 symbols, 111 chunks, 111 vectors (hash-v1)

== Hybrid search: each hit shows the lanes that found it ==
  “refund a paid invoice”
   1. void_invoice                     ledgerly/billing/invoices.py:37  [lexical#2, dense#1]
   2. refund_payment                   ledgerly/billing/payments.py:26  [lexical#1, dense#2]
  “outstanding_balance”
   1. outstanding_balance              ledgerly/billing/payments.py:7   [exact#1, lexical#1, dense#1]

== Call graph around refund_payment (depth 2, candidates included) ==
   calls  InvoiceRepository.get_invoice      candidate  line 28
   calls  Money                              resolved   line 33
   calls  outstanding_balance                resolved   line 34
   expansion: 17 nodes, 23 edges

== Ask: answers cite source, and every citation is re-verified ==
  Q: How is a paid invoice refunded?
  status: answered
   - `refund_payment(...)` in ledgerly/billing/payments.py (lines 26-37) is a function: Give money back on a paid invoice ...  [E2]
   evidence: 6/6 verified
  Q: Which Kubernetes operator deploys this service?
  status: insufficient_evidence

== Compare the first and last Ledgerly commits ==
   added ['ledgerly/billing/reminders.py', 'ledgerly/fx.py']
   deleted ['SCRATCH.md']
   renamed [{'from': 'web/src/utils/format.ts', 'to': 'web/src/utils/money.ts'}]

== Signed GitHub webhook -> sync job -> new snapshot ==
   bad signature  -> 401
   good signature -> 202 {'queued': True, 'job_id': 5, 'coalesced': False}
   same delivery  -> 200 (duplicate ignored)
   active snapshot 3 -> 5; search finds: loyalty_discount

== Evaluation lab: 48 labelled questions, dev/holdout split ==
   variant                 dev MRR        95% CI  dev R@5  holdout MRR
   lexical                    0.86   0.77–0.94       1.00         0.60
   hybrid                     0.80   0.69–0.89       1.00         0.65
   hybrid+rerank              0.74   0.62–0.84       0.97         0.71
   graph: precision 1.00, coverage 0.65 resolved / 1.00 with candidates
   answers: 41/42 answered, 4/6 declined, citation validity 1.00
```

Options: `--quick` skips the evaluation, `--with-users` turns sign-in on with the demo users, and
`--write-docs` refreshes [`docs/eval/`](docs/eval/). `scripts/demo.sh` runs the demo and then starts the server.

## Screenshots

All screenshots are of the real app running on the demo workspace.

| Overview | Explore |
|---|---|
| ![Overview: stats, repositories, import and jobs](docs/screenshots/overview.png) | ![Explore: source at a cited range with its symbols](docs/screenshots/explore.png) |
| **Call graph** (depth 2, candidates dashed) | **Ask** (claims cite verified evidence) |
| ![Call graph around refund_payment](docs/screenshots/graph.png) | ![A cited answer with verified evidence](docs/screenshots/ask.png) |
| **Compare** | **Evaluation lab** |
| ![Commit comparison](docs/screenshots/compare.png) | ![MRR and Recall@5 by variant with confidence intervals](docs/screenshots/evaluation.png) |

The Admin page (health, users, grants, webhook secret, jobs and audit) is in [`docs/screenshots/admin.png`](docs/screenshots/admin.png).

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        G[(Git repository<br/>committed objects only)]
        GH[GitHub push webhook<br/>HMAC-SHA256]
    end

    subgraph Indexing["Indexing (background job queue)"]
        R[Snapshot reader<br/>ls-tree / cat-file, no checkout]
        B[(Blob store<br/>by SHA-256)]
        A[Analysers<br/>Python ast · TS/JS scanner]
        RES[Resolver<br/>edges + status + reason]
        CH[Chunker]
        EMB[Embedder<br/>hash-v1]
        V{Verify<br/>spans, digests,<br/>no cross-snapshot edges}
        ACT[Activate<br/>atomic pointer swap]
    end

    subgraph Store["SQLite (WAL)"]
        S[(snapshots · symbols · edges<br/>chunks · FTS5 · vectors<br/>users · grants · jobs · audit)]
    end

    subgraph Retrieval
        L1[Exact lane]
        L2[Full-text lane]
        L3[Dense lane]
        L4[Graph lane<br/>bounded BFS]
        RRF[RRF fusion<br/>+ optional rerank]
    end

    subgraph Answering
        EV[Evidence E1..En]
        LLM[Ollama / OpenAI-compatible /<br/>extractive answerer]
        CV[Citation check<br/>ID + commit + span + SHA-256]
    end

    UI[React web app]
    API[FastAPI REST]
    CLI[CLI]

    G --> R --> B --> A --> RES --> CH --> EMB --> V --> ACT --> S
    GH --> API
    S --> L1 & L2 & L3 & L4 --> RRF --> EV --> LLM --> CV
    UI --> API
    CLI --> S
    API --> S
    CV --> API
```

More detail, including the data model and the safety boundaries, is in [docs/architecture.md](docs/architecture.md).

## Evaluation

Run it with `codeatlas eval --repo ledgerly`, from the web app's Evaluation page, or with `make eval`.
The dataset (`src/codeatlas/eval/datasets/ledgerly-v1.json`) has 48 questions: 32 dev, 10 holdout and 6
that the code cannot answer. Questions are split by family, so paraphrases of one question never land on
both sides. Results at the Ledgerly HEAD commit:

| Variant | dev R@5 | dev MRR (95% CI) | holdout MRR | p95 latency |
|---|---|---|---|---|
| exact | 0.06 | 0.06 (0.00–0.16) | 0.00 | 0.5 ms |
| lexical | **1.00** | **0.86** (0.77–0.94) | 0.60 | 1.4 ms |
| dense (`hash-v1`) | 0.94 | 0.73 (0.62–0.84) | 0.62 | 0.9 ms |
| **hybrid** (default) | **1.00** | 0.80 (0.69–0.89) | 0.65 | 2.0 ms |
| hybrid + rerank | 0.97 | 0.74 (0.62–0.84) | **0.71** | 5.5 ms |
| hybrid + graph | 0.88 | 0.62 (0.49–0.75) | 0.56 | 2.4 ms |
| hybrid + graph + rerank | 0.94 | 0.73 (0.61–0.84) | 0.64 | 5.7 ms |

<p>
<img src="docs/eval/mrr-by-variant.svg" alt="MRR by variant" width="49%">
<img src="docs/eval/recall5-by-variant.svg" alt="Recall@5 by variant" width="49%">
</p>

What the numbers say, plainly:

- **Lexical search is the strongest single lane on this small set.** Hybrid matches its recall and holds up a little better on the paraphrased holdout questions. The confidence intervals overlap, and 32 dev questions cannot separate them.
- **Adding call-graph neighbours lowers MRR here**, so it is off by default and is an explicit option in the UI, CLI and API. The reranker helps on holdout but not on dev. Both are measured, not assumed.
- The call graph has **precision 1.00** on resolved edges. Resolved edges alone find 65% of the labelled calls, and 100% once candidates are included.
- The extractive answerer answered 41 of 42 answerable questions and declined 4 of 6 unanswerable ones, with every citation valid.

The full report is in [docs/evaluation.md](docs/evaluation.md) and [docs/eval/report.md](docs/eval/report.md).

## Using it on your own code

```bash
export CODEATLAS_ROOTS=~/code                 # only repositories under these folders can be imported
codeatlas import ~/code/my-project            # HEAD; or --ref main / --ref v1.2.0 / --ref <sha>
codeatlas search "parseConfig"                # --mode exact|lexical|dense|hybrid, --graph, --rerank
codeatlas graph loadConfig
codeatlas ask "how are config files loaded?"
codeatlas compare <old-commit>                # against the active commit
codeatlas serve                               # http://127.0.0.1:8765
```

**Written answers with a free local model (optional).** Install [Ollama](https://ollama.com),
run `ollama pull qwen2.5-coder:1.5b`, and leave `CODEATLAS_LLM=auto`. With Docker, use
`docker compose --profile ollama up --build`. To use a hosted OpenAI-compatible endpoint instead, set
your own `CODEATLAS_OPENAI_API_KEY`. Without either, answers come from the built-in extractive answerer,
which quotes the cited source and never invents behaviour. All settings are in [`.env.example`](.env.example).

## Sign-in, roles and webhooks

CodeAtlas starts in single-user local mode. Adding the first user turns sign-in on:

```bash
codeatlas user add alice --admin              # prompts for a password
codeatlas grant my-project bob reader         # owner | reader
```

People without a grant get "not found" for that repository, so they cannot even confirm it exists.
Scripts can use `CODEATLAS_API_TOKEN` as a bearer token. `codeatlas serve` refuses to listen beyond
localhost until a user or a token exists.

To keep an index current from GitHub, point a `push` webhook at `/api/webhooks/github/<repo>` with the
secret from `codeatlas webhook-secret <repo>` (shown once). A valid push to the tracked branch queues one
sync, which re-reads the enrolled local clone, so keep that clone fetched (for example with a scheduled
`git fetch`). Pushes to other branches and repeated deliveries are ignored.

## CLI and API

| Command | What it does |
|---|---|
| `import`, `repos`, `delete`, `export` | Index a commit, list repositories, two-phase delete, export metadata |
| `search`, `graph`, `ask`, `compare` | The four questions CodeAtlas answers |
| `track`, `webhook-secret`, `sync` | Follow a branch and keep it current |
| `user`, `grant`, `revoke` | Sign-in users and per-repository roles |
| `jobs`, `worker` | Durable background jobs (imports, syncs, evaluations, purges) |
| `eval` | Score retrieval, graph and answers on a labelled dataset |
| `backup`, `verify-backup`, `restore`, `reindex`, `gc`, `health` | Operations |
| `serve` | Web app, API and background worker |

The REST API is documented interactively at `/docs` while the server runs, and summarised in
[docs/api.md](docs/api.md).

## Plan coverage

CodeAtlas follows its design plan. Status of each capability:

| Plan capability | Status | Notes |
|---|---|---|
| C001 Enrollment and access | Built | Approved roots, users, sessions, CSRF, owner/reader grants, API token, audit trail |
| C002–C003 Snapshots and coordinate ledger | Built | Committed objects only; byte/line ledger with BOM, CRLF and Unicode tests |
| C004–C005 Parsing and symbols | Built (lighter parsers) | Python `ast`; a TS/JS scanner instead of pinned Tree-sitter grammars |
| C006–C007 Imports and call graph | Built | Python and TS/JS calls with status and reason; precision measured on labelled truth |
| C008–C009 Chunking and incremental indexing | Built | Blob-level analysis cache, durable job queue with cancel and retry, staged activation |
| C010 Lexical and exact search | Built | FTS5, identifier splitting, language, kind and path filters |
| C011 Dense embeddings and hybrid fusion | Built (local baseline) | Deterministic `hash-v1` embeddings in SQLite; no Qdrant or neural model yet |
| C012 Graph expansion and reranking | Built | Bounded BFS (depth 2, 100 nodes); a feature-based reranker, not a cross-encoder |
| C013–C014 Cited answers and verification | Built | JSON claims, ID validation, repair retry, digest re-check, GitHub permalinks, stored answers |
| C015 Comparison and GitHub sync | Built | Commit compare; signed webhooks and tracked-branch sync of the local clone |
| C016 Evaluation laboratory | Built | Labelled dataset, frozen splits, bootstrap CIs, graph and answer metrics, SVG charts |
| C017 Lifecycle, recovery, telemetry | Built | Two-phase delete, export, online backup/restore with manifest, reindex, GC, health, structured logs |
| C018 Workspace, API, distribution | Built | React + TypeScript app, REST API, CLI, Dockerfile, Compose, CI |

Not yet done from the plan: an isolated parsing worker process, Tree-sitter grammars, a neural
embedding model, a cross-encoder reranker, remote fetch during sync, a formal accessibility audit, the
plan's performance gates, and signed release artifacts.

## Development

```bash
make install        # pip install -e '.[dev]'
make lint           # ruff
make test           # pytest: 140+ tests
make ui             # rebuild the web app into src/codeatlas/api/static
make demo           # run the demo
```

The frontend lives in [`frontend/`](frontend) (React 19, TypeScript, Vite). For live reloading, run
`codeatlas serve` and, in another terminal, `npm run dev` in `frontend/`; Vite proxies `/api` to the
server on port 8765.

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs ruff, pytest on Python 3.11–3.13,
the demo plus a live server smoke test, a TypeScript check and frontend build, and a Docker build with
a container health check.

Project layout:

```text
src/codeatlas/
  source/      Git snapshot reader, byte/line coordinate ledger
  analysis/    Python and TS/JS analysers, edge resolver
  index/       chunker, staged indexer (stage → verify → activate)
  retrieval/   terms, embeddings, graph BFS, rank (RRF + rerank), search
  qa/          model clients, extractive answerer, evidence and citation checks
  sync/        commit compare, GitHub webhook, sync planning
  ops/         delete, export, backup/restore, reindex, GC, health
  eval/        runner and labelled datasets
  fixtures/    the synthetic Ledgerly and TinyShop repositories
  api/         FastAPI app and the built web app (static/)
  auth.py, jobs.py, logs.py, workspace.py, db.py, config.py, cli.py
frontend/      React + TypeScript source of the web app
scripts/       demo.py, demo.sh, docker-entrypoint.sh, make_demo_repo.py
docs/          architecture, API, evaluation, screenshots
tests/         140+ tests
```

## Limits

- The dense lane's default embeddings are a hashing baseline: fast, private and deterministic, but lexical rather than semantic. A neural profile is the next step.
- Sync re-reads a local clone; CodeAtlas does not fetch from remotes itself.
- One process with SQLite: right for a person or a small team, not for thousands of repositories.
- The numbers above come from one small synthetic repository. Treat them as a regression baseline, not a benchmark.

See [SECURITY.md](SECURITY.md) for the threat model and how to report a problem, and
[CHANGELOG.md](CHANGELOG.md) for what changed.

## License

Apache-2.0. See [LICENSE](LICENSE).

---

Part of [my software portfolio](https://ariovistas.github.io): projects across AI, security, cloud, DevOps, backend and web.
