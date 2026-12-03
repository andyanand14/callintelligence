"""Layer import rules (ADR-008, SPEC §4.1).

- No relative imports anywhere in src/ (they would hide the layer from this scan).
- ui talks only to services and utils (never agents, graph, database, security directly).
- services and utils never import ui or gradio; utils is a leaf layer.
- agents never import ui, gradio, services or graph.workflow (they may use utils and state).
- database imports nothing from agents, graph.workflow, services, ui or security; security may
  import database, utils and graph.state (never agents, services, ui or graph.workflow).
- `src.graph.state` (the SPEC §5 contracts) is a leaf module that every layer may import;
  any other `src.graph.*` module stays forbidden where it was.
"""

import ast
import re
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


STATE_MODULE = "src.graph.state"


def _forbidden(mods: set[str], *prefixes: str) -> set[str]:
    """`_under`, except that exactly `src.graph.state` (and the bare `src.graph` package
    or `src.graph.state.<name>` it yields) is the allowed leaf module."""
    bad = _under(mods, *prefixes)
    if "src.graph" not in prefixes:
        return bad
    allowed = {STATE_MODULE} | {m for m in bad if m.startswith(STATE_MODULE + ".")}
    if STATE_MODULE in mods or any(m.startswith(STATE_MODULE + ".") for m in mods):
        # `from src.graph import state` yields `src.graph` + `src.graph.state`; the bare
        # package is fine only when state is the sole name taken from it.
        allowed.add("src.graph")
    return bad - allowed


def violations(layer: str, source: str) -> set[str]:
    """Imports in `source` (a module of `src.<layer>`) that break the layer rules."""
    mods = _imports(source)
    bad = {RELATIVE} & mods
    if layer == "ui":
        return bad | _forbidden(mods, "src.agents", "src.graph", "src.database", "src.security")
    if layer in {"services", "utils"}:
        bad |= _under(mods, "src.ui", "gradio")
        if layer == "utils":
            bad |= _forbidden(mods, "src.services", "src.agents", "src.graph", "src.security")
            bad |= _under(mods, "src.database")
        return bad
    if layer == "agents":
        return bad | _under(mods, "src.ui", "gradio", "src.services", "src.graph.workflow")
    if layer == "graph":
        return bad | _under(mods, "src.ui", "gradio", "src.services")
    if layer in {"database", "security"}:
        bad |= _under(mods, "src.ui", "gradio", "src.services", "src.agents")
        bad |= _forbidden(mods, "src.graph")
        if layer == "database":
            bad |= _under(mods, "src.security")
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


def test_graph_state_is_the_only_graph_module_every_layer_may_import() -> None:
    ok = "from src.graph.state import AudioProperties"
    for layer in ("utils", "services", "ui"):
        assert violations(layer, ok) == set(), layer
        assert violations(layer, "import src.graph.state") == set(), layer
        assert violations(layer, "from src.graph import state") == set(), layer
    bad = violations("utils", "from src.graph.workflow import x")
    assert bad == {"src.graph.workflow", "src.graph.workflow.x"}
    assert violations("ui", "import src.graph.edges")
    assert violations("utils", "import src.graph")
    assert violations("utils", "from src.graph import workflow")
    assert violations("utils", "from src.graph import state, workflow") == {"src.graph.workflow"}
    assert violations("utils", "import src.graph.state_extra")


def test_other_layers_stay_forbidden_despite_state_allowance() -> None:
    assert violations("utils", "from src.services.x import y")
    assert violations("utils", "from src.agents.x import y")
    assert violations("ui", "from src.database import models")


def test_graph_state_is_a_leaf_module() -> None:
    mods = _imports((ROOT / "src" / "graph" / "state.py").read_text())
    assert not _under(mods, "src"), mods
    assert RELATIVE not in mods


def test_agents_layer_rule_detects_planted_violations() -> None:
    assert violations("agents", "import gradio") == {"gradio"}
    assert violations("agents", "from src.ui import app_ui")
    assert violations("agents", "from src.services.pipeline import x")
    assert violations("agents", "from src.graph.workflow import build")
    assert violations("agents", "from ..utils import x") == {"<relative import>"}
    assert violations("agents", "from src.graph.state import AudioInput") == set()
    assert violations("agents", "from src.utils.audio import validate_audio_file") == set()


def test_agents_never_import_ui_services_or_workflow() -> None:
    files = _files("agents")
    assert files
    for path in files:
        assert not violations("agents", path.read_text()), path


def test_database_and_security_rules_detect_planted_violations() -> None:
    for layer in ("database", "security"):
        assert violations(layer, "import gradio") == {"gradio"}
        assert violations(layer, "from src.ui import app_ui")
        assert violations(layer, "from src.services.pipeline import x")
        assert violations(layer, "from src.agents.intake import x")
        assert violations(layer, "from src.graph.workflow import build")
        assert violations(layer, "from ..utils import x") == {"<relative import>"}
        assert violations(layer, "from src.graph.state import AudioInput") == set()
        assert violations(layer, "from src.utils.config import Config") == set()
    assert violations("database", "from src.security.audit import AuditLogger")
    assert violations("security", "from src.database.connection import session_scope") == set()


def test_database_layer_imports_stay_inside_the_rules() -> None:
    files = _files("database")
    assert files
    for path in files:
        assert not violations("database", path.read_text()), path


def test_security_layer_imports_stay_inside_the_rules() -> None:
    files = _files("security")
    assert files
    for path in files:
        assert not violations("security", path.read_text()), path


