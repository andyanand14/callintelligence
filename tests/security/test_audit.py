"""Append-only audit logger (REQ-SEC-03, P8, P11)."""

import ast
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete, select, update
from sqlalchemy.exc import SQLAlchemyError

from src.database.connection import session_scope
from src.database.models import AuditLogEntry
from src.security import audit
from src.security.audit import (
    AUDIT_ACTIONS,
    AuditLogger,
    AuditProtectedError,
    list_actions,
    log_best_effort,
)

AUDIT_SOURCE = Path(audit.__file__)


def _rows(engine: Engine) -> list[AuditLogEntry]:
    with session_scope(engine) as s:
        rows = list(s.scalars(select(AuditLogEntry).order_by(AuditLogEntry.id)))
        s.expunge_all()
    return rows


def test_audit_actions_match_section_10() -> None:
    assert AUDIT_ACTIONS == frozenset(
        {
            "pipeline_started", "llm_call_made", "intake_failed", "transcription_completed",
            "cache_hit", "low_quality_transcript", "summary_completed", "qa_completed",
            "rate_limited", "cap_reached", "injection_detected", "pii_redacted",
            "llm_retry", "completed", "flagged_for_review", "pipeline_failed",
        }
    )  # fmt: skip


def test_log_appends_timestamped_row(db_engine: Engine) -> None:
    before = datetime.now(UTC) - timedelta(seconds=5)
    AuditLogger(db_engine).log("call-1", "pipeline_started")
    (row,) = _rows(db_engine)
    assert (row.call_id, row.action, row.user) == ("call-1", "pipeline_started", "app")
    assert row.details is None and row.session_id is None
    assert before <= row.timestamp.replace(tzinfo=row.timestamp.tzinfo or UTC) <= datetime.now(UTC)
    assert row.timestamp.utcoffset() == timedelta(0)


def test_log_serialises_details_sorted(db_engine: Engine) -> None:
    AuditLogger(db_engine).log("c", "pii_redacted", user="svc", details={"b": 2, "a": {"z": 1}})
    (row,) = _rows(db_engine)
    assert row.user == "svc"
    assert row.details == '{"a": {"z": 1}, "b": 2}'


def test_unknown_action_rejected(db_engine: Engine) -> None:
    with pytest.raises(ValueError, match="unknown audit action"):
        AuditLogger(db_engine).log("c", "made_up")
    assert _rows(db_engine) == []


def test_details_pii_redacted(db_engine: Engine) -> None:
    ssn, email = "123-45-6789", "jane.doe@example.com"
    AuditLogger(db_engine).log(
        "c",
        "pii_redacted",
        details={"note": f"ssn {ssn}", "nested": {"mail": [email, 3]}, "count": 2, "ok": None},
    )
    (row,) = _rows(db_engine)
    assert ssn not in row.details and email not in row.details
    data = json.loads(row.details)
    assert "[REDACTED_SSN]" in data["note"]
    assert data["nested"]["mail"] == ["[REDACTED_EMAIL]", 3]
    assert data["count"] == 2 and data["ok"] is None


def test_details_dict_keys_are_redacted_too(db_engine: Engine) -> None:
    AuditLogger(db_engine).log("c", "pii_redacted", details={"jane@example.com": 1})
    (row,) = _rows(db_engine)
    assert "jane@example.com" not in row.details


def test_session_id_stored(db_engine: Engine) -> None:
    AuditLogger(db_engine).log("c", "completed", session_id="abc123")
    assert _rows(db_engine)[0].session_id == "abc123"


def test_list_actions_in_timestamp_order(db_engine: Engine) -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    with session_scope(db_engine) as s:
        # Inserted out of order: timestamp order must win over insertion order.
        s.add(AuditLogEntry(call_id="c", action="completed", timestamp=base + timedelta(hours=2)))
        s.add(AuditLogEntry(call_id="other", action="intake_failed", timestamp=base))
        s.add(AuditLogEntry(call_id="c", action="pipeline_started", timestamp=base))
    assert list_actions(db_engine, "c") == ["pipeline_started", "completed"]
    assert list_actions(db_engine, "none") == []


def test_audit_rows_cannot_be_updated_or_deleted(db_engine: Engine) -> None:
    AuditLogger(db_engine).log("c", "pipeline_started")
    with pytest.raises(AuditProtectedError), session_scope(db_engine) as s:
        s.scalars(select(AuditLogEntry)).one().action = "completed"
    with pytest.raises(AuditProtectedError), session_scope(db_engine) as s:
        s.delete(s.scalars(select(AuditLogEntry)).one())
    assert [r.action for r in _rows(db_engine)] == ["pipeline_started"]


def test_audit_protected_error_is_not_a_sqlalchemy_error() -> None:
    assert not issubclass(AuditProtectedError, SQLAlchemyError)


