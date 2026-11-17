"""Save a customer and one enquiry, safely.

Everything happens in ONE database transaction: either the customer (new or updated)
and the lead are both saved, or nothing is.

How customers are matched:
  * The email and the phone are looked up separately.
  * Same customer, or only one of them found: reuse that customer.
  * They belong to two DIFFERENT customers: stop with a 409. Nothing is merged or
    changed; the caller chooses which contact method to use and the request is repeated.
  * Not found: create a new customer.
  * Every request creates a NEW lead, even for a returning customer.

What a reused customer's profile may change:
  * company_name and preferred_language are filled only when empty. Existing values
    are never overwritten, and a missing value never erases an existing one.
  * email and phone are never changed or added. Unverified contact details must not
    replace, or be attached to, a profile that already exists. The response carries
    the notice "existing_contact_not_changed" when a supplied detail was not stored.
  * full_name is never changed.
  * contact_consent is set to true, because this request carries fresh consent.
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.db.models import Customer, Lead, utcnow
from app.errors import ApiError
from app.leads.schemas import LeadCaptureRequest

logger = logging.getLogger("taskforce-ai-backend")

# A second request that creates the same customer or lead at the same moment makes one
# insert fail on a unique constraint. Looking again then finds the winner's rows.
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class CaptureResult:
    customer_id: uuid.UUID
    lead_id: uuid.UUID
    lead_status: str
    replayed: bool = False
    customer_created: bool = False
    notices: list[str] = field(default_factory=list)


def initial_lead_status(demo_requested: bool, follow_up_requested: bool) -> str:
    """The approved rule: a demo request outranks a follow-up request."""

    if demo_requested:
        return "demo_requested"
    if follow_up_requested:
        return "follow_up_required"
    return "new"


def default_enquiry_type(demo_requested: bool, follow_up_requested: bool) -> str:
    if demo_requested:
        return "demo_request"
    if follow_up_requested:
        return "follow_up_request"
    return "general_enquiry"


def capture_lead(session: Session, data: LeadCaptureRequest) -> CaptureResult:
    """Save the enquiry. The session's transaction is committed or rolled back here."""

    for _attempt in range(MAX_ATTEMPTS):
        try:
            result = _capture_once(session, data)
            session.commit()
            return result
        except IntegrityError:
            session.rollback()
        except Exception:
            session.rollback()
            raise

    logger.error("Lead capture kept failing on a database constraint")
    raise ApiError(
        503, "busy", "The system is busy. Nothing was recorded; please try again."
    )


def _find_customer(
    session: Session, column: InstrumentedAttribute[str | None], value: str | None
) -> Customer | None:
    if value is None:
        return None

    # Locks the row on PostgreSQL, so two requests cannot update it at once.
    return session.scalar(select(Customer).where(column == value).with_for_update())


def _capture_once(session: Session, data: LeadCaptureRequest) -> CaptureResult:
    if data.idempotency_key is not None:
        earlier = session.scalar(
            select(Lead).where(Lead.idempotency_key == data.idempotency_key)
        )
        if earlier is not None:
            return CaptureResult(
                customer_id=earlier.customer_id,
                lead_id=earlier.id,
                lead_status=earlier.status,
                replayed=True,
            )

    # After a conflict the caller picks one contact method; the other is ignored.
    email = None if data.contact_choice == "phone" else data.email
    phone = None if data.contact_choice == "email" else data.phone

    by_email = _find_customer(session, Customer.email, email)
    by_phone = _find_customer(session, Customer.phone, phone)

    if by_email is not None and by_phone is not None and by_email.id != by_phone.id:
        logger.warning(
            "Identity conflict: email and phone belong to different customers"
        )
        raise ApiError(
            409,
            "identity_conflict",
            "The email and the phone number cannot be used together. Ask the customer "
            "which one to use, then send the request again with contact_choice.",
            choices=["email", "phone"],
        )

    customer = by_email or by_phone
    notices: list[str] = []
    created = customer is None

    if customer is None:
        customer = Customer(
            full_name=data.full_name,
            email=email,
            phone=phone,
            phone_confirmed=bool(phone and data.phone_confirmed),
            phone_confirmed_at=utcnow() if phone and data.phone_confirmed else None,
            company_name=data.company_name,
            preferred_language=data.preferred_language,
            contact_consent=True,
        )
        session.add(customer)
    else:
        if not customer.company_name and data.company_name:
            customer.company_name = data.company_name
        if not customer.preferred_language:
            customer.preferred_language = data.preferred_language
        customer.contact_consent = True

        # The same number, confirmed now, may be recorded as confirmed. A number on
        # file is never replaced, and a confirmation is never taken away.
        if (
            phone
            and data.phone_confirmed
            and customer.phone == phone
            and not customer.phone_confirmed
        ):
            customer.phone_confirmed = True
            customer.phone_confirmed_at = utcnow()

        if (email and customer.email != email) or (phone and customer.phone != phone):
            notices.append("existing_contact_not_changed")

    lead = Lead(
        customer=customer,
        enquiry_type=data.enquiry_type
        or default_enquiry_type(data.demo_requested, data.follow_up_requested),
        interested_service=data.interested_service,
        enquiry_notes=data.enquiry_notes,
        demo_requested=data.demo_requested,
        follow_up_requested=data.follow_up_requested,
        status=initial_lead_status(data.demo_requested, data.follow_up_requested),
        source=data.source,
        idempotency_key=data.idempotency_key or uuid.uuid4(),
    )
    # Explicit: SQLAlchemy 2.1 does not add a lead to the session just because it is
    # linked to a customer that is already in it.
    session.add(lead)
    session.flush()  # Surfaces constraint errors here, before the commit.

    return CaptureResult(
        customer_id=customer.id,
        lead_id=lead.id,
        lead_status=lead.status,
        customer_created=created,
        notices=notices,
    )
