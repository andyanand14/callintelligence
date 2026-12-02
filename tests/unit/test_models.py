"""Data contracts (SPEC §5): M1 audio models and the M2 pipeline models.

[MF] (the milestones doc) calls this file ``test_state.py``; the module under test is
``src/graph/state.py``.
"""

import typing
from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from src.graph import state
from src.graph.state import (
    ActionItem,
    AudioInput,
    AudioProperties,
    CallReport,
    ComplianceFlag,
    Entity,
    InjectionResult,
    IntakeResult,
    PIIScanResult,
    PipelineState,
    QADimensionScore,
    QAScoreResult,
    ResolutionStatus,
    SummaryResult,
    TranscriptionResult,
    TranscriptionSegment,
)

NOW = datetime(2026, 1, 1, 12, 0, 0)


def _props() -> AudioProperties:
    return AudioProperties(duration_seconds=1.0, sample_rate=16000, channels=1, format="wav")


def _segment(**over: Any) -> TranscriptionSegment:
    base: dict[str, Any] = {
        "start": 0.0,
        "end": 1.0,
        "speaker": "Agent",
        "text": "hello",
        "confidence": 0.9,
        "low_confidence": False,
    }
    return TranscriptionSegment(**{**base, **over})


def _transcription(**over: Any) -> TranscriptionResult:
    base: dict[str, Any] = {
        "call_id": str(uuid4()),
        "audio_hash": "ab" * 32,
        "segments": [_segment()],
        "full_text": "hello",
        "language": "en",
        "duration": 1.0,
        "avg_confidence": 0.9,
        "low_quality": False,
        "cached": False,
    }
    return TranscriptionResult(**{**base, **over})


def _intake(**over: Any) -> IntakeResult:
    base: dict[str, Any] = {
        "call_id": str(uuid4()),
        "validation_passed": True,
        "properties": _props(),
        "pii_scan": PIIScanResult(pii_detected=False, fields=[]),
    }
    return IntakeResult(**{**base, **over})


def _dim(**over: Any) -> QADimensionScore:
    base: dict[str, Any] = {"score": 3, "justification": "Agent greeted at 00:05."}
    return QADimensionScore(**{**base, **over})


def _qa(**over: Any) -> QAScoreResult:
    base: dict[str, Any] = {
        "call_id": str(uuid4()),
        "professionalism": _dim(),
        "empathy": _dim(),
        "problem_resolution": _dim(),
        "compliance": _dim(),
        "communication_clarity": _dim(),
        "compliance_flags": [],
        "overall_score": 3.0,
    }
    return QAScoreResult(**{**base, **over})


def _summary(points: int = 3, **over: Any) -> SummaryResult:
    base: dict[str, Any] = {
        "call_id": str(uuid4()),
        "call_purpose": "billing question",
        "key_discussion_points": [f"point {i}" for i in range(points)],
        "action_items": [ActionItem(description="refund", owner="Agent", deadline=None)],
        "resolution_status": ResolutionStatus.RESOLVED,
        "sentiment_trajectory": "negative to positive",
        "entities": [Entity(name="Acme", type="ORG")],
    }
    return SummaryResult(**{**base, **over})


# ---- M1 models ---------------------------------------------------------------------


def test_valid_properties() -> None:
    p = AudioProperties(duration_seconds=0, sample_rate=16000, channels=1, format="wav")
    assert p.format == "wav"


def test_properties_reject_bad_values() -> None:
    ok = {"duration_seconds": 1.0, "sample_rate": 16000, "channels": 1, "format": "wav"}
    for bad in (
        {"duration_seconds": -0.1},
        {"sample_rate": 0},
        {"channels": 0},
        {"format": "ogg"},
    ):
        with pytest.raises(ValidationError):
            AudioProperties(**{**ok, **bad})


def test_properties_frozen() -> None:
    p = AudioProperties(duration_seconds=1.0, sample_rate=8000, channels=2, format="mp3")
    with pytest.raises(ValidationError):
        p.channels = 1


def test_audio_input_defaults_and_fields() -> None:
    a = AudioInput(audio_data=b"x", filename="a.wav")
    assert a.caller_id is None
    assert a.department is None
    assert a.timestamp is None
    when = datetime(2026, 1, 1)
    b = AudioInput(
        audio_data=b"x", filename="a.wav", caller_id="c1", department="d", timestamp=when
    )
    assert b.timestamp == when


