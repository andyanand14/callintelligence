"""Routing functions (SPEC §4.2, M5 S3): every branch, exact return values; P2, P6.

Plain dict states built from the real Pydantic models.
"""

from src.graph.edges import (
    route_after_injection,
    route_after_intake,
    route_after_pii,
    route_after_qa,
    route_after_transcription,
)
from src.graph.state import ComplianceFlag, IntakeResult, PIIScanResult, PipelineState
from tests.unit.test_report import _intake, _qa


def _failed_intake() -> IntakeResult:
    return IntakeResult(
        call_id=_intake().call_id,
        validation_passed=False,
        validation_error="Unsupported audio format.",
        pii_scan=PIIScanResult(pii_detected=False, fields=[]),
    )


def _flag(severity: str) -> ComplianceFlag:
    return ComplianceFlag(description="No ID check", severity=severity, timestamp_ref="00:10")  # type: ignore[arg-type]


# --- intake ---


def test_mf_5_intake_routing() -> None:
    assert route_after_intake({"intake": _intake()}) == "transcribe"
    assert route_after_intake({"intake": _failed_intake()}) == "error"


def test_intake_error_wins_over_a_passed_intake() -> None:
    assert route_after_intake({"intake": _intake(), "error": "boom"}) == "error"


def test_intake_missing_result_routes_to_error() -> None:
    assert route_after_intake({}) == "error"


# --- transcription and PII (error or continue) ---


def test_after_transcription() -> None:
    assert route_after_transcription({}) == "injection_check"
    assert route_after_transcription({"error": None}) == "injection_check"
    assert route_after_transcription({"error": "no speech"}) == "error"


def test_after_pii() -> None:
    assert route_after_pii({}) == "summarize_qa"
    assert route_after_pii({"error": None, "redacted": True}) == "summarize_qa"
    assert route_after_pii({"error": "failed"}) == "error"


# --- injection (P2) ---


def test_after_injection_clean_goes_to_pii() -> None:
    assert route_after_injection({"injection_matches": []}) == "pii_redact"
    assert route_after_injection({}) == "pii_redact"


def test_after_injection_match_goes_to_error() -> None:
    assert route_after_injection({"injection_matches": ["ignore_previous"]}) == "error"


def test_after_injection_error_goes_to_error() -> None:
    assert route_after_injection({"error": "x", "injection_matches": []}) == "error"


# --- QA (P6: error wins) ---


def test_mf_6_qa_routing() -> None:
    cases: list[tuple[list[ComplianceFlag], str]] = [
        ([_flag("critical")], "supervisor_review"),
        ([_flag("high"), _flag("medium"), _flag("low")], "report"),
        ([_flag("high"), _flag("critical")], "supervisor_review"),
        ([], "report"),
    ]
    for flags, expected in cases:
        state: PipelineState = {"qa_scores": _qa(flags=flags)}
        assert route_after_qa(state) == expected, [f.severity for f in flags]


def test_qa_error_wins_over_a_critical_flag() -> None:
    state: PipelineState = {"qa_scores": _qa(flags=[_flag("critical")]), "error": "LLM failed"}
    assert route_after_qa(state) == "error"


def test_qa_without_scores_goes_to_report() -> None:
    assert route_after_qa({}) == "report"


def test_edges_do_not_mutate_state() -> None:
    state: PipelineState = {"intake": _intake(), "injection_matches": ["a"], "error": None}
    before = dict(state)
    for fn in (
        route_after_intake,
        route_after_transcription,
        route_after_injection,
        route_after_pii,
        route_after_qa,
    ):
        fn(state)
    assert state == before
