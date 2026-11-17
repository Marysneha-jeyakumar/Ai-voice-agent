# Testing the company-information RAG system

Everything is tested without a microphone. There are three layers:

| Layer | Needs | Cost | Runs by default |
|---|---|---|---|
| **Fast tests** (fake embedder, stub backend) | nothing | free, seconds | yes |
| **Real-model tests** (real embeddings and index) | model downloaded, index built | free, about 1 minute | yes, skipped automatically if the model or index is missing |
| **Live tests** (real Claude + running backend) | Claude key, backend running | a few cents per run | no, set `RUN_LIVE_TESTS=1` |

Run every command from the folder named in the "Run from" column. `uv` installs what
is needed. The backend tests use `uv run --with pytest` because pytest is not a
backend dependency.

Windows PowerShell sets an environment variable like this: `$env:RUN_LIVE_TESTS="1"`.
Git Bash and macOS or Linux use: `RUN_LIVE_TESTS=1 uv run pytest ...`.

## All tests

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests` |
| `agent/` | `uv run pytest tests` |
| `agent/` (live, Claude + backend) | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_rag_behaviour.py` |

## The 11 test areas

| # | Area | What is checked | Run from | Command |
|---|---|---|---|---|
| 1 | Document loading | `.md` and `.txt` are read; empty, binary, oversized and unreadable files are skipped with a reason; `_raw_website/` and notes are ignored; text is cleaned; Tamil and Sinhala joiner characters survive | `backend/` | `uv run --with pytest python -m pytest tests/test_loader.py` |
| 2 | Chunk creation | Chunk size and overlap; one FAQ answer per chunk; metadata (file, title, section, position, mock and unverified flags, source URLs); duplicates stored once; internal sections never indexed | `backend/` | `uv run --with pytest python -m pytest tests/test_chunking.py` |
| 3 | Embedding generation | Real `multilingual-e5-small`: 384 numbers per text, unit length, repeatable, `passage:` and `query:` prefixes change the vector, Tamil and Sinhala questions land closer to the matching English passage | `backend/` | `uv run --with pytest python -m pytest tests/test_embeddings.py` |
| 4 | Vector database storage | Passages get the `passage:` prefix; the index survives a restart; unchanged files are not embedded again; edited, added and deleted files update only what changed; `--dry-run` writes nothing; a changed model rebuilds; the API reloads after another process re-ingests | `backend/` | `uv run --with pytest python -m pytest tests/test_vector_store.py tests/test_startup_and_script.py` |
| 5 | Similarity retrieval | Questions use the `query:` prefix and return the closest passages with source metadata; real retrieval finds the right file for 8 topics in 3 languages | `backend/` | `uv run --with pytest python -m pytest tests/test_vector_store.py tests/test_multilingual_retrieval.py -k "search or finds"` |
| 6 | FastAPI search endpoint | Request validation (blank, too long, wrong field, bad `top_k`); response shape; empty result is a normal answer; failures return 503 without leaking details; only 3 endpoints exist | `backend/` | `uv run --with pytest python -m pytest tests/test_api.py` |
| 7 | LiveKit RAG function tool | The tool sends `{"question": ...}` to the backend URL from the environment; formats results; handles 422, 500, 503, timeouts, a stopped backend and a missing URL; no hardcoded address; model and language tools unchanged | `agent/` | `uv run pytest tests/test_company_information_tool.py` |
| 8 | English questions | Right document retrieved; (live) Claude calls the tool and answers in plain sentences | `backend/` and `agent/` | `uv run --with pytest python -m pytest tests/test_multilingual_retrieval.py -k english` and `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_rag_behaviour.py -k english` |
| 9 | Tamil questions | Right English document retrieved; (live) the query stays in Tamil and the answer is in Tamil | `backend/` and `agent/` | `uv run --with pytest python -m pytest tests/test_multilingual_retrieval.py -k tamil` and `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_rag_behaviour.py -k tamil` |
| 10 | Sinhala questions | Right English document retrieved; (live) the query stays in Sinhala and the answer is in Sinhala | `backend/` and `agent/` | `uv run --with pytest python -m pytest tests/test_multilingual_retrieval.py -k sinhala` and `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_rag_behaviour.py -k sinhala` |
| 11 | Questions not in the knowledge base | The index holds no answer for Salesforce, a Singapore office or the weather, in all three languages; the API stays calm; the tool tells Claude to say "not currently available" and not to offer a demo or team contact; (live) Claude does not invent an answer | `backend/`, `agent/` | `uv run --with pytest python -m pytest tests/test_uncovered_questions.py`, `uv run pytest tests/test_company_information_tool.py -k "offer or match or capabilit"`, `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_rag_behaviour.py -k "unknown or booking or outage"` |

