import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.config import settings
from app.db.session import dispose_engine
from app.errors import ApiError, api_error_handler
from app.rag.service import KnowledgeBase
from app.routers import (
    admin,
    appointments,
    calendar_availability,
    calendar_booking,
    calls,
    employees,
    knowledge,
    leads,
    portal,
    transfers,
)
from fastapi import FastAPI

logger = logging.getLogger("taskforce-ai-backend")

INGEST_COMMAND = "uv run --project backend python scripts/ingest_knowledge.py"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # The database is only connected to when first used, so the API starts the same
    # way with or without DATABASE_URL.
    if settings.database_url is None:
        logger.info("DATABASE_URL is not set; database features are off")

    # The index is normally built with the ingestion script, not here.
    # A problem with the knowledge files must not stop the API from starting.
    try:
        knowledge_base = KnowledgeBase(settings)

        if settings.auto_ingest_on_startup:
            result = knowledge_base.ingest()
            logger.info("Knowledge index after auto-ingest: %s", result["status"])
        else:
            # A cheap check: nothing is written and the model is not loaded.
            plan = knowledge_base.ingest(dry_run=True)
            if plan["status"] == "up_to_date":
                logger.info("Knowledge index is up to date")
            else:
                logger.warning(
                    "Knowledge index is %s. Run: %s",
                    plan["status"].replace("_", " "),
                    INGEST_COMMAND,
                )

        if knowledge_base.is_index_usable():
            knowledge_base.search("warm up")  # Load the model before the first caller.

        app.state.knowledge_base = knowledge_base
    except Exception:
        logger.exception("Knowledge base failed to start; search will return 503")

    yield

    dispose_engine()


app = FastAPI(
    title="TaskForce AI Voice Agent API",
    description="Backend API for the multilingual AI receptionist",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_exception_handler(ApiError, api_error_handler)
app.include_router(knowledge.router)
app.include_router(leads.router)
app.include_router(calendar_availability.router)
app.include_router(calendar_booking.router)
app.include_router(appointments.router)
app.include_router(calls.router)
app.include_router(admin.router)
app.include_router(portal.router)
app.include_router(employees.router)
app.include_router(transfers.router)


@app.get("/")
async def root():
    return {"message": "TaskForce AI Voice Agent API is running"}


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "taskforce-ai-backend"}
