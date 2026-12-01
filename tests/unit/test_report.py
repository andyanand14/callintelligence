"""Report agent: `compile_report`, PDF and JSON output (REQ-RPT-02/03/04, SEC-05, P11)."""

import json
import re
from typing import Any

import pytest

from src.agents.qa_scoring import DIMENSION_WEIGHTS
from src.agents.report import compile_report, generate_report_json, generate_report_pdf
from src.graph.state import (
    ActionItem,
    AudioProperties,
    CallReport,
    ComplianceFlag,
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

CALL_ID = "3f2b8c1e-6a4d-4e0b-9c7a-1d2e3f4a5b6c"
OTHER_ID = "7a1d2c3b-5e4f-4a6b-8c9d-0e1f2a3b4c5d"
HASH = "ab" * 32
REDACTED_TEXT = "my number is [REDACTED_SSN] thanks"
RAW_TEXT = "my number is 123-45-6789 thanks"


def _intake(call_id: str = CALL_ID) -> IntakeResult:
    return IntakeResult(
        call_id=call_id,
        validation_passed=True,
        audio_path="/private/tmp/call-secret-path.wav",
        audio_hash=HASH,
        properties=AudioProperties(
            duration_seconds=10.0, sample_rate=16000, channels=1, format="wav"
        ),
        pii_scan=PIIScanResult(pii_detected=False, fields=[]),
    )


def _transcript(text: str = REDACTED_TEXT, call_id: str = CALL_ID) -> TranscriptionResult:
    seg = TranscriptionSegment(
        start=0.0, end=2.0, speaker="Customer", text=text, confidence=0.9, low_confidence=False
    )
    return TranscriptionResult(
        call_id=call_id,
        audio_hash=HASH,
        segments=[seg],
        full_text=text,
        language="en",
        duration=10.0,
        avg_confidence=0.9,
        low_quality=False,
        cached=False,
    )


def _summary(
    call_id: str = CALL_ID, purpose: str = "Billing question about a double charge"
) -> SummaryResult:
    return SummaryResult(
        call_id=call_id,
        call_purpose=purpose,
        key_discussion_points=["Charge seen twice", "Refund offered", "Customer agreed"],
        action_items=[ActionItem(description="Issue refund", owner="Agent", deadline="Friday")],
        resolution_status=ResolutionStatus.RESOLVED,
        sentiment_trajectory="Frustrated to satisfied",
        entities=[],
    )


def _qa(call_id: str = CALL_ID, flags: list[ComplianceFlag] | None = None) -> QAScoreResult:
    dim = QADimensionScore(score=4, justification="Clear at 00:05.")
    return QAScoreResult(
        call_id=call_id,
        professionalism=dim,
        empathy=dim,
        problem_resolution=dim,
        compliance=dim,
        communication_clarity=dim,
        compliance_flags=flags or [],
        overall_score=4.0,
    )


def _state(**over: Any) -> PipelineState:
    redacted = _transcript()
    base: dict[str, Any] = {
        "intake": _intake(),
        "transcription": redacted,
        "redacted": redacted,
        "summary": _summary(),
        "qa_scores": _qa(),
        "status": "completed",
        "started_at": 100.0,
    }
    return {**base, **over}  # type: ignore[return-value]


def _report(**over: Any) -> CallReport:
    return compile_report(_state(**over))


def _pdf_text(pdf: bytes) -> str:
    """Page text with the `) Tj (` splits that ReportLab inserts around `<`, `>` removed."""
    return re.sub(r"\)\s*Tj\s*\(", "", pdf.decode("latin-1"))


def test_mf_1_call_id_throughout() -> None:
    report = _report()
    assert report.call_id == CALL_ID
    assert report.intake.call_id == report.summary.call_id == report.qa.call_id == CALL_ID  # type: ignore[union-attr]
    assert report.transcription is not None and report.transcription.call_id == CALL_ID


@pytest.mark.parametrize(
    "over",
    [
        {"summary": _summary(OTHER_ID)},
        {"qa_scores": _qa(OTHER_ID)},
        {"transcription": _transcript(call_id=OTHER_ID)},
    ],
)
def test_compile_rejects_mismatched_call_id(over: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="call_id"):
        _report(**over)


def test_compile_drops_unredacted_transcript() -> None:
    raw = _transcript(RAW_TEXT)
    report = compile_report(_state(transcription=raw, redacted=False))
    assert report.transcription is None
    assert "123-45-6789" not in generate_report_json(report)


def test_compile_keeps_transcript_when_redacted() -> None:
    assert _report().transcription is not None


def test_compile_clears_audio_path() -> None:
    report = _report()
    assert report.intake.audio_path is None
    assert "call-secret-path" not in generate_report_json(report)


def test_compile_clears_audio_hash() -> None:
    """The downloaded report carries no content hash; the cache keeps its own copy."""
    report = _report()
    assert report.intake.audio_hash is None
    assert json.loads(generate_report_json(report))["intake"]["audio_hash"] is None


def test_compile_status_error_and_processing_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.agents.report.time.monotonic", lambda: 107.5)
    report = _report(status="flagged_for_review", error="boom")
    assert report.status == "flagged_for_review"
    assert report.error == "boom"
    assert report.processing_seconds == pytest.approx(7.5)


def test_compile_without_started_at_gives_zero() -> None:
    state = _state()
    del state["started_at"]
    assert compile_report(state).processing_seconds == 0.0


def test_compile_failed_state_without_results() -> None:
    state: PipelineState = {"intake": _intake(), "status": "failed", "error": "bad audio"}
    report = compile_report(state)
    assert report.status == "failed"
    assert report.summary is None and report.qa is None and report.transcription is None


def test_mf_2_pdf_magic() -> None:
    assert generate_report_pdf(_report()).startswith(b"%PDF-")


def test_pdf_has_sections_scores_and_flags() -> None:
    flag = ComplianceFlag(description="No ID check", severity="high", timestamp_ref="00:10-00:20")
    pdf = _pdf_text(generate_report_pdf(compile_report(_state(qa_scores=_qa(flags=[flag])))))
    assert CALL_ID in pdf
    assert "completed" in pdf
    assert "Billing question" in pdf
    assert "Issue refund" in pdf
    for dim, weight in DIMENSION_WEIGHTS.items():
        assert dim.replace("_", " ").capitalize() in pdf
        assert f"{weight:.2f}" in pdf
    assert "4.00" in pdf
    assert "high" in pdf and "00:10-00:20" in pdf and "No ID check" in pdf


def test_pdf_no_flags_text() -> None:
    assert "No compliance issues detected." in _pdf_text(generate_report_pdf(_report()))


def test_pdf_failed_report_without_summary() -> None:
    state: PipelineState = {"intake": _intake(), "status": "failed", "error": "Unsupported format"}
    pdf = generate_report_pdf(compile_report(state))
    assert pdf.startswith(b"%PDF-")
    assert "Unsupported format" in _pdf_text(pdf)


def test_pdf_escapes_markup() -> None:
    hostile = "Refund <b>now</b> & <a href='http://x.test'>close</a> <font size=99>big</font>"
    flag = ComplianceFlag(description="<i>bad</i> & worse", severity="low", timestamp_ref="00:01")
    report = compile_report(
        _state(summary=_summary(purpose=hostile), qa_scores=_qa(flags=[flag]), error="<u>e</u> & f")
    )
    pdf = _pdf_text(generate_report_pdf(report))
    assert "<b>now</b>" in pdf
    assert "<i>bad</i>" in pdf
    assert "<u>e</u>" in pdf
    assert "<font size=99>" in pdf


def test_mf_3_json_has_call_id_and_summary() -> None:
    data = json.loads(generate_report_json(_report()))
    assert data["call_id"] == CALL_ID
    assert data["summary"]["call_purpose"].startswith("Billing")


def test_json_roundtrip() -> None:
    report = _report()
    text = generate_report_json(report)
    assert CallReport.model_validate_json(text) == report
    assert re.match(r"\{\n  ", text)
