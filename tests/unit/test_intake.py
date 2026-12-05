"""Intake agent tests (REQ-AUD-05/06, ARC-07, P4, P11, [MF] M2 self-check)."""

import hashlib
import logging
import re
import stat
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, select

import src.agents.intake as intake_mod
import src.utils.audio as audio_mod
from src.agents.intake import (
    _EMPTY_PII,
    _SAFE_ERROR,
    intake_step,
    mask_pii,
    run_intake,
    scan_metadata_pii,
)
from src.database.connection import session_scope
from src.database.models import AuditLogEntry
from src.graph.state import (
    AudioInput,
    IntakeResult,
    PipelineState,
    QADimensionScore,
    TranscriptionSegment,
)
from src.utils.audio import DURATION_ERROR, MAX_DURATION_SECONDS, AudioValidationError
from src.utils.config import load_config
from src.utils.temp_files import write_temp
from tests.conftest import make_wav_bytes
from tests.helpers import riff_wav

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "audio"
SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"


@pytest.fixture(autouse=True)
def temp_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect intake's temp files into an empty per-test directory."""
    target = tmp_path / "intake_tmp"
    target.mkdir()
    monkeypatch.setattr(
        intake_mod, "write_temp", lambda data, suffix: write_temp(data, suffix, dir=target)
    )
    return target


def _wav(**kw: str | None) -> AudioInput:
    return AudioInput(audio_data=make_wav_bytes(5.0), filename="call.wav", **kw)


# ---- [MF] M2 self-check lines -------------------------------------------------


def test_mf_1_valid_wav_passes() -> None:
    audio = AudioInput(audio_data=make_wav_bytes(5.0), filename="call.wav")
    res = run_intake(audio)
    assert res.validation_passed is True
    assert res.properties is not None
    assert res.properties.format == "wav"


def test_mf_2_empty_file() -> None:
    res = run_intake(AudioInput(audio_data=b"", filename="empty.wav"))
    assert res.validation_passed is False
    assert res.validation_error is not None
    assert "Empty file" in res.validation_error


def test_mf_3_unsupported_format() -> None:
    res = run_intake(AudioInput(audio_data=b"\x00" * 100, filename="bad.ogg"))
    assert res.validation_error is not None
    assert "Unsupported" in res.validation_error


def test_mf_4_long_wav_duration() -> None:
    audio = AudioInput(audio_data=make_wav_bytes(3601.0), filename="long.wav")
    res = run_intake(audio)
    assert res.validation_passed is False
    assert res.validation_error is not None
    assert "duration" in res.validation_error


def test_mf_5_pii_in_caller_id() -> None:
    res = run_intake(_wav(caller_id="SSN: 123-45-6789"))
    assert res.pii_scan.pii_detected is True


def test_mf_6_two_calls_different_ids() -> None:
    a, b = run_intake(_wav()), run_intake(_wav())
    assert a.call_id != b.call_id


def test_mf_7_segment_confidence_out_of_range() -> None:
    with pytest.raises(ValidationError):
        TranscriptionSegment(
            start=0, end=1, speaker="Agent", text="x", confidence=1.5, low_confidence=False
        )


def test_mf_8_dimension_score_out_of_range() -> None:
    with pytest.raises(ValidationError):
        QADimensionScore(score=0, justification="x")  # type: ignore[call-arg]


# ---- call id, hash, temp file -------------------------------------------------


def test_call_id_unique() -> None:
    ids = {run_intake(_wav()).call_id for _ in range(5)}
    assert len(ids) == 5
    for cid in ids:
        assert uuid.UUID(cid).version == 4


def test_failed_call_ids_also_unique() -> None:
    bad = AudioInput(audio_data=b"", filename="e.wav")
    assert run_intake(bad).call_id != run_intake(bad).call_id


def _fixture_bytes(fmt: str) -> bytes:
    if fmt == "wav":
        return make_wav_bytes(2.0)
    if fmt == "mp3":
        return (SAMPLES / "06_short_efficient.mp3").read_bytes()
    return (FIXTURES / f"tiny.{fmt}").read_bytes()


