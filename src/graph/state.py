"""Pipeline data contracts (SPEC §5).

This is a leaf module: it imports only pydantic and the standard library, so every
layer can depend on it without cycles. Models are added by milestone (SPEC §5):
`AudioInput` and `AudioProperties` at M1, the rest at M2.
"""

import re
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_MMSS = r"[0-9]{2}:[0-9]{2}"
_MMSS_RE = re.compile(_MMSS)
_TIMESTAMP_REF_RE = re.compile(rf"{_MMSS}(?:-{_MMSS})?")

CallStatus = Literal["processing", "completed", "flagged_for_review", "failed"]


class AudioProperties(BaseModel):
    """Duration, sample rate, channels and format of a validated audio file."""

    model_config = ConfigDict(frozen=True)

    duration_seconds: float = Field(ge=0)
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    format: Literal["wav", "mp3", "flac", "m4a"]


class AudioInput(BaseModel):
    """An uploaded call recording plus optional caller metadata."""

    audio_data: bytes
    filename: str
    caller_id: str | None = None
    department: str | None = None
    timestamp: datetime | None = None


class PIIScanResult(BaseModel):
    """Whether PII was found in the transcript, and which field kinds (never the values)."""

    pii_detected: bool
    fields: list[str]


class IntakeResult(BaseModel):
    """Outcome of audio intake validation."""

    call_id: str
    validation_passed: bool
    validation_error: str | None = None
    audio_path: str | None = None
    audio_hash: str | None = None
    properties: AudioProperties | None = None
    pii_scan: PIIScanResult

    @field_validator("call_id")
    @classmethod
    def _call_id_is_uuid4(cls, value: str) -> str:
        try:
            parsed = uuid.UUID(value)
        except ValueError as exc:
            raise ValueError("call_id must be a UUID4 string") from exc
        if parsed.version != 4:
            raise ValueError("call_id must be a UUID4 string")
        return value

    @model_validator(mode="after")
    def _check_outcome_fields(self) -> "IntakeResult":
        if self.validation_passed and self.properties is None:
            raise ValueError("properties is required when validation_passed is True")
        if not self.validation_passed and not self.validation_error:
            raise ValueError("validation_error is required when validation_passed is False")
        return self


class TranscriptionSegment(BaseModel):
    """One speaker-labelled stretch of transcribed speech."""

    start: float
    end: float
    speaker: Literal["Agent", "Customer"]
    text: str
    confidence: float = Field(ge=0, le=1)
    low_confidence: bool


class TranscriptionResult(BaseModel):
    """Full transcript with segments and quality indicators."""

    call_id: str
    audio_hash: str
    segments: list[TranscriptionSegment]
    full_text: str
    language: str
    duration: float
    avg_confidence: float
    low_quality: bool
    cached: bool


class ResolutionStatus(StrEnum):
    """How the call ended."""

    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    ESCALATED = "escalated"


class ActionItem(BaseModel):
    """A follow-up task named in the call."""

    description: str
    owner: str
    deadline: str | None = None


class Entity(BaseModel):
    """A named entity mentioned in the call."""

    name: str
    type: str


class SummaryResult(BaseModel):
    """Structured call summary."""

    call_id: str
    call_purpose: str
    key_discussion_points: list[str] = Field(min_length=3, max_length=7)
    action_items: list[ActionItem]
    resolution_status: ResolutionStatus
    sentiment_trajectory: str
    entities: list[Entity]


class QADimensionScore(BaseModel):
    """A 1-5 score for one QA dimension, justified with a MM:SS citation."""

    score: int = Field(ge=1, le=5)
    justification: str

    @field_validator("justification")
    @classmethod
    def _cites_timestamp(cls, value: str) -> str:
        if not _MMSS_RE.search(value):
            raise ValueError("justification must cite at least one MM:SS timestamp")
        return value


class ComplianceFlag(BaseModel):
    """A compliance concern anchored to a point or range in the call."""

    description: str
    severity: Literal["low", "medium", "high", "critical"]
    timestamp_ref: str

    @field_validator("timestamp_ref")
    @classmethod
    def _valid_ref(cls, value: str) -> str:
        if not _TIMESTAMP_REF_RE.fullmatch(value):
            raise ValueError("timestamp_ref must be MM:SS or MM:SS-MM:SS")
        return value


class InjectionResult(BaseModel):
    """Prompt-injection check outcome: pattern names only, never the matched text (P11)."""

    injection_detected: bool
    matched_patterns: list[str]


class QAScoreResult(BaseModel):
    """Five-dimension QA score; `overall_score` is computed in Python (P3)."""

    call_id: str
    professionalism: QADimensionScore
    empathy: QADimensionScore
    problem_resolution: QADimensionScore
    compliance: QADimensionScore
    communication_clarity: QADimensionScore
    compliance_flags: list[ComplianceFlag]
    overall_score: float = Field(ge=1.0, le=5.0)


class CallReport(BaseModel):
    """The final report for one call (SPEC §4.3 status values).

    `transcription` is optional (SPEC v1.30): a call that fails intake never
    reaches transcription.
    """

    call_id: str
    status: CallStatus
    intake: IntakeResult
    transcription: TranscriptionResult | None = None
    summary: SummaryResult | None = None
    qa: QAScoreResult | None = None
    error: str | None = None
    processing_seconds: float
    created_at: datetime
    trace_id: str | None = None
    # v1.0.6: PII-masked caller metadata, so a saved report can be tied back to its call. The upload
    # file name is never copied into a report: a name like "jane_doe.mp3" is not pattern-masked.
    caller_id: str | None = None
    department: str | None = None
    # v1.0.7: what was redacted in the transcript, by type (counts only). `intake.pii_scan` covers
    # only the upload metadata, so without this a JSON reader could think no PII was found.
    pii_redacted: dict[str, int] = Field(default_factory=dict)


class PipelineState(TypedDict, total=False):
    """LangGraph state; `intake_step` returns a partial update, every other node a full copy."""

    session_id: str | None
    run_id: str  # uuid4 hex[:12], correlates one run's log lines (REQ-OBS-04); not stored
    audio_input: AudioInput
    intake: IntakeResult
    transcription: TranscriptionResult
    injection_matches: list[str]
    redacted: bool
    summary: SummaryResult
    qa_scores: QAScoreResult
    report: CallReport
    error: str | None
    status: CallStatus
    started_at: float  # time.monotonic() when the call began (ADR-020)