def test_audio_input_requires_bytes_and_name() -> None:
    with pytest.raises(ValidationError):
        AudioInput(filename="a.wav")  # type: ignore[call-arg]


# ---- Module shape ------------------------------------------------------------------


def test_exactly_fourteen_models_plus_enum() -> None:
    models = {
        name
        for name, obj in vars(state).items()
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == state.__name__
    }
    assert len(models) == 14, sorted(models)
    assert issubclass(ResolutionStatus, str)
    assert not issubclass(ResolutionStatus, BaseModel)


def test_pipeline_state_keys_match_spec() -> None:
    expected = {
        "session_id",
        "audio_input",
        "intake",
        "transcription",
        "injection_matches",
        "redacted",
        "summary",
        "qa_scores",
        "report",
        "error",
        "status",
        "started_at",
        "run_id",
    }
    assert set(typing.get_type_hints(PipelineState)) == expected
    assert set(PipelineState.__annotations__) == expected
    assert PipelineState.__total__ is False
    assert PipelineState() == {}


# ---- [MF] self-check ---------------------------------------------------------------


def test_mf_confidence_above_one_rejected() -> None:
    with pytest.raises(ValidationError):
        _segment(confidence=1.5)


def test_mf_score_zero_rejected() -> None:
    with pytest.raises(ValidationError):
        QADimensionScore(score=0, justification="x at 00:10")


# ---- TranscriptionSegment / TranscriptionResult ------------------------------------


@pytest.mark.parametrize("conf", [0, 0.0, 0.5, 1, 1.0])
def test_segment_confidence_in_range(conf: float) -> None:
    assert _segment(confidence=conf).confidence == conf


@pytest.mark.parametrize("conf", [-0.01, 1.01, 1.5])
def test_segment_confidence_out_of_range(conf: float) -> None:
    with pytest.raises(ValidationError):
        _segment(confidence=conf)


def test_segment_speaker_literal() -> None:
    assert _segment(speaker="Customer").speaker == "Customer"
    with pytest.raises(ValidationError):
        _segment(speaker="Robot")


def test_transcription_result_roundtrip() -> None:
    t = _transcription()
    assert t.segments[0].text == "hello"
    assert TranscriptionResult.model_validate(t.model_dump()) == t


# ---- PIIScanResult / IntakeResult --------------------------------------------------


def test_pii_scan_result() -> None:
    r = PIIScanResult(pii_detected=True, fields=["ssn"])
    assert r.fields == ["ssn"]


def test_intake_valid_passed() -> None:
    i = _intake()
    assert i.validation_error is None
    assert i.audio_path is None
    assert i.audio_hash is None


def test_intake_valid_failed() -> None:
    i = _intake(validation_passed=False, properties=None, validation_error="too big")
    assert i.properties is None


def test_intake_passed_requires_properties() -> None:
    with pytest.raises(ValidationError, match="properties"):
        _intake(properties=None)


def test_intake_failed_requires_error() -> None:
    with pytest.raises(ValidationError, match="validation_error"):
        _intake(validation_passed=False, properties=None, validation_error=None)


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-uuid",
        "",
        "12345678-1234-1234-1234-123456789012",  # parses, but version 1
        "00000000-0000-0000-0000-000000000000",  # nil uuid, version 0
    ],
)
def test_intake_call_id_must_be_uuid4(bad: str) -> None:
    with pytest.raises(ValidationError, match="call_id"):
        _intake(call_id=bad)


def test_intake_call_id_uuid4_ok() -> None:
    cid = str(uuid4())
    assert _intake(call_id=cid).call_id == cid


# ---- Summary -----------------------------------------------------------------------


@pytest.mark.parametrize("n", [3, 4, 7])
def test_summary_points_in_range(n: int) -> None:
    assert len(_summary(points=n).key_discussion_points) == n


@pytest.mark.parametrize("n", [0, 2, 8])
def test_summary_points_out_of_range(n: int) -> None:
    with pytest.raises(ValidationError):
        _summary(points=n)


def test_resolution_status_values() -> None:
    assert [m.value for m in ResolutionStatus] == ["resolved", "unresolved", "escalated"]
    assert _summary(resolution_status="escalated").resolution_status is ResolutionStatus.ESCALATED
    with pytest.raises(ValidationError):
        _summary(resolution_status="maybe")


def test_action_item_deadline_optional() -> None:
    assert ActionItem(description="d", owner="o").deadline is None
    assert ActionItem(description="d", owner="o", deadline="Friday").deadline == "Friday"


