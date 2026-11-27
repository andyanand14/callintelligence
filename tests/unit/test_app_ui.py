"""build_demo wiring: four tabs, Build Progress only when enabled, one footer (SPEC §12)."""

from pathlib import Path

import pytest

from src.ui.app_ui import build_demo
from src.utils import config as config_module
from src.utils.build_info import BuildInfo
from src.utils.config import Config, load_config

INFO = BuildInfo(version="v9.9.9", sha="abc1234")


def _cfg(show: bool, **extra: str) -> Config:
    return load_config({"SHOW_PROGRESS_TAB": str(show).lower(), **extra}, dotenv=False)


def _tab_labels(demo) -> list[str]:
    return [b.label for b in demo.blocks.values() if type(b).__name__ == "Tab"]


def _footers(demo) -> list[object]:
    return [b for b in demo.blocks.values() if getattr(b, "elem_id", None) == "build-footer"]


def test_all_four_tabs_when_progress_shown() -> None:
    demo = build_demo(INFO, _cfg(True))
    assert _tab_labels(demo) == ["Analyze", "All MP3 History", "Observability", "Build Progress"]


def test_progress_tab_hidden_when_disabled() -> None:
    demo = build_demo(INFO, _cfg(False))
    assert "Build Progress" not in _tab_labels(demo)
    assert _tab_labels(demo) == ["Analyze", "All MP3 History", "Observability"]


@pytest.mark.parametrize("show", [True, False])
def test_single_footer_with_label(show: bool) -> None:
    footers = _footers(build_demo(INFO, _cfg(show)))
    assert len(footers) == 1
    assert "v9.9.9+abc1234" in str(footers[0].value)


def test_product_name_in_title_and_footer() -> None:
    demo = build_demo(INFO, _cfg(False))
    assert demo.title == "CallIntelligence"
    assert str(_footers(demo)[0].value).startswith("CallIntelligence · ")


def test_defaults_load_config_and_resolve_build_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dot = tmp_path / "dot"  # never the real local env file
    dot.write_text("", encoding="utf-8")
    monkeypatch.setattr(config_module, "DOTENV_PATH", dot)
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "false")
    demo = build_demo()
    assert "Build Progress" not in _tab_labels(demo)
    assert len(_footers(demo)) == 1
    assert str(_footers(demo)[0].value).startswith("CallIntelligence · ")


def test_progress_tab_reads_progress_file_from_config(tmp_path: Path) -> None:
    path = tmp_path / "custom.json"
    path.write_text(
        '{"milestones": [{"id": "MX", "name": "From config", "status": "done"}]}',
        encoding="utf-8",
    )
    demo = build_demo(INFO, _cfg(True, PROGRESS_FILE=str(path)))
    texts = [str(getattr(b, "value", "")) for b in demo.blocks.values()]
    assert any("From config" in t for t in texts)
