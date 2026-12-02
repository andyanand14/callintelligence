"""Pipeline service. M1: `analyze_audio` reports the format and properties of an audio file.
M2: `analyze_intake` runs the intake step and shows its result (masked metadata only).
M3-M4: the flow ran the steps in a loop (intake, transcription, injection check, redaction,
summary and QA score) and called `error_step` inline on the first failure.
M5: `process_call` only invokes the workflow compiled once at startup (`create_runtime`), writes
the PDF and JSON downloads and returns a `PipelineResult` (SPEC §6, ADR-020).

Never imports gradio (import rules). Errors are returned as safe messages, never raised (UI-05),
and logs carry the exception class only: no path, filename, bytes or message (P11).
"""

import hashlib
import hmac
import logging
import math
import re
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine, func, or_, select

from src.agents.intake import intake_step
from src.agents.report import error_step, generate_report_json, generate_report_pdf
from src.agents.transcription import _get_whisper_model
from src.database.connection import get_engine, init_db, session_scope
from src.database.models import AuditLogEntry
from src.graph.state import AudioInput, IntakeResult, PipelineState
from src.graph.workflow import compile_workflow, run_workflow
from src.security.audit import list_actions, log_best_effort
from src.utils.audio import (
    MAX_FILE_SIZE_BYTES,
    AudioValidationError,
    extract_audio_properties,
    size_error,
    validate_audio_file,
)
from src.utils.config import Config
from src.utils.formatters import format_qa, format_summary, format_transcript
from src.utils.temp_files import cleanup_rolling, default_temp_dir, write_temp

logger = logging.getLogger(__name__)


def default_samples_dir(module_file: str | Path = __file__) -> Path:
    """`data/samples` in the source tree, else under the working dir (the installed image)."""
    in_tree = Path(module_file).resolve().parents[2] / "data" / "samples"
    return in_tree if in_tree.is_dir() else Path.cwd() / "data" / "samples"


SAMPLES_DIR = default_samples_dir()
SAMPLE_SUFFIXES = (".mp3", ".wav", ".flac", ".m4a", ".ogg")

NO_FILE_ERROR = "Please upload an audio file."
UNREADABLE_ERROR = "Could not read the uploaded file."
GENERIC_ERROR = "Something went wrong while analysing the file. Please try another file."


CAP_MESSAGE = "Demo quota reached, try tomorrow"
RATE_LIMIT_MESSAGE = "Too many analyses in a minute. Please wait a moment and try again."
DEMO_BANNER = "Demo — do not upload real calls; storage resets on restart"
_RATE_WINDOW_SECONDS = 60.0
_LIMITS_CALL_ID = "demo-limits"  # audit rows need a call id; a refused request has none

# Sliding window of accepted-call times per `session_id`; in memory, so it resets with the Space.
_rate_windows: dict[str, deque[float]] = {}
# One window over all sessions: `session_hash` is client-chosen, so rotating it dodges the
# per-session window; this one (RATE_LIMIT_GLOBAL_PER_MIN) and the daily cap bound the cost.
_global_window: deque[float] = deque()
_rate_lock = threading.Lock()
# Last time a `rate_limited` audit row was written per scope (session id, or the global key), so a
# flood of refusals adds at most one row per scope per window (SPEC §17).
_refusal_logged: dict[str, float] = {}
_GLOBAL_SCOPE = "\0global"  # cannot collide with a hex session id
# One graph run at a time: shared with services/seed.py, so seeding never overlaps a visitor.
PIPELINE_LOCK = threading.Lock()


def _clock() -> float:
    """Monotonic seconds for the rate window; tests patch this instead of sleeping."""
    return time.monotonic()


def reset_rate_windows() -> None:
    """Empty both rate windows (tests; the Space resets them on restart)."""
    with _rate_lock:
        _rate_windows.clear()
        _global_window.clear()
        _refusal_logged.clear()


def _utcnow() -> datetime:
    """Wall-clock UTC now for the daily cap's day boundary; tests patch this."""
    return datetime.now(UTC)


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


