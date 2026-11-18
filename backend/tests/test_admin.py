"""Employee dashboard data, lead status and notes, website users and the customer portal."""

import uuid

import pytest
from app.db.models import Appointment, Lead
from lead_helpers import AGENT_KEY
from sqlalchemy import select
from test_notifications import make_appointment

HEADERS = {"X-Agent-API-Key": AGENT_KEY}


def capture(
    client,
    name="Nimal Perera",
    email="nimal@example.com",
    notes="Wants a hotel agent.",
    demo=True,
    **extra,
):
    response = client.post(
        "/api/leads/capture",
        json={
            "full_name": name,
            "email": email,
            "preferred_language": "si",
            "contact_consent": True,
            "demo_requested": demo,
            "enquiry_notes": notes,
            "interested_service": "ai_voice_agents",
            **extra,
        },
        headers=HEADERS,
    )
    assert response.status_code == 201, response.text
    return response.json()


def get(client, path, **params):
    return client.get(path, params=params, headers=HEADERS)


def update(client, lead_id, **body):
    return client.patch(f"/api/admin/leads/{lead_id}", json=body, headers=HEADERS)


# ---- statistics from real rows --------------------------------------------------------------


def test_statistics_come_from_the_real_records(client, sqlite_factory):
    first = capture(client)
    capture(
        client, email="nimal@example.com", notes="Second enquiry"
    )  # same customer, new lead
    other = capture(client, name="Kamal Silva", email="kamal@example.com", demo=False)
    update(client, other["lead_id"], status="follow_up")
    make_appointment(sqlite_factory, phone="+94770000009", team="sent")

    data = get(client, "/api/admin/stats").json()

    assert data["total_customers"] == 3  # Nimal, Kamal and the appointment's customer
    assert (
        data["pending_enquiries"] == 2
    )  # the two Nimal leads (the booked one is not pending)
    assert data["confirmed_demonstrations"] == 1
    assert data["needs_follow_up"] == 1
    assert len(data["recent_enquiries"]) == 4
    assert first["lead_id"] in {item["lead_id"] for item in data["recent_enquiries"]}


def test_statistics_start_at_zero_on_an_empty_database(client):
    data = get(client, "/api/admin/stats").json()

    assert (
        data["total_customers"],
        data["pending_enquiries"],
        data["confirmed_demonstrations"],
        data["needs_follow_up"],
    ) == (0, 0, 0, 0)
    assert data["recent_enquiries"] == []


# ---- the enquiry list --------------------------------------------------------------------------


def test_each_enquiry_is_one_row_and_a_customer_can_have_several(client):
    one = capture(client)
    two = capture(client, notes="Another enquiry")

    items = get(client, "/api/admin/leads").json()["items"]

    assert one["customer_id"] == two["customer_id"] and one["lead_id"] != two["lead_id"]
    assert len(items) == 2 and {i["lead_id"] for i in items} == {
        one["lead_id"],
        two["lead_id"],
    }
    row = items[0]
    assert set(row) == {
        "lead_id",
        "customer_id",
        "customer_name",
        "email",
        "phone",
        "phone_confirmed",
        "company_name",
        "interested_service",
        "status",
        "follow_up_required",
        "has_appointment",
        "created_at",
    }
    assert row["status"] == "pending" and row["customer_name"] == "Nimal Perera"


def test_the_list_searches_filters_and_paginates(client):
    capture(
        client,
        name="Nimal Perera",
        email="nimal@example.com",
        company_name="Perera Hotels",
    )
    kamal = capture(
        client, name="Kamal Silva", email="kamal@example.com", phone="077 123 4567"
    )
    capture(client, name="Sunil Fernando", email="sunil@example.com")
    update(client, kamal["lead_id"], status="approved")

    def names(**params):
        return sorted(
            i["customer_name"]
            for i in get(client, "/api/admin/leads", **params).json()["items"]
        )

    assert names(search="perera") == ["Nimal Perera"]
    assert names(search="HOTELS") == ["Nimal Perera"]
    assert names(search="kamal@") == ["Kamal Silva"]
    assert names(search="94771234567") == ["Kamal Silva"]
    assert names(status="approved") == ["Kamal Silva"]
    assert names(status="pending") == ["Nimal Perera", "Sunil Fernando"]
    assert names(search="no such person") == []
    page = get(client, "/api/admin/leads", limit=2, offset=1).json()
    assert (page["total"], len(page["items"]), page["limit"], page["offset"]) == (
        3,
        2,
        2,
        1,
    )


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"status": "demo_requested"},
        {"status": "weird"},
    ],
)
def test_bad_list_parameters_are_rejected(client, params):
    assert get(client, "/api/admin/leads", **params).status_code == 422


