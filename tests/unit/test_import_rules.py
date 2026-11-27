"""Layer import rules (ADR-008, SPEC §4.1).

- No relative imports anywhere in src/ (they would hide the layer from this scan).
- ui talks only to services and utils (never agents, graph, database, security directly).
- services and utils never import ui or gradio; utils is a leaf layer.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELATIVE = "<relative import>"


def _imports(source: str) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level > 0:
            mods.add(RELATIVE)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
            mods |= {f"{node.module}.{a.name}" for a in node.names}
    return mods


def _under(mods: set[str], *prefixes: str) -> set[str]:
    return {m for m in mods if any(m == p or m.startswith(p + ".") for p in prefixes)}


def violations(layer: str, source: str) -> set[str]:
    """Imports in `source` (a module of `src.<layer>`) that break the layer rules."""
    mods = _imports(source)
    bad = {RELATIVE} & mods
    if layer == "ui":
        return bad | _under(mods, "src.agents", "src.graph", "src.database", "src.security")
    if layer in {"services", "utils"}:
        bad |= _under(mods, "src.ui", "gradio")
        if layer == "utils":
            bad |= _under(mods, "src.services", "src.agents", "src.graph", "src.security")
            bad |= _under(mods, "src.database")
        return bad
    return bad


def _files(layer: str) -> list[Path]:
    return sorted((ROOT / "src" / layer).rglob("*.py"))


def test_scanner_detects_planted_violations() -> None:
    assert violations("services", "import src.ui.progress") == {"src.ui.progress"}
    assert violations("services", "from src.ui import app_ui")
    assert violations("utils", "import gradio as gr") == {"gradio"}
    assert violations("utils", "from src.services.progress import load_progress")
    assert violations("ui", "from src.services.progress import progress_markdown") == set()
    assert violations("services", "from src.utils.build_info import BuildInfo") == set()
    assert violations("services", "from ..ui import app_ui") == {"<relative import>"}
    db = violations("ui", "from src.database import models")
    assert db == {"src.database", "src.database.models"}
    assert violations("ui", "import src.agents.intake") == {"src.agents.intake"}


def test_services_never_import_ui_or_gradio() -> None:
    files = _files("services")
    assert files
    for path in files:
        assert not violations("services", path.read_text()), path


def test_utils_import_no_other_layer() -> None:
    files = _files("utils")
    assert files
    for path in files:
        assert not violations("utils", path.read_text()), path


def test_ui_and_entrypoint_may_use_services_and_utils() -> None:
    for path in [*_files("ui"), ROOT / "app.py"]:
        assert not violations("ui", path.read_text()), path
