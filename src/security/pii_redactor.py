"""PII redactor (REQ-SEC-02, P1, P11, ADR-014).

`redact_pii` collects every match first, then replaces right to left once, reusing the shared
helpers in `src.utils.pii_patterns`. Spoken digits ("four one one one ...", "1 2 3 4 ...") are
detected on a normalised view and projected back onto the original words; no other text is
rewritten. Two redactor-only finders sit beside the shared table: an SSN context window (a
9-digit run shortly after "ssn"/"social") and spoken emails ("jane dot doe at example dot com"),
so the shared table stays strict for the intake metadata scan (ADR-014 addendum). A third
redactor-only finder accepts spaces around SSN hyphens ("123-45 -6789"), which is how a
Whisper pause looks once segments are joined.
`redact_transcript` redacts `full_text` on its own. Each segment gets its own spans plus every
span found on the joined segment view that overlaps it (a card or SSN split by a pause), mapped
back onto that segment's piece; the union is replaced right to left once per segment (P1).
Logs carry counts per type only, never matched text.
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass, field

from src.graph.state import TranscriptionResult
from src.utils.pii_patterns import DASHES, PII_PATTERNS, find_pii_spans, replace_pii_spans

__all__ = ["REDACTOR_VERSION", "RedactionResult", "redact_pii", "redact_transcript"]

logger = logging.getLogger(__name__)

# Part of the transcription cache version (ADR-017). Bump it whenever the patterns or the
# redaction logic change, so cached results made by the old redactor are re-made.
# 7: 15-digit cards in 4-4-4-3 groups; 6: comma-lead card layouts ("4,111 1111 1111 1111").
REDACTOR_VERSION = "7"

Span = tuple[int, int, str]

_DIGIT_WORDS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}  # fmt: skip
_TOKEN = "|".join([*_DIGIT_WORDS, r"\d"])  # digit words or a single digit
_MIN_RUN_WORDS = 4
# A run of digit words / single digits separated by spaces, hyphens or commas.
_SPOKEN_RUN = re.compile(rf"\b(?:{_TOKEN})\b(?:[\s,-]+\b(?:{_TOKEN})\b)*", re.IGNORECASE)
_WORD_RE = re.compile(rf"\b(?:{_TOKEN})\b", re.IGNORECASE)

# SSN context: "ssn" / "social [security] [number|no.]", then at most 40 chars with no digit
# and no sentence end before the number. One "?", "." or ":" straight after the keyword phrase
# is allowed ("social security number? It is 1 2 3 ...").
_SSN_CONTEXT = re.compile(
    r"\b(?:ssn|social(?:\s+security)?)\b(?:\s+(?:number|no\b\.?))?[?.!:,]?[^.!?\d]{0,40}$",
    re.IGNORECASE,
)
# SSN with optional spaces around its dashes: "123-45 -6789" (a pause between segments).
_DASH = f"[{DASHES}]"
_LOOSE_SSN = re.compile(rf"(?<!\d)\d{{3}}\s*{_DASH}\s*\d{{2}}\s*{_DASH}\s*\d{{4,5}}(?!\d)")
# Nine digits after an SSN keyword, unbroken or in 3-2-4 / 3-3-3 groups with one space, comma,
# dot or dash between groups (Whisper writes a spoken SSN as "123,456,789" or "123 456 789").
_GAP = f"[ ,.\u00a0{DASHES}]?"
_NINE_DIGITS = re.compile(
    rf"(?<!\d)\d{{3}}{_GAP}(?:\d{{2}}{_GAP}\d{{4}}|\d{{3}}{_GAP}\d{{3}})(?!\d)"
)
_SSN_LOOKBACK = 100

# Spoken email: name(.at.| at )domain(.| dot )tld, dots written "." or " dot ".
_DOT = r"(?:\.|\s+dot\s+)"
_SPOKEN_EMAIL = re.compile(
    rf"(?<![\w.])[a-z0-9][a-z0-9_%+-]*(?:{_DOT}[a-z0-9_%+-]+)*"
    rf"(?:\.at\.|\s+at\s+)"
    rf"[a-z0-9-]+(?:{_DOT}[a-z0-9-]+)*{_DOT}(?:com|org|net|edu|io|co|us|uk)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RedactionResult:
    """Redacted text, whether anything was found, and the match count per PII type."""

    redacted_text: str
    pii_found: bool
    counts: dict[str, int] = field(default_factory=dict)


def _normalise_spoken(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Return text with long digit-word runs turned into digits, plus an offset map.

    `offsets[i]` is the `(start, end)` original range of normalised character `i`. Characters
    outside a run map to themselves; each digit maps to the word it came from.
    """
    out: list[str] = []
    offsets: list[tuple[int, int]] = []
    pos = 0
    for run in _SPOKEN_RUN.finditer(text):
        words = list(_WORD_RE.finditer(run.group()))
        if len(words) < _MIN_RUN_WORDS:
            continue
        for i in range(pos, run.start()):
            out.append(text[i])
            offsets.append((i, i + 1))
        for word in words:
            out.append(_DIGIT_WORDS.get(word.group().lower(), word.group()))
            offsets.append((run.start() + word.start(), run.start() + word.end()))
        pos = run.end()
    for i in range(pos, len(text)):
        out.append(text[i])
        offsets.append((i, i + 1))
    return "".join(out), offsets


