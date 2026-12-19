# Security

CodeAtlas reads source code that you may not trust, answers questions about it, and can be shared by a
small team. This page says what it protects against, what it does not, and how to report a problem.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's **Report a vulnerability**
button on this repository (private vulnerability reporting), with steps to reproduce and the version
(`codeatlas --version`). You should get a reply within a week.

Supported versions: the latest `1.x` release.

## Threat model

| Threat | What CodeAtlas does |
|---|---|
| A repository contains code meant to run on import (hooks, build scripts, tests) | Nothing from the repository is executed. Git objects are read with `git ls-tree` / `git cat-file`; there is no checkout and no hooks run. Python is parsed with `ast`, never imported. |
| A repository contains text written to steer the model ("ignore previous instructions...") | Excerpts go to the model as untrusted data in a role-separated prompt; the model has no tools; output must be JSON whose citations are checked against known evidence IDs. The extractive answerer attributes every quote to its file and lines. |
| A wrong or invented citation | Every cited span is re-read from the stored blob and its SHA-256, commit and byte range are checked before the answer is shown. Unknown evidence IDs are dropped. |
| Importing files outside what you meant to share | Imports are limited to folders in `CODEATLAS_ROOTS`. Symlinks, submodules, binaries and very large files are skipped with a recorded reason. |
| Hostile file content in the web app | All source text is rendered as text, never HTML. The Content-Security-Policy allows only same-origin scripts and styles (`script-src 'self'`), with `X-Frame-Options: DENY` and `nosniff`. |
| A web page attacking the local server (CSRF, DNS rebinding) | In local mode the API only answers requests whose `Host` is this machine, and refuses writes with a cross-site `Origin`. With sign-in on, every write needs the session's CSRF token, and cookies are `HttpOnly` and `SameSite=Strict` (`Secure` with `CODEATLAS_SECURE_COOKIES=1`). |
| Password guessing | scrypt password hashes; five failures in 15 minutes lock that username for the window; a missing user costs the same time as a wrong password. |
| Seeing a repository you were not given | Without a grant, every lookup for that repository answers 404, the same as a repository that does not exist. |
| Forged or replayed GitHub webhooks | HMAC-SHA256 signature checked in constant time, bodies over 64 KiB refused, each delivery ID accepted once, and only pushes to the tracked branch act. A webhook can only re-read the enrolled origin at the tracked ref. |
| Exposing an unauthenticated server | `codeatlas serve` refuses to listen beyond localhost until a user or `CODEATLAS_API_TOKEN` exists. The Compose file publishes the port on `127.0.0.1` only. |
| Losing or corrupting the index | Imports are staged and verified before activation; backups carry a SHA-256 manifest that `restore` checks first. |

## What it does not protect against

- **A compromised machine or a malicious administrator.** The SQLite file holds your source code, stored
  answers, password hashes, session hashes and webhook secrets (which must be readable to check
  signatures). Protect the `CODEATLAS_HOME` folder like the repositories themselves.
- **A hosted model provider.** If you set `CODEATLAS_OPENAI_API_KEY`, retrieved source excerpts are sent to
  that endpoint. Use Ollama or the extractive answerer to keep everything local.
- **Plain HTTP on a network.** Put CodeAtlas behind HTTPS (a reverse proxy) before exposing it beyond
  localhost, and set `CODEATLAS_SECURE_COOKIES=1`.
- **Physical erasure.** Deleting a repository removes its rows and unreferenced blobs, but old backups and
  SSD wear-levelling may still hold copies.

## Secrets in this repository

There are none. Test and demo values are labelled as such: the demo users' passwords
(`demo-admin-password`, `demo-reader-password`) exist only for a local trial, the tests use
`test-token-not-secret` and `correct-horse-battery`, and `.env.example` leaves every key empty.
Never put real keys in `.env.example` or commit a `.env` file (it is in `.gitignore`).
