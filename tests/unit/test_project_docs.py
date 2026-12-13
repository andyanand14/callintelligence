"""SPEC 21.3: the requirements, contributing and security docs stay in step with the repo.

They restate facts that live elsewhere (SPEC requirement IDs, product rules, file paths), so these
tests fail when one of those facts moves and the doc is not updated.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = (ROOT / "docs/spec/SPEC.md").read_text()
CLAUDE_MD = (ROOT / "CLAUDE.md").read_text()
DOCS = ("docs/requirements.md", "CONTRIBUTING.md", "SECURITY.md")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _text(rel: str) -> str:
    return (ROOT / rel).read_text()


@pytest.mark.parametrize("rel", DOCS)
def test_doc_exists(rel: str) -> None:
    assert (ROOT / rel).is_file()


def test_requirement_ids_exist_in_spec() -> None:
    ids = set(re.findall(r"REQ-[A-Z]+-\d{2}", _text("docs/requirements.md")))
    assert ids, "the requirements doc traces to no SPEC rows"
    missing = sorted(i for i in ids if f"| {i}" not in SPEC)
    assert missing == [], f"not in SPEC §3.1: {missing}"


@pytest.mark.parametrize("rel", DOCS)
def test_product_rules_exist(rel: str) -> None:
    for n in set(re.findall(r"\bP(\d{1,2})\b", _text(rel))):
        assert f"**P{n}**" in CLAUDE_MD, f"{rel} cites P{n}, which CLAUDE.md does not define"


@pytest.mark.parametrize("rel", DOCS)
def test_relative_links_resolve(rel: str) -> None:
    base = (ROOT / rel).parent
    broken = [
        t
        for t in LINK.findall(_text(rel))
        if "://" not in t and not t.startswith("mailto:") and not (base / t).exists()
    ]
    assert broken == [], f"{rel} has broken links: {broken}"


@pytest.mark.parametrize("rel", DOCS)
def test_backticked_repo_paths_exist(rel: str) -> None:
    paths = re.findall(r"`((?:src|tests|scripts|docs|data)/[\w./-]+?)`", _text(rel))
    missing = [p for p in paths if "*" not in p and not (ROOT / p).exists()]
    assert missing == [], f"{rel} names missing paths: {missing}"


@pytest.mark.parametrize("rel", DOCS)
def test_cited_test_functions_exist(rel: str) -> None:
    cited = re.findall(r"`(tests/[\w/]+\.py)::(\w+)`", _text(rel))
    missing = [f"{f}::{t}" for f, t in cited if f"def {t}(" not in (ROOT / f).read_text()]
    assert missing == [], f"{rel} cites missing tests: {missing}"


def test_weights_match_code() -> None:
    from src.agents.qa_scoring import DIMENSION_WEIGHTS

    text = _text("docs/requirements.md")
    names = {
        "problem_resolution": "problem resolution",
        "empathy": "empathy",
        "compliance": "compliance",
        "professionalism": "professionalism",
        "communication_clarity": "communication clarity",
    }
    for key, label in names.items():
        pct = round(DIMENSION_WEIGHTS[key] * 100)
        assert f"{label} {pct}%" in text, f"weight for {label} is not {pct}% in the doc"


def test_injection_pattern_count_matches_code() -> None:
    from src.security.injection_detector import INJECTION_PATTERNS

    assert f"at least {len(INJECTION_PATTERNS)} named" in _text("docs/requirements.md")


def test_readme_links_the_docs() -> None:
    readme = _text("README.md")
    for rel in DOCS:
        assert f"({rel})" in readme, f"README does not link {rel}"
