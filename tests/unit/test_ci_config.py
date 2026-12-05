"""GitHub CI config contract tests (REQ-DEP-04, REQ-DEP-06)."""

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
GITHUB = ROOT / ".github"
SHA_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
REQUIRED_HEADINGS = [
    "Summary",
    "Spec / rubric refs",
    "P-rules touched",
    "Tests",
    "How to try",
    "Checklist",
]
FORBIDDEN_WORDS = ["learn", "review notes", "course", "/Users/", "/home/"]


def _ci() -> dict[str, Any]:
    data = yaml.safe_load((GITHUB / "workflows" / "ci.yml").read_text())
    assert isinstance(data, dict)
    return data


def _triggers(ci: dict[str, Any]) -> dict[str, Any]:
    # PyYAML (YAML 1.1) parses the key `on` as boolean True.
    return ci["on"] if "on" in ci else ci[True]


def _steps(ci: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for job in ci["jobs"].values() for s in job["steps"]]


def _run_text(ci: dict[str, Any]) -> str:
    return "\n".join(s.get("run", "") for s in _steps(ci))


def test_triggers_pr_and_push_main() -> None:
    trig = _triggers(_ci())
    assert "pull_request" in trig
    assert trig["push"]["branches"] == ["main"]


def test_weekly_schedule_and_manual_dispatch_run_the_audit() -> None:
    """SC-2: a new CVE in a locked package is found without a push (pip-audit weekly)."""
    ci = _ci()
    trig = _triggers(ci)
    assert [entry["cron"] for entry in trig["schedule"]] == ["0 6 * * 1"]
    assert "workflow_dispatch" in trig
    jobs = ci["jobs"]
    audit = jobs["audit"]
    assert "needs" not in audit and "if" not in audit  # nothing skips it on the schedule
    assert any("pip-audit" in s.get("run", "") for s in audit["steps"])
    # every other job is skipped on the schedule (directly or through `needs: lint`)
    for name in ("lint", "gitleaks"):
        assert jobs[name]["if"] == "github.event_name != 'schedule'", name
    assert jobs["test"]["needs"] == "lint" and jobs["docker"]["needs"] == "test"


def test_every_action_pinned_to_sha() -> None:
    uses = [s["uses"] for s in _steps(_ci()) if "uses" in s]
    assert uses
    for u in uses:
        assert SHA_RE.match(u), f"not pinned to a 40-hex SHA: {u}"


def test_top_level_permissions_read_only() -> None:
    assert _ci()["permissions"] == {"contents": "read"}


def test_no_job_has_write_permission() -> None:
    for name, job in _ci()["jobs"].items():
        perms = job.get("permissions", {})
        assert isinstance(perms, dict), name
        assert "write" not in perms.values() and "write-all" not in perms.values(), name


def test_every_job_has_timeout() -> None:
    for name, job in _ci()["jobs"].items():
        assert isinstance(job.get("timeout-minutes"), int), name


def test_concurrency_cancels_in_progress() -> None:
    assert _ci()["concurrency"]["cancel-in-progress"] is True


def test_checkout_does_not_persist_credentials() -> None:
    checkouts = [s for s in _steps(_ci()) if s.get("uses", "").startswith("actions/checkout@")]
    assert checkouts
    for s in checkouts:
        assert s["with"]["persist-credentials"] is False


def test_no_event_context_in_run_scripts() -> None:
    for s in _steps(_ci()):
        assert "${{ github.event" not in s.get("run", "")


def test_python_311_with_pip_cache() -> None:
    setups = [s for s in _steps(_ci()) if s.get("uses", "").startswith("actions/setup-python@")]
    assert setups
    for s in setups:
        assert s["with"]["python-version"] == "3.11"
        assert s["with"]["cache"] == "pip"


def test_runs_required_commands() -> None:
    text = _run_text(_ci())
    for cmd in ("make install", "make lint", "make test-all", "make docker-build", "pip-audit"):
        assert cmd in text, cmd
    assert "make public-check" in text


def test_docker_smoke_uses_mock_provider() -> None:
    text = _run_text(_ci())
    assert "LLM_PROVIDER=mock" in text
    assert "localhost:7860" in text