# ---- status: derived, per enquiry, never overwriting other things ---------------------------------


def test_a_demo_booked_status_needs_a_real_confirmed_appointment(
    client, sqlite_factory
):
    confirmed_id = make_appointment(sqlite_factory, phone="+94770000001", team="sent")
    pending_id = make_appointment(
        sqlite_factory, phone="+94770000002", status="pending", team="pending"
    )
    with sqlite_factory() as session:
        confirmed_lead = session.get(Appointment, confirmed_id).lead_id
        pending_lead = session.get(Appointment, pending_id).lead_id

    shown = {
        i["lead_id"]: i["status"]
        for i in get(client, "/api/admin/leads").json()["items"]
    }

    assert (
        shown[str(confirmed_lead)] == "demo_booked"
        and shown[str(pending_lead)] == "pending"
    )
    assert (
        update(client, str(pending_lead), status="demo_booked").status_code == 422
    )  # never set by hand


def test_a_booked_enquiry_can_still_need_follow_up_or_be_completed(
    client, sqlite_factory
):
    appointment_id = make_appointment(sqlite_factory, team="sent")
    with sqlite_factory() as session:
        lead_id = str(session.get(Appointment, appointment_id).lead_id)

    follow_up = update(client, lead_id, status="follow_up").json()["lead"]
    completed = update(client, lead_id, status="completed").json()["lead"]
    closed = update(client, lead_id, status="closed").json()["lead"]
    approved = update(client, lead_id, status="approved").json()[
        "lead"
    ]  # booked AND approved

    assert (
        follow_up["status"] == "follow_up" and follow_up["follow_up_required"] is True
    )
    assert (completed["status"], closed["status"]) == ("completed", "closed")
    assert approved["status"] == "demo_booked" and approved["has_appointment"] is True
    with sqlite_factory() as session:
        assert (
            session.get(Appointment, appointment_id).status == "confirmed"
        )  # untouched


def test_changing_one_enquiry_does_not_change_the_customers_other_enquiries(
    client, sqlite_factory
):
    one = capture(client)
    two = capture(client, notes="Second")

    update(client, one["lead_id"], status="closed")

    shown = {
        i["lead_id"]: i["status"]
        for i in get(client, "/api/admin/leads").json()["items"]
    }
    assert shown == {one["lead_id"]: "closed", two["lead_id"]: "pending"}
    with sqlite_factory() as session:
        statuses = {str(r.id): r.status for r in session.scalars(select(Lead))}
    assert statuses == {
        one["lead_id"]: "closed",
        two["lead_id"]: "demo_requested",
    }  # others untouched


@pytest.mark.parametrize(
    ("chosen", "stored"),
    [
        ("pending", "new"),
        ("approved", "qualified"),
        ("follow_up", "follow_up_required"),
        ("completed", "completed"),
        ("closed", "closed"),
    ],
)
def test_each_choice_maps_to_a_stored_status(client, sqlite_factory, chosen, stored):
    lead = capture(client)

    update(client, lead["lead_id"], status=chosen)

    with sqlite_factory() as session:
        assert session.get(Lead, uuid.UUID(lead["lead_id"])).status == stored


# ---- employee notes ---------------------------------------------------------------------------------


def test_employee_notes_are_separate_from_the_enquiry_and_can_be_cleared(
    client, sqlite_factory
):
    lead = capture(client, notes="Customer wants a hotel agent.")

    saved = update(
        client, lead["lead_id"], employee_notes="  Called back, send brochure.  "
    ).json()["lead"]
    again = update(client, lead["lead_id"], status="approved").json()["lead"]
    cleared = update(client, lead["lead_id"], employee_notes="").json()["lead"]

    assert (
        saved["employee_notes"] == "Called back, send brochure."
        and saved["enquiry_notes"] == "Customer wants a hotel agent."
    )
    assert (
        again["employee_notes"] == "Called back, send brochure."
    )  # a status change keeps the note
    assert (
        cleared["employee_notes"] is None
        and cleared["enquiry_notes"] == "Customer wants a hotel agent."
    )


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"status": None},
        {"status": "demo_booked"},
        {"status": "weird"},
        {"employee_notes": "x" * 2001},
        {"enquiry_notes": "changed"},
        {"customer_id": str(uuid.uuid4())},
        {"status": "closed", "unknown": 1},
    ],
)
def test_invalid_lead_updates_are_rejected(client, sqlite_factory, body):
    lead = capture(client)

    assert update(client, lead["lead_id"], **body).status_code == 422
    with sqlite_factory() as session:
        row = session.get(Lead, uuid.UUID(lead["lead_id"]))
        assert (
            row.status == "demo_requested"
            and row.employee_notes is None
            and row.enquiry_notes == "Wants a hotel agent."
        )


