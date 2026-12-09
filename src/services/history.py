"""History read service: the past-calls table and one call's detail (REQ-UI-02, REQ-SEC-06).

Read-only. Rows come from ``report_json`` and the redacted ``transcript_text``, so no raw
transcript is ever read (P11); text is passed through the PII patterns again as defence in
depth. The viewer filter is applied in the query, never in the UI (SPEC §6).
"""

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Engine, or_, select
from sqlalchemy.orm import InstrumentedAttribute

from src.agents.report import generate_report_json, generate_report_pdf
from src.database.connection import session_scope
from src.database.models import CallRecord
from src.graph.state import CallReport
from src.utils.config import Config
from src.utils.formatters import format_qa, format_summary, format_transcript
from src.utils.pii_patterns import mask_pii
from src.utils.temp_files import cleanup_rolling, default_temp_dir, write_temp

logger = logging.getLogger(__name__)

SPACE_ENV = "space"
_NONE = "-"
HISTORY_HEADERS = ["Time", "File", "Status", "Score (/5)", "Flags"]
SPACE_BANNER = (
    "Demo storage resets on restart. The six pre-loaded sample rows use canned demo answers"
    " (mock LLM), not a live analysis; analyse a sample yourself for a real result. You see"
    " only the calls analysed in this browser session plus the six samples; reloading the page"
    " starts a new session."
)
_EMPTY_DETAIL: tuple[str, str, str, str | None, str | None] = ("", "", "", None, None)
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S UTC"


@dataclass(frozen=True)
class CallDetail:
    """One call as shown in the History detail view (SPEC §5)."""

    call_id: str
    status: str
    transcript_text: str
    summary_md: str | None
    qa_md: str | None
    pdf_path: str | None = None
    json_path: str | None = None


def viewer_filter(
    column: InstrumentedAttribute[str | None], session_id: str | None, app_env: str
) -> list[ColumnElement[bool]]:
    """WHERE clauses for the viewer (REQ-SEC-06); empty outside a Space.

    On a Space a viewer sees seeded rows (NULL session) plus their own; no session sees
    seeded rows only. Shared by History and Observability so both use one definition.
    """
    if app_env != SPACE_ENV:
        return []
    if session_id is None:
        return [column.is_(None)]
    return [or_(column.is_(None), column == session_id)]


def _parse(report_json: str | None) -> CallReport | None:
    """The stored report, or None when missing or unreadable (a bad row never breaks History)."""
    if not report_json:
        return None
    try:
        return CallReport.model_validate_json(report_json)
    except ValueError:
        logger.warning("stored report could not be parsed")
        return None


def list_calls(engine: Engine, session_id: str | None, *, config: Config) -> list[list[Any]]:
    """Rows ``[time, filename, status, overall, flags, call_id]``, newest first, for this viewer.

    ``call_id`` is last so the UI can show the five SPEC §12.2 columns and still open the detail.
    """
    stmt = (
        select(CallRecord)
        .where(*viewer_filter(CallRecord.session_id, session_id, config.app_env))
        .order_by(CallRecord.processed_at.desc(), CallRecord.id.desc())
    )
    rows: list[list[Any]] = []
    with session_scope(engine) as session:
        for record in session.scalars(stmt):
            report = _parse(record.report_json)
            qa = report.qa if report else None
            rows.append(
                [
                    record.processed_at.strftime(_TIME_FORMAT),
                    mask_pii(record.audio_filename) if record.audio_filename else _NONE,
                    record.status,
                    f"{qa.overall_score:.2f}" if qa else _NONE,
                    len(qa.compliance_flags) if qa else 0,
                    record.call_id,
                ]
            )
    return rows


