"""Database engine, session factory and the FastAPI session dependency.

Nothing connects to the database until it is first used, so the API (and the RAG
search) start the same way with or without DATABASE_URL.

The URL comes only from the DATABASE_URL environment variable. Plain
"postgresql://" and "postgres://" URLs, as given by managed providers, are accepted
and use the psycopg 3 driver.
"""

import logging
import threading
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.errors import ApiError

logger = logging.getLogger("taskforce-ai-backend")

_lock = threading.Lock()
_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


class DatabaseNotConfiguredError(RuntimeError):
    """DATABASE_URL is missing or empty."""


def normalize_database_url(raw_url: str) -> URL:
    """Parse a URL and choose the psycopg 3 driver for PostgreSQL."""

    url = make_url(raw_url)

    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")

    return url


def build_engine(raw_url: str) -> Engine:
    url = normalize_database_url(raw_url)

    options: dict = {
        # SQLAlchemy errors would otherwise print query parameters, which can hold
        # customers' names, emails and phone numbers.
        "hide_parameters": True,
        "pool_pre_ping": True,
    }

    if url.get_backend_name() == "postgresql":
        options.update(
            pool_size=5,
            max_overflow=5,
            pool_recycle=1800,
            connect_args={
                "connect_timeout": 5,
                "options": "-c statement_timeout=5000",
            },
        )

    return create_engine(url, **options)


def get_session_factory() -> sessionmaker[Session]:
    """Create the engine on first use and reuse it afterwards."""

    global _engine, _session_factory

    if _session_factory is None:
        with _lock:
            if _session_factory is None:
                secret = settings.database_url
                if secret is None or not secret.get_secret_value().strip():
                    raise DatabaseNotConfiguredError("DATABASE_URL is not set")

                _engine = build_engine(secret.get_secret_value())
                _session_factory = sessionmaker(_engine, expire_on_commit=False)

    return _session_factory


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request.

    The caller commits. If the request fails, the open transaction is rolled back and
    the session is closed. Database problems are reported as a 503 ApiError without details.
    """

    try:
        factory = get_session_factory()
    except DatabaseNotConfiguredError:
        raise ApiError(
            503, "service_unavailable", "Database is not configured."
        ) from None
    except Exception:
        # A malformed URL, for example. Never put the URL in a log or a response.
        logger.error("DATABASE_URL could not be used to create a database engine")
        raise ApiError(503, "service_unavailable", "Database is unavailable.") from None

    with factory() as session:
        try:
            yield session
        except Exception:
            session.rollback()
            raise


def check_connection() -> None:
    """Raise an error if the database cannot be reached."""

    with get_session_factory()() as session:
        session.execute(text("SELECT 1"))


def dispose_engine() -> None:
    """Close pooled connections and forget the engine (shutdown, tests)."""

    global _engine, _session_factory

    with _lock:
        if _engine is not None:
            _engine.dispose()
        _engine = None
        _session_factory = None
