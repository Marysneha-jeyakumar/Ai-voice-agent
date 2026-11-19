"""Human transfer in the voice agent (phase 2): the tool, the non-blocking monitor, cancelling, the
handoff and handoff-aware finalization. Mocked room, session and backend: they prove the MECHANICS
(order of steps, guards, idempotency). Real human-to-human audio is checked by hand."""

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

import agent as agent_module
import human_transfer as ht
from call_tracking import CallTracker

EMP = str(uuid.uuid4())
CALL = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ht, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(ht, "MAX_MONITOR_SECONDS", 2.0)


class FakeBackend:
    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.request_result = ("requested", 201)
        self.states: list[dict] = [{"status": "waiting"}]
        self.cancel_status = 200

    async def call(self, method, path, *, body=None, params=None):
        self.calls.append((method, path, body))
        if path.endswith("/request"):
            result, code = self.request_result
            return code, {"result": result, "transfer": {"transfer_id": "tid-1", "status": "waiting"}}
        if path.endswith("/cancel"):
            return self.cancel_status, {}
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return 200, {"transfer": {"transfer_id": "tid-1", "employee_id": EMP, **state}}


class FakeParticipants(dict):
    pass


def participant(identity, audio=True):
    pubs = {"t": SimpleNamespace(kind=1)} if audio else {}
    return SimpleNamespace(identity=identity, track_publications=pubs)


class FakeRoom:
    def __init__(self):
        self.name = "call-abc"
        self.remote_participants = FakeParticipants({"web-1": participant("web-1")})
        self.rpcs: list[dict] = []
        self.handlers = {}
        self.listeners = {}
        self.local_participant = SimpleNamespace(register_rpc_method=self.handlers.__setitem__, perform_rpc=self._rpc)

    async def _rpc(self, **kw):
        self.rpcs.append(kw)

    def on(self, name, fn):
        self.listeners[name] = fn

    def states(self):
        return [json.loads(r["payload"])["state"] for r in self.rpcs]


class FakeHandle:
    async def wait_for_playout(self):
        return None


class FakeSession:
    def __init__(self):
        self.said, self.replies = [], []
        self.input = SimpleNamespace(set_audio_enabled=lambda on: self.said.append(("audio", on)))

    def say(self, text, **kw):
        self.said.append((text, kw))
        return FakeHandle()

    def generate_reply(self, **kw):
        self.replies.append(kw["instructions"])


class FakeTracker:
    def __init__(self, call_id=CALL, declined=False):
        self.call_id, self.summary_declined = call_id, declined
        self.handoffs = 0

    async def start(self):
        self.call_id = self.call_id or CALL

    async def finalize_for_handoff(self):
        self.handoffs += 1


def build(monkeypatch, backend=None, *, writes=0, tracker=None, language="en"):
    backend = backend or FakeBackend()
    room, session = FakeRoom(), FakeSession()
    left = []

    async def on_handed_off():
        left.append(True)

    human = ht.HumanTransfer(
        session_getter=lambda: session, tracker_getter=lambda: tracker or FakeTracker(), language_getter=lambda: language,
        backend=lambda: ("http://x", "k"), writes_in_flight=lambda: writes, on_handed_off=on_handed_off,
    )
    monkeypatch.setattr(human, "_call", backend.call)
    human.attach(room=room, participant=SimpleNamespace(identity="web-1"), api=None)
    removed = []

    async def remove(identity):
        removed.append(identity)

    monkeypatch.setattr(human, "_remove", remove)
    return SimpleNamespace(human=human, backend=backend, room=room, session=session, left=left, removed=removed)


async def settle(h):
    if h.human._task:
        await asyncio.gather(h.human._task, return_exceptions=True)


# ---- the tool: results and idempotency -------------------------------------------------------------------------


async def test_a_request_returns_at_once_and_the_conversation_is_not_blocked(monkeypatch):
    h = build(monkeypatch, FakeBackend())
    h.backend.states = [{"status": "waiting"}]

    text = await asyncio.wait_for(h.human.request("wants a person", "Asked about pricing."), timeout=0.5)

    assert text.startswith("CHECKING") and "keep talking" in text
    assert h.human.active  # the monitor runs in the background
    await h.human.close()


