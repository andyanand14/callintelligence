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


# ---- voice pitch signal -------------------------------------------------------------------


def pitched(pitches: list[float | None], texts: list[str] | None = None) -> list[str]:
    texts = texts or ["Okay"] * len(pitches)
    segs = [seg(i, i + 0.9, t) for i, t in enumerate(texts)]
    return [s.speaker for s in SpeakerDiarizer().assign(segs, pitches)]


def test_pitch_groups_label_alternating_voices() -> None:
    # Gaps and text alone would keep one speaker; the two voices split them.
    assert pitched([210, 120, 205, 118, 200]) == [
        "Agent",
        "Customer",
        "Agent",
        "Customer",
        "Agent",
    ]


def test_first_pitched_voice_is_agent_on_a_tie() -> None:
    assert pitched([120, 210, 118, 205])[:2] == ["Agent", "Customer"]


def test_content_patterns_name_the_agent_voice() -> None:
    texts = ["Okay", "Thank you for calling", "Sure", "How can I help you today"]
    # The low voice says the agent phrases, so it is the Agent even though it speaks second.
    assert pitched([210, 120, 205, 118], texts) == ["Customer", "Agent", "Customer", "Agent"]


def test_customer_pattern_on_first_voice_makes_it_the_customer() -> None:
    texts = ["I'm calling about my bill", "Okay", "Sure", "Right"]
    assert pitched([210, 120, 205, 118], texts)[0] == "Customer"


def test_segments_without_pitch_use_the_text_rules() -> None:
    texts = ["Okay", "Sure", "Hello", "my account is locked", "Right"]
    out = pitched([210, None, 205, None, 120], texts)
    assert out[1] == "Agent"  # same speaker as before, no switch signal
    assert out[3] == "Customer"  # content pattern


@pytest.mark.parametrize(
    "pitches",
    [
        [210, 205, 200, 195],  # one voice: closer than PITCH_RATIO_MIN
        [210, 120, None, None],  # too few pitched segments
        [210, 205, 200, 120],  # the second voice has a single segment
    ],
)
def test_unclear_voices_fall_back_to_text_rules(pitches: list[float | None]) -> None:
    assert pitched(pitches) == ["Agent"] * 4


def test_pitch_list_of_wrong_length_is_ignored() -> None:
    assert pitched_mismatch() == ["Agent", "Agent"]


def pitched_mismatch() -> list[str]:
    segs = [seg(0, 1, "Okay"), seg(1, 2, "Sure")]
    return [s.speaker for s in SpeakerDiarizer().assign(segs, [210, 120, 205])]


def test_threshold_lies_between_the_voices() -> None:
    from src.agents.transcription import _pitch_threshold  # noqa: PLC0415

    threshold = _pitch_threshold([210, 120, 205, 118])
    assert threshold is not None and 120 < threshold < 205
    assert _pitch_threshold([]) is None
