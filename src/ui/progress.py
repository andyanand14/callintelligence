"""Build Progress tab. Wiring only: the content comes from src/services/progress.py."""

from pathlib import Path

import gradio as gr

from src.services.progress import progress_markdown


def build_progress_tab(path: Path | None = None) -> gr.Tab:
    with gr.Tab("Build Progress") as tab:
        gr.Markdown(progress_markdown(path))
    return tab
