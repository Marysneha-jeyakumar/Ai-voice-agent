"""Customers and leads: models, session setup, and the Alembic migration.

Most tests use an in-memory SQLite database, so they need nothing installed. The
"PostgreSQL" tests at the bottom run against a real PostgreSQL test database and are
skipped unless TEST_DATABASE_URL (environment or backend/.env) points at a reachable
database whose name ends in "test". They apply and undo the migration in it.
"""

import os
import time
import uuid
from datetime import UTC, datetime

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.config import BACKEND_DIR, Settings, settings
from app.db import session as db_session
from app.db.base import Base
from app.db.models import CallRecord, Customer, Lead
from app.errors import ApiError
from dotenv import dotenv_values
from pydantic import SecretStr
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


def as_utc(value: datetime) -> datetime:
    """SQLite returns naive times; PostgreSQL returns aware ones."""

    return value if value.tzinfo else value.replace(tzinfo=UTC)


def make_customer(**overrides) -> Customer:
    values = {
        "full_name": "Nimal Perera",
        "email": "nimal@example.com",
        "phone": "+94771234567",
    }
    values.update(overrides)
    return Customer(**values)


def make_lead(customer: Customer, **overrides) -> Lead:
    values = {
        "customer": customer,
        "enquiry_type": "demo_request",
        "idempotency_key": uuid.uuid4(),
    }
    values.update(overrides)
    return Lead(**values)


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enforce_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)  # Tests only. The application never does this.

    with Session(engine) as db:
        yield db

    engine.dispose()


# ---- models and the customer-to-lead relationship ----------------------------------


def test_a_customer_can_have_many_leads(session):
    customer = make_customer()
    make_lead(customer, enquiry_type="demo_request")
    make_lead(customer, enquiry_type="pricing_enquiry")
    session.add(customer)
    session.commit()
    session.expire_all()

    saved = session.query(Customer).one()

    assert [lead.enquiry_type for lead in saved.leads] == [
        "demo_request",
        "pricing_enquiry",
    ]
    assert all(lead.customer is saved for lead in saved.leads)
    assert session.query(Lead).count() == 2


def test_ids_are_uuid4(session):
    customer = make_customer()
    lead = make_lead(customer)
    session.add(customer)
    session.commit()

    assert isinstance(customer.id, uuid.UUID) and customer.id.version == 4
    assert isinstance(lead.id, uuid.UUID) and lead.id.version == 4
    assert lead.customer_id == customer.id


def test_defaults_are_applied(session):
    customer = make_customer()
    lead = make_lead(customer)
    session.add(customer)
    session.commit()

    assert customer.contact_consent is False
    assert lead.status == "new"
    assert lead.source == "voice_agent"
    assert lead.demo_requested is False and lead.follow_up_requested is False


def test_consent_time_comes_from_the_backend_clock(session):
    before = datetime.now(UTC)
    customer = make_customer()
    lead = make_lead(customer)
    session.add(customer)
    session.commit()
    after = datetime.now(UTC)

    assert before <= as_utc(lead.consent_recorded_at) <= after


def test_updated_at_changes_when_a_row_is_updated(session):
    customer = make_customer()
    session.add(customer)
    session.commit()
    created, first_update = customer.created_at, customer.updated_at

    time.sleep(0.01)
    customer.company_name = "Example Ltd"
    session.commit()

    assert customer.created_at == created
    assert as_utc(customer.updated_at) > as_utc(first_update)


# ---- constraints --------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"full_name": "A"},
        {"full_name": "   "},
        {"full_name": None},
        {"email": None, "phone": None},
        {"email": "Nimal@Example.com"},
        {"phone": "0771234567"},
        {"phone": "+9477"},
        {"preferred_language": "fr"},
    ],
    ids=[
        "name_too_short",
        "name_blank",
        "name_missing",
        "no_contact_method",
        "email_not_lowercase",
        "phone_without_plus",
        "phone_too_short",
        "language_not_supported",
    ],
)
def test_invalid_customers_are_rejected(session, overrides):
    session.add(make_customer(**overrides))

    with pytest.raises(IntegrityError):
        session.commit()


