"""Report agent: `compile_report`, PDF and JSON output (REQ-RPT-02/03/04, SEC-05, P11)."""

import json
import re
from typing import Any

import pytest

from src.agents.qa_scoring import DIMENSION_WEIGHTS
from src.agents.report import compile_report, generate_report_json, generate_report_pdf
from src.graph.state import (
    CallReport,
    ComplianceFlag,
    PipelineState,
)
from tests.helpers import (
    CALL_ID,
    RAW_TEXT,
    _intake,
    _qa,
    _report,
    _state,
    _summary,
    _transcript,
)

OTHER_ID = "7a1d2c3b-5e4f-4a6b-8c9d-0e1f2a3b4c5d"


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


def test_pdf_header_says_when_and_how_long() -> None:
    report = _report()
    pdf = _pdf_text(generate_report_pdf(report))
    assert f"Analyzed: {report.created_at:%Y-%m-%d %H:%M} UTC" in pdf
    assert f"Processing time: {report.processing_seconds:.1f} s" in pdf


def test_report_carries_masked_caller_and_department_but_never_the_file_name() -> None:
    """A saved PDF or JSON can be tied back to its call; only masked values (P11)."""
    from src.graph.state import AudioInput

    audio = AudioInput(
        audio_data=b"x",
        filename="call 123-45-6789.mp3",
        caller_id="QA-TEST-1",
        department="Billing jane@example.com",
    )
    report = _report(audio_input=audio)
    assert report.caller_id == "QA-TEST-1"
    assert report.department == "Billing [REDACTED_EMAIL]"
    pdf = _pdf_text(generate_report_pdf(report))
    assert ".mp3" not in pdf and ".mp3" not in generate_report_json(report)
    assert "Caller ID: QA-TEST-1" in pdf and "Department: Billing [REDACTED_EMAIL]" in pdf
    assert "123-45-6789" not in pdf and "jane@example.com" not in pdf
    assert '"caller_id":"QA-TEST-1"' in generate_report_json(report).replace(" ", "")


def test_pdf_shows_duration_and_leaves_out_missing_metadata() -> None:
    report = _report()
    pdf = _pdf_text(generate_report_pdf(report))
    assert "Caller ID:" not in pdf and "Department:" not in pdf
    props = report.intake.properties
    if props is not None:
        seconds = int(props.duration_seconds)
        assert f"Duration: {seconds // 60:02d}:{seconds % 60:02d}" in pdf


def test_pdf_header_without_audio_properties_has_no_duration() -> None:
    """A failed intake has no audio properties, so the header has no duration line."""
    bad = _intake().model_copy(
        update={"validation_passed": False, "validation_error": "Unsupported", "properties": None}
    )
    report = _report(intake=bad, status="failed", error="Unsupported", redacted=False)
    assert "Duration:" not in _pdf_text(generate_report_pdf(report))


def test_report_json_carries_transcript_redaction_counts() -> None:
    """The JSON says what was redacted; intake.pii_scan only covers the upload metadata."""
    report = _report()
    assert report.pii_redacted == {"SSN": 1}
    assert json.loads(generate_report_json(report))["pii_redacted"] == {"SSN": 1}
    assert _report(redacted=False).pii_redacted == {}
