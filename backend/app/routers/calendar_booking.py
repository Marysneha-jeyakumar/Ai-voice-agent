"""POST /api/calendar/book: book a demonstration (Google event + Meet link), for the voice agent.

The work is done in app/booking.py. This file only checks the request, calls it and
shapes the answer. Errors never carry Google's raw text, tokens or the customer's data.
"""

import logging
import uuid
from datetime import datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.availability import AvailabilityConfigError, AvailabilityRequestError
from app.booking import BookingRequest, as_utc, book_appointment, invitation_recipient
from app.db.session import get_session
from app.errors import ApiError
from app.leads.normalize import normalize_email
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

logger = logging.getLogger("taskforce-ai-backend")

router = APIRouter(
    prefix="/api/calendar", tags=["calendar"], route_class=SafeValidationRoute
)


class BookRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "customer_id": "3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10",
                    "lead_id": "8d1c4e2a-52f1-4b83-8f0e-6a9d7c3b2e41",
                    "selected_start": "2026-11-23T14:00:00",
                    "duration_minutes": 30,
                    "timezone": "Asia/Colombo",
                    "idempotency_key": "b7e5a1d0-9f33-4c1b-a2d4-0e8f6c5b7a19",
                }
            ]
        },
    )

    customer_id: uuid.UUID
    lead_id: uuid.UUID | None = None
    # A time with an offset, or without one (then `timezone` says which).
    selected_start: datetime
    duration_minutes: int | None = Field(default=None, strict=True, ge=15, le=240)
    timezone: str
    # A fresh UUID per booking attempt. Reuse the SAME one when retrying that booking.
    idempotency_key: uuid.UUID
    # Optional: send the invitation here instead of the customer's own email.
    invitation_email: str | None = None

    @field_validator("invitation_email")
    @classmethod
    def valid_invitation_email(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_email(value)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value.strip())
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Use a timezone name such as Asia/Colombo.") from None
        return value.strip()

    @field_validator("selected_start", mode="before")
    @classmethod
    def only_text(cls, value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError("Give the start as text, for example 2026-11-23T14:00:00.")
        return value

    @model_validator(mode="after")
    def attach_timezone(self) -> "BookRequest":
        if self.selected_start.tzinfo is None:
            self.selected_start = self.selected_start.replace(
                tzinfo=ZoneInfo(self.timezone)
            )
        return self


class BookResponse(BaseModel):
    success: bool = True
    appointment_id: uuid.UUID
    booking_status: str
    appointment_date: str
    start_time: str
    end_time: str
    timezone: str
    google_event_id: str
    meet_url: str | None
    customer_invitation_status: str
    team_notification_status: str
    # The separate confirmation email to the customer: disabled, pending, sending, sent or failed.
    customer_email_status: str
    # The address the invitation was sent to.
    invitation_email: str | None


@router.post(
    "/book",
    response_model=BookResponse,
    status_code=201,
    dependencies=[Depends(require_agent_api_key)],
    responses={
        401: {"description": "Missing or wrong X-Agent-API-Key."},
        404: {"description": "The customer or enquiry was not found."},
        409: {"description": "The time is no longer available."},
        422: {"description": "A value is not valid, or the customer has no email."},
        503: {
            "description": "Not booked (yet): see booking_status. Retry with the same key."
        },
    },
)
def book(
    body: BookRequest,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
) -> BookResponse:
    """Book a demonstration for an existing customer. Safe to retry with the same key."""

    try:
        result = book_appointment(
            session,
            BookingRequest(
                customer_id=body.customer_id,
                lead_id=body.lead_id,
                selected_start=as_utc(body.selected_start),
                duration_minutes=body.duration_minutes,
                idempotency_key=body.idempotency_key,
                invitation_email=body.invitation_email,
            ),
        )
    except ApiError:
        raise
    except AvailabilityConfigError as error:
        logger.error("Booking is not configured correctly: %s", error)
        raise ApiError(
            503, "calendar_not_configured", "Booking is not set up yet."
        ) from None
    except AvailabilityRequestError as error:
        raise ApiError(
            422,
            "validation_error",
            "Some details are not valid. See errors.",
            errors=[{"field": error.field, "message": error.message}],
        ) from None
    except (OperationalError, InterfaceError):
        logger.error("Booking failed: the database could not be reached")
        raise ApiError(
            503,
            "database_unavailable",
            "The booking could not be saved right now. Please try again shortly.",
        ) from None
    except SQLAlchemyError:
        logger.error("Booking failed with a database error", exc_info=True)
        raise ApiError(500, "internal_error", "Something went wrong.") from None
    except Exception:
        logger.error("Booking failed unexpectedly", exc_info=True)
        raise ApiError(500, "internal_error", "Something went wrong.") from None

    appointment = result.appointment
    zone = ZoneInfo(appointment.timezone)
    start = as_utc(appointment.start_at).astimezone(zone)
    end = as_utc(appointment.end_at).astimezone(zone)
    response.status_code = 200 if result.replayed else 201

    return BookResponse(
        appointment_id=appointment.id,
        booking_status=appointment.status,
        appointment_date=start.date().isoformat(),
        start_time=start.strftime("%H:%M"),
        end_time=end.strftime("%H:%M"),
        timezone=appointment.timezone,
        google_event_id=appointment.google_event_id,
        meet_url=appointment.meet_url,
        customer_invitation_status=appointment.customer_invitation_status,
        team_notification_status=appointment.team_notification_status,
        customer_email_status=appointment.customer_email_status,
        invitation_email=invitation_recipient(appointment, result.customer) or None,
    )