def test_unknown_leads_are_404(client):
    assert update(client, uuid.uuid4(), status="closed").status_code == 404
    assert get(client, f"/api/admin/leads/{uuid.uuid4()}").status_code == 404
    assert get(client, "/api/admin/leads/not-a-uuid").status_code == 422


# ---- the detail view --------------------------------------------------------------------------------------


def test_the_detail_shows_contact_details_the_appointment_and_the_latest_call_summary(
    client, sqlite_factory
):
    appointment_id = make_appointment(
        sqlite_factory, phone="+94771234567", team="failed"
    )
    with sqlite_factory() as session:
        appointment = session.get(Appointment, appointment_id)
        lead_id, customer_id = str(appointment.lead_id), str(appointment.customer_id)
    for summary in ("An older call.", "The latest call."):
        call = client.post(
            "/api/calls/start", json={"session_id": uuid.uuid4().hex}, headers=HEADERS
        ).json()["call"]["id"]
        client.patch(
            f"/api/calls/{call}",
            json={
                "customer_id": customer_id,
                "lead_id": lead_id,
                "status": "completed",
                "summary": summary,
                "summary_status": "completed",
                "key_points": ["Point"],
                "outcome": "demo_booked",
            },
            headers=HEADERS,
        )

    lead = get(client, f"/api/admin/leads/{lead_id}").json()["lead"]

    assert lead["phone"] == "+94771234567" and lead["phone_confirmed"] is True
    assert lead["company_name"] and lead["interested_service"] == "ai_voice_agents"
    assert lead["appointment"]["status"] == "confirmed" and lead["appointment"][
        "meet_url"
    ].startswith("https://meet.google.com/")
    assert lead["appointment"]["team_notification_status"] == "failed"
    assert lead["latest_call"]["summary"] == "The latest call." and lead["latest_call"][
        "key_points"
    ] == ["Point"]
    assert lead["status"] == "demo_booked"


def test_an_enquiry_without_a_call_or_appointment_shows_none(client):
    lead = capture(client)

    detail = get(client, f"/api/admin/leads/{lead['lead_id']}").json()["lead"]

    assert detail["appointment"] is None and detail["latest_call"] is None
    assert detail["preferred_language"] == "si" and detail["phone_confirmed"] is False


# ---- appointments ------------------------------------------------------------------------------------------------


def test_the_appointment_list_has_what_employees_need(client, sqlite_factory):
    make_appointment(sqlite_factory, phone="+94770000001", team="failed")
    make_appointment(
        sqlite_factory, phone="+94770000002", status="pending", team="pending"
    )

    everything = get(client, "/api/admin/appointments").json()
    confirmed = get(client, "/api/admin/appointments", status="confirmed").json()

    assert everything["total"] == 2 and confirmed["total"] == 1
    row = confirmed["items"][0]
    assert row["customer_name"] and row["email"] and row["timezone"] == "Asia/Colombo"
    assert row["status"] == "confirmed" and row["customer_invitation_status"] == "sent"
    assert (
        row["team_notification_status"] == "failed"
        and row["interested_service"] == "ai_voice_agents"
    )
    assert row["meet_url"].startswith("https://meet.google.com/")
    assert get(client, "/api/admin/appointments", status="weird").status_code == 422


# ---- website users and the customer portal -----------------------------------------------------------------------


