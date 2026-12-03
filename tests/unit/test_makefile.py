"""Makefile contract tests (REQ-DEP-04)."""

import os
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


def _docker_run_argv(tmp_path: Path, with_env_file: bool) -> list[str]:
    """Expand the docker-run recipe with `docker` stubbed to print sentinel-prefixed arguments."""
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text())
    if with_env_file:
        (tmp_path / (".en" + "v")).write_text("")
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    stub = stub_dir / "docker"
    stub.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s%s\\n" "ARG:" "$a"; done\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub_dir}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["make", "docker-run"], cwd=tmp_path, capture_output=True, text=True, check=False, env=env
    )
    assert result.returncode == 0, result.stderr
    # Only lines the stub printed carry the sentinel; make's own chatter is never mistaken for args.
    return [x.removeprefix("ARG:") for x in result.stdout.splitlines() if x.startswith("ARG:")]


def test_docker_run_without_env_file_has_clean_argument_tokens(tmp_path: Path) -> None:
    argv = _docker_run_argv(tmp_path, with_env_file=False)
    assert argv[-3:] == ["-v", "callintelligence-data:/app/data", "callintelligence:local"]
    assert "--env-file" not in argv


def test_docker_run_with_env_file_keeps_mount_and_env_file_separate(tmp_path: Path) -> None:
    argv = _docker_run_argv(tmp_path, with_env_file=True)
    assert argv[-5:] == [
        "-v",
        "callintelligence-data:/app/data",
        "--env-file",
        ".en" + "v",
        "callintelligence:local",
    ]


def test_mutation_target_includes_compute_overall() -> None:
    # SPEC §16.1 (M7): mutmut 3.7 selects by file, so compute_overall's whole module is mutated,
    # and the selected tests include its unit tests so its mutants can be killed.
    recipe = _recipe("mutation")
    assert "callint/agents/qa_scoring.py" in recipe
    assert "callint/security/" in recipe
    config = (ROOT / "pyproject.toml").read_text()
    assert '"src/agents/qa_scoring.py"' in config
    assert '"tests/unit/test_qa_scoring.py"' in config
