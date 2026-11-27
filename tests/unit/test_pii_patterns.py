"""Shared PII patterns (REQ-AUD-05, REQ-SEC-04, SPEC §8, P1 groundwork).

Every case asserts the exact matched span, not just "something matched". There is no
redaction logic here: that lands in M3 and reuses these patterns.
"""

import re

import pytest

from src.utils.pii_patterns import PII_PATTERNS, placeholder

# (type, text, the exact PII substring the pattern must return)
FORMAT_CASES: list[tuple[str, str, str]] = [
    ("SSN", "123-45-6789", "123-45-6789"),
    ("SSN", "123 45 6789", "123 45 6789"),
    ("SSN", "SSN 123456789", "123456789"),
    ("SSN", "social security number 123456789", "123456789"),
    ("SSN", "123-45-6789.", "123-45-6789"),
    ("SSN", "my SSN is 123-45-6789 thanks", "123-45-6789"),
    ("CREDIT_CARD", "4111111111111111", "4111111111111111"),
    ("CREDIT_CARD", "4111-1111-1111-1111", "4111-1111-1111-1111"),
    ("CREDIT_CARD", "4111 1111 1111 1111", "4111 1111 1111 1111"),
    ("CREDIT_CARD", "3782 822463 10005", "3782 822463 10005"),
    ("CREDIT_CARD", "my card is 4111 1111 1111 1111, ok?", "4111 1111 1111 1111"),
    ("EMAIL", "jane@co.com", "jane@co.com"),
    ("EMAIL", "first.last+tag@sub.example.org", "first.last+tag@sub.example.org"),
    ("EMAIL", "JANE@CO.COM", "JANE@CO.COM"),
    ("EMAIL", "a_b@x.io", "a_b@x.io"),
    ("EMAIL", "user@mail.co.uk", "user@mail.co.uk"),
    ("PHONE", "555-123-4567", "555-123-4567"),
    ("PHONE", "(555) 123-4567", "(555) 123-4567"),
    ("PHONE", "555.123.4567", "555.123.4567"),
    ("PHONE", "+1 555 123 4567", "+1 555 123 4567"),
    ("PHONE", "5551234567", "5551234567"),
]


def _spans(key: str, text: str) -> list[str]:
    return [m.group() for m in PII_PATTERNS[key].finditer(text)]


def test_exact_keys_and_compiled() -> None:
    assert set(PII_PATTERNS) == {"SSN", "CREDIT_CARD", "EMAIL", "PHONE"}
    assert all(isinstance(p, re.Pattern) for p in PII_PATTERNS.values())


@pytest.mark.parametrize(("key", "text", "expected"), FORMAT_CASES)
def test_format_matches_exact_span(key: str, text: str, expected: str) -> None:
    assert _spans(key, text) == [expected]


@pytest.mark.parametrize(("key", "text", "expected"), FORMAT_CASES)
def test_other_types_do_not_claim_the_same_text(key: str, text: str, expected: str) -> None:
    for other in PII_PATTERNS:
        if other != key:
            assert _spans(other, text) == [], f"{other} matched a {key} sample"


@pytest.mark.parametrize("text", ["123456789", "order 123456789 shipped", "ref: 987654321"])
def test_bare_nine_digits_is_not_ssn(text: str) -> None:
    assert _spans("SSN", text) == []


def test_ssn_context_is_case_insensitive() -> None:
    assert _spans("SSN", "Social Security Number: 123456789") == ["123456789"]
    assert _spans("SSN", "ssn#123456789") == ["123456789"]


@pytest.mark.parametrize(
    "text",
    [
        "4111111111111111",
        "41111111111111111",
        "4111-1111-1111-1111",
        "1 4111111111111111",
        "5551234567890",
        "15551234567890",
    ],
)
def test_phone_does_not_match_inside_a_longer_digit_run(text: str) -> None:
    assert _spans("PHONE", text) == []


def test_card_and_phone_do_not_cross_match() -> None:
    assert _spans("CREDIT_CARD", "5551234567") == []
    assert _spans("CREDIT_CARD", "555-123-4567") == []
    assert _spans("PHONE", "123-45-6789") == []
    assert _spans("SSN", "4111111111111111") == []
    assert _spans("SSN", "4111-1111-1111-1111") == []


def test_card_separators_must_be_consistent() -> None:
    assert _spans("CREDIT_CARD", "4111-1111 1111-1111") == []


def test_clean_text_matches_nothing() -> None:
    text = "Hello, how can I help you today? Order 42 shipped on 2024-01-05 at 03:15."
    for key in PII_PATTERNS:
        assert _spans(key, text) == []


def test_filename_email_stops_before_the_audio_extension() -> None:
    assert _spans("EMAIL", "jane@co.com.wav") == ["jane@co.com"]
    assert _spans("EMAIL", "call_jane@co.com.mp3") == ["call_jane@co.com"]


def test_several_items_in_one_string() -> None:
    text = "SSN 123-45-6789, card 4111111111111111, jane@co.com, 555-123-4567"
    assert _spans("SSN", text) == ["123-45-6789"]
    assert _spans("CREDIT_CARD", text) == ["4111111111111111"]
    assert _spans("EMAIL", text) == ["jane@co.com"]
    assert _spans("PHONE", text) == ["555-123-4567"]


def test_placeholder_format() -> None:
    assert placeholder("SSN") == "[REDACTED_SSN]"
    assert placeholder("CREDIT_CARD") == "[REDACTED_CREDIT_CARD]"
    assert {placeholder(k) for k in PII_PATTERNS} == {
        "[REDACTED_SSN]",
        "[REDACTED_CREDIT_CARD]",
        "[REDACTED_EMAIL]",
        "[REDACTED_PHONE]",
    }