def test_bulk_update_and_delete_of_other_tables_unaffected(db_engine: Engine) -> None:
    # The guard is on AuditLogEntry only; the listener must not block other models.
    from src.database.models import CallRecord

    with session_scope(db_engine) as s:
        s.add(CallRecord(call_id="c", status="a"))
    with session_scope(db_engine) as s:
        s.execute(update(CallRecord).values(status="b"))
    with session_scope(db_engine) as s:
        assert s.scalars(select(CallRecord.status)).all() == ["b"]
        s.execute(delete(CallRecord))
    with session_scope(db_engine) as s:
        assert s.scalars(select(CallRecord)).all() == []


def _audit_tree() -> ast.Module:
    return ast.parse(AUDIT_SOURCE.read_text())


def test_audit_module_has_no_update_or_delete_path() -> None:
    forbidden = {"update", "delete", "merge", "execute", "exec_driver_sql", "text", "truncate"}
    tree = _audit_tree()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.Import):
            names |= {a.name.split(".")[-1] for a in node.names}
    assert not (names & forbidden), names & forbidden
    source = AUDIT_SOURCE.read_text().lower()
    for word in ("update(", "delete(", "merge(", "drop table", "truncate"):
        assert word not in source


def test_audit_scanner_detects_planted_update() -> None:
    planted = ast.parse("from sqlalchemy import update\nupdate(Table)")
    names = {n.id for n in ast.walk(planted) if isinstance(n, ast.Name)}
    assert "update" in names


# --- S8a: DB-level append-only guard (SQLite triggers; P8) ---
def test_db_trigger_blocks_core_update(db_engine: Engine) -> None:
    from sqlalchemy.exc import IntegrityError

    AuditLogger(db_engine).log("c", "pipeline_started")
    with pytest.raises(IntegrityError, match="audit_log is append-only"):
        with db_engine.begin() as conn:  # Core, so the ORM listener is not involved
            conn.execute(update(AuditLogEntry).values(action="completed"))
    assert [r.action for r in _rows(db_engine)] == ["pipeline_started"]


def test_db_trigger_blocks_orm_session_execute_update(db_engine: Engine) -> None:
    from sqlalchemy.exc import IntegrityError

    AuditLogger(db_engine).log("c", "pipeline_started")
    with pytest.raises((IntegrityError, AuditProtectedError)), session_scope(db_engine) as s:
        s.execute(update(AuditLogEntry).values(action="completed"))
    assert [r.action for r in _rows(db_engine)] == ["pipeline_started"]


def test_db_trigger_blocks_raw_delete_and_rows_remain(db_engine: Engine) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    AuditLogger(db_engine).log("c", "pipeline_started")
    AuditLogger(db_engine).log("c", "completed")
    with pytest.raises(IntegrityError, match="audit_log is append-only"):
        with db_engine.begin() as conn:
            conn.execute(text("DELETE FROM audit_log"))
    assert [r.action for r in _rows(db_engine)] == ["pipeline_started", "completed"]


def test_db_triggers_exist_and_init_db_is_idempotent(db_engine: Engine) -> None:
    from sqlalchemy import text

    from src.database.connection import init_db

    init_db(db_engine)
    init_db(db_engine)
    with db_engine.connect() as conn:
        names = set(
            conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).scalars()
        )
    assert {"audit_log_no_update", "audit_log_no_delete"} <= names


# --- S8c: INSERT OR REPLACE would delete-then-insert without firing the DELETE trigger ---
def test_db_trigger_blocks_insert_or_replace_and_row_unchanged(db_engine: Engine) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    AuditLogger(db_engine).log("c", "pipeline_started")
    original = _rows(db_engine)[0]
    with pytest.raises(IntegrityError, match="audit_log is append-only"):
        with db_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT OR REPLACE INTO audit_log (id, call_id, action, user, timestamp) "
                    "VALUES (:id, 'forged', 'completed', 'app', '2026-01-01 00:00:00')"
                ),
                {"id": original.id},
            )
    [after] = _rows(db_engine)
    assert (after.id, after.call_id, after.action) == (original.id, "c", "pipeline_started")
    assert after.timestamp == original.timestamp


def test_db_no_replace_trigger_allows_a_normal_insert(db_engine: Engine) -> None:
    from sqlalchemy import text

    AuditLogger(db_engine).log("c", "pipeline_started")
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_log (call_id, action, user, timestamp) "
                "VALUES ('c', 'completed', 'app', '2026-01-01 00:00:00')"
            )
        )
    with db_engine.connect() as conn:
        names = set(
            conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).scalars()
        )
    assert "audit_log_no_replace" in names
    assert [r.action for r in _rows(db_engine)] == ["pipeline_started", "completed"]


def test_log_best_effort_failure_logs_exact_line_and_does_not_raise(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("secret detail 123-45-6789")

    monkeypatch.setattr(audit, "session_scope", boom)
    caplog.set_level(logging.WARNING, logger="src.security.audit")
    log_best_effort(db_engine, "call-1", "qa_completed")  # must not raise
    messages = [r.getMessage() for r in caplog.records]
    assert messages == ["audit write failed: action=qa_completed error=RuntimeError"]
    assert "123-45-6789" not in caplog.text  # class name only (P11)