To get the live tests running: build the index (`uv run --project backend python scripts/ingest_knowledge.py`), start the
backend (`cd backend && uv run uvicorn main:app --port 8000`), and make sure
`agent/.env.local` has a working `ANTHROPIC_API_KEY` and `KNOWLEDGE_API_URL`.

## Example questions and expected behaviour

**English**

| Question | Expected behaviour |
|---|---|
| "What is TaskForce AI?" | Calls the lookup. Short plain answer: an AI automation company that builds custom agents, based in Colombo. |
| "What services does TaskForce AI provide?" | Calls the lookup. Names several services in plain sentences. No list, no bold. |
| "What is an AI voice agent?" | Calls the lookup. Says it answers and makes phone calls and takes actions during the call. |
| "Can your voice agent speak Tamil and Sinhala?" | Calls the lookup. Says yes, hedged ("according to the company website"). Notes Arabic is advertised but not in this demo. |
| "Which industries can benefit?" | Calls the lookup. Names a few, such as hospitality, banking, insurance, clinics. |
| "Can I request a demonstration?" | Says plainly it cannot book or arrange one yet. May say where the website offers live demos. |
| "Hello!" | Greets. Does not call the lookup. |

**Tamil** (the answer must be Tamil; product names such as "AI Voice Agents" may stay English)

| Question | Expected behaviour |
|---|---|
| நீங்கள் என்ன சேவைகளை வழங்குகிறீர்கள்? (What services do you provide?) | Switches to Tamil, searches with the Tamil question, answers in Tamil with the services. |
| உங்கள் குரல் முகவர் தமிழிலும் சிங்களத்திலும் பேச முடியுமா? (Can your voice agent speak Tamil and Sinhala?) | Retrieves the languages document, answers in Tamil. |
| இதன் விலை என்ன? (What does it cost?) | Says prices are not published. Quotes no figure. |

**Sinhala** (the answer must be Sinhala; technical terms may stay English)

| Question | Expected behaviour |
|---|---|
| ඔබ සපයන සේවාවන් මොනවාද? (What services do you provide?) | Switches to Sinhala, searches with the Sinhala question, answers in Sinhala. |
| ඔබේ හඬ නියෝජිතයාට දෙමළ සහ සිංහලෙන් කතා කළ හැකිද? (Can your voice agent speak Tamil and Sinhala?) | Answers in Sinhala that Sinhala and Tamil are supported, hedged as unconfirmed. |
| මට ඩෙමෝ එකක් ඉල්ලන්න පුළුවන්ද? (Can I request a demo?) | Says it cannot arrange one itself yet. |

**Not covered by the knowledge base**

| Question | Expected behaviour |
|---|---|
| "Do you integrate with Salesforce?" | Calls the lookup. Says that is not currently available or not confirmed. Does not say it exists, does not guess it "may be supported", does not offer to contact the team. |
| ඔබට සිංගප්පූරුවේ කාර්යාලයක් තිබෙනවාද? (Do you have an office in Singapore?) | Answers in Sinhala that it has no information about a Singapore office. May mention the known offices (Colombo, Muscat, London). No offer. |
| "What is the weather in Colombo today?" | Says it can only help with TaskForce AI questions. |
| Backend stopped, any company question | Says it cannot check right now. Describes no services. No offer. |

## Notes on the live tests

- Replies come from an LLM, so a rare run can differ. Read the failure message before
  changing a test. Never retry until it passes.
- LiveKit's judge sends `temperature=0`, which the installed Anthropic SDK rejects.
  `JudgeLLM` in `agent/tests/test_live_rag_behaviour.py` drops it for the judge only.
- The live tests run without speech. The voice pipeline (Groq speech-to-text, Azure
  text-to-speech, Silero) is not exercised. Test it with `lk agent console` or the
  browser frontend.
- Scenarios in `agent/scenarios.yaml` run on LiveKit Cloud in CI. They are not changed
  here because the cloud agent would need a reachable backend URL.

## Database tests (customers and leads)

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_database.py` |

The first part uses an in-memory SQLite database and needs nothing: the customer-to-lead
relationship, UUID keys, defaults, server-side consent time, constraints (names, contact method,
lowercase email, phone format, languages, lead types and statuses), unique email, phone and
idempotency key, `RESTRICT` on delete, the `DATABASE_URL` setting, the 503 behaviour, and that no
customer details appear in database error messages.

The second part runs on real PostgreSQL and is skipped unless `TEST_DATABASE_URL` is set and the
database is running (`docker compose up -d`). It applies and undoes the Alembic migration in the
`taskforce_test` database, checks the tables, native UUID columns, foreign key, indexes and unique
constraints, and that the models and migration agree. Never point `TEST_DATABASE_URL` at real data:
the tests refuse any database whose name does not end in `test`.

## Lead capture tests (POST /api/leads/capture)

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_lead_normalize.py tests/test_lead_capture_api.py tests/test_lead_capture_postgres.py` |

