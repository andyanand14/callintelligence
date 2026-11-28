"""SQLAlchemy models and schema (SPEC §10, REQ-RPT-01)."""

from datetime import timedelta

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import IntegrityError

from src.database.connection import session_scope
from src.database.models import AuditLogEntry, Base, CallRecord, TranscriptionCache


def _unique_columns(engine: Engine, table: str) -> set[tuple[str, ...]]:
    insp = inspect(engine)
    found = {tuple(u["column_names"]) for u in insp.get_unique_constraints(table)}
    found |= {tuple(i["column_names"]) for i in insp.get_indexes(table) if i["unique"]}
    return found


def test_three_tables_and_unique_indexes(db_engine: Engine) -> None:
    insp = inspect(db_engine)
    assert set(insp.get_table_names()) == {"call_records", "audit_log", "transcription_cache"}
    assert ("call_id",) in _unique_columns(db_engine, "call_records")
    assert ("audio_hash",) in _unique_columns(db_engine, "transcription_cache")
    audit_indexed = {tuple(i["column_names"]) for i in insp.get_indexes("audit_log")}
    assert {("call_id",), ("timestamp",)} <= audit_indexed


def test_section_10_columns(db_engine: Engine) -> None:
    insp = inspect(db_engine)

    def cols(table: str) -> set[str]:
        return {c["name"] for c in insp.get_columns(table)}

    identity = {"id", "call_id", "session_id", "status", "audio_filename"}
    payload = {"transcript_text", "summary_json", "qa_scores_json", "report_json"}
    assert cols("call_records") == identity | payload | {"processed_at", "trace_id"}
    assert cols("audit_log") == {"id", "call_id", "session_id", "action", "user"} | {
        "timestamp",
        "details",
    }
    assert cols("transcription_cache") == {"id", "audio_hash", "transcription_json", "created_at"}
    nullable = {c["name"]: c["nullable"] for c in insp.get_columns("call_records")}
    assert nullable["session_id"] is True


def test_call_id_unique_enforced(db_engine: Engine) -> None:
    with session_scope(db_engine) as s:
        s.add(CallRecord(call_id="c1", status="completed"))
    with pytest.raises(IntegrityError), session_scope(db_engine) as s:
        s.add(CallRecord(call_id="c1", status="failed"))


def test_audio_hash_unique_enforced(db_engine: Engine) -> None:
    with session_scope(db_engine) as s:
        s.add(TranscriptionCache(audio_hash="h", transcription_json="{}"))
    with pytest.raises(IntegrityError), session_scope(db_engine) as s:
        s.add(TranscriptionCache(audio_hash="h", transcription_json="{}"))


def test_timestamps_default_to_timezone_aware_utc(db_engine: Engine) -> None:
    with session_scope(db_engine) as s:
        s.add(AuditLogEntry(call_id="c", action="pipeline_started"))
        s.add(TranscriptionCache(audio_hash="h", transcription_json="{}"))
    with session_scope(db_engine) as s:
        entry = s.scalars(select(AuditLogEntry)).one()
        cache = s.scalars(select(TranscriptionCache)).one()
        assert entry.user == "app"
        assert entry.timestamp.tzinfo is not None
        assert entry.timestamp.utcoffset() == timedelta(0)
        assert cache.created_at.utcoffset() == timedelta(0)


def test_metadata_has_exactly_the_three_tables() -> None:
    assert set(Base.metadata.tables) == {"call_records", "audit_log", "transcription_cache"}


def test_utc_datetime_type_conversions() -> None:
    from datetime import UTC, datetime, timezone

    from src.database.models import UTCDateTime

    t = UTCDateTime()
    assert t.process_bind_param(None, None) is None  # type: ignore[arg-type]
    assert t.process_result_value(None, None) is None  # type: ignore[arg-type]
    naive = datetime(2026, 1, 1, 12)
    assert t.process_bind_param(naive, None) == naive  # type: ignore[arg-type]  # naive = UTC
    plus2 = datetime(2026, 1, 1, 14, tzinfo=timezone(timedelta(hours=2)))
    assert t.process_bind_param(plus2, None) == naive  # type: ignore[arg-type]
    assert t.process_result_value(naive, None).tzinfo is UTC  # type: ignore[arg-type,union-attr]
