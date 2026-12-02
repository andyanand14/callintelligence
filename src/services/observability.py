"""Observability read service: metrics, recent audit events, LangSmith status (REQ-OBS-01..03).

Everything is computed in one ``session_scope`` (P8) with the same viewer filter as History
(REQ-SEC-06). Output is PII-free: audit details are redacted at write and again here (P11).
"""

import logging
from typing import Any

from sqlalchemy import Engine, func, select

from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph.state import QAScoreResult
from src.services.history import viewer_filter
from src.utils.config import Config
from src.utils.pii_patterns import find_pii_spans, replace_pii_spans

logger = logging.getLogger(__name__)

RECENT_EVENTS = 20
_NA = "n/a"
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _safe(text: str) -> str:
    """Redact PII patterns again on the way out (P1, P11)."""
    return replace_pii_spans(text, find_pii_spans(text))


def _qa(raw: str | None) -> QAScoreResult | None:
    """The stored QA result, or None when missing or unreadable."""
    if not raw:
        return None
    try:
        return QAScoreResult.model_validate_json(raw)
    except ValueError:
        logger.warning("stored QA scores could not be parsed")
        return None


def _langsmith_md(config: Config) -> str:
    if not config.langchain_tracing_v2:
        return "LangSmith tracing: disabled"
    link = f"{config.langsmith_ui_url.rstrip('/')}/projects"
    return f"LangSmith tracing: enabled — project [`{config.langchain_project}`]({link})"


def get_observability_dashboard(
    engine: Engine, session_id: str | None, *, config: Config
) -> tuple[str, str, list[list[Any]]]:
    """``(metrics_md, langsmith_md, rows)`` for this viewer; rows are the 20 newest events."""
    call_scope = viewer_filter(CallRecord.session_id, session_id, config.app_env)
    audit_scope = viewer_filter(AuditLogEntry.session_id, session_id, config.app_env)
    with session_scope(engine) as session:
        calls = session.execute(
            select(CallRecord.status, CallRecord.qa_scores_json).where(*call_scope)
        ).all()
        audit_total = session.scalar(
            select(func.count()).select_from(AuditLogEntry).where(*audit_scope)
        )
        events = session.scalars(
            select(AuditLogEntry)
            .where(*audit_scope)
            .order_by(AuditLogEntry.timestamp.desc(), AuditLogEntry.id.desc())
            .limit(RECENT_EVENTS)
        ).all()
        rows = [
            [e.timestamp.strftime(_TIME_FORMAT), e.call_id, e.action, _safe(e.details or "")]
            for e in events
        ]

    completed = sum(status == "completed" for status, _ in calls)
    flagged = sum(status == "flagged_for_review" for status, _ in calls)
    failed = sum(status == "failed" for status, _ in calls)
    qas = [(status, _qa(raw)) for status, raw in calls]
    scores = [qa.overall_score for status, qa in qas if status == "completed" and qa]
    flag_total = sum(len(qa.compliance_flags) for _, qa in qas if qa)
    rate = f"{(completed + flagged) / len(calls) * 100:.1f}%" if calls else _NA
    average = f"{sum(scores) / len(scores):.2f}" if scores else _NA
    metrics_md = "\n".join(
        [
            f"- **Total calls:** {len(calls)}",
            f"- **Completed:** {completed}",
            f"- **Failed:** {failed}",
            f"- **Flagged for review:** {flagged}",
            f"- **Success rate:** {rate}",
            f"- **Average QA score (completed):** {average}",
            f"- **Compliance flags:** {flag_total}",
            f"- **Audit events:** {audit_total}",
        ]
    )
    return metrics_md, _langsmith_md(config), rows
