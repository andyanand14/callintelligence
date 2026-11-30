"""Call records and audit rows outlive the process: a new engine on the same file sees them
(REQ-RPT-06, P8; SPEC §13, §15 M5)."""

from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from src.agents.report import compile_report, persist_report
from src.database.connection import clear_caches, get_engine, init_db, session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.security.audit import AuditLogger, list_actions
from tests.unit.test_report import CALL_ID, _state


def test_records_survive_new_engine(tmp_path: Path) -> None:
    db_file = tmp_path / "data" / "calls.db"
    first = get_engine(db_file)
    init_db(first)
    persist_report(compile_report(_state()), first, audio_filename="call.wav", session_id="s-1")
    audit = AuditLogger(first)
    audit.log(CALL_ID, "pipeline_started")
    audit.log(CALL_ID, "completed")

    # "Restart": drop every cached engine and sessionmaker, then open the same file again.
    first.dispose()
    clear_caches()
    second = get_engine(db_file)
    assert second is not first
    init_db(second)  # startup runs it again; must keep existing rows (idempotent)

    with session_scope(second) as session:
        record = session.scalars(select(CallRecord)).one()
        assert record.call_id == CALL_ID
        assert record.status == "completed"
        assert record.session_id == "s-1"
        assert session.scalar(select(func.count()).select_from(AuditLogEntry)) == 2
    assert list_actions(second, CALL_ID) == ["pipeline_started", "completed"]


def test_audit_stays_append_only_after_restart(tmp_path: Path) -> None:
    db_file = tmp_path / "calls.db"
    first = get_engine(db_file)
    init_db(first)
    AuditLogger(first).log(CALL_ID, "pipeline_started")
    first.dispose()
    clear_caches()
    second = get_engine(db_file)
    init_db(second)
    with pytest.raises(DBAPIError), session_scope(second) as session:
        session.query(AuditLogEntry).delete()
    assert list_actions(second, CALL_ID) == ["pipeline_started"]
