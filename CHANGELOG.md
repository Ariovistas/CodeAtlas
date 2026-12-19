# Changelog

All notable changes to CodeAtlas. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-18

The beta grows into a full build of most of the design plan.

### Added
- **Hybrid search**: a dense lane (local `hash-v1` embeddings stored per snapshot), a call-graph lane with
  bounded BFS (depth 2, 100 nodes, 20 neighbours, 10 seeds), an optional `features-v1` reranker over the
  top 40, language, kind and path filters, and per-hit lane ranks and reasons.
- **Call graph**: TypeScript/JavaScript call edges alongside Python, depth-2 expansion and an opt-in view of
  candidate edges.
- **Answers**: a built-in extractive answerer that needs no model, `insufficient_evidence` when retrieval
  finds nothing relevant, stored answers, and GitHub permalinks for repositories with a GitHub origin.
- **Sign-in and roles**: users with scrypt hashes, server-side sessions with CSRF tokens, sign-in
  throttling, admin plus per-repository owner and reader grants, "not found" for repositories you cannot
  see, and an audit trail.
- **Background jobs**: a durable queue for imports, syncs, evaluations and purges with progress, cancel,
  retry, stale-job recovery and coalescing.
- **GitHub sync**: tracked branches, per-repository webhook secrets, signed `push` webhooks with replay
  protection, and sync of the enrolled clone.
- **Lifecycle**: two-phase delete, metadata export, online backup and verified restore, reindex, garbage
  collection, health checks and structured logs.
- **Evaluation lab**: the Ledgerly fixture repository, a 48-question labelled dataset with frozen
  dev/holdout/unanswerable splits, Recall@k, MRR with bootstrap intervals, nDCG, latency, call-graph
  precision and coverage, answer metrics, and Markdown/JSON/SVG reports.
- **Web app**: a React + TypeScript (Vite) app with Overview, Explore, Search, Call graph, Ask, Compare,
  Evaluation and Admin pages, replacing the plain-JS page.
- **Demo**: `scripts/demo.py`, an end-to-end walk-through on the sample repositories.
- **Distribution**: Dockerfile (web build stage, non-root user, health check), Docker Compose with an
  optional Ollama profile, Makefile, and a GitHub Actions workflow (lint, tests on 3.11–3.13, demo and
  server smoke test, frontend build, Docker build).
- **Docs**: architecture, API, evaluation, security policy and screenshots.
- Tests: from 39 to 142.

### Changed
- `CODEATLAS_LLM=auto` now falls back to the extractive answerer instead of evidence only.
- Schema version 2 (migrations run automatically on start).
- Local mode only answers requests addressed to this machine and refuses cross-site writes.

### Fixed
- A purge job no longer waits on itself when it checks for running jobs.
- Importing a relative ref such as `HEAD~2` no longer makes the repository track that ref.
- Webhook bodies over the limit are refused while streaming instead of after buffering.

## [0.1.0b1] - 2026-12-17

First beta: commit-bound import, Python and TS/JS symbols, a Python call graph with edge status,
FTS5 search with an exact lane, cited answers with digest verification, commit comparison, a plain web
page, REST API and CLI.
