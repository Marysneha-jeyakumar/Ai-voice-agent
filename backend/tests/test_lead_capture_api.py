"""POST /api/leads/capture, tested through the real FastAPI app.

The database is an in-memory SQLite copy of the real tables (conftest.py). The same
rules are repeated on real PostgreSQL in test_lead_capture_postgres.py.
"""

import logging
import uuid

import main
import pytest
from app.config import settings
from app.db import session as db_session
from app.db.models import Customer, Lead
from app.leads import service
from fastapi.testclient import TestClient
from lead_helpers import AGENT_KEY, make_client
from pydantic import SecretStr
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

URL = "/api/leads/capture"
HEADERS = {"X-Agent-API-Key": AGENT_KEY}


def payload(**overrides) -> dict:
    body = {
        "full_name": "Nimal Perera",
        "email": "nimal@example.com",
        "phone": "077 123 4567",
        "preferred_language": "en",
        "contact_consent": True,
    }
    body.update(overrides)
    return {key: value for key, value in body.items() if value is not ...}


def capture(client, body=None, headers=HEADERS, **overrides):
    return client.post(
        URL, json=payload(**overrides) if body is None else body, headers=headers
    )


def count(factory, model) -> int:
    with factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def errors_by_field(response) -> dict[str, str]:
    return {item["field"]: item["message"] for item in response.json()["errors"]}


def add_customer(factory, **values) -> uuid.UUID:
    values = {"full_name": "Existing Person", "contact_consent": True, **values}
    with factory() as session:
        customer = Customer(**values)
        session.add(customer)
        session.commit()
        return customer.id


# ---- 1. a new customer ----------------------------------------------------------


def test_a_new_customer_and_lead_are_created(client, sqlite_factory):
    response = capture(
        client,
        company_name="Perera Hotels",
        interested_service="ai_voice_agents",
        enquiry_notes="Wants a reservation agent.",
        demo_requested=True,
        follow_up_requested=True,
    )

    assert response.status_code == 201
    body = response.json()
    assert body["success"] is True
    assert body["lead_status"] == "demo_requested"
    assert body["message"]
    assert body["notices"] == []
    uuid.UUID(body["customer_id"])
    uuid.UUID(body["lead_id"])

    with sqlite_factory() as session:
        customer = session.scalars(select(Customer)).one()
        lead = session.scalars(select(Lead)).one()

        assert str(customer.id) == body["customer_id"]
        assert str(lead.id) == body["lead_id"]
        assert lead.customer_id == customer.id
        assert customer.full_name == "Nimal Perera"
        assert customer.email == "nimal@example.com"
        assert customer.phone == "+94771234567"
        assert customer.company_name == "Perera Hotels"
        assert customer.preferred_language == "en"
        assert customer.contact_consent is True
        assert lead.enquiry_type == "demo_request"
        assert lead.interested_service == "ai_voice_agents"
        assert lead.enquiry_notes == "Wants a reservation agent."
        assert lead.source == "voice_agent"
        assert lead.consent_recorded_at is not None


@pytest.mark.parametrize(
    ("demo", "follow_up", "status", "enquiry_type"),
    [
        (False, False, "new", "general_enquiry"),
        (False, True, "follow_up_required", "follow_up_request"),
        (True, False, "demo_requested", "demo_request"),
        (True, True, "demo_requested", "demo_request"),
    ],
)
def test_the_server_decides_the_lead_status(
    client, sqlite_factory, demo, follow_up, status, enquiry_type
):
    response = capture(client, demo_requested=demo, follow_up_requested=follow_up)

    assert response.json()["lead_status"] == status
    with sqlite_factory() as session:
        assert session.scalars(select(Lead)).one().enquiry_type == enquiry_type


def test_a_chosen_enquiry_type_and_source_are_kept(client, sqlite_factory):
    capture(client, enquiry_type="pricing_enquiry", source="web_form")

    with sqlite_factory() as session:
        lead = session.scalars(select(Lead)).one()

        assert (lead.enquiry_type, lead.source) == ("pricing_enquiry", "web_form")


