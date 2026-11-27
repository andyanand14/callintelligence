"""Build Progress service (SPEC §12.4): parsing, markdown rendering, SHOW_PROGRESS_TAB flag."""

import json
import logging
from pathlib import Path

import pytest

from src.services import progress
from src.services.progress import (
    EMPTY_MESSAGE,
    ProgressView,
    load_progress,
    render_markdown,
    show_progress_tab,
)

SAMPLE = {
    "schema": 1,
    "updated": "2026-11-26",
    "tests": 182,
    "coverage": 97.5,
    "milestones": [
        {
            "id": "M0",
            "name": "Foundation",
            "release": "v0.1.0",
            "status": "done",
            "date": "2026-11-20",
            "review_passed": True,
            "review_score": 93,
            "slices": [{"id": "S1", "title": "Repo", "status": "done"}],
        },
        {
            "id": "M1",
            "name": "Config and audio",
            "release": "v0.2.0",
            "status": "in_progress",
            "date": None,
            "review_passed": False,
            "slices": [],
        },
        {
            "id": "M2",
            "name": "Intake",
            "release": "v0.3.0",
            "status": "planned",
            "date": None,
            "review_passed": False,
            "slices": [],
        },
    ],
}


def _write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "progress.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_load_progress_parses_sample(tmp_path: Path) -> None:
    view = load_progress(_write(tmp_path, SAMPLE))
    assert isinstance(view, ProgressView)
    assert [m.id for m in view.milestones] == ["M0", "M1", "M2"]
    assert view.tests == 182
    assert view.coverage == 97.5
    assert view.review_passed is False  # latest milestone in progress


def test_render_markdown_emoji_per_status(tmp_path: Path) -> None:
    md = render_markdown(load_progress(_write(tmp_path, SAMPLE)))
    rows = {
        line.split("|")[1].split()[0]: line for line in md.splitlines() if line.startswith("| M")
    }
    assert "✅" in rows["M0"] and "v0.1.0" in rows["M0"] and "2026-11-20" in rows["M0"]
    assert "🟡" in rows["M1"]
    assert "⏳" in rows["M2"]


def test_render_markdown_shows_tests_coverage_changelog(tmp_path: Path) -> None:
    md = render_markdown(load_progress(_write(tmp_path, SAMPLE)))
    assert "182" in md and "97.5" in md
    assert "(CHANGELOG.md)" in md
    assert "http" not in md


def test_review_passed_marker_only(tmp_path: Path) -> None:
    md = render_markdown(load_progress(_write(tmp_path, SAMPLE)))
    m0 = next(line for line in md.splitlines() if line.startswith("| M0"))
    m1 = next(line for line in md.splitlines() if line.startswith("| M1"))
    assert m0.rstrip().endswith("✅ |")
    assert m1.rstrip().endswith("⏳ |")


def test_markdown_has_no_scores(tmp_path: Path) -> None:
    md = render_markdown(load_progress(_write(tmp_path, SAMPLE)))
    assert "score" not in md.lower()
    assert "93" not in md


def test_unknown_status_falls_back_to_planned(tmp_path: Path) -> None:
    data = json.loads(json.dumps(SAMPLE))
    data["milestones"][0]["status"] = "weird"
    md = render_markdown(load_progress(_write(tmp_path, data)))
    assert "⏳" in next(line for line in md.splitlines() if line.startswith("| M0"))


def test_missing_file_gives_empty_view(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        view = load_progress(tmp_path / "nope.json")
    assert render_markdown(view) == "No progress data yet"
    assert EMPTY_MESSAGE == "No progress data yet"
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_invalid_json_gives_empty_view_without_leaking(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "progress.json"
    path.write_text("{SECRET-CONTENT not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        view = load_progress(path)
    assert render_markdown(view) == "No progress data yet"
    assert "SECRET-CONTENT" not in caplog.text


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"schema": 1},
        {"milestones": "x"},
        {"milestones": [{"id": 1}]},
        {"milestones": [], "tests": "many"},
    ],
)
def test_wrong_shape_gives_empty_view(tmp_path: Path, data: object) -> None:
    assert render_markdown(load_progress(_write(tmp_path, data))) == "No progress data yet"


def test_undecodable_bytes_give_empty_view(tmp_path: Path) -> None:
    path = tmp_path / "progress.json"
    path.write_bytes(b"\xff\xfe\x00")
    assert render_markdown(load_progress(path)) == "No progress data yet"


def test_review_passed_true_when_all_milestones_passed(tmp_path: Path) -> None:
    data = json.loads(json.dumps(SAMPLE))
    data["milestones"] = data["milestones"][:1]
    assert load_progress(_write(tmp_path, data)).review_passed is True


def test_default_path_is_app_root_relative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir("/")
    assert progress.DEFAULT_PATH.is_absolute()
    assert progress.DEFAULT_PATH.parts[-3:] == ("docs", "progress", "progress.json")
    assert (progress.DEFAULT_PATH.parents[2] / "app.py").exists()


def test_load_progress_default_path_never_raises() -> None:
    assert isinstance(load_progress(), ProgressView)


# --- SHOW_PROGRESS_TAB ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["true", "TRUE", "1", "yes", "Yes"])
def test_show_progress_tab_truthy(raw: str) -> None:
    assert show_progress_tab({"SHOW_PROGRESS_TAB": raw}) is True


@pytest.mark.parametrize("raw", ["false", "False", "0", "no", "NO", " false "])
def test_show_progress_tab_falsy(raw: str) -> None:
    assert show_progress_tab({"SHOW_PROGRESS_TAB": raw}) is False


def test_show_progress_tab_default_true() -> None:
    assert show_progress_tab({}) is True


def test_show_progress_tab_invalid_logs_and_defaults_true(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert show_progress_tab({"SHOW_PROGRESS_TAB": "maybe"}) is True
    assert "SHOW_PROGRESS_TAB" in caplog.text


def test_show_progress_tab_reads_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "0")
    assert show_progress_tab() is False


def test_progress_markdown_renders_file(tmp_path: Path) -> None:
    f = tmp_path / "p.json"
    f.write_text(json.dumps(SAMPLE))
    assert progress.progress_markdown(f) == render_markdown(load_progress(f))


def test_progress_markdown_missing_file_is_empty_message(tmp_path: Path) -> None:
    assert progress.progress_markdown(tmp_path / "nope.json") == EMPTY_MESSAGE


def test_progress_markdown_default_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    f = tmp_path / "p.json"
    f.write_text(json.dumps(SAMPLE))
    monkeypatch.setattr(progress, "DEFAULT_PATH", f)
    assert progress.progress_markdown() == render_markdown(load_progress(f))