@pytest.mark.parametrize("fmt", ["wav", "mp3", "flac", "m4a"])
def test_temp_suffix(fmt: str) -> None:
    data = _fixture_bytes(fmt)
    res = run_intake(AudioInput(audio_data=data, filename=f"x.{fmt}"))
    assert res.validation_passed, res.validation_error
    assert res.audio_path is not None
    path = Path(res.audio_path)
    assert path.suffix == "." + fmt
    assert path.read_bytes() == data
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert res.properties is not None
    assert res.properties.format == fmt


def test_audio_hash_is_sha256_of_original_bytes() -> None:
    data = make_wav_bytes(1.0)
    res = run_intake(AudioInput(audio_data=data, filename="a.wav"))
    assert res.audio_hash == hashlib.sha256(data).hexdigest()


def test_failed_result_has_no_temp_file(temp_dir: Path) -> None:
    res = run_intake(AudioInput(audio_data=b"\x00" * 100, filename="bad.ogg"))
    assert list(temp_dir.iterdir()) == []
    assert res.properties is None
    assert res.audio_hash is None
    assert res.audio_path is None
    assert res.validation_passed is False


def test_p4_duration_checked_before_size() -> None:
    long_call = AudioInput(audio_data=make_wav_bytes(3601.0), filename="long.wav")
    res = run_intake(long_call, max_bytes=1000)
    assert res.validation_error is not None
    assert "duration" in res.validation_error
    assert "size" not in res.validation_error.lower()


NON_WAV = [
    pytest.param("MP3", b"\xff\xfb\x90\x00" + b"\x00" * 64, id="mp3"),
    pytest.param("FLAC", b"fLaC" + b"\x00" * 64, id="flac"),
    pytest.param("MP4", b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 64, id="m4a"),
]


def _fake_header_length(monkeypatch: pytest.MonkeyPatch, reader: str, length: float) -> None:
    """Make the mutagen reader report `length` seconds (header only, nothing decoded)."""
    info = SimpleNamespace(length=length, sample_rate=16000, channels=1)
    monkeypatch.setattr(audio_mod, reader, lambda _f: SimpleNamespace(info=info))


@pytest.mark.parametrize(("reader", "data"), NON_WAV)
def test_non_wav_over_60_minutes_is_rejected(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path, reader: str, data: bytes
) -> None:
    """Break-check for P4 / REQ-AUD-03 on every format, not just WAV (audio review F1)."""
    _fake_header_length(monkeypatch, reader, MAX_DURATION_SECONDS + 0.5)
    res = run_intake(AudioInput(audio_data=data, filename="long.bin"))
    assert res.validation_passed is False
    assert res.validation_error == DURATION_ERROR
    assert res.properties is None and res.audio_path is None and res.audio_hash is None
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize(("reader", "data"), NON_WAV)
def test_non_wav_at_exactly_60_minutes_passes(
    monkeypatch: pytest.MonkeyPatch, reader: str, data: bytes
) -> None:
    _fake_header_length(monkeypatch, reader, float(MAX_DURATION_SECONDS))
    res = run_intake(AudioInput(audio_data=data, filename="hour.bin"))
    assert res.validation_passed is True
    assert res.properties is not None
    assert res.properties.duration_seconds == MAX_DURATION_SECONDS


def test_wav_and_non_wav_share_the_duration_message() -> None:
    long_wav = AudioInput(audio_data=make_wav_bytes(3601.0), filename="long.wav")
    assert run_intake(long_wav).validation_error == DURATION_ERROR


def test_mu_law_wav_passes_intake_with_properties() -> None:
    data = riff_wav(7, rate=8000, bits=8, data=b"\xff" * 16000)
    res = run_intake(AudioInput(audio_data=data, filename="call.wav"))
    assert res.validation_passed is True
    assert res.properties is not None
    assert res.properties.duration_seconds == pytest.approx(2.0)
    assert (res.properties.sample_rate, res.properties.format) == (8000, "wav")


