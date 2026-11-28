"""Append-only audit logger (REQ-SEC-03, P8, P11).

The only write is an insert; nothing here modifies or removes an existing row. ``details``
string values are redacted before they are serialised, so no raw PII reaches the table.
"""

import json
import logging
from typing import Any

from sqlalchemy import Engine, select

from src.database.connection import session_scope
from src.database.models import AuditLogEntry, AuditProtectedError
from src.utils.pii_patterns import find_pii_spans, replace_pii_spans

__all__ = ["AUDIT_ACTIONS", "AuditLogger", "AuditProtectedError", "list_actions"]

logger = logging.getLogger(__name__)

# SPEC §10 audit actions.
AUDIT_ACTIONS = frozenset(
    {
        "pipeline_started",
        "llm_call_made",
        "intake_failed",
        "transcription_completed",
        "cache_hit",
        "low_quality_transcript",
        "summary_completed",
        "qa_completed",
        "rate_limited",
        "cap_reached",
        "injection_detected",
        "pii_redacted",
        "llm_retry",
        "completed",
        "flagged_for_review",
        "pipeline_failed",
    }
)


def _redact(value: Any) -> Any:
    """Redact PII in every string (keys and values) of a JSON-like structure."""
    if isinstance(value, str):
        return replace_pii_spans(value, find_pii_spans(value))
    if isinstance(value, dict):
        return {_redact(str(k)): _redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    return value


class AuditLogger:
    """Appends audit rows through ``session_scope``. There is no change or removal method."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def log(
        self,
        call_id: str,
        action: str,
        user: str = "app",
        details: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> None:
        """Append one timestamped row. Unknown actions raise ``ValueError``."""
        if action not in AUDIT_ACTIONS:
            raise ValueError(f"unknown audit action: {action!r}")
        payload = None if details is None else json.dumps(_redact(details), sort_keys=True)
        with session_scope(self._engine) as session:
            session.add(
                AuditLogEntry(
                    call_id=call_id,
                    session_id=session_id,
                    action=action,
                    user=user,
                    details=payload,
                )
            )
        logger.info("audit action=%s", action)


def list_actions(engine: Engine, call_id: str) -> list[str]:
    """Actions logged for ``call_id`` in timestamp order (read-only)."""
    query = (
        select(AuditLogEntry.action)
        .where(AuditLogEntry.call_id == call_id)
        .order_by(AuditLogEntry.timestamp, AuditLogEntry.id)
    )
    with session_scope(engine) as session:
        return list(session.scalars(query))
