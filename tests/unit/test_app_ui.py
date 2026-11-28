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


def _analyze_dep(demo):
    return next(d for d in demo.config["dependencies"] if d.get("api_name") == "analyze")


def _analyze_demo(**env: str):
    return build_demo(INFO, _cfg(False, **env))


def test_analyze_tab_components() -> None:
    demo = _analyze_demo()
    audios = [b for b in demo.blocks.values() if type(b).__name__ == "Audio"]
    assert len(audios) == 1
    assert audios[0].type == "filepath"
    assert list(audios[0].sources) == ["upload", "microphone"]
    buttons = [b for b in demo.blocks.values() if type(b).__name__ == "Button"]
    assert [(b.value, b.variant) for b in buttons] == [("Analyze Call", "primary")]
    boxes = [b for b in demo.blocks.values() if type(b).__name__ == "Textbox"]
    assert [b.label for b in boxes] == ["Caller ID (optional)", "Department (optional)"]
    assert _analyze_dep(demo)["inputs"] == [audios[0]._id, *(b._id for b in boxes)]


def test_sample_dropdown_visible_with_samples() -> None:
    dds = [b for b in _analyze_demo().blocks.values() if type(b).__name__ == "Dropdown"]
    assert len(dds) == 1
    assert dds[0].visible is True
    assert any(label == "01_normal.mp3" for label, _ in dds[0].choices)


def test_sample_dropdown_hidden_without_samples(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.services import pipeline

    monkeypatch.setattr(pipeline, "SAMPLES_DIR", tmp_path / "none")
    dds = [b for b in _analyze_demo().blocks.values() if type(b).__name__ == "Dropdown"]
    assert dds[0].visible is False


def test_analyze_fn_reports_four_formats_for_bad_ogg() -> None:
    demo = _analyze_demo()
    dep = _analyze_dep(demo)
    fn = demo.fns[dep["id"]].fn
    text = fn(str(Path(__file__).resolve().parents[2] / "data" / "samples" / "bad.ogg"), None, None)
    for name in ("WAV", "MP3", "FLAC", "M4A"):
        assert name in text
    assert "Traceback" not in text


def test_analyze_fn_honours_config_limit(tmp_path: Path) -> None:
    from tests.conftest import make_wav_bytes

    wav = tmp_path / "big.wav"
    wav.write_bytes(make_wav_bytes(seconds=40.0))  # ~1.2 MB
    demo = _analyze_demo(MAX_FILE_SIZE_MB="1")
    assert "exceeds maximum of 1 MB" in demo.fns[_analyze_dep(demo)["id"]].fn(str(wav), "", "")


def test_analyze_fn_shows_intake_result_and_masks_pii() -> None:
    demo = _analyze_demo()
    fn = demo.fns[_analyze_dep(demo)["id"]].fn
    mp3 = Path(__file__).resolve().parents[2] / "data" / "samples" / "01_normal.mp3"
    text = fn(str(mp3), "123-45-6789", "")
    assert "**Call ID:**" in text
    assert "[REDACTED_SSN]" in text
    assert "123-45-6789" not in text
