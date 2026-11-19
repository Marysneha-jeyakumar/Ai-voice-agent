"""Phase 3: employee resolution notes, human assistance in call history, derived durations, cleanup visibility."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app import call_timeline, transfers
from app.db.models import HumanTransferRequest
from sqlalchemy import select, update
from test_transfers import HEADERS, accepted, ask, connected, employee, finish, join, new_call, online, post, rows


@pytest.fixture(autouse=True)
def support_is_open(monkeypatch):
    """Human support hours depend on the developer's .env; these tests are about other behaviour."""
    monkeypatch.setattr(transfers, "support_open", lambda now: True)


def put_resolution(client, transfer, emp, **body):
    return client.put(
        f"/api/transfers/{transfer}/resolution",
        json={"employee_id": emp, "status": "resolved", **body},
        headers=HEADERS,
    )


def call_detail(client, call):
    return client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]


def human_call(client, name="emp-h"):
    """A finished human conversation: (employee, call, transfer)."""

    emp, call, transfer = accepted(client, name)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    finish(client, transfer, emp)
    return emp, call, transfer


def patch_transfers(sqlite_factory, **values):
    with sqlite_factory() as session:
        session.execute(update(HumanTransferRequest).values(**values))
        session.commit()


# ---- employee resolution notes ---------------------------------------------------------------------------------------------


def test_the_assigned_employee_saves_notes_after_the_call_ended_and_it_records_who_and_when(client, sqlite_factory):
    emp, call, transfer = human_call(client)

    response = put_resolution(client, transfer, emp, status="follow_up_required", summary="Wants technical details.", next_action="Send the integration guide.")

    assert response.status_code == 200 and response.json()["resolution_status"] == "follow_up_required"
    saved = rows(sqlite_factory, HumanTransferRequest)[0]
    assert (saved.resolution_summary, saved.resolution_next_action) == ("Wants technical details.", "Send the integration guide.")
    assert str(saved.resolution_by) == emp and saved.resolution_at is not None


def test_repeated_saves_update_the_same_record(client, sqlite_factory):
    emp, call, transfer = human_call(client)

    put_resolution(client, transfer, emp, summary="First draft.")
    put_resolution(client, transfer, emp, status="resolved", summary="Final note.", next_action="")

    saved = rows(sqlite_factory, HumanTransferRequest)
    assert len(saved) == 1 and saved[0].resolution_summary == "Final note." and saved[0].resolution_next_action is None


def test_notes_are_optional_and_ending_the_call_never_needed_them(client, sqlite_factory):
    emp, call, transfer = human_call(client)

    assert rows(sqlite_factory, HumanTransferRequest)[0].resolution_status is None
    assert call_detail(client, call)["status"] == "completed"


def test_another_employee_a_stranger_or_a_missing_key_cannot_save_notes(client):
    emp, call, transfer = human_call(client)
    other = employee(client, "emp-other")

    assert put_resolution(client, transfer, other).status_code == 403
    assert put_resolution(client, transfer, str(uuid.uuid4())).status_code == 403
    assert client.put(f"/api/transfers/{transfer}/resolution", json={"employee_id": emp, "status": "resolved"}).status_code == 401


def test_notes_need_a_real_human_conversation(client):
    emp, call, transfer = accepted(client)  # accepted but never connected

    assert put_resolution(client, transfer, emp).json()["error"] == "no_human_call"


def test_a_failed_notes_request_changes_nothing_about_the_call_or_the_transfer(client, sqlite_factory):
    emp, call, transfer = human_call(client)
    before = (call_detail(client, call), rows(sqlite_factory, HumanTransferRequest)[0].status)
    other = employee(client, "emp-other")

    put_resolution(client, transfer, other)  # refused
    put_resolution(client, transfer, emp, status="bogus")  # invalid
    put_resolution(client, transfer, emp, summary="x" * 2001)  # too long

    after = (call_detail(client, call), rows(sqlite_factory, HumanTransferRequest)[0].status)
    assert after == before and rows(sqlite_factory, HumanTransferRequest)[0].resolution_status is None