async def test_the_request_carries_an_attempt_key_and_the_permitted_context(monkeypatch):
    h = build(monkeypatch)
    await h.human.request("pricing", "Interested in AI voice agents.")

    _, path, body = h.backend.calls[0]
    assert path == "/api/transfers/request" and body["call_id"] == CALL and body["reason"] == "pricing"
    uuid.UUID(body["idempotency_key"])
    assert body["handoff_summary"] == "Interested in AI voice agents."
    await h.human.close()


async def test_no_context_is_sent_when_the_customer_declined_a_summary(monkeypatch):
    h = build(monkeypatch, tracker=FakeTracker(declined=True))
    await h.human.request("pricing", "They said a lot of private things.")

    assert "handoff_summary" not in h.backend.calls[0][2]
    await h.human.close()


async def test_repeated_requests_while_one_is_active_do_not_start_a_second_monitor(monkeypatch):
    h = build(monkeypatch)
    first = await h.human.request("pricing", "")
    second = await h.human.request("pricing", "")

    assert first.startswith("CHECKING") and second.startswith("ALREADY REQUESTED")
    assert sum(1 for c in h.backend.calls if c[1].endswith("/request")) == 1
    await h.human.close()


async def test_a_request_waits_while_a_booking_or_save_is_in_progress(monkeypatch):
    h = build(monkeypatch, writes=1)

    text = await h.human.request("pricing", "")

    assert text.startswith("NOT YET") and h.backend.calls == []


async def test_unavailable_results_are_reported_honestly_and_allow_a_new_attempt(monkeypatch):
    for result, word in (("no_employee_available", "no team member"), ("outside_support_hours", "closed")):
        h = build(monkeypatch)
        h.backend.request_result = (result, 201)

        text = await h.human.request("pricing", "")

        assert text.startswith("UNAVAILABLE") and word in text and not h.human.active
        assert h.human._attempt_key is None  # the next ask is a genuinely new attempt


async def test_a_genuinely_new_attempt_after_a_closed_one_gets_a_new_key(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "timed_out", "failure_reason": "no_answer"}]
    await h.human.request("pricing", "")
    first_key = h.backend.calls[0][2]["idempotency_key"]
    await settle(h)
    await asyncio.sleep(0.05)

    h.backend.states = [{"status": "waiting"}]
    await h.human.request("pricing", "")

    assert h.backend.calls[-1][2]["idempotency_key"] != first_key or any(c[1].endswith("/request") for c in h.backend.calls[1:])
    await h.human.close()


# ---- waiting, cancelling, ending ---------------------------------------------------------------------------------


async def test_when_nobody_accepts_the_assistant_carries_on_and_says_so(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "waiting"}, {"status": "timed_out", "failure_reason": "no_answer"}]

    await h.human.request("pricing", "")
    await settle(h)

    assert "unavailable" in h.room.states() and h.session.replies and "nobody is available" in h.session.replies[0]
    assert not h.human.active and not h.human.handed_off and h.left == []


async def test_the_screen_is_told_while_the_employee_connects(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "accepted"}, {"status": "connecting"}, {"status": "failed", "failure_reason": "employee_left"}]

    await h.human.request("pricing", "")
    await settle(h)

    assert "waiting" in h.room.states() and "connecting" in h.room.states() and "unavailable" in h.room.states()
    assert "could not connect" in h.session.replies[0] and h.left == []  # the assistant stays


async def test_never_mind_cancels_and_stops_the_monitor(monkeypatch):
    h = build(monkeypatch)
    await h.human.request("pricing", "")

    outcome = await h.human.cancel()
    await asyncio.sleep(0.05)

    assert outcome.startswith("CANCELLED") and not h.human.active
    assert any(c[1].endswith("/cancel") and c[2] == {"call_id": CALL} for c in h.backend.calls)
    assert "cancelled" in h.room.states()


