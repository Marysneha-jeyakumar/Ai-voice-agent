# Architecture

How the TaskForce AI voice agent is put together, where each responsibility lives, and how to extend it.
The Python code is split so that **business rules do not depend on LiveKit**, and so that each outside
service (Claude, Groq, Azure, Google, ChromaDB, PostgreSQL) is reached from one place.

## 1. Existing architecture (before Phase 2)

The system was already split into three programs, and the **backend was already well layered**:

```
Browser (Next.js 16) ── LiveKit room ── Voice agent (Python, LiveKit Agents)
        │                                      │  HTTPS + X-Agent-API-Key
        └── server actions ─────────▶ FastAPI backend ──▶ PostgreSQL, ChromaDB, Google, Resend
```

- **Backend** (`backend/app`): routers (HTTP) → services (`booking`, `availability`, `transfers`,
  `transfer_cleanup`, `leads/*`, `rag/*`, `call_timeline`, `notifications`, `google_calendar`) → `db/`.
  The services never import FastAPI, and the backend has no AI or LiveKit SDK. It already owned all business
  data. **This was preserved unchanged.**
- **Agent** (`agent/src`): `call_tracking.py`, `language_channel.py`, `turn_diagnostics.py` and
  `human_transfer.py` were already separate modules, and the agent never touched the database.
  But `agent.py` was one 2,070-line file mixing the LiveKit session, the 370-line system prompt, four
  backend HTTP clients (knowledge, leads, availability, booking), their business rules and the language data.
- `call_tracking.py` mixed the tracker with the Claude summarization request.
- The backend address and key were read from the environment in three different files.

## 2. New architecture

```
                    LiveKit adapter (the only code that imports LiveKit)
   ┌─────────────────────────────────────────────────────────────────────────┐
   │ agent.py              session, Groq/Azure/Silero wiring, interruptions,   │
   │                       tool registration, language switching on the session│
   │ contact_confirmation  on-screen RPC to the browser                        │
   │ human_transfer        the real participant removal                        │
   └───────────────┬─────────────────────────────────────────────────────────┘
                   │ calls (never the other way round)
   ┌───────────────▼─────────────────────────────────────────────────────────┐
   │ Voice application      prompts.py  languages.py  language_channel.py     │
   │                        turn_diagnostics.py                                │
   │ Business rules         lead_service.LeadCapture    booking_service.       │
   │ (no LiveKit)           BookingFlow   knowledge_client   call_tracking     │
   │ AI provider access     call_summary.py  (Claude, the only one in here)    │
   │ Configuration          backend_config.py  (backend address, key)          │
   └───────────────┬─────────────────────────────────────────────────────────┘
                   │ HTTPS, X-Agent-API-Key
   ┌───────────────▼─────────────────────────────────────────────────────────┐
   │ FastAPI backend: routers → services → db     (owns ALL business data)     │
   └─────────────────────────────────────────────────────────────────────────┘
```

### Agent modules (`agent/src`)

| Module | Layer | Responsibility |
|---|---|---|
| `agent.py` | LiveKit adapter | The agent server and entrypoint, Groq STT / Azure TTS / Silero VAD / Claude LLM wiring, interruption options, the `Assistant` (tool registration, atomic language switch on the live session) |
| `contact_confirmation.py` | LiveKit adapter | The on-screen contact confirmation: RPC to the browser, signed-in profile |
| `human_transfer.py` | LiveKit adapter | Asking for a team member, monitoring the request, the handoff, the real participant removal |
| `prompts.py` | Voice application | The system prompt as text with two placeholders |
| `languages.py` | Voice application | English, Tamil, Sinhala: voice, recognition language, vocabulary hint, greeting |
| `language_channel.py`, `turn_diagnostics.py` | Voice application | Language sync with the browser; opt-in turn diagnostics |
| `lead_service.py` | Business | `LeadCapture`: permission, confirmation, trusted on-screen contact, no duplicates, idempotency keys. Plus the backend lead client |
| `booking_service.py` | Business | `BookingFlow`: explicit yes, details saved first, on-screen confirmation, idempotency keys. Plus the availability and booking clients |
| `knowledge_client.py` | Business | Company knowledge lookup and what the assistant may offer when it cannot answer |
| `call_tracking.py` | Business | One call record per call: checkpoints, finalization, handoff-aware ending |
| `call_summary.py` | AI provider | The single Claude request for the call summary |
| `backend_config.py` | Configuration | The only place that reads the backend address, key and fallback contact |

### Backend modules (`backend/app`)

| Layer | Modules | Rule (enforced by `backend/tests/test_architecture_boundaries.py`) |
|---|---|---|
| HTTP edge | `main.py`, `routers/*`, `errors.py`, `security.py` | The only place FastAPI is imported |
| Services | `booking`, `availability`, `transfers`, `transfer_cleanup`, `call_timeline`, `notifications`, `google_calendar`, `google_oauth`, `leads/*`, `rag/*` | No FastAPI, no routers |
| LiveKit | `livekit_admin` (REST), used only by `transfer_cleanup` | No LiveKit or AI SDK anywhere in the backend |
| Data | `db/*` (models, sessions) | Imports no service |

## 3. How the agent talks to the backend

The agent never touches the database. Every call is HTTPS with the shared `X-Agent-API-Key`; the backend
validates, stores and answers. The agent turns each answer into **guidance for Claude** that never
contains raw backend text.