# The only allowed agent-to-agent imports: summarization -> qa_scoring (SPEC §4.2) and
# report -> qa_scoring for DIMENSION_WEIGHTS in the PDF's QA table (M5 S1, ADR-020).
ALLOWED_AGENT_IMPORTS = {
    "summarization": {"src.agents.qa_scoring"},
    "report": {"src.agents.qa_scoring"},
}


def _agent_imports(source: str) -> set[str]:
    mods = _imports(source)
    return {m for m in _under(mods, "src.agents") if m != "src.agents"}


def test_agent_to_agent_imports_are_only_summarization_to_qa_scoring() -> None:
    seen: dict[str, set[str]] = {}
    for path in _files("agents"):
        if path.stem == "steps":  # the binder: may import every agent (SPEC §6, M5 S3)
            continue
        found = {
            m
            for m in _agent_imports(path.read_text())
            if not m.startswith("src.agents.qa_scoring.")
        }
        found = {m.removesuffix(".load_prompt").removesuffix(".run_qa_scoring") for m in found}
        if found:
            seen[path.stem] = found
    assert seen == ALLOWED_AGENT_IMPORTS


def test_agent_import_scanner_detects_a_planted_cross_import() -> None:
    assert _agent_imports("from src.agents.intake import run_intake") == {
        "src.agents.intake",
        "src.agents.intake.run_intake",
    }
    assert _agent_imports("import json") == set()


# --- M5 S3: steps, workflow, edges ---


def test_steps_may_import_every_agent_but_not_the_workflow() -> None:
    source = (ROOT / "src" / "agents" / "steps.py").read_text()
    agents = _agent_imports(source)
    stems = {m.split(".")[2] for m in agents}
    assert stems == {"intake", "report", "summarization", "transcription"}
    assert not violations("agents", source)
    assert violations("agents", "from src.graph.workflow import compile_workflow")


def test_graph_modules_may_use_agents_steps_but_never_ui_or_services() -> None:
    files = _files("graph")
    assert {p.stem for p in files} >= {"edges", "workflow", "state"}
    for path in files:
        assert not violations("graph", path.read_text()), path
    assert violations("graph", "from src.agents.steps import make_steps") == set()
    assert violations("graph", "from src.services.pipeline import x")
    assert violations("graph", "import gradio")


def test_services_may_import_the_workflow_and_steps() -> None:
    assert violations("services", "from src.graph.workflow import compile_workflow") == set()
    assert violations("services", "from src.agents.steps import make_steps") == set()


# --- the M7 S1 services split (ADR-022): small modules, limits off the graph, pure views ---

SERVICES = ROOT / "src" / "services"


def test_pipeline_module_under_400_lines() -> None:
    """`pipeline.py` keeps the runtime and `process_call` only; no services module regrows."""
    assert (SERVICES / "pipeline.py").is_file()
    for path in sorted(SERVICES.glob("*.py")):
        assert len(path.read_text().splitlines()) < 400, path.name


def test_demo_limits_has_no_graph_import() -> None:
    """Rate windows and the daily cap run before the graph and never touch it (SEC-06)."""
    mods = _imports((SERVICES / "demo_limits.py").read_text())
    assert not _under(mods, "src.graph", "langgraph", "src.agents", "src.services.pipeline")


def test_views_are_pure() -> None:
    """View types and formatters: no database, engine, graph or agent import (and no cycle)."""
    mods = _imports((SERVICES / "views.py").read_text())
    banned = ("src.database", "sqlalchemy", "src.graph", "langgraph", "src.agents")
    assert not _under(mods, *banned, "src.security", "src.services")


# --- test modules never import each other (M6 gate; shared builders live in tests/helpers.py) ---

_TEST_SUITE_IMPORT = re.compile(r"\b(?:from|import)\s+tests\.(?:unit|integration|security)\b")


def _cross_test_imports(source: str) -> list[str]:
    """Imports of another test module, as statements or inside code strings (subprocess)."""
    found = sorted(m for m in _imports(source) if _is_suite(m))
    return found + _TEST_SUITE_IMPORT.findall(source)


def _is_suite(module: str) -> bool:
    parts = module.split(".")
    return (
        len(parts) >= 2 and parts[0] == "tests" and parts[1] in {"unit", "integration", "security"}
    )


def test_cross_test_import_scanner_detects_planted_violations() -> None:
    # split literals, so this file never contains the pattern it scans for
    unit, security, integration = "tests." + "unit", "tests." + "security", "tests." + "integration"
    assert _cross_test_imports(f"from {unit}.test_report import _report\n")
    assert _cross_test_imports(f"import {security}.test_prompt_injection\n")
    assert _cross_test_imports(f'code = "from {integration}.test_pipeline import SALT"\n')
    assert not _cross_test_imports("from tests.helpers import seg\nfrom tests.conftest import x\n")


def test_scanner_flags_a_cross_test_module_file_written_to_disk(tmp_path: Path) -> None:
    """The same function the repo scan uses, fed a real file that breaks the rule."""
    bad = tmp_path / "test_bad.py"
    bad.write_text("from tests." + "unit.test_report import _report\n", encoding="utf-8")
    ok = tmp_path / "test_ok.py"
    ok.write_text("from tests.helpers import seg\n", encoding="utf-8")
    assert _cross_test_imports(bad.read_text(encoding="utf-8"))
    assert not _cross_test_imports(ok.read_text(encoding="utf-8"))


def test_no_test_module_imports_another_test_module() -> None:
    offenders = {
        str(path.relative_to(ROOT)): hits
        for path in sorted((ROOT / "tests").rglob("*.py"))
        if (hits := _cross_test_imports(path.read_text(encoding="utf-8")))
    }
    assert not offenders, f"import shared builders from tests.helpers instead: {offenders}"
