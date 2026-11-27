"""Server-side upload and queue limits (M0 gate carry-over, UI-05). Each guard is break-checked."""

import ast
from pathlib import Path

from src.ui.app_ui import launch_options, queue_options
from src.utils.config import load_config

APP = Path(__file__).resolve().parents[2] / "app.py"


def test_default_upload_limit_is_50mb() -> None:
    assert launch_options(load_config({}, dotenv=False))["max_file_size"] == "50mb"


def test_upload_limit_follows_config() -> None:
    cfg = load_config({"MAX_FILE_SIZE_MB": "10"}, dotenv=False)
    assert launch_options(cfg)["max_file_size"] == "10mb"


def test_show_error_is_off() -> None:
    assert launch_options(load_config({}, dotenv=False))["show_error"] is False


def test_queue_limits_are_positive() -> None:
    opts = queue_options(load_config({}, dotenv=False))
    assert opts["default_concurrency_limit"] > 0
    assert opts["max_size"] > 0


def _calls_with_kwargs_of(func_name: str) -> set[str]:
    """Attribute-call names `.x(**func_name(...))` found in app.py."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(APP.read_text())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            for kw in node.keywords:
                v = kw.value
                if (
                    kw.arg is None
                    and isinstance(v, ast.Call)
                    and isinstance(v.func, ast.Name)
                    and v.func.id == func_name
                ):
                    found.add(node.func.attr)
    return found


def test_app_wires_queue_options() -> None:
    assert "queue" in _calls_with_kwargs_of("queue_options")


def test_app_wires_launch_options() -> None:
    assert "launch" in _calls_with_kwargs_of("launch_options")


def test_app_stays_thin() -> None:
    assert len(APP.read_text().splitlines()) < 50
