"""The internal booking email: content, failure handling and the retry endpoint.

Resend is faked and Google is made to fail loudly if anything touches it, so these tests
also prove that a notification retry never contacts the calendar.
"""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import requests
from app import google_calendar as gcal
from app import notifications
from app.config import settings
from app.db.models import Appointment, Customer, Lead
from lead_helpers import AGENT_KEY
from pydantic import SecretStr
from sqlalchemy import func, select, update

HEADERS = {"X-Agent-API-Key": AGENT_KEY}
START = datetime(2026, 11, 23, 8, 30, tzinfo=UTC)  # 14:00 in Asia/Colombo


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = (
            status,
            body if body is not None else {"id": "email_abc"},
        )

    def json(self):
        return self._body


class FakeResend:
    def __init__(self):
        self.calls: list[dict] = []
        self.mode = "ok"  # ok | refuse | down

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"headers": headers, "json": json})
        if self.mode == "down":
            raise requests.ConnectionError("down")
        return Reply(500, {}) if self.mode == "refuse" else Reply()

    @property
    def accepted(self):
        return self.calls if self.mode == "ok" else []


@pytest.fixture
def resend(monkeypatch):
    fake = FakeResend()
    monkeypatch.setattr(notifications.requests, "post", fake.post)
    monkeypatch.setattr(settings, "resend_api_key", SecretStr("re_test_key_123456"))
    monkeypatch.setattr(settings, "resend_from_email", "bookings@example.test")
    monkeypatch.setattr(settings, "taskforce_notification_email", "team@example.test")
    return fake


@pytest.fixture(autouse=True)
def google_must_not_be_used(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Google Calendar must not be used by a notification")

    monkeypatch.setattr(gcal, "AuthorizedSession", forbidden)
    monkeypatch.setattr(gcal, "load_credentials", forbidden)


def make_appointment(
    factory,
    phone="+94771234567",
    *,
    name="Nimal Perera",
    invitation="sent",
    team="failed",
    age=timedelta(0),
    status="confirmed",
    start_at=START,
):
    with factory() as session:
        customer = Customer(
            full_name=name,
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            phone=phone,
            phone_confirmed=True,
            company_name="Perera & Sons <Hotels>",
        )
        lead = Lead(
            customer=customer,
            enquiry_type="demo_request",
            interested_service="ai_voice_agents",
            demo_requested=True,
            idempotency_key=uuid.uuid4(),
        )
        key = uuid.uuid4()
        appointment = Appointment(
            customer=customer,
            lead=lead,
            google_event_id="tf" + key.hex,
            idempotency_key=key,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=30),
            timezone="Asia/Colombo",
            meet_url="https://meet.google.com/abc-defg-hij"
            if status == "confirmed"
            else None,
            status=status,
            customer_invitation_status=invitation,
            team_notification_status=team,
        )
        session.add_all([customer, lead, appointment])
        session.commit()
        appointment_id = appointment.id
        session.execute(
            update(Appointment)
            .where(Appointment.id == appointment_id)
            .values(updated_at=datetime.now(UTC) - age)
        )
        session.commit()
    return appointment_id


def row(factory, appointment_id) -> Appointment:
    with factory() as session:
        return session.get(Appointment, appointment_id)


def retry(client, appointment_id, headers=HEADERS):
    return client.post(
        f"/api/appointments/{appointment_id}/retry-notification", headers=headers
    )


def unchanged_fields(appointment: Appointment) -> tuple:
    return (
        appointment.status,
        appointment.google_event_id,
        appointment.meet_url,
        appointment.start_at,
        appointment.end_at,
        appointment.customer_invitation_status,
        appointment.customer_id,
        appointment.lead_id,
    )


# ---- 1. the email -----------------------------------------------------------------------------


