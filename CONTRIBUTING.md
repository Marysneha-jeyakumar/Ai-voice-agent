# Contributing

Short rules that keep the voice agent safe to change. They follow the company's conventions
(conventional commits, secret scanning, tests before merge) adapted to this project.

## Branches and commits

- Work on a branch, open a pull request into `main`. Do not push to `main` directly.
- Use [conventional commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`,
  `test:`, `chore:`, `refactor:`, for example `fix: keep the call record when the agent disconnects`.
- One topic per pull request. Do not mix formatting sweeps with behaviour changes.
- Describe what changed, how you tested it, and any migration or configuration needed.

## Before you push

```bash
pre-commit run --all-files     # lint, key detection and secret scan
```

and the tests for the part you changed (see [docs/ci.md](docs/ci.md) for the commands).

## Secrets

- Never commit real keys, tokens, passwords, customer data or `.env` files. Only `.env.example`
  files with placeholders are committed.
- If a check reports a secret, **do not** just delete the line: the value is still in git history.
  Rotate the credential first, then remove it. Report the location, never paste the value.

## Tests

- New behaviour needs a test; every fixed bug needs a test that fails without the fix.
- Tests must not call paid APIs, send real email or place real calls. Use the existing fakes and
  mocks. Live tests are opt-in (`RUN_LIVE_TESTS=1`) and never run in CI.
- Database tests use an isolated database whose name ends in `test`. Never point them at real data.

## Database changes

Every schema change is an Alembic migration in `backend/migrations/versions/`. Test it on an
isolated database first. Never edit an applied migration; add a new one.

## Dependencies

Keep production dependencies unchanged unless the change needs them. Commit the updated `uv.lock`
or `package-lock.json` with the change. Security audit findings are reviewed in `docs/ci.md`.
