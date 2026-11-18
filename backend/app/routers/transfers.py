"""Human transfer requests: /api/transfers (phase 1: request, list, accept, decline, cancel).

Every route needs the X-Agent-API-Key (held only by the website server and the voice agent).
  * The voice agent (a trusted caller) creates and cancels requests for ITS call; the call is
    looked up by its record, never by a room name a browser supplied.
  * Employee actions carry the employee id of the website's verified session.
A request references the existing call record and never changes it. "accepted" does not mean the
employee is connected to the customer.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app import transfers
from app.db.session import get_session
from app.errors import ApiError
from app.routers.employees import PresenceOut, presence_out
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

router = APIRouter(
    prefix="/api/transfers",
    tags=["transfers"],
    route_class=SafeValidationRoute,
    dependencies=[Depends(require_agent_api_key)],
)


class TransferOut(BaseModel):
    transfer_id: uuid.UUID
    status: str
    call_reference: str
    # The saved customer's name only when a profile is linked; otherwise null (shown as Anonymous).
    # No phone number, email address or account is ever included.
    caller_name: str | None
    language: str | None
    interested_service: str | None
    reason: str
    handoff_summary: str | None
    requested_at: datetime
    expires_at: datetime
    seconds_remaining: int
    accepted_at: datetime | None
    connect_deadline_at: datetime | None
    failure_reason: str | None
    # Only in answers to the trusted agent.
    call_id: uuid.UUID | None = None


def transfer_out(info: transfers.TransferInfo, *, for_agent: bool = False) -> TransferOut:
    t = info.transfer
    expires = t.expires_at if t.expires_at.tzinfo else t.expires_at.replace(tzinfo=UTC)
    deadline = t.connect_deadline_at
    remaining_until = expires
    if t.status == "accepted" and deadline is not None:
        remaining_until = deadline if deadline.tzinfo else deadline.replace(tzinfo=UTC)
    seconds = (
        max(0, int((remaining_until - transfers.utcnow()).total_seconds()))
        if t.status in ("waiting", "accepted")
        else 0
    )
    return TransferOut(
        transfer_id=t.id,
        status=t.status,
        call_reference=info.call_reference,
        caller_name=info.caller_name,
        language=info.language,
        interested_service=info.interested_service,
        reason=t.reason,
        handoff_summary=t.handoff_summary,
        requested_at=t.requested_at,
        expires_at=t.expires_at,
        seconds_remaining=seconds,
        accepted_at=t.accepted_at,
        connect_deadline_at=t.connect_deadline_at,
        failure_reason=t.failure_reason,
        call_id=t.call_id if for_agent else None,
    )


# ---- requests (trusted agent) ------------------------------------------------------------------------------


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    call_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=300)
    # Short context written by the agent. May be left out: nothing is invented here.
    handoff_summary: str | None = Field(default=None, max_length=1000)
    # The same logical request always carries the same key, so a retry never duplicates it.
    idempotency_key: uuid.UUID

    @field_validator("handoff_summary")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        return value or None


class RequestResponse(BaseModel):
    success: bool = True
    # requested | already_requested | no_employee_available | outside_support_hours
    result: str
    transfer: TransferOut


@router.post("/request", response_model=RequestResponse, status_code=201)
def request_transfer(
    body: RequestBody,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
) -> RequestResponse:
    """201 when a record was created (waiting, or an unavailable attempt kept for later analysis);
    200 when the same request already exists."""

    outcome = transfers.request_transfer(
        session,
        call_id=body.call_id,
        reason=body.reason,
        handoff_summary=body.handoff_summary,
        idempotency_key=body.idempotency_key,
    )
    if not outcome.created:
        response.status_code = 200
    info = transfers.describe(session, [outcome.transfer])[0]
    return RequestResponse(result=outcome.result, transfer=transfer_out(info, for_agent=True))


class CancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: uuid.UUID


class CancelResponse(BaseModel):
    success: bool = True
    result: str  # cancelled | already_cancelled
    transfer: TransferOut


@router.post("/{transfer_id}/cancel", response_model=CancelResponse)
def cancel_transfer(
    transfer_id: uuid.UUID,
    body: CancelBody,
    session: Annotated[Session, Depends(get_session)],
) -> CancelResponse:
    outcome = transfers.cancel(session, transfer_id, body.call_id)
    info = transfers.describe(session, [outcome.transfer])[0]
    return CancelResponse(result=outcome.result, transfer=transfer_out(info, for_agent=True))


# ---- what an employee sees and does -----------------------------------------------------------------------------


class PendingResponse(BaseModel):
    success: bool = True
    presence: PresenceOut
    incoming: list[TransferOut]
    active: TransferOut | None


@router.get("/pending", response_model=PendingResponse)
def pending(
    employee_id: Annotated[uuid.UUID, Query()],
    session: Annotated[Session, Depends(get_session)],
) -> PendingResponse:
    """Requests this employee may accept now (not expired, not declined by them), plus their own
    accepted call. An employee who is not effectively Available gets none."""

    result = transfers.pending_for(session, employee_id)
    return PendingResponse(
        presence=presence_out(result.presence),
        incoming=[transfer_out(i) for i in result.incoming],
        active=transfer_out(result.active) if result.active else None,
    )


class EmployeeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: uuid.UUID


class AcceptResponse(BaseModel):
    success: bool = True
    result: Literal["accepted", "already_accepted"]
    transfer: TransferOut


@router.post("/{transfer_id}/accept", response_model=AcceptResponse)
def accept_transfer(
    transfer_id: uuid.UUID,
    body: EmployeeBody,
    session: Annotated[Session, Depends(get_session)],
) -> AcceptResponse:
    """One employee takes the request. 409 answers: already_assigned, employee_busy,
    employee_unavailable, request_expired, request_cancelled, request_closed."""

    outcome = transfers.accept(session, transfer_id, body.employee_id)
    return AcceptResponse(result=outcome.result, transfer=transfer_out(outcome.info))  # type: ignore[arg-type]


class DeclineResponse(BaseModel):
    success: bool = True
    result: Literal["declined", "closed_all_declined"]
    transfer_id: uuid.UUID


@router.post("/{transfer_id}/decline", response_model=DeclineResponse)
def decline_transfer(
    transfer_id: uuid.UUID,
    body: EmployeeBody,
    session: Annotated[Session, Depends(get_session)],
) -> DeclineResponse:
    outcome = transfers.decline(session, transfer_id, body.employee_id)
    return DeclineResponse(result=outcome.result, transfer_id=outcome.transfer_id)  # type: ignore[arg-type]


class StatusResponse(BaseModel):
    success: bool = True
    transfer: TransferOut


@router.get("/{transfer_id}", response_model=StatusResponse)
def get_transfer(
    transfer_id: uuid.UUID,
    session: Annotated[Session, Depends(get_session)],
    employee_id: Annotated[uuid.UUID | None, Query()] = None,
    call_id: Annotated[uuid.UUID | None, Query()] = None,
) -> StatusResponse:
    """Exactly one of employee_id (an employee: their own or a still-waiting request) or call_id
    (the trusted agent, for its own call's transfer)."""

    if (employee_id is None) == (call_id is None):
        raise ApiError(422, "validation_error", "Give exactly one of employee_id or call_id.")
    if employee_id is not None:
        info = transfers.get_for_employee(session, transfer_id, employee_id)
        return StatusResponse(transfer=transfer_out(info))
    assert call_id is not None
    info = transfers.get_for_agent(session, transfer_id, call_id)
    return StatusResponse(transfer=transfer_out(info, for_agent=True))
