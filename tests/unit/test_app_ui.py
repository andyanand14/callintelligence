"""build_demo wiring: four tabs, Build Progress only when enabled, one footer (SPEC §12)."""

import pytest

from src.ui.app_ui import build_demo
from src.utils.build_info import BuildInfo

INFO = BuildInfo(version="v9.9.9", sha="abc1234")


def _tab_labels(demo) -> list[str]:
    return [b.label for b in demo.blocks.values() if type(b).__name__ == "Tab"]


def _footers(demo) -> list[object]:
    return [b for b in demo.blocks.values() if getattr(b, "elem_id", None) == "build-footer"]


def test_all_four_tabs_when_progress_shown() -> None:
    demo = build_demo(INFO, show_progress=True)
    assert _tab_labels(demo) == ["Analyze", "All MP3 History", "Observability", "Build Progress"]


def test_progress_tab_hidden_when_disabled() -> None:
    demo = build_demo(INFO, show_progress=False)
    assert "Build Progress" not in _tab_labels(demo)
    assert _tab_labels(demo) == ["Analyze", "All MP3 History", "Observability"]


@pytest.mark.parametrize("show", [True, False])
def test_single_footer_with_label(show: bool) -> None:
    footers = _footers(build_demo(INFO, show_progress=show))
    assert len(footers) == 1
    assert "v9.9.9+abc1234" in str(footers[0].value)


def test_product_name_in_title_and_footer() -> None:
    demo = build_demo(INFO, show_progress=False)
    assert demo.title == "CallIntelligence"
    assert str(_footers(demo)[0].value).startswith("CallIntelligence · ")


def test_defaults_resolve_build_info_and_progress_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "false")
    demo = build_demo()
    assert "Build Progress" not in _tab_labels(demo)
    assert len(_footers(demo)) == 1
    assert str(_footers(demo)[0].value).startswith("CallIntelligence · ")
