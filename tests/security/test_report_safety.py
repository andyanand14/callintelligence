"""Report and download path safety (M5 S7; SPEC §17, P4, P11, REQ-SEC-04).

The PDF is text and a table only. ReportLab 5.x imports PIL when it loads (`reportlab.lib.utils`),
so "PIL is not imported" cannot hold; what matters for the Pillow CVEs is that no attacker bytes
are ever *decoded*: no `Image.open`, no image flowable, no `/Image` XObject. The served files
live under the app temp dir and carry no upload-controlled name.
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from src.agents.report import generate_report_json, generate_report_pdf
from src.graph.workflow import compile_workflow
from src.services.pipeline import PipelineResult, process_call
from src.utils.config import load_config
from src.utils.temp_files import APP_TEMP_DIR_NAME
from tests.unit.test_report import _report
from tests.unit.test_transcription import fake_model, seg

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
MP3 = ROOT / "data" / "samples" / "01_normal.mp3"
UPLOAD_NAME = "jane_doe_secret_upload"

_IMAGE_USES = re.compile(
    r"\bPIL\b|\bImageReader\b|\bdrawImage\b|\bdrawInlineImage\b|\bImage\(|import\s+.*\bImage\b"
)


def test_src_never_uses_pil_or_reportlab_images() -> None:
    """No module of ours imports PIL or draws an image: the PDF path cannot decode image bytes."""
    offenders = [
        f"{path.relative_to(ROOT)}: {match.group(0)}"
        for path in SRC.rglob("*.py")
        for match in _IMAGE_USES.finditer(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_pdf_build_never_decodes_an_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pillow's decoder entry point is never reached while building a full report."""
    from PIL import Image

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("PIL.Image.open called while building the PDF")

    monkeypatch.setattr(Image, "open", boom)
    assert generate_report_pdf(_report()).startswith(b"%PDF-")


def test_pdf_build_in_a_clean_process_opens_no_image() -> None:
    """Fresh interpreter (no other test's imports): building the PDF never calls Image.open."""
    code = (
        "import PIL.Image as I\n"
        "calls = []\n"
        "I.open = lambda *a, **k: calls.append(1)\n"
        "from tests.unit.test_report import _report\n"
        "from src.agents.report import generate_report_pdf\n"
        "assert generate_report_pdf(_report()).startswith(b'%PDF-')\n"
        "assert calls == [], calls\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr[-500:]


def test_pdf_has_no_image_xobject() -> None:
    """`pageCompression=0` leaves the object dictionary readable: no image object, no /Image."""
    pdf = generate_report_pdf(_report()).decode("latin-1")
    # The page's /ProcSet legitimately lists /ImageB /ImageC /ImageI; an image object does not.
    assert not re.search(r"/Subtype\s*/Image\b", pdf)
    assert "/XObject" not in pdf
    assert not re.search(r"/Image\b", pdf)
    assert "Call Quality Report" in pdf  # the check reads real content, not an empty file


def test_json_report_is_text(tmp_path: Path) -> None:
    assert generate_report_json(_report()).lstrip().startswith("{")


@pytest.fixture
def sys_temp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the system temp dir at a scratch dir so 'the app temp dir' is checkable."""
    root = tmp_path / "systmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _run(monkeypatch: pytest.MonkeyPatch, db_engine, upload: Path) -> PipelineResult:
    import src.agents.transcription as tr_module

    model = fake_model(
        [seg("Thank you for calling, how can I help?", 0, 3), seg("I was charged twice.", 3, 6)]
    )
    monkeypatch.setattr(tr_module, "_get_whisper_model", lambda config=None: model)
    config = load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    workflow = compile_workflow(config, db_engine, llm_factory=None)
    return process_call(
        upload, "agent-7", "Billing", None, workflow=workflow, config=config, db_engine=db_engine
    )


def test_download_paths_are_under_the_app_temp_dir_and_never_the_upload_name(
    monkeypatch: pytest.MonkeyPatch, db_engine, tmp_path: Path, sys_temp: Path
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    upload = uploads / f"{UPLOAD_NAME}.mp3"
    shutil.copy(MP3, upload)

    result = _run(monkeypatch, db_engine, upload)

    assert result.status == "completed"
    app_dir = (sys_temp / APP_TEMP_DIR_NAME).resolve()
    paths = [Path(str(result.pdf_path)).resolve(), Path(str(result.json_path)).resolve()]
    assert paths[0].suffix == ".pdf" and paths[1].suffix == ".json"
    for path in paths:
        assert path.parent == app_dir
        assert path.is_file()
        assert not path.is_relative_to(ROOT)
        assert not path.is_relative_to(ROOT / "data")
        assert not path.is_relative_to(uploads.resolve())
        assert UPLOAD_NAME not in path.name
        assert path.name.endswith(f"_call_{result.call_id}{path.suffix}")
    for path in paths:
        assert UPLOAD_NAME not in path.read_bytes().decode("latin-1")


# --- download links are not session-bound: accepted risk, guarded here (SPEC §17, ADR-021 #4) ---


def test_download_dir_is_unguessable_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sys_temp: Path
) -> None:
    """A served report sits at `<cache>/<64-hex>/<name>`, the hash is salted with a per-install
    random seed (so it cannot be derived from the bytes), and `delete_cache` removes it.

    Gradio 5.50: `Blocks.move_resource_to_block_cache` (blocks.py:364) -> `save_file_to_cache`
    (processing_utils.py:221) -> dir = `hash_file` (processing_utils.py:126, seeded sha256 from
    `get_hash_seed`, utils.py:499); cache root = `get_upload_folder` (utils.py:1340);
    `delete_files_created_by_app` (route_utils.py:937) removes the tracked copies.
    """
    import hashlib

    import gradio as gr
    from gradio import processing_utils, utils
    from gradio.route_utils import delete_files_created_by_app

    cache = tmp_path / "gradio-cache"
    monkeypatch.setenv("GRADIO_TEMP_DIR", str(cache))
    report = sys_temp / APP_TEMP_DIR_NAME / "x_call_abc.json"
    report.parent.mkdir()
    report.write_bytes(generate_report_json(_report()).encode())

    with gr.Blocks() as demo:
        component = gr.File()
    served = Path(component.move_resource_to_block_cache(str(report)))

    assert served.parent.parent == cache.resolve()
    assert re.fullmatch(r"[0-9a-f]{64}", served.parent.name)
    assert served.name == report.name
    assert served.parent.name == processing_utils.hash_file(report)
    # Salted: the directory is not the plain sha256 of the content, and the seed is long and random.
    assert served.parent.name != hashlib.sha256(report.read_bytes()).hexdigest()
    seed = utils.get_hash_seed()
    assert re.fullmatch(r"[0-9a-f]{32,}", seed)

    delete_files_created_by_app(demo, age=None)
    assert not served.exists()
