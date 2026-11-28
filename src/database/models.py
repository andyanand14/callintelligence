"""SQLAlchemy 2.x models for the three SPEC §10 tables (REQ-RPT-01).

``AuditLogEntry`` is append-only (P8): an ORM listener rejects any update or delete of an
existing row, on top of the audit module having no code path that does either.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Dialect, Index, Integer, String, Text, TypeDecorator, event
from sqlalchemy.orm import DeclarativeBase, Mapped, Mapper, mapped_column


class AuditProtectedError(RuntimeError):
    """An audit row was about to be updated or deleted (P8)."""


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes; SQLite stores naive values, so UTC is restored on read."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base for every table."""


class CallRecord(Base):
    """One analysed call (used from M5). ``transcript_text`` is redacted text only."""

    __tablename__ = "call_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    call_id: Mapped[str] = mapped_column(String(64), unique=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32))
    audio_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    qa_scores_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AuditLogEntry(Base):
    """One append-only audit event. ``details`` is JSON text with no raw PII (SEC-03)."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_call_id", "call_id"),
        Index("ix_audit_log_timestamp", "timestamp"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    call_id: Mapped[str] = mapped_column(String(64))
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    user: Mapped[str] = mapped_column(String(64), default="app")
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)


class TranscriptionCache(Base):
    """Cache keyed by audio SHA-256. ``transcription_json`` holds redacted text only."""

    __tablename__ = "transcription_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    audio_hash: Mapped[str] = mapped_column(String(64), unique=True)
    transcription_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


def _reject_change(mapper: Mapper[Any], connection: Any, target: Any) -> None:
    raise AuditProtectedError("audit_log rows are append-only: update and delete are not allowed")


event.listen(AuditLogEntry, "before_update", _reject_change)
event.listen(AuditLogEntry, "before_delete", _reject_change)
