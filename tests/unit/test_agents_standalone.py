"""Agents run standalone: no globals, no graph, no services (REQ-ARC-07)."""

import ast
from pathlib import Path

import src.agents.intake as intake_mod
import src.agents.transcription as tr_mod
from src.agents.intake import run_intake
from src.graph.state import AudioInput, IntakeResult
from tests.conftest import make_wav_bytes


def test_run_intake_standalone() -> None:
    res = run_intake(AudioInput(audio_data=make_wav_bytes(1.0), filename="a.wav"))
    assert isinstance(res, IntakeResult)
    assert res.validation_passed


def test_intake_has_no_module_level_mutable_state() -> None:
    tree = ast.parse(Path(intake_mod.__file__).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            assert not isinstance(
                node.value, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp
            ), ast.dump(node)[:80]


def test_transcription_module_state_is_only_the_guarded_singleton() -> None:
    """The one allowed exception to no-module-state is the Whisper singleton (REQ-STT-01)."""
    tree = ast.parse(Path(tr_mod.__file__).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            assert not isinstance(
                node.value, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp
            ), ast.dump(node)[:80]
    assert tr_mod._model_size is None or isinstance(tr_mod._model_size, str)


def test_transcription_imports_no_upper_layer() -> None:
    tree = ast.parse(Path(tr_mod.__file__).read_text())
    mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {m for m in mods if m.startswith(("src.services", "src.ui", "src.graph.workflow"))}


def test_summarization_and_qa_run_standalone_without_graph_or_services() -> None:
    import json

    from src.agents.qa_scoring import QALLMOutput, run_qa_scoring
    from src.agents.summarization import run_summarization
    from src.graph.state import QAScoreResult, SummaryResult, TranscriptionResult
    from src.utils.config import load_config
    from src.utils.llm_factory import MockChatModel

    cfg = load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    seg = {
        "start": 0.0,
        "end": 1.0,
        "speaker": "Agent",
        "text": "Hello.",
        "confidence": 0.9,
        "low_confidence": False,
    }
    transcript = TranscriptionResult.model_validate(
        {
            "call_id": "c-1",
            "audio_hash": "a" * 64,
            "segments": [seg],
            "full_text": "Hello.",
            "language": "en",
            "duration": 1.0,
            "avg_confidence": 0.9,
            "low_quality": False,
            "cached": False,
        }
    )
    llm = MockChatModel()
    summary = run_summarization(transcript, llm, config=cfg)
    qa = run_qa_scoring(transcript, summary, llm, config=cfg)
    assert isinstance(summary, SummaryResult)
    assert isinstance(qa, QAScoreResult)
    assert QALLMOutput.__name__ == "QALLMOutput"
    assert json.loads(qa.model_dump_json())["call_id"] == "c-1"


def test_summarization_module_imports_no_upper_layer() -> None:
    import src.agents.summarization as mod

    tree = ast.parse(Path(mod.__file__).read_text())
    names = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {m for m in names if m.startswith(("src.services", "src.ui", "src.graph.workflow"))}


def test_report_agent_runs_standalone_without_graph_or_services() -> None:
    """compile_report and the renderers need only state models (REQ-ARC-07)."""
    import src.agents.report as report_mod
    from src.agents.report import compile_report, generate_report_json, generate_report_pdf
    from src.graph.state import AudioProperties, IntakeResult, PIIScanResult

    intake = IntakeResult(
        call_id="3f2b8c1e-6a4d-4e0b-9c7a-1d2e3f4a5b6c",
        validation_passed=True,
        audio_hash="ab" * 32,
        properties=AudioProperties(
            duration_seconds=1.0, sample_rate=16000, channels=1, format="wav"
        ),
        pii_scan=PIIScanResult(pii_detected=False, fields=[]),
    )
    report = compile_report({"intake": intake, "status": "completed"})
    assert generate_report_pdf(report).startswith(b"%PDF-")
    assert '"call_id"' in generate_report_json(report)
    tree = ast.parse(Path(report_mod.__file__).read_text())
    mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {m for m in mods if m.startswith(("src.services", "src.ui", "src.graph.workflow"))}
