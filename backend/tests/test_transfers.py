"""Human transfer, phase 1: employee presence, transfer requests, atomic assignment.

The first half runs on in-memory SQLite (logic and API). The second half runs on the real PostgreSQL
test database (skipped unless it is reachable): row locks, the partial unique indexes and true
concurrency cannot be verified on SQLite or with mocks.
"""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app import transfers
from app.config import settings
from app.db.models import (
    CallRecord,
    EmployeePresence,
    HumanTransferDecline,
    HumanTransferRequest,
    User,
)
from app.errors import ApiError
from lead_helpers import AGENT_KEY
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

HEADERS = {"X-Agent-API-Key": AGENT_KEY}
REAL_SUPPORT_OPEN = transfers.support_open  # the autouse fixture below replaces it for most tests


# ---- helpers -----------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def support_is_open(monkeypatch):
    monkeypatch.setattr(transfers, "support_open", lambda now: True)


def post(client, path, body=None):
    return client.post(path, json=body or {}, headers=HEADERS)


def employee(client, sub="emp-1") -> str:
    response = client.post(
        "/api/users/sync",
        json={"google_sub": sub, "email": f"{sub}@staff.example.com", "name": sub},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()["user_id"]


def online(client, emp) -> dict:
    response = client.patch(
        "/api/employees/availability", json={"employee_id": emp, "availability": "available"}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    return response.json()["presence"]


def offline(client, emp):
    return client.patch(
        "/api/employees/availability", json={"employee_id": emp, "availability": "offline"}, headers=HEADERS
    )


def new_call(client, **extra) -> str:
    response = post(client, "/api/calls/start", {"session_id": f"call-{uuid.uuid4().hex[:10]}", **extra})
    assert response.status_code == 201, response.text
    return response.json()["call"]["id"]


def ask(client, call_id, *, key=None, reason="Customer wants to discuss custom pricing", summary=None):
    body = {"call_id": call_id, "reason": reason, "idempotency_key": key or str(uuid.uuid4())}
    if summary is not None:
        body["handoff_summary"] = summary
    return post(client, "/api/transfers/request", body)


def waiting(client, *employees):
    """An open request with the given employees online."""

    for emp in employees:
        online(client, emp)
    response = ask(client, new_call(client))
    assert response.status_code == 201 and response.json()["result"] == "requested", response.text
    return response.json()["transfer"]["transfer_id"]


def accept(client, transfer_id, emp):
    return post(client, f"/api/transfers/{transfer_id}/accept", {"employee_id": emp})


def decline(client, transfer_id, emp):
    return post(client, f"/api/transfers/{transfer_id}/decline", {"employee_id": emp})


def pending(client, emp):
    response = client.get("/api/transfers/pending", params={"employee_id": emp}, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def rows(sqlite_factory, model):
    with sqlite_factory() as session:
        return list(session.scalars(select(model)))


def age(sqlite_factory, model, **values):
    with sqlite_factory() as session:
        session.execute(update(model).values(**values))
        session.commit()


def expire(sqlite_factory):
    age(
        sqlite_factory,
        HumanTransferRequest,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
        requested_at=datetime.now(UTC) - timedelta(seconds=61),
    )


# ---- availability and heartbeat (tests 1 to 6) --------------------------------------------------------------------------


def test_an_employee_can_set_available_and_offline(client):
    emp = employee(client)

    assert online(client, emp)["status"] == "available"
    presence = offline(client, emp).json()["presence"]

    assert presence["availability"] == "offline" and presence["status"] == "offline"


def test_the_settings_are_the_approved_defaults(client):
    presence = online(client, employee(client))

    assert (presence["heartbeat_seconds"], presence["expiry_seconds"]) == (10, 30)
    assert settings.transfer_waiting_timeout_seconds == 60 and settings.transfer_connect_deadline_seconds == 60
    defaults = type(settings).model_fields  # the code's defaults, whatever is in a developer's .env
    assert defaults["human_support_timezone"].default == "Asia/Colombo"
    assert (defaults["human_support_start"].default, defaults["human_support_end"].default) == ("09:30", "17:30")
    assert defaults["human_support_days"].default is None  # working days are never assumed


def test_a_heartbeat_updates_presence_but_does_not_make_an_offline_employee_available(client, sqlite_factory):
    emp = employee(client)
    first = post(client, "/api/employees/heartbeat", {"employee_id": emp}).json()["presence"]

    assert first["status"] == "offline" and first["last_seen_at"] is not None  # chose nothing yet
    online(client, emp)
    age(sqlite_factory, EmployeePresence, last_seen_at=datetime.now(UTC) - timedelta(seconds=20))
    refreshed = post(client, "/api/employees/heartbeat", {"employee_id": emp}).json()["presence"]

    assert refreshed["status"] == "available"
    assert rows(sqlite_factory, EmployeePresence)[0].last_seen_at is not None


def test_a_stale_heartbeat_makes_an_available_employee_ineligible(client, sqlite_factory):
    emp = employee(client)
    online(client, emp)
    age(sqlite_factory, EmployeePresence, last_seen_at=datetime.now(UTC) - timedelta(seconds=45))

    assert pending(client, emp)["presence"]["status"] == "offline"
    assert ask(client, new_call(client)).json()["result"] == "no_employee_available"  # nobody is eligible


def test_only_a_real_account_may_be_an_employee_and_the_key_is_required(client):
    body = {"employee_id": str(uuid.uuid4()), "availability": "available"}

    assert client.patch("/api/employees/availability", json=body, headers=HEADERS).status_code == 403
    assert client.patch("/api/employees/availability", json=body).status_code == 401
    assert client.post("/api/employees/heartbeat", json={"employee_id": body["employee_id"]}).status_code == 401
    busy = {**body, "availability": "busy"}  # busy is never set by a caller
    assert client.patch("/api/employees/availability", json=busy, headers=HEADERS).status_code == 422
    extra = {**body, "role": "employee"}
    assert client.patch("/api/employees/availability", json=extra, headers=HEADERS).status_code == 422


def test_a_busy_employee_cannot_accept_another_transfer(client):
    emp = employee(client)
    first = waiting(client, emp)
    assert accept(client, first, emp).status_code == 200
    online(client, emp)

    second = ask(client, new_call(client)).json()

    assert second["result"] == "no_employee_available"  # the only employee is busy
    assert pending(client, emp)["presence"]["status"] == "busy"


# ---- requests (tests 7 to 14) ---------------------------------------------------------------------------------------------


def test_a_valid_call_creates_a_waiting_request_with_a_one_minute_deadline(client, sqlite_factory):
    emp = employee(client)
    online(client, emp)
    call = new_call(client)

    response = ask(client, call, summary="Interested in an AI voice agent for a hotel.")

    body = response.json()
    assert response.status_code == 201 and body["result"] == "requested"
    transfer = body["transfer"]
    assert transfer["status"] == "waiting" and transfer["call_id"] == call
    assert transfer["call_reference"].startswith("CALL-")
    assert transfer["handoff_summary"] == "Interested in an AI voice agent for a hotel."
    assert 55 <= transfer["seconds_remaining"] <= 60
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert saved.connected_at is None and saved.assigned_employee_id is None


def test_the_summary_may_be_empty_and_is_never_invented(client, sqlite_factory):
    online(client, employee(client))

    response = ask(client, new_call(client))

    assert response.json()["transfer"]["handoff_summary"] is None
    assert rows(sqlite_factory, HumanTransferRequest)[0].handoff_summary is None


def test_anonymous_and_registered_callers_can_ask_for_a_person(client):
    online(client, employee(client))
    user = employee(client, "customer-1")

    anonymous = ask(client, new_call(client))
    registered = ask(client, new_call(client, user_id=user))

    assert anonymous.json()["result"] == "requested" and registered.status_code == 201


def test_repeating_the_same_request_is_the_same_transfer(client, sqlite_factory):
    online(client, employee(client))
    call, key = new_call(client), str(uuid.uuid4())

    first = ask(client, call, key=key)
    again = ask(client, call, key=key)
    other_key = ask(client, call)  # a different key for a call that already has one active

    assert first.status_code == 201 and again.status_code == 200 and other_key.status_code == 200
    ids = {r.json()["transfer"]["transfer_id"] for r in (first, again, other_key)}
    assert len(ids) == 1 and other_key.json()["result"] == "already_requested"
    assert len(rows(sqlite_factory, HumanTransferRequest)) == 1


def test_a_request_with_nobody_available_is_saved_once_and_retries_do_not_duplicate_it(client, sqlite_factory):
    call, key = new_call(client), str(uuid.uuid4())

    first = ask(client, call, key=key)
    retry = ask(client, call, key=key)

    assert first.status_code == 201 and first.json()["result"] == "no_employee_available"
    assert first.json()["transfer"]["status"] == "unavailable"
    assert retry.status_code == 200 and retry.json()["result"] == "no_employee_available"
    assert len(rows(sqlite_factory, HumanTransferRequest)) == 1
    online(client, employee(client))  # an unavailable attempt does not block a later, new request
    assert ask(client, call).json()["result"] == "requested"


def test_outside_support_hours_is_its_own_result(client, monkeypatch):
    monkeypatch.setattr(transfers, "support_open", lambda now: False)
    emp = employee(client)
    online(client, emp)

    response = ask(client, new_call(client))

    assert response.status_code == 201 and response.json()["result"] == "outside_support_hours"
    assert response.json()["transfer"]["failure_reason"] == "outside_support_hours"
    assert pending(client, emp)["incoming"] == []


def test_the_support_schedule_needs_configured_days_and_uses_the_business_timezone(monkeypatch):
    monday_10 = datetime(2026, 11, 23, 4, 30, tzinfo=UTC)  # 10:00 in Asia/Colombo (UTC+5:30)
    sunday_10 = datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
    monday_18_30 = datetime(2026, 11, 23, 13, 0, tzinfo=UTC)

    for name, value in (("human_support_start", "09:30"), ("human_support_end", "17:30"), ("human_support_timezone", "Asia/Colombo")):
        monkeypatch.setattr(settings, name, value)  # independent of a developer's .env
    monkeypatch.setattr(settings, "human_support_days", None)
    assert REAL_SUPPORT_OPEN(monday_10) is False  # days are never assumed
    monkeypatch.setattr(settings, "human_support_days", "Mon,Tue,Wed,Thu,Fri")
    assert REAL_SUPPORT_OPEN(monday_10) is True
    assert REAL_SUPPORT_OPEN(sunday_10) is False and REAL_SUPPORT_OPEN(monday_18_30) is False
    monkeypatch.setattr(settings, "human_support_days", "Mon,Someday")
    assert REAL_SUPPORT_OPEN(monday_10) is False  # a typo closes it, never opens it
    # the local-testing configuration from the report: all day, every day
    monkeypatch.setattr(settings, "human_support_days", "Mon,Tue,Wed,Thu,Fri,Sat,Sun")
    monkeypatch.setattr(settings, "human_support_start", "00:00")
    monkeypatch.setattr(settings, "human_support_end", "23:59")
    assert REAL_SUPPORT_OPEN(sunday_10) and REAL_SUPPORT_OPEN(monday_18_30)


def test_invalid_unknown_or_finished_calls_are_refused(client):
    online(client, employee(client))

    assert ask(client, str(uuid.uuid4())).status_code == 404
    ended = new_call(client)
    client.patch(f"/api/calls/{ended}", json={"status": "completed"}, headers=HEADERS)
    assert ask(client, ended).status_code == 409
    assert post(client, "/api/transfers/request", {"call_id": ended, "reason": "x"}).status_code == 422  # key required
    blank = {"call_id": ended, "reason": "", "idempotency_key": str(uuid.uuid4())}
    assert post(client, "/api/transfers/request", blank).status_code == 422
    assert client.post("/api/transfers/request", json={}).status_code == 401


def test_a_request_never_changes_the_call_record(client, sqlite_factory):
    emp = employee(client)
    online(client, emp)
    call = new_call(client)
    before = client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]

    transfer = ask(client, call).json()["transfer"]["transfer_id"]
    accept(client, transfer, emp)

    after = client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]
    for field in ("status", "outcome", "call_reference", "customer_id", "lead_id", "appointment_id", "ended_at", "summary_status"):
        assert after[field] == before[field], field
    assert len(rows(sqlite_factory, CallRecord)) == 1  # no second call record


# ---- assignment (tests 15 to 23; true concurrency is in the PostgreSQL half) ----------------------------------------------


def test_an_available_employee_accepts_and_is_assigned_but_not_connected(client, sqlite_factory):
    emp = employee(client)
    transfer = waiting(client, emp)

    response = accept(client, transfer, emp)

    body = response.json()
    assert response.status_code == 200 and body["result"] == "accepted"
    assert body["transfer"]["status"] == "accepted" and body["transfer"]["accepted_at"]
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert saved.status == "accepted" and saved.connected_at is None  # accepted is not connected
    assert str(saved.assigned_employee_id) == emp and saved.connect_deadline_at is not None
    assert pending(client, emp)["active"]["transfer_id"] == transfer
    assert pending(client, emp)["presence"]["status"] == "busy"


def test_the_second_employee_is_told_it_was_already_accepted(client, sqlite_factory):
    first, second = employee(client, "emp-a"), employee(client, "emp-b")
    transfer = waiting(client, first, second)

    one = accept(client, transfer, first)
    two = accept(client, transfer, second)

    assert one.status_code == 200
    assert two.status_code == 409 and two.json()["error"] == "already_assigned"
    assert "already been accepted by another team member" in two.json()["message"]
    saved = rows(sqlite_factory, HumanTransferRequest)
    assert len(saved) == 1 and str(saved[0].assigned_employee_id) == first
    assert pending(client, second)["incoming"] == []  # it disappears for everyone else


def test_an_employee_cannot_hold_two_calls(client):
    emp, other = employee(client), employee(client, "emp-b")
    first = waiting(client, emp, other)
    second = ask(client, new_call(client)).json()["transfer"]["transfer_id"]

    assert accept(client, first, emp).status_code == 200
    online(client, emp)  # still busy: choosing Available does not release an assignment
    refused = accept(client, second, emp)

    assert refused.status_code == 409 and refused.json()["error"] == "employee_busy"
    assert accept(client, second, other).status_code == 200  # someone else can take it


def test_an_offline_employee_cannot_accept(client):
    emp, other = employee(client, "emp-a"), employee(client, "emp-b")
    transfer = waiting(client, emp)
    online(client, other)
    offline(client, other)

    refused = accept(client, transfer, other)

    assert refused.status_code == 409 and refused.json()["error"] == "employee_unavailable"


def test_a_stale_heartbeat_cannot_accept(client, sqlite_factory):
    emp = employee(client)
    transfer = waiting(client, emp)
    age(sqlite_factory, EmployeePresence, last_seen_at=datetime.now(UTC) - timedelta(seconds=60))

    assert accept(client, transfer, emp).json()["error"] == "employee_unavailable"


def test_an_expired_request_cannot_be_accepted_and_is_closed(client, sqlite_factory):
    emp = employee(client)
    transfer = waiting(client, emp)
    expire(sqlite_factory)

    refused = accept(client, transfer, emp)

    assert refused.status_code == 409 and refused.json()["error"] == "request_expired"
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert saved.status == "timed_out" and saved.failure_reason == "no_answer" and saved.ended_at is not None


def test_a_cancelled_request_cannot_be_accepted(client):
    emp = employee(client)
    online(client, emp)
    call = new_call(client)
    body = ask(client, call).json()["transfer"]

    cancelled = post(client, f"/api/transfers/{body['transfer_id']}/cancel", {"call_id": call})

    assert cancelled.json()["result"] == "cancelled"
    refused = accept(client, body["transfer_id"], emp)
    assert refused.status_code == 409 and refused.json()["error"] == "request_cancelled"
    assert pending(client, emp)["incoming"] == []


def test_a_repeated_accept_is_idempotent(client, sqlite_factory):
    emp = employee(client)
    transfer = waiting(client, emp)

    first, repeat = accept(client, transfer, emp), accept(client, transfer, emp)

    assert first.json()["result"] == "accepted"
    assert repeat.status_code == 200 and repeat.json()["result"] == "already_accepted"
    assert len(rows(sqlite_factory, HumanTransferRequest)) == 1


def test_cancelling_after_accepting_releases_the_employee_and_is_repeatable(client):
    emp = employee(client)
    call = new_call(client)
    online(client, emp)
    transfer = ask(client, call).json()["transfer"]["transfer_id"]
    accept(client, transfer, emp)

    first = post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})
    again = post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})

    assert (first.json()["result"], again.json()["result"]) == ("cancelled", "already_cancelled")
    assert pending(client, emp)["presence"]["status"] == "available"  # no longer busy
    assert accept(client, transfer, emp).json()["error"] == "request_cancelled"