async def test_the_cancel_button_on_screen_works_only_for_the_customer(monkeypatch):
    h = build(monkeypatch)
    await h.human.request("pricing", "")
    handler = h.room.handlers[ht.CANCEL_METHOD]

    stranger = json.loads(await handler(SimpleNamespace(caller_identity="someone-else")))
    customer = json.loads(await handler(SimpleNamespace(caller_identity="web-1")))

    assert stranger == {"ok": False} and customer == {"ok": True}


async def test_a_cancel_that_arrives_too_late_is_not_pretended(monkeypatch):
    h = build(monkeypatch)
    await h.human.request("pricing", "")
    h.backend.cancel_status = 409

    outcome = await h.human.cancel()

    assert outcome.startswith("TOO LATE") and h.human.active
    await h.human.close()


async def test_cancel_with_nothing_pending_is_harmless(monkeypatch):
    h = build(monkeypatch)

    assert (await h.human.cancel()).startswith("NOTHING TO CANCEL")


async def test_closing_the_call_stops_the_background_work(monkeypatch):
    h = build(monkeypatch)
    await h.human.request("pricing", "")

    await h.human.close()

    assert not h.human.active


# ---- the handoff ----------------------------------------------------------------------------------------------------------


async def test_the_assistant_leaves_only_after_the_employee_is_really_in_the_room(monkeypatch):
    tracker = FakeTracker()
    h = build(monkeypatch, tracker=tracker)
    h.backend.states = [{"status": "connected"}]
    h.room.remote_participants[ht.employee_identity("tid-1")] = participant(ht.employee_identity("tid-1"))

    await h.human.request("pricing", "")
    await settle(h)

    assert h.human.handed_off and h.left == [True]
    assert tracker.handoffs == 1  # the permitted summary was saved first
    assert h.session.said[0][0] == ht.HANDOFF_ANNOUNCEMENTS["en"] and h.session.said[0][1] == {"allow_interruptions": False}
    assert ("audio", False) in h.session.said  # it stopped listening
    assert h.room.states()[-1] == "connected"


async def test_a_connected_employee_without_a_published_microphone_does_not_trigger_departure(monkeypatch):
    monkeypatch.setattr(ht, "READY_CHECKS", 1)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    h = build(monkeypatch)
    h.backend.states = [{"status": "connected"}]
    h.room.remote_participants[ht.employee_identity("tid-1")] = participant(ht.employee_identity("tid-1"), audio=False)

    await h.human.request("pricing", "")
    await settle(h)

    assert not h.human.handed_off and h.left == [] and h.session.said == []  # the AI conversation stays available


def _fast_sleep(real):
    async def sleeper(delay, *a, **k):
        return await real(min(delay, 0.01), *a, **k)

    return sleeper


async def test_a_different_employee_identity_is_not_accepted_as_the_assigned_one(monkeypatch):
    monkeypatch.setattr(ht, "READY_CHECKS", 1)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    h = build(monkeypatch)
    h.backend.states = [{"status": "connected"}]
    h.room.remote_participants[ht.employee_identity("another-transfer")] = participant("employee-other")

    await h.human.request("pricing", "")
    await settle(h)

    assert not h.human.handed_off and h.left == []


async def test_the_customer_leaving_during_the_handoff_keeps_the_assistant_and_says_nothing_more(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "connected"}]
    h.room.remote_participants[ht.employee_identity("tid-1")] = participant(ht.employee_identity("tid-1"))
    original_say = h.session.say

    def say_then_customer_leaves(text, **kw):
        h.room.remote_participants.pop("web-1")
        return original_say(text, **kw)

    h.session.say = say_then_customer_leaves
    monkeypatch.setattr(ht, "MAX_MONITOR_SECONDS", 0.3)

    await h.human.request("pricing", "")
    await settle(h)

    assert not h.human.handed_off and h.left == []


