"""Website accounts and the customer portal.

POST /api/users/sync     the website's server records a verified Google sign-in.
GET  /api/portal/appointments   the appointments of ONE signed-in user.

Both need the X-Agent-API-Key, which only the website's server holds. A user is linked
to appointments ONLY through calls they started while signed in (the user id travels in
the server-signed LiveKit token and is saved on the call record). A spoken or typed
email address never links anything, so nobody sees a guest booking just by sharing an
email address with it.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Appointment, CallRecord, Customer, Lead, User, utcnow
from app.db.session import get_session
from app.errors import ApiError
from app.leads.normalize import (
    clean_text,
    normalize_email,
    normalize_name,
    normalize_phone,
)
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

router = APIRouter(
    tags=["portal"],
    route_class=SafeValidationRoute,
    dependencies=[Depends(require_agent_api_key)],
)


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    google_sub: str = Field(min_length=1, max_length=64, pattern=r"^[\w.\-]+$")
    email: str = Field(min_length=3, max_length=254)
    name: str | None = Field(default=None, max_length=200)

    @field_validator("email")
    @classmethod
    def lower_email(cls, value: str) -> str:
        value = value.lower()
        if "@" not in value:
            raise ValueError("Enter a valid email address.")
        return value


class SyncResponse(BaseModel):
    success: bool = True
    user_id: uuid.UUID


@router.post("/api/users/sync", response_model=SyncResponse)
def sync_user(
    body: SyncRequest, session: Annotated[Session, Depends(get_session)]
) -> SyncResponse:
    """Create the user on first sign-in, or refresh their name, email and last login."""

    for _attempt in range(2):
        user = session.scalar(select(User).where(User.google_sub == body.google_sub))
        if user is None:
            user = User(google_sub=body.google_sub, email=body.email, name=body.name)
            session.add(user)
        else:
            user.email, user.name, user.last_login_at = (
                body.email,
                body.name,
                datetime.now(UTC),
            )
        try:
            session.commit()
            return SyncResponse(user_id=user.id)
        except IntegrityError:  # The same person signed in twice at once.
            session.rollback()

    raise ApiError(503, "busy", "Please try again.")


class PortalAppointment(BaseModel):
    appointment_id: uuid.UUID
    start_at: datetime
    end_at: datetime
    timezone: str
    status: str
    meet_url: str | None
    interested_service: str | None


class PortalAppointments(BaseModel):
    success: bool = True
    items: list[PortalAppointment]


@router.get("/api/portal/appointments", response_model=PortalAppointments)
def portal_appointments(
    session: Annotated[Session, Depends(get_session)],
    user_id: Annotated[uuid.UUID, Query()],
) -> PortalAppointments:
    """Only appointments booked during calls this user started while signed in."""

    rows = session.execute(
        select(Appointment, Lead.interested_service)
        .join(CallRecord, CallRecord.appointment_id == Appointment.id)
        .outerjoin(Lead, Lead.id == Appointment.lead_id)
        .where(CallRecord.user_id == user_id, Appointment.status == "confirmed")
        .order_by(Appointment.start_at.desc())
    ).all()

    return PortalAppointments(
        items=[
            PortalAppointment(
                appointment_id=a.id,
                start_at=a.start_at,
                end_at=a.end_at,
                timezone=a.timezone,
                status=a.status,
                meet_url=a.meet_url,
                interested_service=service,
            )
            for a, service in {a.id: (a, service) for a, service in rows}.values()
        ]
    )


# ---- contact details: validation, the signed-in user's profile, and updating it ---------------------------


def linked_customer(session: Session, user_id: uuid.UUID) -> Customer | None:
    """The customer record that was CREATED during a call this user made while signed in.

    This is the only kind of link there is. A guest record that merely has the same email
    or phone is never returned, so nothing is exposed and nothing is linked by a match.
    """

    return session.scalars(
        select(Customer)
        .join(CallRecord, CallRecord.customer_id == Customer.id)
        .where(
            CallRecord.user_id == user_id,
            Customer.created_at >= CallRecord.started_at,
            or_(
                CallRecord.ended_at.is_(None),
                Customer.created_at <= CallRecord.ended_at,
            ),
        )
        .order_by(Customer.created_at.desc())
        .limit(1)
    ).first()


class ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    company_name: str | None = None


class ValidateResponse(BaseModel):
    success: bool = True
    valid: bool
    # Only the fields that were given and are valid, in their stored form.
    values: dict[str, str]
    # Field name to a plain message. Never repeats what was sent.
    errors: dict[str, str]


@router.post("/api/contacts/validate", response_model=ValidateResponse)
def validate_contacts(body: ValidateRequest) -> ValidateResponse:
    """Check and normalise contact details with the same rules lead capture uses."""

    values: dict[str, str] = {}
    errors: dict[str, str] = {}
    checks = (
        ("full_name", body.full_name, normalize_name),
        ("email", body.email, normalize_email),
        (
            "phone",
            body.phone,
            lambda v: normalize_phone(v, settings.default_phone_region),
        ),
        ("company_name", body.company_name, lambda v: clean_text(v)[:200]),
    )
    for field, raw, normalize in checks:
        if raw is None or not raw.strip():
            continue
        try:
            values[field] = normalize(raw)
        except ValueError as error:
            errors[field] = str(error)

    return ValidateResponse(valid=not errors, values=values, errors=errors)


class ProfileCustomer(BaseModel):
    customer_id: uuid.UUID
    full_name: str
    # Only a phone the customer confirmed on screen or by voice. Never an unconfirmed one.
    phone: str | None
    phone_confirmed: bool
    company_name: str | None


class Profile(BaseModel):
    success: bool = True
    user_id: uuid.UUID
    name: str | None
    email: str
    # Website sign-in only accepts Google accounts whose email Google has verified.
    email_verified: bool = True
    customer: ProfileCustomer | None


@router.get("/api/portal/profile", response_model=Profile)
def portal_profile(
    session: Annotated[Session, Depends(get_session)],
    user_id: Annotated[uuid.UUID, Query()],
) -> Profile:
    """The signed-in user's own account details and their securely linked customer record."""

    user = session.get(User, user_id)
    if user is None:
        raise ApiError(404, "user_not_found", "That account was not found.")

    customer = linked_customer(session, user_id)

    return Profile(
        user_id=user.id,
        name=user.name,
        email=user.email,
        customer=(
            ProfileCustomer(
                customer_id=customer.id,
                full_name=customer.full_name,
                phone=customer.phone if customer.phone_confirmed else None,
                phone_confirmed=customer.phone_confirmed,
                company_name=customer.company_name,
            )
            if customer
            else None
        ),
    )


class ContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: uuid.UUID
    phone: str | None = None
    company_name: str | None = Field(default=None, max_length=200)
    # True only if the customer confirmed THIS number on screen. Not an ownership check.
    phone_confirmed: StrictBool = False
    # The customer's permission to store these details (the same requirement as lead capture).
    contact_consent: StrictBool

    @field_validator("phone", "company_name")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        return value or None


class ContactResponse(BaseModel):
    success: bool = True
    customer: ProfileCustomer


@router.post("/api/portal/contact", response_model=ContactResponse)
def update_contact(
    body: ContactUpdate, session: Annotated[Session, Depends(get_session)]
) -> ContactResponse:
    """Save or change the phone and company of the customer linked to this signed-in user.

    The login email is never touched. A changed phone drops its old confirmation and is
    marked confirmed again only because the customer confirmed it on screen (still not
    ownership-verified).
    """

    def bad(field: str, message: str) -> ApiError:
        return ApiError(
            422,
            "validation_error",
            "Some details are not valid. See errors.",
            errors=[{"field": field, "message": message}],
        )

    if body.contact_consent is not True:
        raise bad("contact_consent", "Permission to store the details is required.")
    if body.phone is None and body.company_name is None:
        raise bad("request", "Send a phone number or a company name.")
    if body.phone is not None and body.phone_confirmed is not True:
        raise bad(
            "phone_confirmed",
            "The customer must confirm the phone number on screen first.",
        )

    phone = None
    if body.phone is not None:
        try:
            phone = normalize_phone(body.phone, settings.default_phone_region)
        except ValueError as error:
            raise bad("phone", str(error)) from None

    user = session.get(User, body.user_id)
    customer = linked_customer(session, body.user_id) if user else None
    if customer is None:
        raise ApiError(
            404,
            "no_linked_customer",
            "No customer profile is linked to this account yet.",
        )

    if phone is not None and phone != customer.phone:
        taken = session.scalars(
            select(Customer.id).where(Customer.phone == phone)
        ).first()
        if taken is not None:
            # Do not say whose number it is.
            raise ApiError(409, "phone_in_use", "That phone number cannot be used.")
        customer.phone = phone
        customer.phone_confirmed = True
        customer.phone_confirmed_at = utcnow()
    elif phone is not None and not customer.phone_confirmed:
        customer.phone_confirmed = True
        customer.phone_confirmed_at = utcnow()

    if body.company_name is not None:
        customer.company_name = clean_text(body.company_name)[:200] or None

    try:
        session.commit()
    except IntegrityError:  # The number was taken by someone else a moment ago.
        session.rollback()
        raise ApiError(
            409, "phone_in_use", "That phone number cannot be used."
        ) from None

    return ContactResponse(
        customer=ProfileCustomer(
            customer_id=customer.id,
            full_name=customer.full_name,
            phone=customer.phone if customer.phone_confirmed else None,
            phone_confirmed=customer.phone_confirmed,
            company_name=customer.company_name,
        )
    )
