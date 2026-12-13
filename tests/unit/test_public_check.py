"""Public-check scanner tests (REQ-DEP-06, SPEC 21.3 and 21.4).

Every planted secret is built by concatenation, so neither gitleaks nor the
scanner itself sees a finding in this file.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("public_check", ROOT / "scripts" / "public_check.py")
assert _spec and _spec.loader
pc = importlib.util.module_from_spec(_spec)
sys.modules["public_check"] = pc
_spec.loader.exec_module(pc)

HF = "hf" + "_"
BODY = "A" * 20
COURSE = "one two three four five six seven eight nine ten eleven twelve thirteen"


def _rule_ids(text: str, path: str = "docs/x.md", allow: list | None = None) -> list[str]:
    return [f.rule for f in pc.scan_text(path, text, list(pc.GENERIC_RULES), allow or [])]


@pytest.mark.parametrize(
    "text",
    [
        "see " + "/Users" + "/alice" + "/work/file.py",
        "cd " + "/home" + "/bob" + "/proj",
        "C:" + "\\Users" + "\\carol" + "\\Desktop",
    ],
)
def test_home_path_caught(text: str) -> None:
    assert _rule_ids(text) == ["HOME_PATH"]


@pytest.mark.parametrize(
    "text", ["/Users" + "/<you>/x", "~/work", "/home" + "/runner/work", "/Users" + "/$USER/x"]
)
def test_home_path_placeholders_pass(text: str) -> None:
    assert _rule_ids(text) == []


@pytest.mark.parametrize("prefix", ["hf" + "_", "sk" + "-", "gsk" + "_", "AI" + "za"])
def test_token_caught(prefix: str) -> None:
    assert _rule_ids(f"KEY={prefix}{BODY}") == ["TOKEN"]


def test_short_token_body_passes() -> None:
    assert _rule_ids(HF + "abc") == []
    assert _rule_ids("task-" + BODY) == []


def test_token_finding_never_echoes_value() -> None:
    token = HF + BODY
    out = [
        pc.format_finding(f) for f in pc.scan_text("a.md", f"x {token}", list(pc.GENERIC_RULES), [])
    ]
    assert out and all(token not in line and BODY not in line for line in out)
    assert out[0].startswith("a.md:1: TOKEN ")


def test_email_caught() -> None:
    assert _rule_ids("mail " + "jane" + "@" + "corp-real" + ".com") == ["EMAIL"]


@pytest.mark.parametrize(
    "domain",
    [
        "co.com",
        "example.org",
        "example.com",
        "x.io",
        "mail.co.uk",
        "sub.example.org",
        "anthropic.com",
        "users.noreply.github.com",
    ],
)
def test_email_allowed_domains_pass(domain: str) -> None:
    local = "noreply" if domain == "anthropic.com" else "someone"
    assert _rule_ids(f"{local}@{domain}") == []


def test_email_lookalike_domain_caught() -> None:
    assert _rule_ids("a@" + "notexample.org") == ["EMAIL"]
    assert _rule_ids("a@" + "example.org.evil.net") == ["EMAIL"]


@pytest.mark.parametrize(
    "text",
    [
        "https://huggingface.co/spaces/" + "someone/demo-app",
        "https://" + "demo-app" + ".hf.space/",
    ],
)
def test_space_url_caught(text: str) -> None:
    assert _rule_ids(text) == ["SPACE_URL"]


@pytest.mark.parametrize(
    "text",
    [
        "https://huggingface.co/spaces/<owner>/<space>",
        "https://huggingface.co/spaces/${space_id}",
        "https://huggingface.co/spaces/{owner}/{name}",
        "https://{slug}.hf.space/",
        "https://${slug}.hf.space/",
        "*.hf.space",
    ],
)
def test_space_url_placeholders_pass(text: str) -> None:
    assert _rule_ids(text) == []


@pytest.mark.parametrize("text", ["06:15" + "–18:45", "8:30" + "-16:30", "05:45" + " to 20:15"])
def test_window_time_caught(text: str) -> None:
    assert _rule_ids(f"hours {text} weekdays") == ["WINDOW_TIME"]


def test_single_clock_time_passes() -> None:
    assert _rule_ids("started at 09:30 sharp") == []


@pytest.mark.parametrize(
    "path",
    [
        "docs/reviews/x.md",
        "docs/decisions/ADR-1.md",
        "docs/plan/M0/PLAN.md",
        "docs/learn/n.md",
        "docs/progress/progress.json",
        "docs/source/rubric.md",
        ".queue/M0-S1.patch",
        ".env",
        "BUILD_INFO",
        ".public-check.local",
        "data/x.db",
        "data/audio/a.wav",
        "notes.txt",
    ],
)
def test_path_not_allowed(path: str) -> None:
    assert [f.rule for f in pc.check_paths([path], [])] == ["PATH_NOT_ALLOWED"]


@pytest.mark.parametrize(
    "path",
    [
        "app.py",
        "src/ui/tabs.py",
        "tests/unit/test_x.py",
        "Makefile",
        ".env" + ".example",
        "docs/spec/SPEC.md",
        "docs/images/shot.png",
        "data/samples/a.wav",
        "scripts/public_check.py",
        ".github/workflows/ci.yml",
        ".pre-commit-config.yaml",
        ".public-check-allow",
        ".pip-audit-ignore",
        ".claude/commands/ec-resume.md",
        "docs/requirements.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
    ],
)
def test_allowlisted_paths_pass(path: str) -> None:
    assert pc.check_paths([path], []) == []


def test_allow_entry_suppresses_only_matching_finding() -> None:
    text = f"x {HF + BODY}\nmail " + "a@" + "corp-real" + ".com"
    allow = pc.load_allow("# c\n\nfoo/*.md TOKEN\n")
    assert _rule_ids(text, "foo/a.md", allow) == ["EMAIL"]
    assert _rule_ids(text, "bar/a.md", allow) == ["TOKEN", "EMAIL"]


def test_allow_entry_with_substring_needs_the_substring() -> None:
    allow = pc.load_allow("docs/*.md WINDOW_TIME rule text\n")
    ok = "rule text 06:15" + "-18:45"
    bad = "other 06:15" + "-18:45"
    assert _rule_ids(ok, "docs/a.md", allow) == []
    assert _rule_ids(bad, "docs/a.md", allow) == ["WINDOW_TIME"]


def test_load_allow_parses_fields() -> None:
    (entry,) = pc.load_allow("a/* TOKEN some literal # not a comment\n")
    assert (entry.glob, entry.rule) == ("a/*", "TOKEN")
    assert entry.substring == "some literal # not a comment"


def test_path_allow_entry() -> None:
    allow = pc.load_allow("notes.txt PATH_NOT_ALLOWED\n")
    assert pc.check_paths(["notes.txt"], allow) == []


def test_load_personal_ignores_comments_and_blanks() -> None:
    assert pc.load_personal("# c\n\n  Alice Smith \nbob\n") == ["Alice Smith", "bob"]


def test_personal_value_caught_case_insensitive_without_echo() -> None:
    value = "Zed" + "Quux"
    rules = pc.personal_rules([value])
    (f,) = pc.scan_text("a.md", f"hello {value.lower()} there", rules, [])
    assert f.rule == "PERSONAL"
    assert value.lower() not in pc.format_finding(f).lower()


def test_course_text_ngram_caught() -> None:
    course = "The quick brown fox jumps over the lazy dog while the cat watches from afar today"
    grams = pc.build_ngrams([course], n=12)
    copied = "intro\nthe QUICK brown fox, jumps over the lazy dog; while the cat watches from"
    (f,) = pc.scan_course("a.md", copied, grams, [], n=12)
    assert (f.rule, f.line) == ("COURSE_TEXT", 2)
    assert pc.scan_course("a.md", "the quick brown fox only", grams, [], n=12) == []


def _run(tmp_path: Path, files: dict[str, str], *args: str) -> int:
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    hidden = ("docs/source/", ".public-check.local")  # git-ignored, never tracked
    listed = [rel for rel in files if not rel.startswith(hidden)]
    return pc.main(list(args), ls_files=lambda: listed, root=tmp_path)


def test_main_clean_tree_returns_0(tmp_path: Path) -> None:
    assert _run(tmp_path, {"README.md": "hello", "src/a.py": "x = 1\n"}) == 0


def test_main_dirty_tree_returns_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    token = HF + BODY
    assert _run(tmp_path, {"README.md": f"key {token}\n"}) == 1
    out = capsys.readouterr().out
    assert "README.md:1: TOKEN" in out and token not in out


def test_main_flags_disallowed_path(tmp_path: Path) -> None:
    assert _run(tmp_path, {"notes.txt": "hi"}) == 1


def test_main_uses_allow_file(tmp_path: Path) -> None:
    files = {"README.md": f"key {HF + BODY}\n", ".public-check-allow": "README.md TOKEN\n"}
    assert _run(tmp_path, files) == 0


def test_main_local_rules_run_without_ci(tmp_path: Path) -> None:
    value = "Zed" + "Quux"
    files = {"README.md": f"by {value}\n", ".public-check.local": f"# me\n{value}\n"}
    assert _run(tmp_path, files) == 1


def test_main_ci_skips_personal_and_course(tmp_path: Path) -> None:
    value = "Zed" + "Quux"
    files = {
        "README.md": f"by {value}\n{COURSE}\n",
        ".public-check.local": f"{value}\n",
        "docs/source/c.md": COURSE,
    }
    assert _run(tmp_path, files, "--ci") == 0
    assert _run(tmp_path, files) == 1


def test_main_course_rule_runs_locally(tmp_path: Path) -> None:
    assert _run(tmp_path, {"README.md": COURSE + "\n", "docs/source/c.md": COURSE}) == 1


def test_main_skips_local_rules_when_inputs_missing(tmp_path: Path) -> None:
    assert _run(tmp_path, {"README.md": "fine"}) == 0


def test_main_ignores_binary_and_missing_files(tmp_path: Path) -> None:
    (tmp_path / "docs/images").mkdir(parents=True)
    (tmp_path / "docs/images/a.png").write_bytes(b"\x89PNG\x00\x00" + (HF + BODY).encode())
    listed = ["docs/images/a.png", "src/gone.py"]
    assert pc.main([], ls_files=lambda: listed, root=tmp_path) == 0


PROGRESS = "docs/progress/progress.json"


def _write_files(tmp_path: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


def test_files_mode_scans_untracked_deploy_file(tmp_path: Path) -> None:
    _write_files(tmp_path, {PROGRESS: '{"note": "' + "/Users" + "/alice" + '/x"}\n'})
    assert pc.main(["--files", PROGRESS], ls_files=lambda: [], root=tmp_path) == 1


def test_files_mode_clean_file_passes_without_path_allowlist(tmp_path: Path) -> None:
    _write_files(tmp_path, {PROGRESS: '{"m": 0}\n'})
    assert pc.main(["--files", PROGRESS], ls_files=lambda: [], root=tmp_path) == 0
