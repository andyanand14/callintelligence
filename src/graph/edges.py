"""Routing functions for the pipeline graph (SPEC §4.2).

Pure functions of state: no I/O, no logging, no mutation. Each returns one of the literal
keys that `graph/workflow.py` maps to a node name. An `error` always wins (P6), and an
injection match never reaches redaction (P2).
"""

from typing import Literal

from src.graph.state import PipelineState


def route_after_intake(state: PipelineState) -> Literal["error", "transcribe"]:
    """`error` when the state has an error or intake did not pass, else `transcribe`."""
    intake = state.get("intake")
    if state.get("error") or intake is None or not intake.validation_passed:
        return "error"
    return "transcribe"


def route_after_transcription(state: PipelineState) -> Literal["error", "injection_check"]:
    """`error` when the state has an error, else `injection_check`."""
    return "error" if state.get("error") else "injection_check"


def route_after_injection(state: PipelineState) -> Literal["error", "pii_redact"]:
    """`error` on an error or any injection match (P2), else `pii_redact`."""
    if state.get("error") or state.get("injection_matches"):
        return "error"
    return "pii_redact"


def route_after_pii(state: PipelineState) -> Literal["error", "summarize_qa"]:
    """`error` when the state has an error, else `summarize_qa`."""
    return "error" if state.get("error") else "summarize_qa"


def route_after_qa(state: PipelineState) -> Literal["error", "supervisor_review", "report"]:
    """`error` first, then `supervisor_review` on any critical flag, else `report`."""
    if state.get("error"):
        return "error"
    qa = state.get("qa_scores")
    if qa is not None and any(flag.severity == "critical" for flag in qa.compliance_flags):
        return "supervisor_review"
    return "report"
