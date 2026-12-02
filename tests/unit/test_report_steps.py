"""Terminal nodes `report_step` and `supervisor_step`, best-effort audit, session id (M5 S2).

REQ-SEC-03 (one terminal row per call), REQ-SEC-05, ARC-04/06; P1, P6, P8, P11. Mocks come from
the real Pydantic models; the DB is a per-test SQLite engine; no network.
"""

import json
import logging
from typing import Any

import pytest
from sqlalchemy import Engine, select

import src.agents.report as report_mod
from src.agents.intake import intake_step
from src.agents.report import (
    REPORT_FAILED_ERROR,
    error_step,
    report_step,
    supervisor_step,
)
from src.agents.summarization import summarize_and_qa_step
from src.agents.transcription import injection_check_step, pii_redact_step, transcribe_step
from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph.state import AudioInput, CallReport, ComplianceFlag, PipelineState
from src.security.audit import AuditLogger, list_actions, log_best_effort
from src.utils.config import Config, load_config
from tests.conftest import RecordingFactory, make_wav_bytes
from tests.helpers import CALL_ID, RAW_TEXT, _qa, _state, _transcript, fake_model, patch_model, seg

SSN = "123-45-6789"
TERMINAL = {"completed", "flagged_for_review", "pipeline_failed"}


def _cfg(**env: str) -> Config:
    return load_config({"LLM_PROVIDER": "mock", **env}, dotenv=False)


def _flag(severity: str) -> ComplianceFlag:
    return ComplianceFlag(description="No ID check", severity=severity, timestamp_ref="00:10")  # type: ignore[arg-type]


def _audit(engine: Engine) -> list[AuditLogEntry]:
    with session_scope(engine) as s:
        rows = list(s.scalars(select(AuditLogEntry).order_by(AuditLogEntry.id)))
        s.expunge_all()
        return rows


def _records(engine: Engine) -> list[CallRecord]:
    with session_scope(engine) as s:
        rows = list(s.scalars(select(CallRecord)))
        s.expunge_all()
        return rows


def _terminal_rows(engine: Engine) -> list[str]:
    return [r.action for r in _audit(engine) if r.action in TERMINAL]


# --- report_step ---


def test_report_step_completed_one_terminal_row(db_engine: Engine) -> None:
    out = report_step(_state(), config=_cfg(), db_engine=db_engine)
    assert out["status"] == "completed"
    assert isinstance(out["report"], CallReport)
    assert out["report"].status == "completed"
    assert out["report"].call_id == CALL_ID
    assert _terminal_rows(db_engine) == ["completed"]
    row = _audit(db_engine)[0]
    assert json.loads(row.details or "") == {"flags": 0, "overall": 4.0}
    [record] = _records(db_engine)
    assert (record.call_id, record.status) == (CALL_ID, "completed")


def test_report_step_without_engine_still_builds_report() -> None:
    out = report_step(_state(), config=_cfg())
    assert out["report"].status == "completed"


def test_report_step_without_qa_has_null_overall(db_engine: Engine) -> None:
    state = _state()
    del state["qa_scores"]
    out = report_step(state, config=_cfg(), db_engine=db_engine)
    assert out["report"].qa is None
    assert json.loads(_audit(db_engine)[0].details or "") == {"flags": 0, "overall": None}


def test_report_step_audit_counts_flags(db_engine: Engine) -> None:
    state = _state(qa_scores=_qa(flags=[_flag("high"), _flag("low")]))
    report_step(state, config=_cfg(), db_engine=db_engine)
    assert json.loads(_audit(db_engine)[0].details or "")["flags"] == 2


def test_report_step_error_routes_to_error_step(db_engine: Engine) -> None:
    """A terminal node with an earlier error still writes exactly one terminal row."""
    state = _state(error="earlier failure")
    out = report_step(state, config=_cfg(), db_engine=db_engine)
    assert out["status"] == "failed"
    assert out["error"] == "earlier failure"
    assert "report" not in out
    assert _terminal_rows(db_engine) == ["pipeline_failed"]
    assert [r.status for r in _records(db_engine)] == ["failed"]


# --- supervisor_step ---