def test_only_the_calls_own_agent_can_cancel_its_transfer(client):
    emp = employee(client)
    online(client, emp)
    call = new_call(client)
    transfer = ask(client, call).json()["transfer"]["transfer_id"]

    wrong = post(client, f"/api/transfers/{transfer}/cancel", {"call_id": new_call(client)})

    assert wrong.status_code == 404
    assert client.post(f"/api/transfers/{transfer}/cancel", json={"call_id": call}).status_code == 401


# ---- declines and expiry (tests 24 to 28) -------------------------------------------------------------------------------------------


def test_one_declining_does_not_cancel_it_for_everyone_else(client):
    a, b = employee(client, "emp-a"), employee(client, "emp-b")
    transfer = waiting(client, a, b)

    declined = decline(client, transfer, a)

    assert declined.status_code == 200 and declined.json()["result"] == "declined"
    assert pending(client, a)["incoming"] == []  # never shown to A again
    assert [t["transfer_id"] for t in pending(client, b)["incoming"]] == [transfer]
    assert pending(client, a)["presence"]["status"] == "available"  # A stays available
    assert accept(client, transfer, b).status_code == 200


def test_a_declined_request_does_not_reappear_and_a_repeat_decline_is_harmless(client, sqlite_factory):
    a, b = employee(client, "emp-a"), employee(client, "emp-b")
    transfer = waiting(client, a, b)

    decline(client, transfer, a)
    assert decline(client, transfer, a).status_code == 200  # a repeat
    for _ in range(3):
        assert pending(client, a)["incoming"] == []

    assert len(rows(sqlite_factory, HumanTransferDecline)) == 1