def test_one_contact_method_is_enough(client, sqlite_factory):
    assert capture(client, phone=None).status_code == 201
    assert (
        capture(
            client, email=None, phone="0712345678", full_name="Kamal Silva"
        ).status_code
        == 201
    )
    assert count(sqlite_factory, Customer) == 2


def test_names_in_tamil_and_sinhala_are_stored_intact(client, sqlite_factory):
    capture(client, full_name="நிமல் பெரேரா", email="ta@example.com", phone=None)
    capture(client, full_name="නිමල් පෙරේරා", email="si@example.com", phone=None)

    with sqlite_factory() as session:
        names = set(session.scalars(select(Customer.full_name)))

    assert names == {"நிமல் பெரேரா", "නිමල් පෙරේරා"}


def test_free_text_is_cleaned(client, sqlite_factory):
    capture(client, company_name="   ", enquiry_notes="line one\x00\x07\nline two")

    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().company_name is None
        assert session.scalars(select(Lead)).one().enquiry_notes == "line one\nline two"


# ---- 2, 3, 4. returning customers -------------------------------------------------


def test_an_existing_customer_gets_a_separate_new_lead(client, sqlite_factory):
    first = capture(client, enquiry_notes="First enquiry").json()
    second = capture(client, enquiry_notes="Second enquiry", demo_requested=True)

    assert second.status_code == 201
    assert second.json()["customer_id"] == first["customer_id"]
    assert second.json()["lead_id"] != first["lead_id"]
    assert second.json()["lead_status"] == "demo_requested"
    assert count(sqlite_factory, Customer) == 1
    assert count(sqlite_factory, Lead) == 2


@pytest.mark.parametrize(
    "spelling", ["nimal@example.com", "  NIMAL@Example.COM  ", "Nimal@example.com"]
)
def test_the_same_email_in_any_spelling_is_the_same_customer(
    client, sqlite_factory, spelling
):
    first = capture(client).json()
    again = capture(client, email=spelling, phone=None).json()

    assert again["customer_id"] == first["customer_id"]
    assert count(sqlite_factory, Customer) == 1


@pytest.mark.parametrize(
    "spelling", ["0771234567", "+94 77 123 4567", "077-123-4567", "0094771234567"]
)
def test_the_same_phone_in_any_format_is_the_same_customer(
    client, sqlite_factory, spelling
):
    first = capture(client).json()
    again = capture(client, email=None, phone=spelling).json()

    assert again["customer_id"] == first["customer_id"]
    assert count(sqlite_factory, Customer) == 1


def test_a_returning_customer_is_matched_by_phone_alone_or_email_alone(client):
    first = capture(client).json()

    by_email = capture(client, phone=None).json()
    by_phone = capture(client, email=None).json()

    assert by_email["customer_id"] == by_phone["customer_id"] == first["customer_id"]


def test_missing_details_are_filled_but_nothing_is_overwritten(client, sqlite_factory):
    add_customer(
        sqlite_factory,
        full_name="Original Name",
        email="nimal@example.com",
        company_name=None,
        preferred_language="si",
    )

    response = capture(
        client,
        full_name="Different Name",
        phone=None,
        company_name="Perera Hotels",
        preferred_language="en",
    )

    assert response.status_code == 201
    with sqlite_factory() as session:
        customer = session.scalars(select(Customer)).one()

        assert customer.full_name == "Original Name"
        assert customer.company_name == "Perera Hotels"  # was empty, so filled
        assert customer.preferred_language == "si"  # was set, so kept


def test_an_existing_company_name_is_never_replaced_or_erased(client, sqlite_factory):
    add_customer(sqlite_factory, email="nimal@example.com", company_name="Old Company")

    capture(client, phone=None, company_name="New Company")
    capture(client, phone=None, company_name=None)

    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().company_name == "Old Company"


