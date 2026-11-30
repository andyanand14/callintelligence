"""M5 S5: one failure per node, isolated (REQ-ARC-04, P6, P11).

Each case makes the function a node calls raise (the closure is not patched), then runs the real
compiled graph on a real SQLite file. The call must end `failed` with that node's fixed message,
write exactly one terminal audit row, and leak neither the exception text nor a traceback.
"""

import logging
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

import src.agents.intake as intake_mod
import src.agents.report as report_mod
import src.agents.summarization as summ_mod
import src.agents.transcription as tr
from src.database.connection import session_scope
from src.database.models import AuditLogEntry
from src.graph.workflow import compile_workflow
from src.services.pipeline import process_call
from src.utils.config import load_config
from src.utils.llm_factory import get_llm
from tests.unit.test_transcription import fake_model, seg

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
DIALOGUE = ["Thank you for calling.", "I was charged twice.", "Let me check that for you."]
TERMINAL_ROWS = {"completed", "flagged_for_review", "pipeline_failed"}
SECRET = "secret detail from the provider"


def _boom(*_a: object, **_k: object):
    raise RuntimeError(SECRET)


# case -> (module, attribute that the node calls, sample, fixed message)
CASES = {
    "intake": (intake_mod, "validate_audio_file", "01_normal.mp3", intake_mod._SAFE_ERROR),
    "transcribe": (
        tr,
        "run_transcription",
        "01_normal.mp3",
        tr.TRANSCRIPTION_FAILED_ERROR,
    ),
    "injection": (tr, "detect_injection", "01_normal.mp3", tr.INJECTION_CHECK_FAILED_ERROR),
    "pii": (tr, "redact_transcript", "01_normal.mp3", tr.PII_REDACTION_FAILED_ERROR),
    "summarize_qa": (
        summ_mod,
        "run_summarization",
        "01_normal.mp3",
        summ_mod.GENERIC_ANALYSIS_ERROR,
    ),
    "report": (report_mod, "compile_report", "01_normal.mp3", report_mod.REPORT_FAILED_ERROR),
    # a critical flag routes to the supervisor node, which builds the same report
    "supervisor": (
        report_mod,
        "compile_report",
        "05_critical_violation.mp3",
        report_mod.REPORT_FAILED_ERROR,
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_node_failure(
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module, attr, sample, message = CASES[case]
    model = fake_model([seg(t, i * 3.0, i * 3.0 + 2) for i, t in enumerate(DIALOGUE)])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    monkeypatch.setattr(module, attr, _boom)
    config = load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    workflow = compile_workflow(config, db_engine, llm_factory=get_llm)
    caplog.set_level(logging.DEBUG)

    result = process_call(SAMPLES / sample, workflow=workflow, config=config, db_engine=db_engine)

    assert result.status == "failed"
    assert result.reason == message
    assert [a for a in result.audit_actions if a in TERMINAL_ROWS] == ["pipeline_failed"]
    assert (result.pdf_path, result.json_path) == (None, None)
    with session_scope(db_engine) as s:
        audit = " ".join(f"{r.action} {r.details}" for r in s.scalars(select(AuditLogEntry)))
    surfaces = repr(result) + caplog.text + audit
    assert SECRET not in surfaces
    assert "Traceback" not in surfaces
    assert "RuntimeError: " not in surfaces
