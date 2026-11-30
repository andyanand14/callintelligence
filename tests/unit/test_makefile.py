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


def _recipe(target: str) -> str:
    match = re.search(rf"^{target}:.*\n((?:\t.*\n?)*)", _makefile(), flags=re.M)
    assert match, target
    return match.group(1)


def test_install_uses_hashed_lock_before_editable_install() -> None:
    recipe = _recipe("install")
    lock = recipe.index("--require-hashes")
    assert "-r requirements.lock" in recipe
    assert lock < recipe.index('-e ".[dev]"')


def test_lock_target_generates_hashes_without_upgrade() -> None:
    assert "lock" in _targets()
    recipe = _recipe("lock")
    assert "--generate-hashes" in recipe
    assert "--output-file=requirements.lock" in recipe
    assert "--upgrade" not in recipe


def test_lock_is_phony_but_not_a_required_target() -> None:
    assert "lock" not in REQUIRED
    assert "lock" in " ".join(re.findall(r"^\.PHONY:(.*)$", _makefile(), flags=re.M)).split()


def test_every_lock_pin_has_a_hash() -> None:
    text = (ROOT / "requirements.lock").read_text().replace("\\\n", " ")
    pins = [ln for ln in text.splitlines() if re.match(r"^[A-Za-z0-9][^ ]*==", ln)]
    assert pins
    for ln in pins:
        assert "--hash=sha256:" in ln, ln.split()[0]


def test_mutation_target_runs_in_a_scratch_copy_with_renamed_package() -> None:
    assert "mutation" in _targets()
    recipe = _recipe("mutation")
    assert "mktemp -d" in recipe
    assert "callint" in recipe
    assert "_nodeid" in recipe
    assert "mutmut run" in recipe


def test_mutation_target_isolates_pytest_temp_and_cache_per_worker() -> None:
    # Parallel mutmut workers must not share pytest's tmp root or .pytest_cache (race noise).
    recipe = _recipe("mutation")
    assert "no:cacheprovider" in recipe
    assert "basetemp" in recipe and "getpid()" in recipe and "tryfirst=True" in recipe


def test_makefile_eval_target() -> None:
    assert "$(PY) scripts/eval.py" in _recipe("eval")
    assert "not yet" not in _recipe("eval")


def test_makefile_check_models_target() -> None:
    result = subprocess.run(
        ["make", "-n", "check-models"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "scripts/eval.py --check-models" in result.stdout
    assert "not yet" not in result.stdout


def test_makefile_docker_run_mounts_volume() -> None:
    recipe = _recipe("docker-run")
    mount = "-v callintelligence-data:/app/data"
    assert mount in recipe
    assert "--env-file" in recipe  # unchanged: only added when the local env file exists
    assert recipe.index(mount) < recipe.index("callintelligence:local")
