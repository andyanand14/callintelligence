"""PII redactor (REQ-SEC-02, REQ-TST-03, P1, SPEC §8)."""

import logging
import random
import re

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


def test_embedded_mid_sentence_with_trailing_punctuation() -> None:
    text = "Sure, it's (123-45-6789), right? And mail me at jane.doe@co.com; thanks!"
    result = redact_pii(text)
    assert result.redacted_text == (
        "Sure, it's ([REDACTED_SSN]), right? And mail me at [REDACTED_EMAIL]; thanks!"
    )


def test_embedded_several_types_in_one_segment() -> None:
    text = "Card 4111-1111-1111-1111, SSN 123-45-6789, phone 555-123-4567, jane@co.com."
    result = redact_pii(text)
    assert result.counts == {"CREDIT_CARD": 1, "SSN": 1, "PHONE": 1, "EMAIL": 1}
    for raw in ("4111", "123-45-6789", "555-123-4567", "jane@co.com"):
        assert raw not in result.redacted_text
    assert result.redacted_text.endswith("[REDACTED_EMAIL].")


def test_embedded_adjacent_to_quotes_and_dashes() -> None:
    text = 'He said "123-45-6789" -- or maybe "555-123-4567"-- not sure.'
    out = redact_pii(text).redacted_text
    assert out == 'He said "[REDACTED_SSN]" -- or maybe "[REDACTED_PHONE]"-- not sure.'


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


# --- S5b: real Whisper tiny output on data/samples/02_pii_card.mp3 (ADR-014 addendum) ---
REAL_CARD = "give me the new card number. It is 411111111111111111111 and it expires"
REAL_SSN = "can you also give me your social security number? It is 1 2 3 4 5 6 7 8 9. Thank you"
REAL_EMAIL = "Sure, it is Jane.do.at.example.com"
REAL_PARAGRAPH = f"Okay, {REAL_CARD} next month. And {REAL_SSN}. {REAL_EMAIL}. Goodbye."


def test_real_tiny_long_card_run() -> None:
    result = redact_pii(REAL_CARD)
    assert result.redacted_text == (
        "give me the new card number. It is [REDACTED_CREDIT_CARD] and it expires"
    )
    assert result.counts == {"CREDIT_CARD": 1}


def test_real_tiny_spaced_digit_ssn() -> None:
    result = redact_pii(REAL_SSN)
    assert result.redacted_text == (
        "can you also give me your social security number? It is [REDACTED_SSN]. Thank you"
    )
    assert result.counts == {"SSN": 1}


def test_real_tiny_dotted_email() -> None:
    result = redact_pii(REAL_EMAIL)
    assert result.redacted_text == "Sure, it is [REDACTED_EMAIL]"
    assert result.counts == {"EMAIL": 1}


def test_real_tiny_full_paragraph() -> None:
    out = redact_pii(REAL_PARAGRAPH).redacted_text
    assert out == (
        "Okay, give me the new card number. It is [REDACTED_CREDIT_CARD] and it expires next"
        " month. And can you also give me your social security number? It is [REDACTED_SSN]."
        " Thank you. Sure, it is [REDACTED_EMAIL]. Goodbye."
    )
    assert re.search(r"\d{13,}", out) is None


@pytest.mark.parametrize(
    "text",
    [
        "my ssn is 1 2 3 4 5 6 7 8 9",
        "my social: 1-2-3-4-5-6-7-8-9",
        "social security number is one 2 3 4 5 6 7 8 9",
        "my social security no. 123456789",
    ],
)
def test_ssn_context_window_and_spaced_digits(text: str) -> None:
    result = redact_pii(text)
    assert result.counts == {"SSN": 1}
    assert not re.search(r"\d", result.redacted_text)


