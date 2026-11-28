"""Display formatters (REQ-STT-06). Pure functions; callers pass already-redacted segments."""

from collections.abc import Sequence

from src.graph.state import TranscriptionSegment

LOW_CONF_MARKER = "[LOW CONF]"


def secs_to_mmss(seconds: float) -> str:
    """Whole seconds as MM:SS (minutes may exceed 59); negatives clamp to 00:00."""
    total = max(int(seconds), 0)
    return f"{total // 60:02d}:{total % 60:02d}"


def format_transcript(segments: Sequence[TranscriptionSegment]) -> str:
    """One `[MM:SS] Speaker: text` line per segment, with `[LOW CONF]` on weak segments."""
    lines = []
    for seg in segments:
        suffix = f" {LOW_CONF_MARKER}" if seg.low_confidence else ""
        lines.append(f"[{secs_to_mmss(seg.start)}] {seg.speaker}: {seg.text}{suffix}")
    return "\n".join(lines)