CRITICAL_NOTE = "Critical compliance flag — flagged for supervisor review"
_PLACEHOLDER_RE = re.compile(r"\[REDACTED_([A-Z_]+)\]")
_TERMINAL = ("completed", "flagged_for_review", "failed")
_DOWNLOAD_STATUSES = ("completed", "flagged_for_review")
# Graph node name -> the stage name the view, the smoke check and the eval report use.
_STAGE_NAMES = {
    "transcribe_step": "transcription",
    "injection_check_step": "injection_check",
    "pii_redact_step": "pii_redaction",
    "summarize_and_qa_step": "summarize_and_qa",
}


@dataclass(frozen=True)
class PipelineResult(IntakeView):
    """What `process_call` returns (SPEC §5): the intake fields plus the call's outcome.

    Text fields are redacted only (P11). `error` is set when the flow could not run at all
    (no file, unreadable, unexpected failure); `reason` is why a call ended `failed`.
    `pdf_path` and `json_path` are set for `completed` and `flagged_for_review` only (ADR-020).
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
    pdf_path: str | None = None
    json_path: str | None = None


def _llm_label(config: Config) -> str:
    """Which provider and model produced the analysis (no keys, P11)."""
    if config.llm_provider == "mock":
        return "LLM: mock (fixtures)"
    return f"LLM: {config.llm_provider} / {getattr(config, f'{config.llm_provider}_model', '')}"


def _session_id(config: Config, session_hash: str | None) -> str | None:
    """HMAC-SHA256(salt, session_hash) as 32 hex chars; None without a hash or a salt.

    The raw Gradio `session_hash` is never stored or logged (P11, REQ-SEC-06). Without a salt
    (local or docker) there is no session id, so no session filter or cap applies (SPEC §11).
    """
    if not session_hash or not config.session_id_salt:
        return None
    digest = hmac.new(config.session_id_salt.encode(), session_hash.encode(), hashlib.sha256)
    return digest.hexdigest()[:32]


def viewer_session_id(config: Config, session_hash: str | None) -> str | None:
    """Public form of the session HMAC, so the UI never hashes (P11, REQ-SEC-06)."""
    return _session_id(config, session_hash)


def estimate_message(duration_seconds: float) -> str:
    """The status text shown while a call runs: `ceil(10 + 1.0 x seconds)` (REQ-UI-04, §6)."""
    return f"Processing… est. ~{math.ceil(10 + 1.0 * duration_seconds)} s. Do not refresh."


def processing_message(audio_path: str | Path | None) -> str:
    """`estimate_message` for the upload's duration; the base estimate if it can't be read."""
    return estimate_message(analyze_audio(audio_path).duration_seconds or 0.0)


def demo_banner(config: Config) -> str:
    """The Analyze-tab demo banner (REQ-SEC-06); empty off the Space."""
    return DEMO_BANNER if config.app_env == "space" else ""


def _expire(window: deque[float], now: float) -> None:
    while window and now - window[0] >= _RATE_WINDOW_SECONDS:
        window.popleft()


def _rate_limited(session_id: str, limit: int, global_limit: int) -> str | None:
    """Record this attempt in the one-minute windows; the name of the limit hit, else None.

    The per-session window is checked first, then the global one. A refused attempt is
    recorded in neither window, so it never extends a wait.
    """
    now = _clock()
    with _rate_lock:
        for sid in list(_rate_windows):  # drop sessions whose window has fully expired
            _expire(_rate_windows[sid], now)
            if not _rate_windows[sid]:
                del _rate_windows[sid]
        _expire(_global_window, now)
        window = _rate_windows.get(session_id, deque())
        if len(window) >= limit:
            return "session"
        if len(_global_window) >= global_limit:
            return "global"
        window.append(now)
        _rate_windows[session_id] = window
        _global_window.append(now)
        return None


def _should_log_refusal(scope: str) -> bool:
    """True once per scope per rate window; the refusal message is returned either way."""
    now = _clock()
    with _rate_lock:
        for key in [k for k, t in _refusal_logged.items() if now - t >= _RATE_WINDOW_SECONDS]:
            del _refusal_logged[key]
        if scope in _refusal_logged:
            return False
        _refusal_logged[scope] = now
        return True


def new_run_id() -> str:
    """A short id that correlates one run's log lines (REQ-OBS-04); never stored."""
    return uuid.uuid4().hex[:12]


