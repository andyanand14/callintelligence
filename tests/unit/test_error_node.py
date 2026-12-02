"""`error_step`: the failure terminal (REQ-SEC-03/05, P6, P11; SPEC §4.3)."""

import json
import logging

import pytest
from sqlalchemy import Engine, select

import src.agents.report as report_mod
from src.agents.report import DEFAULT_ERROR, error_step
from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph.state import (
    AudioInput,
    IntakeResult,
    PipelineState,
    TranscriptionResult,
    TranscriptionSegment,
)
from src.security.audit import AuditLogger, list_actions
from tests.helpers import CALL_ID, cfg, intake

SSN = "123-45-6789"
RAW = f"my social is {SSN} please"


def transcript(text: str = RAW) -> TranscriptionResult:
    segment = TranscriptionSegment(
        start=0, end=2, speaker="Customer", text=text, confidence=0.9, low_confidence=False
    )
    return TranscriptionResult(
        call_id=CALL_ID,
        audio_hash="ab" * 32,
        segments=[segment],
        full_text=text,
        language="en",
        duration=2.0,
        avg_confidence=0.9,
        low_quality=False,
        cached=False,
    )


def failed_intake(error: str) -> IntakeResult:
    return intake().model_copy(
        update={"validation_passed": False, "validation_error": error, "audio_path": None}
    )


def details(engine: Engine) -> str:
    with session_scope(engine) as s:
        return " ".join(str(r) for r in s.scalars(select(AuditLogEntry.details)))


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({"intake": intake(), "error": "Whisper blew up."}, "Whisper blew up."),
        (
            {
                "intake": intake(),
                "error": "injection_detected: ['ignore_previous', 'dan_mode']",
                "injection_matches": ["ignore_previous", "dan_mode"],
            },
            "injection_detected: ['ignore_previous', 'dan_mode']",
        ),
        # P6 has exactly three steps: matches alone (no error) are not a reason of their own.
        ({"intake": intake(), "injection_matches": ["dan_mode"]}, DEFAULT_ERROR),
        (
            {"intake": failed_intake("Empty file."), "injection_matches": []},
            "Empty file.",
        ),
        ({"intake": intake()}, DEFAULT_ERROR),
        ({}, DEFAULT_ERROR),
    ],
)
def test_error_step_reason_fallbacks(state: PipelineState, reason: str) -> None:
    out = error_step(state, config=cfg())
    assert out["status"] == "failed"
    assert out["error"] == reason


def test_error_step_error_wins_over_injection_and_intake() -> None:
    state: PipelineState = {
        "intake": failed_intake("Empty file."),
        "injection_matches": ["dan_mode"],
        "error": "first",
    }
    assert error_step(state, config=cfg())["error"] == "first"


def test_error_step_writes_pipeline_failed_audit_with_reason(db_engine: Engine) -> None:
    state: PipelineState = {
        "intake": intake(),
        "injection_matches": ["ignore_previous"],
        "error": "injection_detected: ['ignore_previous']",
    }
    error_step(state, config=cfg(), db_engine=db_engine)
    assert list_actions(db_engine, CALL_ID) == ["pipeline_failed"]
    assert "ignore_previous" in details(db_engine)


def test_error_step_audit_never_holds_transcript_text(db_engine: Engine) -> None:
    state: PipelineState = {
        "intake": intake(),
        "transcription": transcript(),
        "error": "Transcription failed.",
    }
    error_step(state, config=cfg(), db_engine=db_engine)
    assert SSN not in details(db_engine)
    assert "social" not in details(db_engine)


def test_error_step_without_engine_or_intake_writes_no_audit(db_engine: Engine) -> None:
    error_step({"intake": intake(), "error": "x"}, config=cfg())  # no engine
    error_step({"error": "x"}, config=cfg(), db_engine=db_engine)  # no call id
    assert details(db_engine) == ""


def test_unredacted_transcript_not_returned() -> None:
    """REQ-SEC-05: without `redacted`, the returned state holds no raw transcript text."""
    state: PipelineState = {
        "intake": intake(),
        "transcription": transcript(),
        "injection_matches": ["ignore_previous"],
        "error": "injection_detected: ['ignore_previous']",
    }
    out = error_step(state, config=cfg())
    assert SSN not in repr(out)
    assert "social" not in repr(out)
    assert out["transcription"].segments == []
    assert out["transcription"].full_text == ""
    assert out["transcription"].call_id == CALL_ID  # metadata survives for the view
    assert state["transcription"].full_text == RAW  # the input is not mutated


def test_redacted_transcript_is_kept() -> None:
    clean = transcript("my social is [REDACTED_SSN] please")
    state: PipelineState = {
        "intake": intake(),
        "transcription": clean,
        "redacted": True,
        "error": "Report failed.",
    }
    out = error_step(state, config=cfg())
    assert out["transcription"] == clean
    assert out["redacted"] is True


def test_error_step_logs_reason_kind_without_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    error_step({"intake": intake(), "transcription": transcript(), "error": "x"}, config=cfg())
    assert SSN not in caplog.text
    assert "social" not in caplog.text


def test_error_step_accepts_extra_kwargs() -> None:
    out = error_step({"error": "x"}, config=cfg(), llm_factory=None, on_retry=None)
    assert out["status"] == "failed"