def test_supervisor_step_flagged_and_report_built(db_engine: Engine) -> None:
    state = _state(qa_scores=_qa(flags=[_flag("critical"), _flag("critical"), _flag("high")]))
    out = supervisor_step(state, config=_cfg(), db_engine=db_engine)
    assert out["status"] == "flagged_for_review"
    assert out["report"].status == "flagged_for_review"
    assert out["report"].qa is not None  # UJ3b: the report is still produced
    assert _terminal_rows(db_engine) == ["flagged_for_review"]
    assert json.loads(_audit(db_engine)[0].details or "") == {"critical": 2}
    assert _records(db_engine)[0].status == "flagged_for_review"


def test_supervisor_step_error_routes_to_error_step(db_engine: Engine) -> None:
    out = supervisor_step(_state(error="x"), config=_cfg(), db_engine=db_engine)
    assert out["status"] == "failed"
    assert _terminal_rows(db_engine) == ["pipeline_failed"]


def test_supervisor_without_qa_counts_zero_critical(db_engine: Engine) -> None:
    state = _state()
    del state["qa_scores"]
    supervisor_step(state, config=_cfg(), db_engine=db_engine)
    assert json.loads(_audit(db_engine)[0].details or "") == {"critical": 0}


# --- SEC-05 / P11 ---


def test_report_step_stores_only_redacted_text(db_engine: Engine) -> None:
    raw = _transcript(RAW_TEXT)
    state = _state(transcription=raw, redacted=False)
    out = report_step(state, config=_cfg(), db_engine=db_engine)
    assert out["report"].transcription is None
    assert _records(db_engine)[0].transcript_text is None
    dump = json.dumps([r.details for r in _audit(db_engine)]) + (_records(db_engine)[0].report_json)
    assert SSN not in dump


def test_report_step_stores_redacted_transcript(db_engine: Engine) -> None:
    report_step(_state(), config=_cfg(), db_engine=db_engine)
    assert _records(db_engine)[0].transcript_text == _transcript().full_text


def test_report_step_has_no_temp_audio_path(db_engine: Engine) -> None:
    out = report_step(_state(), config=_cfg(), db_engine=db_engine)
    assert out["report"].intake.audio_path is None


# --- best-effort side effects (P6, ADR-017, ADR-020) ---


def _boom(*a: object, **k: object) -> None:
    raise RuntimeError(f"kaboom {SSN}")


