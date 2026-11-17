"""Shared-secret check for requests from the voice agent.

The agent sends the secret in the X-Agent-API-Key header. The secret lives only in
backend/.env (AGENT_API_KEY) and in the agent's own environment; it is never sent to
a browser. This is deliberately not a full login system.
"""

import hmac
import logging

from fastapi import Header

from app.config import settings
from app.errors import ApiError

logger = logging.getLogger("taskforce-ai-backend")

MIN_KEY_LENGTH = 16


def require_agent_api_key(x_agent_api_key: str | None = Header(default=None)) -> None:
    secret = settings.agent_api_key
    expected = secret.get_secret_value() if secret else ""

    # If the key is missing or too short to be safe, refuse everyone rather than
    # leave the endpoint open.
    if len(expected) < MIN_KEY_LENGTH:
        logger.error("AGENT_API_KEY is missing or too short; lead capture is disabled")
        raise ApiError(
            503, "service_unavailable", "Lead capture is not available right now."
        )

    supplied = (x_agent_api_key or "").encode("utf-8")

    # Constant-time comparison, so response timing reveals nothing about the key.
    if not supplied or not hmac.compare_digest(supplied, expected.encode("utf-8")):
        raise ApiError(
            401, "unauthorized", "A valid X-Agent-API-Key header is required."
        )