@pytest.mark.parametrize(
    "overrides",
    [
        {"email": None},
        {"phone": None},
    ],
    ids=["phone_only", "email_only"],
)
def test_one_contact_method_is_enough(session, overrides):
    session.add(make_customer(**overrides))
    session.commit()

    assert session.query(Customer).count() == 1


@pytest.mark.parametrize("column", ["email", "phone"])
def test_contact_details_are_unique(session, column):
    session.add(make_customer(**{"email": "a@example.com", "phone": "+94771111111"}))
    session.commit()

    other = {"email": "b@example.com", "phone": "+94772222222", column: None}
    other[column] = {"email": "a@example.com", "phone": "+94771111111"}[column]
    session.add(make_customer(full_name="Someone Else", **other))

    with pytest.raises(IntegrityError):
        session.commit()


@pytest.mark.parametrize(
    "overrides",
    [
        {"enquiry_type": "booking"},
        {"enquiry_type": None},
        {"interested_service": "crypto"},
        {"status": "appointment_booked"},
        {"enquiry_notes": "x" * 2001},
    ],
    ids=[
        "unknown_enquiry_type",
        "missing_enquiry_type",
        "unknown_service",
        "booking_status_not_allowed",
        "notes_too_long",
    ],
)
def test_invalid_leads_are_rejected(session, overrides):
    customer = make_customer()
    session.add(customer)
    session.commit()
    session.add(make_lead(customer, **overrides))

    with pytest.raises(IntegrityError):
        session.commit()


def test_every_approved_status_and_service_is_accepted(session):
    customer = make_customer()
    for status in (
        "new",
        "follow_up_required",
        "demo_requested",
        "qualified",
        "closed",
    ):
        make_lead(customer, status=status)
    for service in ("ai_voice_agents", "custom_ai_software", "not_sure", None):
        make_lead(customer, interested_service=service)
    session.add(customer)  # Leads are saved with their customer.
    session.commit()

    assert session.query(Lead).count() == 9


def test_idempotency_key_prevents_a_duplicate_lead(session):
    customer = make_customer()
    key = uuid.uuid4()
    make_lead(customer, idempotency_key=key)
    make_lead(customer, idempotency_key=key)
    session.add(customer)

    with pytest.raises(IntegrityError):
        session.commit()


def test_a_lead_must_belong_to_a_real_customer(session):
    session.add(
        Lead(
            customer_id=uuid.uuid4(),
            enquiry_type="other",
            idempotency_key=uuid.uuid4(),
        )
    )

    with pytest.raises(IntegrityError):
        session.commit()


def test_a_customer_with_leads_cannot_be_deleted(session):
    customer = make_customer()
    make_lead(customer)
    session.add(customer)
    session.commit()

    session.delete(customer)

    with pytest.raises(IntegrityError):
        session.commit()


# ---- configuration and session setup ------------------------------------------------


@pytest.mark.parametrize(
    ("given", "driver"),
    [
        ("postgres://u:p@h/db", "postgresql+psycopg"),
        ("postgresql://u:p@h/db", "postgresql+psycopg"),
        ("postgresql+psycopg://u:p@h/db", "postgresql+psycopg"),
        ("sqlite:///x.db", "sqlite"),
    ],
)
def test_database_urls_use_the_psycopg_3_driver(given, driver):
    assert db_session.normalize_database_url(given).drivername == driver


def test_database_url_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:hunter2@db.example/app")

    loaded = Settings(_env_file=None)

    assert loaded.database_url is not None
    assert loaded.database_url.get_secret_value().endswith("db.example/app")