def test_a_different_contact_detail_is_never_stored_and_a_notice_is_returned(
    client, sqlite_factory
):
    add_customer(sqlite_factory, email="nimal@example.com", phone="+94771234567")

    other_phone = capture(client, phone="0712345678")
    new_email = capture(client, email="new.address@example.com", phone="0771234567")

    assert other_phone.json()["notices"] == ["existing_contact_not_changed"]
    assert new_email.json()["notices"] == ["existing_contact_not_changed"]
    assert count(sqlite_factory, Customer) == 1
    with sqlite_factory() as session:
        customer = session.scalars(select(Customer)).one()

        assert (customer.email, customer.phone) == ("nimal@example.com", "+94771234567")


def test_an_empty_contact_slot_on_an_existing_profile_is_not_filled(
    client, sqlite_factory
):
    add_customer(sqlite_factory, email="nimal@example.com", phone=None)

    response = capture(client, phone="0771234567")

    assert response.json()["notices"] == ["existing_contact_not_changed"]
    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().phone is None


def test_fresh_consent_switches_contact_consent_back_on(client, sqlite_factory):
    add_customer(sqlite_factory, email="nimal@example.com", contact_consent=False)

    capture(client, phone=None)

    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().contact_consent is True


# ---- 5. conflicting email and phone ---------------------------------------------


@pytest.fixture
def two_customers(sqlite_factory):
    first = add_customer(
        sqlite_factory,
        full_name="Person A",
        email="a@example.com",
        phone="+94771111111",
    )
    second = add_customer(
        sqlite_factory,
        full_name="Person B",
        email="b@example.com",
        phone="+94772222222",
    )
    return first, second


def test_an_email_and_phone_from_different_customers_is_a_conflict(
    client, sqlite_factory, two_customers
):
    response = capture(client, email="a@example.com", phone="+94772222222")

    assert response.status_code == 409
    assert response.json() == {
        "success": False,
        "error": "identity_conflict",
        "message": response.json()["message"],
        "choices": ["email", "phone"],
    }
    assert "b@example.com" not in response.text and "+94772222222" not in response.text


def test_a_conflict_changes_nothing(client, sqlite_factory, two_customers):
    capture(
        client, email="a@example.com", phone="+94772222222", company_name="Sneaky Ltd"
    )

    assert count(sqlite_factory, Lead) == 0
    assert count(sqlite_factory, Customer) == 2
    with sqlite_factory() as session:
        for customer in session.scalars(select(Customer)):
            assert customer.company_name is None
        assert {c.email for c in session.scalars(select(Customer))} == {
            "a@example.com",
            "b@example.com",
        }


@pytest.mark.parametrize(("choice", "owner"), [("email", 0), ("phone", 1)])
def test_the_chosen_contact_method_alone_is_used_afterwards(
    client, sqlite_factory, two_customers, choice, owner
):
    response = capture(
        client, email="a@example.com", phone="+94772222222", contact_choice=choice
    )

    assert response.status_code == 201
    assert response.json()["customer_id"] == str(two_customers[owner])
    assert response.json()["notices"] == []
    assert count(sqlite_factory, Customer) == 2
    assert count(sqlite_factory, Lead) == 1


def test_an_unmatched_chosen_method_creates_a_customer_with_only_that_method(
    client, sqlite_factory, two_customers
):
    response = capture(
        client,
        email="a@example.com",
        phone="+94773333333",
        full_name="Person C",
        contact_choice="phone",
    )

    assert response.status_code == 201
    with sqlite_factory() as session:
        created = session.get(Customer, uuid.UUID(response.json()["customer_id"]))

        assert (created.email, created.phone) == (None, "+94773333333")


def test_a_contact_choice_without_that_detail_is_rejected(client):
    response = capture(client, phone=None, contact_choice="phone")

    assert response.status_code == 422


# ---- 6, 7. missing and invalid details -------------------------------------------


def test_a_missing_name_is_rejected(client, sqlite_factory):
    response = capture(client, full_name=...)

    assert response.status_code == 422
    assert errors_by_field(response)["full_name"] == "This field is required."
    assert count(sqlite_factory, Customer) == 0


@pytest.mark.parametrize("name", ["", "   ", "A"])
def test_a_blank_or_tiny_name_is_rejected(client, name):
    assert capture(client, full_name=name).status_code == 422


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_no_email_and_no_phone_is_rejected(client, sqlite_factory, blank):
    response = capture(client, email=blank, phone=blank)

    assert response.status_code == 422
    assert any("email or a phone" in m for m in errors_by_field(response).values())
    assert count(sqlite_factory, Customer) == 0


