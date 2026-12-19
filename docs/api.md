# REST API

Interactive OpenAPI docs are served at `/docs` while `codeatlas serve` runs. All responses are JSON.

**Authentication.** In local mode (no users) every request is allowed from localhost. Once a user exists,
sign in with `POST /api/auth/login` and send the returned CSRF token as `X-CSRF-Token` on every
`POST`/`DELETE`. Scripts can instead send `Authorization: Bearer <CODEATLAS_API_TOKEN>`.
Repositories you have no grant on answer 404.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/auth/login` | `{username, password}` → session cookie + `csrf_token` |
| POST | `/api/auth/logout` | End the session |
| GET | `/api/auth/me` | Who am I, auth mode |
| GET | `/api/health` | Version, schema, auth and answer mode |
| GET | `/api/admin/health` | Database, disk, jobs and index checks (admin) |
| GET | `/api/repos` | Repositories you can see, with snapshots and your role |
| POST | `/api/import` | `{path, ref, name}` → queued job (`?wait=true` runs it inline) |
| DELETE | `/api/repos/{name}` | Tombstone now, purge in the background (owner) |
| GET | `/api/repos/{name}/export` | Index metadata as JSON |
| GET / POST | `/api/repos/{name}/sync` | Sync status / queue a sync |
| POST | `/api/repos/{name}/track` | `{ref}` branch or tag to follow |
| POST | `/api/repos/{name}/webhook-secret` | Create or rotate; the secret is returned once |
| GET / POST | `/api/repos/{name}/grants` | List / add `{username, role}` |
| DELETE | `/api/repos/{name}/grants/{username}` | Remove a grant |
| POST | `/api/webhooks/github/{name}` | GitHub `push` webhook (HMAC-signed) |
| GET | `/api/snapshots/{id}` | Snapshot info and stats |
| GET | `/api/snapshots/{id}/files` | Indexed files and skip reasons |
| GET | `/api/snapshots/{id}/source?path=` | File text at that commit |
| GET | `/api/snapshots/{id}/symbols?q=` | Symbols |
| GET | `/api/snapshots/{id}/graph/{symbol_id}?depth=&candidates=` | Calls, callers and bounded expansion |
| GET | `/api/snapshots/{id}/search?q=&mode=&lang=&kind=&path=&graph=&rerank=` | Search with lane details |
| POST | `/api/snapshots/{id}/ask` | `{question}` → cited answer |
| POST | `/api/snapshots/{id}/eval` | `{dataset}` → queued evaluation job |
| GET | `/api/answers`, `/api/answers/{id}` | Stored answers |
| GET | `/api/compare?from=&to=` | Commit comparison |
| GET | `/api/eval`, `/api/eval/datasets` | Latest evaluation report, built-in datasets |
| GET | `/api/jobs`, `/api/jobs/{id}` | Background jobs |
| POST | `/api/jobs/{id}/cancel` | Cancel a job |
| GET / POST | `/api/users` | List / create users (admin) |
| POST | `/api/users/{username}/disable`, `/enable` | Disable or enable a user (admin) |
| GET | `/api/audit` | Audit trail (admin) |

Example with the demo running in local mode:

```bash
curl -s 'http://127.0.0.1:8765/api/snapshots/5/search?q=refund%20a%20paid%20invoice' | python -m json.tool | head -30
curl -s -X POST http://127.0.0.1:8765/api/snapshots/5/ask \
     -H 'content-type: application/json' -d '{"question": "How is a paid invoice refunded?"}'
```
