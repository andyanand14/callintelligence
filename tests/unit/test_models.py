"""M1 data contracts (SPEC §5)."""

from datetime import datetime

import pytest
from pydantic import ValidationError

from src.graph.state import AudioInput, AudioProperties


def test_valid_properties() -> None:
    p = AudioProperties(duration_seconds=0, sample_rate=16000, channels=1, format="wav")
    assert p.format == "wav"


def test_properties_reject_bad_values() -> None:
    ok = {"duration_seconds": 1.0, "sample_rate": 16000, "channels": 1, "format": "wav"}
    for bad in (
        {"duration_seconds": -0.1},
        {"sample_rate": 0},
        {"channels": 0},
        {"format": "ogg"},
    ):
        with pytest.raises(ValidationError):
            AudioProperties(**{**ok, **bad})


def test_properties_frozen() -> None:
    p = AudioProperties(duration_seconds=1.0, sample_rate=8000, channels=2, format="mp3")
    with pytest.raises(ValidationError):
        p.channels = 1


def test_audio_input_defaults_and_fields() -> None:
    a = AudioInput(audio_data=b"x", filename="a.wav")
    assert a.caller_id is None
    assert a.department is None
    assert a.timestamp is None
    when = datetime(2026, 1, 1)
    b = AudioInput(
        audio_data=b"x", filename="a.wav", caller_id="c1", department="d", timestamp=when
    )
    assert b.timestamp == when


def test_audio_input_requires_bytes_and_name() -> None:
    with pytest.raises(ValidationError):
        AudioInput(filename="a.wav")  # type: ignore[call-arg]