@pytest.mark.parametrize("step", [report_step, supervisor_step])
def test_persist_failure_keeps_status_and_one_terminal_row(
    step: Any,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(report_mod, "persist_report", _boom)
    with caplog.at_level(logging.DEBUG):
        out = step(_state(), config=_cfg(), db_engine=db_engine)
    assert out["status"] in {"completed", "flagged_for_review"}
    assert "error" not in out
    assert len(_terminal_rows(db_engine)) == 1
    assert _records(db_engine) == []
    assert "RuntimeError" in caplog.text
    assert SSN not in caplog.text and "kaboom" not in caplog.text


def test_duplicate_call_id_persist_failure_is_best_effort(db_engine: Engine) -> None:
    report_step(_state(), config=_cfg(), db_engine=db_engine)
    out = report_step(_state(), config=_cfg(), db_engine=db_engine)  # IntegrityError inside
    assert out["status"] == "completed"
    assert len(_records(db_engine)) == 1


@pytest.mark.parametrize(
    ("step", "state"),
    [
        (report_step, _state()),
        (supervisor_step, _state()),
        (error_step, {"intake": _state()["intake"], "error": "x"}),
        (intake_step, {"audio_input": AudioInput(audio_data=make_wav_bytes(), filename="a.wav")}),
    ],
    ids=["report", "supervisor", "error", "intake"],
)
def test_audit_failure_never_fails_node(
    step: Any,
    state: PipelineState,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(AuditLogger, "log", _boom)
    with caplog.at_level(logging.DEBUG):
        out = step(state, config=_cfg(), db_engine=db_engine)
    assert "intake" in out
    assert "RuntimeError" in caplog.text
    assert SSN not in caplog.text


def test_report_build_failure_goes_through_error_step(db_engine: Engine) -> None:
    mismatched = _state(summary=_state()["summary"].model_copy(update={"call_id": "other"}))
    out = report_step(mismatched, config=_cfg(), db_engine=db_engine)
    assert out["status"] == "failed"
    assert out["error"] == REPORT_FAILED_ERROR
    assert _terminal_rows(db_engine) == ["pipeline_failed"]


# --- log_best_effort ---


def test_log_best_effort_without_engine_is_a_noop() -> None:
    log_best_effort(None, "c", "completed", None, None)


def test_log_best_effort_unknown_action_is_swallowed(
    db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        log_best_effort(db_engine, "c", "no_such_action", {"a": 1}, None)
    assert "ValueError" in caplog.text
    assert _audit(db_engine) == []


def test_log_best_effort_writes_row_with_session(db_engine: Engine) -> None:
    log_best_effort(db_engine, "c", "completed", {"n": 1}, "sess-1")
    row = _audit(db_engine)[0]
    assert (row.call_id, row.action, row.session_id) == ("c", "completed", "sess-1")


# --- state decisions (ADR-020) ---


def _full_flow(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, llm_factory: RecordingFactory
) -> PipelineState:
    patch_model(monkeypatch, fake_model([seg(f"my ssn is {SSN}", 0, 1), seg("thanks", 1, 2)]))
    cfg = _cfg()
    audio = AudioInput(audio_data=make_wav_bytes(3.0), filename="call.wav")
    state: PipelineState = {"audio_input": audio, "session_id": "sess-7"}
    kw: dict[str, Any] = {"config": cfg, "db_engine": engine, "llm_factory": llm_factory}
    for step in (
        intake_step,
        transcribe_step,
        injection_check_step,
        pii_redact_step,
        summarize_and_qa_step,
        report_step,
    ):
        state = {**state, **step(state, **kw)}
    return state


def test_redacted_is_bool_and_transcription_is_redacted(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, llm_factory: RecordingFactory
) -> None:
    patch_model(monkeypatch, fake_model([seg(f"my ssn is {SSN}", 0, 1)]))
    state: PipelineState = {
        "audio_input": AudioInput(audio_data=make_wav_bytes(3.0), filename="call.wav")
    }
    for step in (intake_step, transcribe_step, injection_check_step):
        state = {**state, **step(state, config=_cfg(), db_engine=db_engine)}
    assert SSN in state["transcription"].full_text
    assert "redacted" not in state
    state = pii_redact_step(state, config=_cfg(), db_engine=db_engine)
    assert state["redacted"] is True
    assert SSN not in repr(state["transcription"])
    assert "[REDACTED_SSN]" in state["transcription"].full_text


def test_session_id_copied_to_audit_rows(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, llm_factory: RecordingFactory
) -> None:
    state = _full_flow(monkeypatch, db_engine, llm_factory)
    assert state["status"] == "completed"
    rows = _audit(db_engine)
    actions = [r.action for r in rows]
    assert actions[0] == "pipeline_started"
    assert {"transcription_completed", "pii_redacted", "summary_completed", "completed"} <= set(
        actions
    )
    assert {r.session_id for r in rows} == {"sess-7"}
    assert _records(db_engine)[0].session_id == "sess-7"
    assert list_actions(db_engine, state["intake"].call_id).count("completed") == 1
    sent = "\n".join(str(m.content) for call in llm_factory.sent for m in call)
    assert SSN not in sent  # P1: the LLM saw the redacted transcript only


@pytest.mark.parametrize(
    ("step", "status"), [(report_step, "completed"), (supervisor_step, "flagged_for_review")]
)
def test_success_terminal_line_carries_the_run_id(
    step: Any, status: str, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-OBS-04 (M6 gate): the success terminal line names the run and call, no text (P11)."""
    with caplog.at_level(logging.INFO, logger="src.agents.report"):
        step(_state(run_id="5566778899aa"), config=_cfg(), db_engine=db_engine)
    assert f"report built: run_id=5566778899aa call_id={CALL_ID} status={status}" in caplog.text
    assert RAW_TEXT not in caplog.text