def test_the_email_has_everything_the_team_needs(client, sqlite_factory, resend):
    appointment_id = make_appointment(
        sqlite_factory, name="<b>Evil</b> & Co", team="pending"
    )

    assert retry(client, appointment_id).status_code == 200

    sent = resend.calls[0]["json"]
    assert sent["subject"] == "New Demo Booking – TaskForce AI"  # noqa: RUF001
    assert (
        sent["to"] == ["team@example.test"] and sent["from"] == "bookings@example.test"
    )
    for expected in (
        "+94771234567",
        "ai voice agents",
        "Monday 23 November 2026",
        "14:00 to 14:30 (Asia/Colombo)",
        "https://meet.google.com/abc-defg-hij",
        "confirmed",
        str(appointment_id),
        "@example.com",
    ):
        assert expected in sent["text"], expected
        assert (
            expected.replace("&", "&amp;") in sent["html"] or expected in sent["html"]
        ), expected


def test_customer_values_are_escaped_in_the_html_but_not_in_the_text(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(
        sqlite_factory, name="<script>alert(1)</script>", team="pending"
    )

    retry(client, appointment_id)

    sent = resend.calls[0]["json"]
    assert "<script>" not in sent["html"] and "&lt;script&gt;" in sent["html"]
    assert "Perera &amp; Sons &lt;Hotels&gt;" in sent["html"]
    assert "<script>alert(1)</script>" in sent["text"]  # plain text needs no escaping


def test_missing_optional_details_are_shown_as_not_given(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(sqlite_factory, team="pending")
    with sqlite_factory() as session:
        customer = session.scalars(select(Customer)).one()
        customer.phone, customer.phone_confirmed, customer.company_name = (
            None,
            False,
            None,
        )
        session.commit()

    retry(client, appointment_id)

    assert "Phone: not given" in resend.calls[0]["json"]["text"]
    assert "Company: not given" in resend.calls[0]["json"]["text"]


# ---- 2 and 3. a failed email, and retrying it -----------------------------------------------------


def test_a_refused_email_is_recorded_without_touching_the_appointment(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(sqlite_factory, team="pending")
    before = unchanged_fields(row(sqlite_factory, appointment_id))
    resend.mode = "refuse"

    response = retry(client, appointment_id)

    assert (
        response.status_code == 502
        and response.json()["error"] == "notification_failed"
    )
    assert response.json()["booking_status"] == "confirmed"
    assert row(sqlite_factory, appointment_id).team_notification_status == "failed"
    assert unchanged_fields(row(sqlite_factory, appointment_id)) == before
    assert "re_test_key" not in response.text


def test_retrying_a_failed_notification_sends_the_same_email_with_the_same_key(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(sqlite_factory, team="pending")
    before = unchanged_fields(row(sqlite_factory, appointment_id))
    resend.mode = "down"
    assert retry(client, appointment_id).status_code == 502
    resend.mode = "ok"

    response = retry(client, appointment_id)

    assert response.status_code == 200
    assert (
        response.json()["result"] == "sent"
        and response.json()["team_notification_status"] == "sent"
    )
    first, second = resend.calls
    assert first["json"] == second["json"]  # identical payload
    assert (
        first["headers"]["Idempotency-Key"]
        == second["headers"]["Idempotency-Key"]
        == f"booking-{appointment_id}"
    )
    assert unchanged_fields(row(sqlite_factory, appointment_id)) == before
    with sqlite_factory() as session:
        for model in (Customer, Lead, Appointment):
            assert session.scalar(select(func.count()).select_from(model)) == 1


def test_a_failed_customer_invitation_is_reported_for_manual_review_and_not_recreated(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(
        sqlite_factory, invitation="failed", team="failed"
    )

    response = retry(client, appointment_id)

    assert response.json()["invitation_needs_manual_review"] is True
    assert row(sqlite_factory, appointment_id).customer_invitation_status == "failed"


# ---- 4. duplicates --------------------------------------------------------------------------------


def test_an_already_sent_notification_is_not_sent_again(client, sqlite_factory, resend):
    appointment_id = make_appointment(sqlite_factory, team="sent")

    first, second = retry(client, appointment_id), retry(client, appointment_id)

    assert first.status_code == second.status_code == 200
    assert (
        first.json()["result"] == "already_sent"
        and first.json()["invitation_needs_manual_review"] is False
    )
    assert resend.calls == []


# ---- 5. concurrency ------------------------------------------------------------------------------


def test_a_notification_being_sent_right_now_is_not_sent_by_a_second_request(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(
        sqlite_factory, team="sending", age=timedelta(seconds=10)
    )

    response = retry(client, appointment_id)

    assert response.status_code == 409 and response.json()["error"] == "in_progress"
    assert resend.calls == []


def test_a_send_abandoned_by_a_crash_is_retried_with_the_same_key(
    client, sqlite_factory, resend
):
    appointment_id = make_appointment(
        sqlite_factory, team="sending", age=timedelta(minutes=6)
    )

    response = retry(client, appointment_id)

    assert response.status_code == 200 and response.json()["result"] == "sent"
    assert resend.calls[0]["headers"]["Idempotency-Key"] == f"booking-{appointment_id}"


@pytest.mark.parametrize("state", ["failed", "sending"])
def test_an_uncertain_send_older_than_24_hours_needs_a_person(
    client, sqlite_factory, resend, state
):
    appointment_id = make_appointment(
        sqlite_factory, team=state, age=timedelta(hours=25)
    )

    response = retry(client, appointment_id)

    assert (
        response.status_code == 409
        and response.json()["error"] == "manual_reconciliation_required"
    )
    assert (
        resend.calls == []
        and row(sqlite_factory, appointment_id).team_notification_status == state
    )


def test_simultaneous_retries_on_postgresql_send_exactly_one_email(
    lead_pg_factory, resend, monkeypatch
):
    import main
    from app.db import session as db_session
    from fastapi.testclient import TestClient
    from lead_helpers import session_dependency

    appointment_id = make_appointment(lead_pg_factory, team="failed")
    monkeypatch.setattr(settings, "agent_api_key", SecretStr(AGENT_KEY))
    main.app.dependency_overrides[db_session.get_session] = session_dependency(
        lead_pg_factory
    )
    client = TestClient(main.app)
    barrier = threading.Barrier(6)
    results: list[int] = []

    def attempt():
        barrier.wait()
        results.append(retry(client, appointment_id).status_code)

    try:
        threads = [threading.Thread(target=attempt) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        main.app.dependency_overrides.clear()

    assert len(resend.calls) == 1
    assert results.count(200) >= 1 and set(results) <= {200, 409}
    assert row(lead_pg_factory, appointment_id).team_notification_status == "sent"


# ---- 6. who may retry, and what ------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers", [{}, {"X-Agent-API-Key": "wrong-key-0123456789abcdef"}]
)
def test_an_unauthorized_retry_is_refused_and_sends_nothing(
    client, sqlite_factory, resend, headers
):
    appointment_id = make_appointment(sqlite_factory)

    response = retry(client, appointment_id, headers=headers)

    assert response.status_code == 401
    assert (
        resend.calls == []
        and row(sqlite_factory, appointment_id).team_notification_status == "failed"
    )


def test_unknown_unconfirmed_and_malformed_appointments(client, sqlite_factory, resend):
    pending = make_appointment(sqlite_factory, status="pending", team="pending")

    assert retry(client, uuid.uuid4()).status_code == 404
    assert (
        retry(client, pending).status_code == 409
        and retry(client, pending).json()["error"] == "not_confirmed"
    )
    assert retry(client, "not-a-uuid").status_code == 422
    assert resend.calls == []


def test_without_email_settings_the_retry_says_so_and_changes_nothing(
    client, sqlite_factory, resend, monkeypatch
):
    monkeypatch.setattr(settings, "resend_api_key", None)
    appointment_id = make_appointment(sqlite_factory, team="failed")

    response = retry(client, appointment_id)

    assert (
        response.status_code == 503
        and response.json()["error"] == "email_not_configured"
    )
    assert row(sqlite_factory, appointment_id).team_notification_status == "failed"


def test_logs_never_hold_the_key_or_customer_details(
    client, sqlite_factory, resend, caplog
):
    appointment_id = make_appointment(
        sqlite_factory, name="Secret Person", team="pending"
    )
    resend.mode = "refuse"

    with caplog.at_level("DEBUG"):
        retry(client, appointment_id)

    assert "re_test_key" not in caplog.text and "Secret Person" not in caplog.text
    assert "@example.com" not in caplog.text and "+94771234567" not in caplog.text
