"""Whisper core: singleton, device, graded kwargs, cleaning, confidence (REQ-STT-01…05, P5)."""

import logging
import sys
import types
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from faster_whisper import WhisperModel
from faster_whisper.transcribe import Segment

import src.agents.transcription as tr
from src.graph.state import IntakeResult, PIIScanResult, TranscriptionResult
from src.utils.config import Config, load_config

CALL_ID = "3f2b8c1e-6a4d-4e0b-9c7a-1d2e3f4a5b6c"
SECRET = "planted-secret-words"


def cfg(**env: str) -> Config:
    return load_config(env, dotenv=False)


def seg(text: str, start: float = 0.0, end: float = 1.0, lp: float = -0.1, nsp: float = 0.0):
    return Segment(
        id=0,
        seek=0,
        start=start,
        end=end,
        text=text,
        tokens=[],
        avg_logprob=lp,
        compression_ratio=1.0,
        no_speech_prob=nsp,
        words=None,
        temperature=0.0,
    )


def intake(path: str | None = "/tmp/x.wav") -> IntakeResult:
    from src.graph.state import AudioProperties

    return IntakeResult(
        call_id=CALL_ID,
        validation_passed=True,
        audio_path=path,
        audio_hash="ab" * 32,
        properties=AudioProperties(
            duration_seconds=3.0, sample_rate=16000, channels=1, format="wav"
        ),
        pii_scan=PIIScanResult(pii_detected=False, fields=[]),
    )