@pytest.mark.parametrize(
    "text",
    [
        "I have 2 kids and 3 dogs",
        "order 1 2 3 shipped",
        "my social is fine. The order is 123456789",
        "order 123456789 shipped",
        "my order number is 12345",
        "social media team, reference this very long filler text here 123456789",
    ],
)
def test_spaced_digits_and_context_false_positives(text: str) -> None:
    assert redact_pii(text) == RedactionResult(text, False, {})


@pytest.mark.parametrize(
    "text",
    [
        "it is jane dot doe at example dot com please",
        "write to JANE AT EXAMPLE DOT COM",
        "it is jane.doe.at.example.org",
        "mail bob at mail dot example dot co dot uk",
    ],
)
def test_spoken_email(text: str) -> None:
    result = redact_pii(text)
    assert result.counts == {"EMAIL": 1}
    assert "[REDACTED_EMAIL]" in result.redacted_text
    assert not re.search(r"example|jane|bob", result.redacted_text, re.IGNORECASE)


def test_spoken_email_replaces_whole_span_only() -> None:
    result = redact_pii("it is jane dot doe at example dot com please")
    assert result.redacted_text == "it is [REDACTED_EMAIL] please"


@pytest.mark.parametrize(
    "text",
    ["I'll be at home", "look at that dot", "we met at noon", "meet at the station dot"],
)
def test_spoken_email_false_positive_guard(text: str) -> None:
    assert redact_pii(text).pii_found is False


def test_phone_still_phone_not_card() -> None:
    result = redact_pii("555-123-4567")
    assert result.counts == {"PHONE": 1}
    assert result.redacted_text == "[REDACTED_PHONE]"


# --- S8a: PII split across segments by a Whisper pause (P1, P11, ADR-014 addendum 2) ---
CROSS_SEGMENT = [
    (
        ["my card is 4111 1111", "1111 1111 thanks"],
        "my card is [REDACTED_CREDIT_CARD] thanks",
        ["my card is [REDACTED_CREDIT_CARD]", "[REDACTED_CREDIT_CARD] thanks"],
    ),
    (
        ["my SSN is 123-45", "-6789"],
        "my SSN is [REDACTED_SSN]",
        ["my SSN is [REDACTED_SSN]", "[REDACTED_SSN]"],
    ),
    (
        ["email jane dot doe at", "example dot com"],
        "email [REDACTED_EMAIL]",
        ["email [REDACTED_EMAIL]", "[REDACTED_EMAIL]"],
    ),
    (
        ["phone five five five one two", "three four five six seven"],
        "phone [REDACTED_PHONE]",
        ["phone [REDACTED_PHONE]", "[REDACTED_PHONE]"],
    ),
    (
        ["my social is", "123456789"],
        "my social is [REDACTED_SSN]",
        ["my social is", "[REDACTED_SSN]"],
    ),
]
_RAW_PII = re.compile(r"\d|@|\bdot\b|\b(?:one|two|three|four|five|six|seven|eight|nine)\b")


@pytest.mark.parametrize(("parts", "full", "segs"), CROSS_SEGMENT)
def test_cross_segment_pii_redacted_in_every_segment(
    parts: list[str], full: str, segs: list[str]
) -> None:
    out = redact_transcript(_transcript(parts))
    assert out.full_text == full
    assert [s.text for s in out.segments] == segs
    for seg in out.segments:
        assert _RAW_PII.search(seg.text) is None, seg.text
        assert "example" not in seg.text and "jane" not in seg.text


def test_cross_segment_span_over_three_segments() -> None:
    out = redact_transcript(_transcript(["card 4111", "1111 1111", "1111 ok"]))
    assert [s.text for s in out.segments] == [
        "card [REDACTED_CREDIT_CARD]",
        "[REDACTED_CREDIT_CARD]",
        "[REDACTED_CREDIT_CARD] ok",
    ]


def test_cross_segment_merges_with_segment_own_spans() -> None:
    # Segment 1 has its own email and the tail of a split card: both go, in one pass.
    out = redact_transcript(_transcript(["card 4111 1111", "1111 1111 mail a@x.io"]))
    assert [s.text for s in out.segments] == [
        "card [REDACTED_CREDIT_CARD]",
        "[REDACTED_CREDIT_CARD] mail [REDACTED_EMAIL]",
    ]


