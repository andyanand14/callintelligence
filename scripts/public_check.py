#!/usr/bin/env python3
"""Scan tracked files for anything that must not become public (SPEC 21.3 and 21.4).

Findings print as ``path:line: RULE_ID message`` on stdout. The matched value is
never echoed, so the scanner cannot publish what it hides. Exit 1 on any finding.

Generic rules are committed. Personal values (``.public-check.local``) and the
course-text n-gram check (``docs/source/*.md``) are local only: they are skipped
when their inputs are missing, and always with ``--ci``.
"""

from __future__ import annotations

import argparse
import fnmatch
import logging
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("public_check")

NGRAM_SIZE = 12
ALLOW_FILE = ".public-check-allow"
PERSONAL_FILE = ".public-check.local"
COURSE_DIR = "docs/source"

EXAMPLE_DOMAINS = ("co.com", "example.org", "example.com", "x.io", "mail.co.uk")
COMMIT_DOMAINS = ("anthropic.com", "users.noreply.github.com")
GENERIC_HOME_NAMES = frozenset({"user", "runner", "name", "username", "you", "me", "app", "vscode"})

# Paths that are never public, checked before the allowlist.
FORBIDDEN_PATHS = (
    "docs/reviews/*",
    "docs/decisions/*",
    "docs/plan/*",
    "docs/learn/*",
    "docs/progress/*",
    "docs/source/*",
    ".queue/*",
    ".env",
    ".env.*",
    "BUILD_INFO",
    ".public-check.local",
    "*.db",
    "*.db-*",
    "data/audio/*",
)
# SPEC 21.3 allowlist, as globs (fnmatch `*` also crosses `/`).
ALLOWED_PATHS = (
    "app.py",
    "src/*",
    "tests/*",
    "pyproject.toml",
    "requirements.lock",
    "Makefile",
    "Dockerfile",
    ".dockerignore",
    ".env.example",
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "docs/images/*.png",
    "data/samples/*",
    "scripts/version.sh",
    "scripts/deploy_space.sh",
    "scripts/smoke.py",
    "scripts/public_check.py",
    "scripts/make_samples.py",
    "scripts/eval.py",
    ".github/*",
    ".gitignore",
    ".pre-commit-config.yaml",
    ".gitleaks.toml",
    ".public-check-allow",
    ".pip-audit-ignore",
    "docs/spec/SPEC.md",
    "docs/architecture.md",
    "docs/eval.md",
    "docs/requirements.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CLAUDE.md",
    "docs/process/ORCHESTRATOR-PROMPT.md",
    ".claude/commands/ec-resume.md",
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    message: str


@dataclass(frozen=True)
class AllowEntry:
    glob: str
    rule: str
    substring: str | None = None


@dataclass(frozen=True)
class Rule:
    rule_id: str
    pattern: re.Pattern[str]
    message: str
    skip: Callable[[re.Match[str]], bool] | None = None


def _domain_ok(domain: str) -> bool:
    domain = domain.lower()
    return any(domain == d or domain.endswith("." + d) for d in EXAMPLE_DOMAINS + COMMIT_DOMAINS)


def _skip_email(m: re.Match[str]) -> bool:
    return _domain_ok(m.group(1))


def _skip_home(m: re.Match[str]) -> bool:
    return m.group("name").lower() in GENERIC_HOME_NAMES


GENERIC_RULES: tuple[Rule, ...] = (
    Rule(
        "HOME_PATH",
        re.compile(
            r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?=[/\\])"
        ),
        "home-directory path",
        _skip_home,
    ),
    Rule(
        "TOKEN",
        re.compile(r"\b(?:hf_|sk-|gsk_|AIza)[A-Za-z0-9_-]{16,}"),
        "token-like value",
    ),
    Rule(
        "EMAIL",
        re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"),
        "email address outside the example domains",
        _skip_email,
    ),
    Rule(
        "SPACE_URL",
        re.compile(
            r"huggingface\.co/spaces/[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?"
            r"|(?<![\w{}$*.-])[A-Za-z0-9][A-Za-z0-9-]*\.hf\.space\b"
        ),
        "concrete Hugging Face Space URL",
    ),
    Rule(
        "WINDOW_TIME",
        re.compile(r"\b\d{1,2}:\d{2}\s*(?:[-–—]|to)\s*\d{1,2}:\d{2}\b"),
        "clock-time range (personal working window)",
    ),
)


def personal_rules(values: Iterable[str]) -> list[Rule]:
    return [
        Rule("PERSONAL", re.compile(re.escape(v), re.IGNORECASE), "personal value from local file")
        for v in values
    ]


def load_personal(text: str) -> list[str]:
    values = (line.strip() for line in text.splitlines())
    return [v for v in values if v and not v.startswith("#")]


def load_allow(text: str) -> list[AllowEntry]:
    entries: list[AllowEntry] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            logger.warning("ignoring malformed allow entry: %r", line)
            continue
        entries.append(AllowEntry(parts[0], parts[1], parts[2] if len(parts) > 2 else None))
    return entries