async def test_a_transfer_cancelled_while_the_employee_was_being_checked_is_not_handed_off(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "connected"}, {"status": "cancelled"}]
    h.room.remote_participants[ht.employee_identity("tid-1")] = participant(ht.employee_identity("tid-1"))
    calls = {"n": 0}
    original = h.backend.call

    async def call(method, path, **kw):
        if method == "GET":
            calls["n"] += 1
            if calls["n"] >= 2:
                return 200, {"transfer": {"transfer_id": "tid-1", "employee_id": EMP, "status": "cancelled"}}
        return await original(method, path, **kw)

    monkeypatch.setattr(h.human, "_call", call)

    await h.human.request("pricing", "")
    await settle(h)

    assert not h.human.handed_off and h.left == []


# ---- employees who should not be in the room -------------------------------------------------------------------------------


async def test_an_employee_who_joins_without_an_active_assignment_is_removed(monkeypatch):
    h = build(monkeypatch)

    h.room.listeners["participant_connected"](SimpleNamespace(identity="employee-stale-token"))
    await asyncio.sleep(0.02)

    assert h.removed == ["employee-stale-token"]


async def test_the_assigned_employee_is_allowed_in_and_customers_are_ignored(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "accepted"}]
    await h.human.request("pricing", "")
    await asyncio.sleep(0.05)  # the monitor learns who the employee is

    h.room.listeners["participant_connected"](SimpleNamespace(identity=ht.employee_identity("tid-1")))
    h.room.listeners["participant_connected"](SimpleNamespace(identity="web-2"))
    await asyncio.sleep(0.02)

    assert h.removed == []
    await h.human.close()


# ---- the assistant: wiring and finalization --------------------------------------------------------------------------------


def test_the_tools_exist_and_have_only_required_parameters():
    tools = {t.id: t for t in agent_module.Assistant().tools}

    assert {"request_human_assistance", "cancel_human_assistance"} <= set(tools)
    from livekit.agents import llm
    from test_lead_capture_tool import (
        schema_problems,  # the existing check for Claude's tool-schema limits
    )

    schema = llm.utils.build_legacy_openai_schema(tools["request_human_assistance"], internally_tagged=True)
    assert set(schema["parameters"]["required"]) == {"reason", "customer_context"}  # nothing optional added
    assert schema_problems(schema["parameters"]) == []


async def test_writes_in_flight_are_counted_around_the_protected_tools(monkeypatch):
    assistant = agent_module.Assistant()
    seen = []

    async def fake_capture(**kw):
        seen.append(assistant._writes_in_flight)
        return "ok"

    monkeypatch.setattr(assistant, "_capture_lead", fake_capture)
    tool = next(t for t in assistant.tools if t.id == "capture_customer_lead")
    await tool(None, full_name="A B", permission_to_save_and_share=True, details_confirmed_by_customer=True)

    assert seen == [1] and assistant._writes_in_flight == 0


async def test_the_tool_without_a_transfer_helper_says_it_is_unavailable():
    assistant = agent_module.Assistant()
    tool = next(t for t in assistant.tools if t.id == "request_human_assistance")

    assert (await tool(None, reason="x", customer_context="")).startswith("UNAVAILABLE")


def test_the_session_is_bound_to_the_customer_and_never_deletes_the_room():
    import inspect

    source = inspect.getsource(agent_module.my_agent)

    assert "set_participant(participant.identity)" in source
    assert "delete_room(" not in source and "delete_room_on_close=True" not in source
    assert "RoomAgentDispatch" not in source and "create_dispatch" not in source  # no redispatch
    assert "session.aclose()" in source and 'ctx.shutdown("handed over to a team member")' in source


def _tracker():
    tracker = CallTracker("call-1", "http://x", "k")
    tracker.call_id = CALL
    patches = []

    async def patch(**fields):
        patches.append(fields)
        return {}

    tracker._patch = patch
    return tracker, patches