def test_long_mu_law_wav_rejected_on_duration_before_size() -> None:
    data = riff_wav(7, rate=8000, bits=8, data=b"\xff" * 64, data_size=8000 * 3601)
    res = run_intake(AudioInput(audio_data=data, filename="long.wav"), max_bytes=10)
    assert res.validation_error == DURATION_ERROR


def test_oversize_reports_size(temp_dir: Path) -> None:
    audio = AudioInput(audio_data=make_wav_bytes(5.0), filename="a.wav")
    res = run_intake(audio, max_bytes=100)
    assert res.validation_error is not None
    assert "size" in res.validation_error.lower()
    assert list(temp_dir.iterdir()) == []


# ---- metadata PII -------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("123-45-6789", id="ssn"),
        pytest.param("4111 1111 1111 1111", id="card"),
        pytest.param("jane@co.com", id="email"),
        pytest.param("555-123-4567", id="phone"),
    ],
)
def test_metadata_pii_caller_id(value: str) -> None:
    res = run_intake(_wav(caller_id=value))
    assert res.pii_scan == type(res.pii_scan)(pii_detected=True, fields=["caller_id"])


def test_metadata_pii_ssn() -> None:
    assert scan_metadata_pii(_wav(caller_id="123-45-6789")).fields == ["caller_id"]


def test_metadata_pii_card() -> None:
    assert scan_metadata_pii(_wav(caller_id="4111-1111-1111-1111")).fields == ["caller_id"]


def test_metadata_pii_email() -> None:
    assert scan_metadata_pii(_wav(caller_id="a@co.com")).fields == ["caller_id"]


def test_metadata_pii_phone() -> None:
    assert scan_metadata_pii(_wav(caller_id="(555) 123-4567")).fields == ["caller_id"]


def test_metadata_pii_department() -> None:
    res = run_intake(_wav(department="jane@co.com"))
    assert res.pii_scan.pii_detected is True
    assert res.pii_scan.fields == ["department"]


def test_clean_metadata_equals_empty_pii() -> None:
    res = run_intake(_wav(caller_id="agent-42", department="Billing"))
    assert res.pii_scan == _EMPTY_PII


def test_none_fields_skipped() -> None:
    assert scan_metadata_pii(_wav()) == _EMPTY_PII


def test_fields_order_and_names_only() -> None:
    audio = AudioInput(
        audio_data=make_wav_bytes(1.0),
        filename="555-123-4567.wav",
        caller_id="123-45-6789",
        department="jane@co.com",
    )
    scan = scan_metadata_pii(audio)
    assert scan.fields == ["caller_id", "department", "filename"]
    assert "123-45-6789" not in repr(scan)


def test_pii_scan_reported_on_failed_validation() -> None:
    res = run_intake(AudioInput(audio_data=b"", filename="e.wav", caller_id="123-45-6789"))
    assert res.validation_passed is False
    assert res.pii_scan.fields == ["caller_id"]


def test_filename_pii_masked() -> None:
    state: PipelineState = {
        "audio_input": AudioInput(audio_data=make_wav_bytes(1.0), filename="jane@co.com.wav")
    }
    out = intake_step(state, config=load_config({}, dotenv=False))
    assert out["audio_input"].filename == "[REDACTED_EMAIL].wav"
    assert out["intake"].pii_scan.fields == ["filename"]


def test_mask_pii_examples() -> None:
    assert mask_pii("SSN: 123-45-6789") == "SSN: [REDACTED_SSN]"
    assert mask_pii("jane@co.com.wav") == "[REDACTED_EMAIL].wav"
    assert mask_pii("call 555-123-4567") == "call [REDACTED_PHONE]"
    assert mask_pii("4111 1111 1111 1111") == "[REDACTED_CREDIT_CARD]"
    assert mask_pii("clean") == "clean"


