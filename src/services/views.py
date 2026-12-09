"""View types and Markdown formatters for the UI tabs (SPEC §5, §6; ADR-022).

Split out of `services/pipeline.py` at M7: view helpers. The format functions are pure; the
sample listing reads the samples folder. It imports no database, engine, graph or agent code.
Text it renders is redacted or masked already (P11); nothing here reads the upload.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.utils.audio import MAX_DURATION_SECONDS, SUPPORTED_FORMATS
from src.utils.config import Config


def default_samples_dir(module_file: str | Path = __file__) -> Path:
    """`data/samples` in the source tree, else under the working dir (the installed image)."""
    in_tree = Path(module_file).resolve().parents[2] / "data" / "samples"
    return in_tree if in_tree.is_dir() else Path.cwd() / "data" / "samples"


SAMPLES_DIR = default_samples_dir()
SAMPLE_SUFFIXES = (".mp3", ".wav", ".flac", ".m4a", ".ogg")
CRITICAL_NOTE = "Critical compliance flag — flagged for supervisor review"
INJECTION_NOTE = (
    "Possible prompt-injection phrases were found in the call, so no AI analysis was run. "
    "The transcript is withheld because the call stopped before PII redaction."
)
HISTORY_EMPTY_HINT = (
    "No calls yet — analyse one on the Analyze Call tab (all audio formats appear here)."
)
EVENTS_EMPTY_HINT = "No events yet — analyse a call on the Analyze Call tab, then refresh."


@dataclass(frozen=True)
class AudioView:
    """What the Analyze Call tab shows for one audio file (SPEC §5)."""

    format: str | None = None
    duration_seconds: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class IntakeView:
    """What the Analyze Call tab shows after intake. Metadata is masked; never raw (P11)."""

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


def llm_label(config: Config) -> str:
    """Which provider and model produced the analysis (no keys, P11)."""
    if config.llm_provider == "mock":
        return "LLM: mock (fixtures)"
    return f"LLM: {config.llm_provider} / {getattr(config, f'{config.llm_provider}_model', '')}"


def _channels_label(channels: int) -> str:
    names = {1: "1 (mono)", 2: "2 (stereo)"}
    return names.get(channels, str(channels))


def _property_lines(view: IntakeView) -> list[str]:
    seconds = view.duration_seconds or 0.0
    minutes, secs = divmod(int(seconds), 60)
    return [
        f"- **Format:** {(view.format or '').upper()}",
        f"- **Duration:** {minutes:02d}:{secs:02d} ({seconds:.1f} s)",
        f"- **Sample rate:** {view.sample_rate or 0:,} Hz",
        f"- **Channels:** {_channels_label(view.channels or 0)}",
    ]


def _metadata_pii(view: PipelineResult) -> str:
    """The metadata PII line. It covers the filename and caller fields only; transcript
    redactions are the separate `Redacted` line, so say so when the two differ."""
    if view.pii_fields:
        return ", ".join(view.pii_fields)
    if view.redaction_counts:
        return "none in the filename or caller fields (transcript: see Redacted)"
    return "none"


def _failed_lines(view: PipelineResult) -> list[str]:
    """Lines for a failed call. An injection block gets a plain-language headline (UX-4)."""
    if view.injection_patterns:
        names = ", ".join(f"`{name}`" for name in view.injection_patterns)
        lines = [f"❌ **Error: call blocked.** {INJECTION_NOTE}", ""]
        if view.call_id:
            lines.append(f"- **Call ID:** {view.call_id}")
        lines.append(f"- **Injection patterns:** {names}")
        return lines
    lines = [f"❌ **Error:** {view.reason or view.error}"]
    if view.call_id:
        lines.append(f"- **Call ID:** {view.call_id}")
    return lines


def _alerts(view: PipelineResult) -> list[str]:
    """Status alerts, each its own paragraph above the detail list (UX-5)."""
    alerts = []
    if view.critical_flag:
        alerts.append(f"🔴 **{CRITICAL_NOTE}**")
    if view.low_quality:
        alerts.append("⚠️ **Low-quality transcript:** many segments have low confidence.")
    return [line for alert in alerts for line in (alert, "")]


def format_call_view(view: PipelineResult) -> str:
    """Render a `PipelineResult` as Markdown (redacted values only); the transcript is apart."""
    if view.status == "failed":
        lines = _failed_lines(view)
    else:
        lines = [
            *_alerts(view),
            f"- **Call ID:** {view.call_id}",
            f"- **Status:** {view.status}",
            *_property_lines(view),
            f"- **PII detected:** {_metadata_pii(view)}",
        ]
        if view.masked_caller_id is not None:
            lines.append(f"- **Caller ID (PII-masked):** {view.masked_caller_id}")
        if view.masked_department is not None:
            lines.append(f"- **Department (PII-masked):** {view.masked_department}")
        if view.redaction_counts:
            counts = ", ".join(f"{k}: {v}" for k, v in sorted(view.redaction_counts.items()))
            lines.append(f"- **Redacted:** {counts}")
        lines.append(f"- **Cached:** {'yes' if view.cached else 'no'}")
        if view.llm_label:
            lines.append(
                f"- **{view.llm_label.split(':', 1)[0]}:**{view.llm_label.split(':', 1)[1]}"
            )
        if view.overall_score is not None:
            lines.append(f"- **Overall QA score:** {view.overall_score:.2f} / 5")
    if view.audit_actions:
        lines.append(f"- **Audit:** {', '.join(view.audit_actions)}")
    if view.stage_seconds:
        timing = ", ".join(
            f"{k.replace('_', ' ')} {v:.1f} s" for k, v in view.stage_seconds.items()
        )
        lines.append(f"- **Timing:** {timing}")
    return "\n".join(lines)


def intro_markdown(config: Config) -> str:
    """The page header: what the demo does and its limits, from the same values the validators
    use, so the text cannot drift (UX-3). Quotas show only where they apply (a session salt)."""
    formats = "/".join(f.upper() for f in SUPPORTED_FORMATS)
    limits = [
        f"{formats} audio",
        f"up to {config.max_file_size_mb} MB",
        f"up to {MAX_DURATION_SECONDS // 60} min",
    ]
    if config.session_id_salt:
        limits += [
            f"{config.rate_limit_per_min} analyses per minute per session",
            f"{config.daily_call_cap} AI analyses per day across all visitors",
        ]
    return (
        "## CallIntelligence\n"
        "Upload a support call or pick a synthetic sample to get a speaker-labelled, "
        "PII-redacted transcript, a summary, a 5-dimension QA score and PDF/JSON reports.\n\n"
        f"**Limits:** {' · '.join(limits)}."
    )


def empty_table_hint(rows: Sequence[Sequence[Any]] | None, hint: str) -> str:
    """`hint` when the table has no row with a non-blank cell, else "" (UX-8)."""
    for row in rows or []:
        if any(cell not in (None, "") for cell in row):
            return ""
    return hint


def list_samples(samples_dir: Path) -> list[tuple[str, str]]:
    """(label, path) for each bundled sample audio file; empty when the dir is missing."""
    if not samples_dir.is_dir():
        return []
    files = sorted(p for p in samples_dir.iterdir() if p.suffix.lower() in SAMPLE_SUFFIXES)
    return [(p.name, str(p)) for p in files]