def test_when_every_eligible_employee_has_declined_the_request_closes_early(client, sqlite_factory):
    a, b = employee(client, "emp-a"), employee(client, "emp-b")
    transfer = waiting(client, a, b)

    first = decline(client, transfer, a)
    second = decline(client, transfer, b)

    assert first.json()["result"] == "declined" and second.json()["result"] == "closed_all_declined"
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert saved.status == "unavailable" and saved.failure_reason == "all_declined"
    assert accept(client, transfer, a).json()["error"] == "request_expired"


def test_an_employee_who_went_offline_does_not_keep_a_request_open(client):
    a, b = employee(client, "emp-a"), employee(client, "emp-b")
    transfer = waiting(client, a, b)
    offline(client, b)

    assert decline(client, transfer, a).json()["result"] == "closed_all_declined"


def test_expired_requests_are_not_in_the_pending_list(client, sqlite_factory):
    emp = employee(client)
    waiting(client, emp)
    assert len(pending(client, emp)["incoming"]) == 1
    expire(sqlite_factory)

    assert pending(client, emp)["incoming"] == []


def test_an_accepted_request_that_never_connects_releases_the_employee(client, sqlite_factory):
    emp = employee(client)
    transfer = waiting(client, emp)
    accept(client, transfer, emp)
    assert pending(client, emp)["presence"]["status"] == "busy"
    age(sqlite_factory, HumanTransferRequest, connect_deadline_at=datetime.now(UTC) - timedelta(seconds=1))

    after = pending(client, emp)

    assert after["presence"]["status"] == "available" and after["active"] is None
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert saved.status == "failed" and saved.failure_reason == "not_connected_in_time"
    second = ask(client, new_call(client)).json()["transfer"]["transfer_id"]
    assert accept(client, second, emp).status_code == 200  # free to take another call