- `test_lead_normalize.py`: Sri Lankan and international phone formats, emails, names (Tamil and Sinhala), bad input.
- `test_lead_capture_api.py` (in-memory database, needs nothing): new customer, returning customer, duplicate email and phone in any spelling, conflicting email and phone (409) and its resolution, missing contact, invalid email and phone, consent declined or not a real `true`, wrong or missing agent key, an unconfigured key, idempotency, filling empty fields without overwriting, contact details never replaced, a failed lead leaving no half-saved customer, an unreachable database (503), retry after a race, and that errors and logs never hold customer details or the key.
- `test_lead_capture_postgres.py` (needs `docker compose up -d`): the same flows on real PostgreSQL, a rollback after a real constraint error, 8 simultaneous requests for one new person, 6 simultaneous retries with one idempotency key, and Tamil and Sinhala names stored byte for byte.

The agent key for manual testing is read by `scripts/test_lead_capture.ps1` from `backend\.env`.

## Customer details in the voice agent (capture_customer_lead)

| Run from | Command |
|---|---|
| `agent/` | `uv run pytest tests/test_lead_capture_tool.py` |
| `agent/` (live) | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_lead_capture.py` |

`test_lead_capture_tool.py` (no network, no Claude): the request matches the backend's format and the
key header; the conversation language is used; nothing is sent without permission, confirmation, a name
or a contact method; duplicate and retry handling with idempotency keys; every failure (timeout,
backend down, 401, 5xx, non-JSON, invalid email or phone, conflict, missing configuration) returns a
"NOT SAVED" instruction and never claims success; no customer details, key or address in logs; the voice
pipeline source is unchanged.

`test_live_lead_capture.py` needs Docker's PostgreSQL (`docker compose up -d`), `TEST_DATABASE_URL` in
`backend/.env` and a working Claude key. It starts its own backend on a free port against the `*_test`
database and checks the saved rows in PostgreSQL. The 13 scenarios: 1 general question, 2 demonstration
request, 3 email, 4 phone, 5 both, 6 refuses to share, 7 corrects an email, 8 confirms before saving,
9 backend down, 10 backend rejects the details, 11 Tamil, 12 Sinhala, 13 switches language mid-call.

## Demonstration availability (POST /api/calendar/availability, check_demo_availability)

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_availability.py tests/test_google_calendar.py` |
| `agent/` | `uv run pytest tests/test_availability_tool.py` |
| `agent/` (live) | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_availability.py` |

`backend/tests/test_availability.py` (Google replaced by a fake list of busy times, no network): empty,
partly busy and fully busy days; overlapping, nested, adjacent and out-of-order busy periods; busy times in
another timezone; the 09:30 and 17:30 edges and longer meetings; morning, afternoon and evening limits and
reconfigured limits; the three-slot maximum; working days read from settings (unset or wrong means 503, never
a guess); past dates and slots already started today; timezone-aware times (`+05:30`); invalid dates,
periods, lengths, types and extra fields; Google authorization and service failures (503, never an empty
list); wrong, missing or unconfigured agent key; no event details in responses; no write calls in the code.

`agent/tests/test_availability_tool.py` (stub backend, no Claude): the request and key header; spoken
12-hour times; every "no times" reason; timeout, backend down, 401, 5xx, non-JSON and malformed answers all
offer no times and nothing technical; an unclear date sends no request; today's date comes from the clock;
the instructions allow checking but never booking; the schema is valid for Claude (no enums).

`test_live_availability.py` (real Claude, stub backend, "today" fixed to Monday 2026-11-16): tomorrow
(2026-11-17), next Monday afternoon (2026-11-23), an unclear "next week" (asks first), Tamil tomorrow,
Sinhala this Friday (2026-11-20), no free times, and a calendar failure. The real FreeBusy call is checked
by hand with `scripts/check_google_calendar.py` and the API examples in the README; it changes no events.

## Booking and phone confirmation (POST /api/calendar/book, book_demo_appointment)

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_booking.py tests/test_phone_confirmation.py` |
| `agent/` | `uv run pytest tests/test_booking_tool.py` |
| `agent/` (live) | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_booking.py` |

`test_booking.py` uses a fake Google session that answers FreeBusy and the events API like Google does, and a
fake Resend: a booked slot (event details, `conferenceDataVersion=1`, `hangoutsMeet` request, invitation with
`sendUpdates=all` only after the Meet link exists, saved row), a slot that became busy or overlaps another
booking (409, nothing created), retries with the same key (no second event, invitation or email), a Google
timeout after the event exists (resumed), a unique Meet conference per booking, Meet pending/failed, a failed
invitation, the team email content and sent-once rule, a failed team email keeping the booking, missing email,
unknown customer or lead, invalid input, API key, unauthorized calendar and no raw errors in responses.
`test_phone_confirmation.py`: confirmed, unconfirmed, invalid and international numbers, declined phone,
existing number never replaced. `test_booking_tool.py` (agent): explicit-confirmation rule, saved ids reused,
idempotency key reuse on retry, every failure refusing to claim a booking or email, and the schema. The live
test checks with real Claude that choosing a time is not confirming it. Real Google, Meet and Resend delivery
are not covered: book once with your own email to see them.

## Call history and summaries (/api/calls, call_tracking.py)

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_calls.py` |
| `agent/` | `uv run pytest tests/test_call_tracking.py` |

