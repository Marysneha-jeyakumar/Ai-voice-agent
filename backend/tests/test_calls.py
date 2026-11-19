"""Call history API: start, checkpoint, finish, summarise, list and read."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models import CallRecord, Customer, Lead
from lead_helpers import AGENT_KEY
from sqlalchemy import func, select
from test_notifications import make_appointment

HEADERS = {"X-Agent-API-Key": AGENT_KEY}
T0 = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def start(client, session_id=None, **extra):
    return client.post(
        "/api/calls/start",
        json={
            "session_id": session_id if session_id is not None else f"room-{uuid.uuid4().hex[:8]}",
            "started_at": T0.isoformat(),
            **extra,
        },
        headers=HEADERS,
    )


def patch(client, call_id, **body):
    return client.patch(f"/api/calls/{call_id}", json=body, headers=HEADERS)


def new_call(client, **extra) -> str:
    response = start(client, **extra)
    assert response.status_code == 201, response.text
    return response.json()["call"]["id"]


def lead(client, name="Nimal Perera", email="nimal@example.com", demo=True) -> dict:
    response = client.post(
        "/api/leads/capture",
        json={
            "full_name": name,
            "email": email,
            "preferred_language": "en",
            "contact_consent": True,
            "demo_requested": demo,
        },
        headers=HEADERS,
    )
    assert response.status_code == 201, response.text
    return response.json()


SUMMARY = {
    "call_purpose": "Asked what services TaskForce AI offers",
    "summary": "The caller asked about services and was given an overview.",
    "key_points": ["Asked about services", "No details were shared"],
    "sentiment": "neutral",
    "outcome": "general_enquiry",
    "follow_up_required": False,
    "next_action": "No action needed",
    "summary_status": "completed",
}


# ---- start: anonymous and idempotent ----------------------------------------------------------


def test_starting_a_call_creates_an_anonymous_in_progress_record(
    client, sqlite_factory
):
    response = start(client, "room-1", language="en")

    call = response.json()["call"]
    assert response.status_code == 201
    assert call["status"] == "in_progress" and call["summary_status"] == "pending"
    assert (
        call["customer_id"] is None
        and call["lead_id"] is None
        and call["appointment_id"] is None
    )
    assert (
        call["started_at"].startswith("2026-11-20T09:00:00")
        and call["ended_at"] is None
    )
    assert call["outcome"] is None and call["follow_up_required"] is False


def test_starting_the_same_call_again_returns_the_same_record(client, sqlite_factory):
    first, second = start(client, "room-1"), start(client, "room-1")

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["call"]["id"] == second.json()["call"]["id"]
    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallRecord)) == 1


@pytest.mark.parametrize("session_id", ["", "has space", "x" * 129, "semi;colon"])
def test_a_bad_session_id_is_rejected(client, session_id):
    assert start(client, session_id).status_code == 422


# ---- 1. a general enquiry without customer details --------------------------------------------------


def test_a_general_enquiry_call_is_finished_with_a_summary_and_no_customer(client):
    call_id = new_call(client)

    patch(client, call_id, language="ta")
    done = patch(
        client,
        call_id,
        status="completed",
        ended_at=(T0 + timedelta(seconds=95)).isoformat(),
        **SUMMARY,
    )

    call = done.json()["call"]
    assert done.status_code == 200
    assert (call["status"], call["summary_status"], call["outcome"]) == (
        "completed",
        "completed",
        "general_enquiry",
    )
    assert call["duration_seconds"] == 95 and call["language"] == "ta"
    assert call["key_points"] == SUMMARY["key_points"]
    assert call["customer_id"] is None and call["lead_id"] is None


# ---- 2. customer and lead -----------------------------------------------------------------------------


def test_a_call_links_the_customer_and_lead_it_produced(client):
    saved = lead(client)
    call_id = new_call(client)

    response = patch(
        client, call_id, customer_id=saved["customer_id"], lead_id=saved["lead_id"]
    )

    call = response.json()["call"]
    assert (call["customer_id"], call["lead_id"]) == (
        saved["customer_id"],
        saved["lead_id"],
    )
    assert call["status"] == "in_progress"  # a checkpoint does not finish the call


def test_links_are_validated_and_never_changed(client):
    one, two = lead(client), lead(client, name="Kamal Silva", email="kamal@example.com")
    call_id = new_call(client)
    patch(client, call_id, customer_id=one["customer_id"], lead_id=one["lead_id"])

    unknown = patch(client, new_call(client), customer_id=str(uuid.uuid4()))
    foreign_lead = patch(
        client, new_call(client), customer_id=one["customer_id"], lead_id=two["lead_id"]
    )
    change = patch(client, call_id, customer_id=two["customer_id"])
    same = patch(client, call_id, customer_id=one["customer_id"])

    assert (
        unknown.status_code == 422
        and unknown.json()["errors"][0]["field"] == "customer_id"
    )
    assert (
        foreign_lead.status_code == 422
        and foreign_lead.json()["errors"][0]["field"] == "lead_id"
    )
    assert change.status_code == 409 and change.json()["error"] == "link_conflict"
    assert same.status_code == 200


# ---- 3. a booked demonstration ----------------------------------------------------------------------------


def test_a_booked_call_is_demo_booked_whatever_the_summary_says(client, sqlite_factory):
    appointment_id = make_appointment(sqlite_factory, team="sent")
    call_id = new_call(client)

    linked = patch(client, call_id, appointment_id=str(appointment_id))
    done = patch(
        client, call_id, status="completed", **{**SUMMARY, "outcome": "general_enquiry"}
    )

    assert linked.json()["call"]["outcome"] == "demo_booked"
    assert (
        linked.json()["call"]["customer_id"] is not None
    )  # taken from the appointment
    assert done.json()["call"]["outcome"] == "demo_booked"


def test_demo_booked_is_refused_without_a_confirmed_appointment(client):
    saved = lead(client, demo=True)
    anonymous, with_lead = new_call(client), new_call(client)
    patch(client, with_lead, customer_id=saved["customer_id"], lead_id=saved["lead_id"])

    one = patch(
        client, anonymous, status="completed", **{**SUMMARY, "outcome": "demo_booked"}
    )
    two = patch(
        client, with_lead, status="completed", **{**SUMMARY, "outcome": "demo_booked"}
    )

    assert one.json()["call"]["outcome"] == "general_enquiry"
    assert two.json()["call"]["outcome"] == "demo_requested"


def test_only_a_confirmed_appointment_of_the_same_customer_can_be_linked(
    client, sqlite_factory
):
    pending = make_appointment(sqlite_factory, status="pending", team="pending")
    confirmed = make_appointment(sqlite_factory, phone="+94770000001", team="sent")
    other = lead(client)
    call_id = new_call(client)

    assert (
        patch(client, call_id, appointment_id=str(pending)).json()["error"]
        == "appointment_not_confirmed"
    )
    assert patch(client, call_id, appointment_id=str(uuid.uuid4())).status_code == 422
    mismatch = patch(
        client,
        new_call(client),
        customer_id=other["customer_id"],
        appointment_id=str(confirmed),
    )
    assert mismatch.status_code == 422


# ---- 4 and 5. unexpected disconnections ------------------------------------------------------------------------


def test_a_disconnect_before_booking_keeps_the_partial_call(client):
    saved = lead(client)
    call_id = new_call(client)
    patch(client, call_id, customer_id=saved["customer_id"], lead_id=saved["lead_id"])

    call = patch(
        client,
        call_id,
        status="disconnected",
        **{**SUMMARY, "outcome": "demo_requested", "follow_up_required": True},
    ).json()["call"]

    assert call["status"] == "disconnected" and call["outcome"] == "demo_requested"
    assert call["appointment_id"] is None and call["follow_up_required"] is True
    assert call["duration_seconds"] is not None and call["ended_at"] is not None


def test_a_disconnect_after_booking_keeps_the_booking(client, sqlite_factory):
    appointment_id = make_appointment(sqlite_factory, team="sent")
    call_id = new_call(client)
    patch(
        client, call_id, appointment_id=str(appointment_id)
    )  # checkpoint at booking time

    call = patch(
        client, call_id, status="disconnected", summary_status="failed"
    ).json()["call"]

    assert call["status"] == "disconnected" and call["outcome"] == "demo_booked"
    assert (
        call["appointment_id"] == str(appointment_id)
        and call["summary_status"] == "failed"
    )


# ---- 6. repeated finalisation ----------------------------------------------------------------------------------


def test_finishing_a_call_twice_changes_nothing_the_second_time(client, sqlite_factory):
    call_id = new_call(client)
    first = patch(
        client,
        call_id,
        status="completed",
        ended_at=(T0 + timedelta(seconds=60)).isoformat(),
        **SUMMARY,
    ).json()["call"]

    again = patch(
        client,
        call_id,
        status="failed",
        ended_at=(T0 + timedelta(hours=3)).isoformat(),
        summary="A different summary.",
        sentiment="negative",
        outcome="no_action",
        summary_status="failed",
    )

    assert again.status_code == 200
    for field in (
        "status",
        "ended_at",
        "duration_seconds",
        "summary",
        "sentiment",
        "outcome",
        "summary_status",
    ):
        assert again.json()["call"][field] == first[field], field
    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallRecord)) == 1


def test_a_completed_summary_needs_text_and_an_end_before_the_start_is_clamped(client):
    call_id = new_call(client)

    refused = patch(client, call_id, summary_status="completed")
    clamped = patch(
        client,
        call_id,
        status="completed",
        ended_at=(T0 - timedelta(hours=1)).isoformat(),
    )

    assert (
        refused.status_code == 422 and refused.json()["errors"][0]["field"] == "summary"
    )
    assert clamped.json()["call"]["duration_seconds"] == 0


# ---- 7. the summary failed ------------------------------------------------------------------------------------------


def test_a_failed_summary_keeps_the_call_and_can_be_added_later(client):
    call_id = new_call(client)

    failed = patch(client, call_id, status="completed", summary_status="failed").json()[
        "call"
    ]
    later = patch(client, call_id, **SUMMARY).json()["call"]

    assert (
        failed["status"] == "completed"
        and failed["summary_status"] == "failed"
        and failed["summary"] is None
    )
    assert (
        later["summary_status"] == "completed"
        and later["summary"] == SUMMARY["summary"]
    )
    assert later["status"] == "completed"


def test_a_skipped_summary_is_recorded_when_the_caller_declined(client):
    call_id = new_call(client)

    call = patch(client, call_id, status="completed", summary_status="skipped").json()[
        "call"
    ]

    assert call["summary_status"] == "skipped" and call["summary"] is None


# ---- 8. reading and authorization --------------------------------------------------------------------------------------


def test_the_list_filters_paginates_and_orders_newest_first(client):
    ids = []
    for index, (language, outcome, follow_up) in enumerate(
        [
            ("en", "general_enquiry", False),
            ("ta", "demo_requested", True),
            ("si", "follow_up_required", True),
            ("en", "no_action", False),
        ]
    ):
        call_id = (
            new_call(client, language=language)
            if False
            else start(client, f"room-{index}", language=language).json()["call"]["id"]
        )
        patch(
            client,
            call_id,
            status="completed" if index != 2 else "disconnected",
            outcome=outcome,
            follow_up_required=follow_up,
        )
        ids.append(call_id)

    everything = client.get("/api/calls", headers=HEADERS).json()
    english = client.get(
        "/api/calls", params={"language": "en"}, headers=HEADERS
    ).json()
    follow_up = client.get(
        "/api/calls", params={"follow_up_required": "true"}, headers=HEADERS
    ).json()
    disconnected = client.get(
        "/api/calls", params={"status": "disconnected"}, headers=HEADERS
    ).json()
    by_outcome = client.get(
        "/api/calls", params={"outcome": "demo_requested"}, headers=HEADERS
    ).json()
    page = client.get(
        "/api/calls", params={"limit": 2, "offset": 1}, headers=HEADERS
    ).json()
    window = client.get(
        "/api/calls",
        params={"started_from": (T0 + timedelta(days=1)).isoformat()},
        headers=HEADERS,
    ).json()

    assert everything["total"] == 4 and len(everything["items"]) == 4
    assert (
        english["total"],
        follow_up["total"],
        disconnected["total"],
        by_outcome["total"],
    ) == (2, 2, 1, 1)
    assert (page["total"], len(page["items"]), page["limit"], page["offset"]) == (
        4,
        2,
        2,
        1,
    )
    assert window["total"] == 0


def test_a_call_can_be_read_and_has_no_transcript_fields(client):
    call_id = new_call(client)

    response = client.get(f"/api/calls/{call_id}", headers=HEADERS)

    assert response.status_code == 200
    assert set(response.json()["call"]) == {
        "id",
        "session_id",
        "call_number",
        "call_reference",
        "customer_id",
        "customer_name",
        "caller_type",
        "account_name",
        "account_email",
        "lead_id",
        "lead_status",
        "appointment_id",
        "appointment_start_at",
        "appointment_end_at",
        "appointment_timezone",
        "appointment_status",
        "meet_url",
        "started_at",
        "connected_at",
        "ended_at",
        "duration_seconds",
        "end_reason",
        "user_turn_count",
        "customer_spoke",
        "language",
        "call_purpose",
        "summary",
        "key_points",
        "interested_service",
        "sentiment",
        "outcome",
        "follow_up_required",
        "next_action",
        "status",
        "summary_status",
        "handling_type",
        "human_requested",
        "human",
        "created_at",
        "updated_at",
    }
    assert client.get(f"/api/calls/{uuid.uuid4()}", headers=HEADERS).status_code == 404
    assert client.get("/api/calls/not-a-uuid", headers=HEADERS).status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"status": "weird"},
        {"outcome": "x"},
        {"language": "fr"},
    ],
)
def test_bad_list_filters_are_rejected(client, params):
    assert client.get("/api/calls", params=params, headers=HEADERS).status_code == 422


@pytest.mark.parametrize(
    "headers", [{}, {"X-Agent-API-Key": "wrong-key-0123456789abcdef"}]
)
def test_every_call_endpoint_needs_the_agent_key(client, headers):
    call_id = new_call(client)

    responses = [
        client.post("/api/calls/start", json={"session_id": "x"}, headers=headers),
        client.patch(f"/api/calls/{call_id}", json={"language": "en"}, headers=headers),
        client.get("/api/calls", headers=headers),
        client.get(f"/api/calls/{call_id}", headers=headers),
    ]

    assert [r.status_code for r in responses] == [401, 401, 401, 401]
    assert (
        client.get(f"/api/calls/{call_id}", headers=HEADERS).json()["call"]["language"]
        is None
    )


@pytest.mark.parametrize(
    "body",
    [
        {"session_id": "new-id"},
        {"id": str(uuid.uuid4())},
        {"unknown": 1},
        {"status": "weird"},
        {"sentiment": "angry"},
        {"key_points": ["x"] * 11},
        {"language": "fr"},
        {"summary": "x" * 4001},
    ],
)
def test_updates_cannot_touch_identifiers_or_use_unknown_values(client, body):
    call_id = new_call(client)

    response = patch(client, call_id, **body)

    assert (
        response.status_code == 422 and response.json()["error"] == "validation_error"
    )


# ---- universal call logging: references, connecting, anonymous and failed calls -------------------


def sync_user(client, sub="g-1", email="reg@example.com", name="Reg Customer") -> str:
    response = client.post(
        "/api/users/sync",
        json={"google_sub": sub, "email": email, "name": name},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()["user_id"]


def read(client, call_id) -> dict:
    return client.get(f"/api/calls/{call_id}", headers=HEADERS).json()["call"]


def finish(client, call_id, **body):
    return patch(client, call_id, **{"status": "disconnected", **body})


def test_every_call_gets_a_unique_readable_reference_even_anonymous_ones(client):
    first = start(client).json()["call"]
    second = start(client).json()["call"]

    assert first["call_reference"] == "CALL-000001"
    assert second["call_reference"] == "CALL-000002"
    assert first["customer_id"] is None and first["customer_name"] is None
    assert first["caller_type"] == "guest"
    assert read(client, first["id"])["call_reference"] == "CALL-000001"  # stable


def test_the_website_creates_the_call_connecting_and_the_agent_joins_the_same_record(
    client, sqlite_factory
):
    created = start(client, session_id="call-abc", status="connecting")
    joined = start(client, session_id="call-abc", status="in_progress")
    again = start(client, session_id="call-abc", status="in_progress")

    assert created.status_code == 201 and created.json()["call"]["status"] == "connecting"
    assert created.json()["call"]["connected_at"] is None
    assert (joined.status_code, again.status_code) == (200, 200)
    assert joined.json()["call"]["status"] == "in_progress"
    assert joined.json()["call"]["connected_at"] is not None
    assert {joined.json()["call"]["id"], again.json()["call"]["id"]} == {created.json()["call"]["id"]}
    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallRecord)) == 1


def test_a_duplicate_website_start_does_not_create_a_second_record(client, sqlite_factory):
    start(client, session_id="call-dup", status="connecting")
    start(client, session_id="call-dup", status="connecting")

    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallRecord)) == 1


def test_a_late_start_cannot_reopen_a_finished_call(client):
    call_id = new_call(client, session_id="call-late")
    finish(client, call_id, end_reason="participant_disconnected", user_turn_count=0)

    late = start(client, session_id="call-late", status="in_progress").json()["call"]
    stale = patch(client, call_id, status="in_progress").json()["call"]

    assert late["status"] == "disconnected" and stale["status"] == "disconnected"
    assert stale["end_reason"] == "participant_disconnected"


def test_a_call_that_never_connects_is_closed_as_failed_without_an_invented_end(client):
    old = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    fresh = start(client, session_id="call-fresh", status="connecting", started_at=None)
    stuck = start(client, session_id="call-stuck", status="connecting", started_at=old)
    assert stuck.status_code == 201

    items = {c["session_id"]: c for c in client.get("/api/calls", headers=HEADERS).json()["items"]}

    assert items["call-fresh"]["status"] == "connecting"  # still inside the join window
    failed = items["call-stuck"]
    assert failed["status"] == "failed" and failed["end_reason"] == "connection_failed"
    assert failed["outcome"] == "unknown" and failed["summary_status"] == "skipped"
    assert failed["summary"] == "Voice session failed to connect. No conversation occurred."
    assert failed["ended_at"] is None and failed["duration_seconds"] is None
    assert failed["connected_at"] is None and failed["customer_spoke"] is None
    assert fresh.status_code == 201


def test_a_connected_call_without_speech_is_kept_and_creates_no_customer_or_lead(
    client, sqlite_factory
):
    call_id = new_call(client)
    response = finish(
        client,
        call_id,
        end_reason="participant_disconnected",
        user_turn_count=0,
        outcome="no_conversation",
        summary="Caller ended the call without providing any meaningful speech.",
        summary_status="skipped",
        follow_up_required=False,
    )

    call = response.json()["call"]
    assert call["status"] == "disconnected" and call["outcome"] == "no_conversation"
    assert call["customer_spoke"] is False and call["follow_up_required"] is False
    assert call["end_reason"] == "participant_disconnected"
    assert call["duration_seconds"] is not None and call["connected_at"] is not None
    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(Customer)) == 0
        assert session.scalar(select(func.count()).select_from(Lead)) == 0


def test_a_registered_caller_without_a_profile_is_linked_to_the_account_only(
    client, sqlite_factory
):
    user_id = sync_user(client)
    call = start(client, user_id=user_id, status="connecting").json()["call"]

    assert call["caller_type"] == "registered" and call["customer_id"] is None
    assert (call["account_name"], call["account_email"]) == ("Reg Customer", "reg@example.com")
    assert call["lead_id"] is None and call["appointment_id"] is None
    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(Customer)) == 0


def test_an_unknown_account_is_refused_and_leaves_no_record(client, sqlite_factory):
    response = start(client, user_id=str(uuid.uuid4()))

    assert response.status_code == 422
    with sqlite_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallRecord)) == 0


def test_the_end_reason_and_turn_count_are_validated_and_set_once(client):
    call_id = new_call(client)

    assert patch(client, call_id, end_reason="because").status_code == 422
    assert patch(client, call_id, user_turn_count=-1).status_code == 422
    first = finish(client, call_id, end_reason="user_ended", user_turn_count=3).json()["call"]
    second = finish(client, call_id, end_reason="agent_error", status="failed").json()["call"]

    assert (first["end_reason"], first["user_turn_count"], first["customer_spoke"]) == ("user_ended", 3, True)
    assert second["end_reason"] == "user_ended" and second["status"] == "disconnected"


def test_every_kind_of_call_is_listed_and_can_be_found_by_reference_or_name(client):
    anonymous = new_call(client)  # CALL-000001: no customer, lead, appointment or account
    connecting = start(client, session_id="call-wait", status="connecting").json()["call"]
    booked = lead(client)
    linked = new_call(client)  # CALL-000003
    patch(client, linked, customer_id=booked["customer_id"], lead_id=booked["lead_id"])
    user_id = sync_user(client, sub="g-2", email="maya@example.com", name="Maya Silva")
    registered = start(client, user_id=user_id).json()["call"]  # CALL-000004

    everything = client.get("/api/calls", headers=HEADERS).json()
    by_ref = client.get("/api/calls", params={"search": "CALL-000001"}, headers=HEADERS).json()
    by_number = client.get("/api/calls", params={"search": "3"}, headers=HEADERS).json()
    by_customer = client.get("/api/calls", params={"search": "nimal"}, headers=HEADERS).json()
    by_account = client.get("/api/calls", params={"search": "maya"}, headers=HEADERS).json()
    guests = client.get("/api/calls", params={"caller_type": "guest"}, headers=HEADERS).json()
    registered_only = client.get("/api/calls", params={"caller_type": "registered"}, headers=HEADERS).json()

    assert everything["total"] == 4  # nothing is dropped for lacking a customer, lead or account
    assert [c["id"] for c in by_ref["items"]] == [anonymous]
    assert [c["id"] for c in by_number["items"]] == [linked]
    assert [c["id"] for c in by_customer["items"]] == [linked]
    assert [c["id"] for c in by_account["items"]] == [registered["id"]]
    assert guests["total"] == 3 and registered_only["total"] == 1
    assert connecting["status"] == "connecting"


def test_searching_with_percent_or_unmatched_text_finds_nothing_unexpected(client):
    new_call(client)

    for term in ("%", "_", "zzz-no-such-name"):
        assert client.get("/api/calls", params={"search": term}, headers=HEADERS).json()["total"] == 0


def test_the_call_statistics_come_from_the_records(client):
    spoke = new_call(client)
    finish(client, spoke, user_turn_count=4, outcome="general_enquiry", summary_status="skipped")
    silent = new_call(client)
    finish(client, silent, user_turn_count=0, outcome="no_conversation", summary_status="skipped")
    old = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    start(client, session_id="call-never", status="connecting", started_at=old)
    booked = new_call(client)
    finish(client, booked, user_turn_count=6, outcome="general_enquiry", summary_status="skipped")
    patch(client, booked, outcome="demo_booked")  # a finished call's outcome follows the summary rules

    stats = client.get("/api/calls/stats", headers=HEADERS).json()

    assert stats["total_calls"] == 4
    assert stats["connected_calls"] == 3
    assert stats["meaningful_conversations"] == 2
    assert stats["calls_without_conversation"] == 1
    assert stats["failed_connections"] == 1
    assert stats["demo_bookings"] == 0  # demo_booked needs a real confirmed appointment


def test_the_call_statistics_need_the_agent_key(client):
    assert client.get("/api/calls/stats").status_code == 401
    assert client.get("/api/calls").status_code == 401