def test_docker_job_checks_container_contract() -> None:
    steps = _ci()["jobs"]["docker"]["steps"]
    matches = [s for s in steps if "Container contract" in s.get("name", "")]
    assert matches, "no Container contract step"
    run = str(matches[0]["run"])
    assert "id -u" in run and "1000" in run
    assert "--network none" in run and "model.bin" in run
    assert "faster-whisper-tiny" in run
    assert '"^.env$"' in run
    assert "! test -w /app/src" in run  # code is read-only to the app user
    assert "ffmpeg -version" in run


def test_docker_job_checks_docker_mode_data_volume_smoke_and_restart_persistence() -> None:
    job = _ci()["jobs"]["docker"]
    steps = job["steps"]
    run = next(s for s in steps if "restart persistence" in s.get("name", ""))["run"]
    assert "-e APP_ENV=space" in run and "-e LLM_PROVIDER=mock" in run
    # space mode defaults the DB to /tmp; the restart check needs it on the mounted volume
    assert "-e DB_PATH=/app/data/calls.db" in run
    assert "/app/data/calls.db" in run.split("count_records")[1]
    assert "openssl rand -hex 32" in run and '-e SESSION_ID_SALT="$salt"' in run  # throwaway salt
    assert '-v "$vol":/app/data' in run and "test -w /app/data" in run
    assert "scripts/smoke.py --url http://127.0.0.1:7860 --milestone M6" in run
    assert "APP_ENV=space SHOW_PROGRESS_TAB=false python scripts/smoke.py" in run
    # M7 (public build): the same container, SHOW_PROGRESS_TAB=false, tab absent, after M6
    m7 = (
        "APP_ENV=space SHOW_PROGRESS_TAB=false python scripts/smoke.py "
        "--url http://127.0.0.1:7860 --milestone M7"
    )
    assert m7 in run and "-e SHOW_PROGRESS_TAB=false" in run
    assert run.index("--milestone M6") < run.index("--milestone M7") < run.index("docker restart")
    assert run.index("scripts/smoke.py") < run.index("docker restart")
    assert run.count("count_records") >= 4 and '[ "$before" = "$after" ]' in run
    # a Space start seeds 6 rows: the check waits for them and needs the smoke run to add more
    assert '[ "$seeded" -ge 6 ]' in run and '[ "$before" -gt "$seeded" ]' in run
    assert run.index("-ge 6") < run.index("scripts/smoke.py")
    assert "call_records" in run
    # M6 gate: a restart on a non-empty volume must not re-seed. The job waits for the skip line,
    # then requires exactly one "seeded" line across both starts and an unchanged count.
    restart = run[run.index("docker restart") :]
    assert "demo seeding skipped: call_records not empty" in restart
    assert 'grep -c "seeded [0-9]* demo calls"' in restart and '[ "$seed_lines" = "1" ]' in restart
    assert restart.index("demo seeding skipped") < restart.index('[ "$before" = "$after" ]')
    # the live-only cap check is stated, so its absence from CI is a decision, not a gap
    assert "--cap-check is live-only" in run
    cleanup = next(s for s in steps if s.get("if") == "always()" and "Stop" in s["name"])
    assert "docker rm -f" in cleanup["run"] and "docker volume rm" in cleanup["run"]
    assert job["needs"] == "test"


def test_gitleaks_step_with_full_history() -> None:
    job = _ci()["jobs"]["gitleaks"]
    assert any(s.get("uses", "").startswith("gitleaks/gitleaks-action@") for s in job["steps"])
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    assert "needs" not in job


def test_job_ordering() -> None:
    jobs = _ci()["jobs"]
    assert jobs["test"]["needs"] == "lint"
    assert jobs["docker"]["needs"] == "test"


def test_dependabot_covers_ecosystems() -> None:
    data = yaml.safe_load((GITHUB / "dependabot.yml").read_text())
    assert data["version"] == 2
    assert {u["package-ecosystem"] for u in data["updates"]} >= {"pip", "github-actions", "docker"}
    for u in data["updates"]:
        assert u["schedule"]["interval"] == "weekly"


def test_pr_template_headings() -> None:
    text = (GITHUB / "pull_request_template.md").read_text()
    headings = re.findall(r"^#{1,3}\s+(.+?)\s*$", text, flags=re.M)
    for h in REQUIRED_HEADINGS:
        assert h in headings, h


def test_github_files_have_no_forbidden_words() -> None:
    for path in (
        GITHUB / "pull_request_template.md",
        GITHUB / "dependabot.yml",
        GITHUB / "workflows" / "ci.yml",
    ):
        text = path.read_text().lower()
        for word in FORBIDDEN_WORDS:
            assert word.lower() not in text, f"{path.name}: {word}"