def test_entity() -> None:
    assert Entity(name="Acme", type="ORG").type == "ORG"


# ---- QA ----------------------------------------------------------------------------


@pytest.mark.parametrize("score", [1, 2, 5])
def test_dimension_score_in_range(score: int) -> None:
    assert _dim(score=score).score == score


@pytest.mark.parametrize("score", [0, 6, -1])
def test_dimension_score_out_of_range(score: int) -> None:
    with pytest.raises(ValidationError):
        _dim(score=score)


@pytest.mark.parametrize("text", ["Empathy at 01:30 was good", "00:00", "see 12:34 and 05:06"])
def test_justification_with_timestamp(text: str) -> None:
    assert _dim(justification=text).justification == text


@pytest.mark.parametrize("text", ["", "no timestamp here", "1:30", "at 01:3", "12345"])
def test_justification_without_timestamp(text: str) -> None:
    with pytest.raises(ValidationError, match="MM:SS"):
        _dim(justification=text)


@pytest.mark.parametrize("ref", ["01:30", "00:00", "01:30-02:45"])
def test_flag_timestamp_ref_ok(ref: str) -> None:
    f = ComplianceFlag(description="d", severity="low", timestamp_ref=ref)
    assert f.timestamp_ref == ref


@pytest.mark.parametrize(
    "ref", ["", "1:30", "01:3", "01:30-", "01:30-2:45", "at 01:30", "01:30 ", "01:30-02:45-03:00"]
)
def test_flag_timestamp_ref_bad(ref: str) -> None:
    with pytest.raises(ValidationError):
        ComplianceFlag(description="d", severity="low", timestamp_ref=ref)


@pytest.mark.parametrize("sev", ["low", "medium", "high", "critical"])
def test_flag_severity_ok(sev: str) -> None:
    assert ComplianceFlag(description="d", severity=sev, timestamp_ref="00:01").severity == sev  # type: ignore[arg-type]


@pytest.mark.parametrize("sev", ["urgent", "LOW", ""])
def test_flag_severity_bad(sev: str) -> None:
    with pytest.raises(ValidationError):
        ComplianceFlag(description="d", severity=sev, timestamp_ref="00:01")  # type: ignore[arg-type]


def test_injection_result() -> None:
    r = InjectionResult(injection_detected=True, matched_patterns=["ignore_previous"])
    assert r.matched_patterns == ["ignore_previous"]


@pytest.mark.parametrize("overall", [1.0, 3.25, 5.0])
def test_overall_score_in_range(overall: float) -> None:
    assert _qa(overall_score=overall).overall_score == overall


@pytest.mark.parametrize("overall", [0.99, 5.01, 0.0, 6.0])
def test_overall_score_out_of_range(overall: float) -> None:
    with pytest.raises(ValidationError):
        _qa(overall_score=overall)


def test_qa_requires_all_five_dimensions() -> None:
    fields = QAScoreResult.model_fields
    for name in (
        "professionalism",
        "empathy",
        "problem_resolution",
        "compliance",
        "communication_clarity",
        "compliance_flags",
    ):
        assert name in fields
    with pytest.raises(ValidationError):
        QAScoreResult(call_id=str(uuid4()), overall_score=3.0)  # type: ignore[call-arg]


# ---- CallReport --------------------------------------------------------------------


@pytest.mark.parametrize("status", ["processing", "completed", "flagged_for_review", "failed"])
def test_report_status_values(status: str) -> None:
    r = CallReport(
        call_id=str(uuid4()),
        status=status,  # type: ignore[arg-type]
        intake=_intake(),
        processing_seconds=1.5,
        created_at=NOW,
    )
    assert r.status == status


def test_report_defaults_and_bad_status() -> None:
    kw: dict[str, Any] = {
        "call_id": str(uuid4()),
        "intake": _intake(),
        "processing_seconds": 0.0,
        "created_at": NOW,
    }
    r = CallReport(status="failed", **kw)
    assert r.transcription is None
    assert r.summary is None
    assert r.qa is None
    assert r.error is None
    assert r.trace_id is None
    with pytest.raises(ValidationError):
        CallReport(status="done", **kw)  # type: ignore[arg-type]