@pytest.fixture(autouse=True)
def reset_singleton(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(tr, "_model", None)
    monkeypatch.setattr(tr, "_model_size", None)
    yield


@pytest.fixture
def model_cls(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    cls = create_autospec(WhisperModel)
    monkeypatch.setattr(tr, "WhisperModel", cls)
    monkeypatch.setattr(tr, "_detect_device", lambda config: ("cpu", "int8"))
    return cls


def fake_model(segments: list[Segment], duration: float = 3.0, language: str = "en") -> MagicMock:
    model = create_autospec(WhisperModel, instance=True)
    model.transcribe.return_value = (
        iter(segments),
        SimpleNamespace(language=language, duration=duration),
    )
    return model


# --- singleton (STT-01) ---


def test_model_loaded_once(model_cls: MagicMock) -> None:
    config = cfg()
    first = tr._get_whisper_model(config)
    assert tr._get_whisper_model(config) is first
    assert tr._get_whisper_model(config) is first
    model_cls.assert_called_once_with("tiny", device="cpu", compute_type="int8")


def test_model_reloaded_on_size_change(model_cls: MagicMock) -> None:
    tr._get_whisper_model(cfg())
    tr._get_whisper_model(cfg(WHISPER_MODEL_SIZE="base"))
    assert [c.args[0] for c in model_cls.call_args_list] == ["tiny", "base"]
    tr._get_whisper_model(cfg(WHISPER_MODEL_SIZE="base"))
    assert model_cls.call_count == 2


def test_get_model_without_config_loads_config(
    model_cls: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tr, "load_config", lambda: cfg(WHISPER_MODEL_SIZE="small"))
    tr._get_whisper_model()
    assert model_cls.call_args.args[0] == "small"


def test_load_logged(model_cls: MagicMock, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        tr._get_whisper_model(cfg())
    text = caplog.text
    assert "tiny" in text and "cpu" in text and "int8" in text


# --- device (STT-02) ---


def fake_torch(monkeypatch: pytest.MonkeyPatch, *, cuda: bool, mps: bool) -> None:
    torch = types.SimpleNamespace(
        cuda=types.SimpleNamespace(is_available=lambda: cuda),
        backends=types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: mps)),
    )
    monkeypatch.setitem(sys.modules, "torch", torch)


def test_detect_device_cuda(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_torch(monkeypatch, cuda=True, mps=False)
    assert tr._detect_device(cfg()) == ("cuda", "float16")


def test_detect_device_mps(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_torch(monkeypatch, cuda=False, mps=True)
    assert tr._detect_device(cfg()) == ("cpu", "int8")


def test_detect_device_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_torch(monkeypatch, cuda=False, mps=False)
    assert tr._detect_device(cfg()) == ("cpu", "int8")


@pytest.mark.parametrize(("count", "expected"), [(1, ("cuda", "float16")), (0, ("cpu", "int8"))])
def test_detect_device_no_torch_uses_ctranslate2(
    monkeypatch: pytest.MonkeyPatch, count: int, expected: tuple[str, str]
) -> None:
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch -> ImportError
    ct2 = types.SimpleNamespace(get_cuda_device_count=lambda: count)
    monkeypatch.setitem(sys.modules, "ctranslate2", ct2)
    assert tr._detect_device(cfg()) == expected


def test_detect_device_ctranslate2_missing_is_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setitem(sys.modules, "ctranslate2", None)
    assert tr._detect_device(cfg()) == ("cpu", "int8")


@pytest.mark.parametrize(
    ("value", "expected"), [("cpu", ("cpu", "int8")), ("cuda", ("cuda", "float16"))]
)
def test_detect_device_env_override(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: tuple[str, str]
) -> None:
    fake_torch(monkeypatch, cuda=value != "cuda", mps=False)  # detection would disagree
    assert tr._detect_device(cfg(WHISPER_DEVICE=value)) == expected


# --- graded kwargs (STT-03, P5) ---


def test_transcribe_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([seg("hello there")])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    tr.run_transcription(intake(), None, config=cfg())
    model.transcribe.assert_called_once_with(
        "/tmp/x.wav",
        beam_size=1,
        language=tr.LANGUAGE,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        condition_on_previous_text=False,
        word_timestamps=True,
    )
    # the graded constant itself carries the same defaults (beam_size is only overridden by env)
    assert dict(tr.TRANSCRIBE_KWARGS) == model.transcribe.call_args.kwargs


def test_beam_size_comes_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([seg("hello there")])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    tr.run_transcription(intake(), None, config=cfg(WHISPER_BEAM_SIZE="3"))
    assert model.transcribe.call_args.kwargs["beam_size"] == 3


def test_graded_defaults_constant_is_immutable() -> None:
    assert tr.TRANSCRIBE_KWARGS["beam_size"] == 1
    with pytest.raises(TypeError):
        tr.TRANSCRIBE_KWARGS["beam_size"] = 5  # type: ignore[index]


# --- cleaning (STT-04) ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[BLANK_AUDIO] hello there", "hello there"),
        ("hello [blank_audio]", "hello"),
        ("wait...... what", "wait what"),
        ("I think so. Thanks for watching!", "I think so."),
        ("Okay. Thank you for watching.", "Okay."),
        ("fine. Please subscribe to the channel", "fine."),
        ("(music) hello (Applause)", "hello"),
        ("[laughter] that is funny [inaudible]", "that is funny"),
        ("♪ la la ♪ hello", "la la hello"),
        ("yes yes yes yes I do", "yes I do"),
        ("thank you thank you thank you", "thank you"),
        ("I am   fine\n today", "I am fine today"),
        ("very very good", "very very good"),
        ("Hello, I need help with my bill.", "Hello, I need help with my bill."),
        ("....", ""),
        ("wait... what", "wait... what"),
        ("[BLANK_AUDIO]", ""),
    ],
)
def test_clean_text(raw: str, expected: str) -> None:
    assert tr._clean_transcript_text(raw) == expected


# --- confidence (STT-05) ---


@pytest.mark.parametrize(
    ("lp", "nsp", "expected"),
    [
        (-2.0, 0.0, 0.3),  # logprob clamps to 0 -> 0.7*0 + 0.3*1
        (-1.0, 0.0, 0.3),
        (0.0, 0.0, 1.0),
        (0.5, 0.0, 1.0),  # logprob above 0 clamps to 1
        (0.0, 1.0, 0.7),
        (-2.0, 1.0, 0.0),
        (-0.25, 0.1, 0.795),
        (-0.123456, 0.0333, round(0.7 * (1 - 0.123456) + 0.3 * (1 - 0.0333), 4)),
    ],
)
def test_confidence_formula(lp: float, nsp: float, expected: float) -> None:
    assert tr._segment_confidence(lp, nsp) == expected


def test_confidence_low_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    good = seg("good words here", lp=-0.1, nsp=0.0)  # 0.93
    bad = seg("mumble mumble words", start=1, end=2, lp=-0.9, nsp=0.9)  # 0.07 + 0.03 = 0.1
    model = fake_model([good, bad])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    result = tr.run_transcription(intake(), None, config=cfg())
    assert [s.low_confidence for s in result.segments] == [False, True]
    assert result.avg_confidence == round((0.93 + 0.1) / 2, 4)


def test_confidence_at_threshold_is_not_low(monkeypatch: pytest.MonkeyPatch) -> None:
    # 0.7*0.6 + 0.3*1 = 0.72 with threshold 0.72 -> not below
    model = fake_model([seg("some words", lp=-0.4, nsp=0.0)])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    result = tr.run_transcription(intake(), None, config=cfg(CONFIDENCE_THRESHOLD="0.72"))
    assert result.segments[0].confidence == 0.72
    assert result.segments[0].low_confidence is False


# --- run_transcription ---


def test_mf_1_call_id_matches_intake(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([seg(" Hello there. ", 0.0, 1.5), seg("How can I help?", 1.5, 3.0)])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    result = tr.run_transcription(intake(), None, config=cfg())
    assert isinstance(result, TranscriptionResult)
    assert result.call_id == CALL_ID
    assert result.audio_hash == "ab" * 32
    assert result.cached is False
    assert result.low_quality is False
    assert result.language == "en"
    assert result.duration == 3.0
    assert result.full_text == "Hello there. How can I help?"
    assert [s.speaker for s in result.segments] == ["Agent", "Agent"]
    assert (result.segments[0].start, result.segments[0].end) == (0.0, 1.5)
    assert result.segments[0].text == "Hello there."


def test_empty_after_cleaning_segments_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([seg("[BLANK_AUDIO]"), seg("real words", 1, 2), seg("....")])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    result = tr.run_transcription(intake(), None, config=cfg())
    assert [s.text for s in result.segments] == ["real words"]


def test_no_segments_gives_empty_result(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    result = tr.run_transcription(intake(), None, config=cfg())
    assert result.segments == []
    assert result.full_text == ""
    assert result.avg_confidence == 0.0


def test_run_without_config_uses_load_config(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([seg("hello there")])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    monkeypatch.setattr(tr, "load_config", lambda: cfg())
    assert tr.run_transcription(intake(), None).full_text == "hello there"


@pytest.mark.parametrize("path", [None, ""])
def test_run_requires_audio_path(path: str | None) -> None:
    bad: Any = intake().model_copy(update={"audio_path": path})
    with pytest.raises(ValueError, match="audio_path"):
        tr.run_transcription(bad, None, config=cfg())


def test_run_logs_counts_never_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    model = fake_model([seg(SECRET)])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    with caplog.at_level(logging.DEBUG):
        tr.run_transcription(intake(), None, config=cfg())
    assert caplog.text  # something was logged
    assert SECRET not in caplog.text
    assert "/tmp/x.wav" not in caplog.text


# --- startup warm-up (§16.2) ---


def test_warm_up_loads_model_once(model_cls: MagicMock) -> None:
    from src.services.pipeline import warm_up

    config = cfg()
    warm_up(config)
    warm_up(config)
    model_cls.assert_called_once_with("tiny", device="cpu", compute_type="int8")


def test_app_warms_up_before_launch() -> None:
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "app.py").read_text()
    assert "warm_up(config)" in src
    assert src.index("warm_up(config)") < src.index(".launch(")


def test_run_labels_speakers_with_configured_long_segment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = fake_model([seg("Let me explain it", 0.0, 2.0), seg("Yes, right", 2.0, 3.0)])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    result = tr.run_transcription(intake(), None, config=cfg(LONG_SEGMENT_SECONDS="2"))
    assert [s.speaker for s in result.segments] == ["Agent", "Customer"]