@pytest.mark.parametrize(
    "email", ["nimal", "nimal@", "@example.com", "a@@example.com", "no spaces@x.com"]
)
def test_an_invalid_email_is_rejected(client, sqlite_factory, email):
    response = capture(client, email=email)

    assert response.status_code == 422
    assert errors_by_field(response)["email"] == "Enter a valid email address."
    assert count(sqlite_factory, Customer) == 0


@pytest.mark.parametrize("phone", ["abc", "call me", "123", "07712"])
def test_an_invalid_phone_is_rejected(client, phone):
    response = capture(client, phone=phone)

    assert response.status_code == 422
    assert "valid phone number" in errors_by_field(response)["phone"]


def test_international_phone_numbers_are_accepted(client, sqlite_factory):
    assert capture(client, email=None, phone="+44 20 7946 0958").status_code == 201

    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().phone == "+442079460958"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"preferred_language": ...}, "preferred_language"),
        ({"preferred_language": "fr"}, "preferred_language"),
        ({"preferred_language": ""}, "preferred_language"),
        ({"enquiry_type": "appointment_booking"}, "enquiry_type"),
        ({"interested_service": "crypto"}, "interested_service"),
        ({"source": "Voice Agent!"}, "source"),
        ({"demo_requested": "yes"}, "demo_requested"),
        ({"follow_up_requested": 1}, "follow_up_requested"),
        ({"enquiry_notes": "x" * 2001}, "enquiry_notes"),
        ({"company_name": "x" * 201}, "company_name"),
        ({"idempotency_key": "not-a-uuid"}, "idempotency_key"),
        ({"unexpected_field": "x"}, "unexpected_field"),
    ],
)
def test_other_invalid_fields_are_reported_by_name(
    client, sqlite_factory, overrides, field
):
    response = capture(client, **overrides)

    assert response.status_code == 422
    assert field in errors_by_field(response)
    assert count(sqlite_factory, Customer) == 0


@pytest.mark.parametrize("language", ["en", "ta", "si", "SI", " Ta "])
def test_the_three_supported_languages_are_accepted(client, language):
    assert (
        capture(
            client,
            preferred_language=language,
            email=f"{uuid.uuid4().hex}@example.com",
            phone=None,
        ).status_code
        == 201
    )


