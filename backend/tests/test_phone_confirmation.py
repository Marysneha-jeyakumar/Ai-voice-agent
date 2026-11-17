"""Phone confirmation on customers: recorded only when the customer confirmed the number
after it was read back. It is not an OTP or SMS check."""

import pytest
from app.db.models import Customer
from lead_helpers import AGENT_KEY
from sqlalchemy import select

HEADERS = {"X-Agent-API-Key": AGENT_KEY}


def capture(client, **overrides):
    payload = {
        "full_name": "Nimal Perera",
        "email": "nimal@example.com",
        "phone": "077 123 4567",
        "preferred_language": "en",
        "contact_consent": True,
        "demo_requested": True,
    }
    payload.update(overrides)
    return client.post("/api/leads/capture", json=payload, headers=HEADERS)


def customers(factory) -> list[Customer]:
    with factory() as session:
        return list(session.scalars(select(Customer)))


def test_a_confirmed_number_is_stored_in_e164_and_marked_confirmed(
    client, sqlite_factory
):
    assert capture(client, phone_confirmed=True).status_code == 201

    row = customers(sqlite_factory)[0]
    assert row.phone == "+94771234567"
    assert row.phone_confirmed is True and row.phone_confirmed_at is not None


def test_a_number_is_not_confirmed_unless_the_customer_confirmed_it(
    client, sqlite_factory
):
    capture(client)

    row = customers(sqlite_factory)[0]
    assert row.phone_confirmed is False and row.phone_confirmed_at is None


@pytest.mark.parametrize("phone", ["12345", "077 123", "not a number", "+94 11"])
def test_an_invalid_number_is_rejected_even_if_confirmed(client, sqlite_factory, phone):
    response = capture(client, phone=phone, phone_confirmed=True)

    assert response.status_code == 422
    assert "phone" in {e["field"] for e in response.json()["errors"]}
    assert customers(sqlite_factory) == []


def test_international_numbers_are_accepted(client, sqlite_factory):
    capture(client, phone="+44 7911 123456", phone_confirmed=True)

    assert customers(sqlite_factory)[0].phone == "+447911123456"


def test_confirming_a_missing_number_is_an_error(client):
    response = capture(client, phone=None, phone_confirmed=True)

    assert response.status_code == 422
    assert "phone_confirmed" in response.text or "phone" in response.text


def test_a_customer_who_declines_to_give_a_number_is_saved_with_email_only(
    client, sqlite_factory
):
    assert capture(client, phone=None).status_code == 201

    row = customers(sqlite_factory)[0]
    assert row.phone is None and row.phone_confirmed is False


def test_an_existing_number_is_never_replaced_and_stays_confirmed(
    client, sqlite_factory
):
    capture(client, phone_confirmed=True)

    again = capture(client, phone="+94779999999", phone_confirmed=True)

    assert again.status_code == 201
    assert again.json()["notices"] == ["existing_contact_not_changed"]
    row = customers(sqlite_factory)[0]
    assert row.phone == "+94771234567" and row.phone_confirmed is True


def test_the_same_number_confirmed_later_becomes_confirmed_but_never_unconfirmed(
    client, sqlite_factory
):
    capture(client)
    capture(client, phone_confirmed=True)
    first = customers(sqlite_factory)[0].phone_confirmed_at

    capture(client, phone_confirmed=False)

    row = customers(sqlite_factory)[0]
    assert row.phone_confirmed is True and row.phone_confirmed_at == first
    assert len(customers(sqlite_factory)) == 1
