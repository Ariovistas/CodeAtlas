# Architecture

CodeAtlas is one Python process (FastAPI + a background worker thread) over one SQLite database in WAL
mode. The React web app is built ahead of time and served as static files by the same process. The CLI
talks to the same database directly.

## Life of an import

1. **Request.** `codeatlas import`, `POST /api/import`, a sync or a webhook queues a job in the `jobs`
   table. Jobs are durable: they survive a restart, can be cancelled while queued or between stages,
   and record progress, stage and errors.
2. **Read the commit.** `source/snapshot.py` resolves the ref to a commit ID and lists the tree with
   `git ls-tree -z` (NUL-safe), then reads blobs with bounded `git cat-file`. Nothing is checked out, no
   hooks run, and repository code is never executed. Paths must sit under `CODEATLAS_ROOTS`.
3. **Filter.** Symlinks, submodules, binaries, non-UTF-8 files and files over 1 MiB are skipped, and the
   reason is recorded per file.
4. **Store bytes.** Each blob is stored once by SHA-256 (`blobs`). `source/coordinates.py` keeps a byte/line
   ledger so every span can be converted exactly between byte offsets and line numbers (BOM, CRLF and
   multi-byte characters included).
5. **Analyse.** `analysis/python_analyzer.py` uses the standard `ast` module; `analysis/js_analyzer.py` is a
   light scanner for TypeScript and JavaScript. Both emit symbols, import sites and call sites. Results
   are cached per blob in `analysis_cache`, so unchanged files are not analysed again.
6. **Resolve.** `analysis/resolve.py` turns sites into typed edges. Each edge gets a status:
   `resolved` (provably this target), `candidate` (plausible, for example a method on `self` that a
   subclass could override), `external` (outside the repository) or `unresolved`, plus a reason string.
7. **Chunk and embed.** `index/chunks.py` makes symbol-aligned chunks; `retrieval/embeddings.py` embeds
   them with the snapshot's embedding profile (`hash-v1`: signed feature hashing of identifier parts and
   words into 256 dimensions, L2-normalised; deterministic and offline).
8. **Verify, then activate.** Everything is written to a staging snapshot in one transaction. Checks
   cover span bounds, excerpt digests and the absence of cross-snapshot edges. Only then does the
   repository's `active_snapshot_id` move, in one statement. A failure leaves the previous snapshot live.

## Retrieval

`retrieval/search.py` runs up to four lanes for a query:

| Lane | How | Good at |
|---|---|---|
| exact | Symbol name and qualified-name match, identifier-aware | `outstanding_balance`, `Invoice.total` |
| lexical | SQLite FTS5 over chunk text with camelCase/snake_case splitting | words that appear in code and docstrings |
| dense | Cosine similarity against the snapshot's vectors | loose paraphrases (lexical-ish with `hash-v1`) |
| graph | Bounded BFS from the top seeds along resolved (and optionally candidate) edges | callers and callees of a hit |

Lanes are merged with reciprocal-rank fusion (k = 60). The graph lane adds a damped boost from at most
5 seeds, and BFS is capped at depth 2, 100 nodes, 20 neighbours per node and 10 seeds. An optional
`features-v1` reranker rescores the top 40 within a time budget. Each hit records which lanes found it,
at which rank, and a human-readable reason.

## Answers

`qa/answer.py` retrieves evidence (E1..En), each tied to a snapshot, path, byte span and SHA-256. The
answerer then produces claims that must cite evidence IDs:

- **Ollama** or any **OpenAI-compatible** endpoint: the model gets a role-separated prompt where source
  excerpts are marked as untrusted data, must answer in JSON, has no tools, and gets one repair retry if
  the JSON or the IDs are invalid.
- **Extractive** (`qa/extractive.py`): no model. Claims are built from signatures, docstrings and comments
  of the cited code, always attributed to their file and lines.
- **none**: verified evidence only.

`qa/citations.py` re-reads every cited span from the stored blob and checks its digest before the answer
is published. Unknown IDs are dropped, and an answer whose claims all fail is downgraded. When retrieval
finds nothing relevant, the status is `insufficient_evidence`. Answers are stored with their evidence
and, when the origin is a GitHub remote, a permalink to the exact commit and lines.

## Sync

`sync/webhook.py` verifies `X-Hub-Signature-256` with `hmac.compare_digest`, rejects bodies over 64 KiB,
records each `X-GitHub-Delivery` so a replay is ignored, and only reacts to `push` events for the tracked
branch. `sync/service.py` plans a sync: re-read the enrolled local origin at the tracked ref and queue an
import if the commit moved. Several pushes while a sync is queued coalesce into one job.

## Access control

`auth.py` hashes passwords with scrypt, keeps opaque server-side sessions (only a hash of the session
token is stored), and pairs each session with a CSRF token that every state-changing request must send
as `X-CSRF-Token`. Five failed sign-ins in 15 minutes lock that username for the window. Roles are
`admin` (global), and `owner` or `reader` per repository. A caller without a grant gets 404 for that
repository's resources, the same as for a repository that does not exist. Admin actions and sign-ins go
to `audit_log`.

## Lifecycle

`ops/lifecycle.py`: deleting a repository first tombstones it (it disappears from every listing at once),
then a purge job removes its rows and unreferenced blobs. `backup` uses SQLite's online backup API and
writes a manifest with the SHA-256 of the copy; `restore` checks the manifest before switching files.
`reindex` rebuilds a snapshot's FTS and vector rows; `gc` removes orphan blobs, failed stagings and
expired sessions; `health` reports database integrity, disk, jobs and index status.

## Data model

| Table | Holds |
|---|---|
| `repos` | name, origin path, active snapshot, tracked ref, provider owner/name, webhook secret, tombstone |
| `snapshots` | one row per indexed commit: state, stats, embedding profile |
| `blobs`, `files` | content by SHA-256; per-snapshot path → blob with language and skip reason |
| `symbols`, `edges` | definitions with spans; typed edges with status and reason |
| `chunks` (+ FTS5) | retrieval units with spans and digests |
| `embedding_profiles`, `embeddings` | vector profile and one float32 vector per chunk |
| `analysis_cache` | per-blob analyser output |
| `answers` | stored questions, claims and evidence |
| `users`, `grants`, `sessions`, `login_failures`, `audit_log` | access control |
| `jobs`, `webhook_deliveries` | background work and replay protection |
| `schema_version` | migrations (current: 2) |

## The web app

`frontend/` is React 19 + TypeScript + Vite with no UI or chart library: charts are hand-drawn SVG so
the bundle stays small (about 84 kB gzipped) and the Content-Security-Policy stays strict
(`script-src 'self'`, no inline scripts). All source text is rendered as text, never as HTML. Pages:
Overview, Explore, Search, Call graph, Ask, Compare, Evaluation and Admin.
