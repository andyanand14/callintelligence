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
- CREDIT_CARD covers 16-digit cards (4x4) and 15-digit Amex (4-6-5), with one consistent
  separator (none, "-" or space). It also matches any unbroken run of 13 or more digits:
  real Whisper tiny merged a spoken card into one 21-digit run (ADR-014 addendum). The digit
  lookarounds keep 10-digit phones and 9-digit SSNs out of it.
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

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "SSN": re.compile(
        rf"(?<!\d)(?:\d{{3}}[- ]\d{{2}}[- ]\d{{4}}|(?:{_SSN_CONTEXT})\d{{9}})(?!\d)",
        re.IGNORECASE,
    ),
    "CREDIT_CARD": re.compile(
        r"(?<!\d)(?:\d{4}([- ]?)\d{4}\1\d{4}\1\d{4}|3[47]\d{2}([- ]?)\d{6}\2\d{5}|\d{13,})(?!\d)"
    ),
    "EMAIL": re.compile(
        rf"[A-Z0-9._%+-]+@(?:[A-Z0-9-]+\.)+(?!(?:{_AUDIO_EXTENSIONS})\b)[A-Z]{{2,}}",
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
