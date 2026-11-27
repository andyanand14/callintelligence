"""Assemble the Gradio Blocks app: tabs plus one build footer. Wiring only."""

import gradio as gr

from src.services.progress import show_progress_tab
from src.ui.analyze import build_analyze_tab
from src.ui.history import build_history_tab
from src.ui.observability import build_observability_tab
from src.ui.progress import build_progress_tab
from src.utils.build_info import BuildInfo, get_build_info


def build_demo(info: BuildInfo | None = None, show_progress: bool | None = None) -> gr.Blocks:
    info = info or get_build_info()
    show_progress = show_progress_tab() if show_progress is None else show_progress
    with gr.Blocks(title="CallIntelligence") as demo:
        with gr.Tabs():
            build_analyze_tab()
            build_history_tab()
            build_observability_tab()
            if show_progress:
                build_progress_tab()
        gr.Markdown(f"CallIntelligence · {info.label}", elem_id="build-footer")
    return demo
