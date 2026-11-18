"""POST /api/appointments/{id}/retry-notification: retry the internal team email.

Only the notification is retried. Nothing is created in the database or in Google
Calendar, and no calendar invitation is sent again.
"""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.orm import Session

from app.booking import retry_team_notification
from app.db.session import get_session
from app.errors import ApiError
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

logger = logging.getLogger("taskforce-ai-backend")

router = APIRouter(
    prefix="/api/appointments", tags=["appointments"], route_class=SafeValidationRoute
)


class RetryResponse(BaseModel):
    success: bool = True
    appointment_id: uuid.UUID
    booking_status: str
    # already_sent: nothing was sent now. sent / failed: the result of this attempt.
    result: str
    # "sent" means Resend accepted the email, not that it reached an inbox.
    team_notification_status: str
    customer_invitation_status: str
    # True when the customer's Google invitation did not go out. It is never recreated
    # automatically: someone must check it by hand.
    invitation_needs_manual_review: bool


@router.post(
    "/{appointment_id}/retry-notification",
    response_model=RetryResponse,
    dependencies=[Depends(require_agent_api_key)],
    responses={
        401: {"description": "Missing or wrong X-Agent-API-Key."},
        404: {"description": "No such appointment."},
        409: {
            "description": "Not confirmed, already being sent, or needs manual checking."
        },
        502: {"description": "The email service did not accept it. Try again later."},
        503: {
            "description": "Internal email is not configured, or the database is down."
        },
    },
)
def retry_notification(
    appointment_id: uuid.UUID, session: Annotated[Session, Depends(get_session)]
) -> RetryResponse:
    """Retry the internal booking email once, safely (same idempotency key and content)."""

    try:
        outcome = retry_team_notification(session, appointment_id)
    except ApiError:
        raise
    except (OperationalError, InterfaceError):
        logger.error("Notification retry failed: the database could not be reached")
        raise ApiError(
            503,
            "database_unavailable",
            "The database is unavailable. Try again shortly.",
        ) from None
    except Exception:
        logger.error("Notification retry failed unexpectedly", exc_info=True)
        raise ApiError(500, "internal_error", "Something went wrong.") from None

    appointment = outcome.appointment
    if outcome.result == "failed":
        raise ApiError(
            502,
            "notification_failed",
            "The email service did not accept the message. Try again later.",
            appointment_id=str(appointment.id),
            booking_status=appointment.status,
            team_notification_status=appointment.team_notification_status,
        )

    return RetryResponse(
        appointment_id=appointment.id,
        booking_status=appointment.status,
        result=outcome.result,
        team_notification_status=appointment.team_notification_status,
        customer_invitation_status=appointment.customer_invitation_status,
        invitation_needs_manual_review=appointment.customer_invitation_status
        not in ("sent", "on_calendar"),
    )
