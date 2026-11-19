"""The booking rules, tested WITHOUT LiveKit: no voice session, no Assistant, no network.

BookingFlow (booking_service.py) is given a fake saved-customer state, a fake on-screen contact, a
fixed clock and a replaced backend call. The Assistant tool tests in test_booking_tool.py cover the
same rules through the real tool.
"""

import uuid
from datetime import date
from types import SimpleNamespace

import pytest

import booking_service
from booking_service import BookingFlow

BACKEND = "http://backend.example.test"
TODAY = date(2026, 11, 16)
CUSTOMER, LEAD = str(uuid.uuid4()), str(uuid.uuid4())


class FakeContact:
    def __init__(self, web: bool = False, confirmed=None) -> None:
        self.web = web
        self.confirmed = confirmed
        self.interested_service = "ai_voice_agents"
        self.shown: list[dict] = []

    async def show_booking(self, record: dict, service=None):
        self.shown.append(record)


class FakeTracker:
    def __init__(self) -> None:
        self.booked_ids: list[str] = []

    def booked(self, appointment_id: str) -> None:
        self.booked_ids.append(appointment_id)


class FakeBackend:
    def __init__(self) -> None:
        self.payloads: list[dict] = []
        self.answer = "BOOKED: the demonstration is booked."
        self.appointment_id: str | None = "appointment-1"

    async def __call__(self, base_url, api_key, payload, record=None):
        assert base_url == BACKEND and api_key == "key-for-tests"
        self.payloads.append(dict(payload))
        if self.appointment_id and record is not None:
            record["appointment_id"] = self.appointment_id
            record["body"] = {"appointment_id": self.appointment_id}
        return self.answer


@pytest.fixture
def backend(monkeypatch) -> FakeBackend:
    monkeypatch.setenv("BACKEND_API_URL", BACKEND)
    monkeypatch.setenv("AGENT_API_KEY", "key-for-tests")
    fake = FakeBackend()
    monkeypatch.setattr(booking_service, "post_booking", fake)
    return fake


def make(contact=None, saved: bool = True):
    lead = SimpleNamespace(customer_id=CUSTOMER if saved else None, lead_id=LEAD if saved else None)
    tracker = FakeTracker()
    contact = contact or FakeContact()
    flow = BookingFlow(lead=lead, contact=contact, tracker=lambda: tracker, today=lambda: TODAY)
    protected: list[bool] = []
    return flow, contact, tracker, protected


async def book(flow, protected, day="2026-11-23", time="14:00", confirmed=True):
    return await flow.book(day, time, confirmed, protect=lambda: protected.append(True))


async def test_nothing_is_booked_without_the_customers_explicit_yes(backend):
    flow, _, _, protected = make()

    result = await book(flow, protected, confirmed=False)

    assert result.startswith("NOT BOOKED") and backend.payloads == [] and protected == []


@pytest.mark.parametrize(
    ("day", "time"),
    [("2026-11-15", "14:00"), ("not a date", "14:00"), ("2026-11-23", "25:00"), ("2026-11-23", "2pm"), ("2026-11-23", "")],
)
async def test_a_past_or_unclear_date_or_time_is_refused(backend, day, time):
    flow, _, _, protected = make()

    result = await book(flow, protected, day=day, time=time)

    assert result.startswith("NOT BOOKED") and backend.payloads == []


async def test_today_is_allowed_and_the_clock_is_the_injected_one(backend):
    flow, _, _, protected = make()

    assert (await book(flow, protected, day=TODAY.isoformat())).startswith("BOOKED")


async def test_the_customers_details_must_be_saved_in_this_call_first(backend):
    flow, _, _, protected = make(saved=False)

    result = await book(flow, protected)

    assert result.startswith("NOT BOOKED") and "capture_customer_lead" in result
    assert backend.payloads == []


async def test_on_a_website_call_the_screen_confirmation_comes_first(backend):
    flow, _, _, protected = make(FakeContact(web=True, confirmed=None))

    result = await book(flow, protected)

    assert result.startswith("NOT BOOKED") and "confirm_contact_on_screen" in result
    assert backend.payloads == []