def test_the_ai_summary_and_outcome_stay_exactly_as_they_were(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    client.patch(f"/api/calls/{call}", json={"outcome": "general_enquiry", "summary": "Asked about pricing.", "summary_status": "completed", "call_purpose": "Pricing"}, headers=HEADERS)
    finish(client, transfer, emp)
    before = call_detail(client, call)

    put_resolution(client, transfer, emp, status="unresolved", summary="Could not help.")

    after = call_detail(client, call)
    for field in ("outcome", "summary", "call_purpose", "status", "ended_at", "customer_id", "appointment_id"):
        assert after[field] == before[field], field
    assert after["human"]["attempts"][0]["resolution_status"] == "unresolved"  # separate from the AI outcome


# ---- call history ------------------------------------------------------------------------------------------------------------


def test_an_ai_only_call_is_shown_as_ai_only(client):
    call = new_call(client)

    detail = call_detail(client, call)

    assert (detail["handling_type"], detail["human_requested"], detail["human"]) == ("ai_only", False, None)


def test_a_connected_human_call_is_ai_plus_human_with_the_authoritative_transfer_data(client):
    emp, call, transfer = human_call(client)

    detail = call_detail(client, call)

    assert detail["handling_type"] == "ai_human" and detail["human_requested"] is True
    attempt = detail["human"]["attempts"][0]
    assert attempt["status"] == "completed" and attempt["reason"] and attempt["assigned_employee_name"] == "emp-h"
    assert all(attempt[k] for k in ("requested_at", "accepted_at", "connected_at", "ended_at"))
    assert detail["call_reference"].startswith("CALL-")  # the original reference is kept


def test_a_failed_or_cancelled_transfer_is_not_labelled_as_human_participation(client):
    emp, call, transfer = accepted(client)
    post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})

    detail = call_detail(client, call)

    assert detail["human_requested"] is True and detail["handling_type"] == "ai_only"
    assert detail["human"]["attempts"][0]["status"] == "cancelled"
    never = new_call(client)
    ask(client, never)  # nobody available: an unavailable attempt
    assert call_detail(client, never)["handling_type"] == "ai_only"


def test_several_attempts_stay_one_call_row_and_one_history_entry(client):
    emp, call, first = accepted(client)
    post(client, f"/api/transfers/{first}/cancel", {"call_id": call})
    online(client, emp)
    second = ask(client, call).json()["transfer"]["transfer_id"]
    client.post(f"/api/transfers/{second}/accept", json={"employee_id": emp}, headers=HEADERS)
    join(client, second, emp)
    connected(client, second, emp)

    listing = client.get("/api/calls", headers=HEADERS).json()
    detail = call_detail(client, call)

    assert listing["total"] == 1 and listing["items"][0]["handling_type"] == "ai_human"
    assert [a["status"] for a in detail["human"]["attempts"]] == ["cancelled", "connected"]


def test_anonymous_registered_and_failed_calls_stay_in_the_list_and_filters_still_work(client):
    human_call(client)
    new_call(client)
    new_call(client, language="ta")

    everything = client.get("/api/calls", headers=HEADERS).json()
    tamil = client.get("/api/calls", params={"language": "ta"}, headers=HEADERS).json()
    page = client.get("/api/calls", params={"limit": 1, "offset": 1}, headers=HEADERS).json()

    assert everything["total"] == 3 and tamil["total"] == 1 and len(page["items"]) == 1
    assert {i["handling_type"] for i in everything["items"]} == {"ai_only", "ai_human"}


