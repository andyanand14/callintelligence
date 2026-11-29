"""Pipeline service. M1: `analyze_audio` reports the format and properties of an audio file.
M2: `analyze_intake` runs the intake step and shows its result (masked metadata only).
M3: `analyze_call` runs intake, transcription, the injection check and PII redaction, and calls
`error_step` inline on the first failure or injection match (SPEC §6; the graph takes over at M5).
M4: the flow continues with `summarize_and_qa_step` (summary and QA score on the redacted text).

Never imports gradio (import rules). Errors are returned as safe messages, never raised (UI-05),
and logs carry the exception class only: no path, filename, bytes or message (P11).
"""

import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from src.agents.intake import intake_step
from src.agents.report import error_step
from src.agents.summarization import summarize_and_qa_step
from src.agents.transcription import (
    _get_whisper_model,
    injection_check_step,
    pii_redact_step,
    transcribe_step,
)
from src.database.connection import get_engine, init_db
from src.graph.state import AudioInput, IntakeResult, PipelineState
from src.security.audit import AuditLogger, list_actions
from src.utils.audio import (
    MAX_FILE_SIZE_BYTES,
    AudioValidationError,
    extract_audio_properties,
    size_error,
    validate_audio_file,
)
from src.utils.config import Config
from src.utils.formatters import format_qa, format_summary, format_transcript
from src.utils.temp_files import cleanup_rolling, default_temp_dir

logger = logging.getLogger(__name__)

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "data" / "samples"
SAMPLE_SUFFIXES = (".mp3", ".wav", ".flac", ".m4a", ".ogg")

NO_FILE_ERROR = "Please upload an audio file."
UNREADABLE_ERROR = "Could not read the uploaded file."
GENERIC_ERROR = "Something went wrong while analysing the file. Please try another file."


@dataclass(frozen=True)
class AudioView:
    """What the Analyze tab shows for one audio file (SPEC §5)."""

    format: str | None = None
    duration_seconds: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    error: str | None = None


def _read_bytes(audio_path: str | Path, limit: int) -> bytes | None:
    """Read at most `limit` bytes (callers pass max_bytes + 1 so oversize is still seen)."""
    try:
        with Path(audio_path).open("rb") as f:
            return f.read(limit)
    except OSError:
        return None


def analyze_audio(
    audio_path: str | Path | None, *, max_bytes: int = MAX_FILE_SIZE_BYTES
) -> AudioView:
    """Validate the file at `audio_path` and read its properties; never raises.

    The size is checked with `stat` before any bytes are read, so an oversize upload is
    rejected without loading it into memory (a WAV over the limit therefore reports the
    size, not its duration). P4's WAV-duration-before-size ordering still holds inside
    `validate_audio_file` for every file that is read.
    """
    if not audio_path:
        return AudioView(error=NO_FILE_ERROR)
    try:
        too_big = Path(audio_path).stat().st_size > max_bytes
    except OSError:
        return AudioView(error=UNREADABLE_ERROR)
    if too_big:
        return AudioView(error=size_error(max_bytes))
    data = _read_bytes(audio_path, max_bytes + 1)
    if data is None:
        return AudioView(error=UNREADABLE_ERROR)
    fmt: str | None = None
    try:
        result = validate_audio_file(data, Path(audio_path).name, max_bytes=max_bytes)
        if not result.is_valid:
            return AudioView(error=result.error)
        fmt = result.format
        props = extract_audio_properties(data, str(fmt))
    except AudioValidationError as exc:
        return AudioView(format=fmt, error=str(exc))
    except Exception as exc:  # noqa: BLE001 - last line of defence: no traceback to the user
        logger.error("analyze_audio failed: %s", type(exc).__name__)
        return AudioView(error=GENERIC_ERROR)
    return AudioView(
        format=props.format,
        duration_seconds=props.duration_seconds,
        sample_rate=props.sample_rate,
        channels=props.channels,
    )


@dataclass(frozen=True)
class IntakeView:
    """What the Analyze tab shows after intake. Metadata is masked; never raw (P11)."""

    call_id: str | None = None
    validation_passed: bool = False
    error: str | None = None
    format: str | None = None
    duration_seconds: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    audio_hash: str | None = None
    pii_fields: tuple[str, ...] = ()
    masked_caller_id: str | None = None
    masked_department: str | None = None


def _clean(value: str | None) -> str | None:
    """Blank or whitespace-only metadata counts as not given."""
    return value if value and value.strip() else None


