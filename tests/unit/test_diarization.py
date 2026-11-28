"""Heuristic speaker labels (REQ-STT-05 diarization)."""

import pytest

from src.agents.transcription import GAP_SWITCH_SECONDS, SpeakerDiarizer
from src.graph.state import TranscriptionSegment


def seg(start: float, end: float, text: str) -> TranscriptionSegment:
    return TranscriptionSegment(
        start=start, end=end, speaker="Agent", text=text, confidence=0.9, low_confidence=False
    )


def labels(segments: list[TranscriptionSegment], **kw: float) -> list[str]:
    return [s.speaker for s in SpeakerDiarizer(**kw).assign(segments)]


def test_empty() -> None:
    assert SpeakerDiarizer().assign([]) == []


def test_first_segment_is_agent() -> None:
    assert labels([seg(0, 1, "Hello there")]) == ["Agent"]


def test_first_segment_customer_pattern() -> None:
    assert labels([seg(0, 2, "Hi, I'm calling about my bill")]) == ["Customer"]


def test_content_agent_pattern_beats_gap() -> None:
    segs = [seg(0, 1, "Hello"), seg(1.1, 2, "ok"), seg(5, 6, "Thank you for calling")]
    assert labels(segs)[2] == "Agent"


def test_content_customer_pattern_beats_gap() -> None:
    segs = [seg(0, 1, "Hello"), seg(1.1, 2, "my account is locked")]
    assert labels(segs) == ["Agent", "Customer"]


def test_content_pattern_keeps_speaker_when_same() -> None:
    segs = [seg(0, 1, "I'm calling about X"), seg(1.0, 2, "my account number")]
    assert labels(segs) == ["Customer", "Customer"]


def test_gap_threshold_constant() -> None:
    assert GAP_SWITCH_SECONDS == 1.2


def test_gap_1_3_switches() -> None:
    assert labels([seg(0, 1, "One thing"), seg(2.3, 3, "another thing")]) == ["Agent", "Customer"]


def test_gap_1_1_does_not_switch() -> None:
    assert labels([seg(0, 1, "One thing"), seg(2.1, 3, "another thing")]) == ["Agent", "Agent"]


def test_gap_exactly_1_2_does_not_switch() -> None:
    assert labels([seg(1.0, 1.1, "One thing"), seg(2.3, 3, "another thing")]) == ["Agent", "Agent"]
    assert labels([seg(0, 1.0, "One thing"), seg(2.2, 3, "another thing")]) == ["Agent", "Agent"]


def test_question_mark_switches() -> None:
    assert labels([seg(0, 1, "Is that right?"), seg(1.0, 2, "it is fine")]) == ["Agent", "Customer"]


def test_short_affirmation_after_long_segment_switches() -> None:
    segs = [seg(0, 4.0, "Let me explain how it works"), seg(4.0, 5, "Yes, that's right")]
    assert labels(segs) == ["Agent", "Customer"]


def test_short_affirmation_after_shorter_segment_does_not() -> None:
    segs = [seg(0, 3.9, "Let me explain how it works"), seg(3.9, 5, "Yes, that's right")]
    assert labels(segs) == ["Agent", "Agent"]


def test_four_word_reply_does_not_switch() -> None:
    segs = [seg(0, 6, "Let me explain how it works"), seg(6, 7, "Yes that is right")]
    assert labels(segs) == ["Agent", "Agent"]


def test_long_segment_seconds_configurable() -> None:
    segs = [seg(0, 2, "Let me explain"), seg(2, 3, "Yes, right")]
    assert labels(segs, long_segment_seconds=2.0) == ["Agent", "Customer"]


@pytest.mark.parametrize("text", ["Thank you for calling", "How can I help you today"])
def test_agent_patterns(text: str) -> None:
    segs = [seg(0, 1, "I'm calling about it"), seg(1.0, 2, text)]
    assert labels(segs)[1] == "Agent"


def test_input_not_mutated() -> None:
    segs = [seg(0, 1, "I'm calling about it")]
    SpeakerDiarizer().assign(segs)
    assert segs[0].speaker == "Agent"