def sync(client, sub="google-1", email="Customer@Example.com", name="A Customer"):
    response = client.post(
        "/api/users/sync",
        json={"google_sub": sub, "email": email, "name": name},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()["user_id"]


def test_signing_in_twice_is_the_same_user_and_the_email_is_lowercased(
    client, sqlite_factory
):
    first, second = sync(client), sync(client, name="Renamed")

    assert first == second
    from app.db.models import User

    with sqlite_factory() as session:
        user = session.scalars(select(User)).one()
    assert user.email == "customer@example.com" and user.name == "Renamed"


@pytest.mark.parametrize(
    "body",
    [
        {"google_sub": "", "email": "a@b.com"},
        {"google_sub": "x y", "email": "a@b.com"},
        {"google_sub": "1", "email": "nope"},
        {"google_sub": "1", "email": "a@b.com", "role": "employee"},
    ],
)
def test_bad_sign_in_records_are_rejected(client, body):
    assert client.post("/api/users/sync", json=body, headers=HEADERS).status_code == 422


def test_a_customer_sees_only_appointments_from_calls_they_started_while_signed_in(
    client, sqlite_factory
):
    mine, theirs = (
        sync(client, "sub-me", "me@example.com"),
        sync(client, "sub-them", "them@example.com"),
    )
    booked = make_appointment(sqlite_factory, phone="+94770000001", team="sent")
    other = make_appointment(sqlite_factory, phone="+94770000002", team="sent")
    guest = make_appointment(sqlite_factory, phone="+94770000003", team="sent")
    pending = make_appointment(
        sqlite_factory, phone="+94770000004", status="pending", team="pending"
    )
    for owner, appointment_id in (
        (mine, booked),
        (theirs, other),
        (None, guest),
        (mine, pending),
    ):
        call = client.post(
            "/api/calls/start",
            json={
                "session_id": uuid.uuid4().hex,
                **({"user_id": owner} if owner else {}),
            },
            headers=HEADERS,
        )
        assert call.status_code == 201
        with sqlite_factory() as session:
            appointment = session.get(Appointment, appointment_id)
            customer_id = str(appointment.customer_id)
        if appointment_id != pending:
            client.patch(
                f"/api/calls/{call.json()['call']['id']}",
                json={
                    "customer_id": customer_id,
                    "appointment_id": str(appointment_id),
                },
                headers=HEADERS,
            )

    mine_list = get(client, "/api/portal/appointments", user_id=mine).json()["items"]
    theirs_list = get(client, "/api/portal/appointments", user_id=theirs).json()[
        "items"
    ]
    nobody = get(client, "/api/portal/appointments", user_id=str(uuid.uuid4())).json()[
        "items"
    ]

    assert [i["appointment_id"] for i in mine_list] == [str(booked)]
    assert [i["appointment_id"] for i in theirs_list] == [str(other)]
    assert nobody == []  # the guest booking belongs to nobody
    assert set(mine_list[0]) == {
        "interested_service",
        "appointment_id",
        "start_at",
        "end_at",
        "timezone",
        "status",
        "meet_url",
    }


def test_a_call_cannot_be_linked_to_an_unknown_or_a_second_user(client):
    one, two = (
        sync(client, "s1", "one@example.com"),
        sync(client, "s2", "two@example.com"),
    )
    call = client.post(
        "/api/calls/start", json={"session_id": "c1", "user_id": one}, headers=HEADERS
    ).json()["call"]["id"]

    assert (
        client.post(
            "/api/calls/start",
            json={"session_id": "c2", "user_id": str(uuid.uuid4())},
            headers=HEADERS,
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/calls/{call}", json={"user_id": two}, headers=HEADERS
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/calls/{call}", json={"user_id": one}, headers=HEADERS
        ).status_code
        == 200
    )


def test_the_portal_needs_a_valid_user_id(client):
    assert get(client, "/api/portal/appointments").status_code == 422
    assert (
        get(client, "/api/portal/appointments", user_id="not-a-uuid").status_code == 422
    )


# ---- authorization ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers", [{}, {"X-Agent-API-Key": "wrong-key-0123456789abcdef"}]
)
def test_every_new_route_needs_the_key(client, headers):
    lead = capture(client)
    calls = [
        client.get("/api/admin/stats", headers=headers),
        client.get("/api/admin/leads", headers=headers),
        client.get(f"/api/admin/leads/{lead['lead_id']}", headers=headers),
        client.patch(
            f"/api/admin/leads/{lead['lead_id']}",
            json={"status": "closed"},
            headers=headers,
        ),
        client.get("/api/admin/appointments", headers=headers),
        client.post(
            "/api/users/sync",
            json={"google_sub": "1", "email": "a@b.com"},
            headers=headers,
        ),
        client.get(
            "/api/portal/appointments",
            params={"user_id": str(uuid.uuid4())},
            headers=headers,
        ),
    ]

    assert [c.status_code for c in calls] == [401] * 7
    assert (
        get(client, "/api/admin/leads").json()["items"][0]["status"] == "pending"
    )  # nothing changed


