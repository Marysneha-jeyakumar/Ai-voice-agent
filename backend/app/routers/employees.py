"""Employee presence for human transfer: /api/employees (availability and heartbeat).

Every route needs the X-Agent-API-Key, which only the website SERVER holds. The employee id is the
website's verified session user: the Next.js server checks the employee role first and sends that
id; a browser can never call this API or choose the id. The backend checks only that the account
exists. Whether an employee counts as online or busy is decided here, not by the caller.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app import transfers
from app.config import settings
from app.db.session import get_session
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

router = APIRouter(
    prefix="/api/employees",
    tags=["employees"],
    route_class=SafeValidationRoute,
    dependencies=[Depends(require_agent_api_key)],
)


class PresenceOut(BaseModel):
    availability: Literal["available", "offline"]  # what the employee chose
    status: Literal["available", "offline", "busy"]  # what the backend says
    last_seen_at: str | None
    heartbeat_seconds: int
    expiry_seconds: int
    support_open: bool


class PresenceResponse(BaseModel):
    success: bool = True
    presence: PresenceOut


def presence_out(view: transfers.PresenceView) -> PresenceOut:
    return PresenceOut(
        availability=view.availability,  # type: ignore[arg-type]
        status=view.status,  # type: ignore[arg-type]
        last_seen_at=view.last_seen_at.isoformat() if view.last_seen_at else None,
        heartbeat_seconds=settings.employee_heartbeat_seconds,
        expiry_seconds=settings.employee_availability_expiry_seconds,
        support_open=transfers.support_open(transfers.utcnow()),
    )


class AvailabilityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: uuid.UUID
    availability: Literal["available", "offline"]


class HeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: uuid.UUID


@router.patch("/availability", response_model=PresenceResponse)
def set_availability(
    body: AvailabilityRequest, session: Annotated[Session, Depends(get_session)]
) -> PresenceResponse:
    """Choose Available or Offline. Choosing Available also counts as a first heartbeat."""

    view = transfers.set_availability(session, body.employee_id, body.availability)
    return PresenceResponse(presence=presence_out(view))


@router.post("/heartbeat", response_model=PresenceResponse)
def heartbeat(
    body: HeartbeatRequest, session: Annotated[Session, Depends(get_session)]
) -> PresenceResponse:
    """Called every few seconds while the dashboard is open. A stale heartbeat makes an Available
    employee Offline by itself, whatever the browser does."""

    view = transfers.heartbeat(session, body.employee_id)
    return PresenceResponse(presence=presence_out(view))