def test_segment_own_span_kept_when_join_hides_it() -> None:
    # Joined, the spoken run is 12 digits long (no PII shape); alone, segment 1 is a phone.
    out = redact_transcript(
        _transcript(["one two", "five five five one two three four five six seven"])
    )
    assert out.segments[1].text == "[REDACTED_PHONE]"


def test_segment_span_union_leaves_no_raw_piece() -> None:
    # Own span starts first, joined span runs further: the union is redacted, never a gap.
    assert pii_redactor._union_spans(
        [(5, 12, "CREDIT_CARD"), (0, 8, "PHONE"), (20, 22, "SSN")]
    ) == [
        (0, 12, "PHONE"),
        (20, 22, "SSN"),
    ]


@pytest.mark.parametrize(
    "text", ["my SSN is 123-45 -6789", "ssn 123 - 45 - 6789", "ssn 123- 45 -6789"]
)
def test_ssn_with_spaced_hyphens(text: str) -> None:
    assert redact_pii(text).redacted_text.endswith("[REDACTED_SSN]")


def test_cross_segment_empty_segment_stays_empty() -> None:
    out = redact_transcript(_transcript(["card 4111 1111", "", "1111 1111"]))
    assert [s.text for s in out.segments] == [
        "card [REDACTED_CREDIT_CARD]",
        "",
        "[REDACTED_CREDIT_CARD]",
    ]


# --- Gate round 2: mutation-killing tests for the cross-segment span code (P1) ---
def test_union_spans_same_start_longer_span_and_its_label_win() -> None:
    assert pii_redactor._union_spans([(0, 8, "PHONE"), (0, 12, "CREDIT_CARD")]) == [
        (0, 12, "CREDIT_CARD")
    ]


def test_union_spans_sorts_by_start_not_by_end() -> None:
    # A wide span that starts first must absorb the narrow one inside it, keeping its label.
    assert pii_redactor._union_spans([(5, 8, "SSN"), (0, 20, "CREDIT_CARD")]) == [
        (0, 20, "CREDIT_CARD")
    ]


def test_union_spans_adjacent_spans_stay_separate() -> None:
    assert pii_redactor._union_spans([(5, 9, "SSN"), (0, 5, "PHONE")]) == [
        (0, 5, "PHONE"),
        (5, 9, "SSN"),
    ]


def test_cross_segment_adjacent_spans_keep_both_labels() -> None:
    # Segment 1 is a phone ending at its edge; segment 2 starts with an email straight after.
    out = redact_transcript(_transcript(["call 555-123-4567", "a@x.io bye"]))
    assert [s.text for s in out.segments] == ["call [REDACTED_PHONE]", "[REDACTED_EMAIL] bye"]
    assert out.full_text == "call [REDACTED_PHONE] [REDACTED_EMAIL] bye"


def test_redact_transcript_segment_count_mismatch_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The zip over segments and redacted texts is strict: a dropped segment must never go silent.
    monkeypatch.setattr(pii_redactor, "_segment_texts_redacted", lambda texts: texts[:-1])
    with pytest.raises(ValueError, match="zip"):
        redact_transcript(_transcript(["one", "two"]))


def test_count_placeholders_counts_by_type() -> None:
    from src.security.pii_redactor import count_placeholders

    text = "a [REDACTED_SSN] b [REDACTED_CREDIT_CARD] c [REDACTED_SSN] [REDACTED] [redacted_x]"
    assert count_placeholders(text) == {"SSN": 2, "CREDIT_CARD": 1}
    # a label the redactor never writes (the real one is CREDIT_CARD) is not a redaction
    assert count_placeholders("[REDACTED_CARD] [REDACTED_PASSPORT]") == {}
    assert count_placeholders("nothing here") == {}


