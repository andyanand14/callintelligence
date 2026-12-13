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


ANCHOR_LINK = re.compile(r"\]\(([^)\s#]*)#([^)\s]+)\)")
MAKE_TARGET = re.compile(r"(?:`|^\s*)make ([a-z][\w-]*)", re.M)


def _slug(heading: str) -> str:
    """GitHub's heading anchor: lowercase, drop punctuation (keep - and _), spaces to hyphens."""
    text = re.sub(r"[^\w\s-]", "", heading.strip().lower())
    return text.replace(" ", "-")


def _anchors(rel: str) -> set[str]:
    headings = re.findall(r"^#{1,6}\s+(.+?)\s*$", _text(rel), re.M)
    return {_slug(h) for h in headings}


@pytest.mark.parametrize("rel", (*DOCS, "README.md"))
def test_link_anchors_resolve(rel: str) -> None:
    base = (ROOT / rel).parent
    dead = []
    for target, fragment in ANCHOR_LINK.findall(_text(rel)):
        if "://" in target:
            continue
        doc = (base / target).resolve().relative_to(ROOT).as_posix() if target else rel
        if fragment not in _anchors(doc):
            dead.append(f"{target}#{fragment}")
    assert dead == [], f"{rel} links to missing headings: {dead}"


@pytest.mark.parametrize("rel", (*DOCS, "README.md"))
def test_make_targets_exist(rel: str) -> None:
    makefile = _text("Makefile")
    missing = sorted(
        t
        for t in set(MAKE_TARGET.findall(_text(rel)))
        if not re.search(rf"^{re.escape(t)}:", makefile, re.M)
    )
    assert missing == [], f"{rel} names make targets the Makefile lacks: {missing}"


def test_slug_matches_github_rules() -> None:
    assert _slug("21. Repository structure & layout") == "21-repository-structure--layout"
    assert _slug("Limitations and trade-offs") == "limitations-and-trade-offs"


def test_dependabot_keeps_the_docker_base_on_python_311() -> None:
    import yaml

    data = yaml.safe_load(_text(".github/dependabot.yml"))
    docker = next(u for u in data["updates"] if u["package-ecosystem"] == "docker")
    ignored = {i["dependency-name"]: i.get("versions", []) for i in docker.get("ignore", [])}
    assert ">=3.12" in ignored.get("python", []), "Dockerfile base must stay on Python 3.11"
