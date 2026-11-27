"""Analyze tab (placeholder until M1). Wiring only."""

import gradio as gr


def build_analyze_tab() -> gr.Tab:
    with gr.Tab("Analyze") as tab:
        gr.Markdown("Call analysis arrives in M1.")
    return tab
