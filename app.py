"""CallIntelligence entrypoint. Host/port come from GRADIO_SERVER_* env vars."""

import logging
import os

# P11: no third-party usage analytics unless enabled; set before gradio loads.
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

import gradio as gr  # noqa: E402

from src.services.progress import show_progress_tab  # noqa: E402
from src.ui.app_ui import build_demo as _build_tabs  # noqa: E402
from src.utils.build_info import BuildInfo, get_build_info  # noqa: E402


def build_demo(info: BuildInfo | None = None, show_progress: bool | None = None) -> gr.Blocks:
    return _build_tabs(
        info or get_build_info(),
        show_progress_tab() if show_progress is None else show_progress,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    build_demo().launch()