def test_mask_pii_uses_the_shared_span_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    real_find, real_replace = intake_mod.find_pii_spans, intake_mod.replace_pii_spans

    def find(text: str) -> list[tuple[int, int, str]]:
        calls.append("find")
        return real_find(text)

    def replace(text: str, spans: list[tuple[int, int, str]]) -> str:
        calls.append("replace")
        return real_replace(text, spans)

    monkeypatch.setattr(intake_mod, "find_pii_spans", find)
    monkeypatch.setattr(intake_mod, "replace_pii_spans", replace)
    assert mask_pii("jane@co.com") == "[REDACTED_EMAIL]"
    assert calls == ["find", "replace"]


# ---- never raises ---------------------------------------------------------------


def test_never_raises_on_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("secret 123-45-6789")

    monkeypatch.setattr(intake_mod, "extract_audio_properties", boom)
    with caplog.at_level(logging.DEBUG):
        res = run_intake(_wav())
    assert res.validation_passed is False
    assert res.validation_error == _SAFE_ERROR
    assert list(temp_dir.iterdir()) == []
    assert "123-45-6789" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_unexpected_error_after_temp_write_removes_file(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path
) -> None:
    real = intake_mod.IntakeResult

    def flaky(**kw: object) -> IntakeResult:
        if kw.get("validation_passed"):
            raise RuntimeError("late")
        return real(**kw)  # type: ignore[arg-type]

    monkeypatch.setattr(intake_mod, "IntakeResult", flaky)
    res = run_intake(_wav())
    assert res.validation_error == _SAFE_ERROR
    assert list(temp_dir.iterdir()) == []


def test_audio_validation_error_message_used(monkeypatch: pytest.MonkeyPatch) -> None:
    def bad(*_a: object, **_k: object) -> None:
        raise AudioValidationError("Could not read audio properties.")

    monkeypatch.setattr(intake_mod, "extract_audio_properties", bad)
    res = run_intake(_wav(caller_id="123-45-6789"))
    assert res.validation_error == "Could not read audio properties."
    assert res.pii_scan.fields == ["caller_id"]


