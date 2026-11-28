"""analyze_audio / format_audio_view / list_samples (M1 S4; P4, P11, REQ-UI-05)."""

import logging
import os
import re
import uuid
from pathlib import Path

import pytest

from src.agents import intake as intake_module
from src.services import pipeline
from src.services.pipeline import (
    GENERIC_ERROR,
    NO_FILE_ERROR,
    UNREADABLE_ERROR,
    AudioView,
    IntakeView,
    analyze_audio,
    analyze_intake,
    format_audio_view,
    format_intake_view,
    list_samples,
)
from src.utils.audio import PROPERTIES_ERROR, size_error
from src.utils.config import Config, load_config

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
    assert analyze_audio(path).error == "Empty file."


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


# ---- M2 S4: analyze_intake / format_intake_view (REQ-SEC-04, P11) ----


RAW_SSN = "123-45-6789"
RAW_EMAIL = "jane.doe@example.com"
MP3 = SAMPLES / "01_normal.mp3"


def _config(**extra: str) -> Config:
    return load_config(extra, dotenv=False)


@pytest.fixture
def temp_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Path]:
    """Route intake's temp file into tmp_path and record every path it writes."""
    written: list[Path] = []
    real = intake_module.write_temp

    def spy(data: bytes, suffix: str, dir: Path | None = None) -> Path:
        path = real(data, suffix, dir=tmp_path)
        written.append(path)
        return path

    monkeypatch.setattr(intake_module, "write_temp", spy)
    return written


def test_intake_mp3_sample_shows_call_id_and_properties(temp_paths: list[Path]) -> None:
    view = analyze_intake(MP3, config=_config())
    assert view.error is None
    assert view.validation_passed is True
    assert uuid.UUID(str(view.call_id)).version == 4
    assert view.format == "mp3"
    assert (view.sample_rate, view.channels) == (16000, 1)
    assert view.duration_seconds == pytest.approx(68.98, abs=0.1)
    assert view.audio_hash
    assert view.pii_fields == ()
    text = format_intake_view(view)
    assert f"- **Call ID:** {view.call_id}" in text
    assert "- **Validation:** passed" in text
    assert "- **Format:** MP3" in text
    assert re.search(r"\d\d:\d\d \(\d+\.\d s\)", text)
    assert "16,000 Hz" in text
    assert "1 (mono)" in text
    assert "- **PII detected:** none" in text