# ADR-006: CVEs accepted only for packages pinned by the Gradio 5.x requirement or by
# missing Intel-macOS wheels. Anything else must be fixed, not ignored.
AUDIT_IGNORE = ROOT / ".pip-audit-ignore"
ACCEPTED_PACKAGES = {"gradio", "pillow", "starlette", "cryptography"}
VULN_ID_RE = re.compile(r"^(PYSEC|CVE|GHSA)-[0-9A-Za-z-]+$")


def _ignore_entries() -> list[tuple[str, str]]:
    entries = []
    for line in AUDIT_IGNORE.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        vuln_id, _, package = (part.strip() for part in line.partition("#"))
        entries.append((vuln_id, package))
    return entries


def test_pip_audit_uses_ignore_file() -> None:
    audit_runs = [
        s["run"] for s in _ci()["jobs"]["audit"]["steps"] if "pip-audit" in s.get("run", "")
    ]
    assert audit_runs and all(".pip-audit-ignore" in r for r in audit_runs)


def test_audit_ignore_entries_are_well_formed_and_accepted() -> None:
    entries = _ignore_entries()
    assert entries
    ids = [vuln_id for vuln_id, _ in entries]
    assert len(ids) == len(set(ids)), "duplicate vuln id"
    for vuln_id, package in entries:
        assert VULN_ID_RE.match(vuln_id), vuln_id
        assert package in ACCEPTED_PACKAGES, f"{vuln_id}: {package} is not an accepted package"


DEPENDABOT_CAPS = {
    "gradio": [">=6"],
    "huggingface-hub": [">=2"],
    "pydantic": [">=2.12.4"],
    "langchain-google-genai": [">=4.4"],
    "mutmut": [">=3.8"],
}


def test_dependabot_pip_ignores_adr003_caps() -> None:
    data = yaml.safe_load((GITHUB / "dependabot.yml").read_text())
    pip = next(u for u in data["updates"] if u["package-ecosystem"] == "pip")
    ignores = {i["dependency-name"]: i["versions"] for i in pip["ignore"]}
    assert ignores == DEPENDABOT_CAPS


def test_docker_job_dumps_container_logs_on_failure_before_cleanup() -> None:
    steps = _ci()["jobs"]["docker"]["steps"]
    names = [s.get("name") for s in steps]
    logs = steps[names.index("Container logs on failure")]
    assert logs["if"] == "failure()"
    for container in ("callintelligence-docker", "callintelligence-smoke"):
        assert f"docker logs {container}" in logs["run"]
    assert names.index("Container logs on failure") < names.index("Stop containers")


def _docker_run_text() -> str:
    return "\n".join(s.get("run", "") for s in _ci()["jobs"]["docker"]["steps"])


def test_ci_docker_job_does_not_make_install() -> None:
    """The docker job only needs the smoke client, not the whole dev stack (REQ-DEP-01)."""
    assert "make install" not in _docker_run_text()


def test_ci_docker_job_installs_the_smoke_client_pinned_by_the_lock() -> None:
    """smoke.py imports httpx, huggingface_hub and gradio_client, plus src.* (pydantic,
    langchain-core, python-dotenv) for the shared constants; versions come from the lock."""
    installs = [
        s["run"] for s in _ci()["jobs"]["docker"]["steps"] if "pip install" in s.get("run", "")
    ]
    assert len(installs) == 1
    cmd = installs[0]
    assert "-c requirements.lock" in cmd
    for pkg in [
        "httpx",
        "gradio-client",
        "huggingface-hub",
        "pydantic",
        "langchain-core",
        "python-dotenv",
    ]:
        assert pkg in cmd, pkg


def test_ci_has_lock_drift_step() -> None:
    """A lock-drift step recompiles with the `make lock` flags and diffs the pins."""
    steps = [s for s in _steps(_ci()) if "drift" in s.get("name", "").lower()]
    assert len(steps) == 1
    run = steps[0]["run"]
    make_lock = next(
        line for line in (ROOT / "Makefile").read_text().splitlines() if "piptools compile" in line
    )
    flags = re.findall(r"--(?:generate-hashes|no-emit-index-url|strip-extras)", make_lock)
    assert "pip-compile" in run or "piptools compile" in run
    assert all(f in run for f in flags) and "--upgrade" not in run
    assert "diff" in run and "pyproject.toml" in run