def test_a_body_that_is_not_json_gets_a_plain_error(client):
    response = client.post(
        URL, content="not json", headers={**HEADERS, "content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["success"] is False


def test_validation_errors_never_repeat_what_the_customer_said(client):
    response = capture(
        client,
        full_name="Secret Person Name",
        email="private@@bad",
        phone="private-phone-text",
    )

    assert response.status_code == 422
    for private in ("Secret Person Name", "private@@bad", "private-phone-text"):
        assert private not in response.text


def test_every_error_has_the_same_shape(client):
    for response in (
        capture(client, full_name=...),
        capture(client, headers={}),
    ):
        assert response.json()["success"] is False
        assert response.json()["error"] and response.json()["message"]


# ---- 8. consent ---------------------------------------------------------------------


def test_consent_declined_is_rejected_and_nothing_is_stored(client, sqlite_factory):
    response = capture(client, contact_consent=False)

    assert response.status_code == 422
    assert "consent" in errors_by_field(response)["contact_consent"].lower()
    assert count(sqlite_factory, Customer) == 0
    assert count(sqlite_factory, Lead) == 0


@pytest.mark.parametrize("value", [..., None, "true", "yes", 1, 0])
def test_consent_must_be_the_boolean_true(client, sqlite_factory, value):
    response = capture(client, contact_consent=value)

    assert response.status_code == 422
    assert "contact_consent" in errors_by_field(response)
    assert count(sqlite_factory, Customer) == 0


def test_declined_consent_does_not_change_an_existing_customer(client, sqlite_factory):
    add_customer(sqlite_factory, email="nimal@example.com", company_name=None)

    capture(client, phone=None, contact_consent=False, company_name="Perera Hotels")

    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().company_name is None
        assert session.scalars(select(func.count()).select_from(Lead)).one() == 0


# ---- 9. the shared agent key --------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Agent-API-Key": ""},
        {"X-Agent-API-Key": "wrong-key-0123456789abcdef"},
        {"X-Agent-API-Key": AGENT_KEY + "x"},
        {"X-Agent-API-Key": AGENT_KEY[:-1]},
    ],
    ids=["missing", "empty", "wrong", "too_long", "too_short"],
)
def test_a_missing_or_wrong_key_is_refused_and_nothing_is_stored(
    client, sqlite_factory, headers
):
    response = capture(client, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
    assert count(sqlite_factory, Customer) == 0


def test_the_key_header_name_is_not_case_sensitive(client):
    assert capture(client, headers={"x-agent-api-key": AGENT_KEY}).status_code == 201


def test_the_key_is_checked_before_the_body(client):
    response = capture(client, body={"nonsense": True}, headers={})

    assert response.status_code == 401


def test_the_key_is_never_echoed_back(client):
    texts = [
        capture(client).text,
        capture(client, headers={"X-Agent-API-Key": "wrong-key-0123456789abcdef"}).text,
        capture(client, full_name=...).text,
    ]

    assert all(AGENT_KEY not in text for text in texts)


@pytest.mark.parametrize("configured", [None, "", "short"])
def test_without_a_usable_server_key_every_request_is_refused(
    client, monkeypatch, sqlite_factory, configured
):
    monkeypatch.setattr(
        settings, "agent_api_key", None if configured is None else SecretStr(configured)
    )

    for headers in (HEADERS, {}, {"X-Agent-API-Key": configured or "x"}):
        response = capture(client, headers=headers)

        assert response.status_code == 503
        assert response.json()["error"] == "service_unavailable"

    assert count(sqlite_factory, Customer) == 0


def test_only_the_capture_endpoint_was_added(client):
    paths = main.app.openapi()["paths"]

    assert set(paths["/api/leads/capture"]) == {"post"}
    assert [p for p in paths if p.startswith("/api/leads")] == ["/api/leads/capture"]
    assert client.get(URL, headers=HEADERS).status_code == 405


# ---- idempotency ----------------------------------------------------------------------


def test_the_same_idempotency_key_never_creates_a_second_lead(client, sqlite_factory):
    key = str(uuid.uuid4())

    first = capture(client, idempotency_key=key)
    again = capture(client, idempotency_key=key)
    changed = capture(
        client, idempotency_key=key, enquiry_notes="different text", demo_requested=True
    )

    assert (first.status_code, again.status_code, changed.status_code) == (
        201,
        200,
        200,
    )
    assert (
        again.json()["lead_id"] == first.json()["lead_id"] == changed.json()["lead_id"]
    )
    assert again.json()["customer_id"] == first.json()["customer_id"]
    assert again.json()["lead_status"] == "new"
    assert "already recorded" in again.json()["message"]
    assert count(sqlite_factory, Lead) == 1


def test_different_keys_create_different_leads(client, sqlite_factory):
    capture(client, idempotency_key=str(uuid.uuid4()))
    capture(client, idempotency_key=str(uuid.uuid4()))

    assert count(sqlite_factory, Lead) == 2


def test_without_a_key_the_server_makes_one(client, sqlite_factory):
    capture(client)

    with sqlite_factory() as session:
        assert session.scalars(select(Lead)).one().idempotency_key is not None


# ---- 10. database and transaction failures ----------------------------------------


def test_a_failed_lead_leaves_no_new_customer_behind(client, sqlite_factory):
    def break_lead_insert(*_args):
        raise RuntimeError("lead insert failed for private@example.com")

    event.listen(Lead, "before_insert", break_lead_insert)
    try:
        response = capture(
            client, full_name="Private Person", email="private@example.com"
        )
    finally:
        event.remove(Lead, "before_insert", break_lead_insert)

    assert response.status_code == 500
    assert response.json()["error"] == "internal_error"
    assert "Nothing was recorded" in response.json()["message"]
    assert (
        "private@example.com" not in response.text
        and "Private Person" not in response.text
    )
    assert count(sqlite_factory, Customer) == 0
    assert count(sqlite_factory, Lead) == 0


def test_a_failed_lead_leaves_an_existing_customer_unchanged(client, sqlite_factory):
    add_customer(
        sqlite_factory,
        email="nimal@example.com",
        company_name=None,
        contact_consent=False,
    )

    def break_lead_insert(*_args):
        raise RuntimeError("boom")

    event.listen(Lead, "before_insert", break_lead_insert)
    try:
        response = capture(client, phone=None, company_name="Perera Hotels")
    finally:
        event.remove(Lead, "before_insert", break_lead_insert)

    assert response.status_code == 500
    with sqlite_factory() as session:
        customer = session.scalars(select(Customer)).one()

        assert customer.company_name is None  # the half-finished update was undone
        assert customer.contact_consent is False


def test_an_unreachable_database_gives_503_and_no_internal_details(
    sqlite_factory, monkeypatch, caplog
):
    broken = db_session.build_engine("postgresql://agent:topsecret@127.0.0.1:1/missing")
    client = make_client(sessionmaker(broken), monkeypatch)

    try:
        with caplog.at_level(logging.DEBUG):
            response = capture(client)
    finally:
        main.app.dependency_overrides.clear()
        broken.dispose()

    assert response.status_code == 503
    assert response.json()["error"] == "database_unavailable"
    assert "Nothing was recorded" in response.json()["message"]
    for hidden in ("topsecret", "127.0.0.1", "postgresql", "psycopg", "Traceback"):
        assert hidden not in response.text
    assert "topsecret" not in caplog.text


def test_a_missing_database_url_gives_503(monkeypatch):
    db_session.dispose_engine()
    monkeypatch.setattr(settings, "database_url", None)
    monkeypatch.setattr(settings, "agent_api_key", SecretStr(AGENT_KEY))
    main.app.dependency_overrides.clear()

    response = TestClient(main.app).post(URL, json=payload(), headers=HEADERS)

    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": "service_unavailable",
        "message": "Database is not configured.",
    }


