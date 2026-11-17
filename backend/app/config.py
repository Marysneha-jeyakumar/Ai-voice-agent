"""Backend settings, read from environment variables or backend/.env."""

from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        extra="ignore",
    )

    # Company documents (.md and .txt). Folders starting with _ are ignored, so the
    # raw scraped pages in _raw_website/ are NOT indexed.
    knowledge_dir: Path = PROJECT_ROOT / "knowledge"

    # Persistent ChromaDB location. Git-ignored.
    chroma_dir: Path = BACKEND_DIR / "data" / "chroma"
    chroma_collection: str = "taskforce_knowledge"

    # Local embedding model. No API cost.
    embedding_model: str = "intfloat/multilingual-e5-small"

    # Chunking.
    chunk_size: int = 900
    chunk_overlap: int = 120

    # Sample data in knowledge/mock/ is labelled MOCK. Turn it off with
    # INCLUDE_MOCK_KNOWLEDGE=false once the real answers are in.
    include_mock_knowledge: bool = True

    # Normally the index is built with scripts/ingest_knowledge.py. Set
    # AUTO_INGEST_ON_STARTUP=true to also ingest when the API starts.
    auto_ingest_on_startup: bool = False

    # PostgreSQL connection URL, from the DATABASE_URL environment variable only.
    # SecretStr keeps the password out of logs and repr output.
    database_url: SecretStr | None = None
    # Optional separate login for Alembic migrations (needs permission to change
    # tables). Falls back to DATABASE_URL.
    database_migration_url: SecretStr | None = None

    # Shared secret the voice agent sends in the X-Agent-API-Key header when it
    # writes leads. Environment only. At least 16 characters; if it is missing the
    # write endpoint refuses every request.
    agent_api_key: SecretStr | None = None

    # Country assumed for phone numbers written without a country code.
    default_phone_region: str = "LK"

    # Google Calendar (OAuth 2.0, a "Desktop app" client, your own Google account).
    # Relative paths are relative to the backend folder. Both files are git-ignored
    # and must stay that way. See the README: "Google Calendar setup".
    google_credentials_file: Path = Path("secrets/google/credentials.json")
    google_token_file: Path = Path("secrets/google/token.json")
    # Always the account's main calendar.
    google_calendar_id: str = "primary"
    # The timezone in which "a day" is read, when a caller asks about a date.
    google_calendar_timezone: str = "Asia/Colombo"

    # Demonstration availability (POST /api/calendar/availability). The business
    # timezone is GOOGLE_CALENDAR_TIMEZONE above. Times are written HH:MM. They are
    # checked when availability is requested, so a typo cannot stop the backend starting.
    business_hours_start: str = "09:30"
    business_hours_end: str = "17:30"
    # Days demonstrations can be held, e.g. "Mon,Tue,Wed,Thu,Fri". Deliberately NOT
    # assumed: while it is empty, availability reports that it is not set up.
    business_working_days: str | None = None
    demo_duration_minutes: int = 30
    slot_interval_minutes: int = 30
    max_availability_slots: int = 3
    # Parts of the day a caller can ask for, as HH:MM-HH:MM.
    period_morning: str = "09:30-12:00"
    period_afternoon: str = "12:00-17:00"
    period_evening: str = "17:00-17:30"

    # Booking (POST /api/calendar/book).
    # Internal "new booking" email to the company, through Resend (https://resend.com).
    # The customer's invitation is the Google Calendar invitation, not an email from here.
    # All three must be set to send it; otherwise the status is "not_configured".
    resend_api_key: SecretStr | None = None
    resend_from_email: str | None = None
    taskforce_notification_email: str | None = None

    @field_validator("google_credentials_file", "google_token_file")
    @classmethod
    def _relative_to_backend(cls, path: Path) -> Path:
        return path if path.is_absolute() else BACKEND_DIR / path

    # Retrieval behaviour.
    rag_top_k: int = 6
    # Cosine similarity floor. e5 scores cluster in 0.75-0.93 and off-topic questions
    # still score about 0.76-0.80, so no floor separates them. Claude decides relevance.
    rag_min_score: float = 0.0


settings = Settings()