def test_report_full() -> None:
    cid = str(uuid4())
    r = CallReport(
        call_id=cid,
        status="completed",
        intake=_intake(),
        transcription=_transcription(),
        summary=_summary(),
        qa=_qa(),
        processing_seconds=2.0,
        created_at=NOW,
        trace_id="t1",
    )
    assert CallReport.model_validate_json(r.model_dump_json()) == r


# ---- REQ-TST-04: every one of the 14 models, one valid and one invalid construction ------------

_UUID = "6f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b"
_PROPS = {"duration_seconds": 1.5, "sample_rate": 16000, "channels": 1, "format": "wav"}
_SEGMENT = {
    "start": 0.0,
    "end": 1.0,
    "speaker": "Agent",
    "text": "Hello",
    "confidence": 0.9,
    "low_confidence": False,
}
_TRANSCRIPT = {
    "call_id": _UUID,
    "audio_hash": "h",
    "segments": [_SEGMENT],
    "full_text": "Hello",
    "language": "en",
    "duration": 1.0,
    "avg_confidence": 0.9,
    "low_quality": False,
    "cached": False,
}
_INTAKE = {
    "call_id": _UUID,
    "validation_passed": True,
    "properties": _PROPS,
    "pii_scan": {"pii_detected": False, "fields": []},
}
_SUMMARY = {
    "call_id": _UUID,
    "call_purpose": "billing",
    "key_discussion_points": ["a", "b", "c"],
    "action_items": [{"description": "call back", "owner": "Agent"}],
    "resolution_status": "resolved",
    "sentiment_trajectory": "improving",
    "entities": [{"name": "Acme", "type": "org"}],
}
_DIM = {"score": 4, "justification": "Clear at 00:10"}
_QA = {
    "call_id": _UUID,
    "professionalism": _DIM,
    "empathy": _DIM,
    "problem_resolution": _DIM,
    "compliance": _DIM,
    "communication_clarity": _DIM,
    "compliance_flags": [{"description": "d", "severity": "low", "timestamp_ref": "00:10"}],
    "overall_score": 4.0,
}
_REPORT = {
    "call_id": _UUID,
    "status": "completed",
    "intake": _INTAKE,
    "processing_seconds": 1.0,
    "created_at": "2026-01-01T00:00:00",
}
# model -> (valid kwargs, invalid kwargs)
_MODEL_CASES: dict[type[BaseModel], tuple[dict[str, Any], dict[str, Any]]] = {
    AudioProperties: (_PROPS, {**_PROPS, "format": "ogg"}),
    AudioInput: ({"audio_data": b"x", "filename": "a.wav"}, {"audio_data": "text"}),
    PIIScanResult: ({"pii_detected": True, "fields": ["SSN"]}, {"pii_detected": True}),
    IntakeResult: (_INTAKE, {**_INTAKE, "call_id": "not-a-uuid"}),
    state.TranscriptionSegment: (_SEGMENT, {**_SEGMENT, "speaker": "Robot"}),
    state.TranscriptionResult: (_TRANSCRIPT, {**_TRANSCRIPT, "segments": "none"}),
    ActionItem: ({"description": "d", "owner": "o"}, {"description": "d"}),
    Entity: ({"name": "n", "type": "t"}, {"name": "n"}),
    SummaryResult: (_SUMMARY, {**_SUMMARY, "key_discussion_points": ["a"]}),
    QADimensionScore: (_DIM, {"score": 5, "justification": "no timestamp"}),
    ComplianceFlag: (
        {"description": "d", "severity": "high", "timestamp_ref": "00:10"},
        {"description": "d", "severity": "huge", "timestamp_ref": "01:00"},
    ),
    InjectionResult: (
        {"injection_detected": False, "matched_patterns": []},
        {"injection_detected": "maybe", "matched_patterns": []},
    ),
    QAScoreResult: (_QA, {**_QA, "overall_score": 9.0}),
    CallReport: (_REPORT, {**_REPORT, "status": "unknown"}),
}


def test_the_case_table_covers_all_fourteen_models() -> None:
    declared = {
        obj
        for obj in vars(state).values()
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == state.__name__
    }
    assert set(_MODEL_CASES) == declared
    assert len(_MODEL_CASES) == 14


@pytest.mark.parametrize("model", list(_MODEL_CASES), ids=lambda m: m.__name__)
def test_every_model_valid_and_invalid(model: type[BaseModel]) -> None:
    valid, invalid = _MODEL_CASES[model]
    assert isinstance(model(**valid), model)
    with pytest.raises(ValidationError):
        model(**invalid)