def _ssn_context_spans(text: str) -> list[Span]:
    """9-digit runs that follow an SSN keyword within a short, same-sentence window."""
    return [
        (m.start(), m.end(), "SSN")
        for m in _NINE_DIGITS.finditer(text)
        if _SSN_CONTEXT.search(text[max(0, m.start() - _SSN_LOOKBACK) : m.start()])
    ]


def _view_spans(view: str) -> list[Span]:
    """Shared-table matches, the SSN context window and loose-hyphen SSNs, on one view."""
    loose = [(m.start(), m.end(), "SSN") for m in _LOOSE_SSN.finditer(view)]
    return find_pii_spans(view) + _ssn_context_spans(view) + loose


def _spoken_email_spans(text: str) -> list[Span]:
    return [(m.start(), m.end(), "EMAIL") for m in _SPOKEN_EMAIL.finditer(text)]


def _spoken_spans(text: str) -> list[Span]:
    """PII spans found in spoken digits, mapped back to original character ranges."""
    normalised, offsets = _normalise_spoken(text)
    if normalised == text:
        return []
    return [
        (offsets[start][0], offsets[end - 1][1], key) for start, end, key in _view_spans(normalised)
    ]


def _union_spans(spans: list[Span]) -> list[Span]:
    """Fuse overlapping spans into one, keeping the first span's label, so no raw piece is left."""
    out: list[Span] = []
    for start, end, key in sorted(spans, key=lambda s: (s[0], -s[1])):
        if out and start < out[-1][1]:
            out[-1] = (out[-1][0], max(end, out[-1][1]), out[-1][2])
        else:
            out.append((start, end, key))
    return out


def _all_spans(text: str) -> list[Span]:
    """Every PII span in `text` from all finders; overlapping spans are fused, never dropped.

    Fusing (not "earlier start wins") means a later span that runs past an earlier one cannot
    leave its raw tail behind (M7 CQ1). Full text and segments both go through here (P1).
    """
    return _union_spans(_view_spans(text) + _spoken_spans(text) + _spoken_email_spans(text))


def redact_pii(text: str) -> RedactionResult:
    """Replace every PII match in `text` with `[REDACTED_<TYPE>]` in one right-to-left pass."""
    spans = _all_spans(text)
    counts = dict(Counter(key for _, _, key in spans))
    if spans:
        logger.debug("pii redacted: counts=%s", counts)
    return RedactionResult(replace_pii_spans(text, spans), bool(spans), counts)


# Built from the redactor's own type names, so a label it never writes is not counted.
_PLACEHOLDER_RE = re.compile(
    r"\[REDACTED_(" + "|".join(re.escape(key) for key in PII_PATTERNS) + r")\]"
)


def count_placeholders(redacted_text: str) -> dict[str, int]:
    """Redactions per type, counted from the `[REDACTED_<TYPE>]` placeholders of redacted text.

    Needs no raw text (P1/P11), so a cache hit can report the same counts as the first run.
    """
    return dict(Counter(_PLACEHOLDER_RE.findall(redacted_text)))


def _segment_texts_redacted(texts: list[str]) -> list[str]:
    """Redact each text with its own spans plus the joined-view spans that overlap it.

    Non-empty texts are joined with one space; a span found on the joined view is cut at each
    segment boundary and every piece gets the span's label. Spans are collected first and
    replaced once per segment, right to left (P1).
    """
    starts: list[int] = []
    pos = 0
    for text in texts:
        starts.append(pos)
        pos += len(text) + 1 if text else 0  # empty segments add no joining space
    joined_spans = _all_spans(" ".join(text for text in texts if text))
    out: list[str] = []
    for text, offset in zip(texts, starts, strict=True):
        clipped = [
            (max(start, offset) - offset, min(end, offset + len(text)) - offset, key)
            for start, end, key in joined_spans
        ]
        local = [(start, end, key) for start, end, key in clipped if start < end]
        out.append(replace_pii_spans(text, _union_spans(_all_spans(text) + local)))
    return out


def redact_transcript(transcript: TranscriptionResult) -> TranscriptionResult:
    """New transcript with `full_text` and every segment redacted, cross-segment PII included."""
    texts = _segment_texts_redacted([seg.text for seg in transcript.segments])
    segments = [
        seg.model_copy(update={"text": text})
        for seg, text in zip(transcript.segments, texts, strict=True)
    ]
    full = redact_pii(transcript.full_text)
    logger.info("transcript redacted: segments=%d counts=%s", len(segments), full.counts)
    return transcript.model_copy(update={"full_text": full.redacted_text, "segments": segments})
