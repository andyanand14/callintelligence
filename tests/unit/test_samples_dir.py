"""Where the bundled samples live: the source tree, else the working dir (installed image)."""

from pathlib import Path

import pytest

from src.services.pipeline import SAMPLES_DIR, default_samples_dir


def test_source_tree_samples_found() -> None:
    assert SAMPLES_DIR.is_dir() and any(SAMPLES_DIR.glob("*.mp3"))


def test_falls_back_to_cwd_when_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "site" / "src" / "services" / "pipeline.py"
    fake.parent.mkdir(parents=True)
    fake.touch()
    monkeypatch.chdir(tmp_path)
    assert default_samples_dir(fake) == tmp_path / "data" / "samples"