# ---- privacy and authorization ------------------------------------------------------------------------------------------------------


def test_the_incoming_card_has_no_phone_email_or_account_and_names_only_a_linked_customer(client):
    emp = employee(client)
    online(client, emp)
    lead = post(client, "/api/leads/capture", {
        "full_name": "Nimal Perera", "email": "nimal@private.example.com", "phone": "+94771234567",
        "preferred_language": "en", "contact_consent": True, "interested_service": "ai_voice_agents",
        "idempotency_key": str(uuid.uuid4()),
    }).json()
    account = employee(client, "account-holder")
    linked = new_call(client, user_id=account, language="ta")
    client.patch(f"/api/calls/{linked}", json={"customer_id": lead["customer_id"], "lead_id": lead["lead_id"]}, headers=HEADERS)
    ask(client, linked, summary="Wants a Tamil voice agent.")

    cards = pending(client, emp)["incoming"]

    card = cards[0]
    assert card["caller_name"] == "Nimal Perera" and card["language"] == "ta"
    assert card["interested_service"] == "ai_voice_agents"
    text_form = str(cards).lower()
    for private in ("nimal@private", "+94771234567", "account-holder", "staff.example.com"):
        assert private not in text_form
    assert card["call_id"] is None  # the call's UUID is never sent to employees


def test_an_anonymous_caller_has_no_name(client):
    emp = employee(client)
    online(client, emp)
    ask(client, new_call(client))

    assert pending(client, emp)["incoming"][0]["caller_name"] is None


def test_every_route_needs_the_agent_key(client):
    some = str(uuid.uuid4())
    for method, path in (
        ("PATCH", "/api/employees/availability"),
        ("POST", "/api/employees/heartbeat"),
        ("POST", "/api/transfers/request"),
        ("GET", "/api/transfers/pending"),
        ("GET", f"/api/transfers/{some}"),
        ("POST", f"/api/transfers/{some}/accept"),
        ("POST", f"/api/transfers/{some}/decline"),
        ("POST", f"/api/transfers/{some}/cancel"),
    ):
        assert client.request(method, path).status_code == 401, (method, path)


def test_only_a_real_account_can_act_as_an_employee_on_transfers(client):
    transfer = waiting(client, employee(client))
    stranger = str(uuid.uuid4())

    assert accept(client, transfer, stranger).status_code == 403
    assert decline(client, transfer, stranger).status_code == 403
    assert client.get("/api/transfers/pending", params={"employee_id": stranger}, headers=HEADERS).status_code == 403


def test_an_accepted_transfer_is_visible_only_to_its_employee_and_the_calls_agent(client):
    a, b = employee(client, "emp-a"), employee(client, "emp-b")
    online(client, b)
    call = new_call(client)
    online(client, a)
    transfer = ask(client, call).json()["transfer"]["transfer_id"]
    accept(client, transfer, a)

    mine = client.get(f"/api/transfers/{transfer}", params={"employee_id": a}, headers=HEADERS)
    theirs = client.get(f"/api/transfers/{transfer}", params={"employee_id": b}, headers=HEADERS)
    agent = client.get(f"/api/transfers/{transfer}", params={"call_id": call}, headers=HEADERS)
    wrong_call = client.get(f"/api/transfers/{transfer}", params={"call_id": new_call(client)}, headers=HEADERS)
    neither = client.get(f"/api/transfers/{transfer}", headers=HEADERS)

    assert mine.status_code == 200 and agent.status_code == 200 and agent.json()["transfer"]["call_id"] == call
    assert theirs.status_code == 404 and wrong_call.status_code == 404 and neither.status_code == 422


# =====================================================================================================================
# PostgreSQL: real row locks, partial unique indexes and true concurrency
# =====================================================================================================================


@pytest.fixture
def pg(lead_pg_factory):
    with lead_pg_factory() as session:
        session.execute(
            text(
                "TRUNCATE human_transfer_declines, human_transfer_requests, employee_presence, "
                "call_records, users CASCADE"
            )
        )
        session.commit()
    return lead_pg_factory


def make_user(factory, name) -> uuid.UUID:
    with factory() as session:
        user = User(google_sub=name, email=f"{name}@staff.example.com", name=name)
        session.add(user)
        session.commit()
        return user.id


def make_call(factory) -> uuid.UUID:
    with factory() as session:
        call = CallRecord(session_id=f"call-{uuid.uuid4().hex[:10]}", started_at=datetime.now(UTC), status="in_progress")
        session.add(call)
        session.commit()
        return call.id


def go_online(factory, employee_id):
    with factory() as session:
        transfers.set_availability(session, employee_id, "available")


def open_request(factory, call_id=None) -> uuid.UUID:
    with factory() as session:
        outcome = transfers.request_transfer(
            session,
            call_id=call_id or make_call(factory),
            reason="Pricing question",
            handoff_summary=None,
            idempotency_key=uuid.uuid4(),
        )
        assert outcome.result == "requested", outcome.result
        return outcome.transfer.id


def race(jobs):
    """Run callables at the same instant on separate sessions; return their results or exceptions."""

    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def run(index, job):
        barrier.wait()
        try:
            results[index] = job()
        except Exception as error:  # ApiError is an expected loser; anything else is checked by callers
            results[index] = error

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def accepting(factory, transfer_id, employee_id):
    def job():
        with factory() as session:
            return transfers.accept(session, transfer_id, employee_id)

    return job


