"""scripts/deploy_space.sh --dry-run against a fixture repo (SPEC §13 Deploy). No network."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "deploy_space.sh"
FRONT_MATTER = "---\ntitle: CallIntelligence\nsdk: docker\napp_port: 7860\n---\n"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(repo: Path, rel: str, text: str = "x\n") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.name", "t")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "commit.gpgsign", "false")
    _git(r, "config", "tag.gpgsign", "false")  # hermetic: global signing must not leak in
    for rel in ["src/pkg/mod.py", "app.py", "pyproject.toml", "requirements.lock", "Dockerfile"]:
        _write(r, rel)
    _write(r, ".dockerignore", ".git\n")
    _write(r, "data/samples/a.txt")
    _write(r, "data/audio/private.wav")
    _write(r, "README.md", "# CallIntelligence\n")
    _write(r, "tests/test_x.py")
    _write(r, "docs/spec/SPEC.md")
    _write(r, ".env.example")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "init")
    return r


def _run(repo: Path, *args: str, env: dict[str, str] | None = None):
    full_env = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo.parent),
        "CALLINTELLIGENCE_ROOT": str(repo),
        "TMPDIR": str(repo.parent),
        "HF_TOKEN": "hf_FAKE_not_used",
        "DEPLOY_PYTHON": sys.executable,
        **(env or {}),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=repo, env=full_env, capture_output=True, text=True
    )


def _export_dir(result: subprocess.CompletedProcess[str]) -> Path:
    path = Path(result.stdout.strip().splitlines()[-1])
    assert path.is_dir(), result.stdout + result.stderr
    return path


def _files(base: Path) -> set[str]:
    return {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}


def test_dry_run_exports_only_allowlisted_paths(repo: Path) -> None:
    result = _run(repo, "--dry-run")
    assert result.returncode == 0, result.stderr
    files = _files(_export_dir(result))
    assert files == {
        "src/pkg/mod.py",
        "app.py",
        "pyproject.toml",
        "requirements.lock",
        "Dockerfile",
        ".dockerignore",
        "README.md",
        "BUILD_INFO",
    }


def test_dry_run_env_var_and_no_token_needed(repo: Path) -> None:
    result = _run(repo, env={"DRY_RUN": "1", "HF_TOKEN": ""})
    assert result.returncode == 0, result.stderr
    assert (_export_dir(result) / "BUILD_INFO").is_file()
    assert "hf_" not in result.stdout + result.stderr


def test_readme_has_space_front_matter(repo: Path) -> None:
    export = _export_dir(_run(repo, "--dry-run"))
    text = (export / "README.md").read_text()
    assert text.startswith(FRONT_MATTER)
    assert text.endswith("# CallIntelligence\n")
    assert (repo / "README.md").read_text() == "# CallIntelligence\n"


def test_build_info_matches_version_script(repo: Path) -> None:
    export = _export_dir(_run(repo, "--dry-run"))
    version_sh = ROOT / "scripts" / "version.sh"
    version = subprocess.run(
        [str(version_sh)], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    sha = _git(repo, "rev-parse", "--short", "HEAD")
    assert (export / "BUILD_INFO").read_text() == f"APP_VERSION={version}\nGIT_SHA={sha}\n"


def test_tag_selects_ref_and_exact_tag_version(repo: Path) -> None:
    _git(repo, "tag", "v1.0.0")
    _write(repo, "app.py", "changed\n")
    _git(repo, "commit", "-qam", "later")
    export = _export_dir(_run(repo, "--dry-run", env={"TAG": "v1.0.0"}))
    assert (export / "app.py").read_text() == "x\n"
    assert "APP_VERSION=v1.0.0\n" in (export / "BUILD_INFO").read_text()


def test_missing_paths_are_skipped_not_an_error(repo: Path) -> None:
    result = _run(repo, "--dry-run")
    assert result.returncode == 0
    assert "LICENSE" in result.stderr  # reported as skipped
    assert "LICENSE" not in _files(_export_dir(result))


def test_exports_committed_state_not_working_tree(repo: Path) -> None:
    _write(repo, "app.py", "uncommitted\n")
    _write(repo, "src/untracked.py")
    export = _export_dir(_run(repo, "--dry-run"))
    assert (export / "app.py").read_text() == "x\n"
    assert not (export / "src" / "untracked.py").exists()


def test_local_progress_json_is_copied(repo: Path) -> None:
    _write(repo, "docs/progress/progress.json", '{"m": 0}\n')
    export = _export_dir(_run(repo, "--dry-run"))
    assert (export / "docs/progress/progress.json").read_text() == '{"m": 0}\n'


def test_unknown_ref_fails_exit_2(repo: Path) -> None:
    result = _run(repo, "--dry-run", env={"TAG": "v9.9.9"})
    assert result.returncode == 2
    assert "unknown ref" in result.stderr


def test_unknown_argument_exit_2(repo: Path) -> None:
    assert _run(repo, "--bogus").returncode == 2


def test_real_run_with_malformed_space_id_exit_2_without_network(repo: Path) -> None:
    # Python helper lives in the real repo's scripts dir; the fixture root only supplies the tree.
    result = _run(repo, env={"HF_SPACE_ID": "not-a-space-id"})
    assert result.returncode == 2
    assert "not-a-space-id" not in result.stdout + result.stderr
    # export dir was cleaned up, nothing pushed
    assert "callintelligence-space" not in result.stdout


def test_real_run_reminds_about_the_session_salt_secret_without_reading_secrets(
    repo: Path,
) -> None:
    result = _run(repo, env={"HF_SPACE_ID": "not-a-space-id", "SESSION_ID_SALT": "x" * 40})
    assert "SESSION_ID_SALT" in result.stderr and "32" in result.stderr
    assert "v0.6.0" not in result.stderr  # every Space deploy needs it now, not "from v0.6.0"
    # the demo limits are Space variables too (SPEC §11)
    assert "DAILY_CALL_CAP" in result.stderr and "RATE_LIMIT_GLOBAL_PER_MIN" in result.stderr
    assert "x" * 40 not in result.stdout + result.stderr  # the value is never read or printed


def test_salt_reminder_is_shown_once_then_a_local_marker_silences_it(repo: Path) -> None:
    env = {"HF_SPACE_ID": "not-a-space-id"}
    marker = repo / ".queue" / "salt-reminder-shown"
    assert not marker.exists()
    first = _run(repo, env=env)
    assert "SESSION_ID_SALT" in first.stderr
    assert marker.is_file() and marker.read_text().isdigit()  # a checksum only: no secret
    second = _run(repo, env=env)
    assert "SESSION_ID_SALT" not in second.stderr
    marker.unlink()
    assert "SESSION_ID_SALT" in _run(repo, env=env).stderr  # deleting the marker re-arms it


def test_reminder_shows_again_when_its_text_changes(repo: Path) -> None:
    env = {"HF_SPACE_ID": "not-a-space-id"}
    marker = repo / ".queue" / "salt-reminder-shown"
    assert "SESSION_ID_SALT" in _run(repo, env=env).stderr
    assert "SESSION_ID_SALT" not in _run(repo, env=env).stderr
    marker.write_text("1")  # a marker from an older reminder text
    assert "SESSION_ID_SALT" in _run(repo, env=env).stderr
    assert marker.read_text() != "1"
    assert "SESSION_ID_SALT" not in _run(repo, env=env).stderr


def test_dry_run_does_not_print_the_salt_reminder(repo: Path) -> None:
    assert "SESSION_ID_SALT" not in _run(repo, "--dry-run").stderr


def test_progress_json_with_home_path_blocks_deploy(repo: Path) -> None:
    _write(repo, "docs/progress/progress.json", '{"n": "' + "/Users" + "/alice" + '/x"}\n')
    result = _run(repo, "--dry-run")
    assert result.returncode != 0
    assert "public-check" in result.stderr + result.stdout


def test_only_mp3_samples_are_exported(repo: Path) -> None:
    """From M6 (ADR-009 addendum) the six sample calls ship in the export; nothing else in data/."""
    _write(repo, "data/samples/01_normal.mp3", "ID3 fake\n")
    _write(repo, "data/samples/bad.ogg", "OggS fake\n")
    _write(repo, "data/audio/private.mp3", "ID3 private\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "samples")
    files = _files(_export_dir(_run(repo, "--dry-run")))
    assert {f for f in files if f.startswith("data/")} == {"data/samples/01_normal.mp3"}


def test_deploy_uploads_samples_without_token_echo() -> None:
    """The push is one upload_folder commit via smoke.py; no git push, header or token handling."""
    text = SCRIPT.read_text()
    assert "--upload-deploy" in text and "data/samples" in text
    for forbidden in ("git push", "extraHeader", "Authorization", "auth_header", "HF_TOKEN"):
        assert forbidden not in text
