"""Report agent. M3 holds only `error_step`, the failure terminal (SPEC §4.3, REQ-SEC-05, P6, P11).

`compile_report`, `report_step` and `supervisor_step` arrive at M5. `error_step` sets
`status="failed"` with a reason, writes the `pipeline_failed` audit row and makes sure the
returned state holds no raw transcript text. No `CallRecord` is written before M5.
"""

import logging

from sqlalchemy import Engine

from src.graph.state import PipelineState
from src.security.audit import AuditLogger
from src.utils.config import Config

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
