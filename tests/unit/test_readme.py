"""REQ-DEP-05: the README has the required sections and its GPU notes match the code."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text()
REQUIRED = [
    "Architecture",
    "Setup",
    "Configuration",
    "Run",
    "Tests",
    "GPU deployment notes",
    "Usage",
]


def _h2() -> list[str]:
    return re.findall(r"^## (.+?)\s*$", README, flags=re.MULTILINE)


def _section(title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\s*$(.*?)(?=^## |\Z)", README, re.M | re.S)
    assert match, f"missing section: {title}"
    return match.group(1)


def test_readme_has_required_headings() -> None:
    headings = [h.lower() for h in _h2()]
    for title in REQUIRED:
        assert title.lower() in headings, f"README lacks a '## {title}' section"


def test_readme_gpu_notes_mention_cuda_and_model_size() -> None:
    gpu = _section("GPU deployment notes")
    for needle in ("CUDA", "float16", "int8", "WHISPER_MODEL_SIZE", "WHISPER_DEVICE", "large-v3"):
        assert needle in gpu, needle
    assert "MPS" in gpu and "CTranslate2" in gpu  # no Apple GPU backend: CPU int8 there


def test_readme_env_vars_all_exist_in_the_example_file() -> None:
    """Every upper-case setting the README names is a real one (no invented variables)."""
    example = (ROOT / ".env.example").read_text()
    known = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]{3,})=", example, flags=re.MULTILINE))
    named = set(re.findall(r"`([A-Z][A-Z0-9_]{3,})(?:=[^`]*)?`", README))
    allowed_non_settings = {
        "HF_TOKEN",
        "HF_HUB_OFFLINE",
    }  # real variables of other tools, not app settings
    unknown = {n for n in named if "_" in n} - known - allowed_non_settings
    assert not unknown, sorted(unknown)


def test_readme_names_no_space_owner() -> None:
    owners = re.findall(r"huggingface\.co/spaces/([^\s/)>`]+)", README)
    assert all(o.startswith("<") for o in owners), owners
