"""Shared fixtures for the lead-capture tests.

SQLite (in memory) is used for the fast tests. The PostgreSQL fixtures are for the
tests that need real locking and constraints; they skip themselves unless
TEST_DATABASE_URL points at a reachable database whose name ends in "test".
"""

import os
from collections.abc import Iterator

import main
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.config import BACKEND_DIR
from app.db import session as db_session
from app.db.base import Base
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from lead_helpers import make_client
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture
def sqlite_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def enforce_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)  # Tests only. The application never does this.
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def client(sqlite_factory, monkeypatch) -> Iterator[TestClient]:
    yield make_client(sqlite_factory, monkeypatch)
    main.app.dependency_overrides.clear()


# ---- PostgreSQL -----------------------------------------------------------------


def _test_database_url() -> str | None:
    return os.getenv("TEST_DATABASE_URL") or dotenv_values(BACKEND_DIR / ".env").get(
        "TEST_DATABASE_URL"
    )


@pytest.fixture(scope="module")
def lead_pg_engine():
    url = _test_database_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")

    parsed = make_url(url)
    if not (parsed.database or "").endswith("test"):
        pytest.skip("TEST_DATABASE_URL must name a database ending in 'test'")

    try:
        with psycopg.connect(
            host=parsed.host,
            port=parsed.port,
            dbname=parsed.database,
            user=parsed.username,
            password=parsed.password,
            connect_timeout=3,
        ):
            pass
    except Exception:
        pytest.skip(
            "the PostgreSQL test database is not reachable (docker compose up -d)"
        )

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["url"] = url
    command.downgrade(config, "base")
    command.upgrade(config, "head")

    engine = db_session.build_engine(url)
    yield engine
    engine.dispose()

    command.downgrade(config, "base")


@pytest.fixture
def lead_pg_factory(lead_pg_engine) -> sessionmaker[Session]:
    with lead_pg_engine.begin() as connection:
        connection.exec_driver_sql("TRUNCATE leads, customers CASCADE")

    return sessionmaker(lead_pg_engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def no_real_livekit(monkeypatch):
    """No test may ever reach LiveKit Cloud, even when a developer's .env holds real credentials."""

    from app import transfer_cleanup
    from app.config import settings

    for name in ("livekit_url", "livekit_api_key", "livekit_api_secret"):
        monkeypatch.setattr(settings, name, None)
    transfer_cleanup.reset_state()