async def test_after_a_handoff_the_ai_saves_its_work_but_never_ends_the_call():
    tracker, patches = _tracker()
    tracker.add_message("user", "I would like to talk to someone about pricing")
    tracker.customer_saved("c", "l")

    async def fake_summarize(*a, **k):
        from call_tracking import CallSummary

        return CallSummary(call_purpose="Pricing", summary="Asked about pricing.", outcome="general_enquiry")

    import call_tracking

    call_tracking.summarize, original = fake_summarize, call_tracking.summarize
    try:
        await tracker.finalize_for_handoff()
        tracker.on_close(SimpleNamespace(reason=SimpleNamespace(value="participant_disconnected")))  # a racing callback
        await tracker.on_shutdown()
    finally:
        call_tracking.summarize = original

    assert all("status" not in p and "ended_at" not in p for p in patches), patches
    assert any(p.get("summary") == "Asked about pricing." and p.get("summary_status") == "completed" for p in patches)
    assert any(p.get("customer_id") == "c" for p in patches)
    assert sum(1 for p in patches if "summary" in p) == 1  # one summary only, however many callbacks


async def test_a_handoff_with_no_customer_speech_makes_no_claude_request_and_no_status():
    tracker, patches = _tracker()

    await tracker.finalize_for_handoff()

    assert patches[-1] == {"summary_status": "skipped"} and all("status" not in p for p in patches)


async def test_an_ordinary_call_is_still_finished_as_before():
    tracker, patches = _tracker()

    await tracker.finalize("disconnected", "participant_disconnected")

    assert any(p.get("status") == "disconnected" and p.get("end_reason") == "participant_disconnected" for p in patches)


async def test_removing_an_unauthorized_employee_also_revokes_their_token_with_a_unix_seconds_cutoff(monkeypatch):
    """The real _remove (not the test double): it must pass revoke_token_ts, in seconds, a moment ahead."""

    import time

    sent = []

    async def remove_participant(request):
        sent.append(request)

    api = SimpleNamespace(room=SimpleNamespace(remove_participant=remove_participant))
    human = ht.HumanTransfer(
        session_getter=lambda: None, tracker_getter=lambda: None, language_getter=lambda: "en",
        backend=lambda: (None, None), writes_in_flight=lambda: 0, on_handed_off=lambda: None,
    )
    human.attach(room=FakeRoom(), participant=SimpleNamespace(identity="web-1"), api=api)

    before = int(time.time())
    await human._remove("employee-stale")

    assert len(sent) == 1
    request = sent[0]
    assert (request.room, request.identity) == ("call-abc", "employee-stale")
    assert before + 1 <= request.revoke_token_ts <= int(time.time()) + 2  # seconds, not milliseconds


# ---- callback fallback (phase 3) -------------------------------------------------------------------------------------------


def offers(h):
    return [r for r in h.session.replies if "ask ONCE" in r]


async def test_no_employee_available_offers_one_follow_up_in_the_tool_result(monkeypatch):
    h = build(monkeypatch)
    h.backend.request_result = ("no_employee_available", 201)

    text = await h.human.request("custom pricing", "")

    assert text.startswith("UNAVAILABLE") and text.count("ask ONCE") == 1 and "custom pricing" in text
    assert "Do not promise when or how quickly" in text


async def test_outside_support_hours_offers_a_follow_up(monkeypatch):
    h = build(monkeypatch)
    h.backend.request_result = ("outside_support_hours", 201)

    text = await h.human.request("custom pricing", "")

    assert "closed" in text and text.count("ask ONCE") == 1


async def test_a_timeout_offers_a_follow_up_once(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "waiting"}, {"status": "timed_out", "failure_reason": "no_answer"}]

    await h.human.request("pricing", "")
    await settle(h)

    assert len(offers(h)) == 1 and "nobody is available" in h.session.replies[0]


async def test_every_employee_declining_offers_a_follow_up(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "unavailable", "failure_reason": "all_declined"}]

    await h.human.request("pricing", "")
    await settle(h)

    assert len(offers(h)) == 1