# --- M7 final review CQ1: full_text and segments fuse overlapping spans the same way (P1) -------
CQ1_FUZZ = "4 two 4 nine 1234 6789 1234 1234"


def test_cq1_overlapping_spoken_and_view_spans_leave_no_raw_tail() -> None:
    # The spoken-digit card and the view card overlap without one containing the other.
    result = redact_pii(CQ1_FUZZ)
    assert result.redacted_text == "[REDACTED_CREDIT_CARD]"
    assert result.counts == {"CREDIT_CARD": 1}


def test_cq1_full_text_matches_single_segment() -> None:
    out = redact_transcript(_transcript([CQ1_FUZZ]))
    assert out.full_text == out.segments[0].text == "[REDACTED_CREDIT_CARD]"


_FUZZ_TOKENS = [
    *"zero one two three four five six seven eight nine".split(),
    *(str(d) for d in range(10)),
    "and", "ok", "card",
]  # fmt: skip
_GROUP = re.compile(r"(?<!\d)\d{4}(?!\d)")


def _raw_spans(text: str) -> list[tuple[int, int, str]]:
    return (
        pii_redactor._view_spans(text)
        + pii_redactor._spoken_spans(text)
        + pii_redactor._spoken_email_spans(text)
    )


@pytest.mark.parametrize("seed", range(40))
def test_cq1_property_no_digit_group_inside_any_finder_span_survives(seed: int) -> None:
    """Random digit-word / digit-group strings: every 4-digit group that any finder span touches
    is gone from the output (no raw tail beside a card placeholder), and every other group stays."""
    rng = random.Random(seed)
    for _ in range(25):
        tokens = [
            f"{rng.randrange(10000):04d}" if rng.random() < 0.35 else rng.choice(_FUZZ_TOKENS)
            for _ in range(rng.randint(4, 16))
        ]
        text = " ".join(tokens)
        spans = _raw_spans(text)
        uncovered = [
            m.group()
            for m in _GROUP.finditer(text)
            if not any(s < m.end() and m.start() < e for s, e, _ in spans)
        ]
        out = redact_pii(text).redacted_text
        assert sorted(_GROUP.findall(out)) == sorted(uncovered), text


# --- M7 final review F2 / F3: card and SSN separator and length variants ------------------------
CARD_VARIANTS = [
    "4111.1111.1111.1111",
    "4111-1111 1111-1111",
    "4111 11111111 1111",
    "4111–1111–1111–1111",  # en dash
    "4111—1111—1111—1111",  # em dash
    "4111‑1111‑1111‑1111",  # non-breaking hyphen
    "3056 930902 5904",  # Diners 4-6-4 (14 digits)
    "3056.930902.5904",
    "3782.822463.10005",  # Amex 4-6-5 (15 digits)
    "3782–822463–10005",
    "4111 1111 1111 1111 111",  # 19 digits
    # Whisper writes a long spoken number with thousands commas (real Kokoro-sample output).
    "4,111,111,111,111,111",
    "4,111,111,111,111",  # 13 digits: a digit group dropped in transcription
    "4,111,111,111,111,111,111",  # 19 digits
]


@pytest.mark.parametrize("card", CARD_VARIANTS)
def test_card_variants_fully_redacted(card: str) -> None:
    result = redact_pii(f"the card is {card} thanks")
    assert result.redacted_text == "the card is [REDACTED_CREDIT_CARD] thanks"
    assert result.counts == {"CREDIT_CARD": 1}


SSN_VARIANTS = [
    "123.45.6789",
    "my ssn is 123.45.6789.",
    "123–45–6789",
    "123—45—6789",
    "123.45-6789",
    "ssn 123 – 45 – 6789",
    "It is 123-45-67789.",  # Whisper repeated a digit in the last group (real sample output)
]


@pytest.mark.parametrize("text", SSN_VARIANTS)
def test_ssn_variants_fully_redacted(text: str) -> None:
    result = redact_pii(text)
    assert not re.search(r"\d", result.redacted_text), result.redacted_text
    assert result.counts == {"SSN": 1}


