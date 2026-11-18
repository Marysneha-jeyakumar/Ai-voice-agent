"""POST /api/calendar/book: Google event + Meet link, invitation and team email.

Google and Resend are replaced by fakes that behave like the real HTTP APIs (the fake
Google session answers FreeBusy and the events API, and records every request). No real
calendar, invitation or email is touched.
"""

import uuid
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import requests
from app import google_calendar as gcal
from app import notifications
from app.config import settings
from app.db.models import Appointment, Customer
from lead_helpers import AGENT_KEY
from pydantic import SecretStr
from sqlalchemy import select

HEADERS = {"X-Agent-API-Key": AGENT_KEY}
BOOK = "/api/calendar/book"


def next_weekday(weekday: int) -> date:
    day = date.today() + timedelta(days=30)
    return day + timedelta(days=(weekday - day.weekday()) % 7)


MONDAY, SATURDAY = next_weekday(0), next_weekday(5)


def at(day: date, hhmm: str) -> str:
    return f"{day.isoformat()}T{hhmm}:00"


# ---- fakes ------------------------------------------------------------------------------------


class Reply:
    def __init__(self, status: int, body: object = None) -> None:
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeGoogle:
    """Answers like Google's FreeBusy and events APIs and records every call."""

    def __init__(self) -> None:
        self.events: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.busy: list[tuple[str, str]] = []
        self.hide_events_from_busy = False
        self.meet_mode = (
            "success"  # success | pending_then_success | failure | never | none
        )
        self.polls_needed = 2
        self.polls: dict[str, int] = {}
        self.timeout_after_insert = (
            0  # how many inserts create the event, then time out
        )
        self.fail_with: Reply | None = None
        self.meet_count = 0
        self.organizer: str | None = None  # the calendar owner, as Google reports it

    # requests.Session API used by app.google_calendar
    def post(self, url, json=None, timeout=None):
        return self.request("POST", url, json=json)

    def request(self, method, url, params=None, json=None, timeout=None):
        self.calls.append(
            {"method": method, "url": url, "params": params or {}, "json": json}
        )
        if self.fail_with is not None:
            return self.fail_with

        if url.endswith("/freeBusy"):
            calendar = json["items"][0]["id"]
            busy = [{"start": a, "end": b} for a, b in self.busy]
            if not self.hide_events_from_busy:
                busy += [
                    {"start": e["start"]["utc"], "end": e["end"]["utc"]}
                    for e in self.events.values()
                ]
            return Reply(200, {"calendars": {calendar: {"busy": busy}}})

        if method == "POST":
            return self._insert(json)

        event_id = url.rsplit("/", 1)[-1]
        if method == "GET":
            event = self.events.get(event_id)
            if event is None:
                return Reply(404, {"error": {"errors": [{"reason": "notFound"}]}})
            return Reply(200, self._view(event))
        if method == "PATCH":
            return self._patch(event_id, json, params)

        raise AssertionError(f"unexpected call {method} {url}")

    def _insert(self, body):
        if body["id"] in self.events:
            return Reply(409, {"error": {"errors": [{"reason": "duplicate"}]}})
        from datetime import datetime

        event = dict(body)
        event["start"] = {
            **body["start"],
            "utc": datetime.fromisoformat(body["start"]["dateTime"])
            .astimezone(__import__("datetime").UTC)
            .isoformat(),
        }
        event["end"] = {
            **body["end"],
            "utc": datetime.fromisoformat(body["end"]["dateTime"])
            .astimezone(__import__("datetime").UTC)
            .isoformat(),
        }
        event.pop("conferenceData", None)
        self.events[body["id"]] = event
        self._start_conference(event, body.get("conferenceData"))

        if self.timeout_after_insert:
            self.timeout_after_insert -= 1
            raise requests.Timeout("simulated")

        return Reply(200, self._view(event))

    def _patch(self, event_id, body, params):
        event = self.events.get(event_id)
        if event is None:
            return Reply(404, {"error": {"errors": [{"reason": "notFound"}]}})
        body = dict(body)
        conference = body.pop("conferenceData", None)
        event.update(body)
        if conference:
            self._start_conference(event, conference)
        return Reply(200, self._view(event))

    def _start_conference(self, event, conference):
        if not conference or self.meet_mode == "none":
            return
        self.meet_count += 1
        request_id = conference["createRequest"]["requestId"]
        event["_request_id"] = request_id
        event["_meet_url"] = f"https://meet.google.com/aaa-bbbb-{self.meet_count:03d}"

    def _view(self, event):
        view = {k: v for k, v in event.items() if not k.startswith("_")}
        view["id"] = event["id"]
        if self.organizer:
            view["organizer"] = {"email": self.organizer, "self": True}
        if "_request_id" not in event:
            return view
        mode = self.meet_mode
        polls = self.polls.get(event["id"], 0)
        ready = mode == "success" or (
            mode == "pending_then_success" and polls >= self.polls_needed
        )
        request = {
            "requestId": event["_request_id"],
            "conferenceSolutionKey": {"type": "hangoutsMeet"},
            "status": {"statusCode": "success" if ready else "pending"},
        }
        if mode == "failure":
            request["status"]["statusCode"] = "failure"
        conference = {"createRequest": request}
        if ready:
            conference["entryPoints"] = [
                {"entryPointType": "video", "uri": event["_meet_url"]},
                {"entryPointType": "phone", "uri": "tel:+1-555-0100"},
            ]
        view["conferenceData"] = conference
        self.polls[event["id"]] = polls + 1
        return view

    # helpers for the tests
    def method_calls(self, method):
        return [
            c
            for c in self.calls
            if c["method"] == method and not c["url"].endswith("/freeBusy")
        ]

    def inserts(self):
        return [
            c
            for c in self.calls
            if c["method"] == "POST" and c["url"].endswith("/events")
        ]

    def invitations(self):
        return [
            c
            for c in self.calls
            if c["method"] == "PATCH" and c["params"].get("sendUpdates") == "all"
        ]


