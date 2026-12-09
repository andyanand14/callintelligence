"""Build info loading (REQ-UI-06): BUILD_INFO file, env fallback, dev defaults."""

from pathlib import Path

import pytest

from src.utils.build_info import BuildInfo, get_build_info
from src.utils.config import load_config


def _write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


def test_reads_build_info_file(tmp_path: Path) -> None:
    f = _write(tmp_path / "BUILD_INFO", "APP_VERSION=v1.2.3\nGIT_SHA=abc1234\n")
    info = get_build_info(path=f, env={})
    assert info == BuildInfo(version="v1.2.3", sha="abc1234")


def test_file_wins_over_env(tmp_path: Path) -> None:
    f = _write(tmp_path / "BUILD_INFO", "APP_VERSION=v1.0.0\nGIT_SHA=aaa\n")
    info = get_build_info(path=f, env={"APP_VERSION": "v9", "GIT_SHA": "zzz"})
    assert (info.version, info.sha) == ("v1.0.0", "aaa")


def test_env_fallback_when_file_missing(tmp_path: Path) -> None:
    info = get_build_info(
        path=tmp_path / "nope", env={"APP_VERSION": "v0.0.0-abc", "GIT_SHA": "abc"}
    )
    assert (info.version, info.sha) == ("v0.0.0-abc", "abc")


def test_partial_file_filled_from_env(tmp_path: Path) -> None:
    f = _write(tmp_path / "BUILD_INFO", "APP_VERSION=v2.0.0\n")
    info = get_build_info(path=f, env={"GIT_SHA": "def5678"})
    assert (info.version, info.sha) == ("v2.0.0", "def5678")


def test_nothing_gives_dev_unknown(tmp_path: Path) -> None:
    info = get_build_info(path=tmp_path / "nope", env={})
    assert info.label == "dev+unknown"


def test_malformed_lines_ignored(tmp_path: Path) -> None:
    f = _write(
        tmp_path / "BUILD_INFO",
        "# comment\n\nnonsense\nOTHER=1\nAPP_VERSION=\nGIT_SHA=ok1\n=x\n",
    )
    info = get_build_info(path=f, env={})
    assert (info.version, info.sha) == ("dev", "ok1")


def test_unreadable_file_does_not_raise(tmp_path: Path) -> None:
    info = get_build_info(path=tmp_path, env={})  # a directory, not a file
    assert info.label == "dev+unknown"


def test_binary_garbage_does_not_raise(tmp_path: Path) -> None:
    f = tmp_path / "BUILD_INFO"
    f.write_bytes(b"\xff\xfe\x00\x80")
    assert get_build_info(path=f, env={}).label == "dev+unknown"


def test_label_format() -> None:
    assert BuildInfo(version="v0.1.0", sha="abc").label == "v0.1.0+abc"


def test_no_env_given_means_defaults_never_os_environ(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APP_VERSION", "vX")
    monkeypatch.setenv("GIT_SHA", "sX")
    assert get_build_info(path=tmp_path / "nope").label == "dev+unknown"  # env comes via Config


def test_demo_builds_with_footer_label() -> None:
    from sqlalchemy import create_engine

    from app import build_demo
    from src.graph.workflow import compile_workflow

    config = load_config({}, dotenv=False)
    demo = build_demo(
        BuildInfo(version="v9.9.9", sha="abc1234"),
        config,
        workflow=compile_workflow(config, None),
        db_engine=create_engine("sqlite://"),
    )
    texts = [str(getattr(b, "value", "")) for b in demo.blocks.values()]
    assert any("v9.9.9+abc1234" in t for t in texts)
    assert any(getattr(b, "label", None) == "Analyze Call" for b in demo.blocks.values())


def test_optional_dockerfile_copies_survive_a_clean_clone() -> None:
    """BuildKit fails on `COPY dir/file*` when `dir` is absent (SPEC §13: clean-clone build).

    Optional (git-ignored) sources must put the wildcard in the first path segment,
    e.g. `doc[s]/progress/progress.json*`, so no fixed folder has to exist.
    """
    dockerfile = Path(__file__).resolve().parents[2] / "Dockerfile"
    for line in dockerfile.read_text().splitlines():
        parts = line.split()
        if not parts or parts[0] != "COPY":
            continue
        for src in parts[1:-1]:
            glob_at = min((src.index(c) for c in "*?[" if c in src), default=None)
            if glob_at is not None:
                assert "/" not in src[:glob_at], f"fixed folder before wildcard: {src}"
