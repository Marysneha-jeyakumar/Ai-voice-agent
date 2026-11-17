"""Helpers shared by the lead-capture tests."""

from collections.abc import Callable, Iterator

import main
import pytest
from app.config import settings
from app.db import session as db_session
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session, sessionmaker

AGENT_KEY = "test-agent-key-0123456789abcdef"


def session_dependency(
    factory: sessionmaker[Session],
) -> Callable[[], Iterator[Session]]:
    """A stand-in for get_session that uses a test database."""

    def get_test_session() -> Iterator[Session]:
        with factory() as session:
            try:
                yield session
            except Exception:
                session.rollback()
                raise

    return get_test_session


def make_client(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    monkeypatch.setattr(settings, "agent_api_key", SecretStr(AGENT_KEY))
    main.app.dependency_overrides[db_session.get_session] = session_dependency(factory)
    return TestClient(main.app)