def count_assigned(session, employee_id):
    return session.scalar(
        select(func.count())
        .select_from(HumanTransferRequest)
        .where(
            HumanTransferRequest.assigned_employee_id == employee_id,
            HumanTransferRequest.status.in_(["accepted", "connecting", "connected"]),
        )
    )


def test_postgresql_two_employees_accepting_the_same_request_gives_exactly_one_assignment(pg):
    people = [make_user(pg, f"emp-{i}") for i in range(6)]
    for emp in people:
        go_online(pg, emp)

    for _ in range(5):  # repeated: a race that passes once proves little
        transfer = open_request(pg)
        results = race([accepting(pg, transfer, emp) for emp in people])

        winners = [r for r in results if isinstance(r, transfers.AcceptOutcome)]
        losers = [r for r in results if isinstance(r, ApiError)]
        assert len(winners) == 1 and len(losers) == 5, results
        assert all(e.code == "already_assigned" for e in losers)
        with pg() as session:
            row = session.get(HumanTransferRequest, transfer)
            assert row.status == "accepted" and row.assigned_employee_id is not None
            row.status, row.ended_at = "cancelled", datetime.now(UTC)  # free the winner for the next round
            session.commit()


def test_postgresql_one_employee_accepting_two_calls_at_once_gets_only_one(pg):
    emp, other = make_user(pg, "emp-a"), make_user(pg, "emp-b")
    go_online(pg, emp)
    go_online(pg, other)
    first, second = open_request(pg), open_request(pg)

    results = race([accepting(pg, first, emp), accepting(pg, second, emp)])

    assert sum(isinstance(r, transfers.AcceptOutcome) for r in results) == 1, results
    errors = [r for r in results if isinstance(r, ApiError)]
    assert len(errors) == 1 and errors[0].code == "employee_busy"
    with pg() as session:
        assert count_assigned(session, emp) == 1


def test_postgresql_cancel_and_accept_at_once_never_leave_an_inconsistent_state(pg):
    emp = make_user(pg, "emp-a")
    go_online(pg, emp)

    for _ in range(8):
        call = make_call(pg)
        transfer = open_request(pg, call)

        def cancelling(call=call, transfer=transfer):
            with pg() as session:
                return transfers.cancel(session, transfer, call)

        results = race([accepting(pg, transfer, emp), cancelling])

        assert all(isinstance(r, (transfers.AcceptOutcome, transfers.CancelOutcome, ApiError)) for r in results), results
        with pg() as session:
            row = session.get(HumanTransferRequest, transfer)
            assert row.status in ("cancelled", "accepted")
            assert count_assigned(session, emp) <= 1
            if row.status == "cancelled":
                assert count_assigned(session, emp) == 0  # a cancelled call never keeps an employee busy
            row.status, row.ended_at = "cancelled", datetime.now(UTC)
            session.commit()


def test_postgresql_simultaneous_requests_for_one_call_make_one_active_transfer(pg):
    go_online(pg, make_user(pg, "emp-a"))
    call = make_call(pg)

    def asking():
        with pg() as session:
            return transfers.request_transfer(
                session, call_id=call, reason="Pricing", handoff_summary=None, idempotency_key=uuid.uuid4()
            )

    results = race([asking for _ in range(6)])

    assert all(isinstance(r, transfers.RequestOutcome) for r in results), results
    assert sum(r.created for r in results) == 1  # exactly one request was created
    with pg() as session:
        active = session.scalar(
            select(func.count())
            .select_from(HumanTransferRequest)
            .where(HumanTransferRequest.call_id == call, HumanTransferRequest.status.in_(["waiting", "accepted"]))
        )
        assert active == 1


def test_postgresql_the_same_request_key_at_once_is_one_row_even_when_unavailable(pg):
    call = make_call(pg)  # nobody is online: every attempt is "unavailable"
    key = uuid.uuid4()

    def asking():
        with pg() as session:
            return transfers.request_transfer(
                session, call_id=call, reason="Pricing", handoff_summary=None, idempotency_key=key
            )

    results = race([asking for _ in range(6)])

    assert all(isinstance(r, transfers.RequestOutcome) for r in results), results
    with pg() as session:
        assert session.scalar(select(func.count()).select_from(HumanTransferRequest)) == 1


def test_postgresql_the_database_itself_refuses_a_second_active_transfer_or_assignment(pg):
    emp = make_user(pg, "emp-a")
    call = make_call(pg)
    now = datetime.now(UTC)

    def row(**values):
        return HumanTransferRequest(
            idempotency_key=uuid.uuid4(), reason="x", requested_at=now, expires_at=now + timedelta(seconds=60), **values
        )

    with pg() as session:
        session.add(row(call_id=call, status="waiting"))
        session.commit()
        session.add(row(call_id=call, status="waiting"))
        with pytest.raises(IntegrityError):  # a second ACTIVE transfer for one call
            session.commit()
        session.rollback()
        session.add(row(call_id=call, status="timed_out"))  # a closed one is fine
        session.commit()

    one, two = make_call(pg), make_call(pg)
    with pg() as session:
        session.add(row(call_id=one, status="accepted", assigned_employee_id=emp))
        session.commit()
        session.add(row(call_id=two, status="accepted", assigned_employee_id=emp))
        with pytest.raises(IntegrityError):  # a second active ASSIGNMENT for one employee
            session.commit()
        session.rollback()
        session.add(row(call_id=two, status="accepted"))
        with pytest.raises(IntegrityError):  # an assignment needs an employee
            session.commit()


def test_postgresql_stale_assignments_release_the_employee(pg):
    emp = make_user(pg, "emp-a")
    go_online(pg, emp)
    transfer = open_request(pg)
    with pg() as session:
        transfers.accept(session, transfer, emp)
    later = datetime.now(UTC) + timedelta(seconds=settings.transfer_connect_deadline_seconds + 1)

    with pg() as session:
        before = transfers.presence_for(session, emp, later)
        transfers.sweep(session, later)
        after = transfers.presence_for(session, emp, later)

    assert before.status == "busy" and after.status == "offline"  # released (the old heartbeat is stale too)
    with pg() as session:
        assert session.get(HumanTransferRequest, transfer).status == "failed"


def test_postgresql_declines_close_a_request_only_when_nobody_eligible_is_left(pg):
    a, b = make_user(pg, "emp-a"), make_user(pg, "emp-b")
    go_online(pg, a)
    go_online(pg, b)
    transfer = open_request(pg)

    with pg() as session:
        first = transfers.decline(session, transfer, a)
    with pg() as session:
        second = transfers.decline(session, transfer, b)

    assert (first.result, second.result) == ("declined", "closed_all_declined")