def _allowed(allow: Sequence[AllowEntry], path: str, rule: str, line_text: str | None) -> bool:
    for e in allow:
        if e.rule != rule or not fnmatch.fnmatch(path, e.glob):
            continue
        if e.substring is None or (line_text is not None and e.substring in line_text):
            return True
    return False


def format_finding(f: Finding) -> str:
    return f"{f.path}:{f.line}: {f.rule} {f.message}"


def scan_text(
    path: str, text: str, rules: Sequence[Rule], allow: Sequence[AllowEntry]
) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule in rules:
            for m in rule.pattern.finditer(line):
                if rule.skip and rule.skip(m):
                    continue
                if _allowed(allow, path, rule.rule_id, line):
                    continue
                findings.append(Finding(path, lineno, rule.rule_id, rule.message))
                break  # one finding per rule per line
    return findings


def _words(text: str) -> list[tuple[str, int]]:
    return [(m.group(0), m.start()) for m in re.finditer(r"[a-z0-9']+", text.lower())]


def build_ngrams(texts: Iterable[str], n: int = NGRAM_SIZE) -> set[str]:
    grams: set[str] = set()
    for text in texts:
        words = [w for w, _ in _words(text)]
        grams.update(" ".join(words[i : i + n]) for i in range(len(words) - n + 1))
    return grams


def scan_course(
    path: str,
    text: str,
    grams: set[str],
    allow: Sequence[AllowEntry],
    n: int = NGRAM_SIZE,
) -> list[Finding]:
    words = _words(text)
    lines = text.splitlines()
    hit_lines: set[int] = set()
    for i in range(len(words) - n + 1):
        if " ".join(w for w, _ in words[i : i + n]) in grams:
            hit_lines.add(text.count("\n", 0, words[i][1]) + 1)
    return [
        Finding(path, ln, "COURSE_TEXT", "verbatim course text")
        for ln in sorted(hit_lines)
        if not _allowed(allow, path, "COURSE_TEXT", lines[ln - 1] if ln <= len(lines) else "")
    ]


def check_paths(paths: Iterable[str], allow: Sequence[AllowEntry]) -> list[Finding]:
    findings: list[Finding] = []
    for p in paths:
        if p != ".env.example" and any(fnmatch.fnmatch(p, g) for g in FORBIDDEN_PATHS):
            msg = "forbidden tracked path"
        elif not any(fnmatch.fnmatch(p, g) for g in ALLOWED_PATHS):
            msg = "tracked path outside the SPEC 21.3 allowlist"
        else:
            continue
        if not _allowed(allow, p, "PATH_NOT_ALLOWED", None):
            findings.append(Finding(p, 0, "PATH_NOT_ALLOWED", msg))
    return findings


def git_ls_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.split("\0") if p]


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def _local_inputs(root: Path) -> tuple[list[Rule], set[str]]:
    personal: list[Rule] = []
    personal_text = _read_text(root / PERSONAL_FILE)
    if personal_text is None:
        logger.info("%s missing: PERSONAL rule skipped", PERSONAL_FILE)
    else:
        personal = personal_rules(load_personal(personal_text))
    sources = sorted((root / COURSE_DIR).glob("*.md")) if (root / COURSE_DIR).is_dir() else []
    if not sources:
        logger.info("%s/*.md missing: COURSE_TEXT rule skipped", COURSE_DIR)
        return personal, set()
    texts = [t for t in (_read_text(p) for p in sources) if t is not None]
    return personal, build_ngrams(texts)


def main(
    argv: Sequence[str] | None = None,
    *,
    ls_files: Callable[[], list[str]] = git_ls_files,
    root: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ci", action="store_true", help="skip the local-only rules")
    parser.add_argument(
        "--files",
        nargs="+",
        metavar="PATH",
        help="scan these untracked (deployed) files instead of the tracked tree",
    )
    args = parser.parse_args(argv)
    root = root or Path.cwd()

    allow_text = _read_text(root / ALLOW_FILE)
    allow = load_allow(allow_text) if allow_text else []
    rules: list[Rule] = list(GENERIC_RULES)
    grams: set[str] = set()
    if args.ci:
        logger.info("--ci: PERSONAL and COURSE_TEXT rules skipped")
    else:
        personal, grams = _local_inputs(root)
        rules += personal

    paths = list(args.files) if args.files else ls_files()
    findings = [] if args.files else check_paths(paths, allow)
    for p in paths:
        if p == COURSE_DIR or p.startswith(COURSE_DIR + "/"):
            continue
        text = _read_text(root / p)
        if text is None:
            continue
        findings += scan_text(p, text, rules, allow)
        if grams:
            findings += scan_course(p, text, grams, allow)

    for f in findings:
        sys.stdout.write(format_finding(f) + "\n")
    logger.info("public-check: %d file(s), %d finding(s)", len(paths), len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    sys.exit(main())
