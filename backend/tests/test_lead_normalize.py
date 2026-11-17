"""Cleaning and checking names, emails and phone numbers."""

import pytest
from app.leads.normalize import (
    clean_text,
    normalize_email,
    normalize_name,
    normalize_phone,
)


@pytest.mark.parametrize(
    "given",
    [
        "0771234567",
        "077 123 4567",
        "077-123-4567",
        "(077) 123 4567",
        "+94771234567",
        "+94 77 123 4567",
        "0094771234567",
        "94771234567",
    ],
)
def test_sri_lankan_numbers_become_one_international_form(given):
    assert normalize_phone(given, "LK") == "+94771234567"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("+44 20 7946 0958", "+442079460958"),
        ("+1 650 253 0000", "+16502530000"),
        ("+971 50 123 4567", "+971501234567"),
        ("+968 9123 4567", "+96891234567"),
        ("0112 345 678", "+94112345678"),
    ],
)
def test_international_and_landline_numbers_are_accepted(given, expected):
    assert normalize_phone(given, "LK") == expected


def test_the_default_region_only_applies_without_a_country_code():
    assert normalize_phone("020 7946 0958", "GB") == "+442079460958"
    assert normalize_phone("+94771234567", "GB") == "+94771234567"


@pytest.mark.parametrize("given", ["abc", "call me", "123", "0", "++", "+94", "07712"])
def test_impossible_numbers_are_rejected_with_a_helpful_message(given):
    with pytest.raises(ValueError, match="valid phone number"):
        normalize_phone(given, "LK")


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("nimal@example.com", "nimal@example.com"),
        ("  Nimal.Perera@Example.COM ", "nimal.perera@example.com"),
        ("nimal+leads@example.com", "nimal+leads@example.com"),
    ],
)
def test_emails_are_trimmed_and_lowercased(given, expected):
    assert normalize_email(given) == expected


@pytest.mark.parametrize(
    "given",
    [
        "nimal",
        "nimal@",
        "@example.com",
        "nimal@@example.com",
        "nimal example@x.com",
        "a@b",
    ],
)
def test_invalid_emails_are_rejected(given):
    with pytest.raises(ValueError, match="valid email"):
        normalize_email(given)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("  Nimal   Perera ", "Nimal Perera"),
        ("நிமல் பெரேரா", "நிமல் பெரேரா"),
        ("නිමල් පෙරේරා", "නිමල් පෙරේරා"),
        ("Nimal\x00 Perera\x07", "Nimal Perera"),
    ],
)
def test_names_are_tidied_and_any_script_is_kept(given, expected):
    assert normalize_name(given) == expected


@pytest.mark.parametrize("given", ["", "   ", "A", "x" * 201])
def test_bad_names_are_rejected(given):
    with pytest.raises(ValueError):
        normalize_name(given)


def test_sinhala_joiner_characters_survive_cleaning():
    word = "ශ්‍රී"  # contains a zero-width joiner

    assert clean_text(word) == word