def _downloads(report: CallReport, config: Config) -> tuple[str | None, str | None]:
    """Regenerate the PDF and JSON from the stored report into the app temp dir (P10).

    A failed render or write is logged by class name only (P11) and costs only the downloads.
    """
    try:
        pdf = write_temp(generate_report_pdf(report), f"_call_{report.call_id}.pdf")
        js = write_temp(
            generate_report_json(report).encode("utf-8"), f"_call_{report.call_id}.json"
        )
    except Exception as exc:  # noqa: BLE001 - the detail view must still open
        logger.warning("history downloads failed: %s", type(exc).__name__)
        return None, None
    # The grace period keeps a burst of row clicks from evicting another visitor's upload (F5).
    cleanup_rolling(
        default_temp_dir(), config.temp_file_max, min_age_seconds=config.temp_file_grace_seconds
    )
    return str(pdf), str(js)


def get_call_detail(
    engine: Engine, call_id: str, session_id: str | None, *, config: Config
) -> CallDetail | None:
    """The call's detail, or None when it does not exist or is hidden from this viewer."""
    stmt = select(CallRecord).where(
        CallRecord.call_id == call_id,
        *viewer_filter(CallRecord.session_id, session_id, config.app_env),
    )
    with session_scope(engine) as session:
        record = session.scalars(stmt).first()
        if record is None:
            return None
        status, transcript = record.status, record.transcript_text or ""
        report = _parse(record.report_json)
    summary = report.summary if report else None
    qa = report.qa if report else None
    if report is not None and report.transcription and report.transcription.segments:
        # The stored segments are the redacted ones (P1); show them speaker-labelled like Analyze.
        transcript = format_transcript(report.transcription.segments)
    pdf_path = json_path = None
    if report is not None and status != "failed":
        pdf_path, json_path = _downloads(report, config)
    failed_md = None
    if status == "failed" and report is not None and report.error:
        # The stored error is already a fixed message (P6, P11); masked again for safety.
        failed_md = f"❌ **Failed:** {report.error}"
    return CallDetail(
        call_id=call_id,
        status=status,
        transcript_text=mask_pii(transcript),
        summary_md=mask_pii(format_summary(summary))
        if summary
        else mask_pii(failed_md or "") or None,
        qa_md=mask_pii(format_qa(qa)) if qa else None,
        pdf_path=pdf_path,
        json_path=json_path,
    )


def banner_for(config: Config) -> str:
    """The Space storage banner (SPEC §12.2); empty elsewhere."""
    return SPACE_BANNER if config.app_env == SPACE_ENV else ""


def history_refresh(
    engine: Engine, session_id: str | None, *, config: Config
) -> tuple[list[list[Any]], list[list[Any]]]:
    """``(table, rows)``: the five shown columns, and the full rows kept for row selection."""
    rows = list_calls(engine, session_id, config=config)
    return [row[: len(HISTORY_HEADERS)] for row in rows], rows


def _match(rows: list[list[Any]], row_value: list[Any] | None) -> int | None:
    """Index of the stored row whose shown columns equal ``row_value`` (compared as text)."""
    if not row_value:
        return None
    wanted = [str(v) for v in row_value]
    for i, row in enumerate(rows):
        if [str(v) for v in row[: len(HISTORY_HEADERS)]] == wanted:
            return i
    return None


def open_call(
    engine: Engine,
    rows: list[list[Any]],
    index: int,
    session_id: str | None,
    *,
    config: Config,
    row_value: list[Any] | None = None,
) -> tuple[str, str, str, str | None, str | None]:
    """Detail for the selected row: ``(transcript, summary, qa, pdf, json)``.

    The shown ``row_value`` picks the row (a sorted table can shift the event index); the
    index is the fallback. A bad index or a call hidden from this viewer gives empty values.
    """
    matched = _match(rows, row_value)
    index = matched if matched is not None else index
    if not 0 <= index < len(rows):
        return _EMPTY_DETAIL
    detail = get_call_detail(engine, rows[index][-1], session_id, config=config)
    if detail is None:
        return _EMPTY_DETAIL
    return (
        detail.transcript_text,
        detail.summary_md or "",
        detail.qa_md or "",
        detail.pdf_path,
        detail.json_path,
    )
