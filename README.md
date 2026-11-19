# TaskForce AI – Multilingual Voice Agent

A multilingual AI receptionist for TaskForce AI. Callers speak English, Tamil or Sinhala.
The agent answers questions about the company from an approved knowledge base
(retrieval-augmented generation, "RAG"), and never invents company facts.

```
Caller ── voice ──> LiveKit agent (Groq Whisper STT, Claude Sonnet 4.6, Azure TTS, Silero VAD)
                      │                                        │
   tool search_company_information              tool capture_customer_lead
   (company questions)                          (only after permission + confirmation)
                      ▼                                        ▼
        FastAPI backend                             FastAPI backend
        POST /api/knowledge/search                  POST /api/leads/capture  (X-Agent-API-Key)
                      │ local e5 embeddings                    │
                      ▼                                        ▼
        ChromaDB index <── knowledge/*.md, *.txt     PostgreSQL: customers 1 ── * leads
```

The agent never connects to either database; everything goes through the FastAPI backend.

## Project structure

| Folder | What it is |
|---|---|
| `agent/` | LiveKit voice agent (`src/agent.py`) and its tests |
| `backend/` | FastAPI app: RAG in `app/rag/`, customers and leads in `app/leads/` and `app/db/`, API in `app/routers/`, migrations in `migrations/`, tests in `tests/` |
| `docker-compose.yml`, `docker/` | Local PostgreSQL for development (plus a separate `taskforce_test` database for tests) |
| `knowledge/` | Company documents the agent may use (`.md` and `.txt`) |
| `knowledge/mock/` | Made-up sample data used for testing. Delete when real answers exist |
| `knowledge/_raw_website/` | Raw scraped web pages. Never indexed |
| `knowledge/INFORMATION_NEEDED.md` | Checklist of company facts still to be provided |
| `scripts/` | `ingest_knowledge.py` (build the index), `query_knowledge.py` (try questions), `test_lead_capture.ps1` (try the lead API from PowerShell), `scrape_company_site.py` |
| `frontend/` | Next.js demo app (still the default template; not connected to the agent) |
| `docs/testing.md` | Test guide: commands, example questions, expected behaviour |
| `docs/architecture.md` | How the agent, backend and website fit together, where each rule lives, how to extend it |
| `docs/docker.md` | Run the whole application in Docker Compose: build, start, logs, migrations, persistence, troubleshooting |

## Requirements

