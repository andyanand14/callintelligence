"""PII redactor (REQ-SEC-02, P1, P11, ADR-014).

`redact_pii` collects every match first, then replaces right to left once, reusing the shared
helpers in `src.utils.pii_patterns`. Spoken digits ("four one one one ...") are detected on a
normalised view and projected back onto the original words; no other text is rewritten.
`redact_transcript` redacts `full_text` and every segment independently. Logs carry counts
per type only, never matched text.
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass, field

from src.graph.state import TranscriptionResult
from src.utils.pii_patterns import find_pii_spans, replace_pii_spans

__all__ = ["RedactionResult", "redact_pii", "redact_transcript"]

logger = logging.getLogger(__name__)

Span = tuple[int, int, str]

_DIGIT_WORDS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}  # fmt: skip
_WORD = "|".join(_DIGIT_WORDS)
_MIN_RUN_WORDS = 4
# A run of digit words separated by spaces, hyphens or commas.
_SPOKEN_RUN = re.compile(rf"\b(?:{_WORD})\b(?:[\s,-]+\b(?:{_WORD})\b)*", re.IGNORECASE)
_WORD_RE = re.compile(rf"\b(?:{_WORD})\b", re.IGNORECASE)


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
            out.append(_DIGIT_WORDS[word.group().lower()])
            offsets.append((run.start() + word.start(), run.start() + word.end()))
        pos = run.end()
    for i in range(pos, len(text)):
        out.append(text[i])
        offsets.append((i, i + 1))
    return "".join(out), offsets


def _spoken_spans(text: str) -> list[Span]:
    """PII spans found in spoken digits, mapped back to original character ranges."""
    normalised, offsets = _normalise_spoken(text)
    if normalised == text:
        return []
    return [
        (offsets[start][0], offsets[end - 1][1], key)
        for start, end, key in find_pii_spans(normalised)
    ]


def _merge_spans(spans: list[Span]) -> list[Span]:
    """Earlier start wins an overlap; on a tie the longer span wins (same rule as P1 helper)."""
    kept: list[Span] = []
    for span in sorted(spans, key=lambda s: (s[0], -s[1])):
        if not kept or span[0] >= kept[-1][1]:
            kept.append(span)
    return kept


def redact_pii(text: str) -> RedactionResult:
    """Replace every PII match in `text` with `[REDACTED_<TYPE>]` in one right-to-left pass."""
    spans = _merge_spans(find_pii_spans(text) + _spoken_spans(text))
    counts = dict(Counter(key for _, _, key in spans))
    if spans:
        logger.debug("pii redacted: counts=%s", counts)
    return RedactionResult(replace_pii_spans(text, spans), bool(spans), counts)


def redact_transcript(transcript: TranscriptionResult) -> TranscriptionResult:
    """New transcript with `full_text` and each segment's text redacted independently."""
    segments = [
        seg.model_copy(update={"text": redact_pii(seg.text).redacted_text})
        for seg in transcript.segments
    ]
    full = redact_pii(transcript.full_text)
    logger.info("transcript redacted: segments=%d counts=%s", len(segments), full.counts)
    return transcript.model_copy(update={"full_text": full.redacted_text, "segments": segments})
