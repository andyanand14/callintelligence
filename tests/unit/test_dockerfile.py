"""Static contract tests for the production Dockerfile and .dockerignore (REQ-DEP-02, RB7)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _instructions() -> list[tuple[str, str]]:
    """Parse the Dockerfile into (INSTRUCTION, args) pairs, joining line continuations."""
    text = (ROOT / "Dockerfile").read_text().replace("\\\n", " ")
    out: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, _, args = line.partition(" ")
        out.append((name.upper(), args.strip()))
    return out


def _index(name: str, pattern: str) -> int:
    for i, (n, a) in enumerate(_instructions()):
        if n == name and re.search(pattern, a):
            return i
    raise AssertionError(f"no {name} instruction matching {pattern!r}")


def _ignore_lines() -> list[str]:
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    return [x.strip() for x in lines if x.strip() and not x.strip().startswith("#")]


def test_base_image_pinned_by_digest() -> None:
    first = _instructions()[0]
    assert first[0] == "FROM"
    assert re.fullmatch(r"python:3\.11-slim@sha256:[0-9a-f]{64}", first[1])


def test_ffmpeg_installed_via_apt_without_recommends_and_lists_removed() -> None:
    i = _index("RUN", r"apt-get install .*ffmpeg")
    args = _instructions()[i][1]
    assert "--no-install-recommends" in args
    assert "rm -rf /var/lib/apt/lists" in args


def test_non_root_user_uid_1000_created() -> None:
    _index("RUN", r"useradd .*-u 1000")


def test_last_user_before_cmd_is_non_root() -> None:
    ins = _instructions()
    cmd = max(i for i, (n, _) in enumerate(ins) if n == "CMD")
    users = [a for i, (n, a) in enumerate(ins) if n == "USER" and i < cmd]
    assert users, "no USER instruction before CMD"
    assert users[-1] in {"user", "1000", "1000:1000"}
    # root only for the code copy and install, after the Whisper bake; the final USER resets it
    bake = _index("RUN", r"download_model\('tiny'\)")
    for i, (n, a) in enumerate(ins):
        if n == "USER" and a.split(":")[0] in {"root", "0"}:
            assert i > bake


def test_hf_home_under_home_user() -> None:
    env = " ".join(a for n, a in _instructions() if n == "ENV")
    assert re.search(r"HF_HOME=/home/user/", env)
    assert re.search(r"HOME=/home/user\b", env)


def test_whisper_tiny_baked_after_user_switch() -> None:
    dl = _index("RUN", r"faster_whisper import download_model.*download_model\('tiny'\)")
    user = _index("USER", r"^(user|1000)")
    assert dl > user
    assert "revision" not in _instructions()[dl][1]


def test_hf_hub_offline_set_only_after_the_bake_step() -> None:
    """The bake needs the network; once baked, runtime must never reach the Hub (ADR-013)."""
    dl = _index("RUN", r"download_model\('tiny'\)")
    offline = _index("ENV", r"HF_HUB_OFFLINE=1")
    assert offline > dl
    assert not any("HF_HUB_OFFLINE" in a for n, a in _instructions()[: dl + 1] if n == "ENV")


def test_whisper_baked_before_app_source_copy() -> None:
    dl = _index("RUN", r"download_model\('tiny'\)")
    app = _index("COPY", r"app\.py")
    assert dl < app


def test_workdir_app_is_not_chowned_to_the_runtime_user() -> None:
    _index("WORKDIR", r"^/app$")
    assert not any(
        n == "RUN" and re.search(r"chown\b[^&;]*\s/app(\s|$)", a) for n, a in _instructions()
    )


def test_code_is_copied_as_root_not_owned_by_the_app_user() -> None:
    """The app user must not be able to rewrite its own code (only data is writable)."""
    ins = _instructions()
    code = [a for n, a in ins if n == "COPY" and re.search(r"\b(src/|app\.py|pyproject\.toml)", a)]
    assert len(code) >= 3
    assert not any("--chown" in a for a in code)
    assert not any(n == "COPY" and "--chown" in a for n, a in ins)
    copy_app = _index("COPY", r"app\.py")
    root = max(i for i, (n, a) in enumerate(ins) if n == "USER" and a in {"root", "0"})
    final_user = max(i for i, (n, a) in enumerate(ins) if n == "USER")
    assert root < copy_app < final_user


def test_healthcheck_targets_port_7860_root() -> None:
    i = _index("HEALTHCHECK", r"CMD")
    args = _instructions()[i][1]
    assert re.search(r"http://127\.0\.0\.1:7860/['\"]", args)
    assert "--start-period" in args


def test_healthcheck_timeouts_leave_room_for_a_slow_first_response() -> None:
    args = _instructions()[_index("HEALTHCHECK", r"CMD")][1]
    assert "--timeout=12s" in args
    assert "timeout=10)" in args


def test_build_info_wildcard_copy_kept() -> None:
    _index("COPY", r"app\.py BUILD_INFO\* /app/")


def test_progress_json_wildcard_copy_kept() -> None:
    _index("COPY", r"pyproject\.toml doc\[s\]/progress/progress\.json\* ")


def test_port_env_and_cmd() -> None:
    _index("EXPOSE", r"^7860$")
    _index("ENV", r"GRADIO_SERVER_NAME=0\.0\.0\.0")
    _index("ENV", r"GRADIO_SERVER_PORT=7860")
    assert _instructions()[-1] == ("CMD", '["python", "app.py"]')


def test_dockerignore_excludes_secrets_and_private_docs() -> None:
    lines = _ignore_lines()
    for needed in (".env", ".git", ".queue", "data/*.db", "docs/source"):
        assert needed in lines, needed


def test_dockerignore_keeps_runtime_files() -> None:
    lines = _ignore_lines()
    for needed in ("BUILD_INFO", "app.py", "src", "pyproject.toml", "requirements.lock"):
        assert needed not in lines
    assert not any(x.startswith(("BUILD_INFO", "src/", "data/samples")) for x in lines)
    assert "!docs/progress/progress.json" in lines


def test_lock_installed_with_require_hashes() -> None:
    i = _index("RUN", r"pip install .*-r requirements\.lock")
    assert "--require-hashes" in _instructions()[i][1]


def test_local_package_install_leaves_no_build_artefacts() -> None:
    i = _index("RUN", r"pip install .*--no-deps \.")
    args = _instructions()[i][1]
    assert re.search(r"rm -rf .*\bbuild\b", args)
    assert "*.egg-info" in args


def test_dockerfile_data_dir_owned_by_user() -> None:
    """A named volume mounted on a missing path is created root-owned and uid 1000 could not
    write the SQLite file; the image must ship /app/data owned by the runtime user (REQ-RPT-06)."""
    i = _index("RUN", r"mkdir -p /app/data\b.*chown user:user /app/data\b")
    assert i < _index("USER", r"^(user|1000)")


def test_default_db_path_is_under_the_data_dir() -> None:
    """WORKDIR /app plus the relative default puts the DB in /app/data, the volume mount point."""
    from src.utils.config import DEFAULT_DB_PATH

    assert Path("/app", DEFAULT_DB_PATH).parent == Path("/app/data")


def test_sample_mp3s_are_copied_for_seeding() -> None:
    """M6 S4: the Space seeds from /app/data/samples; only the .mp3 files are baked in."""
    i = _index("COPY", r"dat\[a\]/samples/\*\.mp3")
    assert "--chown" not in _instructions()[i][1]  # root-owned, read-only to the app user
    assert _instructions()[i][1].endswith("/app/data/samples/")


def test_ffmpeg_apt_version_pinned() -> None:
    """ffmpeg is pinned to a major.minor wildcard (exact Debian revisions leave the archive)."""
    installs = [a for n, a in _instructions() if n == "RUN" and "apt-get install" in a]
    assert installs and all(re.search(r"\bffmpeg=\d+:\d+\.\d+\.\*", a) for a in installs)
