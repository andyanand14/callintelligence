"""Shared PII patterns (REQ-AUD-05, REQ-SEC-04, SPEC §8, P1 groundwork).

Every case asserts the exact matched span, not just "something matched". There is no
redaction logic here: that lands in M3 and reuses these patterns.
"""

import re

import pytest

from src.utils import pii_patterns
from src.utils.pii_patterns import (
    PII_PATTERNS,
    find_pii_spans,
    mask_pii,
    placeholder,
    replace_pii_spans,
)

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


@pytest.mark.parametrize(
    "card",
    [
        "4111-1111 1111-1111",  # mixed separators (M7 F2)
        "4111.1111.1111.1111",
        "4111–1111–1111–1111",
        "3056 930902 5904",  # Diners 4-6-4
        "3782.822463.10005",
        "4111 1111 1111 1111 111",
    ],
)
def test_card_separator_and_layout_variants_match_whole(card: str) -> None:
    assert _spans("CREDIT_CARD", card) == [card]
    assert find_pii_spans(card) == [(0, len(card), "CREDIT_CARD")]


def test_card_gap_holds_at_most_one_separator() -> None:
    assert _spans("CREDIT_CARD", "4111 - 1111 - 1111 - 1111") == []


@pytest.mark.parametrize("ssn", ["123.45.6789", "123–45–6789", "123.45-6789"])
def test_ssn_dot_and_dash_variants(ssn: str) -> None:
    assert _spans("SSN", ssn) == [ssn]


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


# ---- P1 collect-then-replace helpers (shared with the M3 redactor) ----


def test_replace_masks_all_types_in_one_pass_and_keeps_surroundings() -> None:
    text = "Hi, SSN 123-45-6789; card 4111 1111 1111 1111; mail jane@co.com; call (555) 123-4567 ok"
    out = replace_pii_spans(text, find_pii_spans(text))
    assert out == (
        "Hi, SSN [REDACTED_SSN]; card [REDACTED_CREDIT_CARD]; "
        "mail [REDACTED_EMAIL]; call [REDACTED_PHONE] ok"
    )


def test_clean_string_is_returned_unchanged() -> None:
    text = "Hello, order 42 shipped on 2024-01-05."
    assert find_pii_spans(text) == []
    assert replace_pii_spans(text, []) == text


def test_find_spans_are_sorted_with_exact_offsets() -> None:
    text = "jane@co.com then 123-45-6789"
    assert find_pii_spans(text) == [(0, 11, "EMAIL"), (17, 28, "SSN")]


def test_replace_goes_right_to_left_so_offsets_stay_valid() -> None:
    # Placeholders are longer than the matches, so left-to-right with original offsets corrupts.
    text = "x jane@co.com y joe@co.com z"
    spans = find_pii_spans(text)
    assert replace_pii_spans(text, spans) == "x [REDACTED_EMAIL] y [REDACTED_EMAIL] z"


def test_replace_does_not_depend_on_input_order_of_spans_being_sorted() -> None:
    text = "x jane@co.com y joe@co.com z"
    spans = list(reversed(find_pii_spans(text)))
    assert replace_pii_spans(text, spans) == "x [REDACTED_EMAIL] y [REDACTED_EMAIL] z"


def test_overlapping_candidates_keep_the_earlier_start(monkeypatch: pytest.MonkeyPatch) -> None:
    patterns = {
        "LATE": re.compile(r"cd-ef"),
        "EARLY": re.compile(r"ab-cd"),
    }
    monkeypatch.setattr(pii_patterns, "PII_PATTERNS", patterns)
    text = "ab-cd-ef"
    assert find_pii_spans(text) == [(0, 5, "EARLY")]
    assert replace_pii_spans(text, find_pii_spans(text)) == "[REDACTED_EARLY]-ef"


def test_overlapping_candidates_with_same_start_keep_the_longer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patterns = {"SHORT": re.compile(r"ab"), "LONG": re.compile(r"ab-cd")}
    monkeypatch.setattr(pii_patterns, "PII_PATTERNS", patterns)
    assert find_pii_spans("ab-cd") == [(0, 5, "LONG")]


def test_adjacent_spans_are_both_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    patterns = {"A": re.compile(r"ab"), "B": re.compile(r"cd")}
    monkeypatch.setattr(pii_patterns, "PII_PATTERNS", patterns)
    assert find_pii_spans("abcd") == [(0, 2, "A"), (2, 4, "B")]


# S5b: real Whisper tiny merged spoken digits into one 21-digit run.
@pytest.mark.parametrize(
    "text",
    ["4111111111111", "41111111111111111111", "411111111111111111111"],
)
def test_long_digit_run_is_a_card(text: str) -> None:
    assert _spans("CREDIT_CARD", text) == [text]
    assert _spans("PHONE", text) == []
    assert _spans("SSN", text) == []


def test_long_run_inside_a_sentence_keeps_surroundings() -> None:
    text = "give me the new card number. It is 411111111111111111111 and it expires"
    assert _spans("CREDIT_CARD", text) == ["411111111111111111111"]


@pytest.mark.parametrize("text", ["12345", "123456789", "5551234567", "123456789012"])
def test_short_runs_are_not_a_card(text: str) -> None:
    assert _spans("CREDIT_CARD", text) == []


def test_mask_pii_is_find_then_replace() -> None:
    """The one shared on-the-way-out re-redaction used by History and Observability (P1, P11)."""
    text = "call 555-123-4567 or mail jane.doe@example.com, ssn 123-45-6789"
    assert mask_pii(text) == replace_pii_spans(text, find_pii_spans(text))
    assert "123-45-6789" not in mask_pii(text) and "[REDACTED_SSN]" in mask_pii(text)
    assert mask_pii("nothing here") == "nothing here"
