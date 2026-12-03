"""View types and Markdown formatters for the Analyze tab (SPEC §5, §6; ADR-022).

Split out of `services/pipeline.py` at M7: view helpers. The format functions are pure; the
sample listing reads the samples folder. It imports no database, engine, graph or agent code.
Text it renders is redacted or masked already (P11); nothing here reads the upload.
"""

from dataclasses import dataclass, field
from pathlib import Path

from src.utils.config import Config


def default_samples_dir(module_file: str | Path = __file__) -> Path:
    """`data/samples` in the source tree, else under the working dir (the installed image)."""
    in_tree = Path(module_file).resolve().parents[2] / "data" / "samples"
    return in_tree if in_tree.is_dir() else Path.cwd() / "data" / "samples"


SAMPLES_DIR = default_samples_dir()
SAMPLE_SUFFIXES = (".mp3", ".wav", ".flac", ".m4a", ".ogg")
CRITICAL_NOTE = "Critical compliance flag — flagged for supervisor review"


@dataclass(frozen=True)
class AudioView:
    """What the Analyze tab shows for one audio file (SPEC §5)."""

    format: str | None = None
    duration_seconds: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    error: str | None = None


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


def _metadata_pii(view: PipelineResult) -> str:
    """The metadata PII line. It covers the filename and caller fields only; transcript
    redactions are the separate `Redacted` line, so say so when the two differ."""
    if view.pii_fields:
        return ", ".join(view.pii_fields)
    return "none (metadata; see Redacted)" if view.redaction_counts else "none"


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
            f"- **PII detected:** {_metadata_pii(view)}",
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
