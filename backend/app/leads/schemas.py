"""Request and response models for POST /api/leads/capture."""

import re
import uuid
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from app.config import settings
from app.db.models import ENQUIRY_TYPES, INTERESTED_SERVICES, LANGUAGES
from app.leads.normalize import (
    clean_text,
    normalize_email,
    normalize_name,
    normalize_phone,
)

SOURCE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,29}$")


def _one_of(label: str, values: tuple[str, ...]) -> str:
    return f"Unsupported {label}. Use one of: {', '.join(values)}."


class LeadCaptureRequest(BaseModel):
    """Customer details and one enquiry, sent by the voice agent in a single request."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [
                {
                    "full_name": "Nimal Perera",
                    "email": "nimal@example.com",
                    "phone": "077 123 4567",
                    "company_name": "Perera Hotels",
                    "preferred_language": "si",
                    "contact_consent": True,
                    "interested_service": "ai_voice_agents",
                    "enquiry_notes": "Wants a hotel reservation agent.",
                    "demo_requested": True,
                    "follow_up_requested": True,
                }
            ]
        },
    )

    # ---- the customer -------------------------------------------------------------
    full_name: str
    email: str | None = None
    phone: str | None = None
    # True only if the customer confirmed the phone number after it was read back to
    # them. Never an OTP or SMS check.
    phone_confirmed: StrictBool = False
    company_name: str | None = Field(default=None, max_length=200)
    preferred_language: str
    # The caller's explicit permission to store and share their contact details.
    contact_consent: StrictBool

    # ---- the enquiry --------------------------------------------------------------
    # If left out, it is chosen from the two flags below.
    enquiry_type: str | None = None
    interested_service: str | None = None
    enquiry_notes: str | None = Field(default=None, max_length=2000)
    demo_requested: StrictBool = False
    follow_up_requested: StrictBool = False
    source: str = "voice_agent"

    # ---- optional ---------------------------------------------------------------
    # A fresh UUID per enquiry. Resending the same one returns the first result
    # instead of creating a second lead.
    idempotency_key: uuid.UUID | None = None
    # Only used after a 409 identity_conflict: the contact method the caller chose.
    contact_choice: Literal["email", "phone"] | None = None

    @field_validator("email", "phone", "company_name", "enquiry_notes", mode="before")
    @classmethod
    def blank_means_not_given(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("full_name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return normalize_name(value)

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str | None) -> str | None:
        return None if value is None else normalize_email(value)

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str | None) -> str | None:
        return (
            None
            if value is None
            else normalize_phone(value, settings.default_phone_region)
        )

    @field_validator("company_name", "enquiry_notes")
    @classmethod
    def clean_free_text(cls, value: str | None) -> str | None:
        return None if value is None else clean_text(value) or None

    @field_validator("preferred_language", mode="before")
    @classmethod
    def check_language(cls, value: object) -> object:
        language = value.strip().lower() if isinstance(value, str) else value
        if language not in LANGUAGES:
            raise ValueError("Preferred language must be en, ta or si.")
        return language

    @field_validator("enquiry_type")
    @classmethod
    def check_enquiry_type(cls, value: str | None) -> str | None:
        if value is not None and value not in ENQUIRY_TYPES:
            raise ValueError(_one_of("enquiry type", ENQUIRY_TYPES))
        return value

    @field_validator("interested_service")
    @classmethod
    def check_service(cls, value: str | None) -> str | None:
        if value is not None and value not in INTERESTED_SERVICES:
            raise ValueError(_one_of("service", INTERESTED_SERVICES))
        return value

    @field_validator("source")
    @classmethod
    def check_source(cls, value: str) -> str:
        if not SOURCE_PATTERN.match(value):
            raise ValueError(
                "Source must be a short lowercase name such as voice_agent."
            )
        return value

    @field_validator("contact_consent")
    @classmethod
    def consent_must_be_given(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError(
                "Contact consent is required. Ask the customer for permission to "
                "store and share their contact details before submitting them."
            )
        return value

    @model_validator(mode="after")
    def need_a_contact_method(self) -> "LeadCaptureRequest":
        if self.email is None and self.phone is None:
            raise ValueError(
                "Provide at least one contact method: an email or a phone number."
            )

        if self.phone_confirmed and self.phone is None:
            raise ValueError("phone_confirmed is true, but no phone number was provided.")
        if self.contact_choice == "email" and self.email is None:
            raise ValueError("contact_choice is email, but no email was provided.")
        if self.contact_choice == "phone" and self.phone is None:
            raise ValueError(
                "contact_choice is phone, but no phone number was provided."
            )

        return self


class LeadCaptureResponse(BaseModel):
    success: bool = True
    customer_id: uuid.UUID
    lead_id: uuid.UUID
    lead_status: str
    message: str
    # Short codes the agent can turn into a spoken sentence. Never contain details.
    #   existing_contact_not_changed: contact details already on file were kept;
    #   changing them needs a separate verification process.
    notices: list[str] = Field(default_factory=list)
