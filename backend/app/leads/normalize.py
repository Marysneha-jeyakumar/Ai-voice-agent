"""Clean up and check what the customer said, before anything is saved.

Every function raises ValueError with a plain message the voice agent can pass on.
"""

import re
import unicodedata

import phonenumbers
from email_validator import EmailNotValidError, validate_email

# Control characters other than tab and newline.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

PHONE_MESSAGE = (
    "Enter a valid phone number, for example 077 123 4567 or +44 20 7946 0958."
)


def clean_text(value: str) -> str:
    """Unicode-normalise (Tamil and Sinhala stay intact) and drop control characters."""

    return CONTROL_CHARACTERS.sub("", unicodedata.normalize("NFC", value)).strip()


def normalize_name(value: str) -> str:
    name = " ".join(clean_text(value).split())

    if len(name) < 2:
        raise ValueError("Enter the customer's full name (at least 2 characters).")
    if len(name) > 200:
        raise ValueError("The name is too long (200 characters at most).")

    return name


def normalize_email(value: str) -> str:
    try:
        result = validate_email(value.strip(), check_deliverability=False)
    except EmailNotValidError:
        raise ValueError("Enter a valid email address.") from None

    email = result.normalized.lower()

    if len(email) > 254:
        raise ValueError("The email address is too long.")

    return email


def normalize_phone(value: str, default_region: str) -> str:
    """Return the number in international (E.164) form, for example +94771234567.

    Numbers without a country code are read as belonging to default_region. The check
    is "could this be a real number?", not "is it assigned?", so uncommon but
    plausible numbers are not turned away.
    """

    try:
        number = phonenumbers.parse(value.strip(), default_region)
    except phonenumbers.NumberParseException:
        raise ValueError(PHONE_MESSAGE) from None

    if not phonenumbers.is_possible_number(number):
        raise ValueError(PHONE_MESSAGE)

    formatted = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)

    # Matches the database rule: a "+" and at least 8 characters.
    if len(formatted) < 8:
        raise ValueError(PHONE_MESSAGE)

    return formatted