# =====================================================================================================================
# Phase 2: joining the customer's room, being connected, handoff-aware finalization
# =====================================================================================================================


def accepted(client, emp_name="emp-h"):
    """An accepted transfer: (employee id, call id, transfer id)."""

    emp = employee(client, emp_name)
    online(client, emp)
    call = new_call(client)
    transfer = ask(client, call).json()["transfer"]["transfer_id"]
    assert accept(client, transfer, emp).status_code == 200
    return emp, call, transfer


def join(client, transfer, emp):
    return post(client, f"/api/transfers/{transfer}/join", {"employee_id": emp})


def connected(client, transfer, emp):
    return post(client, f"/api/transfers/{transfer}/connected", {"employee_id": emp})


def finish(client, transfer, emp, reason="employee_ended"):
    return post(client, f"/api/transfers/{transfer}/complete", {"employee_id": emp, "reason": reason})


def call_of(client, call):
    return client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]


def test_the_assigned_employee_gets_the_customers_room_and_the_request_becomes_connecting(client, sqlite_factory):
    emp, call, transfer = accepted(client)

    response = join(client, transfer, emp)

    body = response.json()
    session_id = call_of(client, call)["session_id"]
    assert response.status_code == 200 and body["room"] == session_id
    assert body["customer_identity"] == "web-" + session_id.removeprefix("call-")
    assert 1 <= body["seconds_left"] <= 60 and body["transfer"]["status"] == "connecting"
    assert rows(sqlite_factory, HumanTransferRequest)[0].connected_at is None  # a token is not a connection


def test_only_the_assigned_employee_can_join(client):
    emp, call, transfer = accepted(client)
    other = employee(client, "emp-other")
    online(client, other)

    stranger = join(client, transfer, other)

    assert stranger.status_code == 403 and stranger.json()["error"] == "not_assigned"
    assert join(client, transfer, str(uuid.uuid4())).status_code == 403  # not even an account
    assert client.post(f"/api/transfers/{transfer}/join", json={"employee_id": emp}).status_code == 401


def test_a_waiting_request_cannot_be_joined_before_it_is_accepted(client):
    emp = employee(client)
    transfer = waiting(client, emp)

    assert join(client, transfer, emp).status_code == 409


def test_no_token_info_after_cancellation_or_expiry_or_a_finished_call(client, sqlite_factory):
    emp, call, transfer = accepted(client)
    post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})
    assert join(client, transfer, emp).json()["error"] == "request_cancelled"

    emp2, call2, transfer2 = accepted(client, "emp-two")
    age(sqlite_factory, HumanTransferRequest, connect_deadline_at=datetime.now(UTC) - timedelta(seconds=1))
    assert join(client, transfer2, emp2).status_code == 409  # released at its deadline

    emp3, call3, transfer3 = accepted(client, "emp-three")
    client.patch(f"/api/calls/{call3}", json={"status": "completed"}, headers=HEADERS)
    assert join(client, transfer3, emp3).status_code == 409  # the customer already left


def test_a_page_reload_can_join_again_while_connecting_but_not_after_connected(client):
    emp, call, transfer = accepted(client)
    assert join(client, transfer, emp).status_code == 200
    assert join(client, transfer, emp).status_code == 200  # re-join before connected
    assert connected(client, transfer, emp).status_code == 200

    assert join(client, transfer, emp).json()["error"] == "already_connected"


def test_connected_needs_joining_first_and_is_idempotent(client, sqlite_factory):
    emp, call, transfer = accepted(client)

    assert connected(client, transfer, emp).json()["error"] == "not_joined"  # accepting alone is not enough
    join(client, transfer, emp)
    first, again = connected(client, transfer, emp), connected(client, transfer, emp)

    assert first.json()["transfer"]["status"] == "connected" and again.status_code == 200
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert saved.connected_at is not None and saved.connect_deadline_at is None
    assert connected(client, transfer, str(uuid.uuid4())).status_code == 403


def test_delayed_requests_cannot_reopen_a_cancelled_or_completed_transfer(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})
    assert connected(client, transfer, emp).json()["error"] == "request_cancelled"
    assert join(client, transfer, emp).json()["error"] == "request_cancelled"

    emp2, call2, transfer2 = accepted(client, "emp-two")
    join(client, transfer2, emp2)
    connected(client, transfer2, emp2)
    finish(client, transfer2, emp2)
    assert join(client, transfer2, emp2).status_code == 409
    assert connected(client, transfer2, emp2).status_code == 409


def test_a_customer_can_cancel_while_the_employee_is_connecting_and_the_employee_is_released(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)

    cancelled = post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})

    assert cancelled.json()["result"] == "cancelled"
    assert pending(client, emp)["presence"]["status"] == "available" and pending(client, emp)["active"] is None


def test_a_connected_transfer_cannot_be_cancelled_by_the_ai_side(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)

    assert post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call}).status_code == 409


def test_the_ai_closing_its_session_does_not_finish_a_call_that_has_a_human_connected(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)

    response = client.patch(
        f"/api/calls/{call}",
        json={"status": "disconnected", "end_reason": "participant_disconnected", "summary": "Wanted pricing.",
              "summary_status": "completed", "call_purpose": "Pricing", "outcome": "general_enquiry"},
        headers=HEADERS,
    )

    kept = response.json()["call"]
    assert kept["status"] == "in_progress" and kept["ended_at"] is None  # the call goes on
    assert kept["summary"] == "Wanted pricing." and kept["outcome"] == "general_enquiry"  # the AI's work is kept
    again = client.patch(f"/api/calls/{call}", json={"status": "completed"}, headers=HEADERS).json()["call"]
    assert again["status"] == "in_progress"  # duplicate or racing finalization is ignored too


def test_ending_the_human_conversation_finishes_the_original_call_once(client, sqlite_factory):
    emp, call, transfer = accepted(client)
    before = call_of(client, call)
    join(client, transfer, emp)
    connected(client, transfer, emp)

    first = finish(client, transfer, emp)
    again = finish(client, transfer, emp)

    assert first.json()["result"] == "completed" and again.json()["result"] == "already_closed"
    done = call_of(client, call)
    assert done["status"] == "completed" and done["ended_at"] and done["duration_seconds"] is not None
    for field in ("id", "call_reference", "started_at", "customer_id", "lead_id", "appointment_id"):
        assert done[field] == before[field], field
    assert len(rows(sqlite_factory, CallRecord)) == 1
    assert pending(client, emp)["presence"]["status"] == "available"  # the employee is free again


