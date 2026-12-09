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


def test_clean_clone_target_uses_temp_dir_and_cleans_up() -> None:
    """REQ-DEP-02/11: a fresh clone of HEAD in a temp dir, then install, test-all, docker build."""
    assert "clean-clone" in _targets()
    phony: set[str] = set()
    for line in re.findall(r"^\.PHONY:(.*)$", _makefile(), flags=re.M):
        phony |= set(line.split())
    assert "clean-clone" in phony
    recipe = _recipe("clean-clone")
    assert "mktemp -d" in recipe and "trap 'rm -rf \"$$W\"' EXIT" in recipe
    assert 'git clone --no-local --quiet "$(CURDIR)" "$$W/clone"' in recipe
    # the clone is a different directory from the working tree, and every step runs inside it
    assert recipe.index("git clone") < recipe.index("cd ")
    steps = [
        recipe.index("$(MAKE) install"),
        recipe.index("$(MAKE) test-all"),
        recipe.index("docker build ."),
    ]
    assert steps == sorted(steps)
    assert "set -e" in recipe  # a failed step fails the target
    assert "docker-run" not in recipe and "env-file" not in recipe
    helps = subprocess.run(
        ["make", "help"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert "clean-clone" in helps


def test_clean_clone_venv_uses_a_supported_python() -> None:
    """pyproject allows 3.11-3.12; a bare `python3` may be newer and fail to install."""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "BOOT_PY ?= python3.11" in text
    recipe = text.split("clean-clone:", 1)[1].split("\n\n", 1)[0]
    assert "$(BOOT_PY) -m venv .venv" in recipe and "python3 -m venv" not in recipe


def _run_outside_git(
    tmp_path: Path, target: str, ceiling: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a target from a copy of the files a downloaded ZIP has, with no .git (PY stubbed)."""
    for name in ("Makefile", ".pre-commit-config.yaml", "scripts/version.sh", "pyproject.toml"):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / name).read_bytes())
    (tmp_path / "scripts/version.sh").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(ceiling or tmp_path.parent)
    stub = tmp_path / "py.sh"  # stands in for python: prints the version env it was given
    stub.write_text('#!/bin/sh\necho "APP_VERSION=$APP_VERSION GIT_SHA=$GIT_SHA"\n')
    stub.chmod(0o755)
    return subprocess.run(
        ["make", target, f"PY={stub}"], cwd=tmp_path, env=env, capture_output=True, text=True
    )


def test_install_from_a_zip_without_git_succeeds_and_skips_hooks(tmp_path: Path) -> None:
    result = _run_outside_git(tmp_path, "install")
    assert result.returncode == 0, result.stderr
    assert "skipping pre-commit install" in result.stdout


def test_run_from_a_zip_without_git_prints_no_git_error(tmp_path: Path) -> None:
    result = _run_outside_git(tmp_path, "run")
    assert result.returncode == 0, result.stderr
    assert "fatal" not in result.stderr
    # No git: the footer still names the release, read from pyproject.toml.
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert version and f"APP_VERSION=v{version.group(1)} GIT_SHA=unknown" in result.stdout


def test_install_from_a_zip_unpacked_inside_another_repo_skips_hooks(tmp_path: Path) -> None:
    """Only this folder's own checkout gets hooks; never an enclosing repo's config."""
    outer = tmp_path / "outer"
    inner = outer / "callintelligence-main"
    inner.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-q", str(outer)], check=True, env=env)
    result = _run_outside_git(inner, "install", ceiling=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "skipping pre-commit install" in result.stdout
    hooks = subprocess.run(
        ["git", "config", "--local", "--get", "core.hooksPath"],
        cwd=outer,
        env=env,
        capture_output=True,
        text=True,
    )
    assert hooks.stdout == ""


def test_run_from_a_zip_inside_another_repo_shows_the_pyproject_version(tmp_path: Path) -> None:
    """The enclosing repo's tags and commit must never end up in this app's footer."""
    outer = tmp_path / "outer"
    inner = outer / "callintelligence-main"
    inner.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull  # no signing or hooks from the developer's config
    subprocess.run(["git", "init", "-q", str(outer)], check=True, env=env)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
        cwd=outer,
        check=True,
        env=env,
    )
    subprocess.run(["git", "tag", "v9.9.9"], cwd=outer, check=True, env=env)
    result = _run_outside_git(inner, "run", ceiling=tmp_path)
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert version and f"APP_VERSION=v{version.group(1)} GIT_SHA=unknown" in result.stdout
