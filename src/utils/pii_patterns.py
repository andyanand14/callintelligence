"""Shared PII regexes: one source of truth (REQ-AUD-05, REQ-SEC-04, SPEC §8, P1).

The M2 intake agent scans filenames and metadata with these patterns, and the M3 redactor
replaces matches in transcripts with them. Keeping a single table means the two can never
drift apart. This module holds the patterns plus the two collect-then-replace helpers
(`find_pii_spans`, `replace_pii_spans`) that implement P1; the M3 redactor reuses them.

Design notes:
- Every pattern is bounded by digit lookarounds (`(?<!\\d)`, `(?!\\d)`), so a phone can never
  match inside a longer digit run (a 16-digit card) and an SSN can never match inside a phone.
- SSN without separators (9 digits) matches only right after "SSN", "social" or
  "social security" (optionally followed by "number", "no.", "is", ":" or "#"), so order
  numbers and other bare 9-digit values are left alone. The match is the digits only.
- SSN with separators accepts a space, a dot or any dash in each gap ("123.45.6789",
  "123–45–6789").
- CREDIT_CARD covers the grouped layouts 4-4-4-4-3 (19), 4-4-4-4 (16), 4-6-5 (15, Amex) and
  4-6-4 (14, Diners). Each gap may be empty or hold one separator (space, no-break space, dot or
  any dash), and separators may differ between gaps. It also matches any unbroken run of 13+ digits:
  real Whisper tiny merged a spoken card into one 21-digit run (ADR-014 addendum). The digit
  lookarounds keep 10-digit phones and 9-digit SSNs out of it.
- CREDIT_CARD also matches a number written with thousands commas when it holds 13 or more
  digits ("4,111,111,111,111,111"): Whisper formats a long spoken digit string that way.
- The separated SSN accepts 4 or 5 digits in the last group: Whisper sometimes repeats a digit
  ("123-45-67789"), and redacting the longer run is the safe side of P1.
- PHONE returns the whole number, including "(" ")" and a leading "+1".
- EMAIL stops before a trailing audio extension, so `jane@co.com.wav` yields `jane@co.com`.
"""

import re
from itertools import product

_SSN_CONTEXT_WORDS = ("ssn", "social", "social security")
_SSN_CONTEXT_JOINERS = (
    " ",
    ": ",
    ":",
    " is ",
    " #",
    "# ",
    "#",
    " number ",
    " number is ",
    " number: ",
    " no. ",
)
# `re` lookbehinds must be fixed width, so each context phrase gets its own lookbehind.
_SSN_CONTEXT = "|".join(
    f"(?<={re.escape(word + joiner)})"
    for word, joiner in product(_SSN_CONTEXT_WORDS, _SSN_CONTEXT_JOINERS)
)

_AUDIO_EXTENSIONS = "wav|mp3|flac|m4a"

# Hyphen-like characters a transcript or a paste can hold: "-", the Unicode hyphens and dashes
# U+2010..U+2015 (non-breaking hyphen, en and em dash, ...), the minus sign and the fullwidth
# hyphen-minus. Exported so the redactor's loose-SSN finder uses the same set.
DASHES = "\\-\u2010-\u2015\u2212\uff0d"
# One separator between digit groups of a card or an SSN: a space, a no-break space, a dot or a
# dash. Each gap is checked on its own, so mixed separators ("4111-1111 1111.1111") still match.
_SEP = f"[ .\u00a0{DASHES}]"
_CARD_LAYOUTS = (
    (4, 4, 4, 4, 3),  # 19 digits
    (4, 4, 4, 4),  # 16 digits; "4111 11111111 1111" is this layout with one gap left empty
    (4, 4, 4, 3),  # 15 digits split into fours, as Whisper can write a spoken Amex number
    (4, 6, 5),  # 15 digits (Amex)
    (4, 6, 4),  # 14 digits (Diners)
)
_CARD_GROUPED = "|".join(
    f"{_SEP}?".join(f"\\d{{{size}}}" for size in layout) for layout in _CARD_LAYOUTS
)

# Whisper sometimes writes the first digits of a spoken card with a thousands comma:
# "4,111 1111 1111 1111" (1-3 + 3 + 4 + 4 + 4) or a repeated lead "4,4111 1111 1111 1111".
# The comma lead is taken into the match so no card digit survives redaction.
_CARD_COMMA_LEAD = rf"\d{{1,3}}, ?(?:\d{{3}}(?:{_SEP}\d{{4}}){{3}}|(?:{_CARD_GROUPED}))"

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "SSN": re.compile(
        rf"(?<!\d)(?:\d{{3}}{_SEP}\d{{2}}{_SEP}\d{{4,5}}|(?:{_SSN_CONTEXT})\d{{9}})(?!\d)",
        re.IGNORECASE,
    ),
    "CREDIT_CARD": re.compile(
        rf"(?<!\d)(?:{_CARD_COMMA_LEAD}|{_CARD_GROUPED}|\d{{13,}}"
        rf"|(?<!\d,)\d{{1,3}}(?:,\d{{3}}){{4,}}(?!,\d))(?!\d)"
    ),
    "EMAIL": re.compile(
        # The lookbehind starts a match only at the start of a run of address characters, so a
        # long run with no "@" is scanned once, not once per start position (linear time).
        rf"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@(?:[A-Z0-9-]+\.)+(?!(?:{_AUDIO_EXTENSIONS})\b)[A-Z]{{2,}}",
        re.IGNORECASE,
    ),
    "PHONE": re.compile(
        r"(?<!\d)(?:\+?1[-. ]?)?(?:\(\d{3}\)[-. ]?|\d{3}[-. ]?)\d{3}[-. ]?\d{4}(?!\d)"
    ),
}


def placeholder(key: str) -> str:
    """The replacement token for a PII type, e.g. `[REDACTED_SSN]`."""
    return f"[REDACTED_{key}]"


def find_pii_spans(text: str) -> list[tuple[int, int, str]]:
    """Collect every PII match from the ORIGINAL `text` as `(start, end, key)` (P1).

    All patterns scan the untouched text, so an earlier replacement can never change what a
    later pattern sees. Results are sorted by start; of two overlapping matches the one that
    starts earlier wins, and on a tie the longer one. The M3 redactor reuses this helper.
    """
    found = [
        (m.start(), m.end(), key)
        for key, pattern in PII_PATTERNS.items()
        for m in pattern.finditer(text)
    ]
    found.sort(key=lambda span: (span[0], -span[1]))
    kept: list[tuple[int, int, str]] = []
    for span in found:
        if not kept or span[0] >= kept[-1][1]:
            kept.append(span)
    return kept


def replace_pii_spans(text: str, spans: list[tuple[int, int, str]]) -> str:
    """Replace each span with `[REDACTED_<KEY>]`, right to left so earlier offsets stay valid.

    `spans` must not overlap (as returned by `find_pii_spans`). The M3 redactor reuses this.
    """
    for start, end, key in sorted(spans, reverse=True):
        text = text[:start] + placeholder(key) + text[end:]
    return text


def mask_pii(text: str) -> str:
    """Redact PII patterns again on the way out (History, Observability; P1, P11)."""
    return replace_pii_spans(text, find_pii_spans(text))
