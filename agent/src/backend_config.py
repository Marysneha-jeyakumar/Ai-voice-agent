"""Where the FastAPI backend is, and the secret the agent uses to prove who it is.

One place for every environment variable the agent's backend clients read (see agent/.env.example).
Values are read when needed, never at import, so a change takes effect at once and tests can set them.
No LiveKit imports and no network access here.
"""

import os

# BACKEND_API_URL        where the backend is, e.g. https://api.example.com
# AGENT_API_KEY          the shared secret sent as X-Agent-API-Key (never logged)
# KNOWLEDGE_API_URL      the backend's address for company-knowledge lookups (there is deliberately no default)
# LEAD_FALLBACK_CONTACT  optional: an alternative the company approved for customers to use if saving fails
BACKEND_API_URL_VARIABLE = "BACKEND_API_URL"
AGENT_API_KEY_VARIABLE = "AGENT_API_KEY"
KNOWLEDGE_API_URL_VARIABLE = "KNOWLEDGE_API_URL"
LEAD_FALLBACK_CONTACT_VARIABLE = "LEAD_FALLBACK_CONTACT"


def _http_url(variable: str) -> str | None:
    url = os.getenv(variable, "").strip().rstrip("/")

    return url if url.startswith(("http://", "https://")) else None


def backend_api_url() -> str | None:
    return _http_url(BACKEND_API_URL_VARIABLE)


def knowledge_api_url() -> str | None:
    """The backend address for knowledge lookups, read when needed so a change takes effect at once."""

    return _http_url(KNOWLEDGE_API_URL_VARIABLE)


def agent_api_key() -> str | None:
    return os.getenv(AGENT_API_KEY_VARIABLE, "").strip() or None


def fallback_contact() -> str:
    return os.getenv(LEAD_FALLBACK_CONTACT_VARIABLE, "").strip()