def _real_calls_today(engine: Engine) -> int:
    """`llm_call_made` rows since 00:00 UTC with a session id and a non-mock provider."""
    midnight = _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    provider = func.json_extract(AuditLogEntry.details, "$.provider")  # written by summarization
    stmt = select(func.count()).where(
        AuditLogEntry.action == "llm_call_made",
        AuditLogEntry.session_id.is_not(None),
        AuditLogEntry.timestamp >= midnight,
        or_(provider.is_(None), provider != "mock"),
    )
    with session_scope(engine) as session:
        return int(session.scalar(stmt) or 0)


def demo_limits(engine: Engine, config: Config, session_id: str | None) -> str | None:
    """The refusal message when the session is rate limited or the daily cap is spent, else None.

    Active only with a `session_id` (Space + salt, SPEC §11). A refusal writes `rate_limited` or
    `cap_reached` with counts only (P11) and runs before the graph, so no LLM factory call
    happens. The cap never blocks the mock provider, which makes no LLM call.
    """
    if session_id is None:
        return None
    hit = _rate_limited(session_id, config.rate_limit_per_min, config.rate_limit_global_per_min)
    if hit is not None:
        details = (
            {"limit_per_min": config.rate_limit_per_min}
            if hit == "session"
            else {"global_limit_per_min": config.rate_limit_global_per_min}
        )
        if _should_log_refusal(session_id if hit == "session" else _GLOBAL_SCOPE):
            log_best_effort(engine, _LIMITS_CALL_ID, "rate_limited", details, session_id)
        return RATE_LIMIT_MESSAGE
    if config.llm_provider == "mock":
        return None
    count = _real_calls_today(engine)
    if count >= config.daily_call_cap:
        log_best_effort(
            engine, _LIMITS_CALL_ID, "cap_reached",
            {"cap": config.daily_call_cap, "count": count}, session_id,
        )  # fmt: skip
        return CAP_MESSAGE
    return None