def _build_intake_view(intake: IntakeResult, masked: AudioInput, error: str | None) -> IntakeView:
    props = intake.properties
    return IntakeView(
        call_id=intake.call_id,
        validation_passed=intake.validation_passed and error is None,
        error=error,
        format=props.format if props else None,
        duration_seconds=props.duration_seconds if props else None,
        sample_rate=props.sample_rate if props else None,
        channels=props.channels if props else None,
        audio_hash=intake.audio_hash,
        pii_fields=tuple(intake.pii_scan.fields),
        masked_caller_id=masked.caller_id,
        masked_department=masked.department,
    )


def _sweep_temp_dir(max_files: int) -> None:
    """Rolling cleanup (P10); never raises, logs the exception class only (P11).

    The sweep is global to the app temp dir and deletes the oldest files beyond the cap. A file
    still in use by a concurrent request could only be removed if more than `max_files` newer
    files appeared while it was being processed; with the default cap (50) and the M5 pipeline
    holding the audio file for one call, that is accepted as negligible (revisit at M5/M6).
    """
    try:
        cleanup_rolling(default_temp_dir(), max_files)
    except Exception as exc:  # noqa: BLE001 - the service contract is "never raises" (UI-05)
        logger.warning("temp sweep failed: %s", type(exc).__name__)


def _precheck(audio_path: str | Path | None, max_bytes: int) -> tuple[bytes | None, str | None]:
    """The upload's bytes, or a safe error: no file, unreadable, or over the size limit.

    The size is checked with `stat` before reading, and the read is bounded to `max_bytes + 1`.
    """
    if not audio_path:
        return None, NO_FILE_ERROR
    try:
        too_big = Path(audio_path).stat().st_size > max_bytes
    except OSError:
        return None, UNREADABLE_ERROR
    if too_big:
        return None, size_error(max_bytes)
    data = _read_bytes(audio_path, max_bytes + 1)
    if data is None:
        return None, UNREADABLE_ERROR
    return data, None


def analyze_intake(
    audio_path: str | Path | None,
    caller_id: str | None = None,
    department: str | None = None,
    *,
    config: Config,
) -> IntakeView:
    """Run the intake agent on the file at `audio_path`; never raises.

    Keeps the M1 guards (stat pre-check, bounded read). The temp file intake writes is
    deleted in `finally` (REQ-SEC-04), even if building the view fails. The same `finally`
    then sweeps the app temp dir down to `config.temp_file_max` (P10), which clears audio
    temp files an earlier crash left behind.
    """
    data, problem = _precheck(audio_path, config.max_file_size_bytes)
    if data is None:
        return IntakeView(error=problem)
    temp_path: str | None = None
    try:
        audio = AudioInput(
            audio_data=data,
            filename=Path(audio_path).name,
            caller_id=_clean(caller_id),
            department=_clean(department),
        )
        update = intake_step({"audio_input": audio}, config=config)
        intake = update["intake"]
        temp_path = intake.audio_path
        return _build_intake_view(intake, update["audio_input"], update.get("error"))
    except Exception as exc:  # noqa: BLE001 - last line of defence: class name only (P11)
        logger.error("analyze_intake failed: %s", type(exc).__name__)
        return IntakeView(error=GENERIC_ERROR)
    finally:
        if temp_path:
            Path(temp_path).unlink(missing_ok=True)
        _sweep_temp_dir(config.temp_file_max)


ANALYSED_STATUS = "analysed (report and supervisor routing arrive in M5)"
CRITICAL_NOTE = "Critical compliance flag — supervisor review arrives in M5"
_PLACEHOLDER_RE = re.compile(r"\[REDACTED_([A-Z_]+)\]")


@dataclass(frozen=True)
class CallView(IntakeView):
    """What the Analyze tab shows after the M3 flow: the M2 intake fields plus the outcome.

    Text fields are redacted only (P11). `error` is set when the flow could not run at all
    (no file, unreadable, unexpected failure); `reason` is why a call ended `failed`.
    """

    status: str = "failed"
    reason: str | None = None
    transcript_text: str = ""
    redaction_counts: dict[str, int] = field(default_factory=dict)
    injection_patterns: list[str] = field(default_factory=list)
    cached: bool = False
    low_quality: bool = False
    audit_actions: list[str] = field(default_factory=list)
    stage_seconds: dict[str, float] = field(default_factory=dict)
    summary_md: str = ""
    qa_md: str = ""
    overall_score: float | None = None
    critical_flag: bool = False
    llm_label: str = ""


def _llm_label(config: Config) -> str:
    """Which provider and model produced the analysis (no keys, P11)."""
    if config.llm_provider == "mock":
        return "LLM: mock (fixtures)"
    return f"LLM: {config.llm_provider} / {getattr(config, f'{config.llm_provider}_model', '')}"