# ---- persistence on real PostgreSQL ------------------------------------------------------------------------------


def test_status_and_notes_survive_in_postgresql(lead_pg_factory, monkeypatch):
    """A status change and a note are stored in PostgreSQL and read back by a NEW session."""

    import main
    from app.config import settings
    from app.db import session as db_session
    from fastapi.testclient import TestClient
    from lead_helpers import session_dependency
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "agent_api_key", SecretStr(AGENT_KEY))
    main.app.dependency_overrides[db_session.get_session] = session_dependency(
        lead_pg_factory
    )
    client = TestClient(main.app)
    try:
        first = capture(client)
        second = capture(client, notes="Another enquiry")
        assert (
            update(
                client,
                first["lead_id"],
                status="follow_up",
                employee_notes="Call on Monday",
            ).status_code
            == 200
        )
        assert update(client, first["lead_id"], status="completed").status_code == 200
    finally:
        main.app.dependency_overrides.clear()

    with lead_pg_factory() as session:  # a brand new session, as after a page refresh
        stored = {
            str(r.id): (r.status, r.employee_notes, r.enquiry_notes)
            for r in session.scalars(select(Lead))
        }

    assert stored[first["lead_id"]] == (
        "completed",
        "Call on Monday",
        "Wants a hotel agent.",
    )
    assert (
        stored[second["lead_id"]][0] == "demo_requested"
    )  # the customer's other enquiry is untouched


# ---- meeting held: marked by hand ------------------------------------------------------------------------------


def past_appointment(factory, **kw):
    from datetime import UTC, datetime, timedelta

    return make_appointment(
        factory, start_at=datetime.now(UTC) - timedelta(hours=2), team="sent", **kw
    )


def mark(client, appointment_id, value):
    return client.patch(
        f"/api/admin/appointments/{appointment_id}",
        json={"meeting_status": value},
        headers=HEADERS,
    )


def test_every_appointment_starts_as_scheduled(client, sqlite_factory):
    past_appointment(sqlite_factory)

    item = get(client, "/api/admin/appointments").json()["items"][0]

    assert item["meeting_status"] == "scheduled" and item["meeting_marked_at"] is None


def test_a_finished_meeting_can_be_marked_done_or_not_done_and_undone(
    client, sqlite_factory
):
    appointment_id = past_appointment(sqlite_factory)

    done = mark(client, appointment_id, "done").json()["appointment"]
    not_done = mark(client, appointment_id, "not_done").json()["appointment"]
    undone = mark(client, appointment_id, "scheduled").json()["appointment"]

    assert done["meeting_status"] == "done" and done["meeting_marked_at"] is not None
    assert (
        not_done["meeting_status"] == "not_done"
        and not_done["meeting_marked_at"] is not None
    )
    assert (
        undone["meeting_status"] == "scheduled" and undone["meeting_marked_at"] is None
    )


def test_a_meeting_that_has_not_started_cannot_be_marked(client, sqlite_factory):
    future = make_appointment(sqlite_factory, team="sent")  # 2026-11-23: still ahead

    for value in ("done", "not_done"):
        response = mark(client, future, value)
        assert (
            response.status_code == 409
            and response.json()["error"] == "meeting_not_started"
        )
    assert (
        mark(client, future, "scheduled").status_code == 200
    )  # undo is always allowed
    assert (
        get(client, "/api/admin/appointments").json()["items"][0]["meeting_status"]
        == "scheduled"
    )


def test_only_a_confirmed_appointment_has_a_meeting_to_mark(client, sqlite_factory):
    pending = past_appointment(sqlite_factory, status="pending")

    response = mark(client, pending, "done")

    assert response.status_code == 409 and response.json()["error"] == "not_confirmed"


