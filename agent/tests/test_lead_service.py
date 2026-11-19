"""The lead-saving rules, tested WITHOUT LiveKit: no voice session, no Assistant, no network.

LeadCapture (lead_service.py) is given a fake on-screen contact, a language and a tracker, and the
backend call is replaced. The Assistant tool tests in test_lead_capture_tool.py still cover the same
rules through the real tool; these show they hold on their own.
"""

import uuid

import pytest

import lead_service
from lead_service import LeadCapture, LeadOutcome

BACKEND = "http://backend.example.test"


class FakeContact:
    """The part of the on-screen contact confirmation that LeadCapture uses."""

    def __init__(self, web: bool = False, trusted: dict | None = None) -> None:
        self.web = web
        self.interested_service: str | None = None
        self._trusted = trusted
        self.saved_to_account: list[bool] = []

    def values_for_capture(self):
        return self._trusted

    async def save_to_account(self, *, permission: bool):
        self.saved_to_account.append(permission)


class FakeTracker:
    def __init__(self) -> None:
        self.saved: list[tuple[str, str]] = []

    def customer_saved(self, customer_id: str, lead_id: str) -> None:
        self.saved.append((customer_id, lead_id))


class FakeBackend:
    """Replaces post_lead: records every payload and answers with the queued outcomes."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []
        self.outcomes: list[LeadOutcome] = []

    async def __call__(self, base_url: str, api_key: str, payload: dict) -> LeadOutcome:
        assert base_url == BACKEND and api_key == "key-for-tests"
        self.payloads.append(dict(payload))
        if self.outcomes:
            return self.outcomes.pop(0)
        return LeadOutcome(
            saved=True,
            code="recorded",
            guidance="SAVED: recorded.",
            customer_id=str(uuid.uuid4()),
            lead_id=str(uuid.uuid4()),
        )


@pytest.fixture
def backend(monkeypatch) -> FakeBackend:
    monkeypatch.setenv("BACKEND_API_URL", BACKEND)
    monkeypatch.setenv("AGENT_API_KEY", "key-for-tests")
    fake = FakeBackend()
    monkeypatch.setattr(lead_service, "post_lead", fake)
    return fake


def make(contact: FakeContact | None = None, language: str = "en"):
    tracker = FakeTracker()
    contact = contact or FakeContact()
    leads = LeadCapture(contact=contact, language=lambda: language, tracker=lambda: tracker)
    return leads, contact, tracker


def details(**overrides) -> dict:
    base = {
        "full_name": "Nimal Perera",
        "permission": True,
        "confirmed": True,
        "email": "nimal@example.com",
        "phone": None,
        "company_name": None,
        "enquiry_type": None,
        "interested_service": None,
        "enquiry_notes": None,
        "demo_requested": False,
        "follow_up_requested": False,
        "contact_choice": None,
    }
    base.update(overrides)
    return base


async def test_nothing_is_sent_without_permission_or_confirmation(backend):
    leads, _, _ = make()

    no_permission = await leads.capture(**details(permission=False))
    not_confirmed = await leads.capture(**details(confirmed=False))

    assert no_permission.startswith("NOT SAVED") and not_confirmed.startswith("NOT SAVED")
    assert backend.payloads == []
    assert leads.saved == set() and leads.keys == {}


async def test_a_name_and_one_way_to_reach_the_customer_are_required(backend):
    leads, _, _ = make()

    assert (await leads.capture(**details(full_name=" A "))).startswith("NOT SAVED")
    assert (await leads.capture(**details(email="  ", phone=None))).startswith("NOT SAVED")
    assert backend.payloads == []


async def test_without_a_backend_address_or_key_nothing_is_sent_and_claude_is_told_it_failed(monkeypatch):
    monkeypatch.delenv("BACKEND_API_URL", raising=False)
    monkeypatch.delenv("AGENT_API_KEY", raising=False)
    leads, _, _ = make()

    guidance = await leads.capture(**details())

    assert guidance.startswith("NOT SAVED")
    assert "Never say or imply that the enquiry was saved" in guidance


async def test_the_payload_has_the_agreed_fields_and_the_conversation_language(backend):
    leads, _, _ = make(language="ta")

    await leads.capture(**details(phone="0771234567", phone_confirmed=True, enquiry_notes=" wants a demo "))

    sent = backend.payloads[0]
    assert sent["source"] == "voice_agent" and sent["contact_consent"] is True
    assert sent["preferred_language"] == "ta"
    assert sent["phone_confirmed"] is True and sent["enquiry_notes"] == "wants a demo"
    assert "idempotency_key" in sent
    assert "company_name" not in sent  # blanks are "not given", never sent


async def test_a_confirmed_phone_flag_is_never_sent_without_a_phone_number(backend):
    leads, _, _ = make()

    await leads.capture(**details(phone=None, phone_confirmed=True))

    assert "phone_confirmed" not in backend.payloads[0]


async def test_on_a_website_call_only_what_the_customer_confirmed_on_screen_is_saved(backend):
    contact = FakeContact(
        web=True,
        trusted={
            "full_name": "Screen Name",
            "email": "screen@example.com",
            "phone": None,
            "company_name": "Screen Co",
            "phone_confirmed": False,
        },
    )
    leads, _, _ = make(contact)

    await leads.capture(**details(full_name="What Claude Remembered", email="claude@example.com", interested_service="ai_voice_agents"))

    sent = backend.payloads[0]
    assert (sent["full_name"], sent["email"], sent["company_name"]) == ("Screen Name", "screen@example.com", "Screen Co")
    assert contact.interested_service == "ai_voice_agents"


async def test_on_a_website_call_nothing_is_saved_until_the_screen_is_confirmed(backend):
    leads, _, _ = make(FakeContact(web=True, trusted=None))

    guidance = await leads.capture(**details())

    assert guidance.startswith("NOT SAVED") and "confirm_contact_on_screen" in guidance
    assert backend.payloads == []


async def test_a_saved_customer_is_remembered_reported_and_the_account_is_updated(backend):
    leads, contact, tracker = make()

    guidance = await leads.capture(**details())

    assert guidance.startswith("SAVED")
    assert leads.customer_id and leads.lead_id
    assert tracker.saved == [(leads.customer_id, leads.lead_id)]
    assert contact.saved_to_account == [True]


async def test_the_same_enquiry_is_saved_once_per_call(backend):
    leads, _, _ = make()

    first = await leads.capture(**details())
    again = await leads.capture(**details(full_name="  nimal   PERERA "))  # spacing and case do not matter

    assert first.startswith("SAVED") and "already recorded" in again
    assert len(backend.payloads) == 1


async def test_a_retry_after_a_failure_reuses_the_key_so_nothing_is_duplicated(backend):
    leads, _, _ = make()
    backend.outcomes = [lead_service.lead_unconfirmed()]

    failed = await leads.capture(**details())
    retried = await leads.capture(**details())

    assert failed.startswith("NOT SAVED") and retried.startswith("SAVED")
    assert backend.payloads[0]["idempotency_key"] == backend.payloads[1]["idempotency_key"]
    assert leads.keys == {}  # the key is forgotten once the save succeeded


async def test_a_failed_save_leaves_no_customer_behind(backend):
    leads, contact, tracker = make()
    backend.outcomes = [lead_service.lead_unavailable()]

    await leads.capture(**details())

    assert leads.customer_id is None and leads.lead_id is None
    assert tracker.saved == [] and contact.saved_to_account == []


def test_the_fallback_contact_is_only_offered_when_the_company_approved_one(monkeypatch):
    monkeypatch.delenv("LEAD_FALLBACK_CONTACT", raising=False)
    assert "alternative" not in lead_service.lead_unavailable().guidance

    monkeypatch.setenv("LEAD_FALLBACK_CONTACT", "the front desk")
    assert "the front desk" in lead_service.lead_unavailable().guidance


def test_an_unrecognised_choice_counts_as_not_given():
    assert lead_service.one_of("Demo Request", lead_service.ENQUIRY_TYPES) == "demo_request"
    assert lead_service.one_of("something odd", lead_service.ENQUIRY_TYPES) is None
    assert lead_service.one_of(None, lead_service.ENQUIRY_TYPES) is None


def test_the_fingerprint_ignores_spelling_but_not_content():
    one = lead_service.lead_fingerprint({"full_name": "Nimal  Perera", "phone": "077 123 4567"})
    two = lead_service.lead_fingerprint({"full_name": "nimal perera", "phone": "0771234567"})
    other = lead_service.lead_fingerprint({"full_name": "Kamal Perera", "phone": "0771234567"})

    assert one == two != other
