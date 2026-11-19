# Running TaskForce AI in Docker

The whole application runs in containers with Docker Compose. LiveKit Cloud, Claude, Groq, Azure and Google
stay external services: nothing about them changes. This is for running the application on a computer
(your machine or a server you manage). It is not a public deployment: there is no HTTPS, no reverse proxy and no
domain here yet.

## 1. Architecture

```
 your browser ──▶ 127.0.0.1:3000 ──▶ frontend (Next.js) ───────┐
                                                               │  http://backend:8000
 Swagger, tools ─▶ 127.0.0.1:8000 ─▶ backend (FastAPI) ◀───────┤  (Docker network only)
                                       │  │  ▲                 │
                  rag_data volume ◀────┘  │  └──────── voice-agent (LiveKit Agents worker)
                  (ChromaDB index)        │                       │ wss:// OUT to LiveKit Cloud,
                                          ▼                       │ https:// OUT to Claude, Groq, Azure
                       migrate ──▶ postgres:5432 ── taskforce_pgdata volume
                       (once)      (127.0.0.1:5432 on the host, for your tools)
```

| Service | Image | What it is | Port on your computer |
|---|---|---|---|
| `postgres` | `postgres:16.16-alpine` | The only database | 5432 (this computer only) |
| `migrate` | the backend image | Runs `alembic upgrade head` once, then exits | none |
| `backend` | built from `backend/Dockerfile` | FastAPI, the embedded ChromaDB index and the embedding model | 8000 (this computer only) |
| `voice-agent` | built from `agent/Dockerfile` | The LiveKit Agents worker | none: it connects **out** to LiveKit Cloud |
| `frontend` | built from `frontend/Dockerfile` | The website | 3000 (this computer only) |

Inside the Docker network every service is reached by its **service name** (`http://backend:8000`,
`postgres:5432`). "localhost" inside a container is the container itself, so Compose sets the Docker names
for you and they win over any `localhost` value in your env files.

Start order is by **health**, not just start: `postgres` healthy, then `migrate` completed successfully, then `backend`
healthy (its health check allows 3 minutes because the first start builds the knowledge index), then `voice-agent` and
`frontend`. `migrate` is the only thing that runs Alembic, so migrations can never run twice at once.

### Folder structure

```
docker-compose.yml          the five services
.env.example  ->  .env      database login, host ports, file locations (git-ignored copy)
.dockerignore               what the backend build must not see (it builds from the repository root)
backend/Dockerfile          FastAPI image (multi-stage, CPU torch, embedding model baked in)
agent/Dockerfile            voice agent image (LiveKit's template, adjusted)   agent/.dockerignore
frontend/Dockerfile         website image (multi-stage, Next.js standalone)    frontend/.dockerignore
docker/postgres/init/       runs once when the database volume is created (creates taskforce_test)
```

## 2. What you need

- Docker Desktop (Windows or macOS) or Docker Engine with the Compose plugin, version 2.24 or newer.
- About 6 GB of free disk space for the images, and 4 GB of memory for Docker.
- Internet access for the first build (Python and Node packages, the PyTorch CPU build and the embedding model are downloaded
  once, at build time) and at run time for the AI providers and LiveKit Cloud.
- No GPU. The backend uses the CPU build of PyTorch.

## 3. Environment setup

Two layers, and nothing secret is ever copied into an image:

1. **`.env`** next to `docker-compose.yml` (git-ignored; start from `.env.example`). It holds the database login, the host ports and
   file locations. Choose a password without `@ / : ? #` or spaces (it is placed in a URL).
2. **Each service's own env file**, the same ones you use when you run the servers on your machine: `backend/.env`,
   `agent/.env.local` and `frontend/.env.local`. They hold the real keys (see each `.env.example`). Compose hands them to the
   container when it starts.

What Compose overrides for the containers (you do not need to change your env files):

| Where | Name | Value in Docker |
|---|---|---|
| backend, migrate | `DATABASE_URL`, `DATABASE_MIGRATION_URL` | built from `POSTGRES_*` in `.env`, host `postgres` |
| backend | `AUTO_INGEST_ON_STARTUP` | `true` (builds the index on first start; later starts only embed what changed) |
| voice-agent | `BACKEND_API_URL`, `KNOWLEDGE_API_URL` | `http://backend:8000` |
| frontend | `BACKEND_API_URL` | `http://backend:8000` |
| frontend | `AUTH_TRUST_HOST` | `true` |

Things that must agree between your files, as when the servers run on your machine: the **same `AGENT_API_KEY`** in
`backend/.env`, `agent/.env.local` and `frontend/.env.local`, and the **same LiveKit project** (`LIVEKIT_URL`, key and secret) for
the agent and the website.

