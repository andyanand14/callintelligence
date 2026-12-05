"""Temp-file helper (REQ-AUD-05, P10 rolling cleanup, P11 no names in logs)."""

import logging
import os
import stat
import tempfile
from pathlib import Path

import pytest

from src.utils import temp_files
from src.utils.temp_files import APP_TEMP_DIR_NAME, cleanup_rolling, default_temp_dir, write_temp


def _make_files(directory: Path, count: int) -> list[Path]:
    """`count` files named secret-call-<i>.wav; index 0 is the oldest."""
    paths = []
    for i in range(count):
        p = directory / f"secret-call-{i}.wav"
        p.write_bytes(b"x")
        os.utime(p, (1_000_000 + i * 10, 1_000_000 + i * 10))
        paths.append(p)
    return paths


@pytest.fixture
def tmp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    return tmp_path


def test_default_temp_dir_is_private_and_under_system_tmp(tmp_root: Path) -> None:
    d = default_temp_dir()
    assert d == tmp_root / APP_TEMP_DIR_NAME == tmp_root / "callintelligence"
    assert d.is_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert default_temp_dir() == d  # idempotent


@pytest.mark.parametrize("suffix", [".wav", ".mp3", ".flac", ".m4a"])
def test_write_temp_content_suffix_and_mode(tmp_root: Path, suffix: str) -> None:
    path = write_temp(b"RIFF-data", suffix)
    assert path.suffix == suffix
    assert path.read_bytes() == b"RIFF-data"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.parent == tmp_root / APP_TEMP_DIR_NAME


def test_write_temp_explicit_dir(tmp_path: Path) -> None:
    target = tmp_path / "custom"
    target.mkdir()
    path = write_temp(b"abc", ".wav", dir=target)
    assert path.parent == target
    assert path.read_bytes() == b"abc"


def test_write_temp_files_are_unique(tmp_path: Path) -> None:
    a = write_temp(b"1", ".wav", dir=tmp_path)
    b = write_temp(b"2", ".wav", dir=tmp_path)
    assert a != b


def test_cap_removes_the_oldest_and_keeps_the_newest(tmp_path: Path) -> None:
    files = _make_files(tmp_path, 5)
    assert cleanup_rolling(tmp_path, 3) == 2
    assert [p.exists() for p in files] == [False, False, True, True, True]


def test_cap_at_or_above_count_deletes_nothing(tmp_path: Path) -> None:
    files = _make_files(tmp_path, 3)
    assert cleanup_rolling(tmp_path, 3) == 0
    assert cleanup_rolling(tmp_path, 50) == 0
    assert all(p.exists() for p in files)


def test_cap_zero_deletes_everything(tmp_path: Path) -> None:
    files = _make_files(tmp_path, 3)
    assert cleanup_rolling(tmp_path, 0) == 3
    assert not any(p.exists() for p in files)


def test_negative_cap_is_an_error(tmp_path: Path) -> None:
    files = _make_files(tmp_path, 2)
    with pytest.raises(ValueError, match="max_files"):
        cleanup_rolling(tmp_path, -1)
    assert all(p.exists() for p in files)


def test_missing_dir_returns_zero(tmp_path: Path) -> None:
    assert cleanup_rolling(tmp_path / "nope", 3) == 0


def test_subdirectories_are_ignored(tmp_path: Path) -> None:
    sub = tmp_path / "subdir"
    sub.mkdir()
    (sub / "inner.wav").write_bytes(b"x")
    files = _make_files(tmp_path, 2)
    assert cleanup_rolling(tmp_path, 1) == 1
    assert sub.is_dir()
    assert (sub / "inner.wav").exists()
    assert [p.exists() for p in files] == [False, True]


def test_file_vanishing_before_stat_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _make_files(tmp_path, 5)
    real_stat = Path.stat

    def fake_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if self.name == files[0].name:
            raise FileNotFoundError(self.name)
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", fake_stat)
    assert cleanup_rolling(tmp_path, 3) == 1
    monkeypatch.undo()
    assert [p.exists() for p in files] == [True, False, True, True, True]


def test_file_vanishing_before_unlink_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _make_files(tmp_path, 5)
    real_unlink = Path.unlink

    def fake_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == files[0].name:
            raise FileNotFoundError(self.name)
        real_unlink(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "unlink", fake_unlink)
    assert cleanup_rolling(tmp_path, 3) == 1
    monkeypatch.undo()
    assert [p.exists() for p in files] == [True, False, True, True, True]


def test_logs_the_count_but_never_names_or_paths(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _make_files(tmp_path, 5)
    with caplog.at_level(logging.DEBUG, logger=temp_files.__name__):
        cleanup_rolling(tmp_path, 3)
    assert "removed 2 file(s)" in caplog.text
    assert "secret-call" not in caplog.text
    assert str(tmp_path) not in caplog.text


def test_nothing_removed_logs_no_removal(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _make_files(tmp_path, 2)
    with caplog.at_level(logging.DEBUG, logger=temp_files.__name__):
        cleanup_rolling(tmp_path, 5)
    assert "removed" not in caplog.text


# --- M7 final review F5: a young file (another visitor's in-flight upload) is never swept -------
def test_files_younger_than_the_grace_period_are_kept(tmp_path: Path) -> None:
    old = _make_files(tmp_path, 3)  # mtimes in 1970: far older than any grace period
    young = []
    for i in range(3):
        p = tmp_path / f"in-flight-{i}.wav"
        p.write_bytes(b"x")
        young.append(p)
    # Cap 1 would remove five files; only the three old ones are past the 600 s grace period.
    assert cleanup_rolling(tmp_path, 1, min_age_seconds=600) == 3
    assert not any(p.exists() for p in old)
    assert all(p.exists() for p in young)


def test_grace_period_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = _make_files(tmp_path, 3)  # mtimes 1_000_000, 1_000_010, 1_000_020
    monkeypatch.setattr(temp_files.time, "time", lambda: 1_000_030.0)
    # Ages 30, 20, 10 s; a 20 s grace keeps the files younger than 20 s only.
    assert cleanup_rolling(tmp_path, 0, min_age_seconds=20) == 2
    assert [p.exists() for p in files] == [False, False, True]


def test_negative_grace_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="min_age_seconds"):
        cleanup_rolling(tmp_path, 1, min_age_seconds=-1)


def test_default_has_no_grace(tmp_path: Path) -> None:
    p = tmp_path / "fresh.wav"
    p.write_bytes(b"x")
    assert cleanup_rolling(tmp_path, 0) == 1
