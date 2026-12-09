"""Intake agent: the gatekeeper before any transcription or LLM call (REQ-AUD-05/06, P4, P11).

`run_intake` validates the audio (P4 order lives in `validate_audio_file`), reads its
properties, rejects any format over the 60-minute limit, hashes the original bytes, writes the
temp file and scans the caller metadata and filename for PII. It never raises: every failure
becomes a failed `IntakeResult`.
`intake_step` is the LangGraph node wrapper. No module-level mutable state (REQ-ARC-07).
"""

import hashlib
import logging
import uuid
from pathlib import Path

from sqlalchemy import Engine

from src.graph.state import (
    AudioInput,
    AudioProperties,
    IntakeResult,
    PIIScanResult,
    PipelineState,
)
from src.security.audit import log_best_effort
from src.utils.audio import (
    DURATION_ERROR,
    MAX_DURATION_SECONDS,
    MAX_FILE_SIZE_BYTES,
    AudioValidationError,
    extract_audio_properties,
    validate_audio_file,
)
from src.utils.config import Config
from src.utils.pii_patterns import PII_PATTERNS, find_pii_spans, replace_pii_spans
from src.utils.temp_files import write_temp

logger = logging.getLogger(__name__)

_EMPTY_PII = PIIScanResult(pii_detected=False, fields=[])
# [MF] name; a failed result carries no properties (SPEC §5).
_EMPTY_AUDIO_PROPS: AudioProperties | None = None
_SAFE_ERROR = "Intake failed due to an internal error."
_SCANNED_FIELDS = ("caller_id", "department", "filename")


def _make_failed_result(
    call_id: str, error: str, pii_scan: PIIScanResult = _EMPTY_PII
) -> IntakeResult:
    """A failed intake result: no properties, no temp file, no hash."""
    return IntakeResult(
        call_id=call_id,
        validation_passed=False,
        validation_error=error,
        audio_path=None,
        audio_hash=None,
        properties=_EMPTY_AUDIO_PROPS,
        pii_scan=pii_scan,
    )


def scan_metadata_pii(audio: AudioInput) -> PIIScanResult:
    """Scan caller_id, department and filename; `fields` holds field names only."""
    found = [
        name
        for name in _SCANNED_FIELDS
        if (value := getattr(audio, name)) is not None
        and any(p.search(value) for p in PII_PATTERNS.values())
    ]
    return PIIScanResult(pii_detected=bool(found), fields=found)


def mask_pii(text: str) -> str:
    """Replace every PII match with its `[REDACTED_<TYPE>]` placeholder (P1).

    Collects all matches from the original text first, then replaces right to left, via the
    shared helpers the M3 redactor also uses.
    """
    return replace_pii_spans(text, find_pii_spans(text))


def run_intake(audio: AudioInput, *, max_bytes: int = MAX_FILE_SIZE_BYTES) -> IntakeResult:
    """Validate and register one upload. Never raises.

    On success the audio is written to a temp file (`audio_path`); deleting that file is
    the caller's job (services, REQ-SEC-04).
    """
    call_id = str(uuid.uuid4())
    path: Path | None = None
    pii_scan = _EMPTY_PII
    try:
        pii_scan = scan_metadata_pii(audio)
        data = audio.audio_data
        check = validate_audio_file(data, audio.filename, max_bytes=max_bytes)
        if not check.is_valid or check.format is None:
            error = check.error or _SAFE_ERROR
            logger.info("intake failed: call_id=%s pii_fields=%s", call_id, pii_scan.fields)
            return _make_failed_result(call_id, error, pii_scan)
        props = extract_audio_properties(data, check.format)
        if props.duration_seconds > MAX_DURATION_SECONDS:
            # P4 for every format: WAV was already checked before the size gate; MP3, FLAC
            # and M4A durations are only known here, from their container headers.
            logger.info("intake failed: call_id=%s duration over limit", call_id)
            return _make_failed_result(call_id, DURATION_ERROR, pii_scan)
        digest = hashlib.sha256(data).hexdigest()
        path = write_temp(data, "." + check.format)
        logger.info(
            "intake passed: call_id=%s format=%s size=%d pii_fields=%s",
            call_id,
            check.format,
            len(data),
            pii_scan.fields,
        )
        return IntakeResult(
            call_id=call_id,
            validation_passed=True,
            audio_path=str(path),
            audio_hash=digest,
            properties=props,
            pii_scan=pii_scan,
        )
    except AudioValidationError as exc:
        logger.info("intake failed: call_id=%s unreadable audio", call_id)
        return _make_failed_result(call_id, str(exc), pii_scan)
    except Exception as exc:  # noqa: BLE001 - the gatekeeper must never raise
        logger.error("intake error: call_id=%s error=%s", call_id, type(exc).__name__)
        if path is not None:
            path.unlink(missing_ok=True)
        return _make_failed_result(call_id, _SAFE_ERROR, pii_scan)


def intake_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Graph node: run intake, then replace PII metadata in `audio_input` with placeholders.

    With a `db_engine`, a failed intake appends an `intake_failed` audit row (reason only) and a
    passed one appends `pipeline_started` (ADR-020); both are best-effort and carry `session_id`.

    `audio_data` (raw audio bytes, not text) stays in state for transcription. P11 covers
    text and PII; the bytes are never logged.
    """
    audio = state.get("audio_input")
    if audio is None:  # a malformed state: route to error_step instead of raising out of the graph
        return {"error": "No audio input provided"}
    result = run_intake(audio, max_bytes=config.max_file_size_bytes)
    masked = audio.model_copy(
        update={
            name: mask_pii(value)
            for name in _SCANNED_FIELDS
            if (value := getattr(audio, name)) is not None
        }
    )
    # Correlation id from state (explicit, thread-safe; a contextvar would hide the coupling).
    # P11: id and outcome only, never the filename or caller.
    logger.info(
        "intake step: run_id=%s call_id=%s passed=%s",
        state.get("run_id", "-"),
        result.call_id,
        result.validation_passed,
    )
    update: PipelineState = {"intake": result, "audio_input": masked}
    if not result.validation_passed:
        update["error"] = result.validation_error
        log_best_effort(
            db_engine,
            result.call_id,
            "intake_failed",
            {"reason": result.validation_error},
            state.get("session_id"),
        )
    else:
        log_best_effort(
            db_engine, result.call_id, "pipeline_started", None, state.get("session_id")
        )
    return update
