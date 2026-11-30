"""Report agent: `compile_report`, PDF and JSON output, `persist_report`, and `error_step`.

`compile_report` is a pure function of the pipeline state (SPEC §6). The transcript goes into
the report only when redaction has run (P11), and the report never carries the temp audio path.
Every dynamic string is XML-escaped before ReportLab parses it as markup (SPEC §17).
`persist_report` writes the first `call_records` rows through `session_scope` (P8).
`report_step` and `supervisor_step` arrive in M5 S2. `error_step` sets `status="failed"` with a
reason, writes the `pipeline_failed` audit row and strips any unredacted transcript text.
"""

import io
import logging
import time
from datetime import UTC, datetime
from pathlib import PurePath
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import Engine

from src.agents.qa_scoring import DIMENSION_WEIGHTS
from src.database.connection import session_scope
from src.database.models import CallRecord
from src.graph.state import CallReport, PipelineState, QAScoreResult
from src.security.audit import AuditLogger
from src.utils.config import Config
from src.utils.pii_patterns import find_pii_spans, replace_pii_spans

logger = logging.getLogger(__name__)

DEFAULT_ERROR = "The call could not be processed."


def _reason(state: PipelineState) -> str:
    """P6 fallback order: `state["error"]`, an injection match, `intake.validation_error`, default.

    Only pattern names are used for an injection, never the matched text (P11).
    """
    if error := state.get("error"):
        return error
    if matches := state.get("injection_matches"):
        return f"injection_detected: {matches}"
    intake = state.get("intake")
    if intake is not None and intake.validation_error:
        return intake.validation_error
    return DEFAULT_ERROR


def error_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Terminal node for any failure: status `failed`, the reason, one `pipeline_failed` row.

    Unless redaction has run (`state["redacted"]`), the transcript text is stripped from the
    returned state (REQ-SEC-05); its metadata (call id, flags, duration) is kept for the view.
    """
    reason = _reason(state)
    out: PipelineState = {**state, "error": reason, "status": "failed"}
    transcription = state.get("transcription")
    if transcription is not None and not state.get("redacted"):
        out["transcription"] = transcription.model_copy(update={"full_text": "", "segments": []})
    intake = state.get("intake")
    if db_engine is not None and intake is not None:
        AuditLogger(db_engine).log(intake.call_id, "pipeline_failed", details={"reason": reason})
    logger.info("pipeline failed: has_call_id=%s", intake is not None)
    return out


def _check_call_ids(state: PipelineState, call_id: str) -> None:
    """Every upstream result must belong to the same call."""
    for name in ("transcription", "summary", "qa_scores"):
        part = state.get(name)
        if part is not None and part.call_id != call_id:  # type: ignore[attr-defined]
            raise ValueError(f"call_id mismatch: {name} does not belong to call {call_id}")


def compile_report(state: PipelineState) -> CallReport:
    """Build the `CallReport` from state (SPEC §6).

    Raises `ValueError` when an upstream result carries a different `call_id`. The transcript is
    included only when `state["redacted"]` is truthy (P11); `intake.audio_path` is cleared.
    `processing_seconds` comes from `state["started_at"]` (`time.monotonic()`), else 0.0.
    """
    intake = state["intake"]
    _check_call_ids(state, intake.call_id)
    started_at = state.get("started_at")  # type: ignore[typeddict-item]  # key added in S2
    seconds = 0.0 if started_at is None else max(time.monotonic() - started_at, 0.0)
    return CallReport(
        call_id=intake.call_id,
        status=state.get("status", "failed"),
        intake=intake.model_copy(update={"audio_path": None}),
        transcription=state.get("transcription") if state.get("redacted") else None,
        summary=state.get("summary"),
        qa=state.get("qa_scores"),
        error=state.get("error"),
        processing_seconds=seconds,
        created_at=datetime.now(UTC),
    )


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    """A paragraph whose text is escaped first, so LLM output renders literally (SPEC §17)."""
    return Paragraph(escape(text), style)


def _qa_table(qa: QAScoreResult, style: ParagraphStyle) -> Table:
    rows = [[_p("Dimension", style), _p("Weight", style), _p("Score", style)]]
    for dim, weight in DIMENSION_WEIGHTS.items():
        label = dim.replace("_", " ").capitalize()
        rows.append(
            [_p(label, style), _p(f"{weight:.2f}", style), _p(str(getattr(qa, dim).score), style)]
        )
    rows.append([_p("Overall", style), _p("", style), _p(f"{qa.overall_score:.2f}", style)])
    table = Table(rows, hAlign="LEFT")
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
    return table


def generate_report_pdf(report: CallReport) -> bytes:
    """Render the report as PDF bytes: text and a table only, no images."""
    styles = getSampleStyleSheet()
    body, h2 = styles["BodyText"], styles["Heading2"]
    story: list[object] = [
        _p("Call Quality Report", styles["Title"]),
        _p(f"Call ID: {report.call_id}", body),
        _p(f"Status: {report.status}", body),
    ]
    if report.error:
        story.append(_p(f"Reason: {report.error}", body))
    if report.summary is not None:
        s = report.summary
        story += [_p("Summary", h2), _p(f"Purpose: {s.call_purpose}", body)]
        story += [_p(f"Resolution: {s.resolution_status.value}", body)]
        story += [_p(f"Sentiment: {s.sentiment_trajectory}", body)]
        story += [_p(f"- {point}", body) for point in s.key_discussion_points]
        story += [
            _p(
                f"Action: {a.description} (owner: {a.owner}, deadline: {a.deadline or 'none'})",
                body,
            )
            for a in s.action_items
        ]
    if report.qa is not None:
        story += [_p("QA scores", h2), _qa_table(report.qa, body), Spacer(1, 8)]
        story.append(_p("Compliance flags", h2))
        if report.qa.compliance_flags:
            story += [
                _p(f"[{f.severity}] {f.timestamp_ref}: {f.description}", body)
                for f in report.qa.compliance_flags
            ]
        else:
            story.append(_p("No compliance issues detected.", body))
    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4, pageCompression=0, title="Call Quality Report").build(
        story
    )
    return buffer.getvalue()


def generate_report_json(report: CallReport) -> str:
    """The report as indented JSON."""
    return report.model_dump_json(indent=2)


def _mask_filename(name: str) -> str:
    """Base name only, with PII placeholders (P1, P11): no path, no email or number."""
    base = PurePath(name.replace("\\", "/")).name
    return replace_pii_spans(base, find_pii_spans(base))


def persist_report(
    report: CallReport,
    engine: Engine,
    *,
    audio_filename: str | None = None,
    session_id: str | None = None,
) -> None:
    """Insert one `call_records` row through `session_scope` (P8).

    `transcript_text` is the redacted text or NULL: `compile_report` only keeps a transcript
    that was redacted (P11). A duplicate `call_id` raises `IntegrityError`.
    """
    record = CallRecord(
        call_id=report.call_id,
        session_id=session_id,
        status=report.status,
        audio_filename=_mask_filename(audio_filename) if audio_filename else None,
        transcript_text=report.transcription.full_text if report.transcription else None,
        summary_json=report.summary.model_dump_json() if report.summary else None,
        qa_scores_json=report.qa.model_dump_json() if report.qa else None,
        report_json=generate_report_json(report),
        trace_id=report.trace_id,
    )
    with session_scope(engine) as session:
        session.add(record)