- [uv](https://docs.astral.sh/uv/) (installs Python and every dependency)
- Python 3.12 or newer for the backend, 3.10 to 3.14 for the agent (uv handles both)
- [LiveKit CLI](https://docs.livekit.io/intro/basics/cli/) `lk` 2.18.8 or newer, for `lk agent dev`
- Node.js, only for `frontend/`
- Docker Desktop, to run PostgreSQL locally
- About 2 GB of disk: PyTorch for the embedding model, plus a 470 MB model download on the first ingest
- Accounts: LiveKit Cloud, Anthropic (Claude), Groq, Azure Speech. The embeddings run locally and need no account.

Dependencies are in each project's `pyproject.toml` and installed by `uv`:

| Project | Main packages |
|---|---|
| `backend/` | `fastapi[standard]`, `pydantic-settings`, `python-dotenv`, `chromadb`, `sentence-transformers`, `sqlalchemy`, `alembic`, `psycopg[binary]`, `phonenumbers`, `email-validator` |
| `agent/` | `livekit-agents[anthropic,azure,groq]`, `python-dotenv`, `aiohttp`, `httpx` |

## Environment variables

**Agent: `agent/.env.local`** (copy `agent/.env.example`; keep it out of git)

| Variable | Purpose |
|---|---|
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | LiveKit Cloud project |
| `ANTHROPIC_API_KEY` | Claude |
| `GROQ_API_KEY` | Groq Whisper speech-to-text |
| `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION` | Azure text-to-speech |
| `KNOWLEDGE_API_URL` | Address of the FastAPI backend, for example `http://localhost:8000`. There is no default: without it the agent says it cannot look things up |
| `BACKEND_API_URL` | Address of the FastAPI backend for saving customer enquiries, for example `http://127.0.0.1:8000`. A hosted agent needs a public HTTPS address, never localhost |
| `AGENT_API_KEY` | The shared secret sent as `X-Agent-API-Key`. Must equal `AGENT_API_KEY` in `backend/.env`. Never put it in the frontend |
| `LEAD_FALLBACK_CONTACT` | Optional. An alternative the company has approved for customers to use if saving fails (a phone number, say). Without it the agent only offers to try again |

**Backend: `backend/.env`** (optional; `backend/.env.example` lists every setting; no API keys are needed)

| Variable | Default | Purpose |
|---|---|---|
| `KNOWLEDGE_DIR` | `../knowledge` | Where documents are read from |
| `CHROMA_DIR` | `./data/chroma` | Where the index is stored (git-ignored) |
| `EMBEDDING_MODEL` | `intfloat/multilingual-e5-small` | Local embedding model |
| `CHUNK_SIZE`, `CHUNK_OVERLAP` | `900`, `120` | Chunking, in characters |
| `RAG_TOP_K` | `6` | Passages returned per search |
| `INCLUDE_MOCK_KNOWLEDGE` | `true` | `false` leaves out `knowledge/mock/` |
| `AUTO_INGEST_ON_STARTUP` | `false` | `true` ingests changed documents when the API starts |

Tests only: `RUN_LIVE_TESTS=1` turns on the live Claude tests (see `docs/testing.md`).

## Run it

Run these from the project root unless a folder is shown. Do them in this order; steps 1 to 3 are
only needed the first time, or after the thing they set up changes.

**1. Start PostgreSQL** (Docker Desktop must be running; see "Database (PostgreSQL)" below for the
one-time `.env` setup)

```bash
docker compose up -d
```

**2. Create or update the database tables**

```bash
cd backend
uv run alembic upgrade head
```

**3. Build the knowledge index** (needed once, and after any change in `knowledge/`)

```bash
uv run --project backend python scripts/ingest_knowledge.py
```

The first run downloads the embedding model. It prints how many documents and chunks were
processed. Preview without writing anything: add `--dry-run`. Rebuild from scratch: add `--force`.

**4. Start the FastAPI backend** (leave it running)

```bash
cd backend
uv run uvicorn main:app --port 8000
```

API docs open at http://127.0.0.1:8000/docs. The backend only warns at startup if the
knowledge index is missing or out of date; it does not ingest unless `AUTO_INGEST_ON_STARTUP=true`.
The database is only contacted when a customer enquiry is saved.

**5. Start the LiveKit agent** (in another terminal). `agent/.env.local` must have
`KNOWLEDGE_API_URL` and `BACKEND_API_URL` pointing at step 4, and `AGENT_API_KEY` equal to the one in
`backend/.env`.

```bash
cd agent
uv sync
lk agent dev
```

Talk to it in the LiveKit Agents Console or the web frontend. To chat in the terminal
instead, use `lk agent console`.

**Looking at saved customer enquiries** (there is no dashboard yet, so use the database):

```bash
docker exec taskforce-postgres psql -U taskforce -d taskforce -c "select l.created_at, c.full_name, c.email, c.phone, c.preferred_language, l.status, l.interested_service from leads l join customers c on c.id = l.customer_id order by l.created_at desc limit 20"
```

Contact details are personal data. Only look at them if you are authorised to, and see the limitations
below about consent withdrawal and retention.

## Test the RAG endpoint

Request: `question` is required (1 to 500 characters), `top_k` is optional (1 to 10).

```bash
curl -X POST http://localhost:8000/api/knowledge/search \
  -H "Content-Type: application/json" \
  -d '{"question": "What services does TaskForce AI provide?", "top_k": 4}'
```

PowerShell:

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/knowledge/search `
  -ContentType "application/json" `
  -Body '{"question": "What services does TaskForce AI provide?", "top_k": 4}'
```

Response:

```json
{
  "results": [
    {
      "content": "1. AI Voice Agents - voice systems that answer and make phone calls ...",
      "source": "services.md",
      "relevance_score": 0.9,
      "title": "TaskForce AI - Services",
      "section": "Service lines advertised on the website",
      "chunk_index": 2,
      "chunk_count": 7,
      "unverified": false,
      "is_mock": false,
      "source_urls": ["https://www.taskforceai.tech/service/ai-voice-agents/"]
    }
  ],
  "message": null
}
```

Tamil and Sinhala questions work the same way. If nothing is found, `results` is empty and
`message` says why. Errors: `422` for a bad request, `503` if the knowledge base cannot be searched.

No server needed to try questions: `uv run --project backend python scripts/query_knowledge.py "Can I request a demo?"`

## Add or update company knowledge

1. Add or edit a `.md` or `.txt` file in `knowledge/`. Use `# Title`, `## Section` headings,
   short bullet points, and `Q:` / `A:` pairs for FAQs. Write in English.
2. Only include facts the company has confirmed. Put `[CONFIRM]` on anything unverified:
   the agent will say "according to the company website". Do not put prices or performance
   figures in unless they are approved.
3. Sections named `Sources`, `Part B`, `Gaps between` and `Not stated on the website`, and
   lines starting `Status:` are never indexed, so they are safe for notes.
4. Folders starting with `_` and the files `README.md` and `INFORMATION_NEEDED.md` are ignored.
5. Preview, then ingest:

   ```bash
   uv run --project backend python scripts/ingest_knowledge.py --dry-run
   uv run --project backend python scripts/ingest_knowledge.py
   ```

   Only new or changed text is embedded again, and deleted files are removed. A running
   backend picks up the change automatically; no restart is needed.
6. Check the answer with `scripts/query_knowledge.py` or the curl example above.

The real company details still missing are listed in `knowledge/INFORMATION_NEEDED.md`.
Until they are added, `knowledge/mock/` holds clearly labelled sample data. Remove that
folder, or set `INCLUDE_MOCK_KNOWLEDGE=false`, before a real demo.

## Database (PostgreSQL)

Customers and leads are stored in PostgreSQL, using SQLAlchemy 2 and Alembic. The tables are
`customers` and `leads` (one customer, many leads). The API only connects to the database when
something first uses it, so the RAG search and the health endpoints work with or without it.
There are no customer or lead endpoints yet.

Settings, all environment variables (never put credentials in code or commit them):

| Variable | Where | Purpose |
|---|---|---|
| `DATABASE_URL` | `backend/.env` | PostgreSQL connection URL. `postgresql://` and `postgres://` both work |
| `DATABASE_MIGRATION_URL` | `backend/.env` (optional) | A separate login allowed to change tables, used only by Alembic |
| `TEST_DATABASE_URL` | `backend/.env` (optional) | An empty test database whose name ends in `test`; the tests apply and undo migrations there |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `.env` in the project root | Used only by `docker-compose.yml` for the local database |

**Local development database (Docker)**

```bash
cp .env.example .env            # then edit it and choose your own POSTGRES_PASSWORD
docker compose up -d            # starts PostgreSQL 16 on 127.0.0.1:5432; also creates taskforce_test
```

Put the same user and password in `backend/.env`. On Windows write `127.0.0.1`, not `localhost`
(`localhost` tries IPv6 first and waits for it to time out):

```
DATABASE_URL=postgresql://taskforce:<your password>@127.0.0.1:5432/taskforce
TEST_DATABASE_URL=postgresql://taskforce:<your password>@127.0.0.1:5432/taskforce_test
```

**Migrations** (run from `backend/`; the application never creates or changes tables by itself)

```bash
uv run alembic upgrade head                                  # create or update the tables
uv run alembic current                                       # which revision is applied
uv run alembic check                                         # models and migrations agree?
uv run alembic revision --autogenerate -m "describe change"  # after editing app/db/models.py; review the file
uv run alembic downgrade -1                                  # undo the last migration
uv run alembic upgrade head --sql                            # print the SQL without running it
```

**Production:** use any standard managed PostgreSQL (Supabase's connection string works as a
plain `DATABASE_URL`; nothing Supabase-specific is used). Set `DATABASE_URL` in the host's
environment, run `uv run alembic upgrade head` once as a deliberate step, and prefer a
separate `DATABASE_MIGRATION_URL` login so the running API cannot change the tables.

## Lead capture API

The voice agent saves a customer's details and one enquiry with a single request. Only ask for
personal details when the caller wants a follow-up or a demo, or offers them, and only after they
agree. If they decline, send nothing.

`POST /api/leads/capture`, header `X-Agent-API-Key: <AGENT_API_KEY>`, JSON body:

| Field | Required | Notes |
|---|---|---|
| `full_name` | yes | 2 to 200 characters, any script (Tamil, Sinhala, English) |
| `email`, `phone` | at least one | Email is lowercased. Phone may be local (`077 123 4567`) or international (`+44 20 7946 0958`) and is stored as `+94771234567` style |
| `preferred_language` | yes | `en`, `ta` or `si` |
| `contact_consent` | yes | Must be the boolean `true`, or the request is refused (422) and nothing is stored |
| `company_name` | no | |
| `enquiry_type` | no | `general_enquiry`, `demo_request`, `follow_up_request`, `pricing_enquiry`, `other`. If left out it is chosen from the two flags below |
| `interested_service` | no | `ai_voice_agents`, `ai_booking_agents`, `ai_workflow_agents`, `ai_document_processing`, `business_intelligence`, `custom_ai_software`, `not_sure` |
| `enquiry_notes` | no | up to 2000 characters |
| `demo_requested`, `follow_up_requested` | no | booleans, default `false` |
| `source` | no | default `voice_agent` |
| `idempotency_key` | no | a new UUID per enquiry. Sending the same one again returns the first result instead of a second lead |
| `contact_choice` | no | `email` or `phone`; only used after a 409 conflict |

The server sets the lead status: `demo_requested` if a demo was requested, otherwise
`follow_up_required` if a follow-up was requested, otherwise `new`.

Success (201, or 200 for a repeated idempotency key):

```json
{"success": true, "customer_id": "...", "lead_id": "...", "lead_status": "demo_requested",
 "message": "The customer's details and enquiry have been recorded.", "notices": []}
```

Errors always look like `{"success": false, "error": "<code>", "message": "..."}`:

| Status | `error` | Meaning |
|---|---|---|
| 401 | `unauthorized` | missing or wrong `X-Agent-API-Key` |
| 409 | `identity_conflict` | the email and the phone belong to two different customers. Nothing is merged or saved. Ask the caller which to use, then resend with `contact_choice` |
| 422 | `validation_error` | a field is missing or not valid, or consent was not given; `errors` lists each field. The caller's values are never echoed back |
| 503 | `database_unavailable`, `service_unavailable`, `busy` | nothing was saved; safe to retry |
| 500 | `internal_error` | nothing was saved |

How customers are matched: a returning customer is found by email or phone (any spelling or format)
and reused, and every request creates a new lead. Existing values are never overwritten or erased: a
company name or language is filled only if empty, and a different email or phone is never stored (the
response carries the notice `existing_contact_not_changed`, because changing contact details needs a
separate verification process). The customer and the lead are saved in one transaction.

Set `AGENT_API_KEY` (at least 16 random characters) in `backend/.env`; without it the endpoint refuses
every request. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. The
same value goes only in the agent's environment, never in the frontend.

Try it with the PowerShell script (the backend must be running; it reads the key from `backend\.env`):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\test_lead_capture.ps1
```

## Customer details in the voice agent

The agent has a Claude function tool, `capture_customer_lead`, that saves a customer's details and
enquiry through `POST /api/leads/capture` (the agent never connects to the database). It uses the
`httpx` library with a 10 second timeout (3 seconds to connect).

How the conversation goes, one question at a time, in the customer's language:

1. A general question gets an answer with no personal questions. Details are only collected when
   the customer asks for a demonstration or follow-up, asks the team to look into something, or
   offers their details. Nobody is pushed to share them.
2. Ask what they are interested in, then their name, then an email address or a phone number
   (either is enough). A company name is only noted if it comes up. The preferred language is the
   language of the conversation; the customer is not asked.
3. Ask permission to save their contact details and share them with the team.
4. Read the name and contact details back ("john at example dot com") and ask if they are correct.
5. Only after a clear yes to both, Claude calls the tool. A correction means reading back again.
6. If they decline, nothing is saved or sent, and the agent keeps helping.

What the tool does:

- It refuses without permission, without confirmation, without a name, or without an email or phone
  (nothing is sent), and never saves the same enquiry twice in one call.
- It sends exactly the backend's request format, with the key in the `X-Agent-API-Key` header, and a
  stable `idempotency_key` per enquiry, so retrying after a timeout cannot create a second lead.
- It tells Claude `SAVED` or `NOT SAVED` with instructions. Claude never sees the backend's raw error
  text. After SAVED the agent only says the enquiry has been recorded: it never says a demo is booked,
  an email was sent, someone was contacted, or when the team will reply, because none of that exists yet.
- A conflict (email and phone belong to two customers) makes the agent ask which one to use.
- Logs never contain the key, the backend address or any customer detail.

Setup: put `BACKEND_API_URL` and `AGENT_API_KEY` in `agent/.env.local` (see `agent/.env.example`),
start the database and the backend, then start the agent.

## Google Calendar setup

This sets up the sign-in that "Demonstration availability" (below) uses to read when you are busy.
Creating events is not built. The application uses your own Google account and its main ("primary") calendar, with two
permissions and nothing more:

- `https://www.googleapis.com/auth/calendar.freebusy`: see when you are busy, without event details
- `https://www.googleapis.com/auth/calendar.events.owned`: create and change events on calendars you own

**1. Google Cloud Console** (https://console.cloud.google.com, signed in with your own Google account)

1. Create a project (or pick one), for example "TaskForce AI Voice Agent".
2. APIs & Services, then Library: search for **Google Calendar API** and click **Enable**.
3. Open **Google Auth Platform** (older name: OAuth consent screen) and set it up: an app name, your
   email as the support and contact address, and **External** as the audience (that is the choice for a
   normal @gmail.com account).
4. Under **Audience**, add your own Google address as a **Test user**. While the app is in "Testing",
   only test users can sign in. Note that Google expires the sign-in of a Testing app after 7 days, so
   you would run the authorization again each week. Setting the publishing status to "In production"
   avoids that; Google then shows an "unverified app" warning that you can click through for your own
   account.
5. Under **Data Access**, add the two permissions listed above.
6. Under **Clients**, **Create client**, choose application type **Desktop app**, give it a name, and
   click **Create**. Then **Download JSON**.

**2. Put the downloaded file here**

Google names the download `client_secret_<numbers>.apps.googleusercontent.com.json`. Rename it to
`credentials.json` and save it as:

```
backend/secrets/google/credentials.json
```

(the folder already exists; full path on this computer:
`C:/Users/User/Documents/taskforce-ai-voice-agent/backend/secrets/google/credentials.json`).
This folder, `credentials.json`, `token.json` and `client_secret*.json` are all ignored by Git. Never
commit them, paste them into a chat, or put them in the frontend.

**3. Settings** (all optional: the defaults below are used if you set nothing; see `backend/.env.example`)

| Variable | Default | Meaning |
|---|---|---|
| `GOOGLE_CREDENTIALS_FILE` | `secrets/google/credentials.json` | the file you downloaded (relative to `backend/`) |
| `GOOGLE_TOKEN_FILE` | `secrets/google/token.json` | created by step 4; lets the app use your calendar |
| `GOOGLE_CALENDAR_ID` | `primary` | your main calendar |

**4. Authorize your calendar (once)**

```bash
uv run --project backend python scripts/authorize_google_calendar.py
```

Your browser opens. Sign in with your own Google account, click through the "unverified app" warning if
you see one (Advanced, then continue), and **tick both permission boxes**, then Continue. Google sends
the answer back to a temporary address on your own computer (`http://localhost:<port>`), the script saves
`backend/secrets/google/token.json`, and prints "Authorized". If a box was left unticked nothing is
saved: run the command again. To start over, run it with `--force`, or revoke access at
https://myaccount.google.com/permissions and run it again.

`token.json` is the key to your calendar within those two permissions: keep it private. If you ever
expose it, revoke the app at that Google page and authorize again.

**5. Check that it works** (reads only busy times, changes nothing)

```bash
uv run --project backend python scripts/check_google_calendar.py                 # today
uv run --project backend python scripts/check_google_calendar.py --date 2026-12-01
```

It confirms the sign-in works (and renews an expired token, saving the new one), that your primary
calendar is reachable, and lists your busy periods for that day. The code that does this is
`get_busy_periods()` / `get_busy_periods_for_day()` in `backend/app/google_calendar.py`.

## Demonstration availability

The voice agent can tell a customer which demonstration times are free. It **only looks**: nothing is
booked, held or reserved, no event is created, and no email or message is sent.

**Settings** (in `backend/.env`; names and defaults are in `backend/.env.example`)

| Variable | Default | Meaning |
|---|---|---|
| `BUSINESS_WORKING_DAYS` | **none: you must set it** | days demonstrations can be held, e.g. `Mon,Tue,Wed,Thu,Fri` |
| `GOOGLE_CALENDAR_TIMEZONE` | `Asia/Colombo` | the business timezone |
| `GOOGLE_CALENDAR_ID` | `primary` | the calendar that is checked |
| `BUSINESS_HOURS_START` / `BUSINESS_HOURS_END` | `09:30` / `17:30` | a whole meeting must fit inside these |
| `DEMO_DURATION_MINUTES` | `30` | default meeting length |
| `SLOT_INTERVAL_MINUTES` | `30` | slots start on this grid, counted from opening time |
| `MAX_AVAILABILITY_SLOTS` | `3` | most slots offered |
| `PERIOD_MORNING` / `PERIOD_AFTERNOON` / `PERIOD_EVENING` | `09:30-12:00` / `12:00-17:00` / `17:00-17:30` | what "morning" etc. mean |

The working days are **not assumed by the code**. Until `BUSINESS_WORKING_DAYS` is set the endpoint
answers 503 `calendar_not_configured`. The local `backend/.env` uses Mon to Fri as a prototype
assumption: **confirm the real working days with the company** and change the value.

**Start the backend and the agent**

```bash
cd backend && uv run uvicorn main:app --port 8000     # backend (needs the Google sign-in above)
cd agent && uv run python src/agent.py dev            # agent (needs BACKEND_API_URL and AGENT_API_KEY in agent/.env)
```

**The API** `POST /api/calendar/availability`, header `X-Agent-API-Key` (the same key as the lead API).
Body: `requested_date` (`YYYY-MM-DD`, required), `preferred_period` (`morning`, `afternoon` or
`evening`, optional), `duration_minutes` (15 to 240, optional).

```powershell
$key = ((Get-Content backend\.env | Where-Object { $_ -match '^AGENT_API_KEY=' }) -replace '^AGENT_API_KEY=','').Trim()
Invoke-RestMethod http://127.0.0.1:8000/api/calendar/availability -Method Post `
  -Headers @{ 'X-Agent-API-Key' = $key } -ContentType 'application/json' `
  -Body '{"requested_date":"2026-11-23","preferred_period":"morning"}'
```

```bash
curl -X POST http://127.0.0.1:8000/api/calendar/availability \
  -H "X-Agent-API-Key: $AGENT_API_KEY" -H "Content-Type: application/json" \
  -d '{"requested_date":"2026-11-23","preferred_period":"afternoon"}'
```

A normal answer is `200` with `slots` (each with timezone-aware `start`/`end` and `start_time`/`end_time`).
An empty `slots` list means the calendar WAS read and nothing is free, with a `reason`: `past_date`,
`not_working_day` or `no_availability`. A Google problem is never shown as an empty calendar: it is `503`
`calendar_not_authorized` or `calendar_unavailable`. Other errors: `401` wrong or missing key, `422`
invalid date, period or length, `500` unexpected. Event titles and descriptions are never read or returned.

**In the agent** one tool, `check_demo_availability`, calls this API (10 second limit). Today's date in
Sri Lanka is put in the agent's instructions when a call starts, so "tomorrow", "this Friday" or
"next Monday" are worked out from the real date. An unclear date is asked about first. If the check
fails the agent apologises and offers no times.

**When Google stops working (authorization expires)** While the Google app is in "Testing", Google ends the
sign-in after 7 days (or if you revoke access). The agent then says it cannot check times, and the backend
log shows "Calendar needs authorizing". Fix it with:

```bash
uv run --project backend python scripts/authorize_google_calendar.py --force
```

No restart is needed. Check it with `uv run --project backend python scripts/check_google_calendar.py`.

## Booking a demonstration (Google Calendar + Google Meet)

The voice agent can now book the demonstration the customer chose. `POST /api/calendar/book` creates an
event "TaskForce AI – Product Demonstration" in your calendar with a **real Google Meet link** (read from
the event, never invented) and adds the customer as a guest. **Google's own calendar invitation is the
customer's confirmation**: no second email is sent. The internal "new booking" email to your team goes
through Resend.

**One-time setup**

```bash
cd backend && uv run alembic upgrade head      # adds the appointments table and customers.phone_confirmed(_at)
```

The existing Google sign-in already has the needed permission (`calendar.events.owned`), so nothing needs
authorizing again. Add to `backend/.env` (names only here; never commit real values):

| Variable | Meaning |
|---|---|
| `RESEND_API_KEY` | API key from https://resend.com |
| `RESEND_FROM_EMAIL` | sender on a domain verified in Resend (the test sender `onboarding@resend.dev` only delivers to your own Resend account email) |
| `TASKFORCE_NOTIFICATION_EMAIL` | where the team's booking email goes |

If any of the three is missing the booking still works and `team_notification_status` is `not_configured`.

**Request** (header `X-Agent-API-Key`, as for the other agent APIs). `customer_id` and `lead_id` come from
`POST /api/leads/capture`; the customer must have an email address.

```powershell
$key = ((Get-Content backend\.env | Where-Object { $_ -match '^AGENT_API_KEY=' }) -replace '^AGENT_API_KEY=','').Trim()
Invoke-RestMethod http://127.0.0.1:8000/api/calendar/book -Method Post -Headers @{ 'X-Agent-API-Key' = $key } `
  -ContentType 'application/json' -Body (@{
    customer_id = '<customer_id>'; lead_id = '<lead_id>'; selected_start = '2026-11-23T14:00:00'
    duration_minutes = 30; timezone = 'Asia/Colombo'; idempotency_key = [guid]::NewGuid().ToString()
  } | ConvertTo-Json)
```

The answer has `success`, `appointment_id`, `booking_status`, `appointment_date`, `start_time`, `end_time`,
`timezone`, `google_event_id`, `meet_url`, `customer_invitation_status` and `team_notification_status`.
`201` is a new booking and `200` is the same booking returned again. Errors (same JSON shape as the other
APIs): `409 slot_unavailable`, `422 email_required` or `validation_error`, `404 customer_not_found` or
`lead_not_found`, `409 idempotency_conflict`, `503 calendar_unavailable` / `calendar_not_authorized`,
`502 meet_failed`. Failures that leave a half-finished booking also carry `appointment_id` and
`booking_status`. Raw Google text is never returned.

**How it works.** The backend re-checks the slot with the same code as the availability API, then reserves
it in the database (under a lock, so overlapping bookings cannot both succeed) as `pending`. It creates the
Google event with an id derived from the `idempotency_key` and `conferenceData.createRequest`
(`hangoutsMeet`, `conferenceDataVersion=1`), waits up to 15 s for the Meet link, then adds the customer as a
guest with `sendUpdates=all` and marks the booking `confirmed`. Finally the team email is sent once.
Retrying with the **same** `idempotency_key` is always safe: after a Google timeout the existing event is
found and reused, a confirmed booking is simply returned, and a failed team email is retried without
touching the calendar. Statuses: `pending` (not finished, retry), `confirmed`, `failed` (e.g. Meet could not
be created or the Google sign-in expired; retry after fixing). Only `confirmed` means the customer has the
invitation.

**In the voice agent**, `book_demo_appointment` is called only after the customer picked an offered time,
heard the exact date and time back and clearly said yes. It reuses the `customer_id`/`lead_id` of
`capture_customer_lead` (no duplicate customer or lead), and says "booked", "invitation sent" or "team
notified" only if the result says so. Phone numbers and emails are read back and confirmed before saving;
`phone_confirmed` records that the customer confirmed the number (it is not an OTP check).

### Team notification status and retrying it

The internal email is independent of the booking: a failed email never cancels or changes a confirmed
appointment, never touches the Google event or Meet link, and never resends the customer's calendar
invitation. The subject is "New Demo Booking – TaskForce AI"; the body (plain text and escaped HTML) has the
customer's name, email, phone and company (when known), the service, the date, the start and end time in
Asia/Colombo, the Meet link, the booking status and the appointment reference.

`team_notification_status` means: `pending` / `not_configured` (not sent yet), `sending` (one request holds
the send), `sent` (**Resend accepted the email for sending; this is not proof that it reached an inbox**,
check the Resend dashboard if in doubt) and `failed` (not accepted, or no answer).

**Customer invitation and confirmation email.** `customer_invitation_status`: `sent` = Google Calendar
accepted the request to invite the customer (not proof of inbox delivery); `on_calendar` = the customer is
the calendar organizer, so Google sends no separate email and the meeting is simply on their calendar;
`pending`/`failed` = not sent. A retry replaces a known-wrong customer attendee with the confirmed invitation
email and keeps employees and other guests; it never creates a second event or Meet link. Every booking also
shows its reference, date/time, timezone, invitation email and Meet link (with Copy meeting link and Open
Google Meet) in the on-screen booking card.

A direct confirmation email to the customer is built but **off** (`customer_email_status = disabled`). It needs
a sender on a domain verified in Resend; `onboarding@resend.dev` is refused. To enable it later, in
`backend/.env`:

```
CUSTOMER_CONFIRMATION_EMAIL_ENABLED=true
CUSTOMER_CONFIRMATION_FROM_EMAIL=TaskForce AI <bookings@your-verified-domain.com>
```

It reuses `RESEND_API_KEY`, is tracked separately (`disabled`/`pending`/`sending`/`sent`/`failed`), sends once
per appointment, and a failure never cancels the booking. Only bookings made after enabling are emailed.

To retry a failed (or never-sent) internal email:

```powershell
$key = ((Get-Content backend\.env | Where-Object { $_ -match '^AGENT_API_KEY=' }) -replace '^AGENT_API_KEY=','').Trim()
Invoke-RestMethod http://127.0.0.1:8000/api/appointments/<appointment_id>/retry-notification -Method Post -Headers @{ 'X-Agent-API-Key' = $key }
```

The answer has `result` (`sent`, `failed` or `already_sent`), the statuses, and `invitation_needs_manual_review`
(true when the customer's Google invitation did not go out: check it in Google Calendar by hand, it is never
recreated automatically). An already sent notification is not sent again. Every attempt uses the same
Resend `Idempotency-Key` (`booking-<appointment_id>`) and the same content, so repeating an uncertain send
cannot deliver two emails within Resend's 24 hours. Only one request can send at a time (`409 in_progress`;
a send abandoned by a crash can be retried after 5 minutes). An uncertain send older than 24 hours is refused with
`409 manual_reconciliation_required`: look in the team inbox and the Resend dashboard first. Other answers:
`404` unknown appointment, `409 not_confirmed`, `503 email_not_configured`, `502 notification_failed`, `401`
wrong key. The retry creates nothing: no customer, lead, appointment, event or Meet link. Resend's email id is
written to the backend log (not stored) for looking the email up.

## Call history and summaries

Every call gets a record in the `call_records` table, with a short structured summary written by Claude
(the same model the assistant uses) for the staff dashboard that comes later. **The conversation text and audio are
never stored.** The text is kept in the agent's memory during the call, used for one summary request,
then dropped.

**One-time setup:** `cd backend && uv run alembic upgrade head` (adds `call_records`; migration 0008 adds call references, connection time and end reasons).

**What happens in a call** (agent code in `agent/src/call_tracking.py`, website code in `frontend/app/api/livekit/token/route.ts`):

1. **The website records the attempt.** When `POST /api/livekit/token` accepts a call (after the rate limit),
   it creates the record (`POST /api/calls/start`, status `connecting`) with the LiveKit room name as the
   stable `session_id` and, if someone is signed in, their `user_id` from the server session (never from the
   browser). Rate-limited requests, dashboard visits and health checks create nothing. If the backend is
   down the call still goes ahead and the agent creates the record when it joins.
2. **The agent joins the same record.** Its own start (same `session_id` = the room name) moves it to
   `in_progress` and notes `connected_at`; it never creates a second record, and a late start cannot reopen a
   finished call. Anonymous calls are normal: no customer, lead or profile is created because someone called.
3. Small checkpoints (`PATCH /api/calls/{id}`) are saved when the language changes, when
   `capture_customer_lead` saves a customer and lead, when `book_demo_appointment` returns a confirmed booking, and every
   10 messages. A booking counts only if the booking tool's own result says `BOOKED`, never because of what
   was said.
4. When the session closes, the agent saves the end time, duration, status and **end reason** first
   (`completed` / `user_ended` when the customer pressed End call; `disconnected` / `participant_disconnected` when
   they left; `failed` / `agent_error` on an agent error). Then:
   * **No meaningful customer speech** (nothing, noise, empty transcriptions; the greeting does not count):
     outcome `no_conversation`, a fixed summary, `summary_status: skipped`, no customer or lead, **no Claude request**.
   * Otherwise **one** Claude request for the summary (`call_purpose`, `summary`, `key_points`,
     `interested_service`, `sentiment`, `outcome`, `follow_up_required`, `next_action`). If it fails the record
     is kept with `summary_status: failed`. Repeated close or shutdown callbacks share one finalisation.
5. The backend refuses to let the summary contradict the database: a call linked to a confirmed appointment is
   always `demo_booked`, and `demo_booked` is refused without one. A finished call's status and end time never
   change, and a completed summary is never overwritten.
6. A call still `connecting` five minutes after it began never reached the assistant: the next time the history
   is read it is closed as `failed` / `connection_failed` ("Voice session failed to connect"), with no end time
   or duration invented.

**Call reference.** Every call has `call_number` from a PostgreSQL sequence (never COUNT or MAX + 1; gaps are fine,
numbers are never reused or reset) shown as `CALL-000001`. It names the interaction, not the person. Existing calls
were numbered once by migration 0008, oldest first. Anonymous calls show as "Anonymous - CALL-000001".

Status (`connecting`, `in_progress`, `completed`, `disconnected`, `failed`), `end_reason`, `summary_status`
(`pending`, `completed`, `failed`, `skipped`) and `outcome` (`no_conversation`, `general_enquiry`,
`service_interest`, `demo_requested`, `demo_booked`, `follow_up_required`, `no_action`, `unknown`) are separate.
`follow_up_required` is only true when the caller explicitly asked to be contacted. `sentiment` is `unknown` unless
clearly shown.

**Privacy.** The greeting says a short summary of the call is kept for the team. If the caller says they
prefer not, the assistant calls `decline_call_summary`: the text is dropped, no summary is made
(`summary_status: skipped`) and the call record keeps only its times, language and links.

**API** (all routes need the `X-Agent-API-Key` header, reads included. The key must never be sent to a
browser: the future dashboard must call these from its server side).

| Route | Purpose |
|---|---|
| `POST /api/calls/start` | create or fetch the record for a `session_id` (201 new, 200 existing) |
| `PATCH /api/calls/{call_id}` | checkpoint, link records, finish, add the summary (links are validated and set once) |
| `GET /api/calls` | every call, newest first; filters `status`, `outcome`, `language`, `follow_up_required`, `caller_type` (`guest` or `registered`), `search` (`CALL-000012`, `12` or part of a customer or account name), `started_from`, `started_to`; `limit` (1 to 100, default 25), `offset` |
| `GET /api/calls/stats` | counts: call attempts, connected, meaningful conversations, without conversation, failed connections, demos booked |
| `GET /api/calls/{call_id}` | one record |

```powershell
$key = ((Get-Content backend\.env | Where-Object { $_ -match '^AGENT_API_KEY=' }) -replace '^AGENT_API_KEY=','').Trim()
Invoke-RestMethod "http://127.0.0.1:8000/api/calls?outcome=demo_booked&limit=10" -Headers @{ 'X-Agent-API-Key' = $key }
```

**Limits.** A hard crash of the agent process (power loss, kill) cannot be finalised: the record stays
`in_progress` with its last checkpoint and no summary. A summary that is still running when the job is cut off
(LiveKit allows about 10 seconds at shutdown) stays `pending`. `disconnected` also covers a caller who simply
hangs up when the website's End call message could not be sent (a closed tab or lost network looks the same as a hang-up to LiveKit, so no finer reason such as `network_error` is guessed). `agent_unavailable` is also not told apart from other connection failures. A crashed agent leaves `in_progress` with no invented end time (there is no scheduler to sweep those). Summaries are only as good as
the speech recognition (Sinhala is weak, see Known limitations). The summary text itself may contain what the
caller said in short form; keep the dashboard private. There is no automatic clean-up of old records yet.

## Web application (customers and employees)

A Next.js site (`frontend/`) in front of the existing agent and backend. **Guests can talk to the assistant
without logging in.** Customers and employees sign in with Google (Auth.js).

| Route | Who | What |
|---|---|---|
| `/` | everyone | landing page |
| `/talk` | everyone (guests) | the voice assistant (same component as the customer dashboard) |
| `/login` | everyone | Customer login and Employee login (same Google sign-in) |
| `/customer` | signed in | **Dashboard = the voice assistant** (start/end, mute, status, captions, EN/TA/SI, privacy notice) |
| `/customer/appointments` | signed in | **My Appointments**: date, time, service, status, Meet link (own bookings only) |
| `/employee` | employees | **one dashboard**: 4 statistics, then tabs **Customers and Leads** and **Appointments** (`?tab=`). Enquiry details, including the latest call summary, open inside the tab (`?lead=`) |
| `/forbidden` | signed in | shown to a non-employee who opens `/employee` |

Customer navigation: Dashboard, My Appointments, Log out. Employee navigation: Dashboard, Log out. The earlier
separate pages (`/customer/profile`, `/employee/customers`, `/employee/appointments` and their detail pages) were merged into
these and the old addresses redirect. There is no separate Call History page: calls are still tracked and summarised,
and each enquiry's latest call summary is shown in its View details panel.

**One-time setup**

```bash
cd backend && uv run alembic upgrade head     # users, employee notes, "completed" lead status, call to user link (migration 0004)
cd frontend && npm install
cp .env.example .env.local                    # then fill it in (see below)
```

Create a **separate** Google OAuth client for the website (Google Cloud Console, "Web application", redirect URI
`http://localhost:3000/api/auth/callback/google`). It is not the Calendar client used by the backend.
`frontend/.env.example` lists every variable: `AUTH_SECRET` (`npx auth secret`), `AUTH_GOOGLE_ID`, `AUTH_GOOGLE_SECRET`,
`EMPLOYEE_EMAILS` (comma-separated verified Google emails allowed into `/employee`), `BACKEND_API_URL`, `AGENT_API_KEY`
(same value as the backend and agent), `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_AGENT_NAME`
(`my-agent`), `GUEST_CALLS_PER_HOUR`, `USER_CALLS_PER_HOUR`. None is a `NEXT_PUBLIC_` variable.

**Start everything** (three terminals)

```bash
cd backend && uv run uvicorn main:app --port 8000
cd agent && uv run python src/agent.py dev
cd frontend && npm run dev                    # http://localhost:3000
```

**How access works.** Roles are decided on the server only, on every request: a Google account whose email Google
verified and that is in `EMPLOYEE_EMAILS` is an employee; any other verified account is a customer. A role is never
read from the browser. Every employee page, data call and action checks the session itself (links being hidden
or redirects are not relied on), then calls FastAPI from the server with the shared key. The browser never sees the
key, there is no generic proxy, and the customer portal always uses the signed-in user's own id.

**Customer portal and account linking.** A signed-in customer's appointments are the ones booked during calls
they started while signed in: the website signs the user id into the LiveKit token, the agent saves it on the call record,
and the booking made in that call is linked through it. A typed or spoken email never links anything, so guest
bookings (even with the same email) are not shown; with no linked calls the portal shows an empty state.

**Enquiry status.** The dashboard shows one status per enquiry: Pending, Approved, Demo booked, Needs follow-up,
Completed, Closed. They map onto the stored lead status (new/demo_requested = Pending, qualified = Approved,
follow_up_required = Needs follow-up, completed and closed as is; `completed` is new). **Demo booked is never set by
hand**: it appears while the enquiry has a confirmed appointment, unless an employee marks it Needs follow-up,
Completed or Closed. Approval is only an internal review step, not needed for a booking. Employee notes are a
separate field and never change what the customer said or a call summary.

### Contact confirmation on screen, account details and the booking card

On a **website call** (the token carries `client=web`), the assistant shows the caller's contact details on
their screen to check, correct and confirm, instead of reading them back by voice. It uses LiveKit RPC between
the agent and the page (no other channel):

- `contact.show` (agent to this call's browser only): a fresh `confirmation_id` and the details to review.
- `contact.submit` (browser to agent): Confirm (with the edited values) or Cancel. The agent accepts it only from
  this call's own web participant (LiveKit sets the caller, the browser cannot choose it), only for the pending
  `confirmation_id`, and only once; stale, repeated or foreign answers are refused. A card left unanswered for
  5 minutes, a Cancel, or the caller leaving drops it. Nothing blocks the audio loop while the caller checks.
- The backend validates what was confirmed (`POST /api/contacts/validate`, the same rules as lead capture, phone
  in E.164). Those confirmed values are what `capture_customer_lead` and `book_demo_appointment` send: what Claude
  remembers is not used. If the screen cannot be reached, nothing is saved or booked (no bypass). The developer
  console has no web token, so it keeps the spoken read-back flow.
- Confirming details is **not** consent to store them and **not** a booking: the assistant still asks for
  permission to save them and for an explicit yes to the exact time.

**Signed-in customers.** The website signs the user id into the token; the agent reads the account profile with
it (`GET /api/portal/profile`). A spoken email or phone is never used to look anyone up. The assistant offers the
account email ("the email address associated with your account") and a saved confirmed phone ("ending in 4567"),
and asks only for what is missing. The only customer record linked to an account is one **created during a call that
account made while signed in**: a guest record that merely has the same email or phone is never returned, changed
or linked (the existing duplicate detection may still reuse it for that call's enquiry, but it is not exposed).
A new or changed phone and the company are saved to the linked customer through `POST /api/portal/contact`
(consent and on-screen confirmation required; a changed phone drops its old confirmation; never the login email;
marked confirmed, not ownership-verified).

**A different invitation email.** If the email said differs from the account email, the card shows both and the
customer picks one. A different address is only the **recipient of the Google invitation**
(`appointments.invitation_email`, migration 0006, unverified, no OTP): it never replaces the login email, never
changes who the customer is and grants no access to any account or booking.

**Booking card.** After a confirmed booking the assistant sends the real result to that browser (`booking.show`):
reference, date, times, timezone, service, status, invitation email, Meet link, and the invitation and team-email
statuses. If the team email failed the booking still shows as confirmed. Copy details, Open Google Meet and (when
signed in) My Appointments are on the card. Guest bookings are never reachable by an id.

**Limits.** A confirmed alternate email is not verified. The profile has no phone ownership check. If the page
loses its connection mid-card the customer asks the assistant to show it again. Dates on the card come from the
backend and are shown as reported.

**Calls from the website.** `POST /api/livekit/token` creates a separate room and participant for each call, signs a
2-minute join token for that room only and dispatches the existing agent by name. The call ends when the customer
presses End, or closes or leaves the page. There is no maximum call length for now. The chosen language is passed to the agent, which greets in it. Nothing is recorded.

**Limitations.**
- The guest rate limit lives in one server process. With several instances (or serverless)
  each counts on its own, so the real limit is higher; use a shared store such as Redis for a strict limit.
- Employee access changes when `EMPLOYEE_EMAILS` changes (checked on every request); a signed-in session lasts 8 hours.
- Sign-in, the microphone and a real call need a real browser and your own Google, LiveKit and provider keys: they were
  not exercised end to end here (see the manual scenario below).
- No cancellation, rescheduling, profile editing, charts or audit log. Guest bookings never appear in a customer portal.
- If the backend was down at the moment of sign-in, the customer's user id is created on the next request.

**Manual end-to-end scenario**

1. Start the backend, agent and frontend; sign in with an allowlisted email via **Employee login**: you land on `/employee`.
2. In a private window open `/talk` as a guest, choose English, press **Start call**, allow the microphone. The status shows
   Listening/Thinking/Speaking and captions appear. Ask "What services do you offer?" (answered from the company knowledge).
3. Say you want a demo, give a name, an email and a phone number, confirm the read-back, pick a free time and say yes.
   Check the Google Calendar invitation (Meet link) arrives and the team email arrives. Press **Mute**, then **End call**.
4. In the dashboard: the statistics went up; the **Customers and Leads** tab shows the new enquiry as Demo booked; press
   View details, set Needs follow-up, add a note and Save, then refresh the page: it is still there. The **Appointments**
   tab shows the booking and its statuses; the enquiry's View details panel shows the call summary a few seconds after hanging up.
5. Sign out. Sign in with a different, non-listed Google account via **Customer login**: `/customer` works, `/employee`
   shows "not authorized". Start a call from the dashboard, book a demo, and see it under **My Appointments**; the guest
   booking from step 3 is not listed.
6. Narrow the browser window (or use a phone): every page should stay readable without sideways scrolling.

## Run the tests

```bash
cd backend && uv run --with pytest python -m pytest tests     # backend: RAG, database, lead and availability APIs (472 tests)
cd agent && uv run pytest tests                                # agent: RAG tool, lead tool, availability tool (live tests skipped)
```

Availability only, no network and no Google (the calendar is faked):

```bash
cd backend && uv run --with pytest python -m pytest tests/test_availability.py tests/test_google_calendar.py tests/test_booking.py tests/test_phone_confirmation.py tests/test_notifications.py tests/test_calls.py
cd agent && uv run pytest tests/test_call_tracking.py
cd backend && uv run --with pytest python -m pytest tests/test_admin.py
cd frontend && npm test && npm run typecheck && npm run lint
cd agent && uv run pytest tests/test_availability_tool.py
```

The backend's PostgreSQL tests use the separate `taskforce_test` database and skip themselves if
Docker's PostgreSQL is not running. They never touch your development data.

**Live tests** use the real Claude API, the real backend and PostgreSQL (and, for speech, Azure and
Groq). They are off by default and cost a few cents. Start `docker compose up -d`, then:

```bash
cd agent
RUN_LIVE_TESTS=1 uv run pytest tests/test_live_tool_schemas.py       # does Claude's API accept the tools?
RUN_LIVE_TESTS=1 uv run pytest tests/test_live_speech_providers.py   # Azure speaks, Groq listens
RUN_LIVE_TESTS=1 uv run pytest tests/test_live_lead_capture.py       # customer-details scenarios, rows checked in PostgreSQL
RUN_LIVE_TESTS=1 uv run pytest tests/test_live_rag_behaviour.py      # company questions (needs the backend running on KNOWLEDGE_API_URL)
RUN_LIVE_TESTS=1 uv run pytest tests/test_live_availability.py       # free-time questions in English, Tamil, Sinhala (stub backend, no Google)
RUN_LIVE_TESTS=1 uv run pytest tests/test_live_booking.py            # a time is booked only after an explicit yes (stub backend)
```

**Try the voice agent yourself** (microphone; today's date is used, so adjust to taste). Ask in English:
"When can I see a demo? Is tomorrow possible?", "Anything next Monday afternoon?", "Could we do next week?"
(it should ask which day), "What about Saturday?" (not a working day), and a date long past. In Tamil:
"நாளை டெமோ பார்க்க நேரம் இருக்கிறதா?". In Sinhala: "මේ සිකුරාදා ඩෙමෝ එකක් බලන්න වෙලාවක් තියෙනවද?".
Then stop the backend and ask again: it should apologise and offer no times. At no point should it say a
demo is booked or reserved. Remember the Sinhala speech-recognition limitation below.

(On Windows PowerShell: `$env:RUN_LIVE_TESTS="1"; uv run pytest ...`.)

The full list of test areas, run commands, live Claude tests and example
English, Tamil and Sinhala scenarios is in [docs/testing.md](docs/testing.md).

## Known limitations

**What the agent can and cannot do**
- It answers questions, tells customers which demonstration times are free, books a demonstration (Google
  event + Meet link) after explicit confirmation, and records an enquiry for the team. It cannot cancel or
  move bookings, send WhatsApp messages, send its own customer emails, contact anyone or transfer calls, and it says so. Booking limits: the booking email notice needs a verified Resend sender; a customer
  already on file without an email cannot get one added by voice (existing contact details are never
  changed), so such a booking is refused; a failed team email is retried by hand (see "Team notification status and retrying it"), not
  automatically; the real Google invitation, Meet link and Resend delivery were checked with fakes only (try
  one booking with your own email).
- Availability limits: working days must be confirmed and set (`BUSINESS_WORKING_DAYS`); holidays are not
  known, so block them in the calendar; "today" is fixed when a call starts, so a call that runs past
  midnight keeps the old date; only the primary (or configured) calendar is checked; while the Google app
  is in "Testing" the authorization must be renewed every 7 days; the tool was checked with typed text,
  not a microphone.
- `CAN_ARRANGE_DEMO` and `CAN_CONNECT_TO_TEAM` in `agent/src/agent.py` stay `False` until those features exist.
- Nobody is notified when an enquiry is saved, and there is no dashboard. Someone has to look at the
  database (see "Looking at saved customer enquiries"), and the agent never promises a reply or a time.

**Speech**
- **Recognition follows the selected language (updated).** Groq Whisper no longer guesses the language of
  every utterance (it turned short English such as "book a demo" into Malay words). It uses the conversation
  language: English by default, or the one chosen on the website, and it moves together with the Azure voice
  when the customer asks for another language by voice or uses the language buttons during the call. The
  note below describes the earlier automatic-detection behaviour.
- **Sinhala speech recognition is unreliable.** With the current automatic language detection, Groq
  Whisper writes Sinhala speech in Tamil script (checked with Azure's Sinhala voice; English and Tamil
  are fine). With a Sinhala language hint it works. The Step 2 speech settings were deliberately not
  changed; `tests/test_live_speech_providers.py` records this as an expected failure. Until it is
  fixed, Sinhala callers may not be understood, whatever the text-only tests show.
- No test here uses a microphone or a LiveKit room: conversations were tested as text with real Claude,
  and Azure and Groq were tested in a synthetic round trip. Try the full voice path yourself.
- Speech recognition may write an email as "john.smith at example.com". Claude turns that into the
  address (tested), but numbers spoken as words were not tested.

**Customer details**
- The agent trusts Claude's own statement that the customer gave permission and confirmed the details.
  The code checks that nothing is sent without those flags, a name and a contact method, but it cannot
  prove the customer said yes. Stronger proof (a later customer message after a delivered read-back)
  is not built.
- Existing customers' email, phone, name, company and language are never changed by a later call
  (only empty company and language are filled). The explicit "confirm a change" flow and contact
  verification are not built.
- When an email and phone belong to two different customers, nothing is saved and the agent asks which
  to use. If the caller cannot decide, the enquiry is lost: the manual-review table
  (`identity_review_flags`) approved earlier is not built.
- A customer cannot withdraw consent through the agent or API, and there is no retention or deletion
  policy yet. These need to be designed before real customers use it.
- The database logins are not separated (one login for the API, migrations and viewing). The
  read-only viewing utility and separate roles planned earlier are not built.

**Company knowledge**
- Real answers for pricing, opening hours, security, case studies and more are not yet supplied.
  Several website claims are marked `[CONFIRM]`. See `knowledge/INFORMATION_NEEDED.md`.
- `knowledge/mock/` holds made-up sample data. Remove it, or set `INCLUDE_MOCK_KNOWLEDGE=false`, before
  real use.
- Retrieval always returns the closest passages, even for unrelated questions. Claude decides
  whether they answer the question; no score cut-off separates the two reliably.
- Arabic is advertised by the company but is not supported by this agent (English, Tamil, Sinhala only).

**Running it elsewhere**
- A hosted LiveKit agent cannot reach `127.0.0.1`. It needs a public HTTPS backend address in
  `BACKEND_API_URL` and `KNOWLEDGE_API_URL`.
- The local PostgreSQL is for development only. Use a managed PostgreSQL in production and run the
  migration as a deliberate step.
- Planned, not built: Google Calendar and Gmail integrations.

## Human transfer, phase 1 (foundation)

Employees can mark themselves Available or Offline on the employee dashboard and receive incoming
"customer wants a person" requests. **Phase 1 stops at acceptance**: there is no employee audio, no
LiveKit token for employees and no AI tool that creates requests yet (phase 2).

- **Tables** (migration 0009): `employee_presence`, `human_transfer_requests`, `human_transfer_declines`.
  Partial unique indexes make the database refuse a second active transfer for a call and a second
  active assignment for an employee. The call record is never changed by a transfer.
- **Availability** is what the employee chose plus a recent heartbeat (10 s; offline after 30 s without
  one). Busy is derived from an accepted request, never set by the browser.
- **Lifecycle:** `waiting` (60 s) -> `accepted` (an unconnected acceptance is released after 60 s) or
  `cancelled` / `timed_out` / `unavailable` / `failed`. `connecting`, `connected`, `completed` are reserved
  for phase 2. Expiry is evaluated from stored deadlines whenever the transfer API is used (no scheduler).
- **API** (all need `X-Agent-API-Key`, held only by the website server and the agent):
  `PATCH /api/employees/availability`, `POST /api/employees/heartbeat`, `POST /api/transfers/request`
  (agent), `GET /api/transfers/pending`, `GET /api/transfers/{id}`, `POST .../accept`, `.../decline`,
  `.../cancel` (agent).
- **Support hours:** `HUMAN_SUPPORT_DAYS` has no default, so human support is closed until you set it.
  To test locally outside office hours, put this in your own `backend/.env` (development only):
  `HUMAN_SUPPORT_DAYS=Mon,Tue,Wed,Thu,Fri,Sat,Sun`, `HUMAN_SUPPORT_START=00:00`, `HUMAN_SUPPORT_END=23:59`.
- **Apply:** `cd backend && uv run alembic upgrade head`, then restart the backend.

## Human transfer, phase 2 (talking to a team member)

No new migration. `human_transfer_requests` is the record of human assistance; the call keeps its business outcome.

1. The customer asks for a person: the assistant calls `request_human_assistance` (does not wait) and keeps
   talking. The customer's screen shows the state and a **Cancel request** button.
2. An employee accepts (phase 1), presses **Join call**, allows the microphone, and the website server issues a
   token for that one room only (microphone audio only, no data or admin rights, no assistant dispatch, life
   limited by the connection deadline, never more than 2 minutes). LiveKit cannot revoke a token, so the agent
   also removes any `employee-*` participant who should not be in the room.
3. The server asks LiveKit whether that employee is in the room, active, publishing a microphone, with the
   customer present, and only then marks the transfer `connected`. The agent checks the same before leaving.
4. The assistant saves its permitted summary, announces the handoff in the customer's language, stops
   listening, closes its session and leaves **without deleting the room**. Nothing starts another assistant.
5. The call record stays `in_progress` (the backend ignores the assistant's finishing status while a human is
   connected) and is finished once, when the employee ends the call or sees the customer leave.

Recovery: ending the call is the normal path; if an employee's heartbeat stops for 60 s a connected transfer is
failed and the call is closed. That check runs when the transfer API is used, so it may happen later than 60 s
if there is no traffic (there is no scheduler). The assistant's audio input is bound to the customer, so the
team member's voice never reaches speech recognition. Human conversations are not recorded or transcribed.
Employee resolution notes and callback fallback are phase 3.

### Human transfer: ending LiveKit access from the backend

The backend (not only the agent) now removes a team member from the customer's room and **revokes their token**
whenever a transfer that had an employee is closed (completed, cancelled, failed, timed out), through LiveKit
Cloud's `RemoveParticipant` with an explicit `revoke_token_ts` (Unix seconds, the moment that transfer ended).
When a human conversation really took place and the call is over (the employee or customer ended it, or the
employee was lost), it also closes the room and revokes the customer's cached token so the room cannot be
recreated. Before a successful handoff the customer's AI conversation is never closed.

- **Setup:** put `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` (the same values as in
  `agent/.env.local` / `frontend/.env.local`) into `backend/.env`, then restart the backend. Leave them empty to
  turn this cleanup off (transfers still close in the database and a warning is logged).
- **Remembered in the database (migration 0010):** a closed transfer with an employee is first marked
  `pending` with the operations still needed (`employee`, `room`, `customer`), then attempted; an operation is
  removed only when LiveKit confirmed it and `completed` is set only when none remain. A restart loses nothing.
  Retries use back-off (15 s up to 15 min) with a short lease so passes do not repeat each other, and there is no
  12-minute cut-off any more; after 200 attempts a transfer is marked `abandoned` and logged as an error. Only
  the operation name and a short reason are stored, never credentials or provider text. It runs when the
  transfer or call APIs are used, so with no API traffic cleanup can still be delayed (there is no scheduler).
- **Revocation time:** `revoke_token_ts` is Unix seconds and must be within 60 s of LiveKit's clock, so it is
  computed when each call is made (never from when the transfer ended); a rejection caused by a skewed local
  clock is retried once with LiveKit's own time. Only LiveKit's own "not found" counts as done.
- **Newer assignments are safe:** a team member joins with an identity unique to the TRANSFER
  (`employee-<transfer id>`), so revoking an old transfer's access, however late, cannot touch the same
  employee's newer assignment.

## Human transfer, phase 3 (follow-up, notes, history)

Migration 0011 adds five nullable resolution columns to `human_transfer_requests` (nothing is invented for older
rows). Otherwise Phase 3 reuses existing models.

- **Follow-up offer:** when a team member cannot be reached (nobody available, outside hours, nobody accepts,
  everyone declines, the employee fails to connect), the assistant is told to offer ONCE, in the customer's current
  language, to arrange a follow-up. It never offers after a cancel, after a successful handoff, or after the customer
  declined (`decline_follow_up`). If they agree the existing flow is used: contact confirmation on screen,
  explicit permission, then `capture_customer_lead` with `follow_up_requested` (dedup and idempotency unchanged).
  It is saved only when the backend says so; no time is promised. An email-only contact is an email follow-up; a
  telephone callback needs a phone number (an instruction to the assistant, not a database rule). The preferred
  contact method and the reason go into the lead's enquiry notes; the call reference and transfer are found
  through the call linked to the lead.
- **Employee notes:** the assigned employee only (checked by the backend) can save a resolution status, a short
  summary and a next action, optionally, after the call. They are human-authored, update one record, and never
  change the AI summary, the call outcome or the call.
- **Call History:** each call is still one row. "AI + Human" appears only after a real connection; a failed request
  shows "AI only (human requested)". Details list every attempt from `human_transfer_requests`.
- **Durations** (derived, not stored): total call time; call start to team member connected; requested to
  connected (this wait overlaps the assistant's conversation and is never added to it); accepted to connected;
  connected to end. The moment the assistant left is not recorded, so no exact "AI duration" is shown. Missing or
  impossible times show "Not available".
- **Cleanup indicator:** "Call cleanup pending." or "Call cleanup requires technical attention." only; no LiveKit
  detail or error text leaves the backend.
- **Apply:** `cd backend && uv run alembic upgrade head`, then restart the backend and the agent.
- The full list of outstanding manual tests is in `docs/manual-acceptance.md`.