async def test_without_a_backend_address_or_key_nothing_is_booked(monkeypatch):
    monkeypatch.delenv("BACKEND_API_URL", raising=False)
    monkeypatch.delenv("AGENT_API_KEY", raising=False)
    flow, _, _, protected = make()

    assert (await book(flow, protected)).startswith("NOT BOOKED")


async def test_a_booking_sends_the_saved_customer_the_slot_and_protects_the_write(backend):
    flow, _, tracker, protected = make()

    result = await book(flow, protected, day="2026-11-23", time="9:05")

    sent = backend.payloads[0]
    assert result.startswith("BOOKED") and protected == [True]
    assert (sent["customer_id"], sent["lead_id"]) == (CUSTOMER, LEAD)
    assert sent["selected_start"] == "2026-11-23T09:05:00" and sent["timezone"] == "Asia/Colombo"
    assert tracker.booked_ids == ["appointment-1"]
    assert "invitation_email" not in sent  # nothing was confirmed on screen


async def test_the_invitation_goes_to_the_address_confirmed_on_screen(backend):
    confirmed = SimpleNamespace(email="login@example.com", invitation_email="invite@example.com")
    flow, contact, _, protected = make(FakeContact(web=True, confirmed=confirmed))

    await book(flow, protected)

    assert backend.payloads[0]["invitation_email"] == "invite@example.com"
    assert len(contact.shown) == 1  # the confirmation card is shown only for a real booking


async def test_a_retry_of_the_same_slot_carries_the_same_key_a_new_slot_a_new_one(backend):
    flow, _, _, protected = make()

    await book(flow, protected, time="14:00")
    await book(flow, protected, time="14:00")
    await book(flow, protected, time="15:00")

    keys = [p["idempotency_key"] for p in backend.payloads]
    assert keys[0] == keys[1] != keys[2]
    uuid.UUID(keys[0])


async def test_a_refused_booking_records_nothing_and_shows_no_card(backend):
    backend.answer = "NOT BOOKED: that time is no longer available."
    backend.appointment_id = None
    flow, contact, tracker, protected = make(FakeContact(web=True, confirmed=SimpleNamespace(email="a@example.com", invitation_email=None)))

    result = await book(flow, protected)

    assert result.startswith("NOT BOOKED")
    assert tracker.booked_ids == [] and contact.shown == []


async def test_availability_refuses_an_unclear_date_without_asking_the_backend(backend, monkeypatch):
    called = []

    async def fetch(*args):
        called.append(args)
        return "FREE TIMES"

    monkeypatch.setattr(booking_service, "fetch_availability", fetch)
    flow, _, _, _ = make()

    assert (await flow.availability("next tuesday", None)).startswith("NOT AVAILABLE")
    assert (await flow.availability("2026-1-5", None)).startswith("NOT AVAILABLE")
    assert called == []


async def test_availability_passes_only_a_recognised_part_of_the_day(backend, monkeypatch):
    seen = []

    async def fetch(base_url, key, requested_date, period):
        seen.append((requested_date, period))
        return "FREE TIMES"

    monkeypatch.setattr(booking_service, "fetch_availability", fetch)
    flow, _, _, _ = make()

    await flow.availability("2026-11-23", " Morning ")
    await flow.availability("2026-11-23", "teatime")
    await flow.availability("2026-11-23", None)

    assert seen == [("2026-11-23", "morning"), ("2026-11-23", None), ("2026-11-23", None)]


@pytest.mark.parametrize(
    ("status", "body", "starts"),
    [
        (409, {"error": "slot_unavailable"}, "NOT BOOKED"),
        (422, {"error": "email_required"}, "NOT BOOKED"),
        (503, {}, "NOT BOOKED"),
        (200, {"success": True, "booking_status": "pending"}, "NOT BOOKED"),
    ],
)
def test_backend_answers_never_pass_raw_text_to_the_customer(status, body, starts):
    guidance = booking_service.booking_guidance(status, {**body, "message": "SECRET INTERNAL DETAIL"})

    assert guidance.startswith(starts) and "SECRET INTERNAL DETAIL" not in guidance