def test_a_booked_calls_outcome_is_kept_when_the_human_call_ends(client, sqlite_factory):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    client.patch(f"/api/calls/{call}", json={"outcome": "follow_up_required", "summary_status": "skipped"}, headers=HEADERS)

    finish(client, transfer, emp, "customer_left")

    done = call_of(client, call)
    assert done["outcome"] == "follow_up_required"  # the business outcome is never replaced by "human"
    assert done["status"] == "disconnected" and done["end_reason"] == "participant_disconnected"


def test_an_employee_who_leaves_before_connecting_releases_without_ending_the_call(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)

    result = finish(client, transfer, emp)

    assert result.json()["result"] == "released" and result.json()["transfer"]["status"] == "failed"
    assert call_of(client, call)["status"] == "in_progress"  # the AI conversation is still available
    assert pending(client, emp)["presence"]["status"] == "available"


def test_the_call_ending_cancels_a_request_still_in_progress(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)

    client.patch(f"/api/calls/{call}", json={"status": "disconnected"}, headers=HEADERS)

    assert client.get(f"/api/transfers/{transfer}", params={"call_id": call}, headers=HEADERS).json()["transfer"]["status"] == "cancelled"
    assert pending(client, emp)["presence"]["status"] == "available"


def test_a_silent_employee_during_a_connected_call_is_reconciled_by_the_heartbeat_rule(client, sqlite_factory):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    age(sqlite_factory, EmployeePresence, last_seen_at=datetime.now(UTC) - timedelta(seconds=90))

    state = client.get(f"/api/transfers/{transfer}", params={"call_id": call}, headers=HEADERS).json()["transfer"]  # any API use sweeps

    assert state["status"] == "failed" and state["failure_reason"] == "employee_lost"
    done = call_of(client, call)
    assert done["status"] == "disconnected" and done["ended_at"]


def test_a_heartbeating_employee_keeps_a_long_human_call_open(client, sqlite_factory):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    age(sqlite_factory, EmployeePresence, last_seen_at=datetime.now(UTC) - timedelta(seconds=20))
    post(client, "/api/employees/heartbeat", {"employee_id": emp})

    state = client.get(f"/api/transfers/{transfer}", params={"call_id": call}, headers=HEADERS).json()["transfer"]

    assert state["status"] == "connected" and call_of(client, call)["status"] == "in_progress"


def test_the_agent_sees_which_employee_holds_the_transfer_but_employees_never_do(client):
    emp, call, transfer = accepted(client)

    agent = client.get(f"/api/transfers/{transfer}", params={"call_id": call}, headers=HEADERS).json()["transfer"]
    mine = client.get(f"/api/transfers/{transfer}", params={"employee_id": emp}, headers=HEADERS).json()["transfer"]

    assert agent["employee_id"] == emp and mine["employee_id"] is None and mine["call_id"] is None


def test_an_unknown_complete_reason_is_refused(client):
    emp, call, transfer = accepted(client)

    assert post(client, f"/api/transfers/{transfer}/complete", {"employee_id": emp, "reason": "bored"}).status_code == 422


# =====================================================================================================================
# PostgreSQL: Phase 2 operations racing each other (real row locks, real threads)
# =====================================================================================================================


def pg_connecting(pg):
    """(employee, call, transfer) with the employee accepted and joined (connecting)."""

    emp = make_user(pg, f"emp-{uuid.uuid4().hex[:6]}")
    go_online(pg, emp)
    call = make_call(pg)
    transfer = open_request(pg, call)
    with pg() as session:
        transfers.accept(session, transfer, emp)
    with pg() as session:
        transfers.join(session, transfer, emp)
    return emp, call, transfer


def pg_connected(pg):
    emp, call, transfer = pg_connecting(pg)
    with pg() as session:
        transfers.mark_connected(session, transfer, emp)
    return emp, call, transfer


def test_postgresql_join_versus_cancel_always_ends_cancelled_and_frees_the_employee(pg):
    for _ in range(8):
        emp = make_user(pg, f"emp-{uuid.uuid4().hex[:6]}")
        go_online(pg, emp)
        call = make_call(pg)
        transfer = open_request(pg, call)
        with pg() as session:
            transfers.accept(session, transfer, emp)

        def joining(transfer=transfer, emp=emp):
            with pg() as session:
                return transfers.join(session, transfer, emp)

        def cancelling(transfer=transfer, call=call):
            with pg() as session:
                return transfers.cancel(session, transfer, call)

        results = race([joining, cancelling])

        assert all(isinstance(r, (transfers.JoinInfo, transfers.CancelOutcome, ApiError)) for r in results), results
        with pg() as session:
            assert session.get(HumanTransferRequest, transfer).status == "cancelled"  # whichever ran first
            assert count_assigned(session, emp) == 0  # the employee is free, never stuck "connecting"


def test_postgresql_connected_versus_cancel_has_exactly_one_winner(pg):
    for _ in range(8):
        emp, call, transfer = pg_connecting(pg)

        def marking(transfer=transfer, emp=emp):
            with pg() as session:
                return transfers.mark_connected(session, transfer, emp)

        def cancelling(transfer=transfer, call=call):
            with pg() as session:
                return transfers.cancel(session, transfer, call)

        marked, cancelled = race([marking, cancelling])

        with pg() as session:
            status = session.get(HumanTransferRequest, transfer).status
        if isinstance(cancelled, transfers.CancelOutcome):  # cancel first: connecting is refused
            assert status == "cancelled" and isinstance(marked, ApiError)
        else:  # connected first: the cancel is refused, never both
            assert status == "connected" and isinstance(marked, HumanTransferRequest)
            assert isinstance(cancelled, ApiError) and cancelled.code == "not_cancellable"


def test_postgresql_two_concurrent_complete_requests_finish_the_call_once(pg):
    for _ in range(8):
        emp, call, transfer = pg_connected(pg)

        def completing(transfer=transfer, emp=emp):
            with pg() as session:
                return transfers.complete(session, transfer, emp, "employee_ended")

        results = race([completing, completing])

        assert all(isinstance(r, tuple) for r in results), results
        assert sorted(r[1] for r in results) == ["already_closed", "completed"]  # exactly one did the work
        with pg() as session:
            record = session.get(CallRecord, call)
            assert record.status == "completed" and record.ended_at is not None
            assert session.get(HumanTransferRequest, transfer).status == "completed"


