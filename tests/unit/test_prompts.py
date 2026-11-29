"""Prompt files (SPEC §9.2, REQ-LLM-01): grounding rules and field definitions are present."""

from pathlib import Path

from src.agents.summarization import load_prompt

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
