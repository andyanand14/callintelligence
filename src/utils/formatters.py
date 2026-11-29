"""Display and LLM-input formatters (REQ-STT-06, REQ-LLM-08, SPEC §17).

Pure functions with no logging; callers pass already-redacted segments (P1, P11).
"""

import json
import re
from collections.abc import Sequence

from src.graph.state import QAScoreResult, SummaryResult, TranscriptionSegment

LOW_CONF_MARKER = "[LOW CONF]"
_MD_SPECIAL = frozenset("\\`*_[]()<>#|")
# An opening or closing <transcript> or <summary> tag, in any case, with stray spaces.
_DELIMITER_RE = re.compile(r"<(\s*/?\s*(?:transcript|summary)\b[^>]*)>", re.IGNORECASE)
# Display copy of qa_scoring.DIMENSION_WEIGHTS (utils may not import agents); a test pins them.
_QA_ROWS = (
    ("professionalism", "Professionalism", 15),
    ("empathy", "Empathy", 20),
    ("problem_resolution", "Problem resolution", 30),
    ("compliance", "Compliance", 20),
    ("communication_clarity", "Communication clarity", 15),
)
_SEVERITY_ICONS = {"low": "ℹ️", "medium": "⚠️", "high": "🔶", "critical": "🔴"}
_NONE_RECORDED = "- None recorded"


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


def _defuse(text: str) -> str:
    return _DELIMITER_RE.sub(r"(\1)", text)


def format_llm_transcript(
    segments: Sequence[TranscriptionSegment], max_chars: int
) -> tuple[str, int, int]:
    """Untrusted-data block for the LLM: ``[MM:SS-MM:SS] Speaker: text`` lines in <transcript> tags.

    A delimiter typed into the speech is defused (its angle brackets become parentheses) so the
    text cannot close the block early. Only whole leading segments are kept within ``max_chars``;
    a truncation marker goes inside the block. Returns ``(block, kept_chars, total_chars)``,
    counted over the joined lines.
    """
    lines = [
        f"[{secs_to_mmss(seg.start)}-{secs_to_mmss(seg.end)}] {seg.speaker}: {_defuse(seg.text)}"
        for seg in segments
    ]
    total = len("\n".join(lines))
    used = 0
    count = 0
    for line in lines:
        size = used + len(line) + (1 if count else 0)
        if size > max_chars:
            break
        used = size
        count += 1
    body = lines[:count]
    if count < len(lines):
        body.append(f"[transcript truncated: kept {used} of {total} characters]")
    return "<transcript>\n" + "\n".join(body) + "\n</transcript>", used, total


def format_llm_summary(summary: SummaryResult) -> str:
    """Context block for the QA call: the summary as JSON (no ``call_id``) inside <summary> tags.

    The summary was written by a model from the untrusted transcript, so a forged delimiter in
    its strings is defused exactly as in ``format_llm_transcript``.
    """
    data = summary.model_dump(mode="json", exclude={"call_id"})
    return "<summary>\n" + _defuse(json.dumps(data, ensure_ascii=False, indent=2)) + "\n</summary>"


def escape_md(text: str) -> str:
    """Backslash-escape Markdown and HTML specials so LLM text renders as plain text (§17)."""
    return "".join(f"\\{ch}" if ch in _MD_SPECIAL else ch for ch in text)


def format_summary(summary: SummaryResult) -> str:
    """Markdown for the UI. Every LLM-written string passes through ``escape_md``."""
    points = [f"- {escape_md(p)}" for p in summary.key_discussion_points]
    actions = []
    for item in summary.action_items:
        detail = f"owner: {escape_md(item.owner)}"
        if item.deadline:
            detail += f", deadline: {escape_md(item.deadline)}"
        actions.append(f"- {escape_md(item.description)} ({detail})")
    entities = [f"- {escape_md(e.name)} ({escape_md(e.type)})" for e in summary.entities]
    sections = [
        ("Call purpose", escape_md(summary.call_purpose)),
        ("Key discussion points", "\n".join(points)),
        ("Action items", "\n".join(actions) or _NONE_RECORDED),
        ("Resolution", escape_md(summary.resolution_status.value)),
        ("Sentiment", escape_md(summary.sentiment_trajectory)),
        ("Entities", "\n".join(entities) or _NONE_RECORDED),
    ]
    return "\n\n".join(f"### {title}\n{body}" for title, body in sections)


def _cell(text: str) -> str:
    """Escaped, single-line text for a Markdown table cell."""
    return escape_md(" ".join(text.split()))


def format_qa(qa: QAScoreResult) -> str:
    """Markdown for the UI: overall score, a five-row table, then the compliance flags (§17)."""
    rows = [
        f"| {label} | {weight}% | {getattr(qa, field).score} | "
        f"{_cell(getattr(qa, field).justification)} |"
        for field, label, weight in _QA_ROWS
    ]
    table = "\n".join(
        ["| Dimension | Weight | Score | Justification |", "|---|---|---|---|", *rows]
    )
    flags = [
        f"- {_SEVERITY_ICONS[f.severity]} **{f.severity}** ({escape_md(f.timestamp_ref)}): "
        f"{escape_md(f.description)}"
        for f in qa.compliance_flags
    ]
    sections = [
        ("Overall score", f"**{qa.overall_score:.2f}** / 5"),
        ("Scores", table),
        ("Compliance flags", "\n".join(flags) or "No compliance issues detected."),
    ]
    return "\n\n".join(f"### {title}\n{body}" for title, body in sections)