class FakeResend:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.fail = False
        self.fail_customer = False

    def post(self, url, headers=None, json=None, timeout=None):
        if self.fail or (
            self.fail_customer
            and (headers or {})
            .get("Idempotency-Key", "")
            .startswith("customer-booking")
        ):
            raise requests.ConnectionError("down")
        self.sent.append({"url": url, "headers": headers, "json": json})
        return Reply(200, {"id": "email-1"})


@pytest.fixture
def google(monkeypatch) -> FakeGoogle:
    fake = FakeGoogle()
    monkeypatch.setattr(gcal, "AuthorizedSession", lambda credentials: fake)
    monkeypatch.setattr(gcal, "load_credentials", lambda *a, **k: object())
    monkeypatch.setattr(
        gcal, "time_module", SimpleNamespace(sleep=lambda seconds: None)
    )
    return fake


@pytest.fixture
def resend(monkeypatch) -> FakeResend:
    fake = FakeResend()
    monkeypatch.setattr(notifications.requests, "post", fake.post)
    monkeypatch.setattr(settings, "resend_api_key", SecretStr("re_test_key_123456"))
    monkeypatch.setattr(settings, "resend_from_email", "bookings@example.test")
    monkeypatch.setattr(settings, "taskforce_notification_email", "team@example.test")
    return fake


@pytest.fixture(autouse=True)
def business_days(monkeypatch):
    monkeypatch.setattr(settings, "business_working_days", "Mon,Tue,Wed,Thu,Fri")


