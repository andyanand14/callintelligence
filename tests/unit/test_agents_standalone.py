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
