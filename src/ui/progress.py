"""Build Progress tab. Wiring only: the content comes from src/services/progress.py."""

import gradio as gr

from src.services.progress import progress_markdown


def build_progress_tab() -> gr.Tab:
    with gr.Tab("Build Progress") as tab:
        gr.Markdown(progress_markdown())
    return tab