| Agent module | Backend endpoint |
|---|---|
| `knowledge_client` | `POST /api/knowledge/search` |
| `lead_service` | `POST /api/leads/capture` |
| `booking_service` | `POST /api/calendar/availability`, `POST /api/calendar/book` |
| `call_tracking` | `POST /api/calls/start`, `PATCH /api/calls/{id}` (checkpoints and finalization) |
| `contact_confirmation` | `POST /api/contacts/validate`, `GET /api/portal/profile`, `POST /api/portal/contact` |
| `human_transfer` | `POST /api/transfers/request`, `GET /api/transfers/{id}`, `POST /api/transfers/{id}/cancel` |

Timeouts are short (voice callers do not wait). For a write (saving a lead, booking) a timeout is reported as
"not certain whether it went through", never as success. Writes carry an idempotency key, so a retry cannot
create a duplicate.

## 4. How business logic stays independent of LiveKit

1. **Imports point one way.** Business modules never import `agent.py`, and only `agent.py`,
   `contact_confirmation.py` and `human_transfer.py` import LiveKit.
   `agent/tests/test_architecture_boundaries.py` fails if that changes, or if an import cycle appears.
2. **Dependencies are passed in.** `LeadCapture` and `BookingFlow` receive the on-screen contact, the
   conversation language, the tracker and the clock as constructor arguments (the last three as functions,
   because they change during a call). The one LiveKit detail a write needs, "make this turn uninterruptible",
   is a `protect` function the adapter passes to `BookingFlow.book`.
3. **Tools are thin.** In `agent.py` each `@function_tool` only parses its arguments and calls a service,
   for example `await self.booking.book(...)`. The docstrings Claude reads are unchanged.
4. **Providers are behind one door.** Groq, Azure and Silero are constructed only in `agent.py`;
   Claude's summarization is only in `call_summary.py`.

Protocols are used once, where they solve a real problem: `ContactState` in `lead_service.py` lets the rules
accept the on-screen contact without importing `contact_confirmation.py` (which imports LiveKit).

## 5. How to add a new business service

1. Create `agent/src/<name>_service.py`. Import `backend_config` for the address and key, never `os.getenv`.
2. Put the rules in a small class whose collaborators arrive through `__init__`. No LiveKit imports.
3. Return text that tells Claude what to say, starting with a clear result word as the others do (`SAVED` or
   `NOT SAVED`, `BOOKED` or `NOT BOOKED`), and never pass raw backend text on.
4. In `agent.py`, build it in `Assistant.__init__` and add a thin `@function_tool` that calls it. Add the tool's
   behaviour to `prompts.py`.
5. Add the module to `LIVEKIT_FREE` in `agent/tests/test_architecture_boundaries.py` and write a test like
   `agent/tests/test_booking_flow.py` (fake collaborators, replaced backend call).
6. New data or rules belong in the **backend** (router → service → db), with an Alembic migration if the schema changes.

## 6. How to add a new AI provider

| Part | Where | Change |
|---|---|---|
| Speech recognition | `build_stt()` in `agent.py`, recognition fields in `languages.py` | Swap the plugin; keep `update_options` working for the language switch (`Assistant._apply_language`) |
| Voice | the `azure.TTS(...)` call in `my_agent`, voices in `languages.py` | Same, for the TTS plugin |
| Conversation model | `llm=` in `Assistant.__init__` | Swap the plugin |
| Call summary | `summarize()` in `call_summary.py` | Replace the request; keep returning a validated `CallSummary` |

Tests that check the pipeline (`agent/tests/test_lead_capture_tool.py::test_the_voice_pipeline_is_untouched`)
name the approved models on purpose: update them in the same change, with approval.

## 7. How to test services independently

```bash
cd agent && uv run --group dev pytest tests/test_lead_service.py tests/test_booking_flow.py
```

- A service test builds the class with fakes (`FakeContact`, `FakeTracker`) and replaces the backend call with
  `monkeypatch.setattr(lead_service, "post_lead", fake)`. No LiveKit, no network, no Docker.
- Patch a dependency in the module where it **lives** (`booking_service.post_booking`, `knowledge_client.CAN_ARRANGE_DEMO`),
  not in `agent`: the names in `agent.py` that tests only read are re-exported, patched ones are not.
- Backend services use the SQLite fixtures in `backend/tests/conftest.py`; PostgreSQL-only behaviour uses
  `TEST_DATABASE_URL` (see `docs/testing.md`, `docs/ci.md`).
- Boundary tests: `agent/tests/test_architecture_boundaries.py`, `backend/tests/test_architecture_boundaries.py`.

## 8. Important decisions

| Decision | Reason |
|---|---|
| Keep the backend as the only owner of business data | It already was, and it keeps the voice worker small and free of database code |
| Flat modules in `agent/src`, not a deep package tree | The entrypoint is `uv run src/agent.py`, deployed as is; the company's `full-voice-agent` also uses flat, domain-named modules (`booking_api.py`, `knowledge_base.py`, `handover.py`, `dashboard_client.py`) |
| Pure move, not a rewrite | The system prompt, tool schemas and descriptions, language data and every backend request are byte-for-byte what they were |
| Rules in classes with injected collaborators, not an abstract "provider" framework | It solves the real problem (testing without LiveKit) with no unused abstraction |
| One configuration module | Mirrors the company portal's `lib/env.ts`: one place for secrets and addresses, read when needed, never logged |
| `agent.py` re-exports names that tests read | Existing callers keep working; patched names must be patched where they live, so a stale patch fails loudly |
| No schema change, no migration, no API change | Phase 2 is a code-structure change only |

## 9. Known limits

Remaining technical debt: `agent.py` is still about 850 lines because the
LiveKit session wiring and the tools live there; `contact_confirmation.py` and `human_transfer.py` mix
rules with LiveKit RPC; backend routers `calls.py`, `admin.py` and `portal.py` still contain queries that
belong in services; `routers/leads.py` is imported by other routers for shared dependencies.
