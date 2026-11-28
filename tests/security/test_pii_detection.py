"""PII redactor (REQ-SEC-02, REQ-TST-03, P1, SPEC §8)."""

import logging

import pytest

from src.graph.state import TranscriptionResult, TranscriptionSegment
from src.security import pii_redactor
from src.security.pii_redactor import RedactionResult, redact_pii, redact_transcript

FORMATS = [
    ("SSN", "123-45-6789", "123-45-6789"),
    ("SSN", "123 45 6789", "123 45 6789"),
    ("SSN", "my SSN 123456789", "123456789"),
    ("SSN", "my social security number is 123456789", "123456789"),
    ("SSN", "it is 123-45-6789.", "123-45-6789"),
    ("SSN", "my SSN is 123-45-6789 thanks", "123-45-6789"),
    ("CREDIT_CARD", "4111111111111111", "4111111111111111"),
    ("CREDIT_CARD", "4111-1111-1111-1111", "4111-1111-1111-1111"),
    ("CREDIT_CARD", "4111 1111 1111 1111", "4111 1111 1111 1111"),
    ("CREDIT_CARD", "3782 822463 10005", "3782 822463 10005"),
    ("CREDIT_CARD", "the card number is 4111 1111 1111 1111 please", "4111 1111 1111 1111"),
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


@pytest.mark.parametrize(("key", "text", "raw"), FORMATS)
def test_format_variants(key: str, text: str, raw: str) -> None:
    result = redact_pii(text)
    assert f"[REDACTED_{key}]" in result.redacted_text
    assert raw not in result.redacted_text
    assert result.pii_found is True
    assert result.counts == {key: 1}


def test_mf_5_ssn_sentence() -> None:
    result = redact_pii("my SSN is 123-45-6789 thanks")
    assert result.redacted_text == "my SSN is [REDACTED_SSN] thanks"


def test_mf_6_phone_and_email_one_pass() -> None:
    result = redact_pii("call 555-123-4567 or mail jane@co.com today")
    assert result.redacted_text == "call [REDACTED_PHONE] or mail [REDACTED_EMAIL] today"
    assert result.counts == {"PHONE": 1, "EMAIL": 1}


def test_mf_7_clean_text_unchanged() -> None:
    text = "Thanks for calling, order 42 ships on May 5th."
    result = redact_pii(text)
    assert result == RedactionResult(redacted_text=text, pii_found=False, counts={})


def test_embedded_in_long_conversational_text() -> None:
    text = (
        "Hi there, thanks for holding. So the thing is, I moved last month and the bill "
        "still goes to the old place. My card ending is 4111 1111 1111 1111 and you can "
        "reach me afterwards, well, whenever, on 555-123-4567. Does that work for you?"
    )
    out = redact_pii(text).redacted_text
    assert "4111" not in out
    assert "555-123" not in out
    assert out.startswith("Hi there, thanks for holding.")
    assert out.endswith("Does that work for you?")


def test_several_items_multi_item_offsets() -> None:
    text = "a 123-45-6789 b jane@co.com c 4111-1111-1111-1111 d 555-123-4567 e"
    out = redact_pii(text).redacted_text
    assert (
        out == "a [REDACTED_SSN] b [REDACTED_EMAIL] c [REDACTED_CREDIT_CARD] d [REDACTED_PHONE] e"
    )


def test_overlapping_matches_earlier_wins() -> None:
    # A card whose tail is phone-shaped: the earlier (card) span wins; no phone survives.
    result = redact_pii("4111 1111 1111 1111")
    assert result.redacted_text == "[REDACTED_CREDIT_CARD]"
    assert result.counts == {"CREDIT_CARD": 1}


def test_counts_per_type() -> None:
    text = "a@co.com b@co.com 555-123-4567 123-45-6789"
    assert redact_pii(text).counts == {"EMAIL": 2, "PHONE": 1, "SSN": 1}


def test_spoken_digits_card() -> None:
    text = "four one one one one one one one one one one one one one one one"
    result = redact_pii(text)
    assert result.redacted_text == "[REDACTED_CREDIT_CARD]"
    assert result.counts == {"CREDIT_CARD": 1}


def test_spoken_digits_ssn() -> None:
    text = "my social is one two three four five six seven eight nine"
    result = redact_pii(text)
    assert result.redacted_text == "my social is [REDACTED_SSN]"


def test_spoken_digits_phone_with_hyphens_commas_and_oh() -> None:
    text = "call five-five-five, one two three, four five oh seven now"
    result = redact_pii(text)
    assert result.redacted_text == "call [REDACTED_PHONE] now"


def test_spoken_digits_only_the_words_are_replaced() -> None:
    text = "Sure. Card: four one one one one one one one one one one one one one one one, ok?"
    assert redact_pii(text).redacted_text == "Sure. Card: [REDACTED_CREDIT_CARD], ok?"


def test_spoken_digits_next_to_direct_pii() -> None:
    text = "jane@co.com and five five five one two three four five six seven"
    assert redact_pii(text).redacted_text == "[REDACTED_EMAIL] and [REDACTED_PHONE]"


@pytest.mark.parametrize(
    "text",
    [
        "I have two kids",
        "one or two",
        "call me at nine",
        "one two three four",
        "the seven one-on-one sessions",
        "no, one two three, then four",
    ],
)
def test_spoken_digit_false_positive_guard(text: str) -> None:
    assert redact_pii(text) == RedactionResult(redacted_text=text, pii_found=False, counts={})


def _transcript(texts: list[str], full_text: str | None = None) -> TranscriptionResult:
    segments = [
        TranscriptionSegment(
            start=float(i),
            end=float(i) + 1.0,
            speaker="Agent" if i % 2 == 0 else "Customer",
            text=t,
            confidence=0.9,
            low_confidence=False,
        )
        for i, t in enumerate(texts)
    ]
    return TranscriptionResult(
        call_id="call-1",
        audio_hash="h" * 64,
        segments=segments,
        full_text=full_text if full_text is not None else " ".join(texts),
        language="en",
        duration=10.0,
        avg_confidence=0.9,
        low_quality=False,
        cached=False,
    )


def test_redact_transcript_every_segment() -> None:
    tr = _transcript(["my SSN is 123-45-6789", "okay thanks", "mail me at jane@co.com"])
    out = redact_transcript(tr)
    assert out.segments[0].text == "my SSN is [REDACTED_SSN]"
    assert out.segments[1].text == "okay thanks"
    assert out.segments[2].text == "mail me at [REDACTED_EMAIL]"
    assert "123-45-6789" not in out.full_text
    assert "jane@co.com" not in out.full_text
    for seg in out.segments:
        assert "123-45-6789" not in seg.text
        assert "jane@co.com" not in seg.text


def test_redact_transcript_other_fields_unchanged_and_input_untouched() -> None:
    tr = _transcript(["my SSN is 123-45-6789", "fine"])
    out = redact_transcript(tr)
    assert out is not tr
    assert tr.segments[0].text == "my SSN is 123-45-6789"
    assert out.call_id == tr.call_id
    assert out.audio_hash == tr.audio_hash
    assert out.duration == tr.duration
    assert out.segments[0].start == tr.segments[0].start
    assert out.segments[0].speaker == tr.segments[0].speaker
    assert out.segments[0].confidence == tr.segments[0].confidence


def test_redact_transcript_segments_redacted_independently() -> None:
    # full_text differs from the joined segments; each is redacted on its own.
    tr = _transcript(["call 555-123-4567"], full_text="call 555-123-4567 and 123-45-6789")
    out = redact_transcript(tr)
    assert out.full_text == "call [REDACTED_PHONE] and [REDACTED_SSN]"
    assert out.segments[0].text == "call [REDACTED_PHONE]"


def test_redact_logs_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=pii_redactor.__name__):
        redact_pii("my SSN is 123-45-6789")
    assert "SSN" in caplog.text
    assert "123-45-6789" not in caplog.text
