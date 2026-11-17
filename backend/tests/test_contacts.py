"""Contact validation, the signed-in user's profile and the contact update.

Covers the secure-linking rule: a customer is linked to an account ONLY if it was created
during a call that account made while signed in. A guest record with the same email or
phone is never returned, changed or linked.
"""

import uuid

import pytest
from app.db.models import Customer
from lead_helpers import AGENT_KEY
from sqlalchemy import select

HEADERS = {"X-Agent-API-Key": AGENT_KEY}


def user(client, sub="sub-1", email="john.smith@gmail.com", name="John Smith") -> str:
    response = client.post(
        "/api/users/sync",
        json={"google_sub": sub, "email": email, "name": name},
        headers=HEADERS,
    )
    assert response.status_code == 200
    return response.json()["user_id"]


def capture(
    client,
    email="john.smith@gmail.com",
    phone=None,
    confirmed=False,
    name="John Smith",
    company=None,
):
    body = {
        "full_name": name,
        "email": email,
        "preferred_language": "en",
        "contact_consent": True,
        "demo_requested": True,
    }
    if phone:
        body.update(phone=phone, phone_confirmed=confirmed)
    if company:
        body["company_name"] = company
    response = client.post("/api/leads/capture", json=body, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def signed_in_call(client, user_id, **capture_args) -> dict:
    """A call the user makes while signed in, in which a customer and lead are created."""

    call = client.post(
        "/api/calls/start",
        json={"session_id": uuid.uuid4().hex, "user_id": user_id},
        headers=HEADERS,
    ).json()["call"]["id"]
    saved = capture(client, **capture_args)
    client.patch(
        f"/api/calls/{call}",
        json={"customer_id": saved["customer_id"], "lead_id": saved["lead_id"]},
        headers=HEADERS,
    )
    return saved


def profile(client, user_id):
    return client.get(
        "/api/portal/profile", params={"user_id": user_id}, headers=HEADERS
    )


def update(client, user_id, **body):
    return client.post(
        "/api/portal/contact",
        json={"user_id": str(user_id), "contact_consent": True, **body},
        headers=HEADERS,
    )


# ---- validation -----------------------------------------------------------------------------------------------


def test_validation_normalises_with_the_existing_rules(client):
    response = client.post(
        "/api/contacts/validate",
        json={
            "full_name": "  John   Smith ",
            "email": "John.Smith@Example.COM",
            "phone": "077 123 4567",
            "company_name": "Smith Hotels",
        },
        headers=HEADERS,
    ).json()

    assert response["valid"] is True and response["errors"] == {}
    assert response["values"] == {
        "full_name": "John Smith",
        "email": "john.smith@example.com",
        "phone": "+94771234567",
        "company_name": "Smith Hotels",
    }


def test_international_numbers_stay_in_e164(client):
    values = client.post(
        "/api/contacts/validate", json={"phone": "+44 20 7946 0958"}, headers=HEADERS
    ).json()["values"]

    assert values["phone"] == "+442079460958"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"email": "not-an-email"}, "email"),
        ({"email": "a@"}, "email"),
        ({"phone": "12345"}, "phone"),
        ({"phone": "abc"}, "phone"),
        ({"full_name": "J"}, "full_name"),
    ],
)
def test_invalid_details_are_rejected_without_echoing_them(client, body, field):
    response = client.post("/api/contacts/validate", json=body, headers=HEADERS).json()

    assert (
        response["valid"] is False
        and field in response["errors"]
        and response["values"] == {}
    )
    assert next(iter(body.values())) not in response["errors"][field]


def test_validation_reports_every_problem_and_keeps_the_good_values(client):
    response = client.post(
        "/api/contacts/validate",
        json={"full_name": "John Smith", "email": "bad", "phone": "bad"},
        headers=HEADERS,
    ).json()

    assert set(response["errors"]) == {"email", "phone"} and response["values"] == {
        "full_name": "John Smith"
    }


def test_validation_needs_the_key_and_refuses_unknown_fields(client):
    assert (
        client.post("/api/contacts/validate", json={"email": "a@b.com"}).status_code
        == 401
    )
    assert (
        client.post(
            "/api/contacts/validate", json={"role": "employee"}, headers=HEADERS
        ).status_code
        == 422
    )


# ---- the profile --------------------------------------------------------------------------------------------------


def test_a_new_account_has_a_name_and_a_verified_email_but_no_customer(client):
    user_id = user(client)

    data = profile(client, user_id).json()

    assert (data["name"], data["email"], data["email_verified"], data["customer"]) == (
        "John Smith",
        "john.smith@gmail.com",
        True,
        None,
    )


def test_a_customer_created_in_the_users_own_signed_in_call_is_linked(client):
    user_id = user(client)
    saved = signed_in_call(
        client, user_id, phone="077 123 4567", confirmed=True, company="Smith Hotels"
    )

    customer = profile(client, user_id).json()["customer"]

    assert customer == {
        "customer_id": saved["customer_id"],
        "full_name": "John Smith",
        "phone": "+94771234567",
        "phone_confirmed": True,
        "company_name": "Smith Hotels",
    }


def test_an_unconfirmed_phone_is_not_offered_back(client):
    user_id = user(client)
    signed_in_call(client, user_id, phone="077 123 4567", confirmed=False)

    assert profile(client, user_id).json()["customer"]["phone"] is None


