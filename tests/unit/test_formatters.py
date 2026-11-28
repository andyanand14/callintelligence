"""Transcript formatter (REQ-STT-06)."""

import pytest

from src.graph.state import TranscriptionSegment
from src.utils.formatters import format_transcript, secs_to_mmss


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "00:00"), (59.9, "00:59"), (61, "01:01"), (3600, "60:00")],
)
def test_secs_to_mmss(seconds: float, expected: str) -> None:
    assert secs_to_mmss(seconds) == expected


def test_secs_to_mmss_negative_clamps_to_zero() -> None:
    assert secs_to_mmss(-3.0) == "00:00"


def _seg(start: float, speaker: str, text: str, low: bool = False) -> TranscriptionSegment:
    return TranscriptionSegment.model_validate(
        {
            "start": start,
            "end": start + 1,
            "speaker": speaker,
            "text": text,
            "confidence": 0.2 if low else 0.9,
            "low_confidence": low,
        }
    )


def test_format_transcript_lines() -> None:
    out = format_transcript([_seg(0, "Agent", "Hello."), _seg(65, "Customer", "Hi there.")])
    assert out == "[00:00] Agent: Hello.\n[01:05] Customer: Hi there."


def test_format_transcript_low_conf_marker() -> None:
    out = format_transcript([_seg(2, "Agent", "mumble", low=True)])
    assert out == "[00:02] Agent: mumble [LOW CONF]"


def test_format_transcript_empty() -> None:
    assert format_transcript([]) == ""
