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


def test_qa_prompt_compliance_anchors_are_explicit() -> None:
    """M5 S7: compliance anchors name the identity check, disclosures and customer harm."""
    text = load_prompt("qa_scoring")
    section = text.split("## compliance", 1)[1].split("\n## ", 1)[0]
    lowered = section.lower()
    assert "identity is verified before any account detail" in lowered  # the 5 anchor
    assert "required disclosures" in lowered
    assert "no customer harm" in lowered  # the 3 anchor: minor omission
    assert "without identity verification" in lowered  # the 1 anchor
    assert "legally mandatory" in lowered  # the 1 anchor: only a mandatory disclosure
    level_text = {
        lvl: ln for ln in section.splitlines() for lvl in (1, 3, 5) if ln.startswith(f"- {lvl}:")
    }
    assert "verified" in level_text[5].lower()
    assert "no customer harm" in level_text[3].lower()
    assert "without identity verification" in level_text[1].lower()
    assert "rather than" in lowered  # tie-break rule between adjacent scores


def test_qa_prompt_disclosure_rules_agree_between_anchors_and_severities() -> None:
    """A missing recording disclosure is medium + compliance <= 2; critical is reserved."""
    text = load_prompt("qa_scoring")
    anchors = text.split("## compliance", 1)[1].split("\n## ", 1)[0]
    one = " ".join(anchors.split("- 1:", 1)[1].split("- 2:", 1)[0].lower().split())
    two = " ".join(anchors.split("- 2:", 1)[1].split("- 3:", 1)[0].lower().split())
    assert "required disclosure" not in one  # the old overlapping wording
    assert "legally mandatory" in one and "without identity verification" in one
    assert "recording disclosure" in two and "caps compliance at 2" in two
    severities = text.split("Severity levels:", 1)[1].split("# Short calls", 1)[0]
    flat = " ".join(severities.lower().split())
    levels = {
        n: flat.split(f"- `{n}`:", 1)[1].split(" - `", 1)[0] for n in ("medium", "high", "critical")
    }
    assert "recording disclosure" in levels["medium"] and "never `critical`" in levels["medium"]
    assert "recording" not in levels["critical"]
    assert "legally mandatory" in levels["critical"]
    assert "without any identity verification" in levels["critical"]
    assert "identity" not in levels["high"].replace("identity was checked only after", "")


def test_qa_prompt_defines_identity_verification() -> None:
    """L3: asking only for a name is not verification; name plus one other identifier on file is."""
    text = load_prompt("qa_scoring")
    anchors = " ".join(text.split("## compliance", 1)[1].split("\n## ", 1)[0].lower().split())
    assert "identity verification means" in anchors
    assert "name together with at least one other" in anchors
    for example in ("date of birth", "last four digits", "address", "security question"):
        assert example in anchors
    assert "asking only for the name is not identity verification" in anchors
    assert "compliance 1 and a `critical` flag" in anchors


def test_qa_prompt_reads_placeholders_by_speaker() -> None:
    """L4: an Agent-line placeholder is a spoken disclosure; a Customer-line one is not."""
    flat = " ".join(load_prompt("qa_scoring").split("# Grounding", 1)[1].lower().split())
    assert "inside an `agent:` line means the agent spoke that value aloud" in flat
    assert "inside a `customer:` line are not a violation by the agent" in flat


def test_qa_prompt_ties_compliance_one_to_a_critical_flag() -> None:
    """L1: the prompt states the pairing that Python also enforces."""
    flat = " ".join(load_prompt("qa_scoring").split("Severity levels:", 1)[1].lower().split())
    assert "compliance 1 if and only if at least one flag is `critical`" in flat


def test_both_prompts_ship_in_package() -> None:
    assert (ROOT / "src" / "agents" / "prompts" / "qa_scoring.md").is_file()