def make_customer(client, **overrides) -> dict:
    payload = {
        "full_name": "Nimal Perera",
        "email": "nimal@example.com",
        "phone": "+94771234567",
        "phone_confirmed": True,
        "company_name": "Perera Hotels",
        "preferred_language": "en",
        "contact_consent": True,
        "interested_service": "ai_voice_agents",
        "enquiry_notes": "Wants a hotel reservation agent.",
        "demo_requested": True,
    }
    payload.update(overrides)
    response = client.post("/api/leads/capture", json=payload, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def booking(customer, start=None, **overrides) -> dict:
    body = {
        "customer_id": customer["customer_id"],
        "lead_id": customer["lead_id"],
        "selected_start": start or at(MONDAY, "14:00"),
        "duration_minutes": 30,
        "timezone": "Asia/Colombo",
        "idempotency_key": str(uuid.uuid4()),
    }
    body.update(overrides)
    return body


def book(client, body, headers=HEADERS):
    return client.post(BOOK, json=body, headers=headers)


# ---- 1. a successful booking ---------------------------------------------------------------------


def test_an_available_slot_is_booked_with_a_real_meet_link(client, google, resend):
    customer = make_customer(client)
    body = booking(customer)

    response = book(client, body)

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["success"] is True
    assert data["booking_status"] == "confirmed"
    assert data["appointment_date"] == MONDAY.isoformat()
    assert (data["start_time"], data["end_time"]) == ("14:00", "14:30")
    assert data["timezone"] == "Asia/Colombo"
    assert data["google_event_id"] == "tf" + uuid.UUID(body["idempotency_key"]).hex
    assert data["meet_url"] == "https://meet.google.com/aaa-bbbb-001"
    assert data["customer_invitation_status"] == "sent"
    assert data["team_notification_status"] == "sent"
    uuid.UUID(data["appointment_id"])


def test_the_google_event_asks_for_meet_and_has_the_agreed_details(
    client, google, resend
):
    customer = make_customer(client)

    book(client, booking(customer))

    insert = google.inserts()[0]
    assert insert["params"] == {"conferenceDataVersion": 1, "sendUpdates": "none"}
    event = insert["json"]
    assert event["summary"] == "TaskForce AI – Product Demonstration"  # noqa: RUF001
    assert event["start"]["timeZone"] == "Asia/Colombo"
    assert event["start"]["dateTime"].endswith("+05:30")
    request = event["conferenceData"]["createRequest"]
    assert request["conferenceSolutionKey"] == {"type": "hangoutsMeet"}
    assert request["requestId"].startswith("tf-")
    for text in (
        "Nimal Perera",
        "nimal@example.com",
        "14:00",
        "30 minutes",
        "ai voice agents",
        "Wants a hotel reservation agent.",
    ):
        assert text in event["description"]
    assert (
        "attendees" not in event
    )  # the guest is added only after the Meet link exists


def test_the_invitation_is_googles_and_comes_after_the_meet_link(
    client, google, resend
):
    customer = make_customer(client)

    book(client, booking(customer))

    invitation = google.invitations()
    assert len(invitation) == 1
    assert invitation[0]["params"]["sendUpdates"] == "all"
    assert [a["email"] for a in invitation[0]["json"]["attendees"]] == [
        "nimal@example.com"
    ]
    assert google.calls.index(google.inserts()[0]) < google.calls.index(invitation[0])
    assert [
        c for c in google.calls if c["params"].get("sendUpdates") == "all"
    ] == invitation
    assert len(resend.sent) == 1  # one internal email, none to the customer
    assert resend.sent[0]["json"]["to"] == ["team@example.test"]


def test_the_appointment_is_saved_with_utc_times_and_the_business_timezone(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    book(client, booking(customer))

    with sqlite_factory() as session:
        row = session.scalars(select(Appointment)).one()

    assert row.status == "confirmed" and row.timezone == "Asia/Colombo"
    assert str(row.customer_id) == customer["customer_id"]
    assert str(row.lead_id) == customer["lead_id"]
    assert row.meet_url.startswith("https://meet.google.com/")
    assert (row.end_at - row.start_at) == timedelta(minutes=30)
    assert row.start_at.hour == 8 and row.start_at.minute == 30  # 14:00 +05:30 in UTC


def test_a_start_time_with_an_offset_is_understood(client, google, resend):
    customer = make_customer(client)

    response = book(client, booking(customer, start=f"{MONDAY.isoformat()}T08:30:00Z"))

    assert response.status_code == 201
    assert response.json()["start_time"] == "14:00"


# ---- 2. a slot that is no longer available ---------------------------------------------------------


def test_a_slot_that_became_busy_is_rejected_and_nothing_is_created(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    google.busy = [
        (f"{MONDAY.isoformat()}T08:30:00Z", f"{MONDAY.isoformat()}T09:30:00Z")
    ]

    response = book(client, booking(customer))

    assert response.status_code == 409
    assert response.json()["error"] == "slot_unavailable"
    assert google.inserts() == [] and google.invitations() == [] and resend.sent == []
    with sqlite_factory() as session:
        assert session.scalars(select(Appointment)).all() == []


@pytest.mark.parametrize(
    ("day", "hhmm"),
    [
        (SATURDAY, "14:00"),
        (MONDAY, "08:00"),
        (MONDAY, "17:30"),
        (MONDAY, "14:10"),
        (date(2020, 1, 6), "14:00"),
    ],
)
def test_times_outside_the_agreed_rules_are_rejected(client, google, resend, day, hhmm):
    customer = make_customer(client)

    response = book(client, booking(customer, start=at(day, hhmm)))

    assert (
        response.status_code == 409 and response.json()["error"] == "slot_unavailable"
    )
    assert google.inserts() == []


def test_an_overlapping_time_is_refused_even_if_google_does_not_show_it_busy(
    client, google, resend
):
    first = make_customer(client)
    second = make_customer(
        client, full_name="Kamal Silva", email="kamal@example.com", phone="+94779876543"
    )
    google.hide_events_from_busy = True  # as if Google had not caught up yet

    ok = book(client, booking(first, start=at(MONDAY, "14:00")))
    clash = book(client, booking(second, start=at(MONDAY, "14:00")))
    next_door = book(
        client, booking(second, start=at(MONDAY, "14:30"), duration_minutes=60)
    )
    inside_it = book(client, booking(second, start=at(MONDAY, "15:00")))

    assert ok.status_code == 201
    assert clash.status_code == 409 and clash.json()["error"] == "slot_unavailable"
    assert next_door.status_code == 201  # starts exactly when the first one ends
    assert inside_it.status_code == 409  # overlaps the 14:30 to 15:30 booking
    assert len(google.events) == 2


def test_two_different_bookings_for_the_same_time_cannot_both_succeed(
    client, google, resend
):
    first = make_customer(client)
    second = make_customer(
        client, full_name="Kamal Silva", email="kamal@example.com", phone="+94779876543"
    )

    one = book(client, booking(first))
    two = book(client, booking(second))

    assert (one.status_code, two.status_code) == (201, 409)
    assert len(google.events) == 1


# ---- 3. retries never duplicate ---------------------------------------------------------------------


def test_repeating_a_confirmed_booking_returns_it_without_a_new_event_or_email(
    client, google, resend
):
    customer = make_customer(client)
    body = booking(customer)

    first = book(client, body)
    again = book(client, body)

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json()
    assert len(google.inserts()) == 1 and len(google.invitations()) == 1
    assert len(resend.sent) == 1 and len(google.events) == 1


def test_a_google_timeout_after_the_event_exists_is_resumed_not_repeated(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    body = booking(customer)
    google.timeout_after_insert = 1

    first = book(client, body)
    assert first.status_code == 503
    assert first.json()["error"] == "calendar_unavailable"
    assert first.json()["booking_status"] == "pending"
    assert "meet.google.com" not in first.text and resend.sent == []

    retry = book(client, body)

    assert retry.status_code == 201 and retry.json()["booking_status"] == "confirmed"
    assert len(google.events) == 1  # the same event was found and reused
    assert len(google.inserts()) == 1
    with sqlite_factory() as session:
        assert len(session.scalars(select(Appointment)).all()) == 1


def test_a_failure_before_anything_exists_can_be_retried_with_the_same_key(
    client, google, resend
):
    customer = make_customer(client)
    body = booking(customer)
    google.timeout_after_insert = 0
    google.fail_with = Reply(503, {"error": {"errors": [{"reason": "backendError"}]}})

    failed = book(client, body)
    google.fail_with = None
    retry = book(client, body)

    assert (
        failed.status_code == 503 and failed.json()["error"] == "calendar_unavailable"
    )
    assert (
        retry.status_code in (200, 201)
        and retry.json()["booking_status"] == "confirmed"
    )
    assert len(google.events) == 1


def test_the_same_key_for_a_different_time_is_a_conflict(client, google, resend):
    customer = make_customer(client)
    body = booking(customer)
    book(client, body)

    other = book(client, {**body, "selected_start": at(MONDAY, "15:00")})

    assert other.status_code == 409 and other.json()["error"] == "idempotency_conflict"
    assert len(google.events) == 1


# ---- 4. every booking has its own Meet link ----------------------------------------------------------


def test_each_appointment_gets_its_own_meet_conference(client, google, resend):
    first = make_customer(client)
    second = make_customer(
        client, full_name="Kamal Silva", email="kamal@example.com", phone="+94779876543"
    )

    one = book(client, booking(first, start=at(MONDAY, "10:00")))
    two = book(client, booking(second, start=at(MONDAY, "11:00")))

    assert one.json()["meet_url"] != two.json()["meet_url"]
    assert one.json()["google_event_id"] != two.json()["google_event_id"]
    ids = [
        c["json"]["conferenceData"]["createRequest"]["requestId"]
        for c in google.inserts()
    ]
    assert len(set(ids)) == 2
    assert google.meet_count == 2


def test_the_meet_link_is_waited_for_and_read_from_the_event(client, google, resend):
    customer = make_customer(client)
    google.meet_mode = "pending_then_success"

    response = book(client, booking(customer))

    assert response.status_code == 201
    assert response.json()["meet_url"] == "https://meet.google.com/aaa-bbbb-001"
    assert len(google.method_calls("GET")) >= 3  # polled until the link was ready
    assert len(google.invitations()) == 1


def test_a_meet_link_that_never_becomes_ready_is_not_a_confirmed_booking(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    google.meet_mode = "pending_then_success"
    google.polls_needed = 10**6  # Google never finishes within our wait

    response = book(client, booking(customer))

    assert response.status_code == 503
    assert response.json()["booking_status"] == "pending"
    assert google.invitations() == [] and resend.sent == []
    with sqlite_factory() as session:
        row = session.scalars(select(Appointment)).one()
    assert row.status == "pending" and row.meet_url is None
    assert row.customer_invitation_status == "pending"


def test_a_meet_failure_is_not_confirmed_and_sends_no_invitation(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    google.meet_mode = "failure"

    response = book(client, booking(customer))

    assert response.status_code == 502 and response.json()["error"] == "meet_failed"
    assert response.json()["booking_status"] == "failed"
    assert google.invitations() == [] and resend.sent == []
    assert "meet.google.com" not in response.text
    with sqlite_factory() as session:
        row = session.scalars(select(Appointment)).one()
    assert (
        row.status == "failed"
        and row.failure_reason == "meet_failed"
        and row.meet_url is None
    )


def test_an_event_without_conference_data_gets_a_meet_request_afterwards(
    client, google, resend
):
    customer = make_customer(client)
    body = booking(customer)
    google.meet_mode = "none"
    first = book(client, body)  # Google did not start a conference
    google.meet_mode = "success"

    retry = book(client, body)

    assert first.status_code == 503
    assert retry.status_code == 201 and retry.json()["meet_url"].startswith(
        "https://meet.google.com/"
    )
    assert len(google.events) == 1 and len(google.inserts()) == 1


# ---- 5. the customer's invitation ---------------------------------------------------------------------


def test_a_failed_invitation_is_not_a_confirmed_booking_and_can_be_retried(
    client, sqlite_factory, google, resend, monkeypatch
):
    customer = make_customer(client)
    body = booking(customer)
    original = google.request

    def failing(method, url, params=None, json=None, timeout=None):
        if method == "PATCH" and (params or {}).get("sendUpdates") == "all":
            google.calls.append(
                {"method": method, "url": url, "params": params, "json": json}
            )
            return Reply(500, {})
        return original(method, url, params=params, json=json, timeout=timeout)

    monkeypatch.setattr(google, "request", failing)
    failed = book(client, body)
    monkeypatch.setattr(google, "request", original)
    retry = book(client, body)

    assert failed.status_code == 503 and failed.json()["booking_status"] == "pending"
    assert retry.json()["booking_status"] == "confirmed"
    assert retry.json()["customer_invitation_status"] == "sent"
    assert len(google.events) == 1 and len(resend.sent) == 1


# ---- 6 and 7. the internal team email -------------------------------------------------------------------


def test_the_team_email_has_the_agreed_details(client, google, resend):
    customer = make_customer(client)

    response = book(client, booking(customer))

    message = resend.sent[0]
    assert message["url"] == "https://api.resend.com/emails"
    assert message["headers"]["Authorization"] == "Bearer re_test_key_123456"
    assert (
        message["headers"]["Idempotency-Key"]
        == f"booking-{response.json()['appointment_id']}"
    )
    assert message["json"]["from"] == "bookings@example.test"
    text = message["json"]["text"]
    for expected in (
        "Nimal Perera",
        "nimal@example.com",
        "+94771234567",
        "Perera Hotels",
        "ai voice agents",
        "14:00 to 14:30",
        "Asia/Colombo",
        "https://meet.google.com/aaa-bbbb-001",
        "confirmed",
    ):
        assert expected in text
    assert "re_test_key" not in text


def test_a_failed_team_email_keeps_the_booking_and_never_duplicates_it(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    body = booking(customer)
    resend.fail = True

    first = book(client, body)

    assert first.status_code == 201
    assert first.json()["booking_status"] == "confirmed"
    assert first.json()["team_notification_status"] == "failed"
    assert first.json()["customer_invitation_status"] == "sent"

    resend.fail = False
    retry = book(client, body)  # the same booking again: only the email is retried

    assert retry.status_code == 200
    assert retry.json()["team_notification_status"] == "sent"
    assert (
        len(google.events) == 1
        and len(google.inserts()) == 1
        and len(google.invitations()) == 1
    )
    assert len(resend.sent) == 1
    with sqlite_factory() as session:
        assert len(session.scalars(select(Appointment)).all()) == 1


def test_the_team_email_is_sent_only_once(client, google, resend):
    customer = make_customer(client)
    body = booking(customer)

    for _ in range(3):
        book(client, body)

    assert len(resend.sent) == 1


def test_without_email_settings_the_booking_works_and_says_not_configured(
    client, google, monkeypatch
):
    monkeypatch.setattr(settings, "resend_api_key", None)
    customer = make_customer(client)

    response = book(client, booking(customer))

    assert response.status_code == 201
    assert response.json()["team_notification_status"] == "not_configured"
    assert response.json()["booking_status"] == "confirmed"


# ---- the request -------------------------------------------------------------------------------------------


def test_a_customer_without_an_email_address_cannot_be_booked(client, google, resend):
    customer = make_customer(client, email=None)

    response = book(client, booking(customer))

    assert response.status_code == 422 and response.json()["error"] == "email_required"
    assert google.calls == []


def test_unknown_customers_and_other_peoples_leads_are_refused(client, google, resend):
    one = make_customer(client)
    two = make_customer(
        client, full_name="Kamal Silva", email="kamal@example.com", phone="+94779876543"
    )

    unknown = book(client, booking(one, customer_id=str(uuid.uuid4())))
    foreign_lead = book(client, booking(one, lead_id=two["lead_id"]))
    no_lead = book(client, {**booking(one), "lead_id": None})

    assert (
        unknown.status_code == 404 and unknown.json()["error"] == "customer_not_found"
    )
    assert (
        foreign_lead.status_code == 404
        and foreign_lead.json()["error"] == "lead_not_found"
    )
    assert no_lead.status_code == 201


@pytest.mark.parametrize(
    "changes",
    [
        {"selected_start": "tomorrow at two"},
        {"selected_start": 1700000000},
        {"timezone": "Not/AZone"},
        {"timezone": None},
        {"duration_minutes": 5},
        {"duration_minutes": "30"},
        {"duration_minutes": True},
        {"idempotency_key": "not-a-uuid"},
        {"customer_id": "123"},
        {"unknown_field": 1},
    ],
)
def test_invalid_requests_are_rejected_without_echoing_them(
    client, google, resend, changes
):
    customer = make_customer(client)

    response = book(client, {**booking(customer), **changes})

    assert (
        response.status_code == 422 and response.json()["error"] == "validation_error"
    )
    assert "tomorrow at two" not in response.text
    assert google.calls == []


@pytest.mark.parametrize(
    "headers", [{}, {"X-Agent-API-Key": "wrong-key-0123456789abcdef"}]
)
def test_the_agent_key_is_required(client, google, resend, headers):
    customer = make_customer(client)

    response = book(client, booking(customer), headers=headers)

    assert response.status_code == 401
    assert google.calls == []


def test_an_unauthorized_calendar_is_reported_without_details(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)
    google.fail_with = Reply(401, {"error": {"errors": [{"reason": "authError"}]}})

    response = book(client, booking(customer))

    assert (
        response.status_code == 503
        and response.json()["error"] == "calendar_not_authorized"
    )
    assert "uv run" not in response.text and "token" not in response.text.lower()
    with sqlite_factory() as session:
        assert session.scalars(select(Appointment)).all() == []


def test_unset_working_days_mean_booking_is_not_set_up(
    client, google, resend, monkeypatch
):
    customer = make_customer(client)
    monkeypatch.setattr(settings, "business_working_days", None)

    response = book(client, booking(customer))

    assert (
        response.status_code == 503
        and response.json()["error"] == "calendar_not_configured"
    )


def test_no_secrets_or_raw_google_text_leave_the_api(client, google, resend):
    customer = make_customer(client)
    google.fail_with = Reply(
        500,
        {
            "error": {
                "message": "SECRET INTERNAL DETAIL",
                "errors": [{"reason": "backendError"}],
            }
        },
    )

    response = book(client, booking(customer))

    assert "SECRET" not in response.text and "re_test_key" not in response.text


def test_the_new_code_never_deletes_events():
    from pathlib import Path

    import app.booking as booking_module

    source = Path(booking_module.__file__).read_text(encoding="utf-8")
    calendar_source = Path(gcal.__file__).read_text(encoding="utf-8")

    assert '"DELETE"' not in source and '"DELETE"' not in calendar_source
    assert Customer is not None


# ---- the invitation goes to the address the customer chose, which is only a recipient ---------------------------


def test_an_invitation_email_receives_the_google_invitation_not_the_customers_own(
    client, sqlite_factory, google, resend
):
    customer = make_customer(client)  # account email: nimal@example.com
    body = booking(customer, invitation_email="Nimal.Work@Company.com")

    response = book(client, body)

    assert response.status_code == 201
    assert response.json()["invitation_email"] == "nimal.work@company.com"
    invitation = google.invitations()[0]["json"]["attendees"]
    assert [a["email"] for a in invitation] == ["nimal.work@company.com"]
    assert (
        "nimal@example.com" not in str(google.invitations())
        and "nimal.work@company.com" in google.inserts()[0]["json"]["description"]
    )
    with sqlite_factory() as session:
        row = session.scalars(select(Appointment)).one()
        owner = session.get(Customer, row.customer_id)
    assert row.invitation_email == "nimal.work@company.com"
    assert (
        owner.email == "nimal@example.com"
    )  # the customer's own email is never replaced


def test_without_an_invitation_email_the_customers_own_email_is_used(
    client, google, resend
):
    customer = make_customer(client)

    response = book(client, booking(customer))

    assert response.json()["invitation_email"] == "nimal@example.com"
    assert [a["email"] for a in google.invitations()[0]["json"]["attendees"]] == [
        "nimal@example.com"
    ]


def test_a_customer_with_only_a_phone_can_be_booked_with_a_chosen_invitation_email(
    client, google, resend
):
    customer = make_customer(client, email=None)

    response = book(client, booking(customer, invitation_email="me@example.org"))

    assert (
        response.status_code == 201
        and response.json()["invitation_email"] == "me@example.org"
    )


@pytest.mark.parametrize("bad", ["not-an-email", "a@", "x" * 300 + "@example.com"])
def test_an_invalid_invitation_email_is_rejected_before_anything_happens(
    client, google, resend, bad
):
    customer = make_customer(client)

    response = book(client, booking(customer, invitation_email=bad))

    assert response.status_code == 422 and google.calls == []
    assert bad not in response.text


def test_repeating_a_booking_with_an_invitation_email_sends_one_invitation(
    client, google, resend
):
    customer = make_customer(client)
    body = booking(customer, invitation_email="work@company.com")

    first, again = book(client, body), book(client, body)

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["invitation_email"] == "work@company.com"
    assert (
        len(google.invitations()) == 1
        and len(google.inserts()) == 1
        and len(resend.sent) == 1
    )


def test_the_team_email_names_the_invitation_address(client, google, resend):
    customer = make_customer(client)

    book(client, booking(customer, invitation_email="work@company.com"))

    text = resend.sent[0]["json"]["text"]
    assert (
        "Invitation sent to: work@company.com" in text
        and "Email: nimal@example.com" in text
    )


def test_a_failed_team_email_still_returns_the_confirmed_booking_with_its_invitation_address(
    client, google, resend
):
    customer = make_customer(client)
    resend.fail = True

    response = book(client, booking(customer, invitation_email="work@company.com"))

    data = response.json()
    assert response.status_code == 201 and data["booking_status"] == "confirmed"
    assert (
        data["team_notification_status"] == "failed"
        and data["customer_invitation_status"] == "sent"
    )
    assert data["invitation_email"] == "work@company.com" and data["meet_url"]


def test_the_confirmed_email_is_the_invitation_recipient_even_when_the_customer_record_holds_an_older_one(
    client, sqlite_factory, google, resend
):
    """A customer record found by phone keeps its old (e.g. misheard) email, as the capture rules intend.
    The booking must still invite the address the customer confirmed, and create nothing extra."""

    old = make_customer(client, email="jjohn.smith@example.com", phone="+94771234567")
    again = client.post(  # the same person, now with the right email, matched by phone
        "/api/leads/capture",
        json={
            "full_name": "Nimal Perera",
            "email": "john.smith@example.com",
            "phone": "+94771234567",
            "preferred_language": "en",
            "contact_consent": True,
            "demo_requested": True,
        },
        headers=HEADERS,
    ).json()
    assert again["customer_id"] == old["customer_id"] and again["notices"] == [
        "existing_contact_not_changed"
    ]

    response = book(client, booking(again, invitation_email="john.smith@example.com"))

    assert (
        response.status_code == 201
        and response.json()["invitation_email"] == "john.smith@example.com"
    )
    assert [a["email"] for a in google.invitations()[0]["json"]["attendees"]] == [
        "john.smith@example.com"
    ]
    with sqlite_factory() as session:
        customers = list(session.scalars(select(Customer)))
        assert (
            len(customers) == 1 and customers[0].email == "jjohn.smith@example.com"
        )  # the record is not rewritten
        assert len(session.scalars(select(Appointment)).all()) == 1
    assert len(google.inserts()) == 1 and len(resend.sent) == 1


# ---- an honest invitation status, and a correct guest list on retry ---------------------------------------------


def test_a_customer_who_owns_the_calendar_is_told_it_is_on_their_calendar_not_that_an_email_was_sent(
    client, google, resend
):
    customer = make_customer(client)  # nimal@example.com
    google.organizer = (
        "nimal@example.com"  # the connected calendar is the customer's own account
    )

    response = book(client, booking(customer))

    data = response.json()
    assert response.status_code == 201 and data["booking_status"] == "confirmed"
    assert data["customer_invitation_status"] == "on_calendar"
    assert (
        google.invitations() == []
    )  # nothing is sent to the owner about their own event
    assert (
        data["meet_url"] and len(resend.sent) == 1
    )  # the Meet link and the internal email are unaffected


def test_a_customer_who_is_not_the_organizer_gets_an_invitation_request_marked_sent(
    client, google, resend
):
    customer = make_customer(client)
    google.organizer = "calendar.owner@company.test"

    data = book(client, booking(customer)).json()

    invitation = google.invitations()
    assert data["customer_invitation_status"] == "sent" and len(invitation) == 1
    assert [a["email"] for a in invitation[0]["json"]["attendees"]] == [
        "nimal@example.com"
    ]
    assert (
        invitation[0]["params"]["sendUpdates"] == "all"
        and invitation[0]["params"]["conferenceDataVersion"] == 1
    )


def _fail_the_invitation_once(client, google, monkeypatch, customer, **overrides):
    """Book, but let Google refuse the invitation step, leaving a pending booking and its event."""

    body = booking(customer, **overrides)
    original = google.request

    def failing(method, url, params=None, json=None, timeout=None):
        if method == "PATCH" and (params or {}).get("sendUpdates") == "all":
            return Reply(500, {})
        return original(method, url, params=params, json=json, timeout=timeout)

    monkeypatch.setattr(google, "request", failing)
    assert book(client, body).status_code == 503
    monkeypatch.setattr(google, "request", original)
    return body


def test_a_retry_replaces_the_customers_old_profile_address_and_keeps_every_other_guest(
    client, google, resend, monkeypatch
):
    customer = make_customer(client)  # profile email nimal@example.com
    body = _fail_the_invitation_once(
        client, google, monkeypatch, customer, invitation_email="chosen@workmail.com"
    )
    event = next(iter(google.events.values()))
    event[
        "attendees"
    ] = [  # as left by an earlier attempt: an employee, and the old profile address
        {"email": "employee@taskforce.test", "displayName": "Staff"},
        {"email": "nimal@example.com"},
    ]
    meet_before, event_id = (
        google._view(event)["conferenceData"]["entryPoints"][0]["uri"],
        event["id"],
    )

    response = book(client, body)

    assert (
        response.status_code == 201
        and response.json()["invitation_email"] == "chosen@workmail.com"
    )
    assert [a["email"] for a in event["attendees"]] == [
        "employee@taskforce.test",
        "chosen@workmail.com",
    ]
    assert (
        len(google.events) == 1
        and len(google.inserts()) == 1
        and event["id"] == event_id
    )  # no second event
    assert (
        google._view(event)["conferenceData"]["entryPoints"][0]["uri"] == meet_before
    )  # same Meet link


def test_the_organizer_and_unrelated_guests_are_never_removed(
    client, google, resend, monkeypatch
):
    customer = make_customer(client)
    google.organizer = (
        "nimal@example.com"  # the profile address is ALSO the organizer here
    )
    body = _fail_the_invitation_once(
        client, google, monkeypatch, customer, invitation_email="chosen@workmail.com"
    )
    event = next(iter(google.events.values()))
    event["attendees"] = [
        {"email": "nimal@example.com", "organizer": True},
        {"email": "partner@other.test"},
    ]

    book(client, body)

    assert [a["email"] for a in event["attendees"]] == [
        "nimal@example.com",
        "partner@other.test",
        "chosen@workmail.com",
    ]


def test_without_a_chosen_address_an_existing_attendee_is_left_alone(
    client, google, resend, monkeypatch
):
    customer = make_customer(client)
    body = _fail_the_invitation_once(client, google, monkeypatch, customer)
    event = next(iter(google.events.values()))
    event["attendees"] = [
        {"email": "nimal@example.com"},
        {"email": "employee@taskforce.test"},
    ]

    response = book(client, body)

    assert response.json()["customer_invitation_status"] == "sent"
    assert [a["email"] for a in event["attendees"]] == [
        "nimal@example.com",
        "employee@taskforce.test",
    ]


# ---- the separate confirmation email to the customer (off until a verified domain exists) -----------------------


@pytest.fixture
def customer_email_on(monkeypatch):
    monkeypatch.setattr(settings, "customer_confirmation_email_enabled", True)
    monkeypatch.setattr(
        settings,
        "customer_confirmation_from_email",
        "TaskForce AI <bookings@mail.example.test>",
    )


def _to_customers(resend):
    return [
        m
        for m in resend.sent
        if m["headers"]["Idempotency-Key"].startswith("customer-booking")
    ]


def test_the_customer_email_is_off_by_default_and_nothing_extra_is_sent(
    client, google, resend
):
    customer = make_customer(client)

    data = book(client, booking(customer)).json()

    assert data["customer_email_status"] == "disabled" and _to_customers(resend) == []
    assert len(resend.sent) == 1  # only the internal email


def test_the_customer_gets_one_confirmation_at_the_confirmed_address(
    client, google, resend, customer_email_on
):
    customer = make_customer(client)
    body = booking(customer, invitation_email="chosen@workmail.com")

    first, again = book(client, body), book(client, body)

    sent = _to_customers(resend)
    assert (
        first.json()["customer_email_status"] == "sent"
        and again.json()["customer_email_status"] == "sent"
    )
    assert (
        len(sent) == 1 and len(resend.sent) == 2
    )  # one internal, one customer, however often it is repeated
    message = sent[0]["json"]
    assert message["to"] == [
        "chosen@workmail.com"
    ]  # the confirmed address, not the profile email
    assert message["from"] == "TaskForce AI <bookings@mail.example.test>"
    assert (
        sent[0]["headers"]["Idempotency-Key"]
        == f"customer-booking-{first.json()['appointment_id']}"
    )
    for expected in (
        "Nimal Perera",
        first.json()["appointment_id"],
        "14:00 to 14:30 (Asia/Colombo)",
        first.json()["meet_url"],
    ):
        assert expected in message["text"] and expected in message["html"]
    assert "nimal@example.com" not in str(message)


def test_the_customer_email_never_uses_the_resend_test_sender(
    client, google, resend, monkeypatch
):
    monkeypatch.setattr(settings, "customer_confirmation_email_enabled", True)
    monkeypatch.setattr(
        settings, "customer_confirmation_from_email", "onboarding@resend.dev"
    )
    customer = make_customer(client)

    data = book(client, booking(customer)).json()

    assert data["customer_email_status"] == "disabled" and _to_customers(resend) == []


def test_the_customer_email_needs_a_sender_address_and_a_key(
    client, google, resend, monkeypatch
):
    monkeypatch.setattr(
        settings, "customer_confirmation_email_enabled", True
    )  # but no sender set
    customer = make_customer(client)

    assert book(client, booking(customer)).json()["customer_email_status"] == "disabled"


def test_a_failed_customer_email_keeps_the_booking_and_a_repeat_sends_it_once(
    client, sqlite_factory, google, resend, customer_email_on
):
    customer = make_customer(client)
    body = booking(customer)
    resend.fail_customer = True

    first = book(client, body)

    assert first.status_code == 201 and first.json()["booking_status"] == "confirmed"
    assert (
        first.json()["customer_email_status"] == "failed"
        and first.json()["customer_invitation_status"] == "sent"
    )
    assert (
        first.json()["team_notification_status"] == "sent"
        and len(google.inserts()) == 1
    )

    resend.fail_customer = False
    retry = book(client, body)  # the same booking again: only the email is retried

    assert retry.status_code == 200 and retry.json()["customer_email_status"] == "sent"
    assert (
        len(_to_customers(resend)) == 1
        and len(google.inserts()) == 1
        and len(google.invitations()) == 1
    )
    with sqlite_factory() as session:
        assert len(session.scalars(select(Appointment)).all()) == 1


def test_the_customer_email_is_independent_of_the_calendar_invitation_status(
    client, google, resend, customer_email_on
):
    customer = make_customer(client)
    google.organizer = "nimal@example.com"  # on_calendar: Google sends no email

    data = book(client, booking(customer)).json()

    assert (
        data["customer_invitation_status"] == "on_calendar"
        and data["customer_email_status"] == "sent"
    )


def test_appointments_confirmed_before_the_feature_was_enabled_are_never_emailed_later(
    client, google, resend, monkeypatch
):
    customer = make_customer(client)
    body = booking(customer)
    book(client, body)  # confirmed while the feature was off
    monkeypatch.setattr(settings, "customer_confirmation_email_enabled", True)
    monkeypatch.setattr(
        settings, "customer_confirmation_from_email", "bookings@mail.example.test"
    )

    again = book(client, body)

    assert (
        again.json()["customer_email_status"] == "disabled"
        and _to_customers(resend) == []
    )