def test_write_temp_oserror_is_safe_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def disk_full(*_a: object, **_k: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(intake_mod, "write_temp", disk_full)
    res = run_intake(_wav())
    assert res.validation_passed is False
    assert res.validation_error == _SAFE_ERROR


def test_validation_without_format_falls_back_to_safe_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.utils.audio import ValidationResult

    monkeypatch.setattr(
        intake_mod, "validate_audio_file", lambda *a, **k: ValidationResult(is_valid=False)
    )
    assert run_intake(_wav()).validation_error == _SAFE_ERROR


# ---- P11 ------------------------------------------------------------------------


def test_no_metadata_or_digits_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    audio = AudioInput(
        audio_data=make_wav_bytes(1.0),
        filename="555-123-4567.wav",
        caller_id="123-45-6789",
        department="jane@co.com",
    )
    with caplog.at_level(logging.DEBUG):
        run_intake(audio)
        run_intake(audio.model_copy(update={"audio_data": b""}))
    # Random call ids are UUIDs and can contain "4567" by chance; drop them before the short checks.
    text = re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", "<uuid>", caplog.text)
    for secret in ("123-45-6789", "jane@co.com", "555-123-4567", "6789", "4567"):
        assert secret not in text
    assert "caller_id" in text  # field names are fine


# ---- intake_step ------------------------------------------------------------------


def test_step_returns_intake_and_masked_audio() -> None:
    data = make_wav_bytes(1.0)
    audio = AudioInput(
        audio_data=data,
        filename="jane@co.com.wav",
        caller_id="SSN: 123-45-6789",
        department="Billing",
    )
    out = intake_step({"audio_input": audio}, config=load_config({}, dotenv=False))
    assert out["intake"].validation_passed is True
    masked = out["audio_input"]
    assert masked.caller_id == "SSN: [REDACTED_SSN]"
    assert masked.department == "Billing"
    assert masked.filename == "[REDACTED_EMAIL].wav"
    assert masked.audio_data == data
    assert audio.caller_id == "SSN: 123-45-6789"  # input untouched
    assert "error" not in out
    assert "status" not in out


def test_step_none_metadata_stays_none() -> None:
    out = intake_step({"audio_input": _wav()}, config=load_config({}, dotenv=False))
    assert out["audio_input"].caller_id is None
    assert out["audio_input"].department is None


def test_step_failure_sets_error_not_status() -> None:
    audio = AudioInput(audio_data=b"", filename="e.wav")
    out = intake_step({"audio_input": audio}, config=load_config({}, dotenv=False))
    assert out["intake"].validation_passed is False
    assert out["error"] == out["intake"].validation_error
    assert "Empty file" in out["error"]
    assert "status" not in out


def test_step_honours_config_max_size() -> None:
    cfg = load_config({"MAX_FILE_SIZE_MB": "1"}, dotenv=False)
    big = AudioInput(audio_data=make_wav_bytes(40.0), filename="big.wav")  # ~1.2 MB
    assert len(big.audio_data) > cfg.max_file_size_bytes
    out = intake_step({"audio_input": big}, config=cfg)
    assert out["intake"].validation_passed is False
    assert "1 MB" in out["error"]


def test_step_accepts_extra_kwargs() -> None:
    step: Callable[..., PipelineState] = intake_step
    out = step({"audio_input": _wav()}, config=load_config({}, dotenv=False), extra=1)
    assert out["intake"].validation_passed is True


# ---- intake_step audit row (REQ-SEC-03, M3 S6) -------------------------------------


def test_step_failure_writes_intake_failed_audit(db_engine: Engine) -> None:
    from src.security.audit import list_actions

    audio = AudioInput(audio_data=b"", filename="123-45-6789.wav", caller_id="123-45-6789")
    out = intake_step(
        {"audio_input": audio}, config=load_config({}, dotenv=False), db_engine=db_engine
    )
    assert list_actions(db_engine, out["intake"].call_id) == ["intake_failed"]
    with session_scope(db_engine) as s:
        dump = " ".join(str(d) for d in s.scalars(select(AuditLogEntry.details)))
    assert "Empty file" in dump
    assert "123-45-6789" not in dump


def test_pipeline_started_written_by_intake_step(db_engine: Engine) -> None:
    out = intake_step(
        {"audio_input": _wav(), "session_id": "sess-1"},
        config=load_config({}, dotenv=False),
        db_engine=db_engine,
    )
    assert out["intake"].validation_passed is True
    with session_scope(db_engine) as s:
        rows = list(s.scalars(select(AuditLogEntry)))
    assert [(r.action, r.call_id, r.session_id) for r in rows] == [
        ("pipeline_started", out["intake"].call_id, "sess-1")
    ]


def test_intake_audit_failure_never_fails_the_step(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.security.audit import AuditLogger

    monkeypatch.setattr(AuditLogger, "log", lambda *a, **k: 1 / 0)
    cfg = load_config({}, dotenv=False)
    ok = intake_step({"audio_input": _wav()}, config=cfg, db_engine=db_engine)
    assert ok["intake"].validation_passed is True and "error" not in ok
    bad = intake_step(
        {"audio_input": AudioInput(audio_data=b"", filename="a.wav")},
        config=cfg,
        db_engine=db_engine,
    )
    assert bad["intake"].validation_passed is False and bad["error"]


def test_intake_step_logs_the_run_id_from_state(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="src.agents.intake")
    intake_step(
        {"audio_input": _wav(), "run_id": "abc123def456"}, config=load_config({}, dotenv=False)
    )
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("intake step")]
    assert len(lines) == 1 and "run_id=abc123def456" in lines[0]
    assert "filename" not in lines[0] and "caller" not in lines[0]


def test_intake_step_without_a_run_id_logs_a_dash(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="src.agents.intake")
    intake_step({"audio_input": _wav()}, config=load_config({}, dotenv=False))
    assert any("run_id=-" in r.getMessage() for r in caplog.records)