def _failed(state: PipelineState) -> bool:
    return bool(state.get("error") or state.get("injection_matches"))


def _build_call_view(
    state: PipelineState, engine: Engine, stages: dict[str, float], config: Config
) -> CallView:
    intake = state["intake"]
    base = asdict(_build_intake_view(intake, state["audio_input"], None))
    base.pop("error")
    redacted = state.get("redacted")
    transcription = state.get("transcription")
    failed = state.get("status") == "failed"
    summary = state.get("summary")
    qa = state.get("qa_scores")
    return CallView(
        **base,
        status="failed" if failed else ANALYSED_STATUS,
        reason=state.get("error") if failed else None,
        transcript_text=format_transcript(redacted.segments) if redacted else "",
        redaction_counts=dict(Counter(_PLACEHOLDER_RE.findall(redacted.full_text)))
        if redacted
        else {},
        injection_patterns=list(state.get("injection_matches", [])),
        cached=bool(transcription and transcription.cached),
        low_quality=bool(transcription and transcription.low_quality),
        audit_actions=list_actions(engine, intake.call_id),
        stage_seconds=dict(stages),
        summary_md=format_summary(summary) if summary else "",
        qa_md=format_qa(qa) if qa else "",
        overall_score=qa.overall_score if qa else None,
        critical_flag=bool(qa and any(f.severity == "critical" for f in qa.compliance_flags)),
        llm_label=_llm_label(config) if summary else "",
    )


def _run_flow(
    state: PipelineState,
    audio: AudioInput,
    config: Config,
    engine: Engine,
    stages: dict[str, float],
    llm_factory: Callable[..., Any] | None = None,
) -> None:
    """Intake, then each step in order; `error_step` runs once after the first failure.

    `state` is updated in place after every step, so the caller still sees the temp file path
    and the last good state if a later step raises.
    """
    state.update(intake_step({"audio_input": audio}, config=config, db_engine=engine))
    if not _failed(state):
        AuditLogger(engine).log(state["intake"].call_id, "pipeline_started")
        steps = (
            ("transcription", transcribe_step),
            ("injection_check", injection_check_step),
            ("pii_redaction", pii_redact_step),
            ("summarize_and_qa", summarize_and_qa_step),
        )
        for name, step in steps:
            started = time.perf_counter()
            state.update(step(state, config=config, db_engine=engine, llm_factory=llm_factory))
            stages[name] = time.perf_counter() - started
            if _failed(state):
                break
    if _failed(state):
        state.update(error_step(state, config=config, db_engine=engine))


def analyze_call(
    audio_path: str | Path | None,
    caller_id: str | None = None,
    department: str | None = None,
    *,
    config: Config,
    db_engine: Engine | None = None,
    llm_factory: Callable[..., Any] | None = None,
) -> CallView:
    """Run the M4 flow on the file at `audio_path`; never raises.

    `llm_factory` (tests, the M5 seeder) replaces `get_llm` for the summary and QA calls.

    A failed step or an injection match goes to `error_step` inline (status `failed`, one
    `pipeline_failed` row). The upload's temp file is deleted and the temp dir swept in
    `finally` (REQ-SEC-04, P10). Without `db_engine`, the engine comes from `config.db_path`.
    """
    data, problem = _precheck(audio_path, config.max_file_size_bytes)
    if data is None:
        return CallView(error=problem, reason=problem)
    state: PipelineState = {}
    stages: dict[str, float] = {}
    engine = db_engine
    try:
        if engine is None:
            engine = get_engine(config.db_path, config.db_encryption_key)
            init_db(engine)
        audio = AudioInput(
            audio_data=data,
            filename=Path(str(audio_path)).name,
            caller_id=_clean(caller_id),
            department=_clean(department),
        )
        _run_flow(state, audio, config, engine, stages, llm_factory)
        return _build_call_view(state, engine, stages, config)
    except Exception as exc:  # noqa: BLE001 - last line of defence: class name only (P11)
        logger.error("analyze_call failed: %s", type(exc).__name__)
        return _failure_view(state, config, engine, stages)
    finally:
        intake = state.get("intake")
        if intake is not None and intake.audio_path:
            Path(intake.audio_path).unlink(missing_ok=True)
        _sweep_temp_dir(config.temp_file_max)


def _failure_view(
    state: PipelineState, config: Config, engine: Engine | None, stages: dict[str, float]
) -> CallView:
    """After an unexpected error: `error_step` for the audit row, then a generic failed view."""
    try:
        if engine is None:
            raise RuntimeError("no engine")
        failed = error_step({**state, "error": GENERIC_ERROR}, config=config, db_engine=engine)
        return _build_call_view(failed, engine, stages, config)
    except Exception as exc:  # noqa: BLE001 - never raise from the failure path
        logger.error("analyze_call failure path failed: %s", type(exc).__name__)
        return CallView(error=GENERIC_ERROR, reason=GENERIC_ERROR)


