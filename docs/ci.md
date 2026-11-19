# Checks and continuous integration

Every pull request and every push to `main` or a `feature/**` branch runs the workflow in
[`.github/workflows/ci.yml`](../.github/workflows/ci.yml). It never deploys anything and needs no
production credentials: the jobs use test-only values and mocks.

## What runs

| Job | What it does | Blocking? |
|---|---|---|
| Agent | `ruff check`, then `pytest` (live tests are skipped) | Yes |
| Backend | `ruff check`, then `pytest` against a throw-away PostgreSQL 16 container | Yes |
| Frontend | `eslint`, `tsc --noEmit`, `npm test`, `next build` | Yes |
| Secret scan | `gitleaks git` over the full history, output redacted | Yes |
| Dependency audit | `pip-audit` (agent, backend) and `npm audit` | **No** (report only for now) |

Safety rules built into the workflow: read-only token permissions, actions pinned to commit SHAs,
no `pull_request_target`, no repository secrets used, newer pushes cancel older pull-request runs.
`backend/tests/test_repo_hygiene.py` checks these rules so they cannot be loosened by accident.

## Run the checks locally

Run each command from the folder shown.

| Run from | Command |
|---|---|
| `agent/` | `uv run --group dev ruff check .` |
| `agent/` | `uv run --group dev pytest tests` |
| `backend/` | `uv run --group dev ruff check .` |
| `backend/` | `uv run --group dev pytest` |
| `frontend/` | `npm run lint` |
| `frontend/` | `npx next typegen` (once per fresh checkout), then `npm run typecheck` |
| `frontend/` | `npm test` |
| `frontend/` | `npm run build` |
| repository root | `gitleaks git --redact --config .gitleaks.toml --no-banner` |
| `agent/` or `backend/` | `uv export --frozen --no-hashes --no-emit-project > req.txt`, then `uvx pip-audit -r req.txt --disable-pip --no-deps` (delete `req.txt` afterwards) |
| `frontend/` | `npm audit` |

PostgreSQL tests are skipped unless `TEST_DATABASE_URL` names a reachable database ending in
`test` (for example one created in the local docker-compose server). Do not use a real database.
Most tests take about three minutes in total because some load the real embedding model.

## Pre-commit hooks

```bash
uv tool install pre-commit        # once
pre-commit install                # once per clone
pre-commit run --all-files        # on demand
```

The hooks check merge-conflict markers, YAML and JSON, private keys, large files, ruff for both
Python projects, and a secret scan of staged changes. The secret scan uses the open-source
[gitleaks](https://github.com/gitleaks/gitleaks/releases) program, which must be on your `PATH`
(Windows: download the zip, check it against the release checksums file, put `gitleaks.exe` on `PATH`).

## When a check fails

1. Open the failed job in the pull request and read the first red step.
2. Reproduce it locally with the matching command above.
3. **Ruff:** fix the code. Do not add broad ignores; ask in the pull request if a rule seems wrong.
4. **Tests / build:** fix the cause. Do not skip, delete or loosen a test to get a green result.
5. **Secret scan:** the secret is already exposed. Rotate it first, then remove it. Report the file
   and line only, never the value. For a confirmed false positive, add a narrow entry to `.gitleaks.toml`
   with a comment explaining why.
6. **Dependency audit:** it does not block. Read the report, open a follow-up for each real finding.

## Making the audit blocking later

In `ci.yml`, remove `continue-on-error: true` from the `audit` job and from its three steps once the
existing findings are triaged. Add it to the required checks below.

## GitHub settings that need an administrator

These cannot be set from the repository files:

1. Settings, Branches, add a rule for `main`: require a pull request, require status checks to pass
   and select **Agent**, **Backend**, **Frontend** and **Secret scan**, require branches to be up to
   date, and block force pushes.
2. Settings, Actions, General: set "Workflow permissions" to read-only and require approval for
   workflows from outside contributors.
3. Settings, Code security: turn on Dependabot alerts and secret scanning with push protection
   (free for public repositories; check the plan for private ones).

## Known dependency findings

Reviewed on the date Phase 1 was finished. Re-check with the audit commands above.

| Package | Status |
|---|---|
| `aiohttp` (agent) | Fixed: raised to 3.14.5. This needed `yarl` 1.25.1, so the pin in `agent/pyproject.toml` now excludes only the broken release (`yarl!=1.24.1`) instead of capping the version. |
| frontend dev tooling (`minimatch`, `@typescript-eslint/*`) | Fixed with a compatible `npm audit fix` (lockfile only, no `--force`). |
| `chromadb` 1.5.9 (backend) | **Open, no fixed release exists.** See below. |

### ChromaDB

Four advisories (`PYSEC-2026-311`, `-3813`, `-3814`, `-3815`) affect ChromaDB's *server* mode and its
authorization provider: code injection and missing authorization checks. This project only uses the
embedded client (`chromadb.PersistentClient` in `backend/app/rag/service.py`), which runs inside the
backend process and opens no network port, so the vulnerable server code is not running.
Rules that keep it that way:

- Never start a ChromaDB server (`chroma run`) or switch the code to `HttpClient`, and never expose the
  index folder (`backend/data/`) to other users or services.
- Do not rely on ChromaDB's own authorization settings.
- Re-check `uvx pip-audit` whenever ChromaDB publishes a new version, and upgrade when a fix ships.
