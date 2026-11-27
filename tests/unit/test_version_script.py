"""scripts/version.sh against throwaway git repos (SPEC §13 version string)."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "version.sh"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path) -> str:
    _git(repo, "commit", "--allow-empty", "-m", "c", "--no-gpg-sign")
    return _git(repo, "rev-parse", "--short", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _git(tmp_path, "config", "tag.gpgsign", "false")
    return tmp_path


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_untagged_is_v0_0_0_sha(repo: Path) -> None:
    sha = _commit(repo)
    assert _run(repo) == f"v0.0.0-{sha}"


def test_exact_tag(repo: Path) -> None:
    _commit(repo)
    _git(repo, "tag", "v0.1.0")
    assert _run(repo) == "v0.1.0"


def test_commit_after_tag(repo: Path) -> None:
    _commit(repo)
    _git(repo, "tag", "v0.1.0")
    sha = _commit(repo)
    assert _run(repo) == f"v0.1.0-{sha}"


def test_sha_flag(repo: Path) -> None:
    sha = _commit(repo)
    assert _run(repo, "--sha") == sha


def test_explicit_ref(repo: Path) -> None:
    first = _commit(repo)
    _git(repo, "tag", "v0.2.0")
    _commit(repo)
    assert _run(repo, "v0.2.0") == "v0.2.0"
    assert _run(repo, first) == "v0.2.0"
    assert _run(repo, "--sha", "v0.2.0") == first


def test_non_version_tag_ignored(repo: Path) -> None:
    sha = _commit(repo)
    _git(repo, "tag", "release-x")
    assert _run(repo) == f"v0.0.0-{sha}"


def test_annotated_tag_sha_is_the_commit_not_the_tag_object(repo: Path) -> None:
    # Release tags are annotated (`git tag -a`); the footer must show the commit sha.
    first = _commit(repo)
    _git(repo, "tag", "-a", "v0.3.0", "-m", "release")
    assert _run(repo, "--sha", "v0.3.0") == first
    assert _run(repo, "v0.3.0") == "v0.3.0"
