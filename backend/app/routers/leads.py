"""POST /api/leads/capture: the voice agent submits a customer and an enquiry."""

import logging
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.errors import ApiError
from app.leads.schemas import LeadCaptureRequest, LeadCaptureResponse
from app.leads.service import capture_lead
from app.security import require_agent_api_key

logger = logging.getLogger("taskforce-ai-backend")

FIELD_MESSAGES = {
    "missing": "This field is required.",
    "extra_forbidden": "This field is not recognised.",
    "bool_type": "This must be true or false.",
    "json_invalid": "The request body is not valid JSON.",
}


def _describe(error: dict) -> dict[str, str]:
    """One validation problem, without the value the caller sent."""

    location = [str(part) for part in error["loc"] if part != "body"]
    message = FIELD_MESSAGES.get(error["type"])

    if message is None:
        message = error["msg"].removeprefix("Value error, ")

    return {"field": ".".join(location) or "request", "message": message}


class SafeValidationRoute(APIRoute):
    """Report validation problems in this API's error shape, without echoing input.

    FastAPI's standard 422 response repeats the submitted values, which here would be
    names, emails and phone numbers. This applies to the leads routes only.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original(request)
            except RequestValidationError as error:
                return JSONResponse(
                    status_code=422,
                    content={
                        "success": False,
                        "error": "validation_error",
                        "message": "Some details are missing or not valid. See errors.",
                        "errors": [_describe(item) for item in error.errors()],
                    },
                )

        return handler


router = APIRouter(prefix="/api/leads", tags=["leads"], route_class=SafeValidationRoute)

ERROR_RESPONSES = {
    401: {"description": "Missing or wrong X-Agent-API-Key."},
    409: {"description": "The email and phone belong to two different customers."},
    422: {"description": "A field is missing or not valid, or consent was not given."},
    503: {"description": "The database is unavailable. Nothing was recorded."},
}


@router.post(
    "/capture",
    response_model=LeadCaptureResponse,
    status_code=201,
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_agent_api_key)],
)
def capture(
    body: LeadCaptureRequest,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
) -> LeadCaptureResponse:
    """Record a customer's contact details and one enquiry (needs consent).

    201 means a new lead was created. 200 means the same idempotency_key was already
    recorded, and the original result is returned.
    """

    try:
        result = capture_lead(session, body)
    except ApiError:
        raise
    except (OperationalError, InterfaceError):
        logger.error("Lead capture failed: the database could not be reached")
        raise ApiError(
            503,
            "database_unavailable",
            "The details could not be saved right now. Nothing was recorded; "
            "please try again shortly.",
        ) from None
    except SQLAlchemyError:
        logger.error("Lead capture failed with a database error", exc_info=True)
        raise ApiError(
            500, "internal_error", "Something went wrong. Nothing was recorded."
        ) from None
    except Exception:
        logger.error("Lead capture failed unexpectedly", exc_info=True)
        raise ApiError(
            500, "internal_error", "Something went wrong. Nothing was recorded."
        ) from None

    logger.info(
        "Lead captured: lead=%s status=%s customer=%s%s",
        result.lead_id,
        result.lead_status,
        "new" if result.customer_created else "existing",
        " (replay)" if result.replayed else "",
    )

    response.status_code = 200 if result.replayed else 201

    return LeadCaptureResponse(
        customer_id=result.customer_id,
        lead_id=result.lead_id,
        lead_status=result.lead_status,
        message=(
            "This enquiry was already recorded."
            if result.replayed
            else "The customer's details and enquiry have been recorded."
        ),
        notices=result.notices,
    )