def test_intake_ssn_caller_id_is_flagged_and_masked(
    temp_paths: list[Path], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    view = analyze_intake(MP3, RAW_SSN, None, config=_config())
    assert "caller_id" in view.pii_fields
    text = format_intake_view(view)
    assert "[REDACTED_SSN]" in text
    assert "PII detected:** caller_id" in text
    for blob in (text, repr(view), caplog.text):
        assert RAW_SSN not in blob


def test_intake_department_email_is_masked(temp_paths: list[Path]) -> None:
    view = analyze_intake(MP3, "ACME-42", f"Billing {RAW_EMAIL}", config=_config())
    assert view.pii_fields == ("department",)
    assert view.masked_caller_id == "ACME-42"
    text = format_intake_view(view)
    assert "[REDACTED_EMAIL]" in text
    assert "ACME-42" in text
    assert RAW_EMAIL not in text + repr(view)


def test_intake_filename_pii_is_never_shown(tmp_path: Path, temp_paths: list[Path]) -> None:
    path = tmp_path / f"call_{RAW_SSN}.mp3"
    path.write_bytes(MP3.read_bytes())
    view = analyze_intake(path, config=_config())
    assert "filename" in view.pii_fields
    assert RAW_SSN not in format_intake_view(view) + repr(view)


def test_intake_bad_ogg_names_four_formats_and_leaves_no_temp(temp_paths: list[Path]) -> None:
    view = analyze_intake(SAMPLES / "bad.ogg", config=_config())
    assert view.validation_passed is False
    assert view.error is not None
    text = format_intake_view(view)
    assert text.startswith("❌ **Error:**")
    for name in ("WAV", "MP3", "FLAC", "M4A"):
        assert name in text
    assert view.call_id is not None
    assert view.call_id in text
    assert temp_paths == []


@pytest.mark.parametrize("value", [None, ""])
def test_intake_no_path(value: str | None) -> None:
    view = analyze_intake(value, config=_config())
    assert view.error == NO_FILE_ERROR
    assert format_intake_view(view) == f"❌ **Error:** {NO_FILE_ERROR}"


def test_intake_missing_path(tmp_path: Path) -> None:
    assert analyze_intake(tmp_path / "x.mp3", config=_config()).error == UNREADABLE_ERROR


def test_intake_unreadable_after_stat(
    monkeypatch: pytest.MonkeyPatch, temp_paths: list[Path]
) -> None:
    monkeypatch.setattr(pipeline, "_read_bytes", lambda *_a, **_k: None)
    assert analyze_intake(MP3, config=_config()).error == UNREADABLE_ERROR
    assert temp_paths == []


def test_intake_oversize_rejected_by_stat_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.conftest import make_wav_bytes

    wav = tmp_path / "big.wav"
    wav.write_bytes(make_wav_bytes(seconds=40.0))
    cfg = _config(MAX_FILE_SIZE_MB="1")

    def boom(*_a: object, **_k: object) -> bytes:
        raise AssertionError("must not read an oversize file")

    monkeypatch.setattr(pipeline, "_read_bytes", boom)
    assert analyze_intake(wav, config=cfg).error == size_error(cfg.max_file_size_bytes)


def test_intake_temp_file_deleted_after_success(temp_paths: list[Path]) -> None:
    view = analyze_intake(MP3, config=_config())
    assert view.validation_passed
    assert len(temp_paths) == 1
    assert not temp_paths[0].exists()


def test_intake_temp_file_deleted_when_view_building_raises(
    monkeypatch: pytest.MonkeyPatch, temp_paths: list[Path], caplog: pytest.LogCaptureFixture
) -> None:
    class Kaboom(RuntimeError):
        pass

    def boom(*_a: object, **_k: object) -> IntakeView:
        raise Kaboom(f"secret {RAW_SSN}")

    monkeypatch.setattr(pipeline, "_build_intake_view", boom)
    caplog.set_level(logging.DEBUG)
    view = analyze_intake(MP3, RAW_SSN, config=_config())
    assert view.error == GENERIC_ERROR
    assert len(temp_paths) == 1
    assert not temp_paths[0].exists()
    assert "Kaboom" in caplog.text
    assert "secret" not in caplog.text
    assert RAW_SSN not in caplog.text


def test_intake_unexpected_step_error_is_generic(
    monkeypatch: pytest.MonkeyPatch, temp_paths: list[Path]
) -> None:
    def boom(*_a: object, **_k: object) -> dict:
        raise ValueError("x")

    monkeypatch.setattr(pipeline, "intake_step", boom)
    assert analyze_intake(MP3, config=_config()).error == GENERIC_ERROR


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_intake_blank_metadata_is_none(
    monkeypatch: pytest.MonkeyPatch, temp_paths: list[Path], blank: str
) -> None:
    seen: list[object] = []
    real = pipeline.intake_step

    def spy(state: dict, **kw: object) -> dict:
        seen.append(state["audio_input"])
        return real(state, **kw)

    monkeypatch.setattr(pipeline, "intake_step", spy)
    view = analyze_intake(MP3, blank, blank, config=_config())
    assert view.validation_passed
    assert seen[0].caller_id is None
    assert seen[0].department is None
    assert view.masked_caller_id is None
    assert view.masked_department is None


def test_format_intake_view_error_without_call_id() -> None:
    assert format_intake_view(IntakeView(error="nope")) == "❌ **Error:** nope"


# ---- M2 gate fixes: P10 rolling sweep, P11 canary ----


@pytest.fixture
def sweep_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An app temp dir the service sweeps; intake writes its own temp file elsewhere."""
    target = tmp_path / "sweep"
    target.mkdir()
    monkeypatch.setattr(pipeline, "default_temp_dir", lambda: target)
    return target


def _prefill(target: Path, count: int) -> list[Path]:
    files = []
    for i in range(count):
        f = target / f"old_{i}.mp3"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))  # old_0 is the oldest
        files.append(f)
    return files


def test_p10_sweep_trims_temp_dir_to_cap(sweep_dir: Path, temp_paths: list[Path]) -> None:
    cap = 2
    files = _prefill(sweep_dir, cap + 3)
    view = analyze_intake(MP3, config=_config(TEMP_FILE_MAX=str(cap)))
    assert view.validation_passed
    left = [p for p in sweep_dir.iterdir() if p.is_file()]
    assert len(left) <= cap
    assert not files[0].exists()
    assert files[-1].exists()


def test_p10_sweep_runs_even_when_view_building_raises(
    monkeypatch: pytest.MonkeyPatch, sweep_dir: Path, temp_paths: list[Path]
) -> None:
    def boom(*_a: object, **_k: object) -> IntakeView:
        raise RuntimeError("x")

    monkeypatch.setattr(pipeline, "_build_intake_view", boom)
    _prefill(sweep_dir, 5)
    view = analyze_intake(MP3, config=_config(TEMP_FILE_MAX="1"))
    assert view.error == GENERIC_ERROR
    assert len([p for p in sweep_dir.iterdir() if p.is_file()]) <= 1


@pytest.mark.parametrize("exc_type", [PermissionError, ValueError])
def test_p10_sweep_failure_never_raises_and_logs_class_only(
    monkeypatch: pytest.MonkeyPatch,
    temp_paths: list[Path],
    caplog: pytest.LogCaptureFixture,
    exc_type: type[Exception],
) -> None:
    def boom(*_a: object, **_k: object) -> int:
        raise exc_type("secret-dir-name")

    monkeypatch.setattr(pipeline, "cleanup_rolling", boom)
    caplog.set_level(logging.DEBUG)
    view = analyze_intake(MP3, config=_config())
    assert view.validation_passed
    assert exc_type.__name__ in caplog.text
    assert "secret-dir-name" not in caplog.text


def test_p11_canary_no_raw_pii_in_logs_view_or_repr(
    tmp_path: Path, temp_paths: list[Path], caplog: pytest.LogCaptureFixture
) -> None:
    raw_card = "4111 1111 1111 1111"
    raw_phone = "(555) 123-4567"
    path = tmp_path / f"{RAW_EMAIL}.mp3"
    path.write_bytes(MP3.read_bytes())
    caplog.set_level(logging.DEBUG)
    view = analyze_intake(
        path,
        RAW_SSN,
        f"Billing {raw_card} {RAW_EMAIL} {raw_phone}",
        config=_config(),
    )
    assert view.validation_passed
    assert set(view.pii_fields) == {"caller_id", "department", "filename"}
    blobs = (caplog.text, format_intake_view(view), repr(view))
    for raw in (RAW_SSN, raw_card, RAW_EMAIL, raw_phone, "jane.doe", "4111", "555) 123"):
        for blob in blobs:
            assert raw not in blob
    assert "[REDACTED_CREDIT_CARD]" in blobs[1]
    assert "[REDACTED_PHONE]" in blobs[1]