def test_marking_the_meeting_changes_nothing_else(client, sqlite_factory):
    appointment_id = past_appointment(sqlite_factory)
    with sqlite_factory() as session:
        lead_id = str(session.get(Appointment, appointment_id).lead_id)
        before = get(client, "/api/admin/appointments").json()["items"][0]
        lead_before = get(client, f"/api/admin/leads/{lead_id}").json()["lead"]

    mark(client, appointment_id, "done")

    after = get(client, "/api/admin/appointments").json()["items"][0]
    lead_after = get(client, f"/api/admin/leads/{lead_id}").json()["lead"]
    for field in (
        "status",
        "meet_url",
        "customer_invitation_status",
        "team_notification_status",
        "start_at",
        "end_at",
    ):
        assert after[field] == before[field], field
    assert (
        lead_after["status"] == lead_before["status"] == "demo_booked"
    )  # the lead status is separate
    assert lead_after["employee_notes"] == lead_before["employee_notes"]
    assert (
        lead_after["appointment"]["meeting_status"] == "done"
    )  # shown in the enquiry's details


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"meeting_status": "held"},
        {"meeting_status": "done", "status": "failed"},
        {"meeting_status": None},
    ],
)
def test_invalid_meeting_updates_are_rejected(client, sqlite_factory, body):
    appointment_id = past_appointment(sqlite_factory)

    response = client.patch(
        f"/api/admin/appointments/{appointment_id}", json=body, headers=HEADERS
    )

    assert response.status_code == 422
    assert (
        get(client, "/api/admin/appointments").json()["items"][0]["meeting_status"]
        == "scheduled"
    )


def test_unknown_appointments_and_missing_keys(client, sqlite_factory):
    appointment_id = past_appointment(sqlite_factory)

    assert mark(client, uuid.uuid4(), "done").status_code == 404
    assert (
        client.patch(
            f"/api/admin/appointments/{appointment_id}", json={"meeting_status": "done"}
        ).status_code
        == 401
    )
    assert (
        client.patch(
            f"/api/admin/appointments/{appointment_id}",
            json={"meeting_status": "done"},
            headers={"X-Agent-API-Key": "wrong-key-0123456789abcdef"},
        ).status_code
        == 401
    )
    assert (
        get(client, "/api/admin/appointments").json()["items"][0]["meeting_status"]
        == "scheduled"
    )


def test_the_meeting_status_survives_in_postgresql(lead_pg_factory, monkeypatch):
    import main
    from app.config import settings
    from app.db import session as db_session
    from fastapi.testclient import TestClient
    from lead_helpers import session_dependency
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "agent_api_key", SecretStr(AGENT_KEY))
    main.app.dependency_overrides[db_session.get_session] = session_dependency(
        lead_pg_factory
    )
    client = TestClient(main.app)
    appointment_id = past_appointment(lead_pg_factory)
    try:
        assert mark(client, appointment_id, "done").status_code == 200
    finally:
        main.app.dependency_overrides.clear()

    with lead_pg_factory() as session:  # a new session, as after a page refresh
        row = session.get(Appointment, appointment_id)
        assert (row.meeting_status, row.status) == (
            "done",
            "confirmed",
        ) and row.meeting_marked_at is not None


def test_the_dashboard_reports_where_the_invitation_went(client, sqlite_factory):
    appointment_id = past_appointment(sqlite_factory)

    plain = get(client, "/api/admin/appointments").json()["items"][0]
    assert (
        plain["invitation_email"] == plain["email"]
    )  # no separate address: the customer's own

    with sqlite_factory() as session:
        row = session.get(Appointment, appointment_id)
        lead_id = str(row.lead_id)
        row.invitation_email = "chosen@example.org"
        session.commit()

    item = get(client, "/api/admin/appointments").json()["items"][0]
    detail = get(client, f"/api/admin/leads/{lead_id}").json()["lead"]["appointment"]
    assert (
        item["invitation_email"] == "chosen@example.org"
        and item["email"] != item["invitation_email"]
    )
    assert detail["invitation_email"] == "chosen@example.org"


def test_the_dashboard_reports_the_customer_email_status_and_an_on_calendar_invitation(
    client, sqlite_factory
):
    appointment_id = past_appointment(sqlite_factory)
    with sqlite_factory() as session:
        row = session.get(Appointment, appointment_id)
        row.customer_invitation_status, row.customer_email_status = (
            "on_calendar",
            "sent",
        )
        session.commit()

    item = get(client, "/api/admin/appointments").json()["items"][0]

    assert (item["customer_invitation_status"], item["customer_email_status"]) == (
        "on_calendar",
        "sent",
    )