Optional, in `.env` (all in `.env.example`): host ports and bind addresses, `IMAGE_TAG`, memory limits,
`AGENT_STOP_GRACE_PERIOD`, `BACKEND_SECRETS_DIR` (Google Calendar files, default `./backend/secrets`, mounted into the backend),
and `BACKEND_ENV_FILE` / `AGENT_ENV_FILE` / `FRONTEND_ENV_FILE` to use other env files (for example a test copy).

**Google sign-in** only works for the address you registered with Google. If you open the site by anything other than
`http://localhost:3000`, add that address's callback (`/api/auth/callback/google`) in the Google console and set `AUTH_URL`
in `frontend/.env.local`.

## 4. Build and run

All commands run from the repository root. The application is in the `app` profile, so the plain command that started
only the database before still does exactly that:

```bash
docker compose up -d                          # only PostgreSQL (for working with the servers on your own machine)
docker compose --profile app up -d --build    # the whole application
docker compose --profile app ps               # state and health
docker compose --profile app down             # stop and remove ALL the project's containers, PostgreSQL included; volumes (your data) are kept
docker compose --profile app stop frontend backend voice-agent   # stop only the application and leave PostgreSQL running
```

`down` removes every container of the project, **including the database container**. The data stays in its volume, but anything that
uses that database (for example the servers you run on your own machine) loses it until you start it again with `docker compose up -d`.
To stop the application only, use the `stop` line above.

To make a plain `docker compose up -d` start everything, put `COMPOSE_PROFILES=app` in `.env`.

The first start takes a few minutes: the build downloads packages, then the backend builds the knowledge index (about a minute)
before it reports healthy. Open the website at <http://localhost:3000> and the API documentation at <http://localhost:8000/docs>.

Ports 3000 and 8000 are also used when you run the servers on your machine with `scripts/start-all.ps1`. Stop one or the other, or
change `FRONTEND_HOST_PORT` / `BACKEND_HOST_PORT` in `.env`.

**Only one voice-agent worker should be running for a LiveKit project.** If the agent runs both in Docker and on your machine, calls
are handed to either of them. Stop the other one.

## 5. Daily use

```bash
docker compose --profile app logs -f                 # all services, live
docker compose --profile app logs -f backend         # one service
docker compose --profile app restart backend         # restart one service (its dependencies are not touched)
docker compose --profile app stop voice-agent        # stop one; the worker finishes current calls first (up to 60 s)
docker compose --profile app up -d --build backend   # rebuild one image after a code change, then restart it
docker compose --profile app exec backend sh         # a shell in a running container
```

**After a code change**: `docker compose --profile app up -d --build` rebuilds only the images whose files changed. Dependency
layers are cached, so a code-only change takes seconds. Changing `uv.lock` or `package-lock.json` reinstalls the packages.

The voice agent drains on stop: it stops accepting calls and lets current ones finish. `AGENT_STOP_GRACE_PERIOD` (default 60s)
is how long Docker waits before it kills it. A container whose process exits or crashes is restarted automatically (`restart: unless-stopped`); one you stop yourself with
`docker stop` or `docker kill` is treated as intentional and stays stopped.

## 6. Database migrations

Migrations run automatically, once, in the `migrate` service every time you bring the application up (`alembic upgrade head`; a no-op
when the database is already current). The backend waits for it to finish successfully. To look at or run them by hand:

```bash
docker compose --profile app logs migrate                                   # what the last run did
docker compose --profile app run --rm migrate                               # run it again
docker compose --profile app run --rm migrate alembic current              # the current revision
docker compose --profile app run --rm migrate alembic downgrade -1         # one step back (be sure)
```

Never scale the `backend` service to several replicas against the embedded ChromaDB index (one process owns it). The backend runs a single
worker for the same reason.

## 7. Persistent storage

| Volume | Holds | Survives `down`? |
|---|---|---|
| `taskforce_pgdata` | the PostgreSQL data | yes |
| `rag_data` | the ChromaDB index (`/app/backend/data/chroma`) | yes |

The names are prefixed with the Compose project name (the folder name, `taskforce-ai-voice-agent`, unless you use `-p`).
`docker compose down` keeps them; **`docker compose down -v` deletes them**, and with them the database. The knowledge documents
(`knowledge/`) are copied into the image. After editing them, rebuild the backend and the next start re-indexes only the changed chunks, or run:

```bash
docker compose --profile app exec backend python /app/scripts/ingest_knowledge.py            # update the index
docker compose --profile app exec backend python /app/scripts/ingest_knowledge.py --force    # rebuild it from scratch
```