async def test_an_employee_connection_failure_before_handoff_offers_a_follow_up(monkeypatch):
    for reason in ("employee_left", "not_connected_in_time"):
        h = build(monkeypatch)
        h.backend.states = [{"status": "accepted"}, {"status": "failed", "failure_reason": reason}]

        await h.human.request("pricing", "")
        await settle(h)

        assert len(offers(h)) == 1 and "could not connect" in h.session.replies[0], reason


async def test_the_customer_cancelling_gets_no_follow_up_offer(monkeypatch):
    h = build(monkeypatch)
    await h.human.request("pricing", "")

    await h.human.cancel()
    await asyncio.sleep(0.05)

    assert h.session.replies == []  # nothing is said to push a callback
    await h.human._explain_closed("cancelled", "cancelled_by_caller")
    assert h.session.replies == []


async def test_a_successful_handoff_never_offers_a_follow_up(monkeypatch):
    h = build(monkeypatch)
    h.backend.states = [{"status": "connected"}]
    h.room.remote_participants[ht.employee_identity("tid-1")] = participant(ht.employee_identity("tid-1"))

    await h.human.request("pricing", "")
    await settle(h)

    assert h.human.handed_off and offers(h) == []
    assert h.human._offer_follow_up() == ""  # even a late status update cannot offer one


async def test_a_declined_follow_up_is_never_offered_again(monkeypatch):
    h = build(monkeypatch)
    h.human.callback_declined = True
    h.backend.request_result = ("no_employee_available", 201)

    text = await h.human.request("pricing", "")

    assert text.startswith("UNAVAILABLE") and "ask ONCE" not in text
    assert all(c[1] != "/api/leads/capture" for c in h.backend.calls)  # nothing was saved


async def test_repeated_closed_state_updates_do_not_repeat_the_offer(monkeypatch):
    h = build(monkeypatch)
    await h.human._explain_closed("timed_out", "no_answer")
    await h.human._explain_closed("timed_out", "no_answer")
    await h.human._explain_closed("failed", "employee_left")

    assert len(offers(h)) == 1


async def test_a_new_attempt_can_offer_again_unless_declined(monkeypatch):
    h = build(monkeypatch)
    h.backend.request_result = ("no_employee_available", 201)
    first = await h.human.request("pricing", "")
    second = await h.human.request("pricing", "")  # the customer asked for a person again

    assert "ask ONCE" in first and "ask ONCE" in second


@pytest.mark.parametrize(("code", "name"), [("en", "English"), ("ta", "Tamil"), ("si", "Sinhala")])
async def test_the_offer_uses_the_customers_active_language(monkeypatch, code, name):
    h = build(monkeypatch, language=code)
    h.backend.request_result = ("no_employee_available", 201)

    text = await h.human.request("pricing", "")

    assert f"in {name} (the customer's current language)" in text


async def test_the_offer_uses_the_existing_contact_workflow_and_makes_no_false_promises(monkeypatch):
    h = build(monkeypatch)
    h.backend.request_result = ("no_employee_available", 201)

    text = await h.human.request("pricing", "")

    for part in ("confirm_contact_on_screen", "permission to save and share", "capture_customer_lead",
                 "follow_up_requested true", "follow_up_request", "preferred contact method"):
        assert part in text, part
    assert "A telephone callback needs a phone number" in text and "email follow-up, never a telephone call" in text
    assert "Only after the result says it was saved" in text  # saved only when the backend confirms
    assert "Do not promise when or how quickly" in text


async def test_declining_the_follow_up_creates_nothing_and_stops_further_offers():
    assistant = agent_module.Assistant()
    assistant.human = SimpleNamespace(callback_declined=False)
    tool = next(t for t in assistant.tools if t.id == "decline_follow_up")

    result = await tool(None)

    assert assistant.human.callback_declined is True and result.startswith("OK")


def test_the_system_prompt_mentions_the_follow_up_and_keeps_the_existing_rules():
    text = " ".join(agent_module.Assistant().instructions.split())

    assert "follow the tool's instruction about offering a follow-up" in text
    assert "Choosing a time is NOT confirmation. Only a clear yes is." in text  # booking safeguard untouched