def test_the_enquiry_detail_shows_the_related_transfer_and_call_reference(client):
    emp, call, transfer = accepted(client)
    post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})
    lead = post(client, "/api/leads/capture", {
        "full_name": "Nimal Perera", "email": "nimal@example.com", "preferred_language": "en", "contact_consent": True,
        "follow_up_requested": True, "enquiry_type": "follow_up_request", "idempotency_key": str(uuid.uuid4()),
    }).json()
    client.patch(f"/api/calls/{call}", json={"customer_id": lead["customer_id"], "lead_id": lead["lead_id"]}, headers=HEADERS)

    detail = client.get(f"/api/admin/leads/{lead['lead_id']}", headers=HEADERS).json()["lead"]

    assert detail["follow_up_requested"] is True
    assert detail["human_transfer"]["status"] == "cancelled" and detail["human_transfer"]["call_reference"].startswith("CALL-")


# ---- durations ---------------------------------------------------------------------------------------------------------------

T0 = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def transfer(**kw):
    base = dict(requested_at=at(120), accepted_at=at(140), connected_at=at(150), ended_at=at(395), status="completed")
    return SimpleNamespace(**{**base, **kw})


def call(duration=395, started=at(0)):
    return SimpleNamespace(started_at=started, duration_seconds=duration)


def test_the_example_call_totals_6_minutes_35_and_the_human_intervals_are_inside_it():
    result = call_timeline.durations(call(395), [transfer()])

    assert result["total_seconds"] == 395  # 6 min 35 s, taken from the call record, not summed
    assert result["time_to_human_seconds"] == 150 and result["transfer_wait_seconds"] == 30
    assert result["employee_connection_seconds"] == 10 and result["human_conversation_seconds"] == 245


def test_the_timeline_segments_do_not_overlap_and_add_up_to_the_span_they_cover():
    result = call_timeline.durations(call(395), [transfer()])

    segments = result["timeline"]
    assert [s["seconds"] for s in segments] == [120, 30, 245]  # alone, waiting (assistant still responding), human
    assert sum(s["seconds"] for s in segments) == 395  # the same as the total: nothing counted twice


def test_calls_without_a_connected_human_have_no_human_durations():
    for attempts in ([], [transfer(connected_at=None, status="cancelled")], [transfer(connected_at=None, status="timed_out", accepted_at=None)]):
        result = call_timeline.durations(call(), attempts)
        assert result["total_seconds"] == 395
        assert all(result[k] is None for k in ("time_to_human_seconds", "transfer_wait_seconds", "employee_connection_seconds", "human_conversation_seconds"))
        assert result["timeline"] == []


def test_missing_or_impossible_timestamps_give_none_never_negative_numbers():
    in_progress = call_timeline.durations(call(duration=None), [transfer(ended_at=None)])
    assert in_progress["total_seconds"] is None and in_progress["human_conversation_seconds"] is None
    assert in_progress["timeline"][-1:] != [{"label": "Team member conversation", "seconds": 0}]

    backwards = call_timeline.durations(call(), [transfer(connected_at=at(100), requested_at=at(120))])
    assert backwards["transfer_wait_seconds"] is None  # connected before requested: unknown, not -20
    assert call_timeline.seconds_between(None, at(5)) is None and call_timeline.seconds_between(at(5), at(1)) is None


def test_with_several_attempts_the_one_that_connected_is_used():
    attempts = [transfer(connected_at=None, status="cancelled", requested_at=at(30)), transfer()]

    result = call_timeline.durations(call(), attempts)

    assert result["transfer_wait_seconds"] == 30 and result["human_conversation_seconds"] == 245


def test_naive_database_times_are_treated_as_utc():
    naive = transfer(connected_at=at(150).replace(tzinfo=None), requested_at=at(120).replace(tzinfo=None))

    assert call_timeline.durations(call(), [naive])["transfer_wait_seconds"] == 30


def test_the_api_returns_the_derived_durations_for_a_human_call(client):
    emp, call_id, transfer_id = human_call(client)

    durations = call_detail(client, call_id)["human"]["durations"]

    assert durations["total_seconds"] is not None and durations["human_conversation_seconds"] is not None
    assert all(v is None or v >= 0 for k, v in durations.items() if k != "timeline")