def test_postgresql_ai_finalization_versus_mark_connected_never_ends_a_call_with_a_human_connected(pg, monkeypatch):
    import main
    from lead_helpers import make_client

    client = make_client(pg, monkeypatch)
    try:
        for _ in range(10):
            emp, call, transfer = pg_connecting(pg)

            def marking(transfer=transfer, emp=emp):
                with pg() as session:
                    return transfers.mark_connected(session, transfer, emp)

            def finalizing(call=call):
                return client.patch(f"/api/calls/{call}", json={"status": "disconnected"}, headers=HEADERS)

            race([marking, finalizing])

            with pg() as session:
                status = session.get(HumanTransferRequest, transfer).status
                call_status = session.get(CallRecord, call).status
            if status == "connected":
                assert call_status == "in_progress"  # the AI's finish was ignored: the human call goes on
            else:
                assert status == "cancelled" and call_status == "disconnected"  # the call ended first, consistently
            assert not (status == "connected" and call_status != "in_progress")
    finally:
        main.app.dependency_overrides.clear()


def test_postgresql_the_lost_call_sweep_cannot_overwrite_a_completed_transfer(pg):
    for _ in range(8):
        emp, call, transfer = pg_connected(pg)
        with pg() as session:  # the employee has been silent for a while
            session.execute(update(EmployeePresence).where(EmployeePresence.user_id == emp).values(last_seen_at=datetime.now(UTC) - timedelta(seconds=120)))
            session.commit()

        def sweeping():
            with pg() as session:
                transfers.sweep(session, datetime.now(UTC))

        def completing(transfer=transfer, emp=emp):
            with pg() as session:
                return transfers.complete(session, transfer, emp, "employee_ended")

        race([sweeping, completing])

        with pg() as session:
            transfer_row = session.get(HumanTransferRequest, transfer)
            record = session.get(CallRecord, call)
            assert record.ended_at is not None
            # the two agree: either the sweep closed it as lost, or the employee completed it, never a mix
            assert (transfer_row.status, record.status) in (("failed", "disconnected"), ("completed", "completed"))
            if transfer_row.status == "failed":
                assert transfer_row.failure_reason == "employee_lost"


def test_postgresql_concurrent_cleanup_passes_make_one_attempt_and_end_completed(pg, monkeypatch):
    """Several passes at once: one claims the row (a lease committed before the LiveKit call, SKIP LOCKED), the
    others find nothing due. The state ends consistent, with exactly one attempt and one removal."""

    import time as _time

    from app import livekit_admin, transfer_cleanup
    from pydantic import SecretStr

    emp, call, transfer = pg_connecting(pg)
    with pg() as session:
        transfers.cancel(session, transfer, call)  # closed; cleanup is off, so nothing is marked yet
    monkeypatch.setattr(settings, "livekit_url", "wss://example.livekit.cloud")
    monkeypatch.setattr(settings, "livekit_api_key", "key-for-tests")
    monkeypatch.setattr(settings, "livekit_api_secret", SecretStr("secret-for-tests-0123456789abcdef"))
    calls = []

    def slow_remove(room, identity):
        calls.append(identity)
        _time.sleep(0.3)  # long enough for every other pass to look

    monkeypatch.setattr(livekit_admin, "remove_participant", slow_remove)

    def cleaning():
        with pg() as session:
            return transfer_cleanup.reconcile(session, force=True)

    results = race([cleaning for _ in range(5)])

    assert all(isinstance(r, int) for r in results), results
    assert sum(results) == 1 and calls == [f"employee-{transfer}"]
    with pg() as session:
        row = session.get(HumanTransferRequest, transfer)
        assert (row.cleanup_status, row.cleanup_remaining, row.cleanup_attempts) == ("completed", None, 1)


def test_postgresql_cleanup_state_survives_a_new_session_and_a_failed_attempt_stays_pending(pg, monkeypatch):
    from app import livekit_admin, transfer_cleanup
    from pydantic import SecretStr

    emp, call, transfer = pg_connecting(pg)
    with pg() as session:
        transfers.cancel(session, transfer, call)
    monkeypatch.setattr(settings, "livekit_url", "wss://example.livekit.cloud")
    monkeypatch.setattr(settings, "livekit_api_key", "key-for-tests")
    monkeypatch.setattr(settings, "livekit_api_secret", SecretStr("secret-for-tests-0123456789abcdef"))

    def broken(room, identity):
        raise livekit_admin.LiveKitAdminError("RemoveParticipant: LiveKit could not be reached.")

    monkeypatch.setattr(livekit_admin, "remove_participant", broken)
    with pg() as session:
        transfer_cleanup.reconcile(session, force=True)

    with pg() as fresh:  # as after a restart: only the database remains
        row = fresh.get(HumanTransferRequest, transfer)
        assert (row.cleanup_status, row.cleanup_remaining, row.cleanup_attempts) == ("pending", "employee", 1)
        assert row.cleanup_next_attempt_at is not None and "could not be reached" in row.cleanup_error


def test_postgresql_resolution_notes_are_one_row_under_concurrent_saves_and_the_database_enforces_the_values(pg):
    emp, call, transfer = pg_connected(pg)
    with pg() as session:
        transfers.complete(session, transfer, emp, "employee_ended")

    def saving(index):
        def job():
            with pg() as session:
                return transfers.save_resolution(session, transfer, emp, "resolved", f"note {index}", None)

        return job

    results = race([saving(i) for i in range(6)])

    assert all(isinstance(r, HumanTransferRequest) for r in results), results
    with pg() as session:
        row = session.get(HumanTransferRequest, transfer)
        assert row.resolution_summary.startswith("note ") and row.resolution_by == emp and row.resolution_at is not None
        assert session.scalar(select(func.count()).select_from(HumanTransferRequest)) == 1
        assert session.get(CallRecord, call).status == "completed"  # the finished call is untouched

        row.resolution_status = "bogus"
        with pytest.raises(IntegrityError):  # the database refuses values outside the agreed list
            session.commit()
        session.rollback()
        row = session.get(HumanTransferRequest, transfer)
        row.resolution_summary = "x" * 2001
        with pytest.raises(IntegrityError):
            session.commit()


def test_postgresql_only_the_assigned_employee_can_save_notes(pg):
    emp, call, transfer = pg_connected(pg)
    other = make_user(pg, "emp-other")

    with pg() as session, pytest.raises(ApiError) as error:
        transfers.save_resolution(session, transfer, other, "resolved", "mine now", None)

    assert error.value.code == "not_assigned"
    with pg() as session:
        assert session.get(HumanTransferRequest, transfer).resolution_summary is None
