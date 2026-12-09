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


IMAGES = ROOT / "docs" / "images"
FORBIDDEN_CHUNKS = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}
MAX_IMAGE_BYTES = 400 * 1024


def _png_chunks(data: bytes) -> list[bytes]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), "not a PNG"
    pos, kinds = 8, []
    while pos < len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        kinds.append(data[pos + 4 : pos + 8])
        pos += 12 + length
    assert pos == len(data), "trailing or truncated bytes"
    return kinds


def test_readme_images_exist_and_are_referenced() -> None:
    refs = re.findall(r"!\[[^\]]*\]\((docs/images/[^)\s]+\.png)\)", README)
    assert 1 <= len(refs) <= 5, refs
    assert len(set(refs)) == len(refs)
    for ref in refs:
        assert (ROOT / ref).is_file(), ref
    on_disk = {f"docs/images/{p.name}" for p in IMAGES.glob("*.png")}
    assert on_disk == set(refs), "every image is referenced and every reference exists"


def test_images_are_small_png_without_text_chunks() -> None:
    images = sorted(IMAGES.glob("*.png"))
    assert images
    for path in images:
        data = path.read_bytes()
        assert len(data) <= MAX_IMAGE_BYTES, path.name
        kinds = _png_chunks(data)
        assert kinds[0] == b"IHDR" and kinds[-1] == b"IEND", path.name
        assert not FORBIDDEN_CHUNKS & set(kinds), (path.name, kinds)


def test_readme_has_no_milestone_narration() -> None:
    patterns = [
        r"\b(?:At|As of|From|Since|Until|By) (?:M\d|v0\.)",
        r"^#+ .*\bM\d\b",
        r"arrives? at M\d",
        r"\bnow (?:runs|shows|has)\b",
    ]
    for pattern in patterns:
        assert not re.search(pattern, README, flags=re.M), pattern
    # Before the public flip: the placeholder. After it (ADR-022 item 10): the https Space link.
    assert re.search(
        r"Demo: (?:<link added when the demo goes public>|https://[a-z0-9-]+\.hf\.space)(?=\s|$)",
        README,
    )


def test_readme_has_evaluation_table() -> None:
    section = _section("Evaluation")
    header = "| sample | analysed | overall mean | WER | flags correct |"
    assert header in section
    rows = [ln for ln in section.splitlines() if re.match(r"\| 0\d_", ln)]
    assert len(rows) == 5


def test_readme_status_version_matches_pyproject() -> None:
    root = Path(__file__).resolve().parents[2]
    version = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(), re.M)
    readme = (root / "README.md").read_text()
    assert version and f"Version {version.group(1)}." in readme