def test_the_password_never_appears_in_logs_or_repr(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:hunter2@db.example/app")
    monkeypatch.setenv(
        "DATABASE_MIGRATION_URL", "postgresql://owner:hunter3@db.example/app"
    )

    loaded = Settings(_env_file=None)
    shown = repr(loaded) + str(loaded.database_url) + str(loaded.database_migration_url)

    assert "hunter2" not in shown and "hunter3" not in shown


def test_the_database_is_optional(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert Settings(_env_file=None).database_url is None


@pytest.fixture
def configured(monkeypatch, tmp_path):
    """Point the application's database at a throwaway SQLite file."""

    path = tmp_path / "app.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()

    db_session.dispose_engine()
    monkeypatch.setattr(settings, "database_url", SecretStr(f"sqlite:///{path}"))
    yield path
    db_session.dispose_engine()


def test_the_session_dependency_gives_a_working_session(configured):
    generator = db_session.get_session()
    session = next(generator)

    session.add(make_customer())
    session.commit()
    generator.close()

    db_session.check_connection()
    with db_session.get_session_factory()() as fresh:
        assert fresh.query(Customer).count() == 1


def test_the_session_dependency_rolls_back_on_errors(configured):
    generator = db_session.get_session()
    session = next(generator)
    session.add(make_customer())
    session.flush()

    with pytest.raises(RuntimeError):
        generator.throw(RuntimeError("request failed"))

    with db_session.get_session_factory()() as fresh:
        assert fresh.query(Customer).count() == 0


def test_a_missing_database_url_gives_a_clean_503(monkeypatch):
    db_session.dispose_engine()
    monkeypatch.setattr(settings, "database_url", None)

    with pytest.raises(ApiError) as error:
        next(db_session.get_session())

    assert error.value.status_code == 503
    assert error.value.message == "Database is not configured."


def test_an_unusable_database_url_gives_503_without_leaking_it(monkeypatch, caplog):
    db_session.dispose_engine()
    monkeypatch.setattr(settings, "database_url", SecretStr("not-a-url-secret-text"))

    with pytest.raises(ApiError) as error:
        next(db_session.get_session())

    assert error.value.status_code == 503
    assert "secret-text" not in caplog.text + error.value.message
    db_session.dispose_engine()


def test_database_errors_do_not_print_customer_details(tmp_path):
    engine = db_session.build_engine(f"sqlite:///{tmp_path / 'leak.db'}")
    Base.metadata.create_all(engine)

    with Session(engine) as db:
        db.add(make_customer(email="leak-check@example.com"))
        db.commit()
        db.add(
            make_customer(
                full_name="Other Person",
                phone="+94779999999",
                email="leak-check@example.com",
            )
        )

        with pytest.raises(IntegrityError) as error:
            db.commit()

    engine.dispose()
    assert "leak-check@example.com" not in str(error.value)
    assert "Other Person" not in str(error.value)


def test_nothing_creates_tables_automatically():
    source = (BACKEND_DIR / "main.py").read_text(encoding="utf-8")
    source += (BACKEND_DIR / "app" / "db" / "session.py").read_text(encoding="utf-8")

    assert "create_all" not in source


# ---- PostgreSQL: connection, migration, relationship --------------------------------


def _test_database_url() -> str | None:
    return os.getenv("TEST_DATABASE_URL") or dotenv_values(BACKEND_DIR / ".env").get(
        "TEST_DATABASE_URL"
    )


def _unreachable(url: str) -> str | None:
    parsed = make_url(url)
    if not (parsed.database or "").endswith("test"):
        return "TEST_DATABASE_URL must name a database ending in 'test'"
    try:
        with psycopg.connect(
            host=parsed.host,
            port=parsed.port,
            dbname=parsed.database,
            user=parsed.username,
            password=parsed.password,
            connect_timeout=3,
        ):
            return None
    except Exception:
        return (
            "the PostgreSQL test database is not reachable (run: docker compose up -d)"
        )


@pytest.fixture(scope="module")
def pg_url() -> str:
    url = _test_database_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")

    problem = _unreachable(url)
    if problem:
        pytest.skip(problem)

    return url


@pytest.fixture(scope="module")
def alembic_config(pg_url) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["url"] = pg_url
    return config


@pytest.fixture(scope="module")
def migrated(pg_url, alembic_config):
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")

    engine = db_session.build_engine(pg_url)
    yield engine
    engine.dispose()

    command.downgrade(alembic_config, "base")


@pytest.fixture
def pg(migrated):
    with migrated.begin() as connection:
        connection.execute(text("TRUNCATE leads, customers CASCADE"))

    with Session(migrated) as db:
        yield db


def test_postgresql_connection_works(migrated):
    with migrated.connect() as connection:
        assert connection.execute(text("SELECT 1")).scalar() == 1
        assert migrated.dialect.server_version_info >= (13,)
        assert migrated.dialect.name == "postgresql"
        assert migrated.dialect.driver == "psycopg"


def test_both_tables_exist_with_native_uuid_keys(migrated):
    inspector = inspect(migrated)

    assert {"customers", "leads", "alembic_version"} <= set(inspector.get_table_names())
    for table in ("customers", "leads"):
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        assert type(columns["id"]["type"]).__name__ == "UUID"
        assert columns["created_at"]["type"].timezone is True
    assert (
        type(
            {c["name"]: c for c in inspector.get_columns("leads")}["customer_id"][
                "type"
            ]
        ).__name__
        == "UUID"
    )


def test_keys_indexes_and_unique_constraints_exist(migrated):
    inspector = inspect(migrated)

    foreign_key = inspector.get_foreign_keys("leads")[0]
    assert foreign_key["referred_table"] == "customers"
    assert foreign_key["constrained_columns"] == ["customer_id"]
    assert foreign_key["options"]["ondelete"] == "RESTRICT"

    indexes = {index["name"] for index in inspector.get_indexes("leads")}
    assert {"ix_leads_customer_id", "ix_leads_status_created_at"} <= indexes

    unique = {c["name"] for c in inspector.get_unique_constraints("customers")}
    assert {"uq_customers_email", "uq_customers_phone"} <= unique
    assert "uq_leads_idempotency_key" in {
        c["name"] for c in inspector.get_unique_constraints("leads")
    }


def test_a_customer_and_leads_round_trip_through_postgresql(pg, migrated):
    customer = make_customer()
    make_lead(customer, enquiry_type="demo_request", demo_requested=True)
    make_lead(customer, enquiry_type="pricing_enquiry")
    pg.add(customer)
    pg.commit()

    with Session(migrated) as fresh:
        saved = fresh.query(Customer).one()

        assert len(saved.leads) == 2
        assert saved.leads[0].customer_id == saved.id
        assert as_utc(saved.leads[0].consent_recorded_at) <= datetime.now(UTC)
        assert saved.contact_consent is False


def test_postgresql_enforces_the_constraints(pg):
    pg.add(make_customer())
    pg.commit()

    for bad in (
        make_customer(full_name="Other Person", email="NIMAL@example.com"),
        make_customer(full_name="Other Person", email="nimal@example.com", phone=None),
        make_customer(full_name="Other Person", email=None, phone="+94771234567"),
        make_customer(full_name="Other Person", email=None, phone=None),
        make_customer(full_name="Other Person", preferred_language="fr"),
    ):
        pg.add(bad)
        with pytest.raises(IntegrityError):
            pg.commit()
        pg.rollback()


def test_postgresql_enforces_the_foreign_key_and_restrict(pg):
    pg.add(
        Lead(
            customer_id=uuid.uuid4(), enquiry_type="other", idempotency_key=uuid.uuid4()
        )
    )
    with pytest.raises(IntegrityError):
        pg.commit()
    pg.rollback()

    customer = make_customer()
    make_lead(customer)
    pg.add(customer)
    pg.commit()
    pg.delete(customer)
    with pytest.raises(IntegrityError):
        pg.commit()


def test_postgresql_rejects_a_duplicate_idempotency_key(pg):
    customer = make_customer()
    key = uuid.uuid4()
    make_lead(customer, idempotency_key=key)
    make_lead(customer, idempotency_key=key)
    pg.add(customer)

    with pytest.raises(IntegrityError):
        pg.commit()


def test_the_models_match_the_migration(alembic_config, migrated):
    command.check(alembic_config)  # Raises if the models and migration differ.


def test_the_migration_can_be_undone_and_applied_again(alembic_config, migrated):
    command.downgrade(alembic_config, "base")
    assert {"customers", "leads"}.isdisjoint(inspect(migrated).get_table_names())

    command.upgrade(alembic_config, "head")
    assert {"customers", "leads"} <= set(inspect(migrated).get_table_names())


def test_the_application_session_works_with_postgresql(monkeypatch, pg_url, migrated):
    db_session.dispose_engine()
    monkeypatch.setattr(settings, "database_url", SecretStr(pg_url))

    db_session.check_connection()

    db_session.dispose_engine()


# ---- call references (migration 0008) ---------------------------------------------------------------


def test_existing_calls_are_numbered_oldest_first_and_the_sequence_continues(
    alembic_config, migrated
):
    """History is numbered once, by start time with the UUID as tie-breaker, nothing is deleted,
    and the sequence carries on from there (never COUNT or MAX + 1)."""

    command.downgrade(alembic_config, "0007")
    early = uuid.UUID("00000000-0000-0000-0000-00000000000b")
    tie = uuid.UUID("00000000-0000-0000-0000-00000000000a")
    late = uuid.UUID("00000000-0000-0000-0000-00000000000c")
    with migrated.begin() as connection:
        connection.execute(text("TRUNCATE call_records CASCADE"))
        for call_id, session_id, started in (
            (late, "s-late", "2026-01-03 10:00:00+00"),
            (early, "s-early", "2026-01-01 10:00:00+00"),
            (tie, "s-tie", "2026-01-01 10:00:00+00"),
        ):
            connection.execute(
                text(
                    "INSERT INTO call_records (id, session_id, started_at) "
                    "VALUES (:id, :session, :started)"
                ),
                {"id": call_id, "session": session_id, "started": started},
            )

    command.upgrade(alembic_config, "head")

    with Session(migrated) as db:
        numbers = {
            row.session_id: row.call_number
            for row in db.execute(text("SELECT session_id, call_number FROM call_records"))
        }
        assert numbers == {"s-tie": 1, "s-early": 2, "s-late": 3}  # tie broken by UUID
        db.add(CallRecord(session_id="s-new", started_at=datetime.now(UTC)))
        db.commit()
        assert db.scalar(text("SELECT call_number FROM call_records WHERE session_id = 's-new'")) == 4
        # Old rows keep unknown values unknown: connected is derived, the rest stays empty.
        old = db.execute(
            text("SELECT connected_at, end_reason, user_turn_count FROM call_records WHERE session_id = 's-late'")
        ).one()
        assert old.connected_at is not None and old.end_reason is None and old.user_turn_count is None


def test_concurrent_calls_get_unique_numbers_that_are_not_reused(migrated):
    import threading

    with migrated.begin() as connection:
        connection.execute(text("TRUNCATE call_records CASCADE"))

    def create(index: int) -> None:
        with Session(migrated) as db:
            db.add(CallRecord(session_id=f"c-{index}", started_at=datetime.now(UTC)))
            db.commit()

    threads = [threading.Thread(target=create, args=(i,)) for i in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with Session(migrated) as db:
        numbers = [r[0] for r in db.execute(text("SELECT call_number FROM call_records ORDER BY 1"))]
        assert len(numbers) == 20 and len(set(numbers)) == 20
        db.execute(text("DELETE FROM call_records"))
        db.commit()
        db.add(CallRecord(session_id="after-delete", started_at=datetime.now(UTC)))
        db.commit()
        assert db.scalar(text("SELECT call_number FROM call_records")) > max(numbers)