The embedding model is stored in the image, so a container never has to download it. The Google Calendar files are not in an image
or a volume: they are bind-mounted read/write from `BACKEND_SECRETS_DIR` so a refreshed token is kept.

Back up the database with `docker compose exec postgres pg_dump -U <user> <db> > backup.sql`.

### If you already use the development database from this compose file

The container is still called `taskforce-postgres`, it still listens on 127.0.0.1:5432, and its data is still in the same volume
(`taskforce-ai-voice-agent_taskforce_pgdata`). **The first `docker compose up -d` after pulling this change recreates the container**,
because its configuration changed (the image tag is now pinned to `postgres:16.16-alpine`, and log rotation and a health-check start period
were added). You can see this first, without changing anything, with `docker compose up -d --dry-run`: it lists `Container taskforce-postgres Recreate`.

What to expect:

- Docker stops the old container with a normal PostgreSQL shutdown, creates a new one with the same name and starts it. This takes a few
  seconds, during which anything connected to the database (for example your local servers) is disconnected and must reconnect.
- The **same volume is reused**, so the data and the password are unchanged. The database is not initialised again: the init script and
  `POSTGRES_PASSWORD` only apply when a volume is empty. Nothing deletes a volume except an explicit `docker compose down -v`.
- `postgres:16.16-alpine` is a different image build from the older `postgres:16-alpine` but the same PostgreSQL version (16.16), so the data
  directory is compatible.

Before the first run, take a backup and do it while nothing is writing to the database:

```bash
docker compose exec postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backup-before-docker.sql
```

## 8. Security notes

- No key is baked into an image: they arrive as environment variables when a container starts, and the `.dockerignore` files keep
  every `.env*`, credentials file and `backend/secrets` out of every build. `backend/tests/test_docker_config.py` checks this.
- The three application containers run as non-root users. (The PostgreSQL image starts as root only to prepare its data folder, then runs the
  server as the `postgres` user.)
- PostgreSQL, the backend and the website are published on `127.0.0.1` only. Set `*_BIND=0.0.0.0` in `.env` to expose one, knowing that the
  database port should never be public. The voice agent publishes no port.
- Images are built in stages, so build tools and development dependencies (ruff, pytest, pip-audit) are not in them.
- CI does not build the images yet (recommendation for a later phase).

## 9. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `required variable POSTGRES_PASSWORD is missing` | Create `.env` from `.env.example` |
| `port is already allocated` or `address already in use` | Something else uses 3000, 8000 or 5432 (often the local servers or the development database). Stop it or change `*_HOST_PORT` in `.env` |
| `docker: failed to connect to the docker API` | Docker Desktop is not running |
| Backend stays `starting` for a few minutes the first time | It is building the index. `docker compose --profile app logs -f backend` |
| `password authentication failed` after changing the password in `.env` | The database volume keeps the password it was created with. Change it inside PostgreSQL, or delete the volume (this deletes the data) |
| Backend cannot reach the database | `DATABASE_URL` is built from `.env`. A password with `@ / : ? #` breaks the URL |
| The agent never starts | It waits for a healthy backend. `docker compose --profile app ps`, then the backend logs |
| The agent says it cannot reach LiveKit | Check `LIVEKIT_URL`, key and secret in `agent/.env.local`, and that the computer can reach `wss://` addresses |
| The website works but calls do nothing | The agent and the website must use the same LiveKit project, and only one agent worker may be running |
| Sign-in fails with `redirect_uri_mismatch` or `UntrustedHost` | The Google console and `AUTH_URL` must match the address in the browser; see section 3 |
| `localhost` does not work between containers | Use the service names (`http://backend:8000`). Compose sets them; do not override them in env files |
| On Windows with Git Bash, `docker exec ... /app/...` fails with a strange `C:/Program Files/Git/...` path | Git Bash rewrites paths. Prefix the command with `MSYS_NO_PATHCONV=1` or use PowerShell |
| The build is slow or runs out of disk | `docker system df`, then `docker builder prune` (safe: only cache) |
| Everything looks stuck | `docker compose --profile app down`, then `docker compose --profile app up -d` (the data is kept) |

## 10. How this was verified

On a separate Compose project (`-p`) with its own database and volumes, so the development database was never touched, all
five services were built and started; migrations 0001 to 0011 ran once and were a no-op on the next start; the health checks
passed; the website, `/docs` and the knowledge search answered; the website server and the agent reached the backend over the
Docker network (the agent's own lead-saving code created a row in the container database); the agent registered with LiveKit Cloud;
the database content and the ChromaDB index were identical after `docker compose down` and `up`; a stopped agent drained and exited
cleanly; and a backend that exited was restarted by Docker. Not verified in containers: Google sign-in, Google Calendar and email
(they need your credentials), and a real spoken call.
