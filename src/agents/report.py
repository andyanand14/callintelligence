"""Report agent: `compile_report`, PDF and JSON output, `persist_report`, and `error_step`.

`compile_report` is a pure function of the pipeline state (SPEC §6). The transcript goes into
the report only when redaction has run (P11), and the report never carries the temp audio
path or the audio hash.
Every dynamic string is XML-escaped before ReportLab parses it as markup (SPEC §17).
`persist_report` writes the first `call_records` rows through `session_scope` (P8).
`report_step` and `supervisor_step` are the success terminals and `error_step` the failure one:
each writes exactly one terminal audit row (`completed`, `flagged_for_review` or
`pipeline_failed`) and one `call_records` row, both best-effort (ADR-017, ADR-020). A lost audit
or persist write is logged by exception class name and never changes the call's outcome.
`error_step` also strips any unredacted transcript text (REQ-SEC-05).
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
from src.graph.state import CallReport, CallStatus, PipelineState, QAScoreResult
from src.security.audit import log_best_effort
from src.security.pii_redactor import count_placeholders
from src.utils.config import Config
from src.utils.pii_patterns import find_pii_spans, mask_pii, replace_pii_spans

logger = logging.getLogger(__name__)

DEFAULT_ERROR = "The call could not be processed."
REPORT_FAILED_ERROR = "The report could not be built."


def _reason(state: PipelineState) -> str:
    """P6 fallback order, exactly three steps: `state["error"]`, `intake.validation_error`, default.

    An injection match arrives as `state["error"]` (set by `injection_check_step`, pattern
    names only, never the matched text: P11).
    """
    if error := state.get("error"):
        return error
    intake = state.get("intake")
    if intake is not None and intake.validation_error:
        return intake.validation_error
    return DEFAULT_ERROR


def _persist_best_effort(state: PipelineState, db_engine: Engine | None) -> CallReport | None:
    """Build the report and store one `call_records` row; never raises (class name logged).

    Returns the report, or None when it could not be built. A persist failure (locked DB,
    duplicate call id) still returns the report: the call's outcome does not depend on it.
    """
    try:
        report = compile_report(state)
    except Exception as exc:  # noqa: BLE001 - per-node isolation (P6); class name only (P11)
        logger.error("report build failed: %s", type(exc).__name__)
        return None
    if db_engine is not None:
        audio = state.get("audio_input")
        try:
            persist_report(
                report,
                db_engine,
                audio_filename=audio.filename if audio is not None else None,
                session_id=state.get("session_id"),
            )
        except Exception as exc:  # noqa: BLE001 - best-effort persist; class name only (P11)
            logger.warning("report persist failed: %s", type(exc).__name__)
    return report


def error_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Terminal node for any failure: status `failed`, the reason, one `pipeline_failed` row.

    Unless redaction has run (`state["redacted"]`), the transcript text is stripped from the
    returned state and from the stored record (REQ-SEC-05); its metadata (call id, flags,
    duration) is kept for the view. A failed `call_records` row is written when an intake exists.
    """
    reason = _reason(state)
    out: PipelineState = {**state, "error": reason, "status": "failed"}
    transcription = state.get("transcription")
    if transcription is not None and not state.get("redacted"):
        out["transcription"] = transcription.model_copy(update={"full_text": "", "segments": []})
    intake = state.get("intake")
    if intake is not None:
        _persist_best_effort(out, db_engine)
        log_best_effort(
            db_engine,
            intake.call_id,
            "pipeline_failed",
            {"reason": reason},
            state.get("session_id"),
        )
    logger.info(
        "pipeline failed: run_id=%s has_call_id=%s", state.get("run_id", "-"), intake is not None
    )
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
    included only when `state["redacted"]` is truthy (P11); `intake.audio_path` and
    `intake.audio_hash` are cleared.
    `processing_seconds` comes from `state["started_at"]` (`time.monotonic()`), else 0.0.
    """
    intake = state["intake"]
    _check_call_ids(state, intake.call_id)
    started_at = state.get("started_at")
    seconds = 0.0 if started_at is None else max(time.monotonic() - started_at, 0.0)
    audio = state.get("audio_input")
    transcript = state.get("transcription") if state.get("redacted") else None
    return CallReport(
        pii_redacted=count_placeholders(transcript.full_text) if transcript else {},
        caller_id=_masked(audio.caller_id if audio else None),
        department=_masked(audio.department if audio else None),
        call_id=intake.call_id,
        status=state.get("status", "failed"),
        intake=intake.model_copy(update={"audio_path": None, "audio_hash": None}),
        transcription=transcript,
        summary=state.get("summary"),
        qa=state.get("qa_scores"),
        error=state.get("error"),
        processing_seconds=seconds,
        created_at=datetime.now(UTC),
    )


def _masked(value: str | None) -> str | None:
    """PII-masked metadata (P11), or None when the field was not given."""
    return mask_pii(value) if value else None


def _header_lines(report: CallReport) -> list[str]:
    """Caller, department and duration lines for the fields that are known (never the file name)."""
    lines = [
        f"{label}: {value}"
        for label, value in (
            ("Caller ID", report.caller_id),
            ("Department", report.department),
        )
        if value
    ]
    if report.intake.properties is not None:
        total = int(report.intake.properties.duration_seconds)
        lines.append(f"Duration: {total // 60:02d}:{total % 60:02d}")
    return lines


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
        _p(f"Analyzed: {report.created_at:%Y-%m-%d %H:%M} UTC", body),
        _p(f"Processing time: {report.processing_seconds:.1f} s", body),
        *(_p(line, body) for line in _header_lines(report)),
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


def _finalise(
    state: PipelineState,
    status: CallStatus,
    action: str,
    *,
    config: Config,
    db_engine: Engine | None,
) -> PipelineState:
    """Shared success terminal: set `status`, build and store the report, write one audit row.

    An earlier error goes through `error_step`, so every terminal node writes exactly one
    terminal row. If the report cannot be built, the call fails through `error_step` instead,
    which writes the one terminal row. A lost persist or audit write never changes the status.
    """
    if state.get("error"):
        return error_step(state, config=config, db_engine=db_engine)
    out: PipelineState = {**state, "status": status}
    report = _persist_best_effort(out, db_engine)
    if report is None:
        return error_step(
            {**state, "error": REPORT_FAILED_ERROR}, config=config, db_engine=db_engine
        )
    out["report"] = report
    flags = report.qa.compliance_flags if report.qa else []
    if status == "completed":
        details: dict[str, object] = {
            "overall": report.qa.overall_score if report.qa else None,
            "flags": len(flags),
        }
    else:
        details = {"critical": sum(f.severity == "critical" for f in flags)}
    log_best_effort(db_engine, report.call_id, action, details, state.get("session_id"))
    logger.info(
        "report built: run_id=%s call_id=%s status=%s",
        state.get("run_id", "-"),
        report.call_id,
        status,
    )
    return out


def report_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Terminal node for a clean call: status `completed`, report built and stored."""
    return _finalise(state, "completed", "completed", config=config, db_engine=db_engine)


def supervisor_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Terminal node for a call with a critical flag: `flagged_for_review`, report still built."""
    return _finalise(
        state, "flagged_for_review", "flagged_for_review", config=config, db_engine=db_engine
    )
