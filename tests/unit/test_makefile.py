"""Makefile contract tests (REQ-DEP-04)."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = {
    "install",
    "test",
    "test-integration",
    "test-all",
    "lint",
    "format",
    "run",
    "clean",
    "smoke",
    "eval",
    "check-models",
    "docker-build",
    "docker-run",
    "deploy-space",
    "public-check",
}


def _makefile() -> str:
    return (ROOT / "Makefile").read_text()


def _targets() -> set[str]:
    return set(re.findall(r"^([A-Za-z0-9_-]+):", _makefile(), flags=re.M))


def test_all_targets_present() -> None:
    assert REQUIRED <= _targets()


def test_targets_are_phony() -> None:
    phony: set[str] = set()
    for line in re.findall(r"^\.PHONY:(.*)$", _makefile(), flags=re.M):
        phony |= set(line.split())
    assert REQUIRED <= phony


def test_test_target_skips_missing_suites() -> None:
    result = subprocess.run(
        ["make", "-n", "test"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "tests/integration" not in result.stdout