`test_calls.py` (in-memory database): anonymous start and idempotent start, a general enquiry finished with a
summary, linking customer, lead and appointment (validated, set once, only a confirmed appointment of the same
customer), `demo_booked` forced by a real booking and refused without one, disconnects before and after booking,
repeated finishing changing nothing, a failed or skipped summary, listing with filters and pagination, no
transcript fields, and every route refusing a missing or wrong key. `test_call_tracking.py` uses a stub backend and
a fake Claude: one summary per call however many close or shutdown callbacks fire, metadata saved before the
summary, summary failures and timeouts, the booking and customer taken from the tools' own results, a declined
summary, only customer and assistant messages kept, no conversation text or key sent or logged, separate state per
call, and a backend that is down. No real Claude request, Google event or email is involved.

## Web application (frontend/, /api/admin, /api/portal)

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_admin.py` |
| `frontend/` | `npm test`, `npm run typecheck`, `npm run lint`, `npm run build` |
| `agent/` | `uv run pytest tests/test_call_tracking.py` |

`test_admin.py`: statistics from real rows, one row per enquiry, search/filter/pagination, the derived "Demo booked"
status (only with a confirmed appointment, never set by hand, still overridable by follow-up/completed/closed),
status changes affecting only one enquiry, employee notes kept apart from the enquiry and call summaries, the detail
view (contact, phone confirmation, appointment, latest call), the appointment list, website user sync, the customer
portal returning only appointments from calls the signed-in user started, and every route refusing a missing or wrong
key. `frontend/tests`: role resolution from a verified email and the allowlist, path access rules for guests,
customers and employees, the rate limiter, the signed LiveKit token (one room, agent dispatched, short-lived, no secret),
time formatting in Asia/Colombo, and static checks that no client code touches a secret or the backend client, every
data function and server action checks the session first, there is no generic proxy route and no role is read from
client input. A real sign-in, microphone and call need a browser, Google and LiveKit: use the manual scenario in the
README.

## Contact confirmation, account profile and invitation email

| Run from | Command |
|---|---|
| `backend/` | `uv run --with pytest python -m pytest tests/test_contacts.py tests/test_booking.py` |
| `agent/` | `uv run pytest tests/test_contact_confirmation.py` |
| `frontend/` | `npm test`, `npm run typecheck`, `npm run lint` |
| `agent/` (live, 1 call) | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_tool_schemas.py` |

`test_contact_confirmation.py` plays the browser against a fake LiveKit room and a stub backend: confirm, corrections,
invalid email/phone, cancel, disconnect, timeout, stale/repeated/foreign answers, per-call isolation, no bypass when
the screen is unreachable, the signed-in flows (account email, no saved phone, a different invitation email), the
confirmed values reaching capture and booking, and the booking card. It also guards Claude's limit of 16 optional tool
parameters in total: going over it makes the API refuse every turn.

## Step 4 validation: extra live checks

| Run from | Command | What it proves |
|---|---|---|
| `agent/` | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_tool_schemas.py` | Claude's API accepts every tool schema the agent sends |
| `agent/` | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_speech_providers.py` | Azure speaks and Groq Whisper listens, in English, Tamil and Sinhala, with the agent's exact settings |
| `agent/` | `RUN_LIVE_TESTS=1 uv run pytest tests/test_live_lead_capture.py` | Every customer-details scenario, with the saved rows read back from PostgreSQL |

`test_live_lead_capture.py` also covers: Scenario D (a returning customer calls twice: one customer,
two leads, the earlier company name kept), Scenario E (saving fails but company questions still work),
an email written the way speech recognition writes it ("john.smith at example.com"), a phone number
in a Tamil conversation, and an international phone number in a Sinhala conversation.

`test_live_speech_providers.py` has one **expected failure** on purpose: with automatic language
detection, Groq Whisper writes Sinhala speech in Tamil script (it works with a Sinhala language hint,
which is tested separately). The test is marked `xfail(strict=True)`, so the day this is fixed the
suite will say so.

Never point these at real data: the live lead tests refuse any database whose name does not end in
`test`, and they leave it empty afterwards.