def warm_up(config: Config) -> None:
    """Load the Whisper singleton at startup so the first request does not pay for it (REQ-STT-01).

    Called once from `app.py` before launch. A load failure propagates: a server without its
    model should not start (the Dockerfile bakes the model, so this is a real misconfiguration).
    """
    _get_whisper_model(config)


def _channels_label(channels: int) -> str:
    names = {1: "1 (mono)", 2: "2 (stereo)"}
    return names.get(channels, str(channels))


def format_audio_view(view: AudioView) -> str:
    """Render an `AudioView` as Markdown."""
    if view.error:
        return f"❌ **Error:** {view.error}"
    return "\n".join(_property_lines(view))


def _property_lines(view: AudioView | IntakeView) -> list[str]:
    seconds = view.duration_seconds or 0.0
    minutes, secs = divmod(int(seconds), 60)
    return [
        f"- **Format:** {(view.format or '').upper()}",
        f"- **Duration:** {minutes:02d}:{secs:02d} ({seconds:.1f} s)",
        f"- **Sample rate:** {view.sample_rate or 0:,} Hz",
        f"- **Channels:** {_channels_label(view.channels or 0)}",
    ]


def format_intake_view(view: IntakeView) -> str:
    """Render an `IntakeView` as Markdown (masked values only)."""
    if view.error:
        text = f"❌ **Error:** {view.error}"
        return f"{text}\n- **Call ID:** {view.call_id}" if view.call_id else text
    lines = [
        f"- **Call ID:** {view.call_id}",
        "- **Validation:** passed",
        *_property_lines(view),
    ]
    if view.pii_fields:
        lines.append(f"- **PII detected:** {', '.join(view.pii_fields)}")
    else:
        lines.append("- **PII detected:** none")
    if view.masked_caller_id is not None:
        lines.append(f"- **Caller ID (masked):** {view.masked_caller_id}")
    if view.masked_department is not None:
        lines.append(f"- **Department (masked):** {view.masked_department}")
    return "\n".join(lines)


def format_call_view(view: CallView) -> str:
    """Render a `CallView` as Markdown (redacted values only). The transcript is shown apart."""
    if view.status == "failed":
        lines = [f"❌ **Error:** {view.reason or view.error}"]
        if view.call_id:
            lines.append(f"- **Call ID:** {view.call_id}")
        if view.injection_patterns:
            lines.append(f"- **Injection patterns:** {', '.join(view.injection_patterns)}")
    else:
        lines = [
            f"- **Call ID:** {view.call_id}",
            f"- **Status:** {view.status}",
            *_property_lines(view),
            f"- **PII detected:** {', '.join(view.pii_fields) or 'none'}",
        ]
        if view.masked_caller_id is not None:
            lines.append(f"- **Caller ID (masked):** {view.masked_caller_id}")
        if view.masked_department is not None:
            lines.append(f"- **Department (masked):** {view.masked_department}")
        if view.redaction_counts:
            counts = ", ".join(f"{k}: {v}" for k, v in sorted(view.redaction_counts.items()))
            lines.append(f"- **Redacted:** {counts}")
        lines.append(f"- **Cached:** {'yes' if view.cached else 'no'}")
        if view.low_quality:
            lines.append("⚠️ **Low-quality transcript:** many segments have low confidence.")
        if view.llm_label:
            lines.append(
                f"- **{view.llm_label.split(':', 1)[0]}:**{view.llm_label.split(':', 1)[1]}"
            )
        if view.overall_score is not None:
            lines.append(f"- **Overall QA score:** {view.overall_score:.2f} / 5")
        if view.critical_flag:
            lines.append(f"🔴 **{CRITICAL_NOTE}**")
    if view.audit_actions:
        lines.append(f"- **Audit:** {', '.join(view.audit_actions)}")
    if view.stage_seconds:
        timing = ", ".join(
            f"{k.replace('_', ' ')} {v:.1f} s" for k, v in view.stage_seconds.items()
        )
        lines.append(f"- **Timing:** {timing}")
    return "\n".join(lines)


def list_samples(samples_dir: Path) -> list[tuple[str, str]]:
    """(label, path) for each bundled sample audio file; empty when the dir is missing."""
    if not samples_dir.is_dir():
        return []
    files = sorted(p for p in samples_dir.iterdir() if p.suffix.lower() in SAMPLE_SUFFIXES)
    return [(p.name, str(p)) for p in files]
