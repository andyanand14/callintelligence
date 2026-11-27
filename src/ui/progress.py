"""Build Progress tab. Wiring only: the content comes from src/services/progress.py."""

import gradio as gr

from src.services.progress import load_progress, render_markdown


def build_progress_tab() -> gr.Tab:
    with gr.Tab("Build Progress") as tab:
        gr.Markdown(render_markdown(load_progress()))
    return tab
