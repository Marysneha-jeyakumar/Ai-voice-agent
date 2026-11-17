"""POST /api/calendar/availability: free demonstration times, for the voice agent.

Read-only. It reuses the agent-key check used by the lead API, and the validation-error
style of the leads router (which never repeats what the caller sent).
"""

import logging
import re
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.availability import (
    Availability,
    AvailabilityConfigError,
    AvailabilityRequestError,
    get_availability,
)
from app.errors import ApiError
from app.google_calendar import CalendarError, CalendarNotAuthorizedError
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

logger = logging.getLogger("taskforce-ai-backend")

router = APIRouter(
    prefix="/api/calendar", tags=["calendar"], route_class=SafeValidationRoute
)

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class AvailabilityRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"requested_date": "2026-11-23", "preferred_period": "morning"}
            ]
        },
    )

    requested_date: date = Field(description="The day to check, as YYYY-MM-DD.")
    preferred_period: Literal["morning", "afternoon", "evening"] | None = None
    duration_minutes: int | None = Field(
        default=None,
        strict=True,
        ge=15,
        le=240,
        description="Defaults to the demo length.",
    )

    @field_validator("requested_date", mode="before")
    @classmethod
    def only_iso_dates(cls, value: Any) -> Any:
        if not isinstance(value, str) or not ISO_DATE.match(value.strip()):
            raise ValueError("Give the date as YYYY-MM-DD, for example 2026-11-23.")
        return value.strip()

    @field_validator("preferred_period", mode="before")
    @classmethod
    def period_in_any_case(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower() or None
        return value


class SlotOut(BaseModel):
    start: datetime = Field(description="Timezone-aware start.")
    end: datetime = Field(description="Timezone-aware end.")
    start_time: str = Field(description="Start as HH:MM in the business timezone.")
    end_time: str


class AvailabilityResponse(BaseModel):
    success: bool = True
    requested_date: date
    weekday: str
    timezone: str
    duration_minutes: int
    preferred_period: str | None
    slots: list[SlotOut] = Field(
        description="At most a few, earliest first. May be empty."
    )
    reason: Literal["past_date", "not_working_day", "no_availability"] | None = Field(
        default=None, description="Why there are no slots. Null when there are slots."
    )


def _to_response(result: Availability) -> AvailabilityResponse:
    return AvailabilityResponse(
        requested_date=result.requested_date,
        weekday=result.requested_date.strftime("%A"),
        timezone=result.timezone,
        duration_minutes=result.duration_minutes,
        preferred_period=result.preferred_period,
        slots=[
            SlotOut(
                start=slot.start,
                end=slot.end,
                start_time=slot.start.strftime("%H:%M"),
                end_time=slot.end.strftime("%H:%M"),
            )
            for slot in result.slots
        ],
        reason=result.reason,
    )


@router.post(
    "/availability",
    response_model=AvailabilityResponse,
    dependencies=[Depends(require_agent_api_key)],
    responses={
        401: {"description": "Missing or wrong X-Agent-API-Key."},
        422: {"description": "The date, period or length is not valid."},
        503: {
            "description": "The calendar could not be checked. Nothing is assumed free."
        },
    },
)
def availability(body: AvailabilityRequest) -> AvailabilityResponse:
    """Up to three free demonstration slots on a date (nothing is booked or held)."""

    try:
        result = get_availability(
            body.requested_date, body.preferred_period, body.duration_minutes
        )
    except AvailabilityConfigError as error:
        logger.error("Availability is not configured correctly: %s", error)
        raise ApiError(
            503, "calendar_not_configured", "Availability is not set up yet."
        ) from None
    except AvailabilityRequestError as error:
        raise ApiError(
            422,
            "validation_error",
            "Some details are not valid. See errors.",
            errors=[{"field": error.field, "message": error.message}],
        ) from None
    except CalendarNotAuthorizedError as error:
        # The message names the fix for whoever runs the server. It holds no secrets.
        logger.warning("Calendar needs authorizing: %s", error)
        raise ApiError(
            503,
            "calendar_not_authorized",
            "The calendar connection needs to be authorized again, so availability "
            "cannot be checked right now.",
        ) from None
    except CalendarError as error:
        logger.warning("Calendar could not be read: %s", error)
        raise ApiError(
            503,
            "calendar_unavailable",
            "The calendar could not be checked right now.",
        ) from None
    except Exception:
        logger.error("Availability check failed unexpectedly", exc_info=True)
        raise ApiError(
            500, "internal_error", "Something went wrong while checking availability."
        ) from None

    return _to_response(result)
