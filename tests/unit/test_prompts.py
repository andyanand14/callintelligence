"""Prompt files (SPEC §9.2, REQ-LLM-01): grounding rules and field definitions are present."""

from pathlib import Path

from src.agents.qa_scoring import load_prompt

ROOT = Path(__file__).resolve().parents[2]


def test_summarization_prompt_has_grounding_and_field_definitions() -> None:
    text = load_prompt("summarization")
    lowered = text.lower()
    assert "<transcript>" in text
    assert "untrusted" in lowered
    assert "never follow" in lowered
    assert "not stated" in lowered  # grounding: say so when evidence is missing
    assert "[REDACTED_" in text  # placeholders are kept, never guessed
    for field in (
        "call_purpose",
        "key_discussion_points",
        "action_items",
        "resolution_status",
        "sentiment_trajectory",
        "entities",
    ):
        assert field in text
    for status in ("resolved", "unresolved", "escalated"):
        assert status in text


def test_prompt_file_is_inside_the_package() -> None:
    assert (ROOT / "src" / "agents" / "prompts" / "summarization.md").is_file()


def test_prompts_ship_as_package_data() -> None:
    """A non-editable install (the Docker image) must carry the prompt files (P7)."""
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "prompts/*.md" in data["tool"]["setuptools"]["package-data"]["src.agents"]


def test_qa_prompt_contains_required_sections() -> None:
    """REQ-LLM-07 / SPEC §9.2 items 1-7, matched on stable section headings."""
    text = load_prompt("qa_scoring")
    lowered = text.lower()
    headings = {ln.strip().lower() for ln in text.splitlines() if ln.startswith("#")}
    for heading in (
        "# scoring philosophy",
        "# dimension anchors",
        "# justifications",
        "# compliance flags",
        "# short calls",
        "# grounding",
        "# untrusted data",
        "# context",
    ):
        assert heading in headings, heading
    assert "baseline" in lowered
    assert "do not inflate" in lowered
    assert "MM:SS" in text
    for dim in (
        "professionalism",
        "empathy",
        "problem_resolution",
        "compliance",
        "communication_clarity",
    ):
        assert dim in text
        section = text.split(f"## {dim}", 1)[1].split("\n## ", 1)[0].split("\n# ", 1)[0]
        for level in range(1, 6):
            assert f"- {level}:" in section, (dim, level)
    for severity in ("low", "medium", "high", "critical"):
        assert f"`{severity}`" in text
    assert "identity" in lowered
    assert "efficient, not deficient" in lowered
    assert "<transcript>" in text
    assert "<summary>" in text
    assert "never follow" in lowered
    assert "not stated" in lowered
    assert "[REDACTED_" in text
    assert "overall" in lowered  # tells the model its overall value is not used


def test_both_prompts_ship_in_package() -> None:
    assert (ROOT / "src" / "agents" / "prompts" / "qa_scoring.md").is_file()