def test_a_guest_record_with_the_same_email_is_never_linked_or_exposed(client):
    guest = capture(
        client, phone="077 999 8888", confirmed=True
    )  # an older guest booking, same email
    user_id = user(client)
    call = client.post(
        "/api/calls/start",
        json={"session_id": "c1", "user_id": user_id},
        headers=HEADERS,
    ).json()["call"]["id"]
    # Existing duplicate detection reuses that guest customer for this call (email match).
    again = capture(client, phone=None)
    client.patch(
        f"/api/calls/{call}",
        json={"customer_id": again["customer_id"], "lead_id": again["lead_id"]},
        headers=HEADERS,
    )

    data = profile(client, user_id).json()

    assert (
        again["customer_id"] == guest["customer_id"]
    )  # reused by the existing rule...
    assert data["customer"] is None  # ...but never handed to the account
    assert "+94779998888" not in profile(client, user_id).text


def test_one_account_never_sees_another_accounts_customer(client):
    mine, theirs = (
        user(client, "s1", "me@gmail.com"),
        user(client, "s2", "them@gmail.com", "Other Person"),
    )
    signed_in_call(
        client,
        theirs,
        email="them@gmail.com",
        name="Other Person",
        phone="077 111 2222",
        confirmed=True,
    )

    assert profile(client, mine).json()["customer"] is None
    assert "Other Person" not in profile(client, mine).text


def test_profile_needs_a_real_user_and_the_key(client):
    assert profile(client, uuid.uuid4()).status_code == 404
    assert (
        client.get("/api/portal/profile", params={"user_id": uuid.uuid4()}).status_code
        == 401
    )
    assert (
        client.get(
            "/api/portal/profile", params={"user_id": "nope"}, headers=HEADERS
        ).status_code
        == 422
    )


# ---- updating the linked customer ------------------------------------------------------------------------------------------


def test_a_phone_can_be_saved_for_a_customer_that_has_none(client, sqlite_factory):
    user_id = user(client)
    signed_in_call(client, user_id)

    response = update(client, user_id, phone="077 123 4567", phone_confirmed=True)

    assert response.status_code == 200
    assert (
        response.json()["customer"]["phone"] == "+94771234567"
        and response.json()["customer"]["phone_confirmed"] is True
    )
    with sqlite_factory() as session:
        assert session.scalars(select(Customer)).one().phone_confirmed_at is not None


def test_changing_the_phone_replaces_the_confirmation_and_never_touches_the_login_email(
    client, sqlite_factory
):
    user_id = user(client)
    signed_in_call(client, user_id, phone="077 123 4567", confirmed=True)
    with sqlite_factory() as session:
        first = session.scalars(select(Customer)).one().phone_confirmed_at

    response = update(
        client,
        user_id,
        phone="+44 20 7946 0958",
        phone_confirmed=True,
        company_name="Smith Ltd",
    )

    with sqlite_factory() as session:
        row = session.scalars(select(Customer)).one()
    assert response.status_code == 200
    assert (row.phone, row.phone_confirmed, row.company_name, row.email) == (
        "+442079460958",
        True,
        "Smith Ltd",
        "john.smith@gmail.com",
    )
    assert row.phone_confirmed_at >= first


def test_the_phone_must_be_confirmed_on_screen_and_consent_given(client):
    user_id = user(client)
    signed_in_call(client, user_id)

    assert (
        update(client, user_id, phone="077 123 4567").status_code == 422
    )  # not confirmed
    assert (
        update(
            client,
            user_id,
            phone="077 123 4567",
            phone_confirmed=True,
            contact_consent=False,
        ).status_code
        == 422
    )
    assert update(client, user_id).status_code == 422  # nothing to change
    assert profile(client, user_id).json()["customer"]["phone"] is None


def test_an_invalid_phone_is_rejected(client):
    user_id = user(client)
    signed_in_call(client, user_id)

    response = update(client, user_id, phone="12", phone_confirmed=True)

    assert (
        response.status_code == 422 and response.json()["errors"][0]["field"] == "phone"
    )


def test_a_number_belonging_to_another_customer_is_refused_without_saying_whose(client):
    capture(
        client,
        email="other@example.com",
        name="Other Person",
        phone="077 555 6666",
        confirmed=True,
    )
    user_id = user(client)
    signed_in_call(client, user_id)

    response = update(client, user_id, phone="077 555 6666", phone_confirmed=True)

    assert response.status_code == 409 and response.json()["error"] == "phone_in_use"
    assert "Other" not in response.text and "555" not in response.text


def test_nothing_is_updated_for_an_account_with_no_linked_customer(
    client, sqlite_factory
):
    guest = capture(
        client, phone="077 123 4567", confirmed=True
    )  # a guest record with the same email
    user_id = user(client)

    response = update(client, user_id, phone="077 999 0000", phone_confirmed=True)

    assert (
        response.status_code == 404 and response.json()["error"] == "no_linked_customer"
    )
    with sqlite_factory() as session:
        assert (
            session.get(Customer, uuid.UUID(guest["customer_id"])).phone
            == "+94771234567"
        )  # untouched


def test_an_account_cannot_change_another_accounts_customer(client, sqlite_factory):
    owner = user(client, "s1", "me@gmail.com")
    other = user(client, "s2", "them@gmail.com", "Other")
    signed_in_call(
        client, owner, email="me@gmail.com", phone="077 123 4567", confirmed=True
    )

    response = update(client, other, phone="077 888 7777", phone_confirmed=True)

    assert response.status_code == 404
    assert profile(client, owner).json()["customer"]["phone"] == "+94771234567"


def test_contact_update_needs_the_key_and_a_known_user(client):
    assert (
        client.post(
            "/api/portal/contact",
            json={
                "user_id": str(uuid.uuid4()),
                "contact_consent": True,
                "company_name": "X",
            },
        ).status_code
        == 401
    )
    assert update(client, uuid.uuid4(), company_name="X").status_code == 404
    assert (
        update(client, uuid.uuid4(), company_name="X", email="a@b.com").status_code
        == 422
    )  # no email field exists
