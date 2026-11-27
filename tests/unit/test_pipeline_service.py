"""analyze_audio / format_audio_view / list_samples (M1 S4; P4, P11, REQ-UI-05)."""

import logging
from pathlib import Path

import pytest

from src.services import pipeline
from src.services.pipeline import AudioView, analyze_audio, format_audio_view, list_samples

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "data" / "samples"


def test_mp3_sample_reports_format_and_properties() -> None:
    view = analyze_audio(SAMPLES / "01_normal.mp3")
    assert view.error is None
    assert view.format == "mp3"
    assert view.duration_seconds == pytest.approx(68.98, abs=0.1)
    assert (view.sample_rate, view.channels) == (16000, 1)


def test_wav_roundtrip(tmp_path: Path) -> None:
    from tests.conftest import make_wav_bytes

    path = tmp_path / "a.wav"
    path.write_bytes(make_wav_bytes(seconds=2.0, channels=2))
    view = analyze_audio(str(path))
    assert (view.format, view.channels, view.sample_rate) == ("wav", 2, 16000)


def test_unsupported_ogg_names_all_four_formats() -> None:
    view = analyze_audio(SAMPLES / "bad.ogg")
    assert view.format is None
    assert view.error is not None
    for name in ("WAV", "MP3", "FLAC", "M4A"):
        assert name in view.error


def test_text_as_wav_is_unsupported() -> None:
    view = analyze_audio(SAMPLES / "text_as.wav")
    assert view.error is not None
    assert "Unsupported audio format" in view.error


def test_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.mp3"
    path.write_bytes(b"")
    assert analyze_audio(path).error == "File is empty."


@pytest.mark.parametrize("value", [None, ""])
def test_no_path(value: str | None) -> None:
    assert analyze_audio(value).error == "Please upload an audio file."


def test_missing_path(tmp_path: Path) -> None:
    assert analyze_audio(tmp_path / "nope.mp3").error == "Could not read the uploaded file."


def test_directory_is_unreadable(tmp_path: Path) -> None:
    assert analyze_audio(tmp_path).error == "Could not read the uploaded file."


def test_corrupt_wav_header_is_an_error_not_an_exception(tmp_path: Path) -> None:
    path = tmp_path / "bad.wav"
    path.write_bytes(b"RIFF\x00\x00\x00\x00WAVE" + b"junk" * 10)
    view = analyze_audio(path)
    assert view.error
    assert view.duration_seconds is None


def test_properties_error_keeps_detected_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.utils.audio import AudioValidationError

    def boom(data: bytes, fmt: str) -> None:
        raise AudioValidationError("unreadable")

    monkeypatch.setattr(pipeline, "extract_audio_properties", boom)
    view = analyze_audio(SAMPLES / "01_normal.mp3")
    assert (view.format, view.error) == ("mp3", "unreadable")


def test_unexpected_exception_gives_generic_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(data: bytes, fmt: str) -> None:
        raise RuntimeError("secret/path")

    monkeypatch.setattr(pipeline, "extract_audio_properties", boom)
    with caplog.at_level(logging.DEBUG):
        view = analyze_audio(SAMPLES / "01_normal.mp3")
    assert view.error == pipeline.GENERIC_ERROR
    assert "secret" not in str(view)
    assert "Traceback" not in str(view)
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text
    assert "Traceback" not in caplog.text
    assert "01_normal" not in caplog.text


def test_logs_never_contain_filename(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "caller-555-1234.mp3"
    path.write_bytes(b"not audio at all")
    with caplog.at_level(logging.DEBUG):
        analyze_audio(path)
        analyze_audio(tmp_path / "caller-555-9999.mp3")
    assert "caller-555" not in caplog.text
    assert "555-1234" not in caplog.text


def test_max_bytes_is_honoured() -> None:
    view = analyze_audio(SAMPLES / "01_normal.mp3", max_bytes=1024)
    assert view.error is not None
    assert "exceeds maximum" in view.error


def test_format_success() -> None:
    text = format_audio_view(analyze_audio(SAMPLES / "01_normal.mp3"))
    for expected in ("MP3", "16,000 Hz", "mono", "01:08"):
        assert expected in text
    assert "❌" not in text


def test_format_stereo_and_other_channels() -> None:
    stereo = format_audio_view(AudioView("wav", 1.0, 8000, 2))
    assert "2 (stereo)" in stereo
    assert "**Channels:** 6" in format_audio_view(AudioView("wav", 1.0, 8000, 6))


def test_format_error() -> None:
    text = format_audio_view(AudioView(error="bad thing"))
    assert text.startswith("❌")
    assert "**Error:** bad thing" in text


def test_list_samples_filters_and_sorts(tmp_path: Path) -> None:
    for name in ("b.mp3", "a.WAV", "c.ogg", "d.flac", "e.m4a", "notes.txt", "f.png"):
        (tmp_path / name).write_bytes(b"x")
    labels = [label for label, _ in list_samples(tmp_path)]
    assert labels == sorted(labels)
    assert {"a.WAV", "b.mp3", "c.ogg", "d.flac", "e.m4a"} <= set(labels)
    assert "notes.txt" not in labels
    assert all(Path(p).parent == tmp_path for _, p in list_samples(tmp_path))


def test_list_samples_missing_dir(tmp_path: Path) -> None:
    assert list_samples(tmp_path / "missing") == []


def test_samples_dir_points_at_repo_samples() -> None:
    assert pipeline.SAMPLES_DIR == SAMPLES
    assert any(label == "01_normal.mp3" for label, _ in list_samples(pipeline.SAMPLES_DIR))