def _build_result(
    state: PipelineState, engine: Engine, stages: dict[str, float], config: Config
) -> PipelineResult:
    intake = state["intake"]
    base = asdict(_build_intake_view(intake, state["audio_input"], None))
    base.pop("error")
    transcription = state.get("transcription")
    redacted = transcription if state.get("redacted") else None  # redacted copy only (P11)
    status = state.get("status", "failed")
    failed = status == "failed"
    summary = state.get("summary")
    qa = state.get("qa_scores")
    return PipelineResult(
        **base,
        status=status,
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


def _write_downloads(state: PipelineState) -> tuple[str | None, str | None]:
    """PDF and JSON temp files for a finished call; (None, None) for `failed` or on a write error.

    The files go under the app temp dir with the rolling cap (REQ-SEC-04, P10). They hold the
    redacted report only (P11). A failed write is logged by class name and costs only the
    downloads, never the call's outcome.
    """
    report = state.get("report")
    if state.get("status") not in _DOWNLOAD_STATUSES or report is None:
        return None, None
    try:
        pdf = write_temp(generate_report_pdf(report), f"_call_{report.call_id}.pdf")
        js = write_temp(
            generate_report_json(report).encode("utf-8"), f"_call_{report.call_id}.json"
        )
    except Exception as exc:  # noqa: BLE001 - the downloads are optional; class name only (P11)
        logger.warning("report download write failed: %s", type(exc).__name__)
        return None, None
    return str(pdf), str(js)


def _run_graph(
    workflow: CompiledStateGraph, state: PipelineState, stages: dict[str, float]
) -> None:
    """Run the compiled graph through `run_workflow` (tracing off, P11), timing stage nodes.

    `state` is kept at the latest full state; the gap between node completions is a node's
    duration. If a node raises, `state` still holds the last good state for the caller.
    """
    last = time.perf_counter()

    def on_update(nodes: Iterable[str]) -> None:
        nonlocal last
        now = time.perf_counter()
        for node in nodes:
            if node in _STAGE_NAMES:
                stages[_STAGE_NAMES[node]] = now - last
        last = now

    run_workflow(workflow, state, on_update=on_update)


def _failure_result(
    state: PipelineState, config: Config, engine: Engine, stages: dict[str, float]
) -> PipelineResult:
    """After an unexpected error: `error_step` once for the audit row, then a generic result.

    A call that already reached a terminal status has its one terminal row, so no second row
    is written and the result is just the generic error.
    """
    generic = PipelineResult(error=GENERIC_ERROR, reason=GENERIC_ERROR)
    if state.get("status") in _TERMINAL or "intake" not in state:
        return generic
    try:
        failed = error_step({**state, "error": GENERIC_ERROR}, config=config, db_engine=engine)
        return _build_result(failed, engine, stages, config)
    except Exception as exc:  # noqa: BLE001 - never raise from the failure path
        logger.error("process_call failure path failed: %s", type(exc).__name__)
        return generic


def process_call(
    audio_path: str | Path | None,
    caller_id: str | None = None,
    department: str | None = None,
    session_hash: str | None = None,
    *,
    workflow: CompiledStateGraph,
    config: Config,
    db_engine: Engine,
) -> PipelineResult:
    """Run one call through the compiled workflow and return the result; never raises.

    `workflow` is compiled once at startup and passed in (REQ-ARC-05, P6); this function only
    invokes it. The initial state carries `status="processing"`, a monotonic `started_at` and
    the salted `session_id`. For `completed` and `flagged_for_review` the PDF and JSON are
    written as temp files (REQ-RPT-07); a `failed` call has none (ADR-020). The upload's temp
    file is deleted and the temp dir swept in `finally` (REQ-SEC-04, P10).
    """
    data, problem = _precheck(audio_path, config.max_file_size_bytes)
    if data is None:
        # P10: rejected uploads are logged too; a fixed message, never the filename (P11).
        logger.info("pipeline rejected before intake: %s", problem)
        return PipelineResult(error=problem, reason=problem)
    stages: dict[str, float] = {}
    state: PipelineState = {}
    started = time.monotonic()
    run_id = new_run_id()  # correlates start, intake and finish lines (REQ-OBS-04)
    logger.info(
        "pipeline start: run_id=%s", run_id
    )  # no call id yet; nothing about the upload (P11)
    try:
        session_id = _session_id(config, session_hash)
        refusal = demo_limits(db_engine, config, session_id)  # before any graph run (SEC-06)
        if refusal is not None:
            logger.info("pipeline refused by demo limits")
            return PipelineResult(error=refusal, reason=refusal)
        audio = AudioInput(
            audio_data=data,
            filename=Path(str(audio_path)).name,
            caller_id=_clean(caller_id),
            department=_clean(department),
        )
        initial: PipelineState = {
            "audio_input": audio,
            "status": "processing",
            "started_at": time.monotonic(),
            "session_id": session_id,
            "run_id": run_id,
        }
        state.update(initial)
        with PIPELINE_LOCK:
            _run_graph(workflow, state, stages)
        pdf_path, json_path = _write_downloads(state)
        result = _build_result(state, db_engine, stages, config)
        return replace(result, pdf_path=pdf_path, json_path=json_path)
    except Exception as exc:  # noqa: BLE001 - last line of defence: class name only (P11)
        logger.error("process_call failed: %s", type(exc).__name__)
        return _failure_result(state, config, db_engine, stages)
    finally:
        intake = state.get("intake")
        # P10: id, status and duration only; never the filename, caller, transcript or session.
        logger.info(
            "pipeline finished: run_id=%s call_id=%s status=%s duration=%.2fs",
            run_id,
            intake.call_id if intake is not None else "none",
            state.get("status", "unknown"),
            time.monotonic() - started,
        )
        if intake is not None and intake.audio_path:
            Path(intake.audio_path).unlink(missing_ok=True)
        _sweep_temp_dir(config.temp_file_max)


def create_runtime(config: Config) -> tuple[CompiledStateGraph, Engine]:
    """The engine (schema created) and the workflow compiled against it, built once at startup.

    `app.py` calls this once and passes both into the UI, so nothing is compiled per request
    (REQ-ARC-05, P6). Kept here because the UI layer may not import `database` or `graph`.
    """
    engine = get_engine(config.db_path, config.db_encryption_key)
    init_db(engine)
    return compile_workflow(config, engine), engine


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


def format_call_view(view: PipelineResult) -> str:
    """Render a `PipelineResult` as Markdown (redacted values only); the transcript is apart."""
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