def test_a_race_for_the_same_customer_is_retried(client, sqlite_factory, monkeypatch):
    real = service._capture_once
    calls = []

    def lose_the_race_once(session, data):
        calls.append(1)
        if len(calls) == 1:
            raise IntegrityError("insert", {}, Exception("duplicate"))
        return real(session, data)

    monkeypatch.setattr(service, "_capture_once", lose_the_race_once)

    response = capture(client)

    assert response.status_code == 201
    assert len(calls) == 2
    assert count(sqlite_factory, Lead) == 1


def test_a_constraint_error_that_never_clears_gives_503(client, monkeypatch):
    def always_fails(session, data):
        raise IntegrityError("insert", {}, Exception("duplicate"))

    monkeypatch.setattr(service, "_capture_once", always_fails)

    response = capture(client)

    assert response.status_code == 503
    assert response.json()["error"] == "busy"
    assert "Nothing was recorded" in response.json()["message"]


# ---- privacy of the logs -----------------------------------------------------------


def test_logs_never_contain_customer_details(
    client, sqlite_factory, caplog, two_customers
):
    with caplog.at_level(logging.DEBUG):
        capture(
            client,
            full_name="Log Check Person",
            email="logcheck@example.com",
            phone="0713333333",
        )
        capture(client, email="a@example.com", phone="+94772222222")  # a conflict
        capture(client, email="bad-email")

    assert caplog.text
    for private in (
        "Log Check Person",
        "logcheck@example.com",
        "713333333",
        "a@example.com",
        AGENT_KEY,
    ):
        assert private not in caplog.text


def test_the_existing_rag_endpoint_is_still_available(client):
    response = client.post("/api/knowledge/search", json={"question": ""})

    assert response.status_code == 422  # still its own validation, unchanged
    assert client.get("/health").json() == {
        "status": "healthy",
        "service": "taskforce-ai-backend",
    }