# ---- cleanup visibility ------------------------------------------------------------------------------------------------------


def test_pending_and_abandoned_cleanup_show_small_neutral_messages_and_completed_shows_nothing(client, sqlite_factory):
    emp, call_id, transfer_id = human_call(client)
    shown = {}
    for state, error in (("none", None), ("completed", None), ("pending", "employee: RemoveParticipant: LiveKit could not be reached."), ("abandoned", "room: DeleteRoom: LiveKit refused the request (HTTP 500).")):
        patch_transfers(sqlite_factory, cleanup_status=state, cleanup_error=error, cleanup_remaining="employee,room", cleanup_attempts=7)
        shown[state] = call_detail(client, call_id)["human"]["attempts"][0]["cleanup_notice"]

    assert shown == {"none": None, "completed": None, "pending": "Call cleanup pending.", "abandoned": "Call cleanup requires technical attention."}


def test_no_infrastructure_detail_is_ever_in_the_response(client, sqlite_factory):
    emp, call_id, transfer_id = human_call(client)
    patch_transfers(sqlite_factory, cleanup_status="abandoned", cleanup_error="room: DeleteRoom: LiveKit refused the request (HTTP 500).", cleanup_remaining="room", cleanup_attempts=200)

    text = client.get(f"/api/calls/{call_id}", headers=HEADERS).text.lower()

    for forbidden in ("cleanup_error", "cleanup_remaining", "cleanup_attempts", "livekit", "http 500", "deleteroom", "token", "secret"):
        assert forbidden not in text, forbidden


def test_call_details_need_the_server_key_so_customers_and_guests_cannot_reach_them(client):
    emp, call_id, transfer_id = human_call(client)

    assert client.get(f"/api/calls/{call_id}").status_code == 401
    assert client.get("/api/calls").status_code == 401


# ---- follow-up lead (the existing capture, reused) ---------------------------------------------------------------------------


def test_a_follow_up_request_reuses_the_existing_customer_and_leaves_a_booked_appointment_alone(client, sqlite_factory):
    from app.db.models import Appointment, Customer
    from test_notifications import make_appointment

    make_appointment(sqlite_factory)  # a customer with a confirmed demonstration (phone +94771234567)
    emp, call, transfer = accepted(client)
    post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})
    with sqlite_factory() as session:
        before = [(a.id, a.status, a.start_at, a.meet_url) for a in session.scalars(select(Appointment))]
        customers = len(list(session.scalars(select(Customer))))

    lead = post(client, "/api/leads/capture", {
        "full_name": "Nimal Perera", "phone": "+94771234567", "preferred_language": "en", "contact_consent": True,
        "follow_up_requested": True, "enquiry_type": "follow_up_request",
        "enquiry_notes": "Asked for a team member (pricing). Preferred follow-up: telephone.", "idempotency_key": str(uuid.uuid4()),
    })

    assert lead.status_code == 201 and lead.json()["lead_status"] == "follow_up_required"
    with sqlite_factory() as session:
        assert [(a.id, a.status, a.start_at, a.meet_url) for a in session.scalars(select(Appointment))] == before
        assert len(list(session.scalars(select(Customer)))) == customers  # matched by phone: no duplicate customer


def test_repeating_the_same_follow_up_request_does_not_duplicate_the_lead(client, sqlite_factory):
    from app.db.models import Lead

    body = {
        "full_name": "Maya Silva", "email": "maya@example.com", "preferred_language": "en", "contact_consent": True,
        "follow_up_requested": True, "enquiry_type": "follow_up_request", "idempotency_key": str(uuid.uuid4()),
    }

    first, again = post(client, "/api/leads/capture", body), post(client, "/api/leads/capture", body)

    assert first.status_code == 201 and again.status_code == 200
    with sqlite_factory() as session:
        assert len(list(session.scalars(select(Lead)))) == 1