# --- S8a: REQ-SEC-05 edge cases ---
def test_sec05_raw_text_only_in_segments_is_blanked() -> None:
    raw = transcript().model_copy(update={"full_text": ""})  # PII lives in segments only
    out = error_step({"intake": intake(), "transcription": raw, "error": "x"}, config=cfg())
    assert SSN not in repr(out)
    assert out["transcription"].segments == []


def test_sec05_mid_failure_raw_transcription_without_redacted_is_blanked() -> None:
    # A node after transcription failed before pii_redact_step set `redacted`.
    state: PipelineState = {
        "intake": intake(),
        "transcription": transcript(),
        "injection_matches": [],
        "error": "PII redaction failed.",
    }
    out = error_step(state, config=cfg())
    assert out["error"] == "PII redaction failed."
    assert "redacted" not in out
    assert out["transcription"].full_text == ""
    assert out["transcription"].segments == []
    assert SSN not in repr(out) and "social" not in repr(out)


def test_sec05_redacted_set_keeps_segments_text() -> None:
    clean = transcript("my social is [REDACTED_SSN] please")
    state: PipelineState = {
        "intake": intake(),
        "transcription": clean,
        "redacted": True,
        "error": "Summary failed.",
    }
    out = error_step(state, config=cfg())
    assert out["transcription"].full_text == "my social is [REDACTED_SSN] please"
    assert [s.text for s in out["transcription"].segments] == ["my social is [REDACTED_SSN] please"]


# --- M5 S2: the failed `call_records` row, best-effort writes, session id ---


def _record(engine: Engine) -> CallRecord:
    with session_scope(engine) as s:
        record = s.scalars(select(CallRecord)).one()
        s.expunge(record)
        return record


def test_unredacted_transcript_not_stored(db_engine: Engine) -> None:
    """REQ-SEC-05: the failed record holds NULL transcript text without redaction."""
    state: PipelineState = {
        "intake": intake(),
        "transcription": transcript(),
        "error": "Redaction failed.",
    }
    error_step(state, config=cfg(), db_engine=db_engine)
    record = _record(db_engine)
    assert record.status == "failed"
    assert record.transcript_text is None
    assert SSN not in (record.report_json or "")
    assert "social" not in (record.report_json or "")


def test_redacted_transcript_is_stored_on_failure(db_engine: Engine) -> None:
    clean = transcript("my social is [REDACTED_SSN] please")
    state: PipelineState = {
        "intake": intake(),
        "transcription": clean,
        "redacted": True,
        "error": "Summary failed.",
    }
    error_step(state, config=cfg(), db_engine=db_engine)
    assert _record(db_engine).transcript_text == "my social is [REDACTED_SSN] please"


def test_error_step_record_has_reason_filename_and_session(db_engine: Engine) -> None:
    state: PipelineState = {
        "intake": failed_intake("Empty file."),
        "audio_input": AudioInput(audio_data=b"", filename="uploads/inbox/call.wav"),
        "session_id": "sess-9",
    }
    error_step(state, config=cfg(), db_engine=db_engine)
    record = _record(db_engine)
    assert (record.audio_filename, record.session_id) == ("call.wav", "sess-9")
    assert json.loads(record.report_json)["error"] == "Empty file."
    with session_scope(db_engine) as s:
        row = s.scalars(select(AuditLogEntry)).one()
    assert (row.action, row.session_id) == ("pipeline_failed", "sess-9")


def test_error_step_without_intake_writes_no_record(db_engine: Engine) -> None:
    error_step({"error": "x"}, config=cfg(), db_engine=db_engine)
    with session_scope(db_engine) as s:
        assert s.scalars(select(CallRecord)).first() is None


def test_error_step_persist_failure_is_best_effort(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError(f"kaboom {SSN}")

    monkeypatch.setattr(report_mod, "persist_report", boom)
    with caplog.at_level(logging.DEBUG):
        out = error_step({"intake": intake(), "error": "x"}, config=cfg(), db_engine=db_engine)
    assert out["status"] == "failed"
    assert list_actions(db_engine, CALL_ID) == ["pipeline_failed"]
    assert "RuntimeError" in caplog.text and SSN not in caplog.text


def test_error_step_report_build_failure_is_best_effort(db_engine: Engine) -> None:
    mismatched = transcript().model_copy(update={"call_id": "other-call"})
    state: PipelineState = {"intake": intake(), "transcription": mismatched, "error": "x"}
    out = error_step(state, config=cfg(), db_engine=db_engine)
    assert out["status"] == "failed"
    assert list_actions(db_engine, CALL_ID) == ["pipeline_failed"]


def test_error_step_audit_failure_never_raises(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AuditLogger, "log", lambda *a, **k: 1 / 0)
    out = error_step({"intake": intake(), "error": "x"}, config=cfg(), db_engine=db_engine)
    assert out["status"] == "failed"


def test_error_step_terminal_line_carries_the_run_id(caplog: pytest.LogCaptureFixture) -> None:
    """REQ-OBS-04 (M6 gate): the failure terminal line names the run; no text (P11)."""
    caplog.set_level(logging.INFO)
    state = {
        "intake": intake(),
        "transcription": transcript(),
        "error": "x",
        "run_id": "0123abcd4567",
    }
    error_step(state, config=cfg())  # type: ignore[arg-type]
    assert "pipeline failed: run_id=0123abcd4567 has_call_id=True" in caplog.text
    assert SSN not in caplog.text
