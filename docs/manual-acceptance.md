# Manual acceptance checklist (all outstanding tests)

Nothing here is marked as passed. Tick a box only after you have performed the test and checked the result.
Automated tests use mocked providers and prove mechanics only; they do not replace any item below.

Set up once: `docker compose up -d`, `cd backend && uv run alembic upgrade head` (migrations up to 0011),
`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` in `backend/.env`, and for tests outside office hours
`HUMAN_SUPPORT_DAYS=Mon,Tue,Wed,Thu,Fri,Sat,Sun`, `HUMAN_SUPPORT_START=00:00`, `HUMAN_SUPPORT_END=23:59`.
Start with `powershell -ExecutionPolicy Bypass -File scripts/start-all.ps1` (close old backend/agent windows first).
Use Chrome Incognito for the customer and Edge for the employee, on the same local backend.

## Voice and language
- [ ] English speech recognition ("Book a demo", "I want to book a demonstration")
- [ ] Tamil speech recognition (a demo request in Tamil)
- [ ] Sinhala speech recognition (a demo request in Sinhala)
- [ ] Short utterances ("Yes", "No", "Tomorrow", "Ten o'clock")
- [ ] Natural interruptions and barge-in (full sentence and one word)
- [ ] Background noise and false interruptions (keyboard, cough: the assistant pauses then resumes)
- [ ] In-call language switching with the buttons (the change shows only after the assistant confirms)
- [ ] In-call language switching by spoken request ("please switch to Tamil", "please continue in English")
- [ ] Mixed-language conversation
- [ ] The missing assistant response investigation (run with `agent-diag.log`, check the `turn-diag` lines)
- [ ] Speaking during a protected booking or save (words are kept and answered afterwards)

## Appointment and email delivery
- [ ] A customer email different from the Google Calendar organizer
- [ ] First Google Calendar invitation delivered (check Spam)
- [ ] A second appointment invitation for the same customer
- [ ] Both internal employee notification emails received
- [ ] Correct Google Meet link in each invitation and on the website card
- [ ] Contact confirmation accuracy (email and phone on the card)
- [ ] Appointment and call history linking (same CALL reference, appointment shown in call details)

## Human transfer
- [ ] Successful browser-to-browser transfer
- [ ] Customer and employee audio in both directions
- [ ] The assistant stops listening and speaking after the handoff
- [ ] Employee mute and end-call controls
- [ ] Customer end-call control
- [ ] Customer cancellation while waiting and while connecting
- [ ] Employee decline
- [ ] No employee available
- [ ] Transfer timeout (nobody accepts for 60 s)
- [ ] Microphone permission denied by the employee (the assistant stays available)
- [ ] Employee connection failure
- [ ] Employee disconnection mid-call (the customer sees the call ended)
- [ ] Customer disconnection mid-call (the call is finalized)
- [ ] Concurrent acceptance by two employees (one wins, the other is told)
- [ ] Original call record preserved (same UUID, CALL reference, summary, outcome)
- [ ] Callback fallback offer in English, Tamil and Sinhala, after each failure case (no offer after a cancel or a successful handoff)
- [ ] Callback fallback with contact confirmation (email-only is called an email follow-up; a telephone callback needs a phone number); the enquiry shows the call reference, the request and "Needs follow-up"
- [ ] Declining the follow-up creates no customer or lead
- [ ] Employee resolution notes (only the employee who took the call can edit; saved after the call; AI summary and outcome unchanged)
- [ ] Accurate duration display (total, before a team member connected, waiting, employee connecting, conversation)
- [ ] Call History shows "AI + Human" only after a real connection, and "AI only (human requested)" otherwise

## LiveKit security (real LiveKit Cloud)
- [ ] The backend's Cloud room-API permissions work (no cleanup errors in the backend log with real credentials)
- [ ] Actual participant removal when a transfer ends
- [ ] Employee token revocation
- [ ] Reconnecting with an old employee token is refused
- [ ] A late employee join after cancellation is refused
- [ ] Customer token revoked after room closure
- [ ] Room deletion without an assistant being dispatched again
- [ ] Room-not-found revocation behaviour (does LiveKit still revoke a token when the room no longer exists?)
- [ ] Cleanup retries after a temporary provider failure (stop network, end a call, restore it, call any transfer API: cleanup completes)
- [ ] Protection of a newer transfer assignment (a delayed cleanup of an old transfer does not remove the same employee's new one)
- [ ] Cleanup indicator in call details shows "Call cleanup pending." / "requires technical attention." and nothing technical
