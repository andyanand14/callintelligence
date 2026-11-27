"""analyze_audio / format_audio_view / list_samples (M1 S4; P4, P11, REQ-UI-05)."""

import logging
from pathlib import Path

import pytest

from src.services import pipeline
from src.services.pipeline import AudioView, analyze_audio, format_audio_view, list_samples
from src.utils.audio import PROPERTIES_ERROR, size_error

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


def test_oversize_file_rejected_without_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "big.mp3"
    with path.open("wb") as f:
        f.truncate(2048 + 1)  # sparse file just over the custom limit

    def no_read(self: Path) -> bytes:
        raise AssertionError("an oversize upload must not be read")

    monkeypatch.setattr(Path, "read_bytes", no_read)
    view = analyze_audio(path, max_bytes=2048)
    assert view.error == size_error(2048)
    assert view.format is None


def test_file_exactly_at_limit_is_read(tmp_path: Path) -> None:
    from tests.conftest import make_wav_bytes

    data = make_wav_bytes(1.0)
    path = tmp_path / "a.wav"
    path.write_bytes(data)
    assert analyze_audio(path, max_bytes=len(data)).error is None


def test_stat_failure_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.wav"
    path.write_bytes(b"x")

    def boom(self: Path, **kwargs: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "stat", boom)
    assert analyze_audio(path).error == pipeline.UNREADABLE_ERROR


def test_truncated_flac_gives_properties_error_not_exception(tmp_path: Path) -> None:
    real = (ROOT / "tests" / "fixtures" / "audio" / "tiny.flac").read_bytes()
    path = tmp_path / "cut.flac"
    path.write_bytes(real[:60])
    view = analyze_audio(path)
    assert view.format == "flac"
    assert view.error == PROPERTIES_ERROR
    assert view.duration_seconds is None


def _long_wav(extra: int = 0) -> bytes:
    from tests.unit.test_audio import wav_claiming

    return wav_claiming(70 * 60, extra=extra)  # header claims 70 minutes


def test_oversize_long_wav_reports_size_at_service(tmp_path: Path) -> None:
    """Stat pre-check: a file over max_bytes reports size even if its header claims 70 min."""
    data = _long_wav(extra=4096)
    path = tmp_path / "long.wav"
    path.write_bytes(data)
    small = 1024
    assert len(data) > small
    assert analyze_audio(path, max_bytes=small).error == size_error(small)


def test_long_wav_under_size_limit_reports_duration(tmp_path: Path) -> None:
    path = tmp_path / "long.wav"
    path.write_bytes(_long_wav())
    view = analyze_audio(path)
    assert view.error == "Audio exceeds maximum duration of 60 minutes."


def test_adts_header_gives_properties_error_not_exception(tmp_path: Path) -> None:
    path = tmp_path / "aac.mp3"
    path.write_bytes(bytes([0xFF, 0xF1, 0x50, 0x80]) + b"junk" * 50)
    view = analyze_audio(path)
    assert view.format == "mp3"
    assert view.error == PROPERTIES_ERROR


def test_read_is_bounded_when_file_grows_after_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = 2048
    path = tmp_path / "grown.mp3"
    path.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * (limit * 4))
    real_stat = Path.stat

    class _Small:
        st_size = 10

    def fake_stat(self: Path, **kwargs: object) -> object:
        return _Small() if self == path else real_stat(self, **kwargs)

    reads: list[int] = []
    real_open = Path.open

    class _Spy:
        def __init__(self, f: object) -> None:
            self._f = f

        def __enter__(self) -> "_Spy":
            return self

        def __exit__(self, *exc: object) -> None:
            self._f.close()  # type: ignore[attr-defined]

        def read(self, n: int = -1) -> bytes:
            reads.append(n)
            return self._f.read(n)  # type: ignore[attr-defined]

    def fake_open(self: Path, *args: object, **kwargs: object) -> object:
        f = real_open(self, *args, **kwargs)  # type: ignore[arg-type]
        return _Spy(f) if self == path else f

    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(Path, "open", fake_open)
    view = analyze_audio(path, max_bytes=limit)
    assert view.error == size_error(limit)
    assert reads == [limit + 1]
