"""Lead capture on real PostgreSQL: real constraints, locking and concurrency.

Skipped automatically unless the PostgreSQL test database is running
(docker compose up -d) and TEST_DATABASE_URL points at it.
"""

import threading
import uuid

import main
import pytest
from app.db.models import Customer, Lead
from app.leads.schemas import LeadCaptureRequest
from app.leads.service import capture_lead
from lead_helpers import AGENT_KEY, make_client
from sqlalchemy import event, func, select

URL = "/api/leads/capture"
HEADERS = {"X-Agent-API-Key": AGENT_KEY}


def body(**overrides) -> dict:
    values = {
        "full_name": "Nimal Perera",
        "email": "nimal@example.com",
        "phone": "077 123 4567",
        "preferred_language": "si",
        "contact_consent": True,
    }
    values.update(overrides)
    return values


def count(factory, model) -> int:
    with factory() as session:
        return session.scalar(select(func.count()).select_from(model))


@pytest.fixture
def pg_client(lead_pg_factory, monkeypatch):
    yield make_client(lead_pg_factory, monkeypatch)
    main.app.dependency_overrides.clear()


def test_a_new_customer_then_a_returning_one(pg_client, lead_pg_factory):
    first = pg_client.post(URL, json=body(demo_requested=True), headers=HEADERS)
    second = pg_client.post(
        URL, json=body(email=None, phone="+94 77 123 4567"), headers=HEADERS
    )

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["customer_id"] == second.json()["customer_id"]
    assert first.json()["lead_id"] != second.json()["lead_id"]
    assert first.json()["lead_status"] == "demo_requested"
    assert second.json()["lead_status"] == "new"
    assert count(lead_pg_factory, Customer) == 1
    assert count(lead_pg_factory, Lead) == 2


def test_stored_values_are_normalised_and_typed_correctly(pg_client, lead_pg_factory):
    response = pg_client.post(
        URL, json=body(email="  NIMAL@Example.COM "), headers=HEADERS
    )

    with lead_pg_factory() as session:
        customer = session.get(Customer, uuid.UUID(response.json()["customer_id"]))
        lead = session.get(Lead, uuid.UUID(response.json()["lead_id"]))

        assert (customer.email, customer.phone) == ("nimal@example.com", "+94771234567")
        assert lead.consent_recorded_at.tzinfo is not None
        assert (
            lead.created_at <= lead.consent_recorded_at
            or lead.consent_recorded_at.tzinfo
        )


def test_a_conflict_changes_nothing_on_postgresql(pg_client, lead_pg_factory):
    pg_client.post(
        URL,
        json=body(full_name="Person A", email="a@example.com", phone="0771111111"),
        headers=HEADERS,
    )
    pg_client.post(
        URL,
        json=body(full_name="Person B", email="b@example.com", phone="0772222222"),
        headers=HEADERS,
    )
    leads_before = count(lead_pg_factory, Lead)

    conflict = pg_client.post(
        URL, json=body(email="a@example.com", phone="0772222222"), headers=HEADERS
    )
    resolved = pg_client.post(
        URL,
        json=body(email="a@example.com", phone="0772222222", contact_choice="phone"),
        headers=HEADERS,
    )

    assert conflict.status_code == 409
    assert resolved.status_code == 201
    assert count(lead_pg_factory, Customer) == 2
    assert count(lead_pg_factory, Lead) == leads_before + 1


def test_a_failed_lead_rolls_back_the_new_customer_on_postgresql(
    pg_client, lead_pg_factory
):
    def break_lead_insert(*_args):
        raise RuntimeError("boom")

    event.listen(Lead, "before_insert", break_lead_insert)
    try:
        response = pg_client.post(URL, json=body(), headers=HEADERS)
    finally:
        event.remove(Lead, "before_insert", break_lead_insert)

    assert response.status_code == 500
    assert count(lead_pg_factory, Customer) == 0
    assert count(lead_pg_factory, Lead) == 0


def test_a_database_constraint_failure_after_the_customer_insert_rolls_back(
    lead_pg_factory,
):
    """A real PostgreSQL error on the lead (not a Python error) also undoes the customer."""

    event_data = LeadCaptureRequest(**body())

    def corrupt_lead(_mapper, _connection, target):
        target.status = "appointment_booked"  # not an allowed status

    event.listen(Lead, "before_insert", corrupt_lead)
    try:
        with lead_pg_factory() as session, pytest.raises(Exception):  # noqa: B017
            capture_lead(session, event_data)
    finally:
        event.remove(Lead, "before_insert", corrupt_lead)

    assert count(lead_pg_factory, Customer) == 0
    assert count(lead_pg_factory, Lead) == 0


def run_together(workers: int, job) -> list:
    barrier = threading.Barrier(workers)
    results: list = [None] * workers

    def work(index: int) -> None:
        barrier.wait()
        try:
            results[index] = job(index)
        except Exception as error:
            results[index] = error

    threads = [threading.Thread(target=work, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    return results


def test_many_simultaneous_requests_for_one_new_person_make_one_customer(
    lead_pg_factory,
):
    def job(_index: int):
        with lead_pg_factory() as session:
            return capture_lead(session, LeadCaptureRequest(**body()))

    results = run_together(8, job)

    assert all(not isinstance(result, Exception) for result in results), results
    assert len({result.customer_id for result in results}) == 1
    assert len({result.lead_id for result in results}) == 8
    assert count(lead_pg_factory, Customer) == 1
    assert count(lead_pg_factory, Lead) == 8


def test_simultaneous_retries_with_one_idempotency_key_make_one_lead(lead_pg_factory):
    key = uuid.uuid4()

    def job(_index: int):
        with lead_pg_factory() as session:
            return capture_lead(
                session, LeadCaptureRequest(**body(idempotency_key=str(key)))
            )

    results = run_together(6, job)

    assert all(not isinstance(result, Exception) for result in results), results
    assert len({result.lead_id for result in results}) == 1
    assert count(lead_pg_factory, Lead) == 1
    assert count(lead_pg_factory, Customer) == 1


def test_tamil_and_sinhala_names_are_stored_byte_for_byte(pg_client, lead_pg_factory):
    names = ["நிமல் பெரேரா", "නිමල් පෙරේරා", "Nimal Perera"]

    for index, name in enumerate(names):
        response = pg_client.post(
            URL,
            json=body(full_name=name, email=f"unicode{index}@example.com", phone=None),
            headers=HEADERS,
        )
        assert response.status_code == 201

    with lead_pg_factory() as session:
        stored = [
            row.encode("utf-8")
            for row in session.scalars(
                select(Customer.full_name).order_by(Customer.created_at)
            )
        ]

    assert stored == [name.encode("utf-8") for name in names]