@pytest.mark.parametrize(
    "text",
    [
        "the date is 2024.01.15 and the time 10.30.45",
        "version 1.2.3 shipped",
        "order 1234-5678-9012 is on its way",
        "it weighs 1.5 kg and costs $1,234.56",
        "the router is at 192.168.1.100",
        "call at 10:30 on 2024-01-15",
        "ticket 2024-0115-0930 opened",
        "the zip code is 90,210 and the balance $1,234,567",
        "a population of 1,000,000,000",
    ],
)
def test_widened_separators_false_positives(text: str) -> None:
    assert redact_pii(text) == RedactionResult(text, False, {})


def test_card_then_a_separate_year_keeps_the_year() -> None:
    assert redact_pii("card 4111 1111 1111 1111 2024").redacted_text == (
        "card [REDACTED_CREDIT_CARD] 2024"
    )


def test_redactor_version_bumped_for_union_and_new_patterns() -> None:
    # 6: comma-lead card layouts; cached rows redacted by version 5 may hold a card digit.
    assert pii_redactor.REDACTOR_VERSION == "7"


@pytest.mark.parametrize(
    "text",
    [
        "card 4,111,111,111,111,111,111,111 and the code",  # 22 digits: card read out with its CVV
        "SSN is 123,456,789",  # Whisper's comma format for a 9-digit SSN
        "my social is 123 456 789",
        "ssn 123-456-789",
        "the ssn is 123 - 45 - 67789",  # pause around the dashes and a repeated digit
    ],
)
def test_whisper_number_formats_leave_no_digits(text: str) -> None:
    redacted = redact_pii(text).redacted_text
    assert not re.search(r"\d{3}", redacted), redacted


def test_nine_grouped_digits_without_ssn_context_are_kept() -> None:
    assert redact_pii("order 123 456 789 shipped").redacted_text == "order 123 456 789 shipped"


def test_long_unbroken_run_is_redacted_in_linear_time() -> None:
    """A 50k-character run with no spaces used to take ~18 s (EMAIL scanned it per start)."""
    import time  # noqa: PLC0415 - local to this timing test

    started = time.perf_counter()
    redact_pii("9" * 50_000 + " a" + "b" * 30_000)
    assert time.perf_counter() - started < 2.0


# Live v1.0.1 finding: Whisper wrote a card with a thousands comma in its first group and the
# first digit survived ("4,[REDACTED_CREDIT_CARD]"); the comma-first layout was not caught at all.
@pytest.mark.parametrize(
    "text",
    [
        "the card is 4,111 1111 1111 1111.",
        "the card is 4,4111 1111 1111 1111.",
        "the card is 4, 4111 1111 1111 1111 thanks",
        "the card is 4,111-1111-1111-1111",
    ],
)
def test_card_with_a_comma_in_the_first_group_leaves_no_digit(text: str) -> None:
    result = redact_pii(text)
    assert result.counts == {"CREDIT_CARD": 1}
    assert not re.search(r"\d", result.redacted_text), result.redacted_text


@pytest.mark.parametrize(
    "text",
    ["I paid 4, then 1111 more", "rooms 4,111 and 1111 are free", "it costs $4,111 today"],
)
def test_comma_number_near_digits_is_not_a_card(text: str) -> None:
    assert redact_pii(text) == RedactionResult(text, False, {})


@pytest.mark.parametrize(
    "text", ["card 4111 1111 1111 111 ok", "card 3782-8224-6310-005.", "card 3782.8224.6310.005"]
)
def test_fifteen_digit_card_in_4_4_4_3_groups_is_redacted(text: str) -> None:
    """Whisper can split a spoken 15-digit number into fours (v1.0.3 review)."""
    out = redact_pii(text).redacted_text
    assert "[REDACTED_CREDIT_CARD]" in out
    assert not re.search(r"\d{3}", out)
