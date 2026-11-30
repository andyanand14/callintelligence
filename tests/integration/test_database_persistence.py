"""`persist_report`: the first `call_records` writes (REQ-RPT-01, P8, P11; SPEC §10)."""

import json
from typing import Any

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError

import src.agents.report as report_mod
from src.agents.report import compile_report, generate_report_json, persist_report
from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph.state import CallReport, PipelineState
from src.security.audit import AuditLogger
from tests.unit.test_report import CALL_ID, RAW_TEXT, _intake, _state, _transcript


def _report(**over: Any) -> CallReport:
    return compile_report(_state(**over))


def _row(engine: Engine, call_id: str = CALL_ID) -> CallRecord:
    with session_scope(engine) as s:
        return s.scalars(select(CallRecord).where(CallRecord.call_id == call_id)).one()


def test_mf_4_persist_then_query_by_call_id(db_engine: Engine) -> None:
    report = _report()
    persist_report(report, db_engine, audio_filename="call.wav", session_id="sess-1")
    row = _row(db_engine)
    assert row.status == "completed"
    assert row.session_id == "sess-1"
    assert row.audio_filename == "call.wav"
    assert row.transcript_text == report.transcription.full_text  # type: ignore[union-attr]
    assert json.loads(row.summary_json or "")["call_id"] == CALL_ID
    assert json.loads(row.qa_scores_json or "")["overall_score"] == 4.0
    assert row.report_json == generate_report_json(report)


def test_persist_failed_report_has_null_parts(db_engine: Engine) -> None:
    state: PipelineState = {"intake": _intake(), "status": "failed", "error": "nope"}
    persist_report(compile_report(state), db_engine)
    row = _row(db_engine)
    assert row.status == "failed"
    assert row.transcript_text is None and row.summary_json is None and row.qa_scores_json is None
    assert row.audio_filename is None and row.session_id is None


def test_audit_insert_and_retrieve(db_engine: Engine) -> None:
    AuditLogger(db_engine).log(CALL_ID, "completed", details={"overall": 4.0})
    persist_report(_report(), db_engine)
    with session_scope(db_engine) as s:
        assert s.scalar(select(func.count()).select_from(AuditLogEntry)) == 1
        assert s.scalar(select(func.count()).select_from(CallRecord)) == 1


def test_duplicate_call_id_rejected(db_engine: Engine) -> None:
    persist_report(_report(), db_engine)
    with pytest.raises(IntegrityError):
        persist_report(_report(), db_engine)
    with session_scope(db_engine) as s:
        assert s.scalar(select(func.count()).select_from(CallRecord)) == 1


def test_persisted_row_has_no_planted_pii(db_engine: Engine) -> None:
    raw = _transcript(RAW_TEXT)
    report = compile_report(_state(transcription=raw, redacted=False))
    persist_report(report, db_engine, audio_filename="jane.doe@example.com-123-45-6789.wav")
    row = _row(db_engine)
    assert row.transcript_text is None
    blob = " ".join(str(v) for v in (row.audio_filename, row.report_json, row.summary_json))
    assert "123-45-6789" not in blob and "jane.doe@example.com" not in blob
    assert "/private/tmp" not in blob


def test_persist_filename_is_basename_only(db_engine: Engine) -> None:
    persist_report(_report(), db_engine, audio_filename="/srv/uploads/audio/call.wav")
    assert _row(db_engine).audio_filename == "call.wav"


def test_persist_uses_session_scope(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Engine] = []
    real = report_mod.session_scope

    def spy(engine: Engine) -> Any:
        seen.append(engine)
        return real(engine)

    monkeypatch.setattr(report_mod, "session_scope", spy)
    persist_report(_report(), db_engine)
    assert seen == [db_engine]
